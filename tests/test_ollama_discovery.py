import copy
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from chimera.agent_runtime import AgentRuntime, AgentSessionStore
from chimera.capability_routing import route_tool_catalog
from chimera.providers.adapters.ollama_adapter import OllamaAdapter
from chimera.providers.base import ProviderConfig
from chimera.providers.ollama_discovery import LOOKUP, focus, select
from chimera.providers.ollama_manager import OllamaModelManager
from chimera.providers.schemas import ApiDialect
from chimera.providers.tool_schemas import openai_tool
from chimera.providers.usage import UniversalUsageAccountant
from chimera.tools import tool_catalog


def reply(name=None, **arguments):
    message = {"content": "Done"}
    if name:
        message = {"tool_calls": [{"function": {"name": name, "arguments": arguments}}]}
    return io.BytesIO(json.dumps({"message": message}).encode())


def ids(items):
    return {item["id"] for item in items}


def size(items):
    return len(json.dumps([openai_tool(t) for t in items], ensure_ascii=False, separators=(",", ":")).encode())


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        config = ProviderConfig("ollama", "Local", ApiDialect.OLLAMA, hosted=False, context_limit=4096)
        config.default_model = "local"
        provider = OllamaAdapter(config, accountant=UniversalUsageAccountant(self.root / "usage.json"))
        self.runtime = AgentRuntime(AgentSessionStore(self.root / "runtime.db"), provider)
        self.sid = self.runtime.create_session(self.root, mode="build")
        self.enterContext(patch.object(OllamaModelManager, "ensure_server"))
        self.http = self.enterContext(patch("urllib.request.urlopen"))
        self.catalog = {"tools": [{"id": "workspace." + name, **item}
                                  for name, item in tool_catalog()["operations"].items() if "." not in name]}

    def test_prerequisites_and_full_contracts(self):
        original = copy.deepcopy(self.catalog)
        objective = "edit main.py"
        routed = route_tool_catalog(self.catalog, objective)
        chosen = focus(routed, self.catalog, objective, 4096, [])
        self.assertTrue({LOOKUP, "workspace.edit_file", "workspace.read_text",
                         "workspace.inspect_file"} <= ids(chosen["tools"]))
        self.assertEqual(original, self.catalog)
        for item in chosen["tools"]:
            if item["id"] != LOOKUP:
                self.assertIn(item, original["tools"])
        self.assertLess(size(chosen["tools"]), size(original["tools"]))

    def test_pinned_and_explicit_schemas_survive_small_budget(self):
        objective = "use workspace.create_workbook"
        routed = route_tool_catalog(self.catalog, objective)
        chosen = focus(routed, self.catalog, objective, 2048,
                       ["workspace.create_pdf", "computer.launch"])
        self.assertTrue({"workspace.create_pdf", "workspace.create_workbook"} <= ids(chosen["tools"]))
        self.assertNotIn("computer.launch", ids(chosen["tools"]))
        self.assertEqual(select(self.catalog, "computer.launch", 2048, lookup=True), [])
        full = route_tool_catalog(self.catalog, "list all tools")
        self.assertEqual(focus(full, self.catalog, "list all tools", 2048, []), full)

    def test_lookup_refreshes_and_write_still_waits_for_approval(self):
        self.http.side_effect = [reply(LOOKUP, query="workspace.create_file"),
                                 reply("workspace.create_file", path="x.txt", content="hello"),
                                 reply()]
        result = self.runtime.send(self.sid, "List files and record the results in x.txt")
        self.assertEqual(result["status"], "awaiting_approval", result)
        self.assertFalse((self.root / "x.txt").exists())
        payloads = [json.loads(call.args[0].data) for call in self.http.call_args_list]
        names = [{t["function"]["name"] for t in payload["tools"]} for payload in payloads]
        self.assertIn(LOOKUP, names[0])
        self.assertNotIn("workspace.create_file", names[0])
        self.assertEqual(names[1], {"workspace.create_file"})
        task = self.runtime.task_store.latest_for_session(self.sid)
        self.assertEqual(len(self.runtime.task_store.steps(task.task_id)), 1)
        self.runtime.approve_pending(self.sid, True)
        self.assertEqual((self.root / "x.txt").read_bytes(), b"hello")
        self.assertEqual(len(self.runtime.task_store.steps(task.task_id)), 1)

    def test_no_match_does_not_reintroduce_unavailable_tools(self):
        self.http.side_effect = [reply(LOOKUP, query="private_unknown_123"), reply()]
        with patch.object(self.runtime, "_protocol_catalog", side_effect=[self.catalog, {"tools": []}]):
            result = self.runtime.send(self.sid, "list files")
        self.assertEqual(result["status"], "completed", result)
        second = json.loads(self.http.call_args.args[0].data)
        self.assertNotIn("tools", second)
        events = [e.payload for e in self.runtime.store.events(self.sid) if e.event_type == "capability.lookup"]
        self.assertEqual(events[0]["matched_count"], 0)
        self.assertNotIn("private_unknown_123", json.dumps(events))

    def test_recursive_lookup_stops_without_dispatch(self):
        self.http.side_effect = [reply(LOOKUP, query="pdf"), reply(LOOKUP, query="read")]
        result = self.runtime.send(self.sid, "list files")
        self.assertEqual(self.http.call_count, 2)
        self.assertNotEqual(result["status"], "completed")
        self.assertIsNone(self.runtime.store.pending_tool(self.sid))
        self.assertFalse(any(e.event_type == "tool.started" for e in self.runtime.store.events(self.sid)))

    def test_cancellation_stops_before_refresh(self):
        cancel = threading.Event()
        def interrupt(*args, **kwargs):
            cancel.set()
            return reply(LOOKUP, query="pdf")
        self.http.side_effect = interrupt
        with patch.object(self.runtime, "_protocol_catalog", return_value=self.catalog) as catalog:
            with self.assertRaises(InterruptedError):
                self.runtime._decide([], self.runtime.store.session(self.sid), cancel)
        self.assertEqual(catalog.call_count, 1)
        self.assertEqual(self.http.call_count, 1)

    def test_plan_mode_still_blocks_discovered_write(self):
        self.runtime.store.set_mode(self.sid, "plan")
        self.http.side_effect = [reply(LOOKUP, query="workspace.create_file"),
                                 reply("workspace.create_file", path="x.txt", content="hello"), reply()]
        self.runtime.send(self.sid, "list files")
        self.assertFalse((self.root / "x.txt").exists())
        self.assertIsNone(self.runtime.store.pending_tool(self.sid))
        events = self.runtime.store.events(self.sid)
        self.assertTrue(any(e.event_type == "capability.lookup" for e in events))
        self.assertFalse(any(e.event_type == "tool.started" for e in events))

    def test_wrong_action_after_lookup_does_not_dispatch(self):
        self.http.side_effect = [reply(LOOKUP, query="workspace.list_files"),
                                 reply("workspace.create_file", path="x.txt", content="hello")]
        result = self.runtime.send(self.sid, "list files")
        self.assertIn("not returned by discovery", result["error"])
        self.assertIsNone(self.runtime.store.pending_tool(self.sid))
        self.assertFalse((self.root / "x.txt").exists())
