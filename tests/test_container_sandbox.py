from __future__ import annotations

import io
import json

import pytest

from chimera.agent_runtime import AgentRuntime, AgentSessionStore
from chimera.applications.connectors.sandbox_connector import (
    ContainerSandboxConnector,
)
from chimera.applications.dispatch import (
    APPLICATION_READ_PERMISSIONS,
    application_tool_catalog,
)
from chimera.applications.registry import ApplicationRegistry, get_application_registry
from chimera.providers.tool_schemas import openai_tool


IMAGE_ID = "sha256:" + "a" * 64
IMAGE_LINE = (
    IMAGE_ID
    + "\tlinux\tamd64\t65532:65532\t[\"python\"]\t[\"-V\"]\tnull\n"
)


@pytest.fixture
def sandbox_env(tmp_path):
    executable = tmp_path / "docker"
    executable.write_text("fake Docker executable", encoding="utf-8")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    connector = ContainerSandboxConnector(executable=str(executable))
    # Unit tests use a simulated engine and must not depend on a real Docker socket or pipe.
    connector._endpoint_available = lambda: True
    return {
        "root": workspace,
        "connector": connector,
        "executable": executable,
        "tmp": tmp_path,
    }


def _fake_cli(calls, *, timeout_run=False):
    def fake(arguments, **kwargs):
        calls.append((list(arguments), dict(kwargs)))
        if arguments[0] == "info":
            return {
                "returncode": 0, "stdout": "linux\n", "stderr": "",
                "truncated": False, "timed_out": False,
            }
        if arguments[0] == "version":
            return {
                "returncode": 0, "stdout": "28.0.1\n", "stderr": "",
                "truncated": False, "timed_out": False,
            }
        if arguments[:2] == ["image", "ls"]:
            row = {
                "ID": IMAGE_ID,
                "Repository": "local/python",
                "Tag": "3.12",
                "CreatedAt": "2026-11-30 10:00:00 +0000 UTC",
                "Size": "150MB",
            }
            return {
                "returncode": 0, "stdout": json.dumps(row) + "\n", "stderr": "",
                "truncated": False, "timed_out": False,
            }
        if arguments[:2] == ["image", "inspect"]:
            return {
                "returncode": 0, "stdout": IMAGE_LINE, "stderr": "",
                "truncated": False, "timed_out": False,
            }
        if arguments[0] == "run":
            if timeout_run:
                return {
                    "returncode": 124, "stdout": "partial", "stderr": "",
                    "truncated": False, "timed_out": True,
                }
            return {
                "returncode": 0, "stdout": "Python 3.12.2\n", "stderr": "",
                "truncated": False, "timed_out": False,
            }
        if arguments[:2] == ["rm", "--force"]:
            return {
                "returncode": 0, "stdout": "removed\n", "stderr": "",
                "truncated": False, "timed_out": False,
            }
        return {
            "returncode": 2, "stdout": "", "stderr": f"unexpected: {arguments}",
            "truncated": False, "timed_out": False,
        }
    return fake


def _with_workspace(connector, root):
    return connector.execution_context("sandbox-test-session", root)


def test_manifest_and_catalog_expose_only_read_and_approved_run_actions(sandbox_env):
    connector = sandbox_env["connector"]
    connector.manifest.is_installed = True
    registry = ApplicationRegistry()
    registry.register(connector)
    catalog = {item["id"]: item for item in application_tool_catalog(registry)}

    assert "sandbox.read" in APPLICATION_READ_PERMISSIONS
    assert catalog["application.sandbox.list_images"]["permission"] == "sandbox.read"
    assert catalog["application.sandbox.inspect_image"]["requires_approval"] is False
    assert catalog["application.sandbox.run"]["permission"] == "sandbox.execute"
    assert catalog["application.sandbox.run"]["requires_approval"] is True
    assert catalog["application.sandbox.run"]["risk_level"] == 3
    assert "application.sandbox.pull_image" not in catalog
    assert "application.sandbox.build_image" not in catalog

    provider_tool = openai_tool(catalog["application.sandbox.run"])
    parameters = provider_tool["function"]["parameters"]
    assert parameters["required"] == ["image_id", "argv"]
    assert parameters["properties"]["argv"] == {
        "type": "array",
        "items": {"type": "string"},
        "minItems": 1,
        "maxItems": 32,
    }
    assert parameters["properties"]["timeout_seconds"]["default"] == 120


def test_discovery_is_passive_and_does_not_probe_local_engine(sandbox_env, monkeypatch):
    connector = sandbox_env["connector"]
    calls = []
    monkeypatch.setattr(connector, "_endpoint_available", lambda: True)
    monkeypatch.setattr(
        connector, "_run_cli",
        lambda *args, **kwargs: calls.append((args, kwargs)),
    )

    manifest = connector.discover()

    assert manifest.is_installed is True
    assert manifest.is_running is False
    assert manifest.metadata["engine_status"] == "not_probed"
    assert manifest.metadata["endpoint_kind"] in {"local_unix_socket", "local_named_pipe"}
    assert "verified when a sandbox action" in manifest.metadata["availability_reason"]
    assert calls == []


def test_discovery_reports_missing_docker_without_claiming_running(tmp_path, monkeypatch):
    connector = ContainerSandboxConnector(executable=str(tmp_path / "missing-docker"))
    manifest = connector.discover()

    assert manifest.is_installed is False
    assert manifest.is_running is False
    assert "not installed" in manifest.metadata["availability_reason"]


def test_discovery_skips_cli_when_local_endpoint_is_missing(sandbox_env, monkeypatch):
    connector = sandbox_env["connector"]
    calls = []
    monkeypatch.setattr(connector, "_endpoint_available", lambda: False)
    monkeypatch.setattr(
        connector,
        "_run_cli",
        lambda *args, **kwargs: calls.append((args, kwargs)),
    )

    manifest = connector.discover()

    assert manifest.is_installed is True
    assert manifest.is_running is False
    assert "endpoint is unavailable" in manifest.metadata["availability_reason"]
    assert calls == []


def test_explicit_action_refuses_non_linux_engine(sandbox_env, monkeypatch):
    connector = sandbox_env["connector"]

    def fake(arguments, **kwargs):
        return {
            "returncode": 0,
            "stdout": "windows\n",
            "stderr": "",
            "truncated": False,
            "timed_out": False,
        }

    monkeypatch.setattr(connector, "_endpoint_available", lambda: True)
    monkeypatch.setattr(connector, "_run_cli", fake)
    with pytest.raises(RuntimeError, match="Linux-container mode"):
        connector._require_engine()
    assert connector.manifest.is_running is False
    assert connector.manifest.metadata["engine_status"] == "unsupported"


def test_list_images_returns_only_local_immutable_image_ids(sandbox_env, monkeypatch):
    connector = sandbox_env["connector"]
    calls = []
    monkeypatch.setattr(connector, "_run_cli", _fake_cli(calls))

    with _with_workspace(connector, sandbox_env["root"]):
        result = connector.execute_action("list_images", {})

    assert result["status"] == "completed"
    assert result["source"] == "local_docker_engine_only"
    assert result["image_downloads"] is False
    assert result["images"] == [{
        "image_id": IMAGE_ID,
        "repository": "local/python",
        "tag": "3.12",
        "created": "2026-11-30 10:00:00 +0000 UTC",
        "size": "150MB",
    }]
    assert all("pull" not in call[0] for call in calls)


def test_inspect_image_requires_full_local_sha256_id(sandbox_env, monkeypatch):
    connector = sandbox_env["connector"]
    calls = []
    monkeypatch.setattr(connector, "_run_cli", _fake_cli(calls))

    with _with_workspace(connector, sandbox_env["root"]):
        invalid = connector.execute_action("inspect_image", {"image_id": "python:latest"})
        valid = connector.execute_action("inspect_image", {"image_id": IMAGE_ID})

    assert invalid["status"] == "failed"
    assert "full sha256" in invalid["error"]
    assert valid["status"] == "completed"
    assert valid["image_id"] == IMAGE_ID
    assert valid["os"] == "linux"
    assert valid["architecture"] == "amd64"


def test_inspect_fails_closed_when_image_metadata_is_truncated(sandbox_env, monkeypatch):
    connector = sandbox_env["connector"]

    def fake(arguments, **kwargs):
        if arguments[0] == "info":
            return {
                "returncode": 0, "stdout": "linux\n", "stderr": "",
                "truncated": False, "timed_out": False,
            }
        if arguments[:2] == ["image", "inspect"]:
            return {
                "returncode": 0, "stdout": IMAGE_LINE, "stderr": "",
                "truncated": True, "timed_out": False,
            }
        raise AssertionError(arguments)

    monkeypatch.setattr(connector, "_run_cli", fake)
    with _with_workspace(connector, sandbox_env["root"]):
        result = connector.execute_action("inspect_image", {"image_id": IMAGE_ID})

    assert result["status"] == "failed"
    assert "inspection was incomplete" in result["error"]


def test_inspect_refuses_images_with_implicit_writable_volumes(sandbox_env, monkeypatch):
    connector = sandbox_env["connector"]

    def fake(arguments, **kwargs):
        if arguments[0] == "info":
            return {
                "returncode": 0, "stdout": "linux\n", "stderr": "",
                "truncated": False, "timed_out": False,
            }
        if arguments[:2] == ["image", "inspect"]:
            volume_line = (
                IMAGE_ID
                + '\tlinux\tamd64\t\t[]\t[]\t{"/var/lib/data": {}}\n'
            )
            return {
                "returncode": 0, "stdout": volume_line, "stderr": "",
                "truncated": False, "timed_out": False,
            }
        raise AssertionError(arguments)

    monkeypatch.setattr(connector, "_run_cli", fake)
    with _with_workspace(connector, sandbox_env["root"]):
        result = connector.execute_action("inspect_image", {"image_id": IMAGE_ID})

    assert result["status"] == "failed"
    assert "writable anonymous mounts" in result["error"]


def test_run_requires_explicit_approval_before_container_creation(sandbox_env, monkeypatch):
    connector = sandbox_env["connector"]
    calls = []
    monkeypatch.setattr(connector, "_run_cli", _fake_cli(calls))
    arguments = {
        "image_id": IMAGE_ID,
        "argv": ["python", "-m", "pytest", "-q"],
        "timeout_seconds": 60,
    }

    with _with_workspace(connector, sandbox_env["root"]):
        pending = connector.execute_action("run", arguments, approved=False)

    assert pending["status"] == "awaiting_approval"
    assert pending["permission"] == "sandbox.execute"
    assert pending["workspace_mount"] == "read-only at /workspace"
    assert pending["network"] == "disabled"
    assert pending["image_downloads"] is False
    assert not any(call[0][0] == "run" for call in calls)


def test_run_uses_locked_down_container_flags_and_explicit_argv(sandbox_env, monkeypatch):
    connector = sandbox_env["connector"]
    calls = []
    monkeypatch.setattr(connector, "_run_cli", _fake_cli(calls))
    arguments = {
        "image_id": IMAGE_ID,
        "argv": ["python", "-m", "pytest", "-q"],
        "timeout_seconds": 60,
    }

    with _with_workspace(connector, sandbox_env["root"]):
        result = connector.execute_action("run", arguments, approved=True)

    assert result["status"] == "completed", result
    assert result["verified"] is True
    assert result["stdout"] == "Python 3.12.2\n"
    run_args = next(call[0] for call in calls if call[0][0] == "run")

    assert "--pull=never" in run_args
    assert "--network=none" in run_args
    assert "--read-only" in run_args
    assert "--no-healthcheck" in run_args
    assert "--log-driver=local" in run_args
    log_options = [
        run_args[index + 1]
        for index, item in enumerate(run_args[:-1])
        if item == "--log-opt"
    ]
    assert log_options == ["max-size=1m", "max-file=1"]
    assert "--cap-drop=ALL" in run_args
    assert "--security-opt=no-new-privileges=true" in run_args
    assert run_args[run_args.index("--pids-limit") + 1] == "128"
    assert run_args[run_args.index("--memory") + 1] == "1g"
    assert run_args[run_args.index("--memory-swap") + 1] == "1g"
    assert run_args[run_args.index("--shm-size") + 1] == "16m"
    assert run_args[run_args.index("--cpus") + 1] == "2"
    assert run_args[run_args.index("--user") + 1] == "65532:65532"
    assert run_args[run_args.index("--entrypoint") + 1] == "python"
    assert run_args[run_args.index("--workdir") + 1] == "/workspace"
    assert run_args[run_args.index("--mount") + 1].endswith(
        ",target=/workspace,readonly"
    )
    assert run_args[-4:] == [IMAGE_ID, "-m", "pytest", "-q"]
    assert not any(item in {"--privileged", "--device", "-p", "--publish"} for item in run_args)


@pytest.mark.parametrize(
    "argv",
    [
        "python -m pytest",
        [],
        ["python", ""],
        ["python", "\x00bad"],
        ["python", "x" * 1025],
        ["python"] * 33,
    ],
)
def test_run_rejects_invalid_argv(sandbox_env, monkeypatch, argv):
    connector = sandbox_env["connector"]
    calls = []
    monkeypatch.setattr(connector, "_run_cli", _fake_cli(calls))

    with _with_workspace(connector, sandbox_env["root"]):
        result = connector.execute_action(
            "run",
            {"image_id": IMAGE_ID, "argv": argv, "timeout_seconds": 10},
            approved=True,
        )

    assert result["status"] == "failed"
    assert "argv" in result["error"] or "argument" in result["error"]


@pytest.mark.parametrize("timeout", [0, 301, True, "30"])
def test_run_rejects_out_of_range_timeout(sandbox_env, monkeypatch, timeout):
    connector = sandbox_env["connector"]
    calls = []
    monkeypatch.setattr(connector, "_run_cli", _fake_cli(calls))

    with _with_workspace(connector, sandbox_env["root"]):
        result = connector.execute_action(
            "run",
            {"image_id": IMAGE_ID, "argv": ["python", "--version"], "timeout_seconds": timeout},
            approved=True,
        )

    assert result["status"] == "failed"
    assert "timeout_seconds" in result["error"]


def test_run_timeout_removes_the_named_container(sandbox_env, monkeypatch):
    connector = sandbox_env["connector"]
    calls = []
    monkeypatch.setattr(connector, "_run_cli", _fake_cli(calls, timeout_run=True))

    with _with_workspace(connector, sandbox_env["root"]):
        result = connector.execute_action(
            "run",
            {"image_id": IMAGE_ID, "argv": ["python", "long_task.py"], "timeout_seconds": 1},
            approved=True,
        )

    assert result["status"] == "timed_out"
    assert result["container_cleanup_confirmed"] is True
    cleanup = next(call[0] for call in calls if call[0][:2] == ["rm", "--force"])
    assert cleanup[2].startswith("chimera-sandbox-")


def test_workspace_context_is_required_and_rejects_comma_paths(sandbox_env):
    connector = sandbox_env["connector"]

    without_context = connector.execute_action(
        "run",
        {"image_id": IMAGE_ID, "argv": ["python"], "timeout_seconds": 10},
        approved=True,
    )
    assert without_context["status"] == "failed"
    assert "workspace-scoped" in without_context["error"]

    comma_workspace = sandbox_env["tmp"] / "folder,with-comma"
    comma_workspace.mkdir()
    with pytest.raises(ValueError, match="commas"):
        with connector.execution_context("test", comma_workspace):
            pass


def test_run_does_not_execute_host_shell_and_uses_explicit_local_endpoint(sandbox_env, monkeypatch):
    connector = sandbox_env["connector"]
    captured = {}

    class FakeProcess:
        def __init__(self, command, **kwargs):
            captured["command"] = command
            captured["kwargs"] = kwargs
            self.stdout = io.BytesIO(b"safe output")
            self.stderr = io.BytesIO(b"")
        def wait(self, timeout=None):
            return 0
        def kill(self):
            raise AssertionError("successful fake process should not be killed")

    monkeypatch.setattr(
        "chimera.applications.connectors.sandbox_connector.subprocess.Popen",
        FakeProcess,
    )
    result = connector._run_cli(["version", "--format", "{{.Client.Version}}"])

    assert result["returncode"] == 0
    assert captured["kwargs"]["shell"] is False
    assert captured["kwargs"]["stdin"] is not None
    assert "--host" in captured["command"]
    assert captured["command"][captured["command"].index("--host") + 1] == connector._endpoint
    assert "DOCKER_CONTEXT" not in captured["kwargs"]["env"]
    assert captured["kwargs"]["env"]["DOCKER_HOST"] == connector._endpoint


def test_docker_cli_output_capture_is_bounded(monkeypatch, sandbox_env):
    connector = sandbox_env["connector"]
    captured = {}

    class NoisyProcess:
        def __init__(self, command, **kwargs):
            captured["kwargs"] = kwargs
            self.stdout = io.BytesIO(b"x" * 4096)
            self.stderr = io.BytesIO(b"y" * 4096)
        def wait(self, timeout=None):
            return 0
        def kill(self):
            raise AssertionError("successful fake process should not be killed")

    monkeypatch.setattr(
        "chimera.applications.connectors.sandbox_connector.subprocess.Popen",
        NoisyProcess,
    )
    result = connector._run_cli(["version"], max_capture=128)

    assert result["returncode"] == 0
    assert result["truncated"] is True
    assert len(result["stdout"]) == 128
    assert len(result["stderr"]) == 128
    assert captured["kwargs"]["shell"] is False


class SandboxProvider:
    def __init__(self):
        self.calls = 0
        self.catalog = None
    def decide(self, messages, catalog, session=None, cancel_event=None):
        self.calls += 1
        if self.calls == 1:
            self.catalog = catalog
            return {
                "type": "tool_call",
                "tool": "application.sandbox.run",
                "invocation_id": "sandbox-run-1",
                "arguments": {
                    "image_id": IMAGE_ID,
                    "argv": ["python", "-m", "pytest", "-q"],
                    "timeout_seconds": 60,
                },
            }
        return {"type": "message", "content": "The isolated test command completed."}


def test_agent_runtime_pauses_for_sandbox_approval_then_executes(tmp_path, monkeypatch, sandbox_env):
    connector = sandbox_env["connector"]
    calls = []
    monkeypatch.setattr(connector, "_run_cli", _fake_cli(calls))

    registry = get_application_registry()
    monkeypatch.setitem(registry._connectors, "sandbox", connector)

    provider = SandboxProvider()
    runtime = AgentRuntime(AgentSessionStore(tmp_path / "agent.db"), provider)
    session_id = runtime.create_session(workspace=sandbox_env["root"], mode="build")

    pending = runtime.send(session_id, "Run the tests inside the local container sandbox.")
    assert pending["status"] == "awaiting_approval"
    assert provider.catalog is not None
    assert any(
        item["id"] == "application.sandbox.run"
        for item in provider.catalog["tools"]
    )
    assert not any(call[0][0] == "run" for call in calls)

    completed = runtime.approve_pending(session_id, approve=True)

    assert completed["status"] == "completed"
    assert "isolated test command completed" in completed["message"].content
    assert any(call[0][0] == "run" for call in calls)
    events = runtime.store.events(session_id)
    assert any(event.event_type == "tool.permission.required" for event in events)
    assert any(event.event_type == "tool.permission.granted" for event in events)
    assert any(event.event_type == "tool.completed" for event in events)


def test_plan_mode_blocks_sandbox_execution_before_engine_access(tmp_path, monkeypatch, sandbox_env):
    connector = sandbox_env["connector"]
    calls = []
    monkeypatch.setattr(connector, "_run_cli", _fake_cli(calls))
    registry = get_application_registry()
    monkeypatch.setitem(registry._connectors, "sandbox", connector)

    runtime = AgentRuntime(AgentSessionStore(tmp_path / "plan.db"), object())
    session_id = runtime.create_session(workspace=sandbox_env["root"], mode="plan")

    result = runtime.execute_workflow_tool(
        session_id,
        "application.sandbox.run",
        {"image_id": IMAGE_ID, "argv": ["python", "--version"], "timeout_seconds": 10},
        plan_id="sandbox-plan-1",
        invocation_id="sandbox-call-1",
    )

    assert result["status"] == "blocked"
    assert "Plan Mode is read-only" in result["error"]
    assert not any(call[0][0] == "run" for call in calls)
