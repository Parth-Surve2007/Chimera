import json
import unittest
from unittest.mock import patch

from chimera.providers.adapters.ollama_adapter import OllamaAdapter
from chimera.providers.normalization import normalize_messages


def render(*entries):
    messages = [{"role": "user", "content": "Draw a house in Paint"}]
    messages.extend({"role": "tool", "content": json.dumps(item)} for item in entries)
    return OllamaAdapter._format_messages(tuple(normalize_messages(messages)))


def desktop():
    element = dict(session_id="app", parent=42, process_id=7, observation_generation=2,
                   enabled=True, offscreen=False, name="toolbar", control_type="Button",
                   rectangle=dict(left=0, top=0, right=32, bottom=32))
    elements = [dict(element, reference_id=f"id{i}") for i in range(250)]
    elements[-1].update(name="Canvas", control_type="Pane", reference_id="canvas")
    items = dict(session_id="app", selected_window={"hwnd": 42, "pid": 7}, generation=2,
                 backend="uia", elements=elements, element_count=len(elements))
    return dict(tool="computer.inspect_elements", arguments={"session_id": "app"},
                status="completed", result={"items": items}, verification={"status": "verified"})


class ObservationTests(unittest.TestCase):
    def test_errors_and_recovery_reach_local_model(self):
        event = dict(tool="workspace.edit_file", status="blocked", error="file changed",
                     result={"status": "success"}, recovery={"kind": "stale_edit"})
        data = json.loads(render(event)[-1]["content"])
        self.assertEqual(data["execution_status"], "blocked")
        self.assertEqual(data["error"], "file changed")
        self.assertEqual(data["recovery"]["kind"], "stale_edit")

    def test_rank_canvas_without_changing_evidence(self):
        event = desktop()
        text = render(event)[-1]["content"]
        view = json.loads(text)["result"]["items"]
        self.assertEqual(view["controls"][0]["reference_id"], "canvas")
        self.assertEqual(view["omitted"], 238)
        self.assertLess(len(text), len(json.dumps(event)) // 10)
        self.assertEqual(len(event["result"]["items"]["elements"]), 250)

    def test_stale_failed_or_mismatched_references_are_removed(self):
        for changes in ({"process_id": 90}, {"parent": 100}, {"enabled": False},
                        {"offscreen": True}, {"session_id": "other"}, {"observation_generation": 1}):
            event = desktop()
            event["result"]["items"]["elements"][-1].update(changes)
            self.assertNotIn('"canvas"', render(event)[-1]["content"])
        event = desktop()
        prior = render(event, {"tool": "computer.visual_action", "result": {}})
        self.assertNotIn('"canvas"', prior[2]["content"])
        event["verification"]["status"] = "failed"
        self.assertTrue(json.loads(render(event)[-1]["content"])["result"]["items"]["refresh_required"])

    def test_failed_capture_cannot_supply_image(self):
        event = dict(tool="computer.screenshot", status="completed", result={"status": "completed"},
                     verification={"status": "failed"})
        with patch.object(OllamaAdapter, "_screenshot_image", return_value="invalid"):
            self.assertFalse(any("images" in item for item in render(event)))

    def test_plain_response_still_compatible(self):
        self.assertEqual(json.loads(render({"tool": "demo", "result": {"ok": True}})[-1]["content"]),
                         {"ok": True})
