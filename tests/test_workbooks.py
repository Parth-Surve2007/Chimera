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
