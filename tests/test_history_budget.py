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

    def test_image_allowance_and_tool_cost_can_trigger_compaction(self):
        raw = history()
        raw[2]["tool_calls"][0]["function"]["arguments"]["content"] = "a" * 10500
        self.assertEqual(compact_history(raw, [], 4096), raw)
        image = {"role": "user", "images": ["A" * 100000], "content": "Inspect"}
        for messages, tools in [(raw + [image], []), (raw, [{"description": "x" * 2200}])]:
            report = {}
            compacted = compact_history(messages, tools, 4096, report=report)
            self.assertEqual(report["compacted_pairs"], 1)
            self.assertEqual(report["shortened_replies"], 0)
            self.assertEqual(report["estimated_excess_tokens"], 0)
            self.assertEqual(compacted[-1], messages[-1])
            self.assertGreater(report["history_bytes_saved"], 10000)
            self.assertEqual(report["image_allowance_tokens"], 0 if tools else 512)

    def test_most_recent_reply_and_all_user_messages_survive(self):
        raw = [{"role": "system", "content": "Always ask first."},
               {"role": "user", "content": "Original objective"},
               {"role": "assistant", "content": "start" + "म" * 3400 + "end"},
               {"role": "user", "content": "Continue"},
               {"role": "assistant", "content": "Which option?" * 120},
               {"role": "user", "content": "First"},
               {"role": "assistant", "content": "current turn" * 100}]
        frozen = copy.deepcopy(raw)
        report = {}
        result = compact_history(raw, [], 4096, report=report)
        self.assertEqual(raw, frozen)
        self.assertEqual(result[:2], raw[:2])
        self.assertEqual(result[3:], raw[3:])
        self.assertTrue(result[2]["content"].startswith("start"))
        self.assertTrue(result[2]["content"].endswith("end"))
        self.assertIn("shortened", result[2]["content"])
        self.assertEqual(report["shortened_replies"], 1)
        self.assertEqual(report["estimated_excess_tokens"], 0)
        self.assertEqual(compact_history(raw, [], 32768), raw)

    def test_report_unavoidable_excess_and_respect_output_request(self):
        raw = [{"role": "user", "content": "PRIVATE" * 900}]
        report = {}
        self.assertEqual(compact_history(raw, [], 2048, max_tokens=900, report=report), raw)
        self.assertEqual(report["reserved_output_tokens"], 900)
        self.assertGreater(report["estimated_excess_tokens"], 0)
        self.assertNotIn("PRIVATE", json.dumps(report))
        self.assertEqual(report["history_bytes_saved"], 0)

    def test_tool_history_compacted_before_prose(self):
        raw = [{"role": "assistant", "content": "old" * 500},
               {"role": "assistant", "content": "recent"}] + history()
        report = {}
        result = compact_history(raw, [], 4096, report=report)
        self.assertEqual(result[:2], raw[:2])
        self.assertEqual(report["compacted_pairs"], 1)
        self.assertEqual(report["shortened_replies"], 0)
