from pathlib import Path
from types import SimpleNamespace

from chimera.agent_runtime import AgentRuntime, AgentSessionStore
from chimera.computer_use import WindowObservation, WindowsComputerUse
from chimera.local_model import LocalModelConfig, LocalModelProvider
from chimera.tools import WorkspaceTools


class _UnusedProvider:
    config = SimpleNamespace(model_path=None)


def test_workspace_file_creation_is_bounded_and_requires_approval(tmp_path):
    tools = WorkspaceTools(tmp_path, tmp_path / ".chimera-agent-artifacts" / "session")
    arguments = {"path": "notes/hello.txt", "content": "Chimera is ready."}
    pending = tools.run("create_file", arguments, approved=False)
    assert pending.status == "awaiting_approval"
    assert not (tmp_path / "notes" / "hello.txt").exists()

    completed = tools.run("create_file", arguments, approved=True)
    target = tmp_path / "notes" / "hello.txt"
    assert completed.status == "completed"
    assert completed.data["path"] == "notes/hello.txt"
    assert target.read_text(encoding="utf-8") == "Chimera is ready."

    duplicate = tools.run("create_file", arguments, approved=True)
    assert duplicate.status == "failed"
    assert "refusing to overwrite" in duplicate.error


def test_workspace_file_creation_rejects_path_escape_and_unsupported_extension(tmp_path):
    tools = WorkspaceTools(tmp_path, tmp_path / "out")
    escaped = tools.run("create_file", {"path": "../outside.txt", "content": "x"}, approved=True)
    unsupported = tools.run("create_file", {"path": "payload.exe", "content": "x"}, approved=True)
    assert escaped.status == "failed" and "escapes" in escaped.error
    assert unsupported.status == "failed" and "extensions" in unsupported.error


def test_runtime_requires_build_approval_for_workspace_file_creation(tmp_path):
    class DecidingProvider:
        config = SimpleNamespace(model_path=None)

        def __init__(self):
            self.decisions = iter([
                {"type": "tool_call", "tool": "workspace.create_file", "arguments": {
                    "path": "notes/approved.txt", "content": "created only after approval",
                }, "invocation_id": "create-file-1"},
                {"type": "message", "content": "The file was created and verified."},
            ])

        def decide(self, messages, catalog, session=None):
            return next(self.decisions)

    runtime = AgentRuntime(AgentSessionStore(tmp_path / "chimera.db"), DecidingProvider())
    session_id = runtime.create_session(tmp_path, mode="build")
    pending = runtime.send(session_id, "Create a text file.")
    target = tmp_path / "notes" / "approved.txt"
    assert pending["status"] == "awaiting_approval" and not target.exists()

    completed = runtime.approve_pending(session_id, True)
    assert completed["status"] == "completed"
    assert target.read_text(encoding="utf-8") == "created only after approval"


def test_desktop_inventory_omits_blank_helper_windows_and_is_compact(tmp_path):
    backend = WindowsComputerUse(tmp_path)
    backend._windows = lambda: [
        WindowObservation(1, 10, "", "DummyDWMListenerWindow", True),
        WindowObservation(2, 11, "Untitled - Notepad", "Notepad", True),
    ]
    backend.process_path = lambda pid: r"C:\\Windows\\System32\\notepad.exe" if pid == 11 else None
    applications = backend.list_applications()
    assert len(applications) == 1
    assert applications[0]["pid"] == 11
    assert applications[0]["executable"].endswith("notepad.exe")
    assert applications[0]["windows"] == [{"hwnd": 2, "pid": 11, "title": "Untitled - Notepad"}]


def test_agent_tool_catalog_exposes_bounded_app_discovery_without_workspace(tmp_path):
    runtime = AgentRuntime(AgentSessionStore(tmp_path / "chimera.db"), _UnusedProvider())
    catalog = runtime._protocol_catalog({"session_id": "session-a", "workspace": None})
    ids = {tool["id"] for tool in catalog["tools"]}
    assert "computer.list_applications" in ids
    assert "computer.list_windows" not in ids
    assert "computer.inspect_window" not in ids
    assert "computer.launch" in ids and "workspace.create_file" not in ids


def test_agent_tool_catalog_exposes_file_creation_only_with_workspace(tmp_path):
    runtime = AgentRuntime(AgentSessionStore(tmp_path / "chimera.db"), _UnusedProvider())
    catalog = runtime._protocol_catalog({"session_id": "session-a", "workspace": str(tmp_path)})
    ids = {tool["id"] for tool in catalog["tools"]}
    assert "workspace.create_file" in ids
    assert "computer.list_applications" in ids
    assert "computer.list_windows" not in ids


def test_local_agent_prompt_compacts_history_and_omits_backend_inventory():
    provider = LocalModelProvider(LocalModelConfig(None, None, context=2048, max_tokens=256))
    captured = {}

    def fake_structured(prompt, **kwargs):
        captured["prompt"] = prompt
        return {"type": "message", "content": "Please attach the target folder first."}, {"context": 2048}

    provider.structured_with_metrics = fake_structured
    messages = [
        SimpleNamespace(role="tool", content='{"tool":"computer.list_applications","result":{"items":[{"pid":1,"executable":"notepad.exe","windows":[{"title":"Untitled"}]}]}}'),
        SimpleNamespace(role="user", content="Create a text file."),
    ]
    inventory = [{"backend": "win32", "description": "unused inventory payload " * 100} for _ in range(40)]
    result = provider.decide(
        messages,
        {"tools": [{"id": "computer.launch", "description": "Launch an approved app " * 30,
                    "arguments": {"executable": "string"}, "permission": "computer.launch"}],
         "authorized_applications": [], "interaction_inventory": inventory},
        session={"mode": "plan", "workspace": None},
    )
    assert result["type"] == "message"
    prompt_budget = max(3200, int(max(256, provider.config.context - provider.config.max_tokens - 128) * 3.2))
    assert len(captured["prompt"]) <= prompt_budget
    assert "interaction_inventory" not in captured["prompt"]
    assert "unused inventory payload" not in captured["prompt"]
    assert "Visible desktop application inventory" in captured["prompt"]
    assert "- notepad.exe: Untitled" in captured["prompt"]
    assert "No user-facing applications found" not in captured["prompt"]


def test_new_local_model_context_default_is_memory_conscious():
    config = LocalModelConfig(None, None)
    assert config.context == 4096
    assert config.max_tokens == 384
    assert config.threads == 4


def test_ui_removes_verify_controls_and_optional_langflow_setup():
    ui = (Path(__file__).parents[1] / "chimera" / "ui.py").read_text(encoding="utf-8")
    assert "VERIFY MODEL" not in ui
    assert "VERIFY AGENT PROTOCOL" not in ui
    assert "INSTALL LANGFLOW" not in ui and "LangflowService" not in ui
    assert 'font_family=getattr(self, "logo_font_family", "Segoe UI")' in ui
    assert 'tooltip="Return to the Chimera chat"' in ui
    assert "await self._approve_agent_tool(True, card)" in ui
    assert "await self._approve_agent_tool(False, card)" in ui
    assert 'self._button("Approve action", approve_card)' in ui
    assert "self.page.run_task(self._watch_agent)" not in ui
    assert "auto_scroll=True" in ui
    assert "self._context_rail()," not in ui
    assert "self.agent_store.recent_conversations()" in ui
    assert "APPLY LOW-MEMORY PRESET" in ui
    assert "def _apply_low_memory_preset" in ui


def test_workspace_file_creation_rejects_absolute_host_paths_before_approval(tmp_path):
    tools = WorkspaceTools(tmp_path, tmp_path / "out")
    result = tools.run(
        "create_file",
        {"path": "/home/user/Desktop/hello.txt", "content": "Hello World"},
        approved=False,
    )
    assert result.status == "failed"
    assert "workspace-relative" in result.error
    assert not (tmp_path / "hello.txt").exists()


def test_workspace_file_creation_rejects_windows_drive_paths_on_all_platforms(tmp_path):
    tools = WorkspaceTools(tmp_path, tmp_path / "out")
    result = tools.run(
        "create_file",
        {"path": r"C:\Users\Parth\Desktop\hello.txt", "content": "Hello World"},
        approved=False,
    )
    assert result.status == "failed"
    assert "workspace-relative" in result.error
    assert not (tmp_path / "C:" / "Users" / "Parth" / "Desktop" / "hello.txt").exists()


def test_runtime_rejects_invalid_create_file_path_before_operator_approval(tmp_path):
    class DecidingProvider:
        config = SimpleNamespace(model_path=None)

        def __init__(self):
            self.decisions = iter([
                {"type": "tool_call", "tool": "workspace.create_file", "arguments": {
                    "path": "/home/user/Desktop/hello.txt", "content": "Hello World",
                }, "invocation_id": "absolute-path"},
                {"type": "message", "content": "The supplied path was invalid; no file was written."},
            ])

        def decide(self, messages, catalog, session=None):
            return next(self.decisions)

    runtime = AgentRuntime(
        AgentSessionStore(tmp_path / "chimera.db"),
        DecidingProvider(),
    )
    session_id = runtime.create_session(tmp_path, mode="build")
    result = runtime.send(session_id, "Create hello.txt on the Desktop.")

    assert result["status"] == "completed"
    assert runtime.store.pending_tool(session_id) is None
    assert not (tmp_path / "hello.txt").exists()
    tool_messages = [
        message for message in runtime.store.messages(session_id)
        if message.role == "tool"
    ]
    assert tool_messages
    payload = __import__("json").loads(tool_messages[0].content)
    assert payload["status"] == "failed"
    assert "workspace-relative" in payload["error"]


def test_workspace_file_creation_supports_common_source_files(tmp_path):
    tools = WorkspaceTools(tmp_path, tmp_path / "out")
    result = tools.run(
        "create_file",
        {"path": "src/app.py", "content": "print('hello from Chimera')\n"},
        approved=True,
    )
    assert result.status == "completed"
    assert (tmp_path / "src" / "app.py").read_text(encoding="utf-8") == "print('hello from Chimera')\n"


def test_workspace_directory_walk_is_bounded_and_lists_nested_files(tmp_path):
    root = tmp_path / "drive"
    (root / "Users" / "Parth" / "Desktop").mkdir(parents=True)
    (root / "Users" / "Parth" / "Desktop" / "hello.txt").write_text("hello", encoding="utf-8")
    (root / "Projects").mkdir()
    (root / "Projects" / "readme.md").write_text("project", encoding="utf-8")

    tools = WorkspaceTools(root, root / "out")
    listed = tools.run("list_files", {"relative": ".", "recursive": True})
    searched = tools.run("search_files", {"pattern": "*.md"})

    assert listed.status == "completed"
    assert set(listed.data["files"]) == {
        "Projects/readme.md",
        "Users/Parth/Desktop/hello.txt",
    }
    assert searched.data["files"] == ["Projects/readme.md"]


def test_agent_session_can_persist_default_drive_scope(tmp_path):
    store = AgentSessionStore(tmp_path / "chimera.db")
    session_id = store.create_session(None, None)
    store.set_workspace(session_id, tmp_path)
    assert store.session(session_id)["workspace"] == str(tmp_path.resolve())


def test_builtin_capability_catalog_is_present_and_workspace_actions_resolve():
    from chimera.builtin_capabilities import BUILTIN_CAPABILITIES, builtin_capability_ids, validate_builtin_catalog

    assert len(BUILTIN_CAPABILITIES) >= 7
    assert "3d.blender" in builtin_capability_ids()
    assert "reverse_engineering.rea" in builtin_capability_ids()
    assert validate_builtin_catalog()



def test_agent_application_inventory_ignores_irrelevant_model_arguments(tmp_path, monkeypatch):
    import json

    class DecidingProvider:
        config = SimpleNamespace(model_path=None)

        def __init__(self):
            self.decisions = iter([
                {
                    "type": "tool_call",
                    "tool": "computer.list_applications",
                    "arguments": {"application_name": "Word", "filter": "Word"},
                    "invocation_id": "inventory-with-extra-args",
                },
                {"type": "message", "content": "Microsoft Word is visible."},
            ])

        def decide(self, messages, catalog, session=None):
            return next(self.decisions)

    expected_inventory = [{
        "name": "Microsoft Word",
        "pid": 1234,
        "executable": "C:\\Program Files\\Microsoft Office\\root\\Office16\\WINWORD.EXE",
        "windows": [{"hwnd": 77, "pid": 1234, "title": "Document1 - Word"}],
    }]
    monkeypatch.setattr(WindowsComputerUse, "list_applications", lambda self: expected_inventory)

    runtime = AgentRuntime(
        AgentSessionStore(tmp_path / "chimera.db"),
        DecidingProvider(),
    )
    session_id = runtime.create_session(tmp_path, mode="plan")
    result = runtime.send(session_id, "Find the visible Word window.")

    assert result["status"] == "completed"
    assert "Microsoft Word" in result["message"].content
    tool_messages = [
        message for message in runtime.store.messages(session_id)
        if message.role == "tool"
    ]
    assert tool_messages
    payload = json.loads(tool_messages[0].content)
    assert payload["status"] == "completed"
    assert payload["result"] == {"items": expected_inventory}


def test_application_inventory_remains_tolerant_only_for_no_argument_reads():
    import pytest

    AgentRuntime._validate_arguments("computer.list_applications", {"filter": "Word"})
    AgentRuntime._validate_arguments("computer.list_windows", {"application": "Word"})
    with pytest.raises(ValueError, match="unsupported arguments"):
        AgentRuntime._validate_arguments(
            "computer.inspect_controls",
            {"session_id": "session", "hwnd": 1, "extra": "not allowed"},
        )


def test_standalone_launch_request_is_completed_from_confirmed_windows_result(tmp_path, monkeypatch):
    class DecidingProvider:
        config = SimpleNamespace(model_path=None)

        def __init__(self):
            self.calls = 0

        def decide(self, messages, catalog, session=None):
            self.calls += 1
            return {
                "type": "tool_call",
                "tool": "computer.launch",
                "arguments": {"executable": "Notepad"},
                "invocation_id": "launch-notepad",
            }

    def fake_launch(self, executable, approved=False):
        if not approved:
            return {
                "status": "awaiting_approval",
                "application": r"C:\\Windows\\System32\\notepad.exe",
                "requested_application": executable,
                "permission": "computer.launch",
            }
        return {
            "status": "completed",
            "pid": 456,
            "executable": r"C:\\Windows\\System32\\notepad.exe",
            "windows": [{"hwnd": 77, "pid": 456, "title": "Untitled - Notepad"}],
        }

    monkeypatch.setattr(WindowsComputerUse, "launch", fake_launch)
    provider = DecidingProvider()
    runtime = AgentRuntime(AgentSessionStore(tmp_path / "chimera.db"), provider)
    session_id = runtime.create_session(tmp_path, mode="build")

    pending = runtime.send(session_id, "Open Notepad. Do not create a text file.")
    assert pending["status"] == "awaiting_approval"

    completed = runtime.approve_pending(session_id, True)

    assert completed["status"] == "completed"
    assert "Notepad opened successfully" in completed["message"].content
    assert "Process ID: 456" in completed["message"].content
    assert "Untitled - Notepad" in completed["message"].content
    assert provider.calls == 1, "a standalone launch should not need a second model inference"
    assert runtime.store.session(session_id)["state"] == "idle"


def test_launch_completion_shortcut_does_not_skip_requested_follow_up_work():
    assert AgentRuntime._is_terminal_launch_request("Open Notepad.")
    assert AgentRuntime._is_terminal_launch_request("Open Notepad. Do not create a text file.")
    for request in (
        "Open Word and create a document.",
        "Launch Notepad, then type hello.",
        "Open Notepad and read the current document.",
        "Open Paint and inspect the canvas.",
        "Launch Calculator and calculate 12 times 14.",
        "Open Word, then save the document as a PDF.",
    ):
        assert not AgentRuntime._is_terminal_launch_request(request), request



def test_runtime_completes_verified_text_file_write_without_second_model_call(tmp_path):
    class DecidingProvider:
        config = SimpleNamespace(model_path=None)

        def __init__(self):
            self.calls = 0

        def decide(self, messages, catalog, session=None):
            self.calls += 1
            return {
                "type": "tool_call",
                "tool": "workspace.create_file",
                "arguments": {"path": "hello.txt", "content": "Hello from Chimera."},
                "invocation_id": "create-text-file",
            }

    provider = DecidingProvider()
    runtime = AgentRuntime(AgentSessionStore(tmp_path / "chimera.db"), provider)
    session_id = runtime.create_session(tmp_path, mode="build")
    pending = runtime.send(session_id, "Create a text file named hello.txt with Hello from Chimera.")

    assert pending["status"] == "awaiting_approval"
    completed = runtime.approve_pending(session_id, True)

    target = tmp_path / "hello.txt"
    assert completed["status"] == "completed"
    assert target.read_text(encoding="utf-8") == "Hello from Chimera."
    assert "Created and verified the text file" in completed["message"].content
    assert completed["verification"]["sha256"]
    assert provider.calls == 1
    assert runtime.store.session(session_id)["state"] == "idle"


def test_runtime_creates_real_word_document_for_docx_request(tmp_path):
    import zipfile

    class DecidingProvider:
        config = SimpleNamespace(model_path=None)

        def __init__(self):
            self.calls = 0

        def decide(self, messages, catalog, session=None):
            self.calls += 1
            return {
                "type": "tool_call",
                "tool": "workspace.create_document",
                "arguments": {
                    "path": "Cake-Recipe.docx",
                    "title": "Chocolate Cake Recipe",
                    "content": "Ingredients: flour, cocoa, sugar.\n\nMethod: mix and bake.",
                },
                "invocation_id": "create-word-document",
            }

    provider = DecidingProvider()
    runtime = AgentRuntime(AgentSessionStore(tmp_path / "chimera.db"), provider)
    session_id = runtime.create_session(tmp_path, mode="build")
    pending = runtime.send(
        session_id,
        "Create a Word document named Cake-Recipe.docx with a chocolate cake recipe.",
    )

    assert pending["status"] == "awaiting_approval"
    completed = runtime.approve_pending(session_id, True)

    target = tmp_path / "Cake-Recipe.docx"
    assert completed["status"] == "completed"
    assert target.is_file()
    with zipfile.ZipFile(target) as archive:
        assert archive.testzip() is None
        xml = archive.read("word/document.xml").decode("utf-8")
    assert "Chocolate Cake Recipe" in xml
    assert "mix and bake" in xml
    assert "Created and verified the Word document" in completed["message"].content
    assert provider.calls == 1


def test_terminal_file_creation_detection_preserves_requested_follow_up_work():
    assert AgentRuntime._is_terminal_file_creation_request("Create a text file with hello.")
    assert AgentRuntime._is_terminal_file_creation_request("Create a Word document with a recipe.")
    assert not AgentRuntime._is_terminal_file_creation_request("Create a file and then open it.")
    assert not AgentRuntime._is_terminal_file_creation_request("Create a file, then email it.")


def test_local_model_prompt_routes_docx_requests_to_document_tool():
    provider = LocalModelProvider(LocalModelConfig(None, None, context=4096))
    captured = {}

    def fake_structured(prompt, **kwargs):
        captured["prompt"] = prompt
        return {"type": "message", "content": "Please confirm the document title."}, {"context": 4096}

    provider.structured_with_metrics = fake_structured
    result = provider.decide(
        [SimpleNamespace(role="user", content="Create a Word document on my Desktop.")],
        {"tools": [
            {"id": "workspace.create_document", "description": "Create a Word DOCX document", "arguments": {"path": "string", "title": "string", "content": "string"}, "permission": "execution.write"},
            {"id": "workspace.create_file", "description": "Create plain text files", "arguments": {"path": "string", "content": "string"}, "permission": "execution.write"},
        ]},
        session={"mode": "build", "workspace": r"C:\\Users\\Parth"},
    )

    assert result["type"] == "message"
    assert "workspace.create_document" in captured["prompt"]
    assert "Never silently downgrade a requested .docx to .txt" in captured["prompt"]
    assert "workspace.create_file for a plain .txt" in captured["prompt"]


def test_authorized_notepad_text_flows_through_approval_into_verified_pdf(tmp_path, monkeypatch):
    import json

    note_text = "Meeting Notes\n\n1. Review the Chimera desktop workflow.\n2. Export the verified notes."
    store = AgentSessionStore(tmp_path / "notepad-export.db")

    class DecidingProvider:
        config = SimpleNamespace(model_path=None)

        def __init__(self):
            self.decisions = iter([
                {
                    "type": "tool_call",
                    "tool": "computer.read_text",
                    "arguments": {
                        "session_id": "authorized-notepad",
                        "reference_id": "notepad-document-element",
                    },
                    "invocation_id": "read-notepad-text",
                },
                {
                    "type": "tool_call",
                    "tool": "workspace.create_pdf",
                    "arguments": {
                        "path": "Desktop/Notepad-Notes.pdf",
                        "title": "Notepad Meeting Notes",
                        "content": note_text,
                    },
                    "invocation_id": "export-notepad-pdf",
                },
                {
                    "type": "message",
                    "content": "The Notepad text was exported and independently verified as a PDF.",
                },
            ])

        def decide(self, messages, catalog, session=None):
            return next(self.decisions)

    provider = DecidingProvider()
    runtime = AgentRuntime(store, provider)
    session_id = runtime.create_session(tmp_path, mode="build")
    identity = SimpleNamespace(
        session_id="authorized-notepad",
        owner_session_id=session_id,
        pid=4242,
        executable="C:/Windows/System32/notepad.exe",
        process_create_time=1.0,
    )
    runtime.computer.sessions[identity.session_id] = identity
    monkeypatch.setattr(runtime.computer, "_identity_is_current", lambda current: current is identity)
    monkeypatch.setattr(
        runtime.computer,
        "choose_interaction",
        lambda operation, application_type="native_windows", evidence=None: {
            "selected": "uia", "reason": "fresh UIA document element",
            "evidence": ["semantic_control"],
        },
    )
    monkeypatch.setattr(
        runtime.computer,
        "act_reference",
        lambda app_session_id, reference_id, operation, value=None, approved=False, options=None: {
            "status": "completed",
            "verified": True,
            "backend": "uia",
            "value": note_text,
            "source": "TextPattern",
        },
    )

    pending = runtime.send(
        session_id,
        "Read the current Notepad document and create a PDF copy on the Desktop.",
    )
    assert pending["status"] == "awaiting_approval"
    tool_messages = [json.loads(item.content) for item in store.messages(session_id) if item.role == "tool"]
    read_result = next(item for item in tool_messages if item.get("tool") == "computer.read_text")
    assert read_result["status"] == "completed"
    assert read_result["result"]["items"]["value"] == note_text
    pending_tool = store.pending_tool(session_id)
    assert pending_tool["tool"] == "workspace.create_pdf"
    assert pending_tool["arguments"]["content"] == note_text

    approved = runtime.approve_pending(session_id, True)
    target = tmp_path / "Desktop" / "Notepad-Notes.pdf"
    assert approved["status"] == "completed"
    assert target.is_file()

    from pypdf import PdfReader
    extracted = "\n".join(page.extract_text() or "" for page in PdfReader(str(target), strict=True).pages)
    assert "Meeting Notes" in extracted
    assert "Review the Chimera desktop workflow" in extracted
    assert "Export the verified notes" in extracted

    final_messages = [json.loads(item.content) for item in store.messages(session_id) if item.role == "tool"]
    export_result = next(item for item in final_messages if item.get("tool") == "workspace.create_pdf")
    assert export_result["status"] == "completed"
    assert export_result["result"]["independent_verification"] is True
    assert export_result["result"]["text_verified"] is True



def test_invalid_readonly_computer_arguments_return_one_repair_observation(tmp_path):
    class RepairingProvider:
        config = SimpleNamespace(model_path=None)

        def __init__(self):
            self.calls = 0
            self.seen_tool_ids = set()
            self.tool_feedback = []

        def decide(self, messages, catalog, session=None):
            self.calls += 1
            self.seen_tool_ids = {item["id"] for item in catalog["tools"]}
            if self.calls == 1:
                return {
                    "type": "tool_call",
                    "tool": "computer.inspect_window",
                    "arguments": {"session_id": "not-authorized", "hwnd": 123},
                }
            self.tool_feedback = [
                item.content for item in messages
                if getattr(item, "role", None) == "tool"
            ]
            return {
                "type": "message",
                "content": "I corrected the inspection arguments. No application was inspected.",
            }

    provider = RepairingProvider()
    store = AgentSessionStore(tmp_path / "chimera.db")
    runtime = AgentRuntime(store, provider)
    session_id = runtime.create_session(tmp_path, mode="build")
    identity = SimpleNamespace(
        session_id="authorized-notepad",
        owner_session_id=session_id,
        pid=4242,
        executable="C:/Windows/System32/notepad.exe",
        process_create_time=1.0,
        authorized_hwnds=(),
    )
    runtime.computer.sessions[identity.session_id] = identity
    runtime.computer._identity_is_current = lambda current: current is identity

    result = runtime.send(session_id, "Inspect the authorized application windows.")

    assert result["status"] == "completed", result
    assert provider.calls == 2
    assert "computer.inspect_window" in provider.seen_tool_ids
    assert provider.tool_feedback
    assert "Allowed arguments: session_id" in provider.tool_feedback[-1]
    assert "No action was performed" in provider.tool_feedback[-1]
    tool_messages = [
        __import__("json").loads(item.content)
        for item in store.messages(session_id)
        if item.role == "tool"
    ]
    assert len(tool_messages) == 1
    assert tool_messages[0]["tool"] == "computer.inspect_window"
    assert tool_messages[0]["status"] == "failed"
    assert tool_messages[0]["result"]["status"] == "invalid_arguments"
    assert not any(
        event.event_type == "tool.call.requested"
        for event in store.events(session_id)
    )


def test_local_model_prompt_states_inspect_window_argument_contract():
    captured = {}
    provider = LocalModelProvider(LocalModelConfig(None, None, context=4096, max_tokens=384))

    def fake_structured(prompt, **kwargs):
        captured["prompt"] = prompt
        return {"type": "message", "content": "Waiting for an authorized application."}, {"context": 4096}

    provider.structured_with_metrics = fake_structured
    provider.decide(
        [SimpleNamespace(role="user", content="Inspect the app windows.")],
        {
            "tools": [
                {
                    "id": "computer.inspect_window",
                    "description": "List authorized app windows. Pass only session_id.",
                    "arguments": {"session_id": "string"},
                    "permission": "computer.observe",
                },
                {
                    "id": "computer.inspect_elements",
                    "description": "Inspect the selected UI window.",
                    "arguments": {
                        "session_id": "string",
                        "hwnd": "integer",
                        "depth": "integer",
                        "limit": "integer",
                    },
                    "permission": "computer.observe",
                },
            ],
            "authorized_applications": [],
        },
    )

    assert "pass exactly {session_id}" in captured["prompt"]
    assert "Do not pass hwnd, window_id, title, or filters" in captured["prompt"]
    assert "pass it with session_id to computer.inspect_elements" in captured["prompt"]



def test_repeated_invalid_desktop_arguments_are_blocked_after_one_retry(tmp_path):
    class RepeatingProvider:
        config = SimpleNamespace(model_path=None)

        def __init__(self):
            self.calls = 0

        def decide(self, messages, catalog, session=None):
            self.calls += 1
            return {
                "type": "tool_call",
                "tool": "computer.inspect_window",
                "arguments": {"session_id": "not-authorized", "hwnd": 123},
            }

    provider = RepeatingProvider()
    store = AgentSessionStore(tmp_path / "chimera.db")
    runtime = AgentRuntime(store, provider)
    session_id = runtime.create_session(tmp_path, mode="build")
    identity = SimpleNamespace(
        session_id="authorized-notepad",
        owner_session_id=session_id,
        pid=4242,
        executable="C:/Windows/System32/notepad.exe",
        process_create_time=1.0,
        authorized_hwnds=(),
    )
    runtime.computer.sessions[identity.session_id] = identity
    runtime.computer._identity_is_current = lambda current: current is identity

    result = runtime.send(session_id, "Inspect the authorized application windows.")

    assert result["status"] == "failed"
    assert provider.calls == 3
    messages = [
        __import__("json").loads(item.content)
        for item in store.messages(session_id)
        if item.role == "tool"
    ]
    assert len(messages) == 3
    assert messages[0]["result"]["status"] == "invalid_arguments"
    assert messages[1]["status"] == "blocked"
    assert messages[2]["status"] == "blocked"
    assert not any(
        event.event_type == "tool.call.requested"
        for event in store.events(session_id)
    )



def test_packaged_notepad_launch_authorizes_actual_windowsapps_process_before_inspection(tmp_path, monkeypatch):
    class LaunchAndInspectProvider:
        config = SimpleNamespace(model_path=None)

        def __init__(self):
            self.calls = 0
            self.inspection_was_advertised = False

        def decide(self, messages, catalog, session=None):
            self.calls += 1
            ids = {item["id"] for item in catalog["tools"]}
            if self.calls == 1:
                assert "computer.launch" in ids
                return {
                    "type": "tool_call",
                    "tool": "computer.launch",
                    "arguments": {"executable": "Notepad"},
                    "invocation_id": "launch-packaged-notepad",
                }
            if self.calls == 2:
                self.inspection_was_advertised = "computer.inspect_window" in ids
                assert self.inspection_was_advertised
                launch_results = [
                    __import__("json").loads(item.content)
                    for item in messages
                    if getattr(item, "role", None) == "tool"
                    and "computer.launch" in item.content
                ]
                assert launch_results
                initial = launch_results[-1]["result"]["initial_observation"]
                assert initial["status"] == "completed"
                assert initial["backend"] == "uia"
                assert initial["elements"][0]["reference_id"] == "notepad-editor-ref"
                return {
                    "type": "tool_call",
                    "tool": "computer.inspect_window",
                    "arguments": {"session_id": "packaged-notepad-session"},
                    "invocation_id": "inspect-packaged-notepad",
                }
            observed = [
                item.content for item in messages
                if getattr(item, "role", None) == "tool"
            ]
            assert any("Untitled - Notepad" in item for item in observed)
            return {
                "type": "message",
                "content": "Notepad was opened, authorized, and its window was inspected.",
            }

    import chimera.agent_runtime as agent_runtime_module

    packaged_application = "appsfolder:Microsoft.WindowsNotepad_8wekyb3d8bbwe!App"
    launch_calls = []

    def fake_launch(self, executable, approved=False):
        launch_calls.append((executable, approved))
        if not approved:
            return {
                "status": "awaiting_approval",
                "application": packaged_application,
                "requested_application": "Notepad",
                "display_name": "Notepad",
                "launch_kind": "appsfolder",
                "permission": "computer.launch",
            }
        return {
            "status": "completed",
            "pid": 456,
            "spawned_pid": 111,
            "executable": None,
            "application": packaged_application,
            "display_name": "Notepad",
            "launch_kind": "appsfolder",
            "verification": "visible_window_process_match",
            "windows": [
                {"hwnd": 77, "pid": 456, "title": "Untitled - Notepad"},
            ],
        }

    monkeypatch.setattr(agent_runtime_module.WindowsComputerUse, "launch", fake_launch)
    provider = LaunchAndInspectProvider()
    runtime = AgentRuntime(AgentSessionStore(tmp_path / "chimera.db"), provider)
    session_id = runtime.create_session(tmp_path, mode="build")
    authorization_calls = []

    def authorize_actual_process(
        pid,
        executable=None,
        owner_session_id=None,
        authorized_windows=None,
        expected_application_name=None,
    ):
        authorization_calls.append({
            "pid": pid,
            "executable": executable,
            "owner_session_id": owner_session_id,
            "authorized_windows": authorized_windows,
            "expected_application_name": expected_application_name,
        })
        identity = SimpleNamespace(
            session_id="packaged-notepad-session",
            owner_session_id=session_id,
            pid=pid,
            executable=r"C:\Program Files\WindowsApps\Microsoft.WindowsNotepad\Notepad.exe",
            process_create_time=1.0,
            authorized_hwnds=(77,),
        )
        runtime.computer.sessions[identity.session_id] = identity
        return identity

    monkeypatch.setattr(runtime.computer, "create", authorize_actual_process)
    monkeypatch.setattr(
        runtime.computer,
        "_identity_is_current",
        lambda identity: identity is runtime.computer.sessions.get(identity.session_id),
    )
    monkeypatch.setattr(
        runtime.computer,
        "observe",
        lambda app_session_id, depth=3, limit=250: SimpleNamespace(
            session_id=app_session_id,
            observation_id="notepad-observation",
            generation=1,
            windows=[{"hwnd": 77, "pid": 456, "title": "Untitled - Notepad"}],
            backend="uia",
            application={"profile": {"display_name": "Windows Notepad"}},
            elements=[{
                "reference_id": "notepad-editor-ref",
                "session_id": app_session_id,
                "name": "Text Editor",
                "control_type": "Document",
                "automation_id": "TextEditor",
                "class_name": "RichEditD2DPT",
                "rectangle": {"left": 20, "top": 80, "right": 900, "bottom": 650},
                "enabled": True,
                "offscreen": False,
                "focused": True,
                "patterns": ["Text"],
                "available_actions": ["read_text", "visual_action"],
                "observation_generation": 1,
            }],
            limitation=None,
        ),
    )

    pending = runtime.send(
        session_id,
        "Open Notepad and inspect its window.",
    )
    assert pending["status"] == "awaiting_approval"
    assert pending["tool"] == "computer.launch"

    result = runtime.approve_pending(session_id, True)

    assert result["status"] == "completed"
    assert "Notepad was opened, authorized, and its window was inspected." in result["message"].content
    assert provider.calls == 3
    assert provider.inspection_was_advertised is True
    assert launch_calls == [("C:\\Windows\\System32\\notepad.exe", False), (packaged_application, True)] or launch_calls == [("Notepad", False), (packaged_application, True)]
    assert authorization_calls == [{
        "pid": 456,
        "executable": None,
        "owner_session_id": session_id,
        "authorized_windows": [
            {"hwnd": 77, "pid": 456, "title": "Untitled - Notepad"},
        ],
        "expected_application_name": "Notepad",
    }]



def test_invalid_launch_arguments_get_one_safe_correction_before_approval(tmp_path, monkeypatch):
    class RepairingLaunchProvider:
        config = SimpleNamespace(model_path=None)

        def __init__(self):
            self.calls = 0
            self.tool_feedback = []

        def decide(self, messages, catalog, session=None):
            self.calls += 1
            if self.calls == 1:
                return {
                    "type": "tool_call",
                    "tool": "computer.launch",
                    "arguments": {
                        "executable": "Notepad",
                        "browser_name": "Notepad",
                    },
                    "invocation_id": "invalid-launch-arguments",
                }
            self.tool_feedback = [
                item.content for item in messages
                if getattr(item, "role", None) == "tool"
            ]
            return {
                "type": "tool_call",
                "tool": "computer.launch",
                "arguments": {"executable": "Notepad"},
                "invocation_id": "corrected-launch-arguments",
            }

    launch_calls = []

    def fake_launch(self, executable, approved=False):
        launch_calls.append((executable, approved))
        return {
            "status": "awaiting_approval",
            "application": r"C:\Windows\System32\notepad.exe",
            "requested_application": executable,
            "display_name": "Notepad",
            "permission": "computer.launch",
        }

    monkeypatch.setattr(WindowsComputerUse, "launch", fake_launch)
    provider = RepairingLaunchProvider()
    store = AgentSessionStore(tmp_path / "chimera.db")
    runtime = AgentRuntime(store, provider)
    session_id = runtime.create_session(tmp_path, mode="build")

    result = runtime.send(session_id, "Open Notepad.")

    assert result["status"] == "awaiting_approval"
    assert result["tool"] == "computer.launch"
    assert provider.calls == 2
    assert provider.tool_feedback
    assert "unsupported arguments for computer.launch" in provider.tool_feedback[-1]
    assert "Allowed arguments: executable" in provider.tool_feedback[-1]
    assert "No action was performed" in provider.tool_feedback[-1]
    assert launch_calls == [("Notepad", False)]
    tool_messages = [
        __import__("json").loads(item.content)
        for item in store.messages(session_id)
        if item.role == "tool"
    ]
    assert len(tool_messages) == 1
    assert tool_messages[0]["status"] == "failed"
    assert tool_messages[0]["result"]["status"] == "invalid_arguments"
    assert not any(
        event.event_type == "tool.call.requested"
        and event.payload.get("arguments", {}).get("browser_name")
        for event in store.events(session_id)
    )



def test_launch_for_an_already_authorized_app_reuses_session_without_approval(tmp_path, monkeypatch):
    import json

    packaged_application = "appsfolder:Microsoft.WindowsNotepad_8wekyb3d8bbwe!App"
    launch_target = {
        "kind": "appsfolder",
        "application": packaged_application,
        "aumid": "Microsoft.WindowsNotepad_8wekyb3d8bbwe!App",
        "display_name": "Notepad",
        "expected_process_names": ["notepad.exe"],
    }

    class Provider:
        config = SimpleNamespace(model_path=None)

        def __init__(self):
            self.calls = 0
            self.reused = None

        def decide(self, messages, catalog, session=None):
            self.calls += 1
            if self.calls == 1:
                return {
                    "type": "tool_call",
                    "tool": "computer.launch",
                    "arguments": {"executable": packaged_application},
                    "invocation_id": "duplicate-notepad-launch",
                }
            payloads = [
                json.loads(item.content)
                for item in messages
                if getattr(item, "role", None) == "tool"
                and "computer.launch" in item.content
            ]
            assert payloads
            self.reused = payloads[-1]["result"]
            assert self.reused["already_authorized"] is True
            assert self.reused["control_authorized"] is True
            assert self.reused["computer_session_id"] == "existing-notepad-session"
            assert self.reused["initial_observation"]["elements"][0]["reference_id"] == "editor-ref"
            return {
                "type": "message",
                "content": "Notepad was already open and authorized; no second launch was needed.",
            }

    provider = Provider()
    runtime = AgentRuntime(AgentSessionStore(tmp_path / "chimera.db"), provider)
    session_id = runtime.create_session(tmp_path, mode="build")
    identity = SimpleNamespace(
        session_id="existing-notepad-session",
        owner_session_id=session_id,
        pid=4242,
        executable=r"C:\Program Files\WindowsApps\Microsoft.WindowsNotepad\Notepad.exe",
        process_create_time=1.0,
        authorized_hwnds=(77,),
    )
    runtime.computer.sessions[identity.session_id] = identity
    monkeypatch.setattr(
        runtime.computer, "_identity_is_current",
        lambda current: current is identity,
    )
    monkeypatch.setattr(
        WindowsComputerUse, "_resolve_launch_target",
        lambda self, requested: launch_target if requested == packaged_application else None,
    )
    monkeypatch.setattr(
        runtime.computer.backend, "list_applications",
        lambda: [{
            "pid": 4242,
            "executable": identity.executable,
            "windows": [{
                "hwnd": 77, "pid": 4242, "title": "Untitled - Notepad",
            }],
        }],
    )
    monkeypatch.setattr(
        runtime.computer, "observe",
        lambda app_session_id, depth=3, limit=250: SimpleNamespace(
            session_id=app_session_id,
            observation_id="fresh-observation",
            generation=2,
            windows=[{"hwnd": 77, "pid": 4242, "title": "Untitled - Notepad"}],
            backend="uia",
            application={"profile": None},
            elements=[{
                "reference_id": "editor-ref",
                "session_id": app_session_id,
                "name": "Text Editor",
                "control_type": "Document",
                "patterns": ["Text"],
                "available_actions": ["read_text", "visual_action"],
                "enabled": True,
                "offscreen": False,
                "rectangle": {"left": 10, "top": 40, "right": 900, "bottom": 650},
            }],
            limitation=None,
        ),
    )

    result = runtime.send(
        session_id,
        "Open Notepad and type Hello World.",
    )

    assert result["status"] == "completed"
    assert "no second launch was needed" in result["message"].content
    assert provider.calls == 2
    assert provider.reused["already_authorized"] is True
    assert not any(
        event.event_type == "tool.permission.required"
        and event.payload.get("tool") == "computer.launch"
        for event in runtime.store.events(session_id)
    )



def test_notepad_launch_handoff_types_and_verifies_text_in_observed_editor(tmp_path, monkeypatch):
    import json
    import chimera.agent_runtime as agent_runtime_module

    packaged_application = "appsfolder:Microsoft.WindowsNotepad_8wekyb3d8bbwe!App"

    class TextEntryProvider:
        config = SimpleNamespace(model_path=None)

        def __init__(self):
            self.calls = 0
            self.launch_count = 0
            self.saw_initial_editor = False
            self.saw_verified_text = False

        def decide(self, messages, catalog, session=None):
            self.calls += 1
            ids = {item["id"] for item in catalog["tools"]}
            tool_payloads = [
                json.loads(item.content)
                for item in messages
                if getattr(item, "role", None) == "tool"
            ]
            if self.calls == 1:
                assert "computer.launch" in ids
                return {
                    "type": "tool_call",
                    "tool": "computer.launch",
                    "arguments": {"executable": "Notepad"},
                    "invocation_id": "launch-notepad-for-text",
                }
            if self.calls == 2:
                launch = next(item for item in reversed(tool_payloads) if item.get("tool") == "computer.launch")
                observation = launch["result"]["initial_observation"]
                self.saw_initial_editor = (
                    launch["result"]["control_authorized"] is True
                    and observation["status"] == "completed"
                    and observation["elements"][0]["reference_id"] == "notepad-editor-initial"
                )
                assert self.saw_initial_editor
                assert "computer.visual_action" in ids
                return {
                    "type": "tool_call",
                    "tool": "computer.visual_action",
                    "arguments": {
                        "session_id": "notepad-authorized-session",
                        "reference_id": "notepad-editor-initial",
                        "action": "type_text",
                        "text": "Hello World",
                    },
                    "invocation_id": "type-hello-world",
                }
            if self.calls == 3:
                assert any(
                    item.get("tool") == "computer.visual_action"
                    and item.get("status") == "completed"
                    for item in tool_payloads
                )
                return {
                    "type": "tool_call",
                    "tool": "computer.inspect_elements",
                    "arguments": {
                        "session_id": "notepad-authorized-session",
                        "hwnd": 77,
                        "depth": 4,
                        "limit": 100,
                    },
                    "invocation_id": "verify-editor-after-type",
                }
            if self.calls == 4:
                observation_result = next(
                    item for item in reversed(tool_payloads)
                    if item.get("tool") == "computer.inspect_elements"
                )
                elements = observation_result["result"]["items"]["elements"]
                editor = next(item for item in elements if item["reference_id"] == "notepad-editor-after")
                assert editor["control_type"] == "Document"
                return {
                    "type": "tool_call",
                    "tool": "computer.read_text",
                    "arguments": {
                        "session_id": "notepad-authorized-session",
                        "reference_id": editor["reference_id"],
                    },
                    "invocation_id": "read-back-hello-world",
                }
            read_result = next(
                item for item in reversed(tool_payloads)
                if item.get("tool") == "computer.read_text"
            )
            self.saw_verified_text = (
                read_result["status"] == "completed"
                and read_result["result"]["items"]["value"] == "Hello World"
            )
            assert self.saw_verified_text
            return {
                "type": "message",
                "content": "Typed Hello World into Notepad and verified the text with a fresh UI Automation read-back.",
            }

    def fake_launch(self, executable, approved=False):
        if not approved:
            return {
                "status": "awaiting_approval",
                "application": packaged_application,
                "requested_application": executable,
                "display_name": "Notepad",
                "launch_kind": "appsfolder",
                "permission": "computer.launch",
            }
        return {
            "status": "completed",
            "pid": 456,
            "spawned_pid": 111,
            "executable": None,
            "application": packaged_application,
            "display_name": "Notepad",
            "launch_kind": "appsfolder",
            "verification": "visible_window_process_match",
            "windows": [{"hwnd": 77, "pid": 456, "title": "Untitled - Notepad"}],
        }

    monkeypatch.setattr(agent_runtime_module.WindowsComputerUse, "launch", fake_launch)
    provider = TextEntryProvider()
    runtime = AgentRuntime(AgentSessionStore(tmp_path / "chimera.db"), provider)
    runtime.computer.uia = object()
    session_id = runtime.create_session(tmp_path, mode="build")

    identity = SimpleNamespace(
        session_id="notepad-authorized-session",
        owner_session_id=session_id,
        pid=456,
        executable=r"C:\Program Files\WindowsApps\Microsoft.WindowsNotepad\Notepad.exe",
        process_create_time=1.0,
        authorized_hwnds=(77,),
    )
    monkeypatch.setattr(
        runtime.computer, "create",
        lambda pid, executable=None, owner_session_id=None, authorized_windows=None, expected_application_name=None: (
            runtime.computer.sessions.setdefault(identity.session_id, identity) or identity
        ),
    )
    monkeypatch.setattr(
        runtime.computer, "_identity_is_current",
        lambda current: current is identity,
    )

    observe_calls = []

    def fake_observe(app_session_id, hwnd=None, depth=3, limit=250):
        observe_calls.append((app_session_id, hwnd, depth, limit))
        generation = len(observe_calls)
        reference_id = (
            "notepad-editor-initial" if generation == 1
            else "notepad-editor-after"
        )
        return SimpleNamespace(
            session_id=app_session_id,
            observation_id=f"notepad-observation-{generation}",
            generation=generation,
            created_at=1.0,
            backend="uia",
            application={"profile": {"display_name": "Windows Notepad"}},
            windows=[{"hwnd": 77, "pid": 456, "title": "Untitled - Notepad"}],
            elements=[{
                "reference_id": reference_id,
                "session_id": app_session_id,
                "runtime_id": f"runtime-{generation}",
                "name": "Text Editor",
                "automation_id": "TextEditor",
                "class_name": "RichEditD2DPT",
                "control_type": "Document",
                "process_id": 456,
                "rectangle": {"left": 20, "top": 80, "right": 900, "bottom": 650},
                "enabled": True,
                "offscreen": False,
                "focused": True,
                "patterns": ["Text"],
                "available_actions": ["read_text", "visual_action"],
                "observation_generation": generation,
            }],
            limitation=None,
        )

    monkeypatch.setattr(runtime.computer, "observe", fake_observe)

    action_calls = []

    def fake_act_reference(app_session_id, reference_id, operation, value=None, approved=False, options=None):
        action_calls.append({
            "session_id": app_session_id,
            "reference_id": reference_id,
            "operation": operation,
            "value": value,
            "approved": approved,
            "options": options or {},
        })
        if operation == "visual_action":
            assert approved is True
            assert (options or {}).get("action") == "type_text"
            assert (options or {}).get("text") == "Hello World"
            return {
                "status": "completed",
                "accepted": True,
                "verified": True,
                "backend": "scoped_win32_input",
                "action": "type_text",
                "events_sent": 22,
                "target_rect": {"left": 20, "top": 80, "right": 900, "bottom": 650},
            }
        if operation == "read_text":
            assert reference_id == "notepad-editor-after"
            return {
                "status": "completed",
                "verified": True,
                "backend": "uia",
                "operation": "read_text",
                "value": "Hello World",
                "source": "TextPattern",
            }
        raise AssertionError(f"unexpected UIA operation: {operation}")

    monkeypatch.setattr(runtime.computer, "act_reference", fake_act_reference)

    pending_launch = runtime.send(
        session_id,
        "Open Notepad and type Hello World into it. Verify the text.",
    )
    assert pending_launch["status"] == "awaiting_approval"
    assert pending_launch["tool"] == "computer.launch"

    pending_typing = runtime.approve_pending(session_id, True)
    assert pending_typing["status"] == "awaiting_approval"
    assert pending_typing["tool"] == "computer.visual_action"
    assert pending_typing["arguments"]["action"] == "type_text"

    completed = runtime.approve_pending(session_id, True)

    assert completed["status"] == "completed"
    assert "verified the text" in completed["message"].content
    assert provider.calls == 5
    assert provider.saw_initial_editor is True
    assert provider.saw_verified_text is True
    assert len([call for call in action_calls if call["operation"] == "visual_action"]) == 1
    assert len([call for call in action_calls if call["operation"] == "read_text"]) == 1
    assert observe_calls[0][2:] == (4, 160)
    assert runtime.store.session(session_id)["state"] == "idle"
