"""Governed Blender connector for deterministic 3D scene creation.

The language model supplies a bounded scene recipe, never executable Python.
Chimera validates the recipe, requests operator approval, and invokes Blender
in background mode with a fixed script and a JSON configuration file.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from ..base import BaseApplicationConnector
from ..manifest import ActionRiskLevel, ApplicationAction, ApplicationManifest, IntegrationSurface


_BLENDER_SCRIPT = r'''
import bpy
import json
import sys
from mathutils import Vector

args = sys.argv[sys.argv.index("--") + 1:]
config_path = args[args.index("--config") + 1]
with open(config_path, "r", encoding="utf-8") as handle:
    config = json.load(handle)

# Start from a known empty scene. No user-supplied Python is evaluated.
bpy.ops.object.select_all(action="SELECT")
bpy.ops.object.delete(use_global=False)

primitive_ops = {
    "cube": bpy.ops.mesh.primitive_cube_add,
    "sphere": bpy.ops.mesh.primitive_uv_sphere_add,
    "cylinder": bpy.ops.mesh.primitive_cylinder_add,
    "cone": bpy.ops.mesh.primitive_cone_add,
    "torus": bpy.ops.mesh.primitive_torus_add,
    "plane": bpy.ops.mesh.primitive_plane_add,
}

for item in config["recipe"]["objects"]:
    primitive_ops[item["type"]](location=item["location"], rotation=item["rotation"])
    obj = bpy.context.object
    obj.name = item["name"]
    obj.scale = item["scale"]
    material = bpy.data.materials.new(name=(item["name"] + "_Material")[:63])
    material.diffuse_color = (*item["color"], 1.0)
    material.use_nodes = True
    shader = material.node_tree.nodes.get("Principled BSDF")
    shader.inputs["Base Color"].default_value = (*item["color"], 1.0)
    shader.inputs["Metallic"].default_value = item["metallic"]
    shader.inputs["Roughness"].default_value = item["roughness"]
    obj.data.materials.append(material)
    if item["bevel"]:
        modifier = obj.modifiers.new(name="Edge rounding", type="BEVEL")
        modifier.width = item["bevel"]
        modifier.segments = 4
    if item["type"] in {"sphere", "torus"}:
        for polygon in obj.data.polygons:
            polygon.use_smooth = True

scene = bpy.context.scene
camera_data = bpy.data.cameras.new("Chimera_Camera")
camera = bpy.data.objects.new("Chimera_Camera", camera_data)
scene.collection.objects.link(camera)
# Fit the transformed mesh bounds to the actual output aspect ratio.
bpy.context.view_layer.update()
points = [obj.matrix_world @ Vector(corner) for obj in scene.objects
          if obj.type == "MESH" for corner in obj.bound_box]
center = Vector([(min(p[k] for p in points) + max(p[k] for p in points)) / 2 for k in range(3)])
direction = Vector((8, -10, 7)).normalized()
rotation = (-direction).to_track_quat("-Z", "Y")
local = [rotation.inverted() @ (point - center) for point in points]
aspect = config["resolution"][0] / config["resolution"][1]
half_width = max(abs(point.x) for point in local)
half_height = max(abs(point.y) for point in local)
span = max(0.1, 2.3 * max(half_width, half_height * aspect))
radius = max(0.1, max((p - center).length for p in points))
camera.location = center + direction * (3 * radius)
camera.rotation_euler = rotation.to_euler()
camera.data.type = "ORTHO"
camera.data.sensor_fit = "HORIZONTAL"
camera.data.ortho_scale = span
camera.data.clip_start = radius * 0.01
camera.data.clip_end = radius * 6
scene.camera = camera

for label, offset, strength, tint in [
    ("Key", (1, -1.4, 2), 95, (1.0, 0.92, 0.82)),
    ("Fill", (-1.8, -1, 0.8), 42, (0.64, 0.80, 1.0)),
    ("Rim", (0.5, 1.6, 1.5), 125, (0.8, 0.9, 1.0)),
]:
    light_data = bpy.data.lights.new(name="Chimera_" + label, type="AREA")
    light = bpy.data.objects.new(light_data.name, light_data)
    scene.collection.objects.link(light)
    light.location = center + Vector(offset) * radius
    light.rotation_euler = (center - light.location).to_track_quat("-Z", "Y").to_euler()
    light.data.energy = strength * radius ** 2
    light.data.shape = "DISK"
    light.data.size = radius * 1.6
    light.data.color = tint

if scene.world is None:
    scene.world = bpy.data.worlds.new("Chimera_World")
scene.world.use_nodes = True
background = scene.world.node_tree.nodes.get("Background")
if background:
    background.inputs["Color"].default_value = (0.12, 0.14, 0.18, 1.0)
    background.inputs["Strength"].default_value = 0.7

scene.render.resolution_x = config["resolution"][0]
scene.render.resolution_y = config["resolution"][1]
scene.render.resolution_percentage = 100
scene.render.image_settings.file_format = "PNG"
scene.render.filepath = config["render_path"]

# CPU Cycles works in a headless process without a display server.
scene.render.engine = "CYCLES"
scene.cycles.device = "CPU"
scene.cycles.samples = config["recipe"]["samples"]
scene.cycles.max_bounces = 4
scene.cycles.use_denoising = False
scene.render.film_transparent = False
scene.render.use_file_extension = False

scene.render.filepath = config["final_render_path"]
bpy.ops.wm.save_as_mainfile(filepath=config["blend_path"], relative_remap=False)
scene.render.filepath = config["render_path"]
bpy.ops.render.render(write_still=True)
print("CHIMERA_BLENDER_RESULT=" + json.dumps({
    "blend_path": config["blend_path"],
    "render_path": config["render_path"],
    "objects_created": len(config["recipe"]["objects"]),
}))
'''


class BlenderConnector(BaseApplicationConnector):
    """Create simple Blender projects and rendered previews using a safe recipe DSL."""

    PRIMITIVES = {"cube", "sphere", "cylinder", "cone", "torus", "plane"}
    MAX_OBJECTS = 20

    def __init__(self, executable: str | Path | None = None):
        self._configured_executable = str(executable) if executable else None
        manifest = ApplicationManifest(
            application_id="blender",
            display_name="Blender 3D",
            vendor="Blender Foundation",
            connector_version="1.1.0",
            supported_surfaces=[IntegrationSurface.CLI, IntegrationSurface.SCRIPTING_EXTENSION],
            actions=[
                ApplicationAction(
                    action_id="inspect_installation",
                    display_name="Inspect Blender Installation",
                    description="Check whether Blender's local executable is available and report its path.",
                    risk_level=ActionRiskLevel.LEVEL_0_OBSERVE,
                    permission="blender.read",
                    arguments_schema={},
                ),
                ApplicationAction(
                    action_id="open_project",
                    display_name="Open a Blender Project",
                    description=(
                        "Open an existing .blend project in the interactive Blender desktop window. "
                        "Requires explicit approval. Blender auto-execution of embedded scripts is disabled."
                    ),
                    risk_level=ActionRiskLevel.LEVEL_2_REVERSIBLE,
                    permission="blender.project.open",
                    arguments_schema={"project_path": "string"},
                    expected_side_effects=["Opens the selected .blend project in Blender"],
                    reversibility="reversible",
                    requires_approval=True,
                ),
                ApplicationAction(
                    action_id="create_scene",
                    display_name="Create and Render a 3D Scene",
                    description=(
                        "Create a Blender .blend project and PNG preview from a bounded JSON recipe. "
                        "Supports cube, sphere, cylinder, cone, torus and plane objects with transforms "
                        "and color RGB, metallic/roughness 0-1, bevel 0-0.25. Optional resolution "
                        "[width,height] 128-2048 and samples 1-32. Uses CPU Cycles and auto framing. "
                        "Requires explicit approval before writing files."
                    ),
                    risk_level=ActionRiskLevel.LEVEL_3_PROTECTED,
                    permission="blender.project.write",
                    arguments_schema={
                        "output_blend_path": "string",
                        "output_render_path": "string",
                        "recipe_json": "string",
                    },
                    expected_side_effects=["Creates a .blend project", "Creates a PNG render preview"],
                    reversibility="reversible",
                    requires_approval=True,
                ),
            ],
            supported_file_extensions=[".blend", ".png", ".obj", ".stl", ".glb", ".gltf"],
            known_limitations=[
                "This first connector creates bounded primitive-based scenes; it is not a general mesh modeller.",
                "Blender must be installed locally; no binary or add-on is downloaded.",
                "The model supplies scene data, never arbitrary Blender Python.",
                "File creation requires explicit operator approval.",
            ],
            preconditions=["Blender executable available on PATH or CHIMERA_BLENDER_EXECUTABLE configured"],
        )
        super().__init__(manifest)

    def _find_executable(self) -> str | None:
        candidates: list[str] = []
        if self._configured_executable:
            candidates.append(self._configured_executable)
        env_value = os.environ.get("CHIMERA_BLENDER_EXECUTABLE")
        if env_value:
            candidates.append(env_value)
        found = shutil.which("blender")
        if found:
            candidates.append(found)
        if os.name == "nt":
            roots = [
                Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Blender Foundation",
                Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Blender Foundation",
            ]
            for root in roots:
                if root.is_dir():
                    candidates.extend(str(path / "blender.exe") for path in sorted(root.glob("Blender *"), reverse=True))
        for raw in candidates:
            path = Path(raw).expanduser()
            if path.is_file():
                return str(path.resolve())
        return None

    def discover(self) -> ApplicationManifest:
        executable = self._find_executable()
        self.manifest.is_installed = executable is not None
        self.manifest.installation_path = str(Path(executable).parent) if executable else None
        self.manifest.metadata["executable"] = executable
        return self.manifest

    @staticmethod
    def _output_path(raw: Any, suffix: str, label: str) -> Path:
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError(f"{label} must be a non-empty absolute path")
        path = Path(raw).expanduser()
        if not path.is_absolute():
            raise ValueError(f"{label} must be an absolute path")
        if path.suffix.lower() != suffix:
            raise ValueError(f"{label} must use the {suffix} extension")
        parent = path.parent.resolve(strict=True)
        if not parent.is_dir():
            raise ValueError(f"{label} parent directory does not exist")
        resolved = parent / path.name
        if resolved.exists() or resolved.is_symlink():
            raise FileExistsError(f"{label} already exists; choose a new filename")
        return resolved

    @classmethod
    def validate_recipe(cls, raw: Any) -> dict[str, Any]:
        if not isinstance(raw, str) or len(raw) > 24_000:
            raise ValueError("recipe_json must be a JSON string no larger than 24,000 characters")
        try:
            recipe = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(f"recipe_json is invalid JSON: {exc.msg}") from None
        if not isinstance(recipe, dict) or set(recipe) - {"title", "objects", "resolution", "samples"}:
            raise ValueError("recipe must contain only title, objects, resolution and samples")
        title = recipe.get("title", "Chimera Scene")
        if not isinstance(title, str) or not title.strip() or len(title) > 80:
            raise ValueError("recipe title must contain 1 to 80 characters")
        objects = recipe.get("objects")
        if not isinstance(objects, list) or not 1 <= len(objects) <= cls.MAX_OBJECTS:
            raise ValueError(f"recipe must contain between 1 and {cls.MAX_OBJECTS} objects")

        resolution = recipe.get("resolution", [1024, 1024])
        if (not isinstance(resolution, list) or len(resolution) != 2
                or any(type(n) is not int or not 128 <= n <= 2048 for n in resolution)):
            raise ValueError("resolution must be two integers from 128 to 2048")
        samples = recipe.get("samples", 8)
        if type(samples) is not int or not 1 <= samples <= 32:
            raise ValueError("samples must be an integer from 1 to 32")
        normalized = []
        names: set[str] = set()
        for index, item in enumerate(objects):
            if not isinstance(item, dict):
                raise ValueError(f"objects[{index}] must be an object")
            allowed = {"name", "type", "location", "rotation", "scale", "color", "metallic", "roughness", "bevel"}
            if set(item) - allowed:
                raise ValueError(f"objects[{index}] contains unsupported properties")
            name = item.get("name", f"Object_{index + 1}")
            kind = item.get("type")
            if not isinstance(name, str) or not name.strip() or len(name) > 48:
                raise ValueError(f"objects[{index}].name must contain 1 to 48 characters")
            if any(not (ch.isalnum() or ch in " _-") for ch in name):
                raise ValueError(f"objects[{index}].name may contain only letters, numbers, spaces, _ and -")
            if len(name.encode("utf-8")) > 63:
                raise ValueError("Blender object names must fit within 63 UTF-8 bytes")
            if name in names:
                raise ValueError(f"duplicate object name: {name}")
            names.add(name)
            if not isinstance(kind, str) or kind not in cls.PRIMITIVES:
                raise ValueError(f"objects[{index}].type must be one of {sorted(cls.PRIMITIVES)}")

            def vector(field: str, default: tuple[float, float, float], low: float, high: float) -> list[float]:
                value = item.get(field, list(default))
                if not isinstance(value, (list, tuple)) or len(value) != 3:
                    raise ValueError(f"objects[{index}].{field} must contain exactly 3 numbers")
                result = []
                for component in value:
                    if isinstance(component, bool) or not isinstance(component, (int, float)):
                        raise ValueError(f"objects[{index}].{field} must contain finite numbers")
                    number = float(component) if low <= component <= high else math.inf
                    if not math.isfinite(number) or number < low or number > high:
                        raise ValueError(f"objects[{index}].{field} values must be between {low} and {high}")
                    result.append(number)
                return result

            location = vector("location", (0.0, 0.0, 0.0), -100.0, 100.0)
            rotation = vector("rotation", (0.0, 0.0, 0.0), -6.2832, 6.2832)
            scale = vector("scale", (1.0, 1.0, 1.0), 0.01, 20.0)
            color = vector("color", (0.75, 0.35, 0.15), 0.0, 1.0)
            surface = {}
            for field, default, upper in (("metallic", 0.0, 1.0), ("roughness", 0.45, 1.0),
                                          ("bevel", 0.0, 0.25)):
                value = item.get(field, default)
                if type(value) not in (int, float) or not 0 <= value <= upper:
                    raise ValueError(f"objects[{index}].{field} must be between 0 and {upper}")
                surface[field] = float(value)
            normalized.append({
                **surface,
                "name": name, "type": kind, "location": location,
                "rotation": rotation, "scale": scale, "color": color,
            })
        return {"title": title, "objects": normalized, "resolution": resolution, "samples": samples}

    def execute_action(self, action_id: str, arguments: dict[str, Any], approved: bool = False) -> dict[str, Any]:
        if action_id == "inspect_installation":
            manifest = self.discover()
            return {
                "status": "completed",
                "installed": manifest.is_installed,
                "executable": manifest.metadata.get("executable"),
            }
        if action_id == "open_project":
            if not approved:
                return {"status": "awaiting_approval", "permission": "blender.project.open"}
            manifest = self.discover()
            executable = manifest.metadata.get("executable")
            if not executable:
                return {
                    "status": "unavailable",
                    "error": "Blender executable was not found; configure CHIMERA_BLENDER_EXECUTABLE.",
                }
            raw_path = arguments.get("project_path")
            if not isinstance(raw_path, str) or not raw_path.strip():
                return {"status": "failed", "error": "project_path must be a non-empty absolute path"}
            project_path = Path(raw_path).expanduser()
            if not project_path.is_absolute() or project_path.suffix.casefold() != ".blend":
                return {"status": "failed", "error": "project_path must be an absolute .blend path"}
            try:
                project_path = project_path.resolve(strict=True)
            except OSError as exc:
                return {"status": "failed", "error": f"project file is unavailable: {exc}"}
            if not project_path.is_file():
                return {"status": "failed", "error": "project_path must point to an existing .blend file"}
            try:
                process = subprocess.Popen(
                    [executable, "--disable-autoexec", str(project_path)],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    shell=False,
                    close_fds=True,
                )
            except OSError as exc:
                return {"status": "failed", "error": f"Blender could not open the project: {exc}"}
            return {
                "status": "completed",
                "launched": True,
                "pid": process.pid,
                "project_path": str(project_path),
                "autoexec_disabled": True,
            }
        if action_id != "create_scene":
            return {"status": "failed", "error": f"Unsupported Blender action: {action_id}"}
        if not approved:
            return {"status": "awaiting_approval", "permission": "blender.project.write"}

        try:
            manifest = self.discover()
            executable = manifest.metadata.get("executable")
            if not executable:
                return {"status": "unavailable", "error": "Blender executable was not found; configure CHIMERA_BLENDER_EXECUTABLE."}
            recipe = self.validate_recipe(arguments.get("recipe_json"))
            blend_path = self._output_path(arguments.get("output_blend_path"), ".blend", "output_blend_path")
            render_path = self._output_path(arguments.get("output_render_path"), ".png", "output_render_path")
            if blend_path == render_path:
                raise ValueError("project and render paths must be different")

            from .blender_evidence import inspect_png, inspect_project

            with tempfile.TemporaryDirectory(prefix="chimera-scene-") as folder:
                staging = Path(folder)
                project = staging / "scene.blend"
                preview = staging / "preview.png"
                config = {
                    "blend_path": str(project), "render_path": str(preview),
                    "final_render_path": str(render_path),
                    "recipe": recipe, "resolution": recipe["resolution"],
                }
                config_path = staging / "config.json"
                script = staging / "build.py"
                config_path.write_text(json.dumps(config), encoding="utf-8")
                script.write_text(_BLENDER_SCRIPT, encoding="utf-8")
                completed = subprocess.run(
                    [executable, "--background", "--factory-startup", "--disable-autoexec",
                     "--python-exit-code", "1", "--python", str(script), "--", "--config", str(config_path)],
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                    timeout=180, shell=False, check=False,
                )
                if completed.returncode:
                    return {"status": "failed", "error": f"Blender exited with code {completed.returncode}",
                            "stderr": (completed.stderr or "")[-3000:], "stdout": (completed.stdout or "")[-1500:]}
                evidence = inspect_project(executable, project, recipe)
                evidence["preview_sha256"] = inspect_png(preview, recipe["resolution"])
                evidence["recipe_sha256"] = self._recipe_digest(recipe)
                # Exclusive creation also handles conflicts arising during render.
                published = []
                try:
                    for source, destination in ((project, blend_path), (preview, render_path)):
                        with source.open("rb") as incoming, destination.open("xb") as outgoing:
                            published.append((destination, os.fstat(outgoing.fileno())))
                            shutil.copyfileobj(incoming, outgoing)
                except OSError:
                    for path, original in published:
                        try:
                            if os.path.samestat(original, path.lstat()):
                                path.unlink()
                        except OSError:
                            pass
                    raise
            return {
                "status": "completed", "verified": True, "evidence": evidence,
                "project_path": str(blend_path), "render_path": str(render_path),
                "objects_created": len(recipe["objects"]),
                "render_resolution": recipe["resolution"],
                "execution": "local_blender_background",
            }
        except subprocess.TimeoutExpired:
            return {"status": "failed", "error": "Blender build or independent inspection timed out"}
        except (ValueError, OSError, KeyError, TypeError) as exc:
            return {"status": "failed", "error": str(exc)}

    @staticmethod
    def _recipe_digest(recipe):
        return hashlib.sha256(json.dumps(recipe, sort_keys=True).encode()).hexdigest()

    def verify_action(self, action_id, arguments, execution):
        """Recheck the published pair against evidence from the private inspection."""
        from .blender_evidence import fingerprint, inspect_png
        from ...action_verification import VerificationResult

        verifier = "application.blender.create_scene.postcondition"
        if action_id != "create_scene":
            return VerificationResult("unknown", "application.blender.no_contract", {},
                                      "No independent check for this Blender action")
        data = execution.get("data") or {}
        observed = data.get("evidence")
        if not isinstance(observed, dict) or not observed.get("camera_bounds_checked"):
            return VerificationResult("unknown", verifier, {}, "Missing project inspection")
        try:
            recipe = self.validate_recipe(arguments["recipe_json"])
            project = Path(arguments["output_blend_path"]).expanduser()
            preview = Path(arguments["output_render_path"]).expanduser()
            for path, key in ((project, "project_path"), (preview, "render_path")):
                if not path.is_absolute() or path.parent.resolve(strict=True) / path.name != Path(data[key]):
                    raise ValueError("Output path mismatch")
            if (observed["recipe_sha256"] != self._recipe_digest(recipe)
                    or observed["mesh_count"] != len(recipe["objects"])
                    or observed["project_sha256"] != fingerprint(project, 64_000_000)
                    or observed["preview_sha256"] != inspect_png(preview, recipe["resolution"])):
                raise ValueError("Blender artifact or recipe changed since inspection")
        except (ValueError, OSError, TypeError, KeyError) as exc:
            return VerificationResult("failed", verifier, {}, str(exc)[:400])
        return VerificationResult("verified", verifier, dict(observed))
