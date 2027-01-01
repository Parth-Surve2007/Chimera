from types import SimpleNamespace

import pytest

from chimera.agent_runtime import AgentRuntime, AgentSessionStore
from chimera.computer_use import WindowsComputerUse


@pytest.mark.parametrize("prompt", [
    "Open Blender and render a cube",
    "Open Blender to model a gate",
    "Open Blender, animate the camera",
    "Open Blender\nBuild a chair",
    "Start Blender and Calculator",
    "Launch Blender with scene.blend",
    "Open Blender. Do not close it. Render a cube.",
    "Open Blender. Do not close it and then render the scene.",
])
def test_follow_up_needs_a_decision(prompt):
    assert not AgentRuntime._is_terminal_launch_request(prompt, targets=["Blender"])


def test_launch_shortcut_checks_target():
    launch = AgentRuntime._is_terminal_launch_request
    assert launch("Please open Blender.", targets=[r"C:\Apps\Blender.exe"])
    assert launch("Open Notepad. Do not create a text file.", targets=["notepad"])
    assert not launch("Open Blender", targets=["Notepad"])


def test_second_action_needs_its_own_approval_after_launch(tmp_path, monkeypatch):
    launches = []

    def launch(self, executable, approved=False):
        if not approved:
            return {"status": "awaiting_approval", "requested_application": executable,
                    "application": "Blender", "permission": "computer.launch"}
        launches.append(executable)
        return {"status": "completed", "executable": "blender.exe", "pid": 42,
                "windows": [{"pid": 42, "hwnd": 7, "title": "Blender"}]}

    monkeypatch.setattr(WindowsComputerUse, "launch", launch)
    decisions = iter([
        {"type": "tool_call", "tool": "computer.launch", "arguments": {"executable": "Blender"}},
        {"type": "tool_call", "tool": "workspace.create_file",
         "arguments": {"path": "scene.txt", "content": "Scene summary"}},
        {"type": "message", "content": "Scene summary saved."},
    ])
    provider = SimpleNamespace(config=None, decide=lambda *args, **kwargs: next(decisions))
    runtime = AgentRuntime(AgentSessionStore(tmp_path / "run.db"), provider)
    sid = runtime.create_session(tmp_path, mode="build")
    start = runtime.send(sid, "Open Blender and build a scene summary in scene.txt")
    assert start["status"] == "awaiting_approval"
    second = runtime.approve_pending(sid, True)
    assert second["status"] == "awaiting_approval" and second["tool"] == "workspace.create_file"
    assert not (tmp_path / "scene.txt").exists()
    assert runtime.approve_pending(sid, True)["status"] == "completed"
    assert (tmp_path / "scene.txt").read_text() == "Scene summary"
    assert launches == ["Blender"]
