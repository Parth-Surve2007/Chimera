import json
import tempfile
import unittest
from pathlib import Path

from chimera.agent_runtime import AgentRuntime, AgentSessionStore


def propose(tool, **args):
    return {"type": "tool_call", "tool": tool, "arguments": args}


class Reader:
    def __init__(self):
        self.actions = self.run()
        self.count = 0

    def run(self):
        keys = ("one", "two", "three")
        yield propose("agent.plan_write", steps=[
            {"key": key, "description": f"Read contents of {key}.txt",
             "allowed_tools": ["workspace.read_text"], "depends_on": list(keys[:i])}
            for i, key in enumerate(keys)])
        yield propose("agent.plan_step_update", step_key="two", status="in_progress")
        assert self.latest["status"] == "failed"
        assert self.latest["result"]["ready_steps"] == ["one"]
        for key in keys:
            yield propose("agent.plan_step_update", step_key=key, status="in_progress")
            yield propose("workspace.read_text", path=key + ".txt")
            yield propose("agent.plan_read")
            evidence = self.latest["result"]["execution_evidence"][-1]
            yield propose("agent.plan_step_update", step_key=key, status="completed",
                          evidence_step_ids=[evidence["step_id"]], note="Read-back matched the file")
        yield {"type": "message", "content": "Reviewed all three files."}

    def decide(self, messages, catalog, session=None):
        self.count += 1
        self.latest = next((json.loads(m.content) for m in reversed(messages) if m.role == "tool"), None)
        return next(self.actions)


class LongPlanTest(unittest.TestCase):
    def test_verified_progress_grants_continuation_after_rejected_plan_update(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for key in ("one", "two", "three"):
                (root / (key + ".txt")).write_text(key, encoding="utf-8")
            model = Reader()
            runtime = AgentRuntime(AgentSessionStore(root / "run.db"), model)
            session = runtime.create_session(root, mode="plan")
            result = runtime.send(session, "Inspect all three text files.")
            self.assertEqual(result["status"], "completed", result)
            task = runtime.task_store.latest_for_session(session)
            self.assertEqual(task.status, "completed")
            self.assertEqual(len(runtime.task_store.steps(task.task_id)), 3)
            self.assertEqual(model.count, 15)
            events = runtime.store.events(session)
            self.assertTrue(any(e.event_type == "task.plan.progress_budget" for e in events))

    def test_busywork_does_not_extend_budget(self):
        class Loop:
            calls = 0

            def decide(self, messages, catalog, session=None):
                self.calls += 1
                return propose("agent.plan_read")

        with tempfile.TemporaryDirectory() as folder:
            model = Loop()
            runtime = AgentRuntime(AgentSessionStore(Path(folder) / "run.db"), model)
            session = runtime.create_session(Path(folder))
            result = runtime.send(session, "Inspect the files.")
            self.assertEqual(result["status"], "failed")
            self.assertEqual(model.calls, 8)
