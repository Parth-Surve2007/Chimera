import io
import json
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import patch

from chimera.agent_runtime import AgentRuntime
from chimera.workflow_benchmark import CASES, NOTE, main, run_case


class WorkflowTests(unittest.TestCase):
    def test_scripted_workflows(self):
        for case in CASES:
            with self.subTest(name=case.name):
                result = run_case(case)
                self.assertEqual(result["status"], "pass", result)
                self.assertEqual(result["verified"], len(case.actions))
                self.assertEqual(result["approvals"], sum(a.content is not None for a in case.actions))

    def test_multiple_outputs_continue(self):
        for request in ["Create x.txt, then generate a PDF", "Write a.docx and b.pdf",
                        "Make two files", "Generate a Word and PDF report",
                        "Create main.py. Run the tests", "Create x.txt and copy it"]:
            self.assertFalse(AgentRuntime._is_terminal_file_creation_request(request), request)
        for request in ["Create report.docx", "Write a Word document named lab.docx"]:
            self.assertTrue(AgentRuntime._is_terminal_file_creation_request(request))

    def test_no_proof_no_pass(self):
        provider = SimpleNamespace(config=None, decide=lambda *a, **k: {"type": "message", "content": "Done!"})
        self.assertEqual(run_case(CASES[0], provider)["status"], "fail")

    def test_reject_unrelated_tool_or_changed_path(self):
        for tool, path in [("computer.launch", "app"), (NOTE.tool, "../note.txt")]:
            def decide(*args, **kwargs):
                return {"type": "tool_call", "tool": tool,
                        "arguments": dict(NOTE.arguments(), path=path)}
            row = run_case(CASES[0], SimpleNamespace(config=None, decide=decide))
            self.assertEqual(row["status"], "blocked")
            self.assertEqual(row["attempted"], 0)

    def test_adapter_contract_without_inference(self):
        from chimera.providers.ollama_manager import OllamaModelManager
        reply = {"message": {"tool_calls": [{"function": {"name": NOTE.tool,
                 "arguments": NOTE.arguments()}}]}, "prompt_eval_count": 20, "eval_count": 8}
        output = io.StringIO()
        with patch.object(OllamaModelManager, "installed_models", return_value=["demo:1"]), \
             patch.object(OllamaModelManager, "ensure_server"), \
             patch("urllib.request.urlopen", return_value=io.BytesIO(json.dumps(reply).encode())) as http, \
             redirect_stdout(output):
            code = main(["--case", "text", "--ollama", "demo:1"])
        report = json.loads(output.getvalue())
        self.assertEqual(code, 0, report)
        self.assertEqual(report["cases"][0]["tokens"], {"input_tokens": 20, "output_tokens": 8})
        request = json.loads(http.call_args.args[0].data)
        self.assertEqual([tool["function"]["name"] for tool in request["tools"]], [NOTE.tool])
        self.assertNotIn(NOTE.content, output.getvalue())
