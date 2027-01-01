import io
import json
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import Mock, patch

from chimera.model_hub import ModelProfile
from chimera.ollama_benchmark import declarations
from chimera.ollama_diagnostics import main, run_local_checks
from chimera.providers.adapters.ollama_adapter import OllamaAdapter
from chimera.providers.base import ProviderConfig
from chimera.providers.ollama_manager import OllamaModelManager
from chimera.providers.schemas import ApiDialect
from chimera.ui import MainWindow


def message(content="", calls=()):
    return io.BytesIO(json.dumps({"message": {"content": content, "tool_calls": calls}}).encode())


def read(path="sample.txt"):
    return {"function": {"name": "workspace.read_text", "arguments": {"path": path}}}


class BenchmarkTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(OllamaModelManager, "ensure_server"))
        self.http = self.enterContext(patch("urllib.request.urlopen"))
        self.server = self.enterContext(patch("chimera.ollama_benchmark.HTTPConnection"))
        self.response = self.server.return_value.getresponse.return_value
        self.response.status = 200
        self.response.read.return_value = json.dumps({
            "capabilities": ["tools", "vision", "PRIVATE", {}],
            "model_info": {"general.architecture": "demo", "demo.context_length": 8192,
                           "other.context_length": 1024}, "template": "PRIVATE",
        }).encode()

    def test_capabilities_do_not_infer_or_expose_server_data(self):
        with redirect_stdout(io.StringIO()) as output:
            code = main(["--model", "fixture", "--capabilities"])
        self.assertEqual(code, 0)
        self.http.assert_not_called()
        self.server.assert_called_once_with("127.0.0.1", 11434, timeout=5)
        self.assertEqual(json.loads(output.getvalue()), {
            "stage": "metadata", "status": "reported", "declared": ["tools", "vision"],
            "max_context": 8192,
        })
        self.server.return_value.close.assert_called_once()

    def test_missing_declarations_are_unknown(self):
        for data in (b"invalid", b'{"capabilities":"tools"}', b"[]", b" " * 2000001):
            self.response.read.return_value = data
            self.assertEqual(declarations("fixture")["status"], "unknown")
        self.response.status = 404
        self.assertEqual(declarations("fixture")["http"], 404)

    def test_synthetic_continuation_never_executes_a_tool(self):
        self.http.side_effect = [message("OK"), message("2"), message(calls=[read()]), message("VIOLET-482")]
        with patch("chimera.tools.WorkspaceTools.run") as dispatch:
            rows = list(run_local_checks("fixture", 4096, grade=True))
        dispatch.assert_not_called()
        self.assertEqual([r["status"] for r in rows], ["passed", "reported", "passed", "passed", "passed"])
        last = json.loads(self.http.call_args.args[0].data)
        self.assertEqual(last["model"], "fixture")
        self.assertEqual(last["messages"][-1]["role"], "tool")
        self.assertIn("VIOLET-482", last["messages"][-1]["content"])
        self.assertNotIn("VIOLET-482", json.dumps(rows))

    def test_invalid_proposals_skip_continuation(self):
        for calls in ([], [read("other.txt")], [read(), read()]):
            self.http.side_effect = [message("OK"), message("2"), message("PRIVATE", calls)]
            rows = list(run_local_checks("fixture", 4096, grade=True))
            self.assertEqual(rows[-2]["kind"], "unexpected_tool_call")
            self.assertEqual(rows[-2]["proposed_tools"], len(calls))
            self.assertEqual(rows[-1]["status"], "skipped")
            self.assertNotIn("PRIVATE", json.dumps(rows))

    def test_wrong_answers_and_replay_fail_grade(self):
        self.http.side_effect = [message("PRIVATE"), message("3"), message(calls=[read()]),
                                 message("VIOLET-482", [read()])]
        with redirect_stdout(io.StringIO()) as output:
            status = main(["--model", "fixture", "--benchmark"])
        self.assertEqual(status, 1)
        self.assertNotIn("PRIVATE", output.getvalue())
        rows = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual([r["status"] for r in rows], ["failed", "reported", "failed", "passed", "failed"])
        self.assertEqual(rows[-1]["kind"], "wrong_continuation")

    def test_protocol_rejects_extra_raw_calls(self):
        call = {"function": {"name": "computer.list_applications", "arguments": {}}}
        self.http.return_value = message(calls=[call, read()])
        adapter = OllamaAdapter(ProviderConfig("ollama", "Local", ApiDialect.OLLAMA, hosted=False),
                                accountant=Mock())
        with self.assertRaisesRegex(RuntimeError, "unexpected tool call"):
            adapter.verify_agent_protocol()

    def test_transport_failure_stops_benchmark(self):
        self.http.side_effect = TimeoutError()
        rows = list(run_local_checks("fixture", 4096, grade=True))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["kind"], "timeout")
        self.assertEqual(rows[1]["status"], "reported")
        self.http.assert_called_once()


class HubTests(unittest.IsolatedAsyncioTestCase):
    async def test_profile_check_requires_current_enabled_local_profile(self):
        window = MainWindow.__new__(MainWindow)
        window.active_page = "model"
        view = window._memory_view = object()
        window.page = Mock()
        window.profile_store = Mock()
        window._toast = Mock()
        profile = ModelProfile("local", "ollama", "fixture", False, context_limit=8192)
        output = SimpleNamespace(value="")
        with patch("chimera.ollama_diagnostics.benchmark_summary", return_value="ok") as run:
            window.profile_store.list.return_value = []
            await window._benchmark_ollama(profile, output, view)
            run.assert_not_called()
            window.profile_store.list.return_value = [profile]
            await window._benchmark_ollama(profile, output, view)
            run.assert_called_once_with("fixture", 8192)
            self.assertEqual(output.value, "ok")
            self.assertFalse(window._benchmark_busy)
