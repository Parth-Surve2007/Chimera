import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from chimera.action_verification import ActionVerifier
from chimera.applications.connectors.blender_connector import BlenderConnector
from chimera.applications.connectors.blender_evidence import inspect_png


class BlenderEvidenceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.project = self.root / "example.blend"
        self.preview = self.root / "preview.png"
        self.recipe = {
            "resolution": [400, 256], "samples": 4,
            "objects": [
                {"name": shape, "type": shape, "location": [20 + 2.6 * (i % 3), 3 * (i // 3), 0],
                 "color": [0.05, 0.2 + i / 10, 0.9], "metallic": 0.5, "roughness": 0.35,
                 "bevel": 0.08 if shape == "cube" else 0}
                for i, shape in enumerate(sorted(BlenderConnector.PRIMITIVES))
            ],
        }
        self.args = {"output_blend_path": str(self.project), "output_render_path": str(self.preview),
                     "recipe_json": json.dumps(self.recipe)}
        self.connector = BlenderConnector()

    def verify(self, result):
        return ActionVerifier().verify("application.blender.create_scene", self.args,
            {"status": "completed", "data": result}, connector=self.connector, action_id="create_scene")

    def test_validated_bounds(self):
        for field, value in (("resolution", [0, 100]), ("samples", True), ("samples", 33)):
            with self.assertRaises(ValueError):
                self.connector.validate_recipe(json.dumps(dict(self.recipe, **{field: value})))
        for field, value in (("bevel", 1), ("metallic", -1), ("roughness", False)):
            obj = dict(self.recipe["objects"][0], **{field: value})
            with self.assertRaises(ValueError):
                self.connector.validate_recipe(json.dumps({"objects": [obj]}))

    def test_nonempty_bytes_do_not_count_as_inspection(self):
        self.assertEqual(self.verify({"verified": True}).status, "unknown")
        self.preview.write_bytes(b"fake preview")
        with self.assertRaises(OSError):
            inspect_png(self.preview, [400, 256])
        Image.new("RGB", (400, 256)).save(self.preview)
        with self.assertRaises(ValueError):
            inspect_png(self.preview, [400, 256])

    def test_render_failure_cannot_publish_partial_project(self):
        def fail(command, **kwargs):
            config = json.loads(Path(command[-1]).read_text(encoding="utf-8"))
            Path(config["blend_path"]).write_bytes(b"partial")
            return type("Failed", (), dict(returncode=1, stdout="", stderr="failed"))()
        with patch.object(self.connector, "_find_executable", return_value="demo"), \
             patch("subprocess.run", side_effect=fail):
            result = self.connector.execute_action("create_scene", self.args, approved=True)
        self.assertEqual(result["status"], "failed")
        self.assertFalse(self.project.exists())
        self.assertFalse(self.preview.exists())

    @unittest.skipUnless(os.getenv("CHIMERA_TEST_BLENDER") == "1", "opt-in real Blender acceptance")
    def test_actual_blender_project_and_tamper_detection(self):
        result = self.connector.execute_action("create_scene", self.args, approved=True)
        self.assertEqual(result["status"], "completed", result)
        self.assertEqual(self.verify(result).status, "verified")
        self.preview.write_bytes(b"changed")
        self.assertEqual(self.verify(result).status, "failed")
