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

    async def test_legacy_workspace_review_is_scoped_to_project_and_objective(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            project = root / "project"
            project.mkdir()
            window = MainWindow.__new__(MainWindow)
            window.registry = SimpleNamespace(data_dir=root / "data")
            window.task_busy = False
            window.workspace_path = project
            window.task_field = SimpleNamespace(value="Make report")
            window._toast, window._show_runs = Mock(), Mock()
            plan = {"operations": [{"operation_id": "create_artifact",
                                    "arguments": {"name": "x.txt", "content": "hello"}}]}
            with patch("chimera.ui.LocalModelProvider") as provider, patch("chimera.ui.config_from_env"):
                provider.return_value.status.return_value.state = "ready"
                provider.return_value.structured_with_metrics.return_value = (plan, {})
                await window._execute_workspace()
                self.assertEqual(window.pending_execution_plan, plan)
                window.workspace_path = root
                await window._execute_workspace(approve_writes=True)
                self.assertFalse(list(root.rglob("x.txt")))
                window.workspace_path = project
                window.task_field.value = "Different"
                await window._execute_workspace(approve_writes=True)
                self.assertFalse(list(root.rglob("x.txt")))
                window.task_field.value = "Make report"
                await window._execute_workspace(approve_writes=True)
                self.assertEqual([p.read_bytes() for p in project.rglob("x.txt")], [b"hello"])
                self.assertIsNone(window.pending_execution_plan)
                provider.return_value.structured_with_metrics.assert_called_once()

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

    def test_workflow_review_after_restart_updates_only_the_original_step(self):
        from chimera.workflow_engine import WorkflowPlan, WorkflowStep, RiskLevel
        from chimera.workflow_integration import AgenticWorkflowOrchestrator

        runtime = AgentRuntime(AgentSessionStore(self.root / "db"), None)
        sid = runtime.create_session(self.root, mode="build")
        workflow = AgenticWorkflowOrchestrator(runtime, runtime.task_store, self.root)
        def plan(task_id, **kwargs):
            step = WorkflowStep("b1", 0, "report", "workspace", "create_artifact",
                dict(name="x.txt", content="hello"), [], None, RiskLevel.LOW, ["execution.write"], True)
            return WorkflowPlan("a1", task_id, "report", [step], "2026-12-31T00:00:00+00:00")
        with patch.object(workflow.planner, "create_plan", side_effect=plan):
            result = workflow.execute_objective(sid, "Make a report")
        self.assertEqual(result["status"], "awaiting_approval", result)
        pending = runtime.store.pending_tool(sid)
        runtime = AgentRuntime(AgentSessionStore(self.root / "db"), None)
        workflow = AgenticWorkflowOrchestrator(runtime, runtime.task_store, self.root)
        for approved in (True, False):
            with self.assertRaisesRegex(ValueError, "changed"):
                workflow.approve_pending(sid, approved, expected=dict(pending, created_at="stale"))
        self.assertEqual(runtime.store.pending_tool(sid), pending)
        self.assertEqual(workflow.approve_pending(sid, True, expected=pending)["status"], "completed")
        with self.assertRaisesRegex(ValueError, "no pending"):
            workflow.approve_pending(sid, True, expected=pending)
        steps = runtime.task_store.steps(result["task_id"])
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0]["status"], "completed")
        self.assertIsNone(runtime.store.pending_tool(sid))

    def test_workspace_plan_validated_before_first_write(self):
        from chimera.agent_loop import execute_objective, plan_prompt
        provider = Mock()
        provider.status.return_value.state = "ready"
        write = {"operation_id": "create_file", "arguments": {"path": "x.txt", "content": "hello"}}
        read = {"operation_id": "list_files"}
        for items in ([], [write] + [read] * 6, [write, {"operation_id": "computer.launch"}],
                      [write, dict(read, arguments=42)]):
            trace = execute_objective("report", self.root, self.root / "runs" / "artifacts" / "1",
                                      provider, True, {"operations": items})
            self.assertEqual(trace["status"], "blocked")
            self.assertFalse((self.root / "x.txt").exists())
        self.assertNotIn("computer.launch", plan_prompt("report"))
        self.assertEqual(self.tools.run("computer.launch", {}).status, "failed")

    def test_independent_verification_failure_cannot_be_overridden(self):
        from chimera.result_verification import ResultVerifier
        verify = ResultVerifier().verify
        result = {"status": "completed", "data": {"content": ""}}
        self.assertEqual(verify("workspace", "read_text", result).status, "verified")
        result["verification"] = {"status": "failed", "reason": "changed"}
        self.assertEqual(verify("workspace", "read_text", result).status, "failed")
        path = self.root / "x.txt"
        path.write_bytes(b"wrong")
        result = {"status": "completed", "data": {"artifact": str(path), "bytes": 5},
                  "verification": {"status": "verified", "evidence": {
                      "sha256": hashlib.sha256(b"right").hexdigest()}}}
        self.assertEqual(verify("workspace", "create_artifact", result).status, "failed")

    def test_event_notification_uses_exact_insert_without_reloading_history(self):
        store = AgentSessionStore(self.root / "db")
        runtime = AgentRuntime(store, None)
        sid = runtime.create_session(self.root)
        seen = []
        runtime.subscribe(sid, seen.append)
        with patch.object(store, "events", side_effect=AssertionError("full history read")):
            runtime._record(sid, "test", {"n": 1})
        self.assertEqual(seen, [store.events(sid)[-1]])
        self.assertEqual(store.list_sessions(self.root / "child" / "..")[0]["session_id"], sid)

    def test_planning_exception_releases_task(self):
        from chimera.workflow_integration import AgenticWorkflowOrchestrator
        runtime = AgentRuntime(AgentSessionStore(self.root / "db"), None)
        sid = runtime.create_session(self.root, mode="build")
        workflow = AgenticWorkflowOrchestrator(runtime, runtime.task_store, self.root)
        with patch.object(workflow.planner, "create_plan", side_effect=ValueError("bad plan")):
            with self.assertRaisesRegex(ValueError, "bad plan"):
                workflow.execute_objective(sid, "Make a report")
        self.assertEqual(runtime.task_store.latest_for_session(sid).status, "failed")
        self.assertNotIn(sid, runtime._tasks)

    def test_search_reports_excluded_directories_and_nontext_scan_limit(self):
        (self.root / "a.bin").touch()
        (self.root / "b").mkdir()
        (self.root / "b" / "c.txt").write_bytes(b"match")
        with patch("chimera.tools.MAX_SCAN_DIRS", 1):
            for op, args in [("list_files", {}), ("search_files", {"pattern": "*.txt"}),
                             ("search_text", {"query": "match"})]:
                self.assertTrue(self.tools.run(op, args).data["truncated"])
        with patch("chimera.tools.MAX_SCAN_FILES", 1):
            self.assertTrue(self.tools.run("search_text", {"query": "match"}).data["truncated"])
        self.assertFalse(self.tools.run("search_text", {"query": "match"}).data["truncated"])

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
