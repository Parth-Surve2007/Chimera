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
