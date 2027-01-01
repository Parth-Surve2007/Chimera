import io
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from chimera.agent_runtime import AgentRuntime, AgentSessionStore
from chimera.providers.adapters.ollama_adapter import OllamaAdapter, CHIMERA_AGENT_SYSTEM_PROMPT
from chimera.providers.base import ProviderConfig
from chimera.providers.ollama_failures import OllamaRequestError
from chimera.providers.ollama_manager import OllamaModelManager
from chimera.providers.schemas import ApiDialect
from chimera.providers.usage import UniversalUsageAccountant


def failure(reason, code=500):
    body = io.BytesIO(json.dumps({"error": reason}).encode())
    return HTTPError("http://127.0.0.1:11434/api/chat", code, "error", {}, body)


def response(**message):
    return io.BytesIO(json.dumps({"message": message}).encode())


class OllamaFailures(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        config = ProviderConfig("ollama", "Local", ApiDialect.OLLAMA, hosted=False, context_limit=4096)
        config.default_model = "gemma4:31b"
        self.provider = OllamaAdapter(config, accountant=UniversalUsageAccountant(self.root / "usage.json"))
        self.enterContext(patch.object(OllamaModelManager, "ensure_server"))
        self.http = self.enterContext(patch("urllib.request.urlopen"))
        self.messages = [{"role": "user", "content": "Generate the full report."}]
        self.catalog = {"tools": [{"id": "workspace.create_pdf", "arguments": {"path": "string"}}]}

    def payloads(self):
        return [json.loads(call.args[0].data) for call in self.http.call_args_list]

    def test_smaller_batch_survives_provider_recreation_after_approval(self):
        from chimera.model_hub import ModelProfile, ModelProfileStore
        profiles = ModelProfileStore(self.root / "profiles.json")
        profiles.save(ModelProfile("p", "ollama", "small", False, dialect="ollama",
                                   tool_calling=True, agent_capable=True, context_limit=4096))
        profiles.set_default("p")
        runtime = AgentRuntime(AgentSessionStore(self.root / "run.db"), self.provider, profiles)
        sid = runtime.create_session(self.root, mode="build")
        call = {"function": {"name": "workspace.create_file",
                             "arguments": {"path": "report.txt", "content": "verified"}}}
        self.http.side_effect = [failure("CUDA out of memory"), response(tool_calls=[call]),
                                 response(content="Created report.txt")]
        start = runtime.send(sid, "Create report.txt containing verified and then inspect it")
        self.assertEqual(start["status"], "awaiting_approval", start)
        self.assertFalse((self.root / "report.txt").exists())
        result = runtime.approve_pending(sid, True)
        self.assertEqual(result["status"], "completed", result)
        self.assertEqual((self.root / "report.txt").read_text(), "verified")
        task_id = next(e.payload["task_id"] for e in runtime.store.events(sid) if e.event_type == "turn.started")
        self.assertEqual(len(runtime.task_store.steps(task_id)), 1)
        self.assertEqual([p["options"].get("num_batch") for p in self.payloads()], [None, 64, 64])
        self.assertEqual({p["model"] for p in self.payloads()}, {"small"})

    def test_thinking_rejection_keeps_inputs_and_tools_and_is_scoped(self):
        self.http.side_effect = [failure("model does not support thinking", 400),
                                 response(content="Ready"), response(content="Again"),
                                 response(content="Other")]
        self.provider.decide(self.messages, self.catalog)
        self.provider.decide(self.messages, self.catalog)
        self.provider.config.default_model = "another"
        self.provider.decide(self.messages, self.catalog)
        first, retry, again, other = self.payloads()
        self.assertTrue(first.pop("think"))
        first["messages"][0]["content"] = first["messages"][0]["content"].removeprefix("<|think|>\n")
        self.assertEqual(retry, first)
        self.assertEqual(again, retry)
        self.assertTrue(other["think"])

    def test_no_tool_downgrade_or_failed_setting_cache(self):
        self.http.side_effect = [failure("model does not support tools", 400),
                                 failure("model does not support thinking", 400),
                                 failure("runner crashed"), response(content="Ready")]
        with self.assertRaises(OllamaRequestError):
            self.provider.decide(self.messages, self.catalog)
        self.assertEqual(self.http.call_count, 1)
        with self.assertRaisesRegex(OllamaRequestError, "without optional thinking mode"):
            self.provider.decide(self.messages, self.catalog)
        self.provider.decide(self.messages, self.catalog)
        self.assertTrue(self.payloads()[-1]["think"])
        self.assertTrue(all(p["tools"] for p in self.payloads()))

    def test_embedded_allocation_failure_and_no_repeat_on_known_small_batch(self):
        self.http.side_effect = [io.BytesIO(b'{"error":"CUDA out of memory"}'),
                                 response(content="Ready"), failure("CUDA out of memory")]
        self.provider.decide(self.messages, self.catalog)
        with self.assertRaises(OllamaRequestError) as caught:
            self.provider.decide(self.messages, self.catalog)
        self.assertEqual(caught.exception.report["attempts"], 1)
        self.assertEqual([p["options"].get("num_batch") for p in self.payloads()], [None, 64, 64])

    def test_one_smaller_batch_preserves_request(self):
        self.http.side_effect = [failure("CUDA out of memory"), response(content="Ready")]
        result = self.provider.decide(self.messages, self.catalog)
        self.assertEqual(result["content"], "Ready")
        first, second = self.payloads()
        self.assertEqual(second["options"].pop("num_batch"), 64)
        self.assertEqual(first, second)
        self.assertEqual(first["model"], "gemma4:31b")
        self.assertEqual(first["options"]["num_ctx"], 4096)
        prompt = first["messages"][0]["content"]
        self.assertLess(len(prompt), len(CHIMERA_AGENT_SYSTEM_PROMPT) // 2)
        self.assertIn("approval", prompt)
        self.assertNotIn("computer.run_command", prompt)

    def test_persistent_allocation_failure_stops_after_two_requests(self):
        self.http.side_effect = [failure("failed to allocate buffer") for _ in range(2)]
        with self.assertRaisesRegex(OllamaRequestError, "Retried inference once"):
            self.provider.decide(self.messages, self.catalog)
        self.assertEqual(self.http.call_count, 2)

    def test_do_not_retry_unrelated_errors_or_leak_server_text(self):
        for reason, hint in [("runner process has terminated", "runner stopped"),
                             ("model requires more system memory", "insufficient system memory"),
                             ("context length exceeded", "available context"), ("unknown", "server log")]:
            self.http.reset_mock()
            self.http.side_effect = failure(reason + " PRIVATE TEXT")
            with self.assertRaises(OllamaRequestError) as caught:
                self.provider.decide(self.messages, self.catalog)
            self.assertEqual(self.http.call_count, 1)
            self.assertIn(hint, str(caught.exception))
            self.assertIn("num_ctx=4096", str(caught.exception))
            self.assertNotIn("PRIVATE", str(caught.exception))

    def test_cancel_during_error_prevents_retry(self):
        cancel = threading.Event()
        def interrupt(*args, **kwargs):
            cancel.set()
            raise failure("out of memory")
        self.http.side_effect = interrupt
        with self.assertRaises(InterruptedError):
            self.provider.decide(self.messages, self.catalog, cancel_event=cancel)
        self.assertEqual(self.http.call_count, 1)

    def test_pause_before_first_action_and_resume(self):
        self.http.side_effect = [failure("runner process terminated"), response(content="Back")]
        runtime = AgentRuntime(AgentSessionStore(self.root / "run.db"), self.provider)
        sid = runtime.create_session(self.root, mode="build")
        result = runtime.send(sid, "Summarize the task")
        self.assertEqual(result["status"], "paused", result)
        self.assertIn("HTTP 500", result["message"].content)
        pause = next(e.payload for e in runtime.store.events(sid) if e.event_type == "turn.paused")
        self.assertEqual(pause["status_code"], 500)
        self.assertEqual(pause["ollama"]["kind"], "runner")
        self.assertGreater(pause["ollama"]["request_bytes"], 0)
        self.assertEqual(runtime.task_store.get(result["task_id"]).status, "paused")
        resumed = runtime.send(sid, "resume task " + result["task_id"])
        self.assertEqual(resumed["status"], "completed", resumed)

    def test_error_after_approval_does_not_repeat_write(self):
        call = {"function": {"name": "workspace.create_file",
                             "arguments": {"path": "a.txt", "content": "one"}}}
        self.http.side_effect = [response(tool_calls=[call]), failure("runner crashed"),
                                 response(content="Verified the result")]
        runtime = AgentRuntime(AgentSessionStore(self.root / "run.db"), self.provider)
        sid = runtime.create_session(self.root, mode="build")
        initial = runtime.send(sid, "Create a.txt and then inspect it")
        self.assertEqual(initial["status"], "awaiting_approval", initial)
        result = runtime.approve_pending(sid, True)
        self.assertEqual(result["status"], "paused", result)
        self.assertIn("runner stopped", result["message"].content)
        pause = next(e.payload for e in runtime.store.events(sid) if e.event_type == "turn.paused")
        self.assertEqual(pause["status_code"], 500)
        self.assertEqual(pause["ollama"]["kind"], "runner")
        self.assertGreater(pause["ollama"]["request_bytes"], 0)
        self.assertIsNone(runtime.store.pending_tool(sid))
        self.assertEqual((self.root / "a.txt").read_text(), "one")
        resumed = runtime.send(sid, "resume task " + result["task_id"])
        self.assertEqual(resumed["status"], "completed", resumed)
        self.assertEqual(len(runtime.task_store.steps(result["task_id"])), 1)

    def test_malformed_model_messages_raise_provider_error(self):
        from chimera.providers.errors import ProviderMalformedResponseError
        for message in ({"tool_calls": {"name": "x"}}, {"tool_calls": [{"function": None}]},
                        {"content": " "}, {"content": False}):
            self.http.return_value = response(**message)
            with self.assertRaises(ProviderMalformedResponseError):
                self.provider.decide(self.messages, self.catalog)

    def test_wrapped_timeout_and_interrupted_body_pause_with_counters(self):
        from http.client import IncompleteRead
        from urllib.error import URLError
        for error, kind in [(URLError(TimeoutError()), "timeout"),
                            (URLError(ConnectionResetError()), "interrupted"),
                            (IncompleteRead(b"PRIVATE"), "interrupted")]:
            self.http.side_effect = error
            with self.assertRaises(OllamaRequestError) as caught:
                self.provider.decide(self.messages, self.catalog)
            report = caught.exception.report
            self.assertEqual(report["kind"], kind)
            self.assertEqual(report["attempts"], 1)
            self.assertEqual(report["request_bytes"], len(self.http.call_args.args[0].data))
            self.assertGreater(report["tool_bytes"], 0)
            self.assertNotIn("PRIVATE", str(caught.exception))

    def test_embedded_error_wins_over_assistant_content(self):
        body = {"error": "invalid tool schema PRIVATE", "message": {"content": "Ready"}}
        self.http.return_value = io.BytesIO(json.dumps(body).encode())
        with self.assertRaises(OllamaRequestError) as caught:
            self.provider.decide(self.messages, self.catalog)
        self.assertEqual(caught.exception.status_code, 200)
        self.assertEqual(caught.exception.report["kind"], "schema")
        self.assertNotIn("PRIVATE", str(caught.exception))
        self.assertEqual(self.http.call_count, 1)

    def test_probe_isolates_tools_without_executing_or_printing_content(self):
        from chimera.ollama_diagnostics import probe
        call = {"function": {"name": "workspace.list_files", "arguments": {}}}
        self.http.side_effect = [response(content="PRIVATE"), response(content="Ready"),
                                 failure("out of memory"), response(tool_calls=[call])]
        with patch("chimera.tools.WorkspaceTools.run") as execute:
            rows = list(probe(self.provider))
            execute.assert_not_called()
        self.assertEqual([row["stage"] for row in rows], ["short", "long", "long_with_tools"])
        self.assertGreater(rows[1]["request_bytes"], rows[0]["request_bytes"])
        self.assertEqual(rows[1]["tool_bytes"], 0)
        self.assertGreater(rows[2]["tool_bytes"], 0)
        self.assertEqual(rows[2]["proposed_tools"], 1)
        self.assertEqual(rows[2]["attempts"], 2)
        self.assertEqual(self.payloads()[1]["messages"], self.payloads()[2]["messages"])
        self.assertNotIn("PRIVATE", json.dumps(rows))

    def test_probe_stops_on_first_failure(self):
        from chimera.ollama_diagnostics import probe
        self.http.side_effect = [response(content="OK"), failure("runner crashed PRIVATE")]
        rows = list(probe(self.provider))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[-1]["kind"], "runner")
        self.assertEqual(rows[-1]["http"], 500)
        self.assertNotIn("PRIVATE", json.dumps(rows))
