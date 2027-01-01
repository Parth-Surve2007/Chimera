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


def test_installed_model_selection_keeps_draft_and_default(window):
    from chimera.ollama_hardware import Snapshot

    window.task_field.value = "Make a parts inventory"
    machine = Snapshot(None, None, {
        "small:latest": {}, "hosted:cloud": {}, "remote": {"remote_host": "example"},
        "large:70b-cloud": {},
    }, {})
    rows = window._installed_model_rows(machine, [])
    assert len(rows) == 2
    assert window.profile_store.list() == []
    rows[1].content.controls[-1].on_click(None)
    profile, = window.profile_store.list()
    assert profile.model_id == "small:latest" and profile.context_limit == 4096
    assert profile.agent_capable and not profile.hosted
    assert window.profile_store.default() is None
    assert window._installed_model_rows(machine, [profile]) == []
    assert window.current_view == "chat" and window.task_field.value == "Make a parts inventory"
    assert window.chat_model_state_text.value == "Local · small:latest"


def test_installed_model_does_not_replace_profiles_or_interrupt_work(window):
    from chimera.model_hub import ModelProfile

    window.task_busy = True
    window._use_installed_model("small", 4096)
    assert not window.profile_store.list()
    window.task_busy = False
    old = ModelProfile("ollama:small", "other", "existing", True)
    window.profile_store.save(old)
    saved = window.profile_store.path.read_bytes()
    window._use_installed_model("small", 4096)
    assert window.profile_store.path.read_bytes() == saved
    assert window._selected_agent_profile() is None
