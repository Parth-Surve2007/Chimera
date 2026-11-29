from types import SimpleNamespace

import pytest

from chimera.agent_runtime import AgentRuntime, AgentSessionStore
from chimera.computer_use import WindowsComputerUse
from chimera.task_execution import TaskPolicy
from chimera.tools import tool_catalog


class UnusedProvider:
    def decide(self, *args, **kwargs):
        raise AssertionError("No model decision is needed for this catalogue test")


def test_general_command_tool_is_registered_as_high_impact_build_action():
    spec = tool_catalog()["operations"]["computer.run_command"]
    assert spec["permission"] == "computer.execute"
    assert {"command", "cwd", "timeout_seconds"} == set(spec["arguments"])
    with pytest.raises(PermissionError, match="Plan Mode is read-only"):
        TaskPolicy.validate("plan", "computer.run_command", spec["permission"])
    assert TaskPolicy.validate("build", "computer.run_command", spec["permission"])


def test_general_command_tool_is_offered_without_an_authorized_desktop_app(tmp_path):
    runtime = AgentRuntime(AgentSessionStore(tmp_path / "chimera.db"), UnusedProvider())
    session_id = runtime.create_session(mode="build")
    catalog = runtime._protocol_catalog(runtime.store.session(session_id))
    assert "computer.run_command" in {item["id"] for item in catalog["tools"]}


def test_run_command_requires_approval_and_runs_exact_command_as_current_user(monkeypatch, tmp_path):
    calls = []
    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        return SimpleNamespace(returncode=0, stdout="command-output", stderr="")
    monkeypatch.setattr("chimera.computer_use.subprocess.run", fake_run)
    computer = WindowsComputerUse()
    pending = computer.run_command("echo approved", str(tmp_path), timeout_seconds=17, approved=False)
    assert pending["status"] == "awaiting_approval"
    assert pending["command"] == "echo approved"
    assert pending["cwd"] == str(tmp_path.resolve())
    assert pending["execution_identity"] == "current signed-in user"
    assert pending["elevation"] == "none"
    assert calls == []
    completed = computer.run_command("echo approved", str(tmp_path), timeout_seconds=17, approved=True)
    assert completed["status"] == "completed"
    assert completed["return_code"] == 0
    assert completed["stdout"] == "command-output"
    assert calls[0][0] == "echo approved"
    assert calls[0][1]["shell"] is True
    assert calls[0][1]["cwd"] == str(tmp_path.resolve())
    assert calls[0][1]["timeout"] == 17
    assert calls[0][1]["stdin"] is not None


def test_run_command_rejects_bad_timeout_and_nonexistent_cwd(tmp_path):
    computer = WindowsComputerUse()
    bad_timeout = computer.run_command("echo hi", str(tmp_path), 0, approved=True)
    bad_cwd = computer.run_command("echo hi", str(tmp_path / "missing"), 10, approved=True)
    assert bad_timeout["status"] == "failed" and "timeout" in bad_timeout["reason"]
    assert bad_cwd["status"] == "failed" and "working directory" in bad_cwd["reason"]



def test_plan_mode_allows_screenshot_observation_but_not_desktop_mutation():
    assert TaskPolicy.validate("plan", "computer.cua_capture_window", "computer.screenshot")
    assert TaskPolicy.validate("plan", "computer.screenshot", "computer.screenshot")
    with pytest.raises(PermissionError, match="Plan Mode is read-only"):
        TaskPolicy.validate("plan", "computer.cua_click", "computer.input")


def test_interactive_terminal_tools_are_registered_with_plan_read_only_status(tmp_path):
    operations = tool_catalog()["operations"]
    assert operations["computer.start_command"]["permission"] == "computer.execute"
    assert operations["computer.command_status"]["permission"] == "computer.observe"
    assert operations["computer.write_command_stdin"]["permission"] == "computer.execute"
    assert operations["computer.stop_command"]["permission"] == "computer.execute"

    assert TaskPolicy.validate("plan", "computer.command_status", "computer.observe")
    for tool in ("computer.start_command", "computer.write_command_stdin", "computer.stop_command"):
        with pytest.raises(PermissionError, match="Plan Mode is read-only"):
            TaskPolicy.validate("plan", tool, "computer.execute")


def test_interactive_terminal_tools_are_offered_without_desktop_authorization(tmp_path):
    runtime = AgentRuntime(AgentSessionStore(tmp_path / "chimera.db"), UnusedProvider())
    session_id = runtime.create_session(mode="build")
    catalog = runtime._protocol_catalog(runtime.store.session(session_id))
    available = {item["id"] for item in catalog["tools"]}
    assert {
        "computer.start_command",
        "computer.command_status",
        "computer.write_command_stdin",
        "computer.stop_command",
    }.issubset(available)


def test_interactive_terminal_arguments_are_strict_and_bounded(tmp_path):
    cwd = str(tmp_path.resolve())
    AgentRuntime._validate_arguments(
        "computer.start_command",
        {"command": "python -u server.py", "cwd": cwd, "timeout_seconds": 120},
    )
    AgentRuntime._validate_arguments(
        "computer.command_status",
        {"command_session_id": "abc", "after_sequence": 0, "wait_seconds": 2},
    )
    AgentRuntime._validate_arguments(
        "computer.write_command_stdin",
        {"command_session_id": "abc", "input": "yes", "send_newline": True},
    )
    AgentRuntime._validate_arguments(
        "computer.stop_command",
        {"command_session_id": "abc", "grace_seconds": 2},
    )
    with pytest.raises(ValueError, match="wait_seconds"):
        AgentRuntime._validate_arguments(
            "computer.command_status",
            {"command_session_id": "abc", "wait_seconds": 11},
        )
    with pytest.raises(ValueError, match="unsupported arguments"):
        AgentRuntime._validate_arguments(
            "computer.stop_command",
            {"command_session_id": "abc", "force": True},
        )
