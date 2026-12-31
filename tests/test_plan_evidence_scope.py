import tempfile
import unittest
from pathlib import Path

from chimera.task_planning import OutcomeTaskStore


class EvidenceScopeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "plan.db"
        self.store = OutcomeTaskStore(self.db)
        self.task = self.store.create("conversation", "Read each file")
        self.tool = "workspace.read_text"
        self.store.write_plan(self.task, [
            {"key": key, "description": f"Read {key}.txt in this workspace",
             "allowed_tools": [self.tool], "depends_on": deps}
            for key, deps in [("first", []), ("second", ["first"])]
        ])

    def proof(self):
        step = self.store.add_step(self.task, "Read a file", self.tool)
        self.store.step_transition(step, "completed")
        self.check(step, "verified")
        return step

    def check(self, step, status):
        self.store.record_verification(self.task, step,
            {"status": status, "verifier_id": "fixture.read"})

    def start(self, name):
        self.store.update_plan_step(self.task, name, "in_progress")

    def finish(self, name, step):
        self.store.update_plan_step(self.task, name, "completed", [step], "Verified file contents")

    def test_cannot_use_an_execution_from_before_activation(self):
        earlier = self.proof()
        self.start("first")
        self.store = OutcomeTaskStore(self.db)
        with self.assertRaisesRegex(ValueError, "before"):
            self.finish("first", earlier)

    def test_same_tool_different_step_requires_new_execution(self):
        self.start("first")
        first = self.proof()
        self.finish("first", first)
        self.start("second")
        with self.assertRaisesRegex(ValueError, "before"):
            self.finish("second", first)
        self.finish("second", self.proof())
        self.assertTrue(self.store.can_complete(self.task))
        self.check(first, "failed")
        self.assertFalse(self.store.can_complete(self.task))
        self.check(first, "verified")
        self.assertTrue(self.store.can_complete(self.task))

    def test_withdrawn_verification_blocks_ready_step_and_active_dispatch(self):
        self.start("first")
        first = self.proof()
        self.finish("first", first)
        self.check(first, "unknown")
        self.assertEqual(self.store.read_plan(self.task)["ready_steps"], [])
        with self.assertRaisesRegex(ValueError, "verification"):
            self.start("second")
        self.check(first, "verified")
        self.start("second")
        self.check(first, "failed")
        self.assertFalse(self.store.plan_tool_allowed(self.task, self.tool)[0])
        with self.assertRaisesRegex(ValueError, "verification"):
            self.finish("second", self.proof())

    def test_crash_recovery_cannot_override_a_later_rejection(self):
        from chimera.database import transaction
        self.start("first")
        key = self.store.add_step(self.task, "Read", self.tool)
        self.store.step_transition(key, "completed", invocation_id="one")
        with transaction(self.db) as db:
            self.store._event(db, self.task, "tool.completed", {
                "tool": self.tool, "invocation_id": "one", "status": "completed",
                "verification": {"status": "verified", "verifier_id": "fixture.observed"},
            })
        self.store.read_plan(self.task)
        self.assertEqual(self.store.verification_for_step(self.task, key)["status"], "verified")
        with transaction(self.db) as db:
            db.execute("UPDATE agent_task_verifications SET source_event_id=NULL")
        self.check(key, "failed")
        self.store.read_plan(self.task)
        self.assertEqual(self.store.verification_for_step(self.task, key)["status"], "failed")
