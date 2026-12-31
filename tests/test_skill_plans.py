import json
import tempfile
import unittest
from pathlib import Path

from chimera.agent_runtime import AgentRuntime, AgentSessionStore
from chimera.learning import ProposedSkill
from chimera.skill_plans import plan_template, rank_key
from chimera.skill_validation import SkillRegressionHarness


def call(tool, **args):
    return dict(type="tool_call", tool=tool, arguments=args)


class Provider:
    def __init__(self):
        self.calls = 0

    def decide(self, messages, catalog, session=None):
        self.calls += 1
        if self.calls == 1:
            return call("agent.skill_plan", skill_id="report")
        latest = next(json.loads(m.content) for m in reversed(messages) if m.role == "tool")
        if self.calls == 2:
            self.plan = latest
            if latest["status"] == "failed":
                return {"type": "message", "content": "Cannot apply this procedure."}
            return call("agent.plan_step_update", step_key="procedure_1", status="in_progress")
        if self.calls == 3:
            return call("workspace.create_file", path="today.txt", content="new")
        if self.calls == 4:
            return call("agent.plan_read")
        if self.calls == 5:
            evidence = latest["result"]["execution_evidence"][0]
            return call("agent.plan_step_update", step_key="procedure_1", status="completed",
                        evidence_step_ids=[evidence["step_id"]], note="File contents matched")
        return {"type": "message", "content": "Done."}


class SkillPlanTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.model = Provider()
        self.runtime = AgentRuntime(AgentSessionStore(self.root / "run.db"), self.model)
        skill = ProposedSkill(
            skill_id="report", name="Write note", description="A standard note",
            version="1.0.0", source_session_id="old", required_permissions=["execution.write"],
            parameters_schema={}, expected_outputs=["path"], reusable_steps=[
                {"action": "workspace.create_file", "sanitized_arguments": {"path": "string", "content": "string"},
                 "revalidate_permissions": True, "expected_result_fields": ["path"]}],
        )
        self.runtime.skill_store.save(skill)
        self.assertEqual(self.runtime.validate_skill("report")["status"], "passed")
        self.runtime.skill_store.approve("report")

    def test_plan_reuses_order_and_needs_fresh_approval(self):
        sid = self.runtime.create_session(self.root, mode="build")
        first = self.runtime.send(sid, "Create a file using my approved note procedure.")
        self.assertEqual(first["status"], "awaiting_approval", first)
        self.assertFalse((self.root / "today.txt").exists())
        self.assertNotIn("today.txt", json.dumps(self.model.plan))
        done = self.runtime.approve_pending(sid, True)
        self.assertEqual(done["status"], "completed", done)
        self.assertEqual((self.root / "today.txt").read_text(), "new")
        self.assertEqual(self.runtime.skill_store.get("report")["success_count"], 1)

    def test_plan_mode_cannot_materialize_a_write(self):
        sid = self.runtime.create_session(self.root, mode="plan")
        self.runtime.send(sid, "Use the approved procedure.")
        self.assertEqual(self.model.plan["status"], "failed")
        self.assertIsNone(self.runtime.store.pending_tool(sid))
        self.assertFalse((self.root / "today.txt").exists())

    def test_changed_content_review_lock_and_missing_tool(self):
        skill = self.runtime.skill_store.get("report")
        tools = SkillRegressionHarness._registered_tools()
        for target in (dict(skill, version="2.0.0"), dict(skill, review_required=True),
                       dict(skill, status="proposed")):
            with self.assertRaises(ValueError):
                plan_template(target, tools, "build")
        with self.assertRaises(ValueError):
            plan_template(skill, [], "build")

    def test_relevance_beats_raw_popularity(self):
        relevant = {"name": "Report", "reusable_steps": [{"action": "workspace.create_workbook"}]}
        unrelated = {"name": "Document", "usage_count": 50}
        self.assertLess(rank_key(relevant, "Excel"), rank_key(unrelated, "Excel"))
        self.assertLess(rank_key(dict(unrelated, pinned=True), "Excel"), rank_key(relevant, "Excel"))

    def test_reading_procedure_is_not_a_successful_run(self):
        class Browser:
            count = 0

            def decide(self, messages, catalog, session=None):
                self.count += 1
                if self.count == 1:
                    return call("agent.skill_read", skill_id="report")
                return {"type": "message", "content": "Here is the procedure."}

        self.runtime.provider = Browser()
        sid = self.runtime.create_session(self.root, mode="build")
        self.runtime.send(sid, "Show the note procedure.")
        self.assertEqual(self.runtime.skill_store.get("report")["usage_count"], 0)

    def test_restarted_approval_credits_only_the_bound_task_once(self):
        sid = self.runtime.create_session(self.root, mode="build")
        first = self.runtime.send(sid, "Create a note using the approved procedure.")
        self.assertEqual(first["status"], "awaiting_approval")
        restarted = AgentRuntime(self.runtime.store, self.model)
        self.assertEqual(restarted.approve_pending(sid, True)["status"], "completed")
        task = restarted.task_store.latest_for_session(sid)
        store = restarted.skill_store
        self.assertFalse(store.record_use("report", "completed", task_id=task.task_id))
        self.assertEqual(store.get("report")["success_count"], 1)

    def test_skipped_step_is_partial(self):
        class Skipper:
            calls = 0

            def decide(self, messages, catalog, session=None):
                self.calls += 1
                if self.calls == 1:
                    return call("agent.skill_plan", skill_id="report")
                if self.calls == 2:
                    return call("agent.plan_step_update", step_key="procedure_1",
                                status="skipped", note="User requested a preview only")
                return {"type": "message", "content": "Skipped."}

        self.runtime.provider = Skipper()
        sid = self.runtime.create_session(self.root, mode="build")
        self.runtime.send(sid, "Preview the procedure")
        item = self.runtime.skill_store.get("report")
        self.assertEqual(item["success_count"], 0)
        self.assertEqual(item["last_outcome"], "partial")
