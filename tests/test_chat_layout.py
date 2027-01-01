from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from chimera import ui
from chimera.agent_runtime import AgentSessionStore
from chimera.registry import Registry


def test_recent_titles_skip_empty_sessions_before_applying_limit(tmp_path):
    store = AgentSessionStore(tmp_path / "chat.db")
    sid = store.create_session(tmp_path, None)
    store.add_message(sid, "user", "Review\n  this project")
    store.add_message(sid, "user", "A follow-up")
    store.create_session(tmp_path, None)
    assert store.recent_conversations(limit=1) == [(sid, "Review this project")]


@pytest.fixture
def window(tmp_path, monkeypatch):
    pytest.importorskip("flet")
    monkeypatch.setenv("CHIMERA_INTRO", "0")
    monkeypatch.setenv("CHIMERA_DATA_DIR", str(tmp_path))
    page = SimpleNamespace(window=SimpleNamespace(), services=[], add=Mock(), update=Mock())
    return ui.MainWindow(page, Registry(tmp_path))


def visible_labels(control):
    if not control.visible:
        return
    if isinstance(control, ui.ft.Text):
        yield control.value
    for child in getattr(control, "controls", []):
        yield from visible_labels(child)
    if isinstance(getattr(control, "content", None), ui.ft.Control):
        yield from visible_labels(control.content)


def test_chat_has_one_brand_and_composer(window):
    labels = list(visible_labels(window.shell))
    assert labels.count("Chimera") == labels.count("New chat") == 1
    assert "Capabilities" not in labels and "Settings" in labels
    assert window.welcome.visible and not window.feed_area.visible
    assert window.task_field.shift_enter
    window.task_field.value = "Keep my draft"
    window._toggle_agent_mode()
    assert window.task_field.value == "Keep my draft"
    assert "Build" in visible_labels(window.shell)


def test_first_message_and_return_from_busy_state(window):
    window.agent_store.add_message(window.agent_session_id, "user", "Open my project")
    window.task_busy = True
    window._sync_chat_controls()
    window._refresh_chat_feed()
    assert window.feed_area.visible and not window.welcome.visible
    assert window.stop_button.visible and not window.send_button.visible
    window._show_overview()
    window.task_busy = False
    window._sync_chat_controls()
    window._refresh_chat_feed()
    assert window.send_button.visible and not window.stop_button.visible
    assert not window.workflow_button.disabled and not window.mode_button.disabled
    assert "Open my project" in visible_labels(window.recent_chats)
    assert not window._tool_card('{"status":"completed"}').expanded
    assert window._tool_card('{"status":"blocked"}').expanded
