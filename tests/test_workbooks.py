import json
import tempfile
import unittest
from pathlib import Path

from openpyxl import load_workbook

from chimera.action_verification import ActionVerifier
from chimera.agent_runtime import AgentRuntime, AgentSessionStore
from chimera.tools import WorkspaceTools
from chimera.workbooks import validate_workbook, inspect_workbook


class WorkbookTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.tools = WorkspaceTools(self.root, self.root / "out")
        self.recipe = {"sheets": [
            {"name": "Parts", "headers": ["Component", "Units", "Price"],
             "rows": [["Servo", 1, 145], ["Indicator", 2, 2.5]],
             "product": ["Units", "Price", "Amount"], "totals": ["Amount"]},
            {"name": "Notes", "headers": ["Text", "Link"],
             "rows": [["=1+1", "https://example.com"], ["प्रवेश", None]]},
        ]}
        self.args = {"path": "gate.xlsx", "recipe_json": json.dumps(self.recipe)}
        self.path = self.root / self.args["path"]

    def test_real_workbook_with_cached_totals_and_literal_text(self):
        result = self.tools.run("create_workbook", self.args, approved=True)
        self.assertEqual(result.status, "completed", result.error)
        self.assertEqual(result.data["formula_count"], 3)
        workbook = load_workbook(self.path)
        self.assertEqual(workbook["Parts"]["D4"].value, "=SUM(D2:D3)")
        self.assertEqual(workbook["Notes"]["A2"].data_type, "s")
        self.assertIsNone(workbook["Notes"]["B2"].hyperlink)
        self.assertEqual(workbook["Notes"]["A3"].value, "प्रवेश")
        self.assertEqual(load_workbook(self.path, data_only=True)["Parts"]["D4"].value, 150)
        original = self.path.read_bytes()
        self.assertEqual(self.tools.run("create_workbook", self.args, approved=True).status, "failed")
        self.assertEqual(self.path.read_bytes(), original)
        workbook["Parts"]["D4"] = "=999"
        workbook.save(self.path)
        with self.assertRaises(ValueError):
            inspect_workbook(self.path.read_bytes(), self.recipe["sheets"])
        outcome = ActionVerifier().verify("workspace.create_workbook", self.args,
            {"status": "completed", "data": result.data}, workspace=self.root)
        self.assertEqual(outcome.status, "failed")

    def test_no_writes_before_approval(self):
        result = self.tools.run("create_workbook", self.args)
        self.assertEqual(result.status, "awaiting_approval")
        self.assertFalse(self.path.exists())
        for bad in ("../escape.xlsx", "/tmp/escape.xlsx", "bad.xlsm", "a:book.xlsx"):
            result = self.tools.run("create_workbook", dict(self.args, path=bad), approved=True)
            self.assertEqual(result.status, "failed")

    def test_reject_malformed_recipes(self):
        sheet = self.recipe["sheets"][0]
        for fields in ({"name": "bad:name"}, {"headers": ["A", "A", "C"]}, {"rows": [[1]]},
                       {"rows": [["a", True, 0]]}, {"totals": ["Nope"]}, {"formula": "A1"},
                       {"product": ["Units", "Price", "Price"]}):
            with self.assertRaises(ValueError):
                validate_workbook(json.dumps({"sheets": [dict(sheet, **fields)]}))

    def test_workbook_registered_approved_and_verified(self):
        arguments = self.args

        class Agent:
            def decide(self, messages, catalog, session=None):
                self.tools = [t["id"] for t in catalog["tools"]]
                return {"type": "tool_call", "tool": "workspace.create_workbook",
                        "arguments": arguments}
        provider = Agent()
        runtime = AgentRuntime(AgentSessionStore(self.root / "session.db"), provider)
        sid = runtime.create_session(self.root, mode="build")
        result = runtime.send(sid, "Create an Excel workbook for the gate components.")
        self.assertIn("workspace.create_workbook", provider.tools)
        self.assertEqual(result["status"], "awaiting_approval", result)
        self.assertFalse(self.path.exists())
        done = runtime.approve_pending(sid, True)
        self.assertEqual(done["status"], "completed", done)
        self.assertEqual(done["verification"]["postcondition"]["status"], "verified")

    def test_read_pages_include_cached_formulas_and_detect_changes(self):
        self.tools.run("create_workbook", self.args, approved=True)
        args = {"path": "gate.xlsx", "start_row": 2, "limit": 2}
        result = self.tools.run("read_workbook", args)
        self.assertEqual(result.status, "completed", result.error)
        self.assertEqual(result.data["sheet_names"], ["Parts", "Notes"])
        self.assertEqual(result.data["next_row"], 4)
        self.assertEqual(result.data["rows"][1][-1], {"formula": "=B3*C3", "cached": 5})
        execution = {"status": "completed", "data": result.data}
        verifier = ActionVerifier()
        self.assertEqual(verifier.verify("workspace.read_workbook", args, execution,
                                         workspace=self.root).status, "verified")
        other = self.tools.run("read_workbook", dict(args, sheet="Notes"))
        self.assertEqual(other.data["rows"][0][0], "=1+1")
        self.assertIsNone(other.data["next_row"])
        result.data["rows"][0][1] = True
        self.assertEqual(verifier.verify("workspace.read_workbook", args, execution,
                                         workspace=self.root).status, "failed")

    def test_read_limits_and_archive_errors(self):
        self.path.write_bytes(b"broken")
        self.assertEqual(self.tools.run("read_workbook", {"path": self.path.name}).status, "failed")
        self.path.unlink()
        self.tools.run("create_workbook", self.args, approved=True)
        for bad in ({"limit": 51}, {"start_row": False}, {"start_column": 0}, {"sheet": "Missing"},
                    {"path": "../gate.xlsx"}):
            args = {"path": self.path.name, **bad}
            self.assertEqual(self.tools.run("read_workbook", args).status, "failed")

    def test_plan_mode_can_read_without_approval(self):
        self.tools.run("create_workbook", self.args, approved=True)

        class Reader:
            calls = 0

            def decide(self, messages, catalog, session=None):
                self.calls += 1
                if self.calls == 1:
                    return {"type": "tool_call", "tool": "workspace.read_workbook",
                            "arguments": {"path": "gate.xlsx"}}
                self.latest = next(json.loads(m.content) for m in reversed(messages) if m.role == "tool")
                return {"type": "message", "content": "Read the Excel workbook."}

        reader = Reader()
        runtime = AgentRuntime(AgentSessionStore(self.root / "session.db"), reader)
        sid = runtime.create_session(self.root, mode="plan")
        result = runtime.send(sid, "Inspect the Excel inventory in gate.xlsx.")
        self.assertEqual(result["status"], "completed", result)
        self.assertEqual(reader.latest["verification"]["status"], "verified")
        self.assertEqual(reader.latest["result"]["rows"][-1][-1]["cached"], 150)
