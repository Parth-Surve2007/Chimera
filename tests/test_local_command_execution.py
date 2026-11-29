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
    import subprocess

    class FakePipe:
        def __init__(self, value):
            self.value = value
            self.read_count = 0
            self.closed = False

        def read(self, size):
            self.read_count += 1
            if not self.value:
                return b""
            chunk, self.value = self.value[:size], self.value[size:]
            return chunk

        def close(self):
            self.closed = True

    class FakeProcess:
        pid = 987654321

        def __init__(self):
            self.stdout = FakePipe(b"command-output")
            self.stderr = FakePipe(b"")
            self.returncode = 0

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            return self.returncode

        def kill(self):
            self.returncode = -9

    calls = []
    process = FakeProcess()

    def fake_popen(command, **kwargs):
        calls.append((command, kwargs))
        return process

    monkeypatch.setattr("chimera.computer_use.subprocess.Popen", fake_popen)
    computer = WindowsComputerUse()
    pending = computer.run_command("echo approved", str(tmp_path), timeout_seconds=17, approved=False)
    assert pending["status"] == "awaiting_approval"
    assert pending["command"] == "echo approved"
    assert pending["cwd"] == str(tmp_path.resolve())
    assert pending["execution_identity"] == "current signed-in user"
    assert pending["elevation"] == "none"
    assert pending["output_limit_chars_per_stream"] == 24000
    assert calls == []

    completed = computer.run_command("echo approved", str(tmp_path), timeout_seconds=17, approved=True)
    assert completed["status"] == "completed"
    assert completed["return_code"] == 0
    assert completed["stdout"] == "command-output"
    assert completed["stderr"] == ""
    assert completed["stdout_truncated"] is False
    assert completed["output_streams_drained"] is True
    assert calls[0][0] == "echo approved"
    assert calls[0][1]["shell"] is True
    assert calls[0][1]["cwd"] == str(tmp_path.resolve())
    assert calls[0][1]["stdin"] == subprocess.DEVNULL
    assert calls[0][1]["stdout"] == subprocess.PIPE
    assert calls[0][1]["stderr"] == subprocess.PIPE
    assert calls[0][1]["bufsize"] == 0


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


def test_run_command_stream_capture_is_bounded_and_reports_truncation(monkeypatch, tmp_path):
    class FakePipe:
        def __init__(self, value):
            self.value = value

        def read(self, size):
            if not self.value:
                return b""
            chunk, self.value = self.value[:size], self.value[size:]
            return chunk

        def close(self):
            return None

    class FakeProcess:
        pid = 987654322

        def __init__(self):
            self.stdout = FakePipe(b"x" * 50000)
            self.stderr = FakePipe(b"y" * 35000)
            self.returncode = 0

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            return self.returncode

    process = FakeProcess()
    monkeypatch.setattr(
        "chimera.computer_use.subprocess.Popen",
        lambda *_args, **_kwargs: process,
    )
    result = WindowsComputerUse().run_command(
        "generate output", str(tmp_path), timeout_seconds=10, approved=True
    )

    assert result["status"] == "completed"
    assert len(result["stdout"]) == 24000
    assert len(result["stderr"]) == 24000
    assert result["stdout_truncated"] is True
    assert result["stderr_truncated"] is True
    assert result["output_streams_drained"] is True


def test_run_command_timeout_kills_process_and_reports_timeout(monkeypatch, tmp_path):
    import subprocess

    class FakePipe:
        def read(self, _size):
            return b""

        def close(self):
            return None

    class FakeProcess:
        pid = 987654323

        def __init__(self):
            self.stdout = FakePipe()
            self.stderr = FakePipe()
            self.returncode = None
            self.killed = False

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            if self.returncode is None:
                raise subprocess.TimeoutExpired("long-command", timeout)
            return self.returncode

        def kill(self):
            self.killed = True
            self.returncode = -9

    process = FakeProcess()
    monkeypatch.setattr(
        "chimera.computer_use.subprocess.Popen",
        lambda *_args, **_kwargs: process,
    )
    result = WindowsComputerUse().run_command(
        "long command", str(tmp_path), timeout_seconds=1, approved=True
    )

    assert result["status"] == "timed_out"
    assert result["timed_out"] is True
    assert result["return_code"] == -9
    assert process.killed is True


def test_run_command_capture_preserves_utf8_split_across_pipe_reads(monkeypatch, tmp_path):
    class FakePipe:
        def __init__(self, chunks):
            self.chunks = list(chunks)

        def read(self, _size):
            return self.chunks.pop(0) if self.chunks else b""

        def close(self):
            return None

    class FakeProcess:
        pid = 987654324

        def __init__(self):
            self.stdout = FakePipe([b"caf\xc3", b"\xa9 \xf0\x9f", b"\x98\x80"])
            self.stderr = FakePipe([])
            self.returncode = 0

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            return self.returncode

    process = FakeProcess()
    monkeypatch.setattr(
        "chimera.computer_use.subprocess.Popen",
        lambda *_args, **_kwargs: process,
    )
    result = WindowsComputerUse().run_command(
        "unicode-output", str(tmp_path), timeout_seconds=10, approved=True
    )

    assert result["status"] == "completed"
    assert result["stdout"] == "café 😀"
    assert result["stdout_truncated"] is False


def test_run_command_timeout_terminates_observed_descendant_process(monkeypatch, tmp_path):
    import base64
    import os
    import shlex
    import subprocess
    import sys
    import time

    import psutil

    child_code = "import time; time.sleep(30)"
    encoded_child = base64.b64encode(child_code.encode("utf-8")).decode("ascii")
    parent_code = (
        "import base64,subprocess,sys,time; "
        f"child=subprocess.Popen([sys.executable,'-c',base64.b64decode('{encoded_child}').decode()]); "
        "print(child.pid,flush=True); time.sleep(30)"
    )
    parts = [sys.executable, "-c", parent_code]
    command = subprocess.list2cmdline(parts) if os.name == "nt" else shlex.join(parts)

    result = WindowsComputerUse().run_command(
        command, str(tmp_path), timeout_seconds=1, approved=True
    )

    assert result["status"] == "timed_out"
    assert result["timed_out"] is True
    assert result["output_streams_drained"] is True
    child_pid_text = result["stdout"].strip().splitlines()
    assert child_pid_text, result
    child_pid = int(child_pid_text[-1])

    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        try:
            child = psutil.Process(child_pid)
            if not child.is_running() or child.status() == psutil.STATUS_ZOMBIE:
                break
        except psutil.NoSuchProcess:
            break
        time.sleep(0.05)
    else:
        pytest.fail(f"command descendant {child_pid} survived the timeout")
