import asyncio
import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from chimera.registry import Registry
from chimera.ui import MainWindow


@pytest.fixture
def window(tmp_path, monkeypatch):
    pytest.importorskip("flet")
    monkeypatch.setenv("CHIMERA_INTRO", "0")
    monkeypatch.setenv("CHIMERA_DATA_DIR", str(tmp_path))
    page = SimpleNamespace(window=SimpleNamespace(), services=[], add=Mock(), update=Mock())
    return MainWindow(page, Registry(tmp_path))


def test_result_status_uses_only_runtime_verification(window):
    payload = {"status": "completed", "result": {"verification": {"status": "verified"}}}
    assert window._tool_card(json.dumps(payload)).subtitle.value == "Completed"
    payload["verification"] = {"status": "unknown"}
    assert "Unverified" in window._tool_card(json.dumps(payload)).subtitle.value
    payload["verification"] = {"status": "failed", "reason": "File missing"}
    failed = window._tool_card(json.dumps(payload))
    assert failed.expanded and "File missing" in failed.controls[0].content.value
    payload["verification"] = {"status": "verified", "evidence": {"path": "result.pdf"}}
    verified = window._tool_card(json.dumps(payload))
    assert verified.subtitle.value == "Verified" and not verified.expanded
    assert "result.pdf" in verified.controls[0].content.value


def test_resume_from_reopened_chat_keeps_draft_and_rejects_stale_click(window):
    from chimera.providers.ollama_failures import OllamaRequestError

    runtime = window.agent_runtime
    sid = window.agent_session_id
    with patch.object(runtime, "_decide", side_effect=[
        OllamaRequestError("Runner stopped", status_code=500),
        {"type": "message", "content": "Back online"},
    ]) as decide:
        paused = runtime.send(sid, "Review my workspace")
        assert paused["status"] == "paused"
        window._new_agent_session()
        window._resume_agent_session(sid)
        window.task_field.value = "Unsent draft"
        resume = window._task_progress_card().controls[0].content.controls[-1]
        asyncio.run(resume.on_click(None))
        assert runtime.task_store.get(paused["task_id"]).status == "completed"
        assert window.task_field.value == "Unsent draft"
        asyncio.run(resume.on_click(None))
        assert decide.call_count == 2


def test_resume_checks_pending_approval_mode_and_session(window):
    runtime = window.agent_runtime
    sid = window.agent_session_id
    task = runtime.task_store.create(sid, "Draft", mode="build")
    runtime.task_store.transition(task, "paused")
    button = window._task_progress_card().controls[0].content.controls[-1]
    assert button.disabled
    with patch.object(runtime, "send") as send:
        asyncio.run(button.on_click(None))
        window.agent_store.set_mode(sid, "build")
        with patch.object(window.agent_store, "pending_tool", return_value={"tool": "pending"}):
            asyncio.run(button.on_click(None))
        window._new_agent_session()
        asyncio.run(button.on_click(None))
        send.assert_not_called()


def test_pause_details_are_available_without_filling_the_chat(window):
    command = "resume task " + "a" * 32
    notice = f"Continuation paused. Runner stopped. (time_utc=now) Check the result, then use '{command}'."
    card = window._chat_bubble("assistant", notice)
    assert not card.expanded and "Runner stopped" in card.title.value
    assert "time_utc" not in card.title.value
    assert card.controls[0].content.value == notice
    assert window._chat_bubble("assistant", "Ordinary reply").content.value == "Ordinary reply"
    bubble = window._chat_bubble("user", command).controls[-1].controls[0].content
    assert bubble.value == "Resume task" and bubble.tooltip == command


def test_pending_approval_preserves_draft_and_blocks_new_work(window):
    window.pending_agent_approval = {"invocation_id": "pending", "tool": "workspace.create_file"}
    window.task_field.value = "My next task"
    window._show_overview()
    assert not window.send_button.visible and window.stop_button.visible
    assert window.workflow_button.disabled and window.mode_button.disabled
    asyncio.run(window._run_multi_capability_workflow())
    asyncio.run(window._send_conversation())
    assert window.task_field.value == "My next task"
    window.pending_agent_approval = None
    window._sync_chat_controls()
    assert window.send_button.visible and not window.workflow_button.disabled
