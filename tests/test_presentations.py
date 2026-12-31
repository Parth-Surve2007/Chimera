import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image
from pptx import Presentation

from chimera.action_verification import ActionVerifier
from chimera.agent_runtime import AgentRuntime, AgentSessionStore
from chimera.presentations import inspect_deck
from chimera.tools import WorkspaceTools


class PresentationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.tools = WorkspaceTools(self.root, self.root / "out")
        self.output = self.root / "gate.pptx"
        self.photo = self.root / "gate.png"
        Image.new("RGB", (240, 120), "teal").save(self.photo)
        self.digest = hashlib.sha256(self.photo.read_bytes()).hexdigest()
        self.recipe = {"title": "Gate", "subtitle": "Lab review", "slides": [
            {"title": "Assembly", "points": ["Servo", "Sensor"],
             "image": {"path": self.photo.name, "sha256": self.digest}},
            {"title": "Units", "bars": [["Servo", 1], ["Indicator", 2], ["Spare", 0]]},
            {"title": "Notes", "points": ["अभ्यास", "Cost ₹150"]},
        ]}

    def args(self):
        return {"path": self.output.name, "recipe_json": json.dumps(self.recipe)}

    def test_round_trip_and_changed_output(self):
        result = self.tools.run("create_presentation", self.args(), approved=True)
        self.assertEqual(result.status, "completed", result.error)
        self.assertEqual(result.data["image_sha256"], [self.digest])
        self.assertEqual(result.data["slides"], 4)
        def verify():
            return ActionVerifier().verify("workspace.create_presentation", self.args(),
                {"status": "completed", "data": result.data}, workspace=self.root)
        self.assertEqual(verify().status, "verified")
        deck = Presentation(self.output)
        deck.slides[1].shapes[0].text = "Changed"
        deck.save(self.output)
        self.assertEqual(verify().status, "failed")
        with self.assertRaisesRegex(ValueError, "mismatch"):
            inspect_deck(self.output.read_bytes(), self.recipe)
        before = self.output.read_bytes()
        self.assertEqual(self.tools.run("create_presentation", self.args(), approved=True).status, "failed")
        self.assertEqual(self.output.read_bytes(), before)

    def test_altered_bar_width_is_detected(self):
        self.tools.run("create_presentation", self.args(), approved=True)
        deck = Presentation(self.output)
        bar = next(s for s in deck.slides[2].shapes if s.name.startswith("Rectangle")
                   and str(s.fill.fore_color.rgb) == "04766F")
        bar.width //= 2
        deck.save(self.output)
        with self.assertRaisesRegex(ValueError, "Bar widths"):
            inspect_deck(self.output.read_bytes(), self.recipe)

    def test_invalid_requests_do_not_reach_approval(self):
        for path in ("../gate.pptx", "gate.xlsx", "/gate.pptx", "x:y.pptx"):
            result = self.tools.run("create_presentation", dict(self.args(), path=path))
            self.assertEqual(result.status, "failed", path)
        for slide in ({"points": []}, {"bars": [["Bad", -1], ["B", 2]]},
                      {"bars": [["A", True], ["B", 1]]}, {"points": ["a" * 101]},
                      {"points": ["a"], "image": {"path": "../gate.png", "sha256": self.digest}}):
            self.recipe["slides"] = [dict(slide, title="Check")]
            self.assertEqual(self.tools.run("create_presentation", self.args()).status, "failed")
        self.assertFalse(self.output.exists())

    def request(self):
        args = self.args()
        class Planner:
            def decide(self, messages, catalog, **kwargs):
                if "workspace.create_presentation" not in {t["id"] for t in catalog["tools"]}:
                    raise AssertionError("PowerPoint tool unavailable")
                return {"type": "tool_call", "tool": "workspace.create_presentation", "arguments": args}
        self.runtime = AgentRuntime(AgentSessionStore(self.root / "state.db"), Planner())
        self.sid = self.runtime.create_session(self.root, mode="build")
        result = self.runtime.send(self.sid, "Create a PowerPoint presentation named gate.pptx")
        self.assertEqual(result["status"], "awaiting_approval", result)
        self.assertFalse(self.output.exists())

    def test_pdf_and_slides_request_continues_after_first_output(self):
        self.assertFalse(AgentRuntime._is_terminal_file_creation_request("Create a PDF and slides"))
        self.assertTrue(AgentRuntime._is_terminal_file_creation_request("Create PowerPoint slides named gate.pptx"))

    def test_runtime_approval_and_verification(self):
        self.request()
        response = self.runtime.approve_pending(self.sid, True)
        self.assertEqual(response["status"], "completed", response)
        self.assertEqual(response["verification"]["postcondition"]["status"], "verified")
        self.assertTrue(self.output.is_file())

    def test_changed_image_after_review_blocks_publication(self):
        self.request()
        Image.new("RGB", (90, 50), "red").save(self.photo)
        response = self.runtime.approve_pending(self.sid, True)
        self.assertEqual(response["status"], "failed", response)
        self.assertIn("changed", response["error"])
        self.assertFalse(self.output.exists())
