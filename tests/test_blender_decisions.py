import json
import tempfile
import unittest
from pathlib import Path

from chimera.providers.blender_decisions import PREFIX, SCENE, scene_choice
from chimera.providers.errors import ProviderMalformedResponseError, ProviderCapabilityError


class SceneDecisions(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.system = {"role": "system", "content": PREFIX + json.dumps(
            {"active_workspace": folder.name, "mode": "build"})}
        self.user = {"role": "user", "content": "Render a red ball in Blender."}
        self.tools = [{"function": {"name": SCENE}}]

    def select(self, *extra, model="qwen2.5:0.5b"):
        return scene_choice(model, [self.system, self.user, *extra], self.tools)

    def test_paths_and_recipe_are_bounded(self):
        result = self.select().decode({"content": '{"type":"sphere","color":"red"}'})
        args = result["tool_calls"][0]["function"]["arguments"]
        self.assertEqual(Path(args["output_blend_path"]), self.root / "red-sphere.blend")
        self.assertEqual(Path(args["output_render_path"]), self.root / "red-sphere.png")
        self.assertEqual(json.loads(args["recipe_json"])["objects"][0]["color"], [1, 0, 0])
        self.assertFalse(any(self.root.iterdir()))

    def test_wrong_scene_or_extra_fields_never_dispatch(self):
        for body in ('{"type":"cube","color":"red"}', '{"type":"sphere","color":"blue"}',
                     '{"type":"sphere","color":"red","path":"other.blend"}', '{}'):
            with self.assertRaises(ProviderMalformedResponseError):
                self.select().decode({"content": body})

    def test_scope(self):
        self.assertIsNone(self.select(model="gemma4:31b"))
        self.assertIsNone(scene_choice("qwen2.5:0.5b", [self.system, self.user], []))
        self.assertIsNone(scene_choice("qwen2.5:0.5b", [self.user], self.tools))
        self.user["content"] = "Render a red ball in Blender and open the project"
        self.assertIsNone(self.select())

    def test_no_second_render(self):
        evidence = {"execution_status": "completed", "verification": {"status": "verified"}}
        result = {"role": "tool", "tool_name": SCENE, "content": json.dumps(evidence)}
        self.assertEqual(self.select(result).schema()["required"], ["message"])
        evidence["verification"]["status"] = "failed"
        result["content"] = json.dumps(evidence)
        with self.assertRaises(ProviderCapabilityError):
            self.select(result)

    def test_pair_requires_exact_order_relation_and_fields(self):
        self.user["content"] = "Please render a red ball to the left of a blue box in Blender!"
        choice = self.select()
        body = dict(type="sphere", color="red", relation="left of", second_type="cube",
                    second_color="blue")
        self.assertEqual(choice.proposal(), body)
        schema = choice.schema()
        self.assertEqual({key: field["enum"] for key, field in schema["properties"].items()},
                         {key: [value] for key, value in body.items()})
        for delta in (dict(relation="right of"), dict(second_color="red"),
                      dict(type="cube", second_type="sphere"), dict(path="other.blend")):
            with self.assertRaises(ProviderMalformedResponseError):
                choice.decode({"content": json.dumps(body | delta)})
        self.assertFalse(any(self.root.iterdir()))

    def test_duplicate_objects_and_occupied_filenames(self):
        self.user["content"] = "Make a green cone above a green cone in Blender"
        stem = "green-cone-above-green-cone"
        for suffix in (".png", "-2.blend"):
            (self.root / (stem + suffix)).write_bytes(b"existing")
        choice = self.select()
        result = choice.decode({"content": json.dumps(choice.proposal())})
        args = result["tool_calls"][0]["function"]["arguments"]
        self.assertEqual(Path(args["output_blend_path"]), self.root / (stem + "-3.blend"))
        self.assertEqual(Path(args["output_render_path"]), self.root / (stem + "-3.png"))
        objects = json.loads(args["recipe_json"])["objects"]
        self.assertEqual(len({obj["name"] for obj in objects}), 2)
        self.assertEqual([p.read_bytes() for p in self.root.iterdir()], [b"existing"] * 2)

    def test_unhandled_requests_stay_on_general_route(self):
        for extra in ("above a purple cone", "above a red car", "behind a red cone",
                      "below a red cone and a white ring", "below a red cone then save"):
            self.user["content"] = f"Render a blue sphere {extra} in Blender"
            self.assertIsNone(self.select())
