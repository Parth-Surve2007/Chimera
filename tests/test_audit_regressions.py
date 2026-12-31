"""Regression cases from the Windows, persistence and workspace audit."""
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes
import hashlib
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from chimera.action_verification import ActionVerifier
from chimera.agent_runtime import AgentRuntime, AgentSessionStore
from chimera.providers.usage import UniversalUsageAccountant
from chimera.scoped_input import Win32InputNative, ScopedWindowsInputBackend
from chimera.tools import WorkspaceTools
from chimera.ui import MainWindow


class DesktopChecks(unittest.IsolatedAsyncioTestCase):
    def test_win32_prototypes_initialize_without_real_input(self):
        with patch("chimera.scoped_input.os", name="nt") as platform, \
             patch("chimera.scoped_input.ctypes.WinDLL", create=True):
            platform.name = "nt"
            native = Win32InputNative()
            self.assertIs(native.user32.GetForegroundWindow.restype, wintypes.HWND)
            self.assertIs(native.user32.GetWindowThreadProcessId.restype, wintypes.DWORD)

    def test_small_controls_and_scroll_direction(self):
        native = Mock()
        native.window_pid.return_value = native.foreground_pid.return_value = 10
        native.foreground_hwnd.return_value = 44
        native.capture.return_value = None
        backend = ScopedWindowsInputBackend(native=native)
        for direction, delta in [("down", -3), ("up", 3)]:
            result = backend.execute(hwnd=44, expected_pid=10, element_pid=10,
                rectangle=dict(left=20, top=30, right=28, bottom=38),
                action="scroll", points=[[0.98, 0.98]], scroll_direction=direction, approved=True)
            self.assertEqual(result["status"], "completed")
            native.send_mouse_move.assert_called_with(27, 37)
            native.send_mouse_wheel.assert_called_with(delta)

    async def test_individual_clarifications_are_not_copied_between_questions(self):
        window = MainWindow.__new__(MainWindow)
        window.pending_request = "Generate a report"
        window.pending_session_id = "id"
        window.pending_state = "pending"
        window.pending_questions = [SimpleNamespace(question_id=q) for q in ("format", "name")]
        window._clarification_fields = {"format": SimpleNamespace(value="PDF"),
                                        "name": SimpleNamespace(value="")}
        window.registry = SimpleNamespace(data_dir=Path("."))
        window._toast, window._show_capabilities = Mock(), Mock()
        window.task_busy = False
        with patch("chimera.ui.CapabilityWorkflow") as workflow, patch("chimera.ui.LocalModelProvider"), \
             patch("chimera.ui.config_from_env"):
            resume = workflow.return_value.resume_clarification
            resume.return_value = SimpleNamespace(state="completed", message="Finished")
            await window._submit_task()
            resume.assert_not_called()
            window._clarification_fields["name"].value = " Gate "
            await window._submit_task()
            resume.assert_called_once_with("id", {"format": "PDF", "name": "Gate"})
            self.assertIsNone(window.pending_session_id)
            self.assertFalse(window.task_busy)


class PersistenceChecks(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.tools = WorkspaceTools(self.root, self.root / "out")

    def test_concurrent_adapters_preserve_usage(self):
        path = self.root / "usage.json"
        def log(i):
            UniversalUsageAccountant(path).record_usage("local", "test", i, 2)
        with ThreadPoolExecutor(max_workers=5) as pool:
            list(pool.map(log, range(24)))
        summary = UniversalUsageAccountant(path).summary()
        self.assertEqual(summary["total_requests"], 24)
        self.assertEqual(summary["total_input_tokens"], sum(range(24)))

    def test_cancellation_and_scope_are_durable(self):
        store = AgentSessionStore(self.root / "db")
        class Writer:
            def decide(self, messages, catalog, **kwargs):
                return dict(type="tool_call", tool="workspace.create_file",
                            arguments=dict(path="note.txt", content="hi"))
        runtime = AgentRuntime(store, Writer())
        sid = runtime.create_session(self.root, mode="build")
        self.assertEqual(runtime.send(sid, "Write note.txt")["status"], "awaiting_approval")
        with self.assertRaises(ValueError):
            store.set_workspace(sid, self.root.parent)
        runtime.cancel(sid)
        task = runtime.task_store.latest_for_session(sid)
        self.assertEqual(task.status, "cancelled")
        self.assertEqual(runtime.task_store.steps(task.task_id)[0]["status"], "cancelled")

    def test_multibyte_artifact_is_limited_by_bytes_before_approval(self):
        result = self.tools.run("create_artifact", {"name": "note.md", "content": "₹" * 700000})
        self.assertEqual(result.status, "failed")
        self.assertFalse((self.root / "out").exists())

    def test_reject_ambiguous_overlapping_patch(self):
        path = self.root / "note.txt"
        path.write_bytes(b"aaa")
        result = self.tools.run("edit_file", dict(path=path.name, old_text="aa", new_text="b",
            expected_sha256=hashlib.sha256(path.read_bytes()).hexdigest()), approved=True)
        self.assertEqual(result.status, "failed")
        self.assertEqual(path.read_bytes(), b"aaa")

    def test_verify_uppercase_hash_and_new_anchor_at_join(self):
        path = self.root / "note.txt"
        path.write_bytes(b"aabb")
        args = dict(path=path.name, old_text="ab", new_text="",
                    expected_sha256=hashlib.sha256(path.read_bytes()).hexdigest().upper())
        result = self.tools.run("edit_file", args, approved=True)
        self.assertEqual(path.read_bytes(), b"ab")
        def verify():
            return ActionVerifier().verify("workspace.edit_file", args,
                {"status": result.status, "data": result.data}, workspace=self.root)
        self.assertEqual(verify().status, "verified")
        result.data["replacement_offset"] = 0
        self.assertEqual(verify().status, "failed")

    def test_scan_cap_cannot_report_a_complete_empty_search(self):
        (self.root / "a.txt").touch()
        (self.root / "b.py").touch()
        with patch("chimera.tools.MAX_SCAN_FILES", 1):
            result = self.tools.run("search_files", {"pattern": "*.py"})
        self.assertEqual(result.data["files"], [])
        self.assertTrue(result.data["truncated"])

    def test_normalize_windows_paths_and_reject_traversal(self):
        result = self.tools.run("create_file", dict(path=r"sub\note.txt", content="hi"), approved=True)
        self.assertEqual(result.status, "completed")
        self.assertEqual((self.root / "sub" / "note.txt").read_text(), "hi")
        for name in ("sub/../other.txt", "sub/x:other.txt"):
            result = self.tools.run("create_file", dict(path=name, content="hi"), approved=True)
            self.assertEqual(result.status, "failed")

    def test_store_connections_closed_even_if_references_survive(self):
        import sqlite3
        from chimera.audit import AuditStore
        from chimera.goals import GoalStore
        from chimera.registry import Registry
        from chimera.workflow_engine import WorkflowPlanStore
        from chimera.database import transaction
        connections = []
        connect = sqlite3.connect
        def track(*args, **kwargs):
            connection = connect(*args, **kwargs)
            connections.append(connection)
            return connection
        path = self.root / "db"
        with patch("chimera.database.sqlite3.connect", side_effect=track):
            Registry(self.root)
            AuditStore(path)
            GoalStore(path)
            WorkflowPlanStore(path)
            AgentSessionStore(path)
            with transaction(path) as db:
                db.execute("CREATE TABLE probe(value INT)")
            with self.assertRaises(ValueError):
                with transaction(path) as db:
                    db.execute("INSERT INTO probe VALUES (1)")
                    raise ValueError("rollback")
            with transaction(path) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM probe").fetchone()[0], 0)
        for connection in connections:
            with self.assertRaises(sqlite3.ProgrammingError):
                connection.execute("SELECT 1")

    def test_active_version_and_rollback_are_consistent(self):
        from chimera.registry import Registry, IntegrityError
        from chimera.models import Capability, Lifecycle
        registry = Registry(self.root)
        source = self.root / "src"
        source.mkdir()
        for version in ("1", "2"):
            (source / "item.txt").write_text(version)
            registry.save(Capability("note", "Note", "docs", "Test",
                                     version=version, status=Lifecycle.ACCEPTED), source)
        (registry.artifacts / "note" / "2" / "item.txt").write_text("changed")
        with self.assertRaises(IntegrityError):
            registry.verify("note")
        restored = registry.rollback("note", "1")
        self.assertIs(restored.status, Lifecycle.ACCEPTED)
        self.assertTrue(registry.verify("note"))

    def test_workspace_alias_is_resolved_before_terminal_write(self):
        from chimera.workflow_benchmark import Script, CASES
        runtime = AgentRuntime(AgentSessionStore(self.root / "run.db"), Script(CASES[0]))
        alias = self.root / "sub" / ".."
        (self.root / "sub").mkdir()
        sid = runtime.create_session(alias, mode="build")
        self.assertEqual(Path(runtime.store.session(sid)["workspace"]), self.root)
        self.assertEqual(runtime.send(sid, CASES[0].prompt)["status"], "awaiting_approval")
        self.assertEqual(runtime.approve_pending(sid, True)["status"], "completed")
