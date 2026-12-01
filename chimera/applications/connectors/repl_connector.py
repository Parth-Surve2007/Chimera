"""Approval-governed, container-backed Python and Node REPL sessions.

Each conversation owns its sessions. Code runs in an already-installed local
Docker image with no network, no writable workspace mount and fixed resource
limits. The connector never downloads images or executes host-side code.
"""
from __future__ import annotations

import ast
import atexit
import contextvars
import json
import os
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

from ..base import BaseApplicationConnector
from ..manifest import (
    ActionRiskLevel,
    ApplicationAction,
    ApplicationManifest,
    IntegrationSurface,
)
from .sandbox_connector import ContainerSandboxConnector


_MAX_CODE_CHARS = 12_000
_MAX_CELL_SECONDS = 30
_MAX_FRAME_BYTES = 48_000
_MAX_OUTPUT_CHARS = 12_000
_MAX_STDERR_CHARS = 8_000
_MAX_SESSIONS_TOTAL = 8
_MAX_SESSIONS_PER_CONVERSATION = 2
_IDLE_SECONDS = 15 * 60
_MEMORY_LIMIT = "1g"
_CPU_LIMIT = "2"
_PIDS_LIMIT = "128"
_TMPFS_LIMIT = "128m"
_SHM_LIMIT = "16m"


_PYTHON_BOOTSTRAP = r'''
import ast
import contextlib
import io
import json
import sys
import traceback

_protocol_in = sys.stdin
_protocol_out = sys.stdout
_namespace = {"__name__": "__main__"}

def _clip(value, limit):
    value = str(value)
    return value if len(value) <= limit else value[:limit] + "\n[output truncated]"

_protocol_out.write(json.dumps({"ready": True, "language": "python"}) + "\n")
_protocol_out.flush()

for _line in _protocol_in:
    try:
        _request = json.loads(_line)
    except Exception:
        continue
    if _request.get("op") == "close":
        break
    _request_id = _request.get("id")
    _code = _request.get("code", "")
    _stdout = io.StringIO()
    _stderr = io.StringIO()
    _error = None
    _result = None
    _old_stdin = sys.stdin
    try:
        _tree = ast.parse(_code, filename="<chimera-repl>", mode="exec")
        sys.stdin = io.StringIO("")
        with contextlib.redirect_stdout(_stdout), contextlib.redirect_stderr(_stderr):
            if _tree.body and isinstance(_tree.body[-1], ast.Expr):
                _prefix = ast.Module(body=_tree.body[:-1], type_ignores=[])
                if _prefix.body:
                    exec(compile(_prefix, "<chimera-repl>", "exec"), _namespace, _namespace)
                _expression = ast.Expression(body=_tree.body[-1].value)
                _result = eval(compile(_expression, "<chimera-repl>", "eval"), _namespace, _namespace)
                if _result is not None:
                    print(repr(_result))
            else:
                exec(compile(_tree, "<chimera-repl>", "exec"), _namespace, _namespace)
    except BaseException:
        _error = traceback.format_exc(limit=8)
        _stderr.write(_error)
    finally:
        sys.stdin = _old_stdin
    _response = {
        "id": _request_id,
        "ok": _error is None,
        "stdout": _clip(_stdout.getvalue(), 12000),
        "stderr": _clip(_stderr.getvalue(), 8000),
        "error": _clip(_error, 8000) if _error else None,
    }
    _protocol_out.write(json.dumps(_response, ensure_ascii=True) + "\n")
    _protocol_out.flush()
'''


_NODE_BOOTSTRAP = r'''
const readline = require("readline");
const vm = require("vm");
const util = require("util");

const protocolOut = process.stdout;
const context = vm.createContext({});
const input = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });

function clip(value, limit) {
  const text = String(value);
  return text.length <= limit ? text : text.slice(0, limit) + "\n[output truncated]";
}
function format(values) {
  return util.format(...values);
}
protocolOut.write(JSON.stringify({ ready: true, language: "node" }) + "\n");

input.on("line", (line) => {
  let request;
  try {
    request = JSON.parse(line);
  } catch (_) {
    return;
  }
  if (request.op === "close") {
    input.close();
    process.exit(0);
  }

  const stdout = [];
  const stderr = [];
  context.console = {
    log: (...values) => stdout.push(format(values)),
    info: (...values) => stdout.push(format(values)),
    debug: (...values) => stdout.push(format(values)),
    warn: (...values) => stderr.push(format(values)),
    error: (...values) => stderr.push(format(values)),
  };
  context.require = require;
  context.Buffer = Buffer;
  context.setTimeout = setTimeout;
  context.clearTimeout = clearTimeout;
  context.URL = URL;
  let error = null;
  try {
    const result = new vm.Script(String(request.code), { filename: "<chimera-repl>" })
      .runInContext(context, { timeout: Math.max(1, Math.min(30000, Number(request.timeout_ms) || 10000)) });
    if (result !== undefined) stdout.push(util.inspect(result, { depth: 4, maxArrayLength: 100 }));
  } catch (exc) {
    error = exc && exc.stack ? exc.stack : String(exc);
    stderr.push(error);
  }
  const response = {
    id: request.id,
    ok: error === null,
    stdout: clip(stdout.join("\n"), 12000),
    stderr: clip(stderr.join("\n"), 8000),
    error: error ? clip(error, 8000) : null,
  };
  protocolOut.write(JSON.stringify(response) + "\n");
});
'''


@dataclass
class _ReplSession:
    repl_session_id: str
    owner_session_id: str
    language: str
    image_id: str
    workspace: Path
    container_name: str
    process: subprocess.Popen
    config_dir: str
    responses: queue.Queue = field(default_factory=lambda: queue.Queue(maxsize=32))
    stderr: bytearray = field(default_factory=bytearray)
    lock: threading.Lock = field(default_factory=threading.Lock)
    stderr_lock: threading.Lock = field(default_factory=threading.Lock)
    created_at: float = field(default_factory=time.monotonic)
    last_used_at: float = field(default_factory=time.monotonic)
    closed: bool = False


class PythonNodeReplConnector(BaseApplicationConnector):
    """Persistent Python/Node interpreters inside policy-locked local Docker containers."""

    def __init__(self):
        self._sandbox = ContainerSandboxConnector()
        self._workspace: Any = contextvars.ContextVar(
            "chimera_repl_workspace", default=None
        )
        self._sessions: dict[str, _ReplSession] = {}
        self._lock = threading.RLock()
        self._docker_executable: str | None = None
        self._endpoint: str | None = None
        self._reaper_shutdown = threading.Event()
        self._reaper = threading.Thread(
            target=self._reap_idle_sessions,
            name="chimera-repl-reaper",
            daemon=True,
        )
        atexit.register(self.close_all)
        manifest = ApplicationManifest(
            application_id="repl",
            display_name="Python and Node REPL",
            vendor="Chimera",
            connector_version="1.0.0",
            supported_surfaces=[IntegrationSurface.CLI, IntegrationSurface.LOCAL_SERVICE],
            actions=[
                ApplicationAction(
                    action_id="start",
                    display_name="Start Isolated REPL",
                    description=(
                        "Start a persistent Python or Node.js interpreter inside an already-installed "
                        "local Linux Docker image. The selected workspace is read-only, networking is "
                        "disabled, resources are bounded and session creation requires approval."
                    ),
                    risk_level=ActionRiskLevel.LEVEL_3_PROTECTED,
                    permission="repl.execute",
                    arguments_schema={
                        "language": "string",
                        "image_id": "string",
                    },
                    expected_side_effects=["Starts one bounded local container and interpreter session"],
                    reversibility="reversible",
                    requires_approval=True,
                ),
                ApplicationAction(
                    action_id="execute",
                    display_name="Execute REPL Cell",
                    description=(
                        "Execute one bounded code cell in an owned persistent Python or Node.js REPL. "
                        "Each cell requires a separate operator approval and is limited to 30 seconds."
                    ),
                    risk_level=ActionRiskLevel.LEVEL_3_PROTECTED,
                    permission="repl.execute",
                    arguments_schema={
                        "repl_session_id": "string",
                        "code": "string",
                        "timeout_seconds": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": _MAX_CELL_SECONDS,
                            "optional": True,
                            "default": 10,
                        },
                    },
                    expected_side_effects=["Executes code inside the approved isolated interpreter session"],
                    reversibility="reversible",
                    requires_approval=True,
                ),
                ApplicationAction(
                    action_id="status",
                    display_name="Inspect REPL Session",
                    description="Read the state of a REPL session owned by the active conversation.",
                    risk_level=ActionRiskLevel.LEVEL_0_OBSERVE,
                    permission="repl.read",
                    arguments_schema={"repl_session_id": "string"},
                ),
                ApplicationAction(
                    action_id="stop",
                    display_name="Stop REPL Session",
                    description="Stop and remove an owned REPL container. Requires operator approval.",
                    risk_level=ActionRiskLevel.LEVEL_3_PROTECTED,
                    permission="repl.execute",
                    arguments_schema={"repl_session_id": "string"},
                    expected_side_effects=["Terminates the interpreter and removes its ephemeral container"],
                    reversibility="reversible",
                    requires_approval=True,
                ),
            ],
            known_limitations=[
                "Requires Docker Engine in local Linux-container mode and a Python- or Node-capable image already installed locally.",
                "The connector never pulls images, enables networking, or executes code on the host.",
                "Only the selected workspace is mounted, read-only at /workspace; writes are confined to bounded container temporary storage.",
                "Each code cell requires a separate Build Mode approval; Plan Mode cannot start or execute a REPL.",
                "Sessions are in-memory and end when Chimera exits; they are not restored after application restart.",
                "The container boundary depends on Docker Engine and the host kernel and is not a dedicated VM.",
            ],
            preconditions=[
                "Docker CLI and a local Docker Engine must be available",
                "Docker Engine must be in Linux-container mode",
                "A valid workspace must be selected",
                "A compatible image must already exist locally",
            ],
        )
        super().__init__(manifest)

    @contextmanager
    def execution_context(self, session_id: str, workspace: Path | None) -> Iterator[None]:
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("REPL requires a valid owner conversation")
        if workspace is None:
            raise ValueError("REPL requires a selected workspace")
        root = Path(workspace).expanduser().resolve()
        if not root.is_dir():
            raise ValueError("selected REPL workspace is not an existing directory")
        if "," in root.as_posix():
            raise ValueError("workspace paths containing commas cannot be mounted by the REPL sandbox")
        token = self._workspace.set((session_id, root))
        try:
            yield
        finally:
            self._workspace.reset(token)

    def _workspace_root(self) -> tuple[str, Path]:
        value = self._workspace.get()
        if not value:
            raise PermissionError("REPL actions require an active workspace-scoped execution context")
        owner_session_id, root = value
        if not root.is_dir():
            raise ValueError("selected REPL workspace is no longer available")
        return owner_session_id, root

    def _ensure_reaper(self) -> None:
        """Start the idle-session worker only after the first approved session exists."""
        if not self._reaper.is_alive() and not self._reaper_shutdown.is_set():
            with self._lock:
                if not self._reaper.is_alive() and not self._reaper_shutdown.is_set():
                    self._reaper.start()

    def _reap_idle_sessions(self) -> None:
        """Stop inactive sessions even when their conversation is never reopened."""
        while not self._reaper_shutdown.wait(30):
            now = time.monotonic()
            with self._lock:
                stale = [
                    item for item in self._sessions.values()
                    if now - item.last_used_at > _IDLE_SECONDS
                ]
            for record in stale:
                if record.lock.acquire(timeout=0.1):
                    try:
                        self._terminate_record(record)
                    finally:
                        record.lock.release()

    def _docker(self) -> tuple[str, str]:
        executable = self._sandbox._find_executable()
        if not executable:
            raise RuntimeError("Docker CLI is not installed")
        if not self._sandbox._endpoint_available():
            raise RuntimeError("fixed local Docker Engine endpoint is unavailable")
        return executable, self._sandbox._endpoint

    def discover(self) -> ApplicationManifest:
        try:
            executable, endpoint = self._docker()
            self._docker_executable = executable
            self._endpoint = endpoint
            self.manifest.is_installed = True
            self.manifest.installation_path = str(Path(executable).parent)
            self.manifest.metadata["engine_status"] = "not_probed"
            self.manifest.metadata["availability_reason"] = (
                "Local Docker Engine is checked when a REPL session is explicitly started"
            )
        except Exception as exc:
            self.manifest.is_installed = False
            self.manifest.is_running = False
            self.manifest.metadata["engine_status"] = "unavailable"
            self.manifest.metadata["availability_reason"] = str(exc)
        return self.manifest

    @staticmethod
    def _append_stderr(record: _ReplSession, data: bytes) -> None:
        if not data:
            return
        with record.stderr_lock:
            record.stderr.extend(data)
            if len(record.stderr) > _MAX_STDERR_CHARS:
                del record.stderr[:-_MAX_STDERR_CHARS]

    def _read_stdout(self, record: _ReplSession) -> None:
        stream = record.process.stdout
        if stream is None:
            return
        while True:
            try:
                raw = stream.readline(_MAX_FRAME_BYTES + 1)
            except (OSError, ValueError):
                return
            if not raw:
                return
            if len(raw) > _MAX_FRAME_BYTES:
                while raw and not raw.endswith(b"\n"):
                    raw = stream.readline(_MAX_FRAME_BYTES + 1)
                self._append_stderr(record, b"[REPL protocol frame exceeded its size limit]\n")
                continue
            try:
                message = json.loads(raw.decode("utf-8", errors="strict"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._append_stderr(record, b"[REPL emitted non-protocol output on stdout]\n")
                continue
            if isinstance(message, dict):
                try:
                    record.responses.put_nowait(message)
                except queue.Full:
                    self._append_stderr(record, b"[REPL response queue is full]\n")

    def _read_stderr(self, record: _ReplSession) -> None:
        stream = record.process.stderr
        if stream is None:
            return
        while True:
            try:
                chunk = stream.read(2048)
            except (OSError, ValueError):
                return
            if not chunk:
                return
            self._append_stderr(record, chunk)

    def _start_container(self, owner_session_id: str, root: Path, language: str, image_id: str) -> _ReplSession:
        self._sandbox._inspect_image(image_id)
        executable, endpoint = self._docker()
        config_dir = tempfile.mkdtemp(prefix="chimera-repl-docker-")
        repl_session_id = uuid.uuid4().hex
        container_name = "chimera-repl-" + uuid.uuid4().hex[:20]
        mount = f"type=bind,source={root.as_posix()},target=/workspace,readonly"
        bootstrap = _PYTHON_BOOTSTRAP if language == "python" else _NODE_BOOTSTRAP
        runtime_args = ["-u", "-c", bootstrap] if language == "python" else ["-e", bootstrap]
        command = [
            executable,
            "--config", config_dir,
            "--host", endpoint,
            "run",
            "--pull=never",
            "--rm",
            "--interactive",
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
            "--entrypoint", "python" if language == "python" else "node",
            image_id,
            *runtime_args,
        ]
        env = {
            "PATH": os.environ.get("PATH", ""),
            "DOCKER_CONFIG": config_dir,
            "DOCKER_HOST": endpoint,
            "DOCKER_CLI_HINTS": "false",
        }
        if os.name == "nt":
            for key in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP"):
                if os.environ.get(key):
                    env[key] = os.environ[key]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            process = subprocess.Popen(
                command,
                cwd=str(Path.home()),
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                shell=False,
                bufsize=0,
                creationflags=creationflags,
            )
        except OSError:
            shutil.rmtree(config_dir, ignore_errors=True)
            raise

        record = _ReplSession(
            repl_session_id=repl_session_id,
            owner_session_id=owner_session_id,
            language=language,
            image_id=image_id,
            workspace=root,
            container_name=container_name,
            process=process,
            config_dir=config_dir,
        )
        threading.Thread(
            target=self._read_stdout,
            args=(record,),
            name=f"chimera-repl-out-{repl_session_id[:8]}",
            daemon=True,
        ).start()
        threading.Thread(
            target=self._read_stderr,
            args=(record,),
            name=f"chimera-repl-err-{repl_session_id[:8]}",
            daemon=True,
        ).start()

        try:
            ready = record.responses.get(timeout=12)
        except queue.Empty:
            ready = {}
        if ready.get("ready") is not True or ready.get("language") != language:
            detail = self._stderr_text(record) or "container did not start a compatible interpreter"
            self._terminate_record(record)
            raise RuntimeError(detail[:1200])

        with self._lock:
            active = [item for item in self._sessions.values() if item.process.poll() is None]
            if len(active) >= _MAX_SESSIONS_TOTAL:
                self._terminate_record(record)
                raise RuntimeError(f"the limit of {_MAX_SESSIONS_TOTAL} active REPL sessions has been reached")
            owned = [item for item in active if item.owner_session_id == owner_session_id]
            if len(owned) >= _MAX_SESSIONS_PER_CONVERSATION:
                self._terminate_record(record)
                raise RuntimeError(
                    f"a conversation may own at most {_MAX_SESSIONS_PER_CONVERSATION} active REPL sessions"
                )
            self._sessions[repl_session_id] = record
        self._ensure_reaper()
        return record

    @staticmethod
    def _stderr_text(record: _ReplSession) -> str:
        with record.stderr_lock:
            return bytes(record.stderr).decode("utf-8", errors="replace").strip()

    def _owned_session(self, repl_session_id: Any, owner_session_id: str, root: Path) -> _ReplSession:
        if not isinstance(repl_session_id, str) or not repl_session_id.strip():
            raise ValueError("repl_session_id must be a non-empty string")
        with self._lock:
            record = self._sessions.get(repl_session_id)
        if record is None or record.owner_session_id != owner_session_id:
            raise PermissionError("unknown or unauthorized REPL session")
        if record.workspace != root:
            raise PermissionError("REPL session is bound to a different workspace")
        if record.closed or record.process.poll() is not None:
            with record.lock:
                self._terminate_record(record)
            raise RuntimeError("REPL session is no longer running")
        if time.monotonic() - record.last_used_at > _IDLE_SECONDS:
            with record.lock:
                self._terminate_record(record)
            raise RuntimeError("REPL session expired after 15 minutes of inactivity")
        return record

    def _terminate_record(self, record: _ReplSession) -> bool:
        if record.closed:
            return True
        record.closed = True
        process = record.process
        try:
            if process.poll() is None and process.stdin is not None:
                process.stdin.write((json.dumps({"op": "close"}) + "\n").encode("utf-8"))
                process.stdin.flush()
                process.stdin.close()
                process.wait(timeout=3)
        except (OSError, ValueError, BrokenPipeError, subprocess.TimeoutExpired):
            try:
                process.kill()
            except OSError:
                pass
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                pass
        finally:
            try:
                if process.stdin and not process.stdin.closed:
                    process.stdin.close()
            except OSError:
                pass
        cleanup = self._sandbox._run_cli(
            ["rm", "--force", record.container_name],
            timeout=8,
            max_capture=2048,
        )
        confirmed = cleanup["returncode"] == 0 or "no such container" in cleanup["stderr"].casefold()
        shutil.rmtree(record.config_dir, ignore_errors=True)
        with self._lock:
            self._sessions.pop(record.repl_session_id, None)
        return confirmed

    def _start(self, arguments: dict[str, Any], approved: bool) -> dict[str, Any]:
        owner_session_id, root = self._workspace_root()
        language = arguments.get("language")
        image_id = arguments.get("image_id")
        if not isinstance(language, str) or language not in {"python", "node"}:
            raise ValueError("language must be either python or node")
        if not isinstance(image_id, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
            raise ValueError("image_id must be a full sha256 image ID returned by the local sandbox")
        summary = {
            "permission": "repl.execute",
            "language": language,
            "image_id": image_id,
            "workspace": str(root),
            "workspace_mount": "read-only at /workspace",
            "network": "disabled",
            "image_downloads": False,
            "memory_limit": _MEMORY_LIMIT,
            "cpu_limit": _CPU_LIMIT,
            "pids_limit": _PIDS_LIMIT,
            "session_idle_timeout_seconds": _IDLE_SECONDS,
        }
        if not approved:
            return {"status": "awaiting_approval", **summary}
        record = self._start_container(owner_session_id, root, language, image_id)
        return {
            "status": "completed",
            **summary,
            "repl_session_id": record.repl_session_id,
            "process_status": "running",
            "stateful": True,
        }

    def _execute(self, arguments: dict[str, Any], approved: bool) -> dict[str, Any]:
        owner_session_id, root = self._workspace_root()
        repl_session_id = arguments.get("repl_session_id")
        code = arguments.get("code")
        timeout = arguments.get("timeout_seconds", 10)
        if not isinstance(code, str) or not code.strip() or len(code) > _MAX_CODE_CHARS or "\x00" in code:
            raise ValueError(f"code must contain 1 to {_MAX_CODE_CHARS} non-NUL characters")
        if type(timeout) is not int or not 1 <= timeout <= _MAX_CELL_SECONDS:
            raise ValueError(f"timeout_seconds must be an integer from 1 to {_MAX_CELL_SECONDS}")
        record = self._owned_session(repl_session_id, owner_session_id, root)
        summary = {
            "permission": "repl.execute",
            "repl_session_id": record.repl_session_id,
            "language": record.language,
            "code": code,
            "timeout_seconds": timeout,
        }
        if not approved:
            return {"status": "awaiting_approval", **summary}

        request_id = uuid.uuid4().hex
        request = {
            "id": request_id,
            "code": code,
            "timeout_ms": timeout * 1000,
        }
        with record.lock:
            if record.process.poll() is not None:
                self._terminate_record(record)
                return {"status": "failed", "error": "REPL process exited before the cell could run"}
            record.last_used_at = time.monotonic()
            try:
                payload = (json.dumps(request, ensure_ascii=False) + "\n").encode("utf-8")
                pending = memoryview(payload)
                while pending:
                    written = record.process.stdin.write(pending)
                    if not written:
                        raise BrokenPipeError("REPL stdin closed before the complete cell was delivered")
                    pending = pending[written:]
                record.process.stdin.flush()
            except (OSError, ValueError, BrokenPipeError) as exc:
                self._terminate_record(record)
                return {"status": "failed", "error": f"could not send code to the REPL: {exc}"}
            deadline = time.monotonic() + timeout + 2
            response = None
            while time.monotonic() < deadline:
                try:
                    candidate = record.responses.get(timeout=max(0.05, deadline - time.monotonic()))
                except queue.Empty:
                    break
                if candidate.get("id") == request_id:
                    response = candidate
                    break
                if candidate.get("ready") is True:
                    continue
            record.last_used_at = time.monotonic()
        if response is None:
            cleanup_confirmed = self._terminate_record(record)
            return {
                "status": "timed_out",
                **summary,
                "session_terminated": True,
                "container_cleanup_confirmed": cleanup_confirmed,
                "stderr": self._stderr_text(record)[:_MAX_STDERR_CHARS],
                "error": "cell exceeded its execution deadline; the REPL session was terminated",
            }
        return {
            "status": "completed" if response.get("ok") is True else "failed",
            **summary,
            "stdout": str(response.get("stdout") or "")[:_MAX_OUTPUT_CHARS],
            "stderr": str(response.get("stderr") or "")[:_MAX_STDERR_CHARS],
            "error": response.get("error"),
            "session_persistent": True,
        }

    def _status(self, arguments: dict[str, Any]) -> dict[str, Any]:
        owner_session_id, root = self._workspace_root()
        record = self._owned_session(arguments.get("repl_session_id"), owner_session_id, root)
        return {
            "status": "completed",
            "repl_session_id": record.repl_session_id,
            "language": record.language,
            "image_id": record.image_id,
            "process_status": "running" if record.process.poll() is None else "stopped",
            "elapsed_seconds": round(time.monotonic() - record.created_at, 1),
            "idle_seconds": round(time.monotonic() - record.last_used_at, 1),
            "session_idle_timeout_seconds": _IDLE_SECONDS,
        }

    def _stop(self, arguments: dict[str, Any], approved: bool) -> dict[str, Any]:
        owner_session_id, root = self._workspace_root()
        record = self._owned_session(arguments.get("repl_session_id"), owner_session_id, root)
        summary = {
            "permission": "repl.execute",
            "repl_session_id": record.repl_session_id,
            "language": record.language,
            "image_id": record.image_id,
        }
        if not approved:
            return {"status": "awaiting_approval", **summary}
        with record.lock:
            confirmed = self._terminate_record(record)
        return {
            "status": "completed" if confirmed else "failed",
            **summary,
            "process_status": "stopped",
            "container_cleanup_confirmed": confirmed,
        }

    def execute_action(
        self,
        action_id: str,
        arguments: dict[str, Any],
        approved: bool = False,
    ) -> dict[str, Any]:
        try:
            if not isinstance(arguments, dict):
                raise ValueError("REPL action arguments must be an object")
            if action_id == "start":
                return self._start(arguments, approved)
            if action_id == "execute":
                return self._execute(arguments, approved)
            if action_id == "status":
                return self._status(arguments)
            if action_id == "stop":
                return self._stop(arguments, approved)
            return {"status": "failed", "error": f"unknown REPL action: {action_id}"}
        except Exception as exc:
            return {"status": "failed", "error": str(exc)}

    def close_all(self) -> None:
        self._reaper_shutdown.set()
        with self._lock:
            records = list(self._sessions.values())
        for record in records:
            with record.lock:
                self._terminate_record(record)
