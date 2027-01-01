import json
from types import SimpleNamespace

def test_first_run_chat_renders_persisted_user_assistant_and_tool_messages():
    from chimera.ui import MainWindow

    class Store:
        def messages(self, _session_id):
            return [
                SimpleNamespace(role="user", content="Inspect this project", created_at=""),
                SimpleNamespace(role="tool", content=json.dumps({"tool":"workspace.list_files","status":"completed","result":{"files":["README.md"]}}), created_at=""),
                SimpleNamespace(role="assistant", content="I found README.md.", created_at=""),
            ]

    window = object.__new__(MainWindow)
    window.agent_store = Store()
    window.agent_session_id = "test-session"
    window.conversation_messages = []
    window.task_busy = False
    window.last_turn_notice = None
    window.pending_agent_approval = None
    controls = window._conversation_content()
    assert len(controls) == 3


def test_chat_ui_exposes_local_protocol_verification_and_monochrome_theme():
    from chimera import ui
    assert ui.BG == "#000000" and ui.ACCENT == "#C5C5C5" and ui.FOCUS == "#E0E0E0"
    assert ui.SURFACE == "#0A0A0A" and hasattr(ui, "_background_gradient")
    assert hasattr(ui.MainWindow, "_verify_local_agent")
    assert hasattr(ui.MainWindow, "_chat_sidebar")


def test_empty_conversation_shows_welcome_outside_the_transcript(tmp_path):
    from chimera.ui import MainWindow, ft

    window = object.__new__(MainWindow)
    window.agent_store = SimpleNamespace(
        messages=lambda sid: [],
        session=lambda sid: {"mode": "plan"},
        session_model=lambda sid: {},
        recent_conversations=lambda: [],
    )
    window.workspace_path = tmp_path
    window.page = SimpleNamespace(update=lambda: None)
    window.body = ft.Container()
    window.agent_session_id = "empty-session"
    window.conversation_messages = []
    window.task_busy = False
    window.last_turn_notice = None
    window.pending_agent_approval = None

    window._show_overview()

    assert window.chat_feed.controls == []
    assert not window.feed_area.visible
    assert window.welcome.visible and window.welcome.content.value == "What are we working on?"
    assert window.chat_model_state_text.value == "Choose model"
    assert not window.task_field.disabled
