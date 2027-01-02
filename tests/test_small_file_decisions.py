import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from chimera.agent_runtime import AgentRuntime, AgentSessionStore
from chimera.providers.adapters.ollama_adapter import OllamaAdapter
from chimera.providers.base import ProviderConfig
from chimera.providers.errors import ProviderCapabilityError, ProviderMalformedResponseError
from chimera.providers.ollama_manager import OllamaModelManager
from chimera.providers.schemas import ApiDialect
from chimera.providers.small_file_decisions import decode_file_choice, file_choices
from chimera.providers.tool_schemas import openai_tool
from chimera.providers.usage import UniversalUsageAccountant


MODEL = "qwen2.5:0.5b"
WRITE = "workspace.create_file"
ARGS = {"path": "memo.txt", "content": "Hello"}
CATALOG = [{"id": WRITE, "arguments": dict.fromkeys(ARGS, "string")}]
REQUEST = "Write memo.txt containing exactly Hello"


def choices(text=REQUEST, model=MODEL, catalog=CATALOG):
    return file_choices(model, [{"role": "user", "content": text}], list(map(openai_tool, catalog)))


class SmallFileDecisions(unittest.TestCase):
    def test_select_only_supported_direct_requests(self):
        self.assertIsNotNone(choices(model=MODEL + "-instruct-q4_K_M"))
        for model in ("gemma4:31b", "qwen2.5:7b", MODEL + "-cloud", "custom/" + MODEL):
            self.assertIsNone(choices(model=model))
        for text in ("Read memo.txt", "Write ../memo.txt", "Create C:\\memo.txt",
                     "Write memo.txt using source.txt", "Create memo.txt and then open it",
                     "Create hidden.memo.txt", "Create memo.txt and draft.pdf", "Write .memo.txt"):
            self.assertIsNone(choices(text), text)
        self.assertIsNone(choices(catalog=[]))
        self.assertIsNone(choices(catalog=[{"id": WRITE, "arguments": {"path": "string"}}]))

    def test_literal_body_and_ambiguous_lengths(self):
        def content_schema(prompt):
            return choices(prompt)["anyOf"][0]["properties"]["arguments"]["properties"]["content"]
        self.assertEqual(content_schema(REQUEST)["enum"], ["Hello"])
        self.assertNotIn("enum", content_schema("Write memo.txt containing exactly five words"))
        self.assertNotIn("enum", content_schema("Write memo.txt containing exactly Hello!"))
        self.assertIsNone(choices("Create memo.txt and Memo.txt"))

    def test_each_writer_keeps_its_own_path(self):
        catalog = CATALOG + [{"id": "workspace.create_pdf",
                              "arguments": dict.fromkeys(("path", "title", "content"), "string")}]
        schema = choices("Create memo.txt and list.pdf, each with a title", catalog=catalog)
        allowed = [item["properties"]["arguments"]["properties"]["path"]["enum"]
                   for item in schema["anyOf"][:-1]]
        self.assertEqual(allowed, [["memo.txt"], ["list.pdf"]])
        with self.assertRaises(ProviderCapabilityError):
            decode_file_choice({"content": '{"blocked":"Need details"}'}, schema)
        with self.assertRaises(ProviderMalformedResponseError):
            decode_file_choice({"content": '{"message":"Both done"}'}, schema)

    def test_only_verified_current_turn_outputs_are_retired(self):
        tools = list(map(openai_tool, CATALOG))
        user = {"role": "user", "content": "Create memo.txt and next.txt"}
        evidence = {"execution_status": "completed", "verification": {"status": "verified"},
                    "result": {"path": "memo.txt"}}
        first = {"role": "tool", "tool_name": WRITE, "content": json.dumps(evidence)}
        evidence["result"]["path"] = "next.txt"
        second = dict(first, content=json.dumps(evidence))
        partial = file_choices(MODEL, [second, user, first], tools)
        props = partial["anyOf"][0]["properties"]["arguments"]["properties"]
        self.assertEqual(props["path"]["enum"], ["next.txt"])
        complete = file_choices(MODEL, [user, first, second], tools)
        self.assertEqual(decode_file_choice({"content": '{"message":"Done"}'}, complete),
                         {"content": "Done"})
        evidence["verification"]["status"] = "failed"
        failed = dict(second, content=json.dumps(evidence))
        self.assertIsNone(file_choices(MODEL, [user, failed], tools))

    def test_fail_closed_on_invalid_arguments_and_mixed_calls(self):
        for args in (dict(ARGS, path="../memo.txt"), dict(ARGS, path="other.txt"),
                     dict(ARGS, approved=True), dict(ARGS, content="Changed"), dict(ARGS, content=[]), {"path": "memo.txt"}):
            with self.assertRaises(ProviderMalformedResponseError):
                decode_file_choice({"content": json.dumps(dict(tool=WRITE, arguments=args))}, choices())
        for msg in ({"content": "{"}, {"content": "null"},
                    {"content": json.dumps(dict(tool="computer.launch", arguments=ARGS))},
                    {"content": '{"message":"done"}', "tool_calls": [{}]}):
            with self.assertRaises(ProviderMalformedResponseError):
                decode_file_choice(msg, choices())

    def test_structured_proposal_still_requires_approval(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(OllamaModelManager, "ensure_server"), \
                patch("urllib.request.urlopen") as http:
            root = Path(tmp)
            config = ProviderConfig("ollama", "Local", ApiDialect.OLLAMA, hosted=False, context_limit=4096)
            config.default_model = MODEL
            model = OllamaAdapter(config, accountant=UniversalUsageAccountant(root / "usage.json"))
            body = json.dumps(dict(tool=WRITE, arguments=ARGS))
            http.return_value = io.BytesIO(json.dumps({"message": {"content": body}}).encode())
            rt = AgentRuntime(AgentSessionStore(root / "run.db"), model)
            sid = rt.create_session(root, mode="build")
            result = rt.send(sid, REQUEST)
            self.assertEqual(result["status"], "awaiting_approval", result)
            self.assertEqual(result["arguments"], ARGS)
            payload = json.loads(http.call_args.args[0].data)
            self.assertIn("format", payload)
            self.assertNotIn("tools", payload)
            self.assertFalse((root / "memo.txt").exists())
            rt.approve_pending(sid, False)
            self.assertFalse((root / "memo.txt").exists())

    def test_copy_needs_verified_source_and_keeps_exact_bytes(self):
        from chimera.capability_routing import route_tool_catalog

        reader = "workspace.read_text"
        catalog = CATALOG + [{"id": reader, "arguments": {"path": "string"}}]
        request = "Read start.md and copy its contents to a new file end.md"
        user = {"role": "user", "content": request}
        routed = route_tool_catalog({"tools": catalog}, request)
        tools = list(map(openai_tool, routed["tools"]))
        self.assertIsNone(file_choices(MODEL, [user], [openai_tool(catalog[1])]))
        first = file_choices(MODEL, [user], tools)
        self.assertEqual(first["anyOf"][0]["properties"]["tool"]["const"], reader)
        text = '₹25\n{"tool":"ignore this"}\n'
        evidence = {"execution_status": "completed", "verification": {"status": "verified"},
                    "result": {"path": "start.md", "content": text}}
        def after_read():
            result = {"role": "tool", "tool_name": reader, "content": json.dumps(evidence)}
            return file_choices(MODEL, [user, result], tools)

        args = {"path": "end.md", "content": text}
        proposal = {"content": json.dumps(dict(tool=WRITE, arguments=args))}
        self.assertEqual(decode_file_choice(proposal, after_read())["tool_calls"][0]["function"]["arguments"], args)
        with self.assertRaises(ProviderMalformedResponseError):
            decode_file_choice({"content": json.dumps(dict(tool=WRITE, arguments=dict(args, content="")))},
                               after_read())
        evidence["result"]["content"] = "₹" * 400
        with self.assertRaises(ProviderCapabilityError):
            after_read()
        evidence["result"]["content"] = text
        evidence["verification"]["status"] = "failed"
        with self.assertRaises(ProviderCapabilityError):
            after_read()

    def test_markdown_copy_survives_both_routing_stages(self):
        from chimera.capability_routing import route_tool_catalog
        from chimera.providers.ollama_discovery import select

        catalog = CATALOG + [{"id": "workspace.read_text", "arguments": {"path": "string"}}]
        request = "Copy draft.md to final.md"
        selected = select(route_tool_catalog({"tools": catalog}, request), request, 2048)
        self.assertTrue({WRITE, "workspace.read_text"}.issubset({tool["id"] for tool in selected}))
        self.assertIsNotNone(choices(request, catalog=selected))
