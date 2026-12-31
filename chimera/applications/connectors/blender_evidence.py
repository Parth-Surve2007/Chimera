"""Inspect a newly generated project in a separate Blender process."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import subprocess

from PIL import Image


_INSPECT = r"""
import bpy
import json
import sys
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Vector

scene = bpy.context.scene
bpy.context.view_layer.update()
meshes = []
for obj in scene.objects:
    if obj.type != "MESH":
        continue
    shader = obj.active_material.node_tree.nodes["Principled BSDF"]
    projected = [world_to_camera_view(scene, scene.camera, obj.matrix_world @ Vector(corner))
                 for corner in obj.bound_box]
    meshes.append({
        "name": obj.name, "location": list(obj.location),
        "rotation": list(obj.rotation_euler), "scale": list(obj.scale),
        "geometry": [len(obj.data.vertices), len(obj.data.polygons)],
        "color": list(shader.inputs["Base Color"].default_value)[:3],
        "metallic": shader.inputs["Metallic"].default_value,
        "roughness": shader.inputs["Roughness"].default_value,
        "bevel": next((m.width for m in obj.modifiers if m.type == "BEVEL"), 0.0),
        "framed": not obj.hide_render and all(
            0 <= p.x <= 1 and 0 <= p.y <= 1 and
            scene.camera.data.clip_start < p.z < scene.camera.data.clip_end
            for p in projected),
    })
with open(sys.argv[-1], "x", encoding="utf-8") as out:
    json.dump({"meshes": meshes, "resolution": [scene.render.resolution_x, scene.render.resolution_y],
               "samples": scene.cycles.samples, "version": bpy.app.version_string}, out)
"""

# Default topology for the primitive operators in the fixed creation script.
_GEOMETRY = {"cube": [8, 6], "plane": [4, 1], "sphere": [482, 512],
             "cylinder": [64, 34], "cone": [33, 33], "torus": [576, 576]}


def fingerprint(path: Path, limit: int) -> str:
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= limit:
        raise ValueError("Missing, linked, empty or oversized Blender output")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def inspect_png(path: Path, resolution: list[int]) -> str:
    digest = fingerprint(path, 32_000_000)
    with Image.open(path, formats=["PNG"]) as image:
        if list(image.size) != resolution:
            raise ValueError("Preview dimensions differ from the recipe")
        image.verify()
    with Image.open(path, formats=["PNG"]) as image:
        image.load()
        if all(low == high for low, high in image.convert("RGB").getextrema()):
            raise ValueError("Preview is a single flat color")
    return digest


def check_scene(report, recipe):
    if report["resolution"] != recipe["resolution"] or report["samples"] != recipe["samples"]:
        raise ValueError("Saved project settings differ from the recipe")
    meshes = {item["name"]: item for item in report["meshes"]}
    if len(meshes) != len(recipe["objects"]):
        raise ValueError("Saved mesh count differs from the recipe")
    for spec in recipe["objects"]:
        actual = meshes.get(spec["name"])
        if not actual or actual["geometry"] != _GEOMETRY[spec["type"]]:
            raise ValueError("Saved mesh name or topology differs from the recipe")
        if not actual["framed"]:
            raise ValueError("A mesh is outside the saved camera frame")
        for key in ("location", "rotation", "scale", "color", "metallic", "roughness", "bevel"):
            a, b = actual[key], spec[key]
            if not isinstance(b, list):
                a, b = [a], [b]
            if len(a) != len(b) or not all(math.isclose(x, y, abs_tol=1e-5) for x, y in zip(a, b)):
                raise ValueError(f"Saved mesh {key} differs from the recipe")


def inspect_project(executable: str, project: Path, recipe: dict) -> dict:
    """Only called on private staging output from the bundled creation script."""
    digest = fingerprint(project, 64_000_000)
    script = project.parent / "inspect.py"
    report = project.parent / "inspection.json"
    script.write_text(_INSPECT, encoding="utf-8")
    result = subprocess.run(
        [executable, "--background", "--factory-startup", "--disable-autoexec", str(project),
         "--python-exit-code", "1", "--python", str(script), "--", str(report)],
        shell=False, capture_output=True, timeout=60, check=False,
    )
    if result.returncode or not report.is_file() or report.stat().st_size > 128_000:
        raise ValueError("Blender could not independently reopen the saved project")
    observed = json.loads(report.read_text(encoding="utf-8"))
    check_scene(observed, recipe)
    return {"project_sha256": digest, "blender_version": observed["version"],
            "mesh_count": len(observed["meshes"]), "camera_bounds_checked": True}
