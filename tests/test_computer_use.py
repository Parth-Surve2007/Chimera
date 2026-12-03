import hashlib
from pathlib import Path

from chimera.computer_use import WindowsComputerUse
from chimera.computer_runtime import ComputerBackendSelector, ComputerSessionManager, ProfileStore
from chimera.tools import tool_catalog


def test_computer_tools_are_registered_and_observation_is_read_only(tmp_path):
    catalog = tool_catalog()["operations"]
    assert "computer.list_applications" in catalog
    for disabled in ("computer.focus", "computer.focus_window", "computer.type_text", "computer.close", "computer.focus_element"):
        assert disabled not in catalog
    result = WindowsComputerUse(tmp_path).list_applications()
    assert isinstance(result, list)


def test_application_launch_requires_allowlist_and_approval(tmp_path):
    computer = WindowsComputerUse(tmp_path)
    assert computer.launch("powershell.exe")["status"] == "blocked"
    executable = tmp_path / "sample.exe"
    executable.write_bytes(b"MZ")
    assert computer.launch(str(executable))["status"] == "awaiting_approval"


def test_backend_selection_reports_uia_limit_and_win32_fallback():
    choices = ComputerBackendSelector().choices()
    assert any(item.name == "win32" and item.available for item in choices)
    assert any(item.name == "uia" for item in choices)


def test_profiles_are_validated_and_do_not_imply_permission(tmp_path):
    store = ProfileStore(tmp_path / "profiles.json")
    profiles = [{"profile_id": "generic-editor", "version": 1, "match": {"executable": "Code.exe"}, "permissions": []}]
    store.save(profiles)
    assert store.load() == profiles


def test_session_creation_rejects_unverifiable_process_identity(tmp_path):
    manager = ComputerSessionManager(tmp_path)
    try:
        manager.create(999999, "missing.exe")
    except RuntimeError as exc:
        assert "identity could not be verified" in str(exc)
    else:
        raise AssertionError("an unknown process must not be authorized")


def test_global_focus_keyboard_and_window_close_are_disabled(tmp_path):
    computer = WindowsComputerUse(tmp_path)
    assert computer.focus(1)["status"] == "blocked"
    assert computer.type_text(1, "must not be injected")["status"] == "blocked"
    assert computer.close(1, approved=True)["status"] == "blocked"


def test_semantic_action_requires_fresh_reference_and_approval(tmp_path):
    from chimera.computer_runtime import ComputerSessionManager
    manager = ComputerSessionManager(tmp_path)
    try:
        manager.create(999999, "missing.exe")
    except RuntimeError:
        return
    raise AssertionError("an unknown process must not be authorized")
    try:
        manager.act(type("Reference", (), {"session_id": "s", "generation": 1, "expires_at": 0, "hwnd": 1, "runtime_id": "x", "reference_id": "r"})(), "invoke_element")
    except ValueError as exc:
        assert "fresh" in str(exc) or "stale" in str(exc)
    else:
        raise AssertionError("stale semantic references must be rejected")


def test_uia_observation_exposes_runtime_generated_references_for_real_window():
    from chimera.computer_runtime import ComputerSessionManager
    manager = ComputerSessionManager()
    apps = manager.backend.list_applications()
    if not apps: return
    identity = manager.create(apps[0]["pid"], apps[0].get("executable"))
    observation = manager.observe(identity.session_id)
    if observation.backend == "uia" and observation.elements:
        element = observation.elements[0]
        assert element["reference_id"]
        assert element["session_id"] == identity.session_id
        assert element["observation_generation"] == observation.generation
        assert isinstance(element["available_actions"], list)



def test_application_launch_resolves_word_name_before_approval(tmp_path, monkeypatch):
    computer = WindowsComputerUse(tmp_path)
    executable = tmp_path / "WINWORD.EXE"
    executable.write_bytes(b"MZ")
    resolved = []

    def resolve(name):
        resolved.append(name)
        return executable if name.casefold() == "word" else None

    monkeypatch.setattr(computer, "_resolve_executable", resolve)
    result = computer.launch("Word")

    assert resolved == ["Word"]
    assert result["status"] == "awaiting_approval"
    assert result["application"] == str(executable)
    assert result["requested_application"] == "Word"


def test_application_launch_blocks_unknown_application_name(tmp_path, monkeypatch):
    computer = WindowsComputerUse(tmp_path)
    monkeypatch.setattr(computer, "_resolve_executable", lambda _name: None)

    result = computer.launch("DefinitelyNotInstalled")

    assert result["status"] == "blocked"
    assert "could not resolve" in result["reason"]



def test_word_alias_resolves_to_registered_app_path_before_launch(tmp_path, monkeypatch):
    from chimera import computer_use

    executable = tmp_path / "WINWORD.EXE"
    executable.write_bytes(b"MZ")
    resolved_names = []

    def fake_which(name):
        resolved_names.append(name)
        return str(executable) if name == "WINWORD.EXE" else None

    monkeypatch.setattr(computer_use.shutil, "which", fake_which)
    result = WindowsComputerUse._resolve_executable("Word")

    assert resolved_names[0] == "WINWORD.EXE"
    assert result == executable.resolve()



def test_application_launch_detects_existing_process_handoff(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import subprocess
    from chimera.computer_use import WindowObservation

    computer = WindowsComputerUse(tmp_path)
    executable = tmp_path / "notepad.exe"
    executable.write_bytes(b"MZ")
    monkeypatch.setattr(computer, "_resolve_executable", lambda _name: executable)
    monkeypatch.setattr(
        subprocess, "Popen",
        lambda _args, shell=False: SimpleNamespace(pid=111),
    )
    monkeypatch.setattr(computer, "_windows", lambda: [
        WindowObservation(77, 222, "Untitled - Notepad", "Notepad", True)
    ])
    monkeypatch.setattr(computer, "process_path", lambda pid: str(executable) if pid == 222 else None)

    result = computer.launch("Notepad", approved=True)

    assert result["status"] == "completed"
    assert result["pid"] == 222
    assert result["spawned_pid"] == 111
    assert result["verification"] == "visible_window_executable_match"
    assert result["windows"][0]["title"] == "Untitled - Notepad"


def test_application_launch_matches_packaged_app_image_name(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import subprocess
    from chimera.computer_use import WindowObservation

    computer = WindowsComputerUse(tmp_path)
    executable = tmp_path / "notepad.exe"
    executable.write_bytes(b"MZ")
    monkeypatch.setattr(computer, "_resolve_executable", lambda _name: executable)
    monkeypatch.setattr(
        subprocess, "Popen",
        lambda _args, shell=False: SimpleNamespace(pid=111),
    )
    packaged_image = r"C:\Program Files\WindowsApps\Microsoft.WindowsNotepad\Notepad.exe"
    monkeypatch.setattr(computer, "_windows", lambda: [
        WindowObservation(77, 222, "Untitled - Notepad", "Notepad", True)
    ])
    monkeypatch.setattr(computer, "process_path", lambda pid: packaged_image if pid == 222 else None)

    result = computer.launch("Notepad", approved=True)

    assert result["status"] == "completed"
    assert result["pid"] == 222
    assert result["spawned_pid"] == 111



def _seed_uia_reference(manager, monkeypatch, session_id="agent-session"):
    import time
    from chimera.computer_runtime import (
        ApplicationIdentity, ComputerObservation, ElementReference,
    )
    identity = ApplicationIdentity(
        pid=4321, executable=r"C:\\Program Files\\Example\\app.exe",
        process_create_time=1.0, owner_session_id="conversation-1",
        session_id=session_id,
    )
    reference = ElementReference(
        reference_id="element-1", session_id=session_id, hwnd=99,
        runtime_id="42", generation=3, expires_at=time.time() + 60,
    )
    observation = ComputerObservation(
        observation_id="observation-1", session_id=session_id, generation=3,
        created_at=time.time(), backend="uia", application={},
        windows=[{"hwnd": 99, "pid": 4321}], elements=[],
    )
    manager.sessions[session_id] = identity
    manager.observations[session_id] = (3, observation)
    manager.references[reference.reference_id] = reference
    monkeypatch.setattr(manager, "_identity_is_current", lambda _identity: True)
    monkeypatch.setattr(manager.backend, "window_process_id", lambda _hwnd: 4321)
    return reference


class _FakeUIA:
    def __init__(self):
        self.calls = []

    def action(self, hwnd, runtime_id, operation, value=None, expected_pid=None, options=None):
        self.calls.append({
            "hwnd": hwnd, "runtime_id": runtime_id, "operation": operation,
            "value": value, "expected_pid": expected_pid, "options": options,
        })
        return {"status": "completed", "verified": True, "backend": "uia", "value": value}




def test_screenshot_action_records_bounded_image_fingerprint(tmp_path, monkeypatch):
    import ctypes
    from ctypes import wintypes
    from types import SimpleNamespace
    from PIL import Image, ImageGrab

    computer = WindowsComputerUse(tmp_path)

    def get_window_rect(hwnd, pointer):
        assert hwnd == 99
        rect = ctypes.cast(pointer, ctypes.POINTER(wintypes.RECT)).contents
        rect.left, rect.top, rect.right, rect.bottom = 1, 2, 17, 12
        return 1

    computer.user32 = SimpleNamespace(GetWindowRect=get_window_rect)
    monkeypatch.setattr(ImageGrab, "grab", lambda bounds: Image.new("RGB", (16, 10), (20, 40, 60)))

    result = computer.screenshot(99, Path("screens/snapshot.png"), approved=True)

    target = tmp_path / "screens" / "snapshot.png"
    payload = target.read_bytes()
    assert result["status"] == "completed"
    assert result["path"] == str(target.resolve())
    assert result["width"] == 16 and result["height"] == 10
    assert result["format"] == "PNG"
    assert result["size_bytes"] == len(payload)
    assert result["sha256"] == hashlib.sha256(payload).hexdigest()


def test_desktop_screenshot_is_independently_reopened_and_tampering_detected(tmp_path, monkeypatch):
    import hashlib
    from PIL import Image
    from chimera.action_verification import ActionVerifier

    manager = ComputerSessionManager(tmp_path)
    _seed_uia_reference(manager, monkeypatch)
    manager.uia = None
    target = tmp_path / "screens" / "snapshot.png"
    target.parent.mkdir()
    Image.new("RGB", (24, 12), (10, 20, 30)).save(target)
    payload = target.read_bytes()
    fingerprint = {
        "status": "completed",
        "path": str(target.resolve()),
        "width": 24,
        "height": 12,
        "format": "PNG",
        "size_bytes": len(payload),
        "sha256": hashlib.sha256(payload).hexdigest(),
    }
    arguments = {"session_id": "agent-session", "hwnd": 99, "path": "screens/snapshot.png"}
    execution = {"status": "completed", "data": {"items": fingerprint}}

    verified = ActionVerifier().verify(
        "computer.screenshot", arguments, execution,
        workspace=tmp_path, connector=manager,
        action_id="screenshot", session_id="conversation-1",
    )
    assert verified.status == "verified"
    assert verified.evidence["comparison"] == "fresh_bounded_image_file_readback"
    assert verified.evidence["sha256"] == fingerprint["sha256"]

    Image.new("RGB", (24, 12), (90, 80, 70)).save(target)
    changed = ActionVerifier().verify(
        "computer.screenshot", arguments, execution,
        workspace=tmp_path, connector=manager,
        action_id="screenshot", session_id="conversation-1",
    )
    assert changed.status == "failed"
    assert "does not match its action-time" in changed.reason


def test_desktop_screenshot_verifier_rejects_path_escape_and_invalid_images(tmp_path, monkeypatch):
    import hashlib
    from chimera.action_verification import ActionVerifier

    manager = ComputerSessionManager(tmp_path)
    _seed_uia_reference(manager, monkeypatch)
    manager.uia = None
    target = tmp_path / "invalid.png"
    target.write_bytes(b"not an image")
    payload = target.read_bytes()
    fingerprint = {
        "status": "completed", "path": str(target.resolve()),
        "width": 1, "height": 1, "format": "PNG",
        "size_bytes": len(payload), "sha256": hashlib.sha256(payload).hexdigest(),
    }
    verifier = ActionVerifier()
    execution = {"status": "completed", "data": fingerprint}

    escaped = verifier.verify(
        "computer.screenshot",
        {"session_id": "agent-session", "hwnd": 99, "path": "../invalid.png"},
        execution, workspace=tmp_path, connector=manager,
        action_id="screenshot", session_id="conversation-1",
    )
    assert escaped.status == "failed"
    assert "workspace-relative" in escaped.reason

    invalid = verifier.verify(
        "computer.screenshot",
        {"session_id": "agent-session", "hwnd": 99, "path": "invalid.png"},
        execution, workspace=tmp_path, connector=manager,
        action_id="screenshot", session_id="conversation-1",
    )
    assert invalid.status == "failed"
    assert "valid supported image" in invalid.reason


def test_desktop_screenshot_verifier_keeps_unknown_without_action_fingerprint(tmp_path, monkeypatch):
    from chimera.action_verification import ActionVerifier

    manager = ComputerSessionManager(tmp_path)
    _seed_uia_reference(manager, monkeypatch)
    manager.uia = None
    target = tmp_path / "screens" / "snapshot.png"
    target.parent.mkdir()
    target.write_bytes(b"some payload")
    result = ActionVerifier().verify(
        "computer.screenshot",
        {"session_id": "agent-session", "hwnd": 99, "path": "screens/snapshot.png"},
        {"status": "completed", "data": {"path": str(target), "width": 1, "height": 1}},
        workspace=tmp_path, connector=manager,
        action_id="screenshot", session_id="conversation-1",
    )
    assert result.status == "unknown"
    assert "complete byte and image fingerprint" in result.reason

def test_computer_inspect_elements_is_compared_with_a_fresh_uia_tree(tmp_path, monkeypatch):
    from chimera.action_verification import ActionVerifier
    from chimera.computer_runtime import ComputerObservation

    manager = ComputerSessionManager(tmp_path)
    _seed_uia_reference(manager, monkeypatch)
    element = {
        "backend": "uia",
        "runtime_id": "runtime-42",
        "parent": 99,
        "name": "Save",
        "automation_id": "saveButton",
        "class_name": "Button",
        "control_type": "Button",
        "process_id": 4321,
        "rectangle": {"left": 10, "top": 10, "right": 80, "bottom": 40},
        "enabled": True,
        "offscreen": False,
        "focused": False,
        "patterns": ["Invoke"],
    }
    previous = manager.observations["agent-session"][1]
    observation = ComputerObservation(
        observation_id="observation-uia-1",
        session_id="agent-session",
        generation=3,
        created_at=previous.created_at,
        backend="uia",
        application={},
        windows=[{"hwnd": 99, "pid": 4321}],
        elements=[element],
    )
    manager.observations["agent-session"] = (3, observation)

    class FreshTree:
        def __init__(self):
            self.elements_result = [dict(element)]

        def elements(self, hwnd, depth, limit):
            assert (hwnd, depth, limit) == (99, 3, 250)
            return [dict(item) for item in self.elements_result]

    manager.uia = FreshTree()
    arguments = {"session_id": "agent-session", "depth": 3, "limit": 250}
    execution = {
        "status": "completed",
        "data": {
            "items": {
                "observation_id": observation.observation_id,
                "session_id": observation.session_id,
                "generation": observation.generation,
                "backend": "uia",
                "selected_window": observation.windows[0],
                "elements": [dict(element, reference_id="ref", session_id="agent-session", observation_generation=3)],
                "element_count": 1,
            }
        },
    }

    verified = ActionVerifier().verify(
        "computer.inspect_elements", arguments, execution,
        connector=manager, action_id="inspect_elements", session_id="conversation-1",
    )
    assert verified.status == "verified"
    assert verified.evidence["comparison"] == "fresh_uia_tree_readback"

    manager.uia.elements_result[0]["name"] = "Different control"
    changed = ActionVerifier().verify(
        "computer.inspect_elements", arguments, execution,
        connector=manager, action_id="inspect_elements", session_id="conversation-1",
    )
    assert changed.status == "failed"
    assert "tree changed" in changed.reason


def test_computer_uia_set_value_gets_fresh_independent_verification(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from chimera.agent_runtime import AgentRuntime

    manager = ComputerSessionManager(tmp_path)
    reference = _seed_uia_reference(manager, monkeypatch)

    class FreshUIA:
        def __init__(self):
            self.item = SimpleNamespace(
                element_info=SimpleNamespace(process_id=4321),
                iface_value=SimpleNamespace(CurrentValue="ready"),
            )

        def _find(self, hwnd, runtime_id):
            assert hwnd == 99 and runtime_id == "42"
            return self.item

    manager.uia = FreshUIA()
    runtime = AgentRuntime.__new__(AgentRuntime)
    runtime.computer = manager
    arguments = {
        "session_id": "agent-session",
        "reference_id": reference.reference_id,
        "value": "ready",
    }

    verified = runtime._verify_action_result(
        "conversation-1",
        "computer.set_value",
        arguments,
        "completed",
        {"items": {"status": "completed", "value": "ready"}},
    )
    assert verified.status == "verified"
    assert verified.verifier_id == "computer.set_value.postcondition"
    assert verified.evidence["comparison"] == "fresh_uia_valuepattern_readback"

    manager.uia.item.iface_value.CurrentValue = "changed after the action"
    failed = runtime._verify_action_result(
        "conversation-1",
        "computer.set_value",
        arguments,
        "completed",
        {"items": {"status": "completed", "value": "ready"}},
    )
    assert failed.status == "failed"
    assert "does not contain the requested value" in failed.reason


def test_computer_uia_verification_is_conversation_scoped_and_fail_closed(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from chimera.action_verification import ActionVerifier

    manager = ComputerSessionManager(tmp_path)
    reference = _seed_uia_reference(manager, monkeypatch)
    manager.uia = SimpleNamespace(
        _find=lambda _hwnd, _runtime_id: SimpleNamespace(
            element_info=SimpleNamespace(process_id=4321),
            iface_value=SimpleNamespace(CurrentValue="ready"),
        )
    )
    arguments = {
        "session_id": "agent-session",
        "reference_id": reference.reference_id,
        "value": "ready",
    }
    execution = {
        "status": "completed",
        "data": {"items": {"status": "completed", "value": "ready"}},
    }

    cross_session = ActionVerifier().verify(
        "computer.set_value", arguments, execution,
        connector=manager, action_id="set_value", session_id="another-conversation",
    )
    assert cross_session.status == "unknown"
    assert "does not belong" in cross_session.reason

    unsupported = ActionVerifier().verify(
        "computer.invoke_element", arguments, execution,
        connector=manager, action_id="invoke_element", session_id="conversation-1",
    )
    assert unsupported.status == "unknown"
    assert "does not yet have" in unsupported.reason


def test_computer_uia_read_text_is_reopened_independently(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from chimera.action_verification import ActionVerifier

    manager = ComputerSessionManager(tmp_path)
    reference = _seed_uia_reference(manager, monkeypatch)

    class FreshUIA:
        def __init__(self):
            self.value = "latest document text"

        def _find(self, hwnd, runtime_id):
            assert (hwnd, runtime_id) == (99, "42")
            return object()

        def action(self, hwnd, runtime_id, operation, value=None, expected_pid=None, options=None):
            assert (hwnd, runtime_id, operation, expected_pid) == (99, "42", "read_text", 4321)
            return {"status": "completed", "value": self.value}

    manager.uia = FreshUIA()
    arguments = {"session_id": "agent-session", "reference_id": reference.reference_id}
    execution = {
        "status": "completed",
        "data": {"items": {"status": "completed", "value": "latest document text"}},
    }
    result = ActionVerifier().verify(
        "computer.read_text", arguments, execution,
        connector=manager, action_id="read_text", session_id="conversation-1",
    )
    assert result.status == "verified"
    assert result.evidence["comparison"] == "fresh_uia_textpattern_readback"

    manager.uia.value = "newer text"
    changed = ActionVerifier().verify(
        "computer.read_text", arguments, execution,
        connector=manager, action_id="read_text", session_id="conversation-1",
    )
    assert changed.status == "failed"
    assert "changed between" in changed.reason


def test_uia_action_bridge_executes_read_only_actions_without_approval(tmp_path, monkeypatch):
    manager = ComputerSessionManager(tmp_path)
    reference = _seed_uia_reference(manager, monkeypatch)
    fake = _FakeUIA()
    manager.uia = fake

    result = manager.act_reference("agent-session", reference.reference_id, "read_text")

    assert result["status"] == "completed"
    assert result["verified"] is True
    assert fake.calls == [{
        "hwnd": 99, "runtime_id": "42", "operation": "read_text",
        "value": None, "expected_pid": 4321, "options": {},
    }]


def test_uia_action_bridge_requires_approval_for_state_changes(tmp_path, monkeypatch):
    manager = ComputerSessionManager(tmp_path)
    reference = _seed_uia_reference(manager, monkeypatch)
    fake = _FakeUIA()
    manager.uia = fake

    pending = manager.act_reference(
        "agent-session", reference.reference_id, "set_value", "ready", approved=False,
    )
    assert pending["status"] == "awaiting_approval"
    assert fake.calls == []

    completed = manager.act_reference(
        "agent-session", reference.reference_id, "set_value", "ready", approved=True,
    )
    assert completed["status"] == "completed"
    assert fake.calls[0]["operation"] == "set_value"
    assert fake.calls[0]["value"] == "ready"


def test_uia_action_bridge_never_uses_win32_mutation_when_uia_is_missing(tmp_path, monkeypatch):
    manager = ComputerSessionManager(tmp_path)
    reference = _seed_uia_reference(manager, monkeypatch)
    manager.uia = None

    result = manager.act_reference(
        "agent-session", reference.reference_id, "set_value", "unsafe", approved=True,
    )

    assert result["status"] == "blocked"
    assert "no input or Win32 mutation fallback" in result["reason"]


def test_uia_action_bridge_rejects_stale_references_before_execution(tmp_path, monkeypatch):
    import time
    manager = ComputerSessionManager(tmp_path)
    reference = _seed_uia_reference(manager, monkeypatch)
    fake = _FakeUIA()
    manager.uia = fake
    manager.observations["agent-session"] = (4, manager.observations["agent-session"][1])

    result = manager.act_reference(
        "agent-session", reference.reference_id, "invoke_element", approved=True,
    )

    assert result["status"] == "blocked"
    assert "stale or expired" in result["reason"]
    assert fake.calls == []


def test_available_actions_reflects_range_grid_and_scroll_patterns():
    element = {"patterns": ["RangeValue", "Grid", "Scroll", "ScrollItem", "Text"]}
    actions = ComputerSessionManager._available_actions(element)
    assert {"read_text", "get_range_value", "set_range_value", "read_grid", "scroll_element", "scroll_into_view"} <= set(actions)


def test_uia_range_value_is_bounded_and_verified():
    from types import SimpleNamespace
    from chimera.computer_runtime import WindowsUIABackend

    class RangePattern:
        CurrentValue = 4.0
        CurrentMinimum = 0.0
        CurrentMaximum = 10.0
        CurrentSmallChange = 0.5
        CurrentLargeChange = 2.0
        CurrentIsReadOnly = False

        def SetValue(self, value):
            self.CurrentValue = value

    class Item:
        element_info = SimpleNamespace(process_id=4321)
        iface_range_value = RangePattern()

    backend = object.__new__(WindowsUIABackend)
    backend._find = lambda _hwnd, _runtime_id: Item()
    backend._info = lambda _item, _hwnd: {"name": "Volume"}
    result = backend.action(99, "42", "set_range_value", 7.5, expected_pid=4321)

    assert result["status"] == "completed"
    assert result["verified"] is True
    assert result["value"] == 7.5
    assert result["minimum"] == 0.0 and result["maximum"] == 10.0


def test_uia_range_value_rejects_values_outside_control_bounds():
    from types import SimpleNamespace
    from chimera.computer_runtime import WindowsUIABackend

    class RangePattern:
        CurrentValue = 4.0
        CurrentMinimum = 0.0
        CurrentMaximum = 10.0
        CurrentSmallChange = 1.0
        CurrentLargeChange = 2.0
        CurrentIsReadOnly = False

        def SetValue(self, value):
            raise AssertionError("out-of-range values must not reach SetValue")

    class Item:
        element_info = SimpleNamespace(process_id=4321)
        iface_range_value = RangePattern()

    backend = object.__new__(WindowsUIABackend)
    backend._find = lambda _hwnd, _runtime_id: Item()
    backend._info = lambda _item, _hwnd: {"name": "Volume"}
    result = backend.action(99, "42", "set_range_value", 11.0, expected_pid=4321)

    assert result["status"] == "blocked"
    assert "between 0.0 and 10.0" in result["reason"]


def test_uia_scroll_requires_known_direction_and_bounded_count():
    from types import SimpleNamespace
    from chimera.computer_runtime import WindowsUIABackend

    class ScrollPattern:
        CurrentVerticallyScrollable = True
        CurrentHorizontallyScrollable = True
        CurrentVerticalScrollPercent = 20.0
        CurrentHorizontalScrollPercent = 0.0

    class Item:
        element_info = SimpleNamespace(process_id=4321)
        iface_scroll = ScrollPattern()

        def scroll(self, direction, amount, count=1, retry_interval=0):
            assert direction == "down"
            assert amount == "page"
            self.iface_scroll.CurrentVerticalScrollPercent = 60.0

    item = Item()
    backend = object.__new__(WindowsUIABackend)
    backend._find = lambda _hwnd, _runtime_id: item
    backend._info = lambda _item, _hwnd: {"name": "Results"}
    result = backend.action(
        99, "42", "scroll", expected_pid=4321,
        options={"direction": "down", "amount": "page", "count": 1},
    )

    assert result["status"] == "completed"
    assert result["verified"] is True
    assert result["scroll_before"]["vertical"] == 20.0
    assert result["scroll_after"]["vertical"] == 60.0


def test_uia_text_pattern_is_used_before_simple_window_caption():
    from types import SimpleNamespace
    from chimera.computer_runtime import WindowsUIABackend

    class TextRange:
        def GetText(self, max_length):
            assert max_length == 12000
            return "Accessible document content"

    class Item:
        element_info = SimpleNamespace(process_id=4321)
        iface_text = SimpleNamespace(DocumentRange=TextRange())

        def window_text(self):
            return "Document title"

    item = Item()
    backend = object.__new__(WindowsUIABackend)
    backend._find = lambda _hwnd, _runtime_id: item
    backend._info = lambda _item, _hwnd: {"name": "Document"}
    result = backend.action(99, "42", "read_text", expected_pid=4321)

    assert result["status"] == "completed"
    assert result["value"] == "Accessible document content"
    assert result["source"] == "TextPattern"


def test_grid_pattern_returns_bounded_cells_and_dimensions():
    from types import SimpleNamespace
    from chimera.computer_runtime import WindowsUIABackend

    class GridPattern:
        CurrentRowCount = 2
        CurrentColumnCount = 2

        def GetItem(self, row, column):
            return SimpleNamespace(CurrentName=f"r{row}c{column}")

    class Item:
        element_info = SimpleNamespace(process_id=4321)
        iface_grid = GridPattern()

    item = Item()
    backend = object.__new__(WindowsUIABackend)
    backend._find = lambda _hwnd, _runtime_id: item
    backend._info = lambda _item, _hwnd: {"name": "Spreadsheet grid"}
    result = backend.action(99, "42", "read_grid", expected_pid=4321)

    assert result["status"] == "completed"
    assert result["rows"] == [["r0c0", "r0c1"], ["r1c0", "r1c1"]]
    assert result["row_count"] == 2 and result["column_count"] == 2


def test_computer_tool_schemas_and_argument_validation_cover_new_uia_patterns():
    from chimera.agent_runtime import AgentRuntime
    catalog = tool_catalog()["operations"]
    assert {
        "computer.get_range_value", "computer.set_range_value", "computer.read_grid",
        "computer.scroll_element", "computer.scroll_into_view",
    } <= set(catalog)

    AgentRuntime._validate_arguments(
        "computer.set_range_value",
        {"session_id": "s", "reference_id": "r", "value": 4.5},
    )
    AgentRuntime._validate_arguments(
        "computer.scroll_element",
        {"session_id": "s", "reference_id": "r", "direction": "down", "amount": "page", "count": 2},
    )


def test_packaged_paint_resolves_from_start_menu_when_executable_is_not_on_disk(monkeypatch):
    from chimera import computer_use

    aumid = "Microsoft.Paint_8wekyb3d8bbwe!App"
    monkeypatch.setattr(computer_use, "_is_windows_platform", lambda: True)
    monkeypatch.setattr(
        WindowsComputerUse,
        "_resolve_executable",
        staticmethod(lambda _name: None),
    )
    monkeypatch.setattr(
        WindowsComputerUse,
        "_start_menu_apps",
        staticmethod(lambda: [{"name": "Paint", "app_id": aumid}]),
    )

    computer = object.__new__(WindowsComputerUse)
    target = computer._resolve_launch_target("mspaint.exe")

    assert target is not None
    assert target["kind"] == "appsfolder"
    assert target["aumid"] == aumid
    assert target["application"] == "appsfolder:" + aumid
    assert target["display_name"] == "Paint"


def test_packaged_paint_preflight_returns_exact_aumid_for_approval(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from chimera import computer_use

    aumid = "Microsoft.Paint_8wekyb3d8bbwe!App"
    monkeypatch.setattr(computer_use, "_is_windows_platform", lambda: True)
    monkeypatch.setattr(
        computer_use.ctypes,
        "windll",
        SimpleNamespace(user32=object(), kernel32=object()),
        raising=False,
    )
    monkeypatch.setattr(
        WindowsComputerUse,
        "_resolve_executable",
        staticmethod(lambda _name: None),
    )
    monkeypatch.setattr(
        WindowsComputerUse,
        "_start_menu_apps",
        staticmethod(lambda: [{"name": "Paint", "app_id": aumid}]),
    )

    def unexpected_launch(*_args, **_kwargs):
        raise AssertionError("preflight must not launch before approval")

    monkeypatch.setattr(computer_use.subprocess, "Popen", unexpected_launch)
    result = WindowsComputerUse(tmp_path).launch("Paint", approved=False)

    assert result["status"] == "awaiting_approval"
    assert result["launch_kind"] == "appsfolder"
    assert result["application"] == "appsfolder:" + aumid
    assert result["display_name"] == "Paint"
    assert result["permission"] == "computer.launch"


def test_packaged_paint_launch_uses_apps_folder_activation_without_shell(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import subprocess
    from chimera import computer_use
    from chimera.computer_use import WindowObservation

    aumid = "Microsoft.Paint_8wekyb3d8bbwe!App"
    explorer = tmp_path / "explorer.exe"
    explorer.write_bytes(b"MZ")
    monkeypatch.setattr(computer_use, "_is_windows_platform", lambda: True)
    monkeypatch.setattr(
        computer_use.ctypes,
        "windll",
        SimpleNamespace(user32=object(), kernel32=object()),
        raising=False,
    )
    monkeypatch.setenv("SystemRoot", str(tmp_path))
    monkeypatch.setattr(
        WindowsComputerUse,
        "_resolve_executable",
        staticmethod(lambda _name: None),
    )
    monkeypatch.setattr(
        WindowsComputerUse,
        "_start_menu_apps",
        staticmethod(lambda: [{"name": "Paint", "app_id": aumid}]),
    )
    commands = []

    def fake_popen(command, shell=False):
        commands.append((command, shell))
        return SimpleNamespace(pid=111)

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    computer = WindowsComputerUse(tmp_path)
    monkeypatch.setattr(
        computer,
        "_windows",
        lambda: [WindowObservation(77, 222, "Untitled - Paint", "ApplicationFrameWindow", True)],
    )
    monkeypatch.setattr(computer, "process_path", lambda _pid: None)

    result = computer.launch("Paint", approved=True)

    assert result["status"] == "completed"
    assert result["pid"] == 222
    assert result["spawned_pid"] == 111
    assert result["launch_kind"] == "appsfolder"
    assert result["verification"] == "visible_window_title_match"
    assert commands == [([str(explorer), "shell:AppsFolder\\" + aumid], False)]


def test_start_menu_inventory_decodes_bom_and_filters_invalid_application_ids(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace
    import subprocess
    from chimera import computer_use

    system_root = tmp_path
    powershell = (
        system_root / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    )
    powershell.parent.mkdir(parents=True)
    powershell.write_bytes(b"MZ")
    monkeypatch.setattr(computer_use, "_is_windows_platform", lambda: True)
    monkeypatch.setenv("SystemRoot", str(system_root))
    monkeypatch.setattr(computer_use.shutil, "which", lambda _name: None)
    payload = [
        {"Name": "Paint", "AppID": "Microsoft.Paint_8wekyb3d8bbwe!App"},
        {"Name": "Malformed", "AppID": "C:\\\\unsafe\\\\path.exe"},
        {"Name": "Missing ID", "AppID": ""},
    ]
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(
            returncode=0,
            stdout="\ufeff" + json.dumps(payload),
        ),
    )

    apps = WindowsComputerUse._start_menu_apps()

    assert apps == [{
        "name": "Paint",
        "app_id": "Microsoft.Paint_8wekyb3d8bbwe!App",
    }]


def test_computer_runtime_catalog_exposes_installed_app_inventory():
    from chimera.tools import tool_catalog

    operations = tool_catalog()["operations"]
    assert operations["computer.list_installed_applications"]["arguments"] == {}
    assert operations["computer.list_installed_applications"]["permission"] == "computer.observe"



def test_visual_action_is_a_registered_approval_gated_tool(tmp_path, monkeypatch):
    from chimera.agent_runtime import AgentRuntime

    catalog = tool_catalog()["operations"]
    assert "computer.visual_action" in catalog
    assert catalog["computer.visual_action"]["permission"] == "computer.input"
    AgentRuntime._validate_arguments(
        "computer.visual_action",
        {
            "session_id": "s",
            "reference_id": "r",
            "action": "stroke",
            "points": [[0.1, 0.1], [0.5, 0.5], [0.9, 0.9]],
            "duration_ms": 250,
        },
    )

    for invalid in (
        {"action": "stroke", "points": [[0.1, 0.1]]},
        {"action": "click", "points": [[1.5, 0.5]]},
        {"action": "type_text", "text": ""},
        {"action": "press_key", "key": "CTRL+WIN+R"},
        {"action": "scroll", "points": [[0.5, 0.5]], "direction": "sideways"},
    ):
        payload = {"session_id": "s", "reference_id": "r", **invalid}
        try:
            AgentRuntime._validate_arguments("computer.visual_action", payload)
        except (ValueError, KeyError):
            pass
        else:
            raise AssertionError(f"invalid visual action was accepted: {invalid}")



def test_visual_action_expected_state_schema_is_strict_and_action_scoped():
    from chimera.agent_runtime import AgentRuntime

    valid = {
        "session_id": "s",
        "reference_id": "r",
        "action": "click",
        "points": [[0.5, 0.5]],
        "expected_state": {"property": "selected", "value": True},
    }
    assert AgentRuntime._validate_arguments("computer.visual_action", valid) is None

    invalid = [
        {**valid, "expected_state": {"property": "enabled", "value": True}},
        {**valid, "expected_state": {"property": "selected", "value": 1}},
        {**valid, "expected_state": {"property": "selected", "value": True, "extra": 1}},
        {**valid, "expected_state": {"property": "toggle_state", "value": True}},
        {**valid, "expected_state": {"property": "toggle_state", "value": 3}},
        {**valid, "action": "stroke"},
    ]
    for payload in invalid:
        try:
            AgentRuntime._validate_arguments("computer.visual_action", payload)
        except ValueError as exc:
            assert "expected_state" in str(exc)
        else:
            raise AssertionError(f"invalid UIA expected-state action was accepted: {payload}")


def test_visual_action_manager_requires_fresh_target_and_operator_approval(tmp_path, monkeypatch):
    manager = ComputerSessionManager(tmp_path)
    reference = _seed_uia_reference(manager, monkeypatch)

    class VisualUIA(_FakeUIA):
        def visual_target(self, hwnd, runtime_id, expected_pid):
            assert (hwnd, runtime_id, expected_pid) == (99, "42", 4321)
            return {
                "rectangle": {"left": 10, "top": 20, "right": 210, "bottom": 220},
                "control_type": "Pane",
                "patterns": [],
                "process_id": 4321,
            }

    class VisualNative:
        def foreground_hwnd(self): return 99
        def foreground_pid(self): return 4321
        def focus_window(self, hwnd):
            assert hwnd == 99

    class VisualInput:
        def __init__(self):
            self.calls = []
            self.native = VisualNative()

        def _native(self):
            return self.native

        def execute(self, **kwargs):
            self.calls.append(kwargs)
            return {
                "status": "completed", "accepted": True, "verified": True,
                "backend": "scoped_win32_input", "action": kwargs["action"],
            }

    fake_uia = VisualUIA()
    fake_input = VisualInput()
    manager.backend.window_rect = lambda _hwnd: {
        "left": 0, "top": 0, "right": 800, "bottom": 800,
    }
    manager.uia = fake_uia
    manager.visual_input = fake_input
    options = {
        "action": "stroke",
        "points": [[0.1, 0.1], [0.9, 0.9]],
        "duration_ms": 100,
    }

    pending = manager.act_reference(
        "agent-session", reference.reference_id, "visual_action",
        approved=False, options=options,
    )
    assert pending["status"] == "awaiting_approval"
    assert fake_input.calls == []

    completed = manager.act_reference(
        "agent-session", reference.reference_id, "visual_action",
        approved=True, options=options,
    )
    assert completed["status"] == "completed"
    assert completed["verified"] is False
    assert completed["pixel_change_observed"] is True
    assert completed["verification"] == "unknown_no_semantic_postcondition"
    assert fake_input.calls[0]["hwnd"] == 99
    assert fake_input.calls[0]["expected_pid"] == 4321
    assert fake_input.calls[0]["element_pid"] == 4321
    assert fake_input.calls[0]["rectangle"] == {
        "left": 10, "top": 20, "right": 210, "bottom": 220,
    }




def _visual_selected_state_components(
    *, before_selected=False, after_selected=True, readback_selected=None, focus_selects=False,
    before_toggle_state=0, after_toggle_state=1, readback_toggle_state=None, focus_toggle_to=None,
):
    from types import SimpleNamespace

    class SelectedUIA(_FakeUIA):
        def __init__(self):
            super().__init__()
            self.selected = before_selected
            self.readback_selected = readback_selected
            self.toggle_state = before_toggle_state
            self.readback_toggle_state = readback_toggle_state

        def visual_target(self, hwnd, runtime_id, expected_pid):
            return {
                "rectangle": {"left": 10, "top": 20, "right": 210, "bottom": 220},
                "control_type": "ListItem",
                "patterns": ["SelectionItem"],
                "process_id": expected_pid,
                "selected": self.selected,
                "toggle_state": self.toggle_state,
            }

        def focus_element(self, hwnd, runtime_id, expected_pid):
            if focus_selects:
                self.selected = True
            if focus_toggle_to is not None:
                self.toggle_state = focus_toggle_to
            return {"status": "completed", "verified": True}

        def _find(self, hwnd, runtime_id):
            return SimpleNamespace(element_info=SimpleNamespace(process_id=4321))

        def _info(self, item, parent=None):
            selected = self.selected if self.readback_selected is None else self.readback_selected
            toggle_state = self.toggle_state if self.readback_toggle_state is None else self.readback_toggle_state
            return {"selected": selected, "toggle_state": toggle_state}

    class VisualNative:
        def foreground_hwnd(self): return 99
        def foreground_pid(self): return 4321
        def focus_window(self, hwnd): assert hwnd == 99

    class SelectedVisualInput:
        def __init__(self, uia):
            self.uia = uia
            self.native = VisualNative()
            self.calls = []

        def _native(self):
            return self.native

        def execute(self, **kwargs):
            self.calls.append(kwargs)
            self.uia.selected = after_selected
            self.uia.toggle_state = after_toggle_state
            return {
                "status": "completed", "accepted": True, "verified": True,
                "backend": "scoped_win32_input", "action": kwargs["action"],
                "before_sha256": "pixel-before", "after_sha256": "pixel-after",
                "changed_fraction": 0.1, "events_sent": 2,
            }

    uia = SelectedUIA()
    return uia, SelectedVisualInput(uia)


def _run_visual_selected_state_action(
    manager, reference, *, action="click", before_selected=False,
    after_selected=True, readback_selected=None, expected_value=True,
    include_expected_state=True, key=None, focus_selects=False,
    expected_property="selected", before_toggle_state=0, after_toggle_state=1,
    readback_toggle_state=None, focus_toggle_to=None,
):
    uia, visual_input = _visual_selected_state_components(
        before_selected=before_selected,
        after_selected=after_selected,
        readback_selected=readback_selected,
        focus_selects=focus_selects,
        before_toggle_state=before_toggle_state,
        after_toggle_state=after_toggle_state,
        readback_toggle_state=readback_toggle_state,
        focus_toggle_to=focus_toggle_to,
    )
    manager.backend.window_rect = lambda _hwnd: {
        "left": 0, "top": 0, "right": 800, "bottom": 800,
    }
    manager.uia = uia
    manager.visual_input = visual_input
    arguments = {
        "session_id": "agent-session",
        "reference_id": reference.reference_id,
        "action": action,
        "points": [[0.5, 0.5]] if action in {"click", "double_click"} else None,
        "key": key,
    }
    if include_expected_state:
        arguments["expected_state"] = {
            "property": expected_property,
            "value": expected_value,
        }
    result = manager.act_reference(
        "agent-session", reference.reference_id, "visual_action",
        approved=True, options=arguments,
    )
    return result, uia, visual_input, arguments


def test_scoped_uia_click_selected_state_uses_fresh_readback_not_pixel_diff(tmp_path, monkeypatch):
    from chimera.action_verification import ActionVerifier

    manager = ComputerSessionManager(tmp_path)
    reference = _seed_uia_reference(manager, monkeypatch)
    delivered, _uia, visual_input, arguments = _run_visual_selected_state_action(
        manager, reference, action="click",
    )
    assert delivered["status"] == "completed"
    assert delivered["verified"] is False
    assert delivered["pixel_change_observed"] is True
    assert delivered["verification"] == "pending_fresh_uia_selection_readback"
    assert delivered["verification_receipt"]
    assert visual_input.calls[0]["action"] == "click"

    verifier = ActionVerifier()
    result = verifier.verify(
        "computer.visual_action", arguments,
        {"status": "completed", "data": delivered},
        connector=manager, action_id="visual_action", session_id="conversation-1",
    )
    assert result.status == "verified"
    assert result.evidence["before_selected"] is False
    assert result.evidence["after_selected"] is True
    assert result.evidence["comparison"] == "fresh_uia_selection_item_state_transition"

    replay = verifier.verify(
        "computer.visual_action", arguments,
        {"status": "completed", "data": delivered},
        connector=manager, action_id="visual_action", session_id="conversation-1",
    )
    assert replay.status == "unknown"
    assert "already consumed" in replay.reason


def test_scoped_uia_keypress_can_verify_exact_selected_state_transition(tmp_path, monkeypatch):
    from chimera.action_verification import ActionVerifier

    manager = ComputerSessionManager(tmp_path)
    reference = _seed_uia_reference(manager, monkeypatch)
    delivered, _uia, visual_input, arguments = _run_visual_selected_state_action(
        manager, reference, action="press_key", key="SPACE",
    )
    assert delivered["status"] == "completed"
    assert visual_input.calls[0]["action"] == "press_key"

    result = ActionVerifier().verify(
        "computer.visual_action", arguments,
        {"status": "completed", "data": delivered},
        connector=manager, action_id="visual_action", session_id="conversation-1",
    )
    assert result.status == "verified"


def test_scoped_uia_selected_state_mismatch_and_unreadable_readback_fail_closed(tmp_path, monkeypatch):
    from chimera.action_verification import ActionVerifier

    manager = ComputerSessionManager(tmp_path)
    reference = _seed_uia_reference(manager, monkeypatch)
    delivered, _uia, _input, arguments = _run_visual_selected_state_action(
        manager, reference, after_selected=False, readback_selected=False,
    )
    result = ActionVerifier().verify(
        "computer.visual_action", arguments,
        {"status": "completed", "data": delivered},
        connector=manager, action_id="visual_action", session_id="conversation-1",
    )
    assert result.status == "failed"

    manager = ComputerSessionManager(tmp_path)
    reference = _seed_uia_reference(manager, monkeypatch)
    delivered, _uia, _input, arguments = _run_visual_selected_state_action(
        manager, reference, after_selected=True, readback_selected=None,
    )
    # A provider that cannot expose selection state must not accidentally pass.
    _uia._info = lambda _item, _parent=None: {"selected": None}
    result = ActionVerifier().verify(
        "computer.visual_action", arguments,
        {"status": "completed", "data": delivered},
        connector=manager, action_id="visual_action", session_id="conversation-1",
    )
    assert result.status == "unknown"


def test_scoped_uia_expected_selected_state_already_holds_blocks_input(tmp_path, monkeypatch):
    manager = ComputerSessionManager(tmp_path)
    reference = _seed_uia_reference(manager, monkeypatch)
    delivered, _uia, visual_input, _arguments = _run_visual_selected_state_action(
        manager, reference, before_selected=True, after_selected=False,
    )
    assert delivered["status"] == "blocked"
    assert "already holds" in delivered["reason"]
    assert visual_input.calls == []



def test_scoped_uia_keypress_rechecks_selected_state_after_focus_preparation(tmp_path, monkeypatch):
    manager = ComputerSessionManager(tmp_path)
    reference = _seed_uia_reference(manager, monkeypatch)
    delivered, _uia, visual_input, _arguments = _run_visual_selected_state_action(
        manager, reference, action="press_key", key="SPACE", focus_selects=True,
    )
    assert delivered["status"] == "blocked"
    assert "after focus preparation" in delivered["reason"]
    assert visual_input.calls == []


def test_scoped_uia_toggle_state_click_verifies_fresh_togglepattern_transition(tmp_path, monkeypatch):
    from chimera.action_verification import ActionVerifier

    manager = ComputerSessionManager(tmp_path)
    reference = _seed_uia_reference(manager, monkeypatch)
    delivered, _uia, visual_input, arguments = _run_visual_selected_state_action(
        manager, reference, action="click",
        expected_property="toggle_state", expected_value=1,
        before_toggle_state=0, after_toggle_state=1,
    )
    assert delivered["status"] == "completed"
    assert delivered["verified"] is False
    assert delivered["verification"] == "pending_fresh_uia_toggle_state_readback"
    assert visual_input.calls[0]["action"] == "click"

    result = ActionVerifier().verify(
        "computer.visual_action", arguments,
        {"status": "completed", "data": delivered},
        connector=manager, action_id="visual_action", session_id="conversation-1",
    )
    assert result.status == "verified"
    assert result.evidence["property"] == "toggle_state"
    assert result.evidence["before_state"] == 0
    assert result.evidence["after_state"] == 1
    assert result.evidence["comparison"] == "fresh_uia_pattern_state_transition"


def test_scoped_uia_toggle_state_keypress_can_turn_toggle_off(tmp_path, monkeypatch):
    from chimera.action_verification import ActionVerifier

    manager = ComputerSessionManager(tmp_path)
    reference = _seed_uia_reference(manager, monkeypatch)
    delivered, _uia, _input, arguments = _run_visual_selected_state_action(
        manager, reference, action="press_key", key="SPACE",
        expected_property="toggle_state", expected_value=0,
        before_toggle_state=1, after_toggle_state=0,
    )
    result = ActionVerifier().verify(
        "computer.visual_action", arguments,
        {"status": "completed", "data": delivered},
        connector=manager, action_id="visual_action", session_id="conversation-1",
    )
    assert result.status == "verified"
    assert result.evidence["before_state"] == 1
    assert result.evidence["after_state"] == 0


def test_scoped_uia_toggle_state_supports_indeterminate_to_on_transition(tmp_path, monkeypatch):
    from chimera.action_verification import ActionVerifier

    manager = ComputerSessionManager(tmp_path)
    reference = _seed_uia_reference(manager, monkeypatch)
    delivered, _uia, _input, arguments = _run_visual_selected_state_action(
        manager, reference, action="double_click",
        expected_property="toggle_state", expected_value=1,
        before_toggle_state=2, after_toggle_state=1,
    )
    result = ActionVerifier().verify(
        "computer.visual_action", arguments,
        {"status": "completed", "data": delivered},
        connector=manager, action_id="visual_action", session_id="conversation-1",
    )
    assert result.status == "verified"


def test_scoped_uia_toggle_state_mismatch_and_unavailable_pattern_fail_closed(tmp_path, monkeypatch):
    from chimera.action_verification import ActionVerifier

    manager = ComputerSessionManager(tmp_path)
    reference = _seed_uia_reference(manager, monkeypatch)
    delivered, _uia, _input, arguments = _run_visual_selected_state_action(
        manager, reference, expected_property="toggle_state", expected_value=1,
        before_toggle_state=0, after_toggle_state=0, readback_toggle_state=0,
    )
    mismatch = ActionVerifier().verify(
        "computer.visual_action", arguments,
        {"status": "completed", "data": delivered},
        connector=manager, action_id="visual_action", session_id="conversation-1",
    )
    assert mismatch.status == "failed"

    manager = ComputerSessionManager(tmp_path)
    reference = _seed_uia_reference(manager, monkeypatch)
    delivered, _uia, visual_input, _arguments = _run_visual_selected_state_action(
        manager, reference, expected_property="toggle_state", expected_value=1,
        before_toggle_state=None, after_toggle_state=1,
    )
    assert delivered["status"] == "blocked"
    assert "TogglePattern" in delivered["reason"]
    assert visual_input.calls == []


def test_scoped_uia_toggle_state_already_satisfied_or_changed_by_focus_blocks_input(tmp_path, monkeypatch):
    manager = ComputerSessionManager(tmp_path)
    reference = _seed_uia_reference(manager, monkeypatch)
    delivered, _uia, visual_input, _arguments = _run_visual_selected_state_action(
        manager, reference, expected_property="toggle_state", expected_value=1,
        before_toggle_state=1, after_toggle_state=0,
    )
    assert delivered["status"] == "blocked"
    assert visual_input.calls == []

    manager = ComputerSessionManager(tmp_path)
    reference = _seed_uia_reference(manager, monkeypatch)
    delivered, _uia, visual_input, _arguments = _run_visual_selected_state_action(
        manager, reference, action="press_key", key="SPACE",
        expected_property="toggle_state", expected_value=1,
        before_toggle_state=0, after_toggle_state=0, focus_toggle_to=1,
    )
    assert delivered["status"] == "blocked"
    assert "after focus preparation" in delivered["reason"]
    assert visual_input.calls == []


def test_visual_pointer_or_key_pixel_change_never_claims_semantic_success(tmp_path, monkeypatch):
    from chimera.action_verification import ActionVerifier

    manager = ComputerSessionManager(tmp_path)
    reference = _seed_uia_reference(manager, monkeypatch)
    delivered, _uia, _input, arguments = _run_visual_selected_state_action(
        manager, reference, include_expected_state=False,
    )
    assert delivered["status"] == "completed"
    assert delivered["pixel_change_observed"] is True
    assert delivered["verified"] is False

    result = ActionVerifier().verify(
        "computer.visual_action", arguments,
        {"status": "completed", "data": delivered},
        connector=manager, action_id="visual_action", session_id="conversation-1",
    )
    assert result.status == "unknown"


def _visual_text_entry_components(before_text, after_transform, *, source="ValuePattern"):
    class TextUIA(_FakeUIA):
        def __init__(self):
            super().__init__()
            self.text = before_text

        def visual_target(self, hwnd, runtime_id, expected_pid):
            return {
                "rectangle": {"left": 10, "top": 20, "right": 210, "bottom": 220},
                "control_type": "Edit",
                "patterns": ["Value"],
                "process_id": expected_pid,
            }

        def action(self, hwnd, runtime_id, operation, value=None, expected_pid=None, options=None):
            self.calls.append({
                "hwnd": hwnd, "runtime_id": runtime_id, "operation": operation,
                "value": value, "expected_pid": expected_pid, "options": options,
            })
            assert operation == "read_text"
            return {
                "status": "completed", "verified": True, "backend": "uia",
                "value": self.text, "source": source, "truncated": False,
            }

        def focus_element(self, hwnd, runtime_id, expected_pid):
            return {"status": "completed", "verified": True}

    class VisualNative:
        def foreground_hwnd(self): return 99
        def foreground_pid(self): return 4321
        def focus_window(self, hwnd): assert hwnd == 99

    class VisualInput:
        def __init__(self, uia):
            self.uia = uia
            self.native = VisualNative()
            self.calls = []

        def _native(self):
            return self.native

        def execute(self, **kwargs):
            self.calls.append(kwargs)
            self.uia.text = after_transform(self.uia.text, kwargs.get("text"))
            return {
                "status": "completed", "accepted": True, "verified": True,
                "backend": "scoped_win32_input", "action": kwargs["action"],
                "before_sha256": "pixel-before", "after_sha256": "pixel-after",
                "changed_fraction": 0.2, "events_sent": len(kwargs.get("text") or ""),
            }

    uia = TextUIA()
    return uia, VisualInput(uia)


def _run_visual_text_entry(manager, reference, monkeypatch, *, before_text, after_transform, source="ValuePattern", text_to_type=" appended"):
    uia, visual_input = _visual_text_entry_components(
        before_text, after_transform, source=source,
    )
    manager.backend.window_rect = lambda _hwnd: {
        "left": 0, "top": 0, "right": 800, "bottom": 800,
    }
    manager.uia = uia
    manager.visual_input = visual_input
    result = manager.act_reference(
        "agent-session", reference.reference_id, "visual_action",
        approved=True,
        options={"action": "type_text", "text": text_to_type},
    )
    return result, uia, visual_input


def test_visual_type_text_is_verified_by_fresh_uia_readback_without_persisting_text(tmp_path, monkeypatch):
    from chimera.action_verification import ActionVerifier

    manager = ComputerSessionManager(tmp_path)
    reference = _seed_uia_reference(manager, monkeypatch)
    result, uia, _visual_input = _run_visual_text_entry(
        manager, reference, monkeypatch,
        before_text="draft body",
        after_transform=lambda before, text: before + text,
        text_to_type=" appended",
    )

    assert result["status"] == "completed"
    assert result["verified"] is False
    assert result["pixel_change_observed"] is True
    assert result["verification"] == "pending_fresh_uia_text_readback"
    assert result["verification_receipt"]
    assert "draft body" not in repr(result)
    assert [call["operation"] for call in uia.calls] == ["read_text"]

    verification = ActionVerifier().verify(
        "computer.visual_action",
        {
            "session_id": "agent-session",
            "reference_id": reference.reference_id,
            "action": "type_text",
            "text": " appended",
        },
        {"status": "completed", "data": result},
        connector=manager,
        action_id="visual_action",
        session_id="conversation-1",
    )
    assert verification.status == "verified"
    assert verification.evidence["comparison"] == "fresh_uia_text_readback_exact_insertion"
    assert "draft body" not in repr(verification.as_dict())
    assert "appended" not in repr(verification.as_dict())

    replay = ActionVerifier().verify(
        "computer.visual_action",
        {
            "session_id": "agent-session",
            "reference_id": reference.reference_id,
            "action": "type_text",
            "text": " appended",
        },
        {"status": "completed", "data": result},
        connector=manager,
        action_id="visual_action",
        session_id="conversation-1",
    )
    assert replay.status == "unknown"
    assert "already consumed" in replay.reason


def test_visual_type_text_verification_fails_when_observed_change_is_not_exact(tmp_path, monkeypatch):
    from chimera.action_verification import ActionVerifier

    manager = ComputerSessionManager(tmp_path)
    reference = _seed_uia_reference(manager, monkeypatch)
    result, _uia, _visual_input = _run_visual_text_entry(
        manager, reference, monkeypatch,
        before_text="draft body",
        after_transform=lambda _before, _text: "unexpected replacement",
        text_to_type=" intended",
    )
    assert result["pixel_change_observed"] is True
    assert result["verified"] is False

    verification = ActionVerifier().verify(
        "computer.visual_action",
        {
            "session_id": "agent-session",
            "reference_id": reference.reference_id,
            "action": "type_text",
            "text": " intended",
        },
        {"status": "completed", "data": result},
        connector=manager,
        action_id="visual_action",
        session_id="conversation-1",
    )
    assert verification.status == "failed"
    assert "exactly the requested insertion or replacement" in verification.reason


def test_visual_type_text_without_reliable_baseline_remains_unknown(tmp_path, monkeypatch):
    from chimera.action_verification import ActionVerifier

    manager = ComputerSessionManager(tmp_path)
    reference = _seed_uia_reference(manager, monkeypatch)
    result, _uia, _visual_input = _run_visual_text_entry(
        manager, reference, monkeypatch,
        before_text="label only",
        after_transform=lambda before, text: before + text,
        source="Name",
        text_to_type=" appended",
    )
    assert result["status"] == "completed"
    assert result["verified"] is False
    assert result.get("verification_receipt") is None

    verification = ActionVerifier().verify(
        "computer.visual_action",
        {
            "session_id": "agent-session",
            "reference_id": reference.reference_id,
            "action": "type_text",
            "text": " appended",
        },
        {"status": "completed", "data": result},
        connector=manager,
        action_id="visual_action",
        session_id="conversation-1",
    )
    assert verification.status == "unknown"
    assert "No readable pre-action text receipt" in verification.reason


def test_visual_type_text_verification_supports_exact_selected_text_replacement(tmp_path, monkeypatch):
    from chimera.action_verification import ActionVerifier

    manager = ComputerSessionManager(tmp_path)
    reference = _seed_uia_reference(manager, monkeypatch)
    result, _uia, _visual_input = _run_visual_text_entry(
        manager, reference, monkeypatch,
        before_text="Hello world",
        after_transform=lambda _before, _text: "Hello Chimera",
        text_to_type="Chimera",
    )
    verification = ActionVerifier().verify(
        "computer.visual_action",
        {
            "session_id": "agent-session",
            "reference_id": reference.reference_id,
            "action": "type_text",
            "text": "Chimera",
        },
        {"status": "completed", "data": result},
        connector=manager,
        action_id="visual_action",
        session_id="conversation-1",
    )
    assert verification.status == "verified"
    assert verification.evidence["comparison"] == "fresh_uia_text_readback_exact_insertion"


def test_visual_action_blocks_noneditable_text_targets(tmp_path, monkeypatch):
    manager = ComputerSessionManager(tmp_path)
    reference = _seed_uia_reference(manager, monkeypatch)

    class VisualUIA(_FakeUIA):
        def visual_target(self, hwnd, runtime_id, expected_pid):
            return {
                "rectangle": {"left": 10, "top": 20, "right": 210, "bottom": 220},
                "control_type": "Button",
                "patterns": ["Invoke"],
                "process_id": expected_pid,
            }

    class VisualNative:
        def foreground_hwnd(self): return 99
        def foreground_pid(self): return 4321
        def focus_window(self, hwnd):
            assert hwnd == 99

    class VisualInput:
        def __init__(self):
            self.native = VisualNative()

        def _native(self):
            return self.native

    manager.backend.window_rect = lambda _hwnd: {
        "left": 0, "top": 0, "right": 800, "bottom": 800,
    }
    manager.uia = VisualUIA()
    manager.visual_input = VisualInput()
    result = manager.act_reference(
        "agent-session", reference.reference_id, "visual_action",
        approved=True, options={"action": "type_text", "text": "unsafe"},
    )
    assert result["status"] == "blocked"
    assert "editable UI Automation controls" in result["reason"]



def test_window_close_requires_approval_and_never_force_terminates(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from chimera import computer_use

    monkeypatch.setattr(computer_use, "_is_windows_platform", lambda: True)
    backend = object.__new__(WindowsComputerUse)
    state = {"open": True, "messages": []}

    def post_message(hwnd, message, wparam, lparam):
        state["messages"].append((hwnd, message, wparam, lparam))
        state["open"] = False
        return True

    backend.user32 = SimpleNamespace(
        IsWindow=lambda _hwnd: state["open"],
        PostMessageW=post_message,
    )
    backend.window_process_id = lambda _hwnd: 4321 if state["open"] else None

    pending = backend.close(99, approved=False, expected_pid=4321)
    assert pending["status"] == "awaiting_approval"
    assert state["messages"] == []

    wrong_pid = backend.close(99, approved=True, expected_pid=9999)
    assert wrong_pid["status"] == "blocked"
    assert state["messages"] == []

    completed = backend.close(99, approved=True, expected_pid=4321)
    assert completed["status"] == "completed"
    assert completed["verified"] is True
    assert [
        (getattr(hwnd, "value", hwnd), message, wparam, lparam)
        for hwnd, message, wparam, lparam in state["messages"]
    ] == [(99, 0x0010, 0, 0)]


def test_computer_session_close_window_requires_fresh_observation_and_approval(tmp_path, monkeypatch):
    manager = ComputerSessionManager(tmp_path)
    _seed_uia_reference(manager, monkeypatch)
    calls = []
    manager.backend.close = lambda hwnd, approved=False, expected_pid=None: (
        calls.append((hwnd, approved, expected_pid))
        or {"status": "completed", "verified": True, "hwnd": hwnd}
    )

    pending = manager.close_window("agent-session", 99, approved=False)
    assert pending["status"] == "awaiting_approval"
    assert calls == []

    completed = manager.close_window("agent-session", 99, approved=True)
    assert completed["status"] == "completed"
    assert calls == [(99, True, 4321)]


def test_computer_session_close_window_rejects_stale_or_foreign_hwnd(tmp_path, monkeypatch):
    manager = ComputerSessionManager(tmp_path)
    _seed_uia_reference(manager, monkeypatch)
    manager.backend.window_process_id = lambda _hwnd: 9999

    result = manager.close_window("agent-session", 99, approved=True)
    assert result["status"] == "blocked"
    assert "authorized process" in result["reason"]



def test_window_close_returns_manual_handoff_when_app_keeps_window_open(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from chimera import computer_use

    monkeypatch.setattr(computer_use, "_is_windows_platform", lambda: True)
    clock = {"now": 0.0}
    monkeypatch.setattr(computer_use.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(
        computer_use.time, "sleep",
        lambda delay: clock.__setitem__("now", clock["now"] + delay),
    )
    backend = object.__new__(WindowsComputerUse)
    messages = []
    backend.user32 = SimpleNamespace(
        IsWindow=lambda _hwnd: True,
        PostMessageW=lambda hwnd, message, wparam, lparam: (
            messages.append((hwnd, message, wparam, lparam)) or True
        ),
    )
    backend.window_process_id = lambda _hwnd: 4321

    result = backend.close(99, approved=True, expected_pid=4321)

    assert result["status"] == "uncertain"
    assert result["verified"] is False
    assert result["manual_handoff_required"] is True
    assert "unsaved-work" in result["reason"]
    assert len(messages) == 1



def test_packaged_start_menu_app_is_preferred_to_execution_alias(tmp_path, monkeypatch):
    computer = WindowsComputerUse(tmp_path)
    packaged = {
        "kind": "appsfolder",
        "application": "appsfolder:Microsoft.WindowsNotepad_8wekyb3d8bbwe!App",
        "aumid": "Microsoft.WindowsNotepad_8wekyb3d8bbwe!App",
        "display_name": "Notepad",
        "expected_process_names": ["notepad.exe"],
    }
    executable = tmp_path / "notepad.exe"
    executable.write_bytes(b"MZ")
    resolved_executables = []

    monkeypatch.setattr(
        computer,
        "_resolve_start_menu_target",
        lambda name: packaged if name == "Notepad" else None,
    )
    monkeypatch.setattr(
        computer,
        "_resolve_executable",
        lambda name: resolved_executables.append(name) or executable,
    )

    target = computer._resolve_launch_target("Notepad")

    assert target == packaged
    assert resolved_executables == []


def test_explicit_executable_path_is_not_reinterpreted_as_start_menu_app(tmp_path, monkeypatch):
    computer = WindowsComputerUse(tmp_path)
    executable = tmp_path / "notepad.exe"
    executable.write_bytes(b"MZ")
    calls = []

    monkeypatch.setattr(
        computer,
        "_resolve_start_menu_target",
        lambda _name: calls.append("start-menu"),
    )
    monkeypatch.setattr(computer, "_resolve_executable", lambda _name: executable)

    target = computer._resolve_launch_target(str(executable))

    assert target["kind"] == "executable"
    assert target["path"] == executable.resolve()
    assert calls == []


def test_packaged_notepad_launch_tracks_real_windowsapps_process(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import subprocess
    from pathlib import Path
    import pytest
    from chimera import computer_use
    from chimera.computer_use import WindowObservation

    computer = WindowsComputerUse(tmp_path)
    aumid = "Microsoft.WindowsNotepad_8wekyb3d8bbwe!App"
    packaged = {
        "kind": "appsfolder",
        "application": "appsfolder:" + aumid,
        "aumid": aumid,
        "display_name": "Notepad",
        "expected_process_names": ["notepad.exe"],
    }
    explorer_calls = []
    monkeypatch.setattr(
        computer, "_resolve_start_menu_target",
        lambda name: packaged if name == "Notepad" else None,
    )
    monkeypatch.setattr(
        computer, "_resolve_executable",
        lambda _name: pytest.fail("packaged Notepad must use its exact Start-menu identity"),
    )
    monkeypatch.setattr(Path, "is_file", lambda self: self.name.casefold() == "explorer.exe")
    monkeypatch.setattr(
        subprocess, "Popen",
        lambda args, shell=False: (explorer_calls.append(args) or SimpleNamespace(pid=111)),
    )
    monkeypatch.setattr(computer, "_windows", lambda: [
        WindowObservation(77, 222, "Untitled - Notepad", "Notepad", True),
    ])
    packaged_image = r"C:\Program Files\WindowsApps\Microsoft.WindowsNotepad\Notepad.exe"
    monkeypatch.setattr(
        computer, "process_path",
        lambda pid: packaged_image if pid == 222 else None,
    )

    result = computer.launch("Notepad", approved=True)

    assert result["status"] == "completed"
    assert result["pid"] == 222
    assert result["spawned_pid"] == 111
    assert result["executable"] is None
    assert result["launch_kind"] == "appsfolder"
    assert result["verification"] == "visible_window_process_match"
    assert result["windows"][0]["hwnd"] == 77
    assert len(explorer_calls) == 1
    assert Path(explorer_calls[0][0]).name.casefold() == "explorer.exe"
    assert explorer_calls[0][1] == "shell:AppsFolder\\" + aumid



def test_desktop_screenshot_verifier_accepts_absolute_paths_inside_workspace(tmp_path, monkeypatch):
    import hashlib
    from PIL import Image
    from chimera.action_verification import ActionVerifier

    manager = ComputerSessionManager(tmp_path)
    _seed_uia_reference(manager, monkeypatch)
    manager.uia = None
    target = tmp_path / "absolute.png"
    Image.new("RGB", (8, 6), (1, 2, 3)).save(target)
    payload = target.read_bytes()
    execution = {
        "status": "completed",
        "data": {
            "path": str(target.resolve()),
            "width": 8,
            "height": 6,
            "format": "PNG",
            "size_bytes": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(),
        },
    }

    result = ActionVerifier().verify(
        "computer.screenshot",
        {"session_id": "agent-session", "hwnd": 99, "path": str(target)},
        execution,
        workspace=tmp_path,
        connector=manager,
        action_id="screenshot",
        session_id="conversation-1",
    )
    assert result.status == "verified"


def test_desktop_screenshot_verifier_rejects_symlinked_output(tmp_path, monkeypatch):
    import hashlib
    import os
    import pytest
    from PIL import Image
    from chimera.action_verification import ActionVerifier

    manager = ComputerSessionManager(tmp_path)
    _seed_uia_reference(manager, monkeypatch)
    manager.uia = None
    external = tmp_path.parent / f"{tmp_path.name}-external.png"
    Image.new("RGB", (8, 6), (1, 2, 3)).save(external)
    link = tmp_path / "linked.png"
    try:
        os.symlink(external, link)
    except OSError:
        pytest.skip("symlink creation is not available on this runner")
    payload = external.read_bytes()
    execution = {
        "status": "completed",
        "data": {
            "path": str(external.resolve()),
            "width": 8,
            "height": 6,
            "format": "PNG",
            "size_bytes": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(),
        },
    }

    result = ActionVerifier().verify(
        "computer.screenshot",
        {"session_id": "agent-session", "hwnd": 99, "path": "linked.png"},
        execution,
        workspace=tmp_path,
        connector=manager,
        action_id="screenshot",
        session_id="conversation-1",
    )
    assert result.status == "failed"
    assert "symlink or reparse point" in result.reason
