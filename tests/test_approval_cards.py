import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from chimera.agent_runtime import AgentRuntime, AgentSessionStore
from chimera.ui import MainWindow
from chimera.workflow_benchmark import CASES, Script


class ApprovalCardTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        case = next(case for case in CASES if case.name == "pair")
        window = MainWindow.__new__(MainWindow)
        self.window = window
        window.task_busy = False
        window.agent_store = AgentSessionStore(self.root / "run.db")
        window.agent_runtime = AgentRuntime(window.agent_store, Script(case))
        window.agent_session_id = window.agent_runtime.create_session(self.root, mode="build")
        window.conversation_messages = []
        window.last_turn_notice = None
        for method in ("_refresh_chat_feed", "_sync_chat_controls", "_toast",
                       "_show_overview", "_bind_agent_session"):
            setattr(window, method, Mock())
        window.agent_runtime.send(window.agent_session_id, case.prompt)
        window.pending_agent_approval = window.agent_store.pending_tool(window.agent_session_id)

    async def test_successive_cards_and_stale_click(self):
        window = self.window
        card = window._approval_identity(window.agent_session_id, window.pending_agent_approval)
        await window._approve_agent_tool(True, card)
        self.assertEqual(window.pending_agent_approval["tool"], "workspace.create_pdf")
        self.assertIsNone(window.last_turn_notice)
        self.assertTrue((self.root / "report.docx").is_file())
        await window._approve_agent_tool(True, card)
        self.assertFalse((self.root / "report.pdf").exists())
        self.assertIsNotNone(window.pending_agent_approval)
        await window._approve_agent_tool(True)
        self.assertTrue((self.root / "report.pdf").is_file())
        self.assertIsNone(window.pending_agent_approval)

    async def test_reopen_retains_scope_and_deny_clears_card(self):
        window = self.window
        window._resume_agent_session(window.agent_session_id)
        self.assertEqual(window.workspace_path, self.root.resolve())
        await window._approve_agent_tool(False)
        self.assertIsNone(window.pending_agent_approval)
        self.assertFalse((self.root / "report.docx").exists())

    async def test_stop_clears_card_without_writing(self):
        window = self.window
        self.assertTrue(window._can_cancel_approval())
        await window._cancel_conversation()
        self.assertFalse(window._can_cancel_approval())
        self.assertIsNone(window.agent_store.pending_tool(window.agent_session_id))
        self.assertFalse((self.root / "report.docx").exists())
