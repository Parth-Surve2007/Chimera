import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from chimera.agent_runtime import AgentRuntime, AgentSessionStore
from chimera.task_planning import OutcomeTaskStore


class EditRecoveryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / "notes.txt"
        self.path.write_bytes(b"one two")
        self.db = self.root / "test.db"

    def exercise(self, *, inspect=True, new_text="three", duplicate_id=False):
        digest = hashlib.sha256(self.path.read_bytes()).hexdigest()
        def patch(expected, value):
            return {"type": "tool_call", "tool": "workspace.edit_file",
                    "arguments": {"path": "notes.txt", "old_text": "two", "new_text": value,
                                  "expected_sha256": expected},
                    "invocation_id": "patch" if duplicate_id else expected}
        calls = [patch("0" * 64, "three")]
        if inspect:
            calls.append({"type": "tool_call", "tool": "workspace.inspect_file",
                          "arguments": {"path": "notes.txt"}})
        calls.extend([patch(digest, new_text), {"type": "message", "content": "Finished"}])

        class Model:
            def decide(self, messages, catalog, session=None):
                return calls.pop(0)

        runtime = AgentRuntime(AgentSessionStore(self.db), Model())
        session = runtime.create_session(self.root, mode="build")
        result = runtime.send(session, "Replace two with three in notes.txt")
        self.assertEqual(result["status"], "awaiting_approval", result)
        self.assertEqual(self.path.read_bytes(), b"one two")
        self.assertEqual(result["arguments"]["expected_sha256"], digest)
        runtime.approve_pending(session, True)
        store = OutcomeTaskStore(self.db)
        task = store.latest_for_session(session)
        return store, task, runtime.store.messages(session)

    def test_verified_fresh_patch_resolves_only_stale_preflight(self):
        store, task, messages = self.exercise()
        self.assertEqual(self.path.read_bytes(), b"one three")
        self.assertEqual(task.status, "completed")
        self.assertEqual(store.completion_blockers(task.task_id), [])
        steps = store.steps(task.task_id)
        self.assertEqual([s["status"] for s in steps], ["blocked", "completed", "completed"])
        first = next(json.loads(m.content) for m in messages if m.role == "tool")
        self.assertEqual(first["recovery"]["kind"], "stale_edit")
        store.record_verification(task.task_id, steps[-1]["step_id"], {
            "status": "unknown", "verifier_id": "workspace.edit_file.postcondition"})
        self.assertFalse(store.can_complete(task.task_id))

    def test_different_patch_does_not_resolve_conflict(self):
        store, task, _ = self.exercise(new_text="four")
        self.assertFalse(store.can_complete(task.task_id))

    def test_guessing_current_hash_without_inspection_is_insufficient(self):
        store, task, _ = self.exercise(inspect=False)
        self.assertFalse(store.can_complete(task.task_id))

    def test_reused_model_id_does_not_replace_history(self):
        store, task, _ = self.exercise(duplicate_id=True)
        steps = store.steps(task.task_id)
        self.assertNotEqual(steps[0]["invocation_id"], steps[-1]["invocation_id"])
        self.assertEqual(steps[0]["status"], "blocked")
