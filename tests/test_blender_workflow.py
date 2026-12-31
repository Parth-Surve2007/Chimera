"""Opt-in end-to-end acceptance using a scripted planner and real applications."""
import json
import os
import tempfile
import unittest
from pathlib import Path

from chimera.agent_runtime import AgentRuntime, AgentSessionStore


SCENE = "application.blender.create_scene"
XLSX = "workspace.create_workbook"
PDF = "workspace.create_pdf"
PPTX = "workspace.create_presentation"


def gate_recipe():
    """A compact parking gate assembly with a raised barrier and two sensors."""
    objects = []
    def add(name, shape, position, scale, color, rotation=(0, 0, 0), **surface):
        objects.append(dict(name=name, type=shape, location=position, scale=scale,
                            rotation=rotation, color=color, **surface))

    dark = (0.035, 0.055, 0.085)
    yellow = (1.0, 0.52, 0.025)
    white = (0.9, 0.91, 0.93)
    add("Base", "cube", [0, 0, -0.17], [4.4, 2.7, 0.15], dark, bevel=0.12)
    for x in (-2.15, 2.15):
        add("Lane L" if x < 0 else "Lane R", "cube", [x, 0, 0], [.05, 2.5, .014], white)
    add("Cabinet", "cube", [-2.9, 0, 1.15], [.53, .55, 1.15], yellow, bevel=.12)
    add("Cap", "cube", [-2.9, 0, 2.32], [.56, .58, .085], dark, bevel=.12)
    add("Panel", "cube", [-2.9, -.57, 1.18], [.45, .045, .31], dark, bevel=.1)
    for x in (-3.12, -2.68):
        add("Sensor L" if x < -2.9 else "Sensor R", "cylinder", [x, -.67, 1.18],
            [.155, .155, .11], [.5, .62, .77], [1.5708, 0, 0], metallic=.8)
    add("Pivot", "cylinder", [-2.9, -.66, 2.0], [.3, .3, .17], dark, [1.5708, 0, 0])
    add("Arm", "cube", [.1, -.83, 2.45], [3.03, .08, .135], white, [0, -.14889, 0], bevel=.07)
    for index in range(6):
        add(f"Reflector {index}", "cube", [-2.4 + index, -.92, 2.075 + index * .15],
            [.22, .014, .136], [.9, .035, .02], [0, -.14889, 0])
    return {"title": "Gate assembly", "objects": objects, "resolution": [768, 512], "samples": 16}


def call(tool, **arguments):
    return dict(type="tool_call", tool=tool, arguments=arguments)


class GatePlan:
    def __init__(self, root):
        self.scene_args = dict(output_blend_path=str(root / "gate.blend"),
                               output_render_path=str(root / "gate.png"),
                               recipe_json=json.dumps(gate_recipe()))
        self.actions = self.workflow()

    def workflow(self):
        yield call("agent.plan_write", steps=[
            dict(key="scene", description="Render a gate assembly", allowed_tools=[SCENE], depends_on=[]),
            dict(key="inventory", description="List scene components", allowed_tools=[XLSX],
                 depends_on=["scene"]),
            dict(key="report", description="Report measured scene evidence", allowed_tools=[PDF],
                 depends_on=["scene", "inventory"]),
            dict(key="slides", description="Present the verified render and counts", allowed_tools=[PPTX],
                 depends_on=["scene", "inventory", "report"]),
        ])
        for key, tool in (("scene", SCENE), ("inventory", XLSX), ("report", PDF), ("slides", PPTX)):
            yield call("agent.plan_step_update", step_key=key, status="in_progress")
            if key == "scene":
                yield call(tool, **self.scene_args)
            elif key == "inventory":
                inventory = {"sheets": [{
                    "name": "Assembly", "headers": ["Component", "Geometry", "Count"],
                    "rows": [[obj["name"], obj["type"], 1] for obj in gate_recipe()["objects"]],
                    "totals": ["Count"],
                }]}
                yield call(tool, path="parts.xlsx", recipe_json=json.dumps(inventory))
            elif key == "report":
                yield call(tool, path="report.pdf", title="Gate assembly", content=self.summary)
            else:
                from collections import Counter
                counts = Counter(obj["type"] for obj in gate_recipe()["objects"])
                deck = {"title": "Gate assembly", "slides": [
                    {"title": "Render and inventory", "points": [
                        f"{self.mesh_count} meshes reopened in Blender",
                        f"{self.row_count} entries in the Excel inventory"],
                     "image": {"path": "gate.png", "sha256": self.preview_sha256}},
                    {"title": "Geometry by type", "bars": [[k, v] for k, v in counts.items()]},
                ]}
                yield call(tool, path="review.pptx", recipe_json=json.dumps(deck))
            yield call("agent.plan_read")
            evidence = self.latest["result"]["execution_evidence"][-1]
            assert evidence["tool"] == tool and evidence["verification"]["status"] == "verified"
            if key == "scene":
                proof = evidence["verification"]["evidence"]
                self.summary = (f"Blender {proof['blender_version']} reopened {proof['mesh_count']} meshes. "
                                f"Preview fingerprint starts with {proof['preview_sha256'][:16]}.")
                self.mesh_count = proof["mesh_count"]
                self.preview_sha256 = proof["preview_sha256"]
            elif key == "inventory":
                proof = evidence["verification"]["evidence"]
                self.row_count = proof["data_rows"]
                assert self.mesh_count == self.row_count
                self.summary += (f" The inventory lists {proof['data_rows']} components. "
                                 f"Workbook fingerprint starts with {proof['sha256'][:16]}.")
            yield call("agent.plan_step_update", step_key=key, status="completed",
                       evidence_step_ids=[evidence["step_id"]], note="Inspected saved output")
        yield {"type": "message", "content": "Scene, inventory, report and slides verified."}

    def decide(self, messages, catalog, session=None):
        self.latest = next((json.loads(m.content) for m in reversed(messages) if m.role == "tool"), None)
        return next(self.actions)


@unittest.skipUnless(os.getenv("CHIMERA_TEST_BLENDER") == "1", "requires installed Blender")
class BlenderWorkflowTest(unittest.TestCase):
    def test_scene_to_report(self):
        import hashlib
        from pypdf import PdfReader
        from openpyxl import load_workbook
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            runtime = AgentRuntime(AgentSessionStore(root / "run.db"), GatePlan(root))
            session = runtime.create_session(root, mode="build")
            pending = runtime.send(session, "Create a parking gate in Blender, an Excel inventory, a PDF report and PowerPoint slides.")
            self.assertEqual(pending.get("tool"), SCENE, pending)
            self.assertFalse((root / "gate.blend").exists())
            pending = runtime.approve_pending(session, True)
            self.assertEqual(pending.get("tool"), XLSX, pending)
            self.assertFalse((root / "parts.xlsx").exists())
            pending = runtime.approve_pending(session, True)
            self.assertEqual(pending.get("tool"), PDF, pending)
            self.assertFalse((root / "report.pdf").exists())
            pending = runtime.approve_pending(session, True)
            self.assertEqual(pending.get("tool"), PPTX, pending)
            self.assertFalse((root / "review.pptx").exists())
            result = runtime.approve_pending(session, True)
            self.assertEqual(result["status"], "completed", result)
            task = runtime.task_store.latest_for_session(session)
            self.assertEqual(task.status, "completed")
            plan = runtime.task_store.read_plan(task.task_id)["plan"]
            self.assertEqual([s["status"] for s in plan["steps"]], ["completed"] * 4)
            text = PdfReader(root / "report.pdf").pages[0].extract_text()
            self.assertIn("16 meshes", text)
            workbook = root / "parts.xlsx"
            self.assertEqual(load_workbook(workbook, data_only=True)["Assembly"]["C18"].value, 16)
            self.assertIn(hashlib.sha256(workbook.read_bytes()).hexdigest()[:16], text)
            self.assertIn(hashlib.sha256((root / "gate.png").read_bytes()).hexdigest()[:16], text)
            from pptx import Presentation
            from pptx.enum.shapes import MSO_SHAPE_TYPE
            deck = Presentation(root / "review.pptx")
            self.assertEqual(len(deck.slides), 3)
            images = [s.image.blob for s in deck.slides[1].shapes if s.shape_type == MSO_SHAPE_TYPE.PICTURE]
            self.assertEqual(images, [(root / "gate.png").read_bytes()])
            self.assertIn("16 entries in the Excel inventory",
                          [s.text for s in deck.slides[1].shapes if s.has_text_frame])
