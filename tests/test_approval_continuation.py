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

    def test_stop_releases_waiting_task_across_restart(self):
        self.runtime.provider = Model(write("a.txt"))
        self.runtime.send(self.sid, self.prompt)
        self.assertTrue(self.runtime.cancel(self.sid))
        self.assertFalse(self.runtime.cancel(self.sid))
        self.assertIsNone(self.store.pending_tool(self.sid))
        self.assertEqual(self.runtime.task_store.latest_for_session(self.sid).status, "cancelled")
        restarted = AgentRuntime(self.store, Model(write("b.txt")))
        with self.assertRaises(ValueError):
            restarted.approve_pending(self.sid, True)
        self.assertEqual(restarted.send(self.sid, "Create b.txt")["status"], "awaiting_approval")
        self.assertFalse((self.root / "a.txt").exists())

    def test_stop_during_validation_beats_dispatch(self):
        self.runtime.provider = Model(write("a.txt"), DONE)
        self.runtime.send(self.sid, self.prompt)
        claim = self.runtime._claim_approval

        def cancel_first(pending):
            self.assertTrue(self.runtime.cancel(self.sid))
            claim(pending)

        with patch.object(self.runtime, "_claim_approval", side_effect=cancel_first):
            with self.assertRaisesRegex(ValueError, "already handled"):
                self.runtime.approve_pending(self.sid, True)
        self.assertFalse((self.root / "a.txt").exists())
        self.assertIsNone(self.store.pending_tool(self.sid))

    def test_claim_is_exclusive_across_workers(self):
        self.runtime.provider = Model(write("a.txt"))
        self.runtime.send(self.sid, self.prompt)
        pending = self.store.pending_tool(self.sid)
        worker = AgentRuntime(self.store, Model(DONE))
        self.runtime._claim_approval(pending)
        with self.assertRaisesRegex(ValueError, "already handled"):
            worker._claim_approval(pending)

    def test_replaced_arguments_invalidate_prior_review(self):
        self.runtime.provider = Model(write("a.txt"))
        self.runtime.send(self.sid, self.prompt)
        old = self.store.pending_tool(self.sid)
        self.store.set_pending_tool(self.sid, old["turn_id"], old["invocation_id"],
                                    old["tool"], write("b.txt")["arguments"])
        for granted in (True, False):
            with self.assertRaisesRegex(ValueError, "changed"):
                self.runtime.approve_pending(self.sid, granted, expected=old)
        with self.assertRaisesRegex(ValueError, "changed"):
            self.runtime._claim_approval(old)
        self.assertIsNotNone(self.store.pending_tool(self.sid))
        self.assertFalse((self.root / "b.txt").exists())

    def test_idle_stop_cannot_cancel_next_turn(self):
        self.assertFalse(self.runtime.cancel(self.sid))
        self.assertEqual(self.runtime.send(self.sid, "Hello")["status"], "completed")
