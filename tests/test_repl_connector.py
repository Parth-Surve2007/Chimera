from __future__ import annotations

import io
import json
import shutil
import subprocess
import sys

import pytest

from chimera.applications.connectors.repl_connector import (
    PythonNodeReplConnector,
    _NODE_BOOTSTRAP,
    _PYTHON_BOOTSTRAP,
)
from chimera.applications.dispatch import (
    APPLICATION_READ_PERMISSIONS,
    application_tool_catalog,
)
from chimera.builtin_capabilities import BUILTIN_CAPABILITIES
from chimera.capability_routing import _APPLICATION_HINTS
from chimera.applications.registry import ApplicationRegistry
from chimera.providers.tool_schemas import openai_tool


IMAGE_ID = "sha256:" + "b" * 64


class FakeStdin:
    def __init__(self, process):
        self.process = process
        self.closed = False

    def write(self, payload):
        request = json.loads(bytes(payload).decode("utf-8"))
        if request.get("op") == "close":
            self.process.returncode = 0
        elif self.process.on_request:
            self.process.on_request(request)
        return len(payload)

    def flush(self):
        return None

    def close(self):
        self.closed = True
        self.process.returncode = 0


class FakeProcess:
    def __init__(self, language):
        self.returncode = None
        self.stdout = io.BytesIO(
            (json.dumps({"ready": True, "language": language}) + "\n").encode("utf-8")
        )
        self.stderr = io.BytesIO()
        self.stdin = FakeStdin(self)
        self.on_request = None
        self.command = None

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        if self.returncode is None:
            self.returncode = 0
        return self.returncode

    def kill(self):
        self.returncode = -9


@pytest.fixture
def repl_env(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    other_workspace = tmp_path / "other"
    other_workspace.mkdir()
    docker = tmp_path / "docker"
    docker.write_text("test executable", encoding="utf-8")

    connector = PythonNodeReplConnector()
    connector._sandbox._find_executable = lambda: str(docker)
    connector._sandbox._endpoint_available = lambda: True
    connector._sandbox._require_engine = lambda: None
    connector._sandbox._inspect_image = lambda image_id: {
        "image_id": image_id,
        "os": "linux",
        "architecture": "amd64",
        "declared_volumes": [],
    }
    connector._sandbox._run_cli = lambda arguments, **kwargs: {
        "returncode": 0,
        "stdout": "removed\n",
        "stderr": "",
        "truncated": False,
        "timed_out": False,
    }
    connector._docker = lambda: (str(docker), "unix:///var/run/docker.sock")
    processes = []

    def fake_popen(command, **kwargs):
        language = "python" if command[command.index("--entrypoint") + 1] == "python" else "node"
        process = FakeProcess(language)
        process.command = list(command)
        processes.append(process)
        assert kwargs["shell"] is False
        assert kwargs["stdin"] is not None
        return process

    monkeypatch.setattr(
        "chimera.applications.connectors.repl_connector.subprocess.Popen",
        fake_popen,
    )
    return {
        "connector": connector,
        "workspace": workspace,
        "other_workspace": other_workspace,
        "processes": processes,
    }


def _context(connector, owner, workspace):
    return connector.execution_context(owner, workspace)


def _start(connector, workspace, *, owner="conversation-a", language="python"):
    with _context(connector, owner, workspace):
        return connector.execute_action(
            "start",
            {"language": language, "image_id": IMAGE_ID},
            approved=True,
        )


def test_manifest_exposes_governed_start_execute_status_and_stop(repl_env):
    connector = repl_env["connector"]
    connector.manifest.is_installed = True
    registry = ApplicationRegistry()
    registry.register(connector)
    catalog = {item["id"]: item for item in application_tool_catalog(registry)}

    assert "repl.read" in APPLICATION_READ_PERMISSIONS
    assert catalog["application.repl.status"]["permission"] == "repl.read"
    assert catalog["application.repl.status"]["requires_approval"] is False
    for action_id in ("start", "execute", "stop"):
        item = catalog[f"application.repl.{action_id}"]
        assert item["permission"] == "repl.execute"
        assert item["requires_approval"] is True
        assert item["risk_level"] == 3
    schema = openai_tool(catalog["application.repl.execute"])["function"]["parameters"]
    assert schema["required"] == ["repl_session_id", "code"]
    assert schema["properties"]["timeout_seconds"]["maximum"] == 30


def test_start_requires_approval_before_docker_or_process_creation(repl_env, monkeypatch):
    connector = repl_env["connector"]
    calls = []
    connector._sandbox._require_engine = lambda: calls.append("engine")

    with _context(connector, "conversation-a", repl_env["workspace"]):
        result = connector.execute_action(
            "start",
            {"language": "python", "image_id": IMAGE_ID},
            approved=False,
        )

    assert result["status"] == "awaiting_approval"
    assert result["workspace_mount"] == "read-only at /workspace"
    assert result["network"] == "disabled"
    assert calls == []
    assert repl_env["processes"] == []


@pytest.mark.parametrize("language", ["python", "node"])
def test_start_builds_locked_down_persistent_container(repl_env, language):
    connector = repl_env["connector"]
    result = _start(connector, repl_env["workspace"], language=language)

    assert result["status"] == "completed", result
    assert result["stateful"] is True
    assert result["language"] == language
    process = repl_env["processes"][-1]
    command = process.command

    assert "--pull=never" in command
    assert "--network=none" in command
    assert "--read-only" in command
    assert "--cap-drop=ALL" in command
    assert "--security-opt=no-new-privileges=true" in command
    assert command[command.index("--memory") + 1] == "1g"
    assert command[command.index("--memory-swap") + 1] == "1g"
    assert command[command.index("--cpus") + 1] == "2"
    assert command[command.index("--pids-limit") + 1] == "128"
    assert command[command.index("--user") + 1] == "65532:65532"
    assert command[command.index("--entrypoint") + 1] == language
    image_index = command.index(IMAGE_ID)
    assert command[image_index - 1] == language
    assert command[image_index + 1 : image_index + 2] == (["-u"] if language == "python" else ["-e"])
    assert "shell" not in command


def test_execute_cell_preserves_session_state_and_requires_per_cell_approval(repl_env):
    connector = repl_env["connector"]
    started = _start(connector, repl_env["workspace"])
    assert started["status"] == "completed"
    record = connector._sessions[started["repl_session_id"]]
    record.process.on_request = lambda request: record.responses.put_nowait({
        "id": request["id"],
        "ok": True,
        "stdout": "42\n",
        "stderr": "",
        "error": None,
    })

    arguments = {
        "repl_session_id": started["repl_session_id"],
        "code": "answer = 40 + 2\nanswer",
        "timeout_seconds": 5,
    }
    with _context(connector, "conversation-a", repl_env["workspace"]):
        pending = connector.execute_action("execute", arguments, approved=False)
        completed = connector.execute_action("execute", arguments, approved=True)
        status = connector.execute_action(
            "status", {"repl_session_id": started["repl_session_id"]}
        )

    assert pending["status"] == "awaiting_approval"
    assert pending["code"] == arguments["code"]
    assert completed["status"] == "completed"
    assert completed["stdout"] == "42\n"
    assert completed["session_persistent"] is True
    assert status["process_status"] == "running"


def test_repl_session_cannot_be_used_by_another_conversation_or_workspace(repl_env):
    connector = repl_env["connector"]
    started = _start(connector, repl_env["workspace"])
    repl_id = started["repl_session_id"]

    with _context(connector, "conversation-b", repl_env["workspace"]):
        unauthorized = connector.execute_action("status", {"repl_session_id": repl_id})

    with _context(connector, "conversation-a", repl_env["other_workspace"]):
        wrong_workspace = connector.execute_action("status", {"repl_session_id": repl_id})

    assert unauthorized["status"] == "failed"
    assert "unauthorized" in unauthorized["error"]
    assert wrong_workspace["status"] == "failed"
    assert "different workspace" in wrong_workspace["error"]


def test_stop_requires_approval_and_removes_container(repl_env):
    connector = repl_env["connector"]
    started = _start(connector, repl_env["workspace"])
    repl_id = started["repl_session_id"]

    with _context(connector, "conversation-a", repl_env["workspace"]):
        pending = connector.execute_action("stop", {"repl_session_id": repl_id})
        stopped = connector.execute_action(
            "stop", {"repl_session_id": repl_id}, approved=True
        )

    assert pending["status"] == "awaiting_approval"
    assert stopped["status"] == "completed"
    assert stopped["container_cleanup_confirmed"] is True
    assert repl_id not in connector._sessions


def test_code_and_timeout_bounds_are_checked_before_execution(repl_env):
    connector = repl_env["connector"]
    started = _start(connector, repl_env["workspace"])
    repl_id = started["repl_session_id"]

    with _context(connector, "conversation-a", repl_env["workspace"]):
        large = connector.execute_action(
            "execute",
            {"repl_session_id": repl_id, "code": "x" * 12_001, "timeout_seconds": 5},
            approved=True,
        )
        bad_timeout = connector.execute_action(
            "execute",
            {"repl_session_id": repl_id, "code": "1 + 1", "timeout_seconds": 31},
            approved=True,
        )

    assert large["status"] == "failed"
    assert "12000" in large["error"]
    assert bad_timeout["status"] == "failed"
    assert "timeout_seconds" in bad_timeout["error"]


def test_builtin_inventory_and_intent_router_include_repl():
    by_id = {item["capability_id"]: item for item in BUILTIN_CAPABILITIES}
    assert "development.repl" in by_id
    assert by_id["development.repl"]["actions"] == (
        "application.repl.start",
        "application.repl.execute",
        "application.repl.status",
        "application.repl.stop",
    )
    assert "python interpreter" in _APPLICATION_HINTS["repl"]
    assert "node repl" in _APPLICATION_HINTS["repl"]


def test_python_bootstrap_preserves_state_and_returns_last_expression():
    requests = [
        {"id": "first", "code": "value = 40 + 2\nprint('ready')\nvalue"},
        {"id": "second", "code": "value + 1"},
        {"op": "close"},
    ]
    completed = subprocess.run(
        [sys.executable, "-u", "-c", _PYTHON_BOOTSTRAP],
        input="".join(json.dumps(item) + "\n" for item in requests),
        text=True,
        capture_output=True,
        timeout=8,
        check=True,
    )
    messages = [json.loads(line) for line in completed.stdout.splitlines()]
    assert messages[0] == {"ready": True, "language": "python"}
    assert messages[1]["id"] == "first"
    assert messages[1]["stdout"] == "ready\n42\n"
    assert messages[1]["ok"] is True
    assert messages[2]["id"] == "second"
    assert messages[2]["stdout"] == "43\n"
    assert messages[2]["ok"] is True


def test_node_bootstrap_preserves_state_and_returns_last_expression():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is not installed on this test runner")
    requests = [
        {"id": "first", "code": "let value = 42; console.log('ready'); value"},
        {"id": "second", "code": "value + 1"},
        {"op": "close"},
    ]
    completed = subprocess.run(
        [node, "-e", _NODE_BOOTSTRAP],
        input="".join(json.dumps(item) + "\n" for item in requests),
        text=True,
        capture_output=True,
        timeout=8,
        check=True,
    )
    messages = [json.loads(line) for line in completed.stdout.splitlines()]
    assert messages[0] == {"ready": True, "language": "node"}
    assert messages[1]["id"] == "first"
    assert messages[1]["stdout"] == "ready\n42"
    assert messages[1]["ok"] is True
    assert messages[2]["id"] == "second"
    assert messages[2]["stdout"] == "43"
    assert messages[2]["ok"] is True


def test_read_only_status_does_not_trigger_container_cleanup_for_exited_client(repl_env):
    connector = repl_env["connector"]
    cleanup_calls = []
    connector._sandbox._run_cli = lambda arguments, **kwargs: (
        cleanup_calls.append(list(arguments)) or {
            "returncode": 0,
            "stdout": "removed\n",
            "stderr": "",
            "truncated": False,
            "timed_out": False,
        }
    )
    started = _start(connector, repl_env["workspace"])
    record = connector._sessions[started["repl_session_id"]]
    record.process.returncode = 1

    with _context(connector, "conversation-a", repl_env["workspace"]):
        result = connector.execute_action(
            "status", {"repl_session_id": started["repl_session_id"]}
        )

    assert result["status"] == "failed"
    assert "orphan cleanup" in result["error"]
    assert cleanup_calls == []
