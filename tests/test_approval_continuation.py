import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from chimera.agent_runtime import AgentRuntime, AgentSessionStore


def write(name):
    return {"type": "tool_call", "tool": "workspace.create_file",
            "arguments": {"path": name, "content": "ok"}}


DONE = {"type": "message", "content": "Both outputs are ready"}


class Model:
    def __init__(self, *replies):
        self.replies = iter(replies)
        self.calls = 0

    def decide(self, messages, catalog, session=None, cancel_event=None):
        self.calls += 1
        reply = next(self.replies)
        if isinstance(reply, BaseException):
            raise reply
        return reply


class ApprovalContinuation(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.store = AgentSessionStore(self.root / "state.db")
        self.fallback = Model(DONE)
        self.runtime = AgentRuntime(self.store, self.fallback)
        self.sid = self.runtime.create_session(self.root, mode="build")
        self.prompt = "Create a.txt and b.txt"

    def test_selected_provider_retained_after_each_approval(self):
        selected = Model(write("a.txt"), write("b.txt"), DONE)
        with patch.object(self.runtime, "_provider_for", return_value=selected):
            self.runtime.send(self.sid, self.prompt)
            result = self.runtime.approve_pending(self.sid, True)
            self.assertEqual(result["status"], "awaiting_approval")
            self.assertFalse((self.root / "b.txt").exists())
            result = self.runtime.approve_pending(self.sid, True)
        self.assertEqual(result["status"], "completed")
        self.assertTrue((self.root / "b.txt").is_file())
        self.assertEqual(self.fallback.calls, 0)
        self.assertNotIn(self.sid, self.runtime._active_providers)
        self.assertNotIn(self.sid, self.runtime._cancel_events)

    def test_profile_unavailable_pauses_without_replay(self):
        with patch.object(self.runtime, "_provider_for", side_effect=[
                Model(write("a.txt")), RuntimeError("profile disabled")]):
            self.runtime.send(self.sid, self.prompt)
            result = self.runtime.approve_pending(self.sid, True)
        self.assertEqual(result["status"], "paused")
        self.assertEqual(self.fallback.calls, 0)
        self.assertEqual(self.store.session(self.sid)["state"], "idle")
        self.assertIsNone(self.store.pending_tool(self.sid))
        task = self.runtime.task_store.latest_for_session(self.sid)
        self.assertEqual(task.status, "paused")
        resumed = AgentRuntime(self.store, Model(write("b.txt"), DONE))
        pending = resumed.send(self.sid, "resume task " + task.task_id)
        self.assertEqual(pending["arguments"]["path"], "b.txt")
        self.assertEqual(resumed.approve_pending(self.sid, True)["status"], "completed")
        self.assertEqual(len(resumed.task_store.steps(task.task_id)), 2)

    def test_inference_timeout_leaves_recoverable_task(self):
        self.runtime.provider = Model(write("a.txt"), TimeoutError("offline"))
        self.runtime.send(self.sid, self.prompt)
        result = self.runtime.approve_pending(self.sid, True)
        self.assertEqual(result["status"], "paused")
        self.assertTrue((self.root / "a.txt").exists())
        self.assertIsNone(self.store.pending_tool(self.sid))
        self.assertEqual(self.runtime.task_store.latest_for_session(self.sid).status, "paused")
