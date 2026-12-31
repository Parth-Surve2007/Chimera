"""Verify what a local model actually sees and what the runtime accepts."""
import unittest

from chimera.agent_runtime import AgentRuntime
from chimera.providers.tool_schemas import openai_tool
from chimera.tools import OPERATIONS


def parameters(name):
    op = "computer." + name
    return openai_tool({"id": op, **OPERATIONS[op]})["function"]["parameters"]


class DesktopContracts(unittest.TestCase):
    def check_call(self, name, **args):
        schema = parameters(name)
        self.assertTrue(set(schema["required"]) <= args.keys())
        self.assertTrue(args.keys() <= schema["properties"].keys())
        AgentRuntime._validate_arguments("computer." + name, args)

    def test_visual_action_alternatives(self):
        base = dict(session_id="s", reference_id="target")
        point = [0.3, 0.7]
        for action, args in (
            ("type_text", {"text": "Hello"}),
            ("click", {"points": [point], "expected_state": {"property": "selected", "value": True}}),
            ("scroll", {"points": [point]}),
            ("stroke", {"points": [point, point]}),
            ("multi_stroke", {"strokes": [[point, point]]}),
            ("press_key", {"key": "enter"}),
        ):
            with self.subTest(action=action):
                self.check_call("visual_action", **base, action=action, **args)
        props = parameters("visual_action")["properties"]
        self.assertIn("multi_stroke", props["action"]["enum"])
        self.assertEqual(props["strokes"]["items"]["items"]["items"]["minimum"], 0.02)
        with self.assertRaises(ValueError):
            self.check_call("visual_action", **base, action="click", points=[[0, 0]])

    def test_click_token_and_pixel_are_mutually_exclusive(self):
        base = dict(session_id="s", window_id=12, snapshot_ref="ref")
        for op in ("cua_click", "cua_click_foreground"):
            self.check_call(op, **base, element_token="button")
            self.check_call(op, **base, x=30, y=50)
            with self.assertRaises(ValueError):
                self.check_call(op, **base, element_token="button", x=30, y=50)

    def test_draw_retry_requires_exact_timing(self):
        base = dict(session_id="s", window_id=12, snapshot_ref="ref",
                    canvas_element_token="canvas", strokes=[[[0.2, 0.2], [0.8, 0.8]]])
        self.check_call("cua_draw_path", **base)
        self.check_call("cua_draw_path_foreground", **base, duration_ms=120, steps=5)
        self.assertEqual(set(parameters("cua_draw_path_foreground")["required"]) - base.keys(),
                         {"duration_ms", "steps"})

    def test_optional_controls_are_optional(self):
        self.check_call("scroll_element", session_id="s", reference_id="t", direction="up", amount="line")
        for name in ("command_status", "stop_command"):
            self.check_call(name, command_session_id="job")
