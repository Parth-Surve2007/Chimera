"""Local Docker-backed command sandbox for the selected Chimera workspace.

The connector uses only an explicitly local Docker endpoint and image IDs
already present on that daemon. It never pulls images, enables networking,
mounts host secrets or exposes the container runtime socket to the container.
"""
from __future__ import annotations

import contextvars
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from ..base import BaseApplicationConnector
from ..manifest import (
    ActionRiskLevel,
    ApplicationAction,
    ApplicationManifest,
    IntegrationSurface,
)

_IMAGE_ID = re.compile(r"^sha256:[0-9a-f]{64}$")
_MAX_ARGUMENTS = 32
_MAX_ARGUMENT_CHARS = 1024
_MAX_TOTAL_ARGUMENT_CHARS = 8192
_MAX_RETURN_CHARS = 32_000
_MAX_IMAGES = 100
_RUN_TIMEOUT_MAX = 300
_MEMORY_LIMIT = "1g"
_CPU_LIMIT = "2"
_PIDS_LIMIT = "128"
_TMPFS_LIMIT = "128m"
_SHM_LIMIT = "16m"


class ContainerSandboxConnector(BaseApplicationConnector):
    """Run explicit argv in pre-existing local Linux images, inside a locked-down container."""

    def __init__(self, executable: str | None = None):
        self._configured_executable = executable
        self._workspace: contextvars.ContextVar[Path | None] = contextvars.ContextVar(
            "chimera_sandbox_workspace", default=None
        )
        self._endpoint = self._local_endpoint()
        manifest = ApplicationManifest(
            application_id="sandbox",
            display_name="Container Sandbox",
            vendor="Docker",
            connector_version="1.0.0",
            supported_surfaces=[IntegrationSurface.CLI, IntegrationSurface.LOCAL_SERVICE],
            actions=[
                ApplicationAction(
                    action_id="list_images",
                    display_name="List Local Sandbox Images",
                    description=(
                        "List locally available Docker images by immutable image ID. "
                        "Reads the local Linux container daemon only; does not contact a registry."
                    ),
                    risk_level=ActionRiskLevel.LEVEL_0_OBSERVE,
                    permission="sandbox.read",
                    arguments_schema={},
                ),
                ApplicationAction(
                    action_id="inspect_image",
                    display_name="Inspect Local Sandbox Image",
                    description=(
                        "Inspect a locally installed Linux image by its full sha256 image ID. "
                        "No tag lookup, registry request or image download is performed."
                    ),
                    risk_level=ActionRiskLevel.LEVEL_0_OBSERVE,
                    permission="sandbox.read",
                    arguments_schema={"image_id": "string"},
                ),
                ApplicationAction(
                    action_id="run",
                    display_name="Run in Container Sandbox",
                    description=(
                        "Run a bounded argv (not a shell command string) inside an already-installed "
                        "local Linux image. The selected workspace is mounted read-only at /workspace; "
                        "networking is disabled; the root filesystem is read-only; the process runs "
                        "as an unprivileged UID with dropped capabilities, no-new-privileges, memory, "
                        "CPU and PID limits, and a bounded temporary filesystem. Requires operator approval."
                    ),
                    risk_level=ActionRiskLevel.LEVEL_3_PROTECTED,
                    permission="sandbox.execute",
                    arguments_schema={
                        "image_id": "string",
                        "argv": {
                            "type": "array",
                            "items": {"type": "string"},
                            "minItems": 1,
                            "maxItems": _MAX_ARGUMENTS,
                        },
                        "timeout_seconds": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": _RUN_TIMEOUT_MAX,
                            "optional": True,
                            "default": 120,
                        },
                    },
                    expected_side_effects=[
                        "Executes the explicitly listed program inside a local container",
                        "May consume bounded host CPU and memory while the container runs",
                    ],
                    reversibility="reversible",
                    requires_approval=True,
                ),
            ],
            known_limitations=[
                "Requires Docker Engine with Linux containers already installed and running locally.",
                "Images must already exist locally and are selected by full immutable sha256 image ID.",
                "The connector never pulls, builds, tags, pushes or deletes images.",
                "The workspace is read-only; only the container's bounded temporary filesystem is writable.",
                "Networking, host devices, ports, runtime sockets, host home directories and extra mounts are not exposed.",
                "The container boundary is provided by the installed Docker Engine and host kernel; it is not a substitute for a dedicated VM against kernel vulnerabilities.",
            ],
            preconditions=[
                "Docker CLI must be installed",
                "Local Docker Engine must be running in Linux-container mode",
                "A valid workspace must be selected",
                "The requested image must already be present locally",
            ],
        )
        super().__init__(manifest)

    @staticmethod
    def _local_endpoint() -> str:
        """Choose a fixed local engine endpoint; never consume DOCKER_HOST or a remote context."""
        if os.name == "nt":
            return "npipe:////./pipe/docker_engine"
        candidates = [
            Path(os.environ["XDG_RUNTIME_DIR"]) / "docker.sock"
            if os.environ.get("XDG_RUNTIME_DIR") else None,
            Path.home() / ".docker" / "run" / "docker.sock",
            Path("/var/run/docker.sock"),
        ]
        for candidate in candidates:
            if candidate is not None and candidate.exists():
                return f"unix://{candidate}"
        # Keep discovery deterministic; Docker will return a useful daemon error
        # if the conventional local socket is not present.
        return "unix:///var/run/docker.sock"

    def _find_executable(self) -> str | None:
        candidate = self._configured_executable or shutil.which("docker")
        if not candidate:
            return None
        path = Path(candidate).expanduser()
        if path.is_file():
            return str(path.resolve())
        return None

    @staticmethod
    def _bounded_text(buffer: bytearray) -> str:
        return bytes(buffer).decode("utf-8", errors="replace")

    def _run_cli(
        self,
        arguments: list[str],
        *,
        timeout: int = 10,
        max_capture: int = _MAX_RETURN_CHARS,
    ) -> dict[str, Any]:
        """Execute Docker with fixed local endpoint, clean config, no shell and bounded pipes."""
        executable = self._find_executable()
        if not executable:
            return {
                "returncode": 127,
                "stdout": "",
                "stderr": "Docker CLI is not installed",
                "truncated": False,
                "timed_out": False,
            }
        if not isinstance(arguments, list) or any(
            not isinstance(item, str) or "\x00" in item for item in arguments
        ):
            return {
                "returncode": 2,
                "stdout": "",
                "stderr": "invalid Docker argument vector",
                "truncated": False,
                "timed_out": False,
            }

        # An empty per-call CLI config avoids loading user-selected remote
        # contexts, registry credential helpers or arbitrary CLI plugins.
        try:
            with tempfile.TemporaryDirectory(prefix="chimera-docker-config-") as config_dir:
                command = [
                    executable,
                    "--config", config_dir,
                    "--host", self._endpoint,
                    *arguments,
                ]
                env = {
                    "PATH": os.environ.get("PATH", ""),
                    "DOCKER_CONFIG": config_dir,
                    "DOCKER_HOST": self._endpoint,
                    "DOCKER_CLI_HINTS": "false",
                }
                if os.name == "nt":
                    for key in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP"):
                        if os.environ.get(key):
                            env[key] = os.environ[key]
                creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
                process = subprocess.Popen(
                    command,
                    cwd=str(Path.home()),
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    shell=False,
                    creationflags=creationflags,
                )
                stdout_buffer = bytearray()
                stderr_buffer = bytearray()
                truncated = {"stdout": False, "stderr": False}

                def drain(stream, buffer: bytearray, key: str) -> None:
                    while True:
                        chunk = stream.read(8192)
                        if not chunk:
                            return
                        remaining = max_capture - len(buffer)
                        if remaining > 0:
                            buffer.extend(chunk[:remaining])
                        if len(chunk) > max(0, remaining):
                            truncated[key] = True

                readers = [
                    threading.Thread(
                        target=drain,
                        args=(process.stdout, stdout_buffer, "stdout"),
                        daemon=True,
                    ),
                    threading.Thread(
                        target=drain,
                        args=(process.stderr, stderr_buffer, "stderr"),
                        daemon=True,
                    ),
                ]
                for reader in readers:
                    reader.start()
                timed_out = False
                try:
                    returncode = process.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    timed_out = True
                    process.kill()
                    process.wait()
                    returncode = 124
                    marker = b"\n[Chimera: Docker CLI timed out]"
                    if len(stderr_buffer) < max_capture:
                        stderr_buffer.extend(marker[: max_capture - len(stderr_buffer)])
                finally:
                    for reader in readers:
                        reader.join(timeout=2)

                return {
                    "returncode": returncode,
                    "stdout": self._bounded_text(stdout_buffer),
                    "stderr": self._bounded_text(stderr_buffer),
                    "truncated": truncated["stdout"] or truncated["stderr"],
                    "timed_out": timed_out,
                }
        except OSError as exc:
            return {
                "returncode": 127,
                "stdout": "",
                "stderr": f"Docker CLI could not start: {exc}",
                "truncated": False,
                "timed_out": False,
            }

    def _endpoint_available(self) -> bool:
        """Check the fixed local transport without spawning the Docker CLI."""
        try:
            if os.name == "nt":
                return os.path.exists(r"\\.\pipe\docker_engine")
            socket_path = self._endpoint.removeprefix("unix://")
            return Path(socket_path).is_absolute() and Path(socket_path).exists()
        except (OSError, ValueError):
            return False

    def discover(self) -> ApplicationManifest:
        """Discover the CLI without starting a daemon probe during tool catalog construction."""
        executable = self._find_executable()
        self.manifest.is_installed = executable is not None
        self.manifest.installation_path = str(Path(executable).parent) if executable else None
        self.manifest.metadata["executable"] = executable
        self.manifest.metadata["endpoint_kind"] = (
            "local_named_pipe" if os.name == "nt" else "local_unix_socket"
        )
        self.manifest.is_running = False
        if not executable:
            self.manifest.metadata["engine_status"] = "unavailable"
            self.manifest.metadata["availability_reason"] = "Docker CLI is not installed"
            return self.manifest
        if not self._endpoint_available():
            self.manifest.metadata["engine_status"] = "unavailable"
            self.manifest.metadata["availability_reason"] = (
                "Fixed local Docker Engine endpoint is unavailable"
            )
            return self.manifest

        # Catalog construction is passive and may happen during unrelated
        # connector workflows. Verify the daemon only when a sandbox action
        # is explicitly requested, not on every chat turn.
        self.manifest.metadata["engine_status"] = "not_probed"
        self.manifest.metadata["availability_reason"] = (
            "Local Docker Engine is verified when a sandbox action is requested"
        )
        return self.manifest

    @contextmanager
    def execution_context(self, session_id: str, workspace: Path | None) -> Iterator[None]:
        if workspace is None:
            raise ValueError("container sandbox requires a selected workspace")
        root = Path(workspace).expanduser().resolve()
        if not root.is_dir():
            raise ValueError("selected workspace is not an existing directory")
        if "," in root.as_posix():
            raise ValueError("workspace paths containing commas cannot be mounted by this sandbox")
        token = self._workspace.set(root)
        try:
            yield
        finally:
            self._workspace.reset(token)

    def _workspace_root(self) -> Path:
        root = self._workspace.get()
        if root is None:
            raise PermissionError("sandbox actions require an active workspace-scoped execution context")
        if not root.is_dir():
            raise ValueError("selected workspace is no longer available")
        return root

    def _require_engine(self) -> None:
        if not self._endpoint_available():
            self.manifest.is_running = False
            self.manifest.metadata["engine_status"] = "unavailable"
            self.manifest.metadata["availability_reason"] = (
                "Fixed local Docker Engine endpoint is unavailable"
            )
            raise RuntimeError(self.manifest.metadata["availability_reason"])
        result = self._run_cli(["info", "--format", "{{.OSType}}"], timeout=8, max_capture=1024)
        if result["returncode"] != 0 or result["timed_out"]:
            detail = result["stderr"].strip()[:700] or "local Docker Engine is unavailable"
            self.manifest.is_running = False
            self.manifest.metadata["engine_status"] = "unavailable"
            self.manifest.metadata["availability_reason"] = detail
            raise RuntimeError(detail)
        if result["stdout"].strip().casefold() != "linux":
            self.manifest.is_running = False
            self.manifest.metadata["engine_status"] = "unsupported"
            self.manifest.metadata["availability_reason"] = (
                "Docker Engine must be running in Linux-container mode"
            )
            raise RuntimeError(self.manifest.metadata["availability_reason"])
        self.manifest.is_running = True
        self.manifest.metadata["engine_status"] = "running"
        self.manifest.metadata.pop("availability_reason", None)

    def _inspect_image(self, image_id: Any) -> dict[str, Any]:
        if not isinstance(image_id, str) or not _IMAGE_ID.fullmatch(image_id):
            raise ValueError("image_id must be a full sha256 image ID returned by list_images")
        self._require_engine()
        fmt = "{{.Id}}\t{{.Os}}\t{{.Architecture}}\t{{.Config.User}}\t{{json .Config.Entrypoint}}\t{{json .Config.Cmd}}\t{{json .Config.Volumes}}"
        result = self._run_cli(
            ["image", "inspect", "--format", fmt, image_id],
            timeout=10,
            max_capture=4000,
        )
        if result["returncode"] != 0:
            detail = result["stderr"].strip()[:800] or "image is not available locally"
            raise ValueError(detail)
        if result.get("truncated") or result.get("timed_out"):
            raise RuntimeError("Docker image inspection was incomplete; refusing to run this image")
        fields = result["stdout"].rstrip("\r\n").split("\t", 6)
        if len(fields) != 7:
            raise RuntimeError("Docker returned an invalid image inspection record")
        returned_id, image_os, architecture, user, entrypoint_raw, command_raw, volumes_raw = fields
        if returned_id != image_id or image_os.casefold() != "linux":
            raise ValueError("image ID does not identify a local Linux image")
        try:
            entrypoint = json.loads(entrypoint_raw)
            default_command = json.loads(command_raw)
            declared_volumes = json.loads(volumes_raw)
        except json.JSONDecodeError as exc:
            raise RuntimeError("Docker returned invalid image metadata") from exc
        if declared_volumes:
            volume_paths = sorted(str(path) for path in declared_volumes)[:12]
            raise ValueError(
                "images declaring Docker VOLUME paths are refused because they add writable anonymous mounts: "
                + ", ".join(volume_paths)
            )
        return {
            "image_id": returned_id,
            "os": image_os,
            "architecture": architecture,
            "configured_user": user or None,
            "entrypoint": entrypoint if isinstance(entrypoint, list) else [],
            "default_command": default_command if isinstance(default_command, list) else [],
        }

    def _list_images(self) -> dict[str, Any]:
        self._require_engine()
        result = self._run_cli(
            ["image", "ls", "--no-trunc", "--format", "{{json .}}"],
            timeout=15,
            max_capture=128_000,
        )
        if result["returncode"] != 0:
            detail = result["stderr"].strip()[:800] or "could not list local images"
            raise RuntimeError(detail)
        images = []
        for line in result["stdout"].splitlines():
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            image_id = str(record.get("ID") or "")
            if not _IMAGE_ID.fullmatch(image_id):
                continue
            images.append({
                "image_id": image_id,
                "repository": str(record.get("Repository") or "")[:180],
                "tag": str(record.get("Tag") or "")[:100],
                "created": str(record.get("CreatedAt") or "")[:80],
                "size": str(record.get("Size") or "")[:40],
            })
            if len(images) >= _MAX_IMAGES:
                break
        return {
            "status": "completed",
            "images": images,
            "count": len(images),
            "truncated": result["truncated"] or len(images) >= _MAX_IMAGES,
            "source": "local_docker_engine_only",
            "image_downloads": False,
        }

    @staticmethod
    def _validate_argv(raw_argv: Any) -> list[str]:
        if not isinstance(raw_argv, list) or not 1 <= len(raw_argv) <= _MAX_ARGUMENTS:
            raise ValueError(f"argv must contain between 1 and {_MAX_ARGUMENTS} explicit arguments")
        total = 0
        values: list[str] = []
        for item in raw_argv:
            if not isinstance(item, str) or not item or len(item) > _MAX_ARGUMENT_CHARS or "\x00" in item:
                raise ValueError(
                    f"each argv entry must be non-empty, non-NUL text of at most {_MAX_ARGUMENT_CHARS} characters"
                )
            total += len(item)
            values.append(item)
        if total > _MAX_TOTAL_ARGUMENT_CHARS:
            raise ValueError(f"combined argv length cannot exceed {_MAX_TOTAL_ARGUMENT_CHARS} characters")
        return values

    def _run_sandbox(self, image_id: Any, raw_argv: Any, timeout_seconds: Any, approved: bool) -> dict[str, Any]:
        root = self._workspace_root()
        argv = self._validate_argv(raw_argv)
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= _RUN_TIMEOUT_MAX:
            raise ValueError(f"timeout_seconds must be an integer between 1 and {_RUN_TIMEOUT_MAX}")
        image = self._inspect_image(image_id)

        approval_summary = {
            "permission": "sandbox.execute",
            "image_id": image_id,
            "argv": argv,
            "timeout_seconds": timeout_seconds,
            "workspace": str(root),
            "workspace_mount": "read-only at /workspace",
            "network": "disabled",
            "memory_limit": _MEMORY_LIMIT,
            "memory_swap_limit": _MEMORY_LIMIT,
            "shared_memory_limit": _SHM_LIMIT,
            "log_storage_limit": "1m",
            "cpu_limit": _CPU_LIMIT,
            "pids_limit": _PIDS_LIMIT,
            "root_filesystem": "read-only",
            "container_user": "65532:65532",
            "image_downloads": False,
        }
        if not approved:
            return {"status": "awaiting_approval", **approval_summary}

        container_name = f"chimera-sandbox-{uuid.uuid4().hex[:20]}"
        mount = f"type=bind,source={root.as_posix()},target=/workspace,readonly"
        command = [
            "run",
            "--pull=never",
            "--rm",
            "--init",
            "--no-healthcheck",
            "--log-driver=local",
            "--log-opt", "max-size=1m",
            "--log-opt", "max-file=1",
            "--name", container_name,
            "--network=none",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges=true",
            "--pids-limit", _PIDS_LIMIT,
            "--memory", _MEMORY_LIMIT,
            "--memory-swap", _MEMORY_LIMIT,
            "--shm-size", _SHM_LIMIT,
            "--cpus", _CPU_LIMIT,
            "--user", "65532:65532",
            "--workdir", "/workspace",
            "--tmpfs", f"/tmp:rw,noexec,nosuid,nodev,size={_TMPFS_LIMIT}",
            "--mount", mount,
            "--env", "HOME=/tmp",
            "--env", "TMPDIR=/tmp",
            "--entrypoint", argv[0],
            image_id,
            *argv[1:],
        ]
        result = self._run_cli(command, timeout=timeout_seconds, max_capture=_MAX_RETURN_CHARS)
        if result["timed_out"]:
            cleanup = self._run_cli(["rm", "--force", container_name], timeout=10, max_capture=2048)
            return {
                "status": "timed_out",
                **approval_summary,
                "stdout": result["stdout"],
                "stderr": result["stderr"],
                "truncated": result["truncated"],
                "container_cleanup_confirmed": cleanup["returncode"] == 0,
            }
        if result["returncode"] != 0:
            return {
                "status": "failed",
                **approval_summary,
                "returncode": result["returncode"],
                "stdout": result["stdout"],
                "stderr": result["stderr"],
                "truncated": result["truncated"],
                "error": result["stderr"].strip()[:1800] or f"container exited with code {result['returncode']}",
            }
        return {
            "status": "completed",
            **approval_summary,
            "returncode": 0,
            "stdout": result["stdout"],
            "stderr": result["stderr"],
            "truncated": result["truncated"],
            "verified": True,
            "container_cleanup": "Docker --rm",
        }

    def execute_action(
        self,
        action_id: str,
        arguments: dict[str, Any],
        approved: bool = False,
    ) -> dict[str, Any]:
        try:
            if not isinstance(arguments, dict):
                raise ValueError("sandbox action arguments must be an object")
            if action_id == "list_images":
                return self._list_images()
            if action_id == "inspect_image":
                return {"status": "completed", **self._inspect_image(arguments.get("image_id"))}
            if action_id == "run":
                return self._run_sandbox(
                    arguments.get("image_id"),
                    arguments.get("argv"),
                    arguments.get("timeout_seconds", 120),
                    approved,
                )
            return {"status": "failed", "error": f"unknown sandbox action: {action_id}"}
        except Exception as exc:
            return {"status": "failed", "error": str(exc)}
