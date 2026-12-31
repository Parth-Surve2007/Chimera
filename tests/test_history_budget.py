import copy
import json
import unittest

from chimera.providers.adapters.ollama_adapter import OllamaAdapter
from chimera.providers.normalization import normalize_messages
from chimera.providers.observation_context import compact_history


def call(name, path, text, **overrides):
    event = {"tool": name, "invocation_id": path, "status": "completed",
             "arguments": {"path": path, "content": text},
             "result": {"bytes": len(text)}, "verification": {"status": "verified"}}
    event.update(overrides)
    return {"role": "tool", "content": json.dumps(event)}


def history(**overrides):
    original = [{"role": "system", "content": "Never overwrite files."},
                {"role": "user", "content": "Create two notes."},
                call("workspace.create_file", "one.txt", "नमस्ते" * 2000, **overrides),
                call("workspace.create_file", "two.txt", "second")]
    return OllamaAdapter._format_messages(tuple(normalize_messages(original)))


class HistoryTests(unittest.TestCase):
    def test_preserves_instructions_target_newest_result_and_source(self):
        original = history()
        frozen = copy.deepcopy(original)
        small = compact_history(original, [], 4096)
        self.assertEqual(original, frozen)
        self.assertEqual(small[:2], original[:2])
        self.assertEqual(small[-2:], original[-2:])
        self.assertEqual(small[2]["tool_calls"][0]["function"]["arguments"], {"path": "one.txt"})
        self.assertTrue(json.loads(small[3]["content"])["history_only"])
        self.assertLess(len(json.dumps(small)), len(json.dumps(original)) // 10)
        self.assertEqual(compact_history(original, [], 128000), original)

    def test_failure_uncertainty_and_untrusted_payloads_are_not_rewritten(self):
        for fields in ({"status": "failed"}, {"verification": {"status": "unknown"}},
                       {"verification": None, "result": {"execution_status": "completed",
                                                         "verification": {"status": "verified"}}},
                       {"verification": None, "result": '{"execution_status":"completed"}'}):
            raw = history(**fields)
            self.assertEqual(compact_history(raw, [], 4096), raw)

    def test_latest_tool_and_image_are_never_trimmed(self):
        raw = history()[:-2]
        raw.append({"role": "user", "images": ["base64-image"], "content": "Image"})
        self.assertEqual(compact_history(raw, [], 4096), raw)
