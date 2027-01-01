from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from chimera.action_verification import VerificationResult
from chimera.agent_runtime import AgentRuntime, AgentSessionStore


@pytest.mark.parametrize("check", ["failed", "unknown"])
def test_unconfirmed_write_stops_before_next_decision(tmp_path, monkeypatch, check):
    decide = Mock(side_effect=[
        {"type": "tool_call", "tool": "workspace.create_file",
         "arguments": {"path": "draft.txt", "content": "Original"}},
        {"type": "tool_call", "tool": "workspace.create_file",
         "arguments": {"path": "copy.txt", "content": "Original"}},
    ])
    store = AgentSessionStore(tmp_path / "run.db")
    runtime = AgentRuntime(store, SimpleNamespace(config=None, decide=decide))
    sid = runtime.create_session(tmp_path, mode="build")
    first = runtime.send(sid, "Create draft.txt and then copy it to copy.txt")
    assert first["status"] == "awaiting_approval"
    original = runtime._verify_action_result
    draft = tmp_path / "draft.txt"

    def inspect(*args, **kwargs):
        assert draft.read_text() == "Original"
        if check == "failed":
            draft.write_text("External change")
            return original(*args, **kwargs)
        return VerificationResult("unknown", "fixture.readback", {}, "File unavailable")

    monkeypatch.setattr(runtime, "_verify_action_result", inspect)
    outcome = runtime.approve_pending(sid, True)
    assert outcome["status"] == "failed"
    assert "independently verified" in outcome["error"]
    assert decide.call_count == 1
    assert store.pending_tool(sid) is None and not (tmp_path / "copy.txt").exists()
    task = runtime.task_store.latest_for_session(sid)
    assert task.status == "failed"
    step, = runtime.task_store.steps(task.task_id)
    assert step["status"] == "completed"
    assert runtime.task_store.verification_for_step(task.task_id, step["step_id"])["status"] == check
    assert draft.read_text() == ("External change" if check == "failed" else "Original")
    with pytest.raises(ValueError, match="no pending"):
        runtime.approve_pending(sid, True)
