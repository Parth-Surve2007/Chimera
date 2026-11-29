"""Owner-scoped interactive command sessions for the local Chimera agent.

Commands run under the signed-in user and are never implicitly elevated. Starting,
sending stdin, and stopping are separate approval-gated operations at the caller.
Output is drained continuously into a bounded ring buffer so a long-running tool
cannot block on a full pipe or consume unbounded memory.
"""
from __future__ import annotations

import atexit
import codecs
import os
import signal
import psutil
import subprocess
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


MAX_COMMAND_LENGTH = 4000
MAX_INPUT_LENGTH = 4000
MAX_RUNTIME_SECONDS = 1800
MAX_OUTPUT_CHARS = 128_000
MAX_RETURN_CHARS = 24_000
MAX_ACTIVE_SESSIONS = 8
MAX_RETAINED_SESSIONS = 64
MAX_TRACKED_PROCESSES = 256
SESSION_RETENTION_SECONDS = 3600


@dataclass
class _CommandSession:
    command_session_id: str
    owner_session_id: str
    command: str
    cwd: str
    process: subprocess.Popen
    started_at: float
    timeout_seconds: int
    output: deque = field(default_factory=deque)
    output_chars: int = 0
    output_sequence: int = 0
    output_dropped_through: int = 0
    output_event: threading.Event = field(default_factory=threading.Event)
    lock: threading.RLock = field(default_factory=threading.RLock)
    input_lock: threading.Lock = field(default_factory=threading.Lock)
    finished_at: float | None = None
    return_code: int | None = None
    termination_reason: str | None = None
    timed_out: bool = False
    process_exited: bool = False
    active_readers: int = 2
    observed_processes: dict[int, float] = field(default_factory=dict)
    process_tree_exited: bool = False


class CommandSessionManager:
    """Bounded in-memory process sessions, isolated by Chimera conversation."""

    def __init__(self) -> None:
        self._sessions: dict[str, _CommandSession] = {}
        self._lock = threading.RLock()
        atexit.register(self.close_all)

    @staticmethod
    def _validate(command: str, cwd: str | Path, timeout_seconds: int) -> tuple[str, Path]:
        if not isinstance(command, str) or not command.strip() or len(command) > MAX_COMMAND_LENGTH or "\x00" in command:
            raise ValueError(f"command must contain 1 to {MAX_COMMAND_LENGTH} non-NUL characters")
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= MAX_RUNTIME_SECONDS:
            raise ValueError(f"timeout_seconds must be an integer between 1 and {MAX_RUNTIME_SECONDS}")
        try:
            directory = Path(cwd).expanduser()
            if not directory.is_absolute():
                raise ValueError("cwd must be an absolute path")
            directory = directory.resolve(strict=True)
            if not directory.is_dir():
                raise ValueError("cwd must be an existing directory")
        except (OSError, TypeError) as exc:
            raise ValueError(f"working directory is unavailable: {exc}") from exc
        return command, directory

    def _prune_locked(self) -> None:
        now = time.monotonic()
        expired = [
            key for key, item in self._sessions.items()
            if item.finished_at is not None and now - item.finished_at > SESSION_RETENTION_SECONDS
        ]
        for key in expired:
            self._sessions.pop(key, None)
        if len(self._sessions) >= MAX_RETAINED_SESSIONS:
            completed = sorted(
                (
                    item for item in self._sessions.values()
                    if item.finished_at is not None
                ),
                key=lambda item: item.finished_at or 0,
            )
            while len(self._sessions) >= MAX_RETAINED_SESSIONS and completed:
                self._sessions.pop(completed.pop(0).command_session_id, None)

    def start(
        self,
        command: str,
        cwd: str | Path,
        timeout_seconds: int = 1800,
        *,
        owner_session_id: str,
        approved: bool = False,
    ) -> dict[str, Any]:
        if not isinstance(owner_session_id, str) or not owner_session_id.strip() or len(owner_session_id) > 128:
            return {"status": "failed", "reason": "owner session is invalid"}
        try:
            command, directory = self._validate(command, cwd, timeout_seconds)
        except ValueError as exc:
            return {"status": "failed", "reason": str(exc)}
        if not approved:
            return {
                "status": "awaiting_approval",
                "permission": "computer.execute",
                "command": command,
                "cwd": str(directory),
                "timeout_seconds": timeout_seconds,
                "execution_identity": "current signed-in user",
                "elevation": "none",
            }

        with self._lock:
            self._prune_locked()
            active = sum(1 for item in self._sessions.values() if self._has_live_processes(item))
            if active >= MAX_ACTIVE_SESSIONS:
                return {
                    "status": "failed",
                    "reason": f"the limit of {MAX_ACTIVE_SESSIONS} active command sessions has been reached",
                }
            if len(self._sessions) >= MAX_RETAINED_SESSIONS:
                return {
                    "status": "failed",
                    "reason": "the retained command-session limit has been reached; stop or wait for an old session to expire",
                }
            creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name == "nt" else 0
            popen_options: dict[str, Any] = {
                "shell": True,
                "cwd": str(directory),
                "stdin": subprocess.PIPE,
                "stdout": subprocess.PIPE,
                "stderr": subprocess.PIPE,
                "bufsize": 0,
                "close_fds": True,
            }
            if os.name == "nt":
                popen_options["creationflags"] = creationflags
            else:
                popen_options["start_new_session"] = True
            try:
                process = subprocess.Popen(command, **popen_options)
            except OSError as exc:
                return {"status": "failed", "reason": f"command could not be started: {exc}"}

            command_session_id = uuid.uuid4().hex
            record = _CommandSession(
                command_session_id=command_session_id,
                owner_session_id=owner_session_id,
                command=command,
                cwd=str(directory),
                process=process,
                started_at=time.monotonic(),
                timeout_seconds=timeout_seconds,
            )
            self._sessions[command_session_id] = record
            self._observe_process_tree(record)

        for stream_name, pipe in (("stdout", process.stdout), ("stderr", process.stderr)):
            if pipe is not None:
                threading.Thread(
                    target=self._drain,
                    args=(record, stream_name, pipe),
                    name=f"chimera-command-{stream_name}-{command_session_id[:8]}",
                    daemon=True,
                ).start()
        threading.Thread(
            target=self._watch,
            args=(record,),
            name=f"chimera-command-watch-{command_session_id[:8]}",
            daemon=True,
        ).start()
        return {
            "status": "completed",
            "process_status": "running",
            "command_session_id": command_session_id,
            "command": command,
            "cwd": str(directory),
            "timeout_seconds": timeout_seconds,
            "execution_identity": "current signed-in user",
            "elevation": "none",
            "output_limit_chars": MAX_OUTPUT_CHARS,
            "note": "The command is running in a Chimera-owned terminal session. Poll computer.command_status for output and exit state.",
        }

    def _observe_process_tree(self, record: _CommandSession) -> None:
        """Track descendants by PID plus creation time to avoid PID-reuse kills."""
        try:
            root = psutil.Process(record.process.pid)
            candidates = [root, *root.children(recursive=True)]
        except (psutil.Error, OSError):
            return
        identities = []
        for candidate in candidates:
            try:
                identities.append((candidate.pid, candidate.create_time()))
            except (psutil.Error, OSError):
                continue
        with record.lock:
            for pid, created in identities:
                if pid in record.observed_processes:
                    continue
                if len(record.observed_processes) >= MAX_TRACKED_PROCESSES:
                    break
                record.observed_processes[pid] = created

    def _live_processes(self, record: _CommandSession) -> list:
        """Return only still-running processes matching observed creation times."""
        identities = dict(record.observed_processes)
        if record.process.poll() is None:
            try:
                root = psutil.Process(record.process.pid)
                identities.setdefault(root.pid, root.create_time())
            except (psutil.Error, OSError):
                pass
        live = []
        for pid, expected_created in identities.items():
            try:
                candidate = psutil.Process(pid)
                if abs(candidate.create_time() - expected_created) > 0.02:
                    continue
                if candidate.is_running() and candidate.status() != psutil.STATUS_ZOMBIE:
                    live.append(candidate)
            except (psutil.Error, OSError):
                continue
        return live

    def _has_live_processes(self, record: _CommandSession) -> bool:
        if record.process.poll() is None:
            return True
        return any(candidate.pid != record.process.pid for candidate in self._live_processes(record))

    def _terminate_tree(
        self,
        record: _CommandSession,
        grace_seconds: int,
        reason: str,
    ) -> int:
        """Stop the root command and every still-live observed descendant."""
        record.termination_reason = reason
        self._observe_process_tree(record)
        targets = self._live_processes(record)
        if os.name == "nt":
            if record.process.poll() is None:
                try:
                    record.process.send_signal(signal.CTRL_BREAK_EVENT)
                except (OSError, ValueError, AttributeError):
                    pass
        else:
            try:
                # The command was launched in its own process group. This also
                # reaches descendants after the original shell has exited.
                os.killpg(record.process.pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError, OSError):
                pass

        # Explicit per-process termination covers Windows and descendants
        # that changed process groups after being observed.
        for candidate in reversed(targets):
            try:
                candidate.terminate()
            except (psutil.Error, OSError):
                pass
        grace = max(0, min(int(grace_seconds), 10))
        _gone, alive = psutil.wait_procs(targets, timeout=grace)
        for candidate in alive:
            try:
                candidate.kill()
            except (psutil.Error, OSError):
                pass
        if alive:
            psutil.wait_procs(alive, timeout=2.0)
        if record.process.poll() is None:
            try:
                record.process.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                try:
                    record.process.kill()
                    record.process.wait(timeout=2.0)
                except (OSError, subprocess.SubprocessError):
                    pass
        return len(targets)

    def _append_output(self, record: _CommandSession, stream: str, value: str) -> None:
        if not value:
            return
        if len(value) > MAX_OUTPUT_CHARS:
            value = value[-MAX_OUTPUT_CHARS:]
        with record.lock:
            record.output_sequence += 1
            record.output.append({
                "sequence": record.output_sequence,
                "stream": stream,
                "text": value,
            })
            record.output_chars += len(value)
            while record.output and record.output_chars > MAX_OUTPUT_CHARS:
                removed = record.output.popleft()
                record.output_chars -= len(removed["text"])
                record.output_dropped_through = removed["sequence"]
            record.output_event.set()

    def _drain(self, record: _CommandSession, stream_name: str, pipe) -> None:
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        try:
            while True:
                chunk = pipe.read(4096)
                if not chunk:
                    break
                decoded = (
                    decoder.decode(chunk, final=False)
                    if isinstance(chunk, bytes)
                    else str(chunk)
                )
                self._append_output(record, stream_name, decoded)
        except (OSError, ValueError):
            pass
        finally:
            # Preserve multi-byte UTF-8 characters split across pipe reads.
            try:
                tail = decoder.decode(b"", final=True)
                self._append_output(record, stream_name, tail)
            except (UnicodeDecodeError, ValueError):
                pass
            try:
                pipe.close()
            except OSError:
                pass
            with record.lock:
                record.active_readers = max(0, record.active_readers - 1)
                if record.process_tree_exited and record.active_readers == 0:
                    record.finished_at = time.monotonic()
                record.output_event.set()

    def _watch(self, record: _CommandSession) -> None:
        deadline = record.started_at + record.timeout_seconds
        try:
            while True:
                self._observe_process_tree(record)
                root_running = record.process.poll() is None
                live = self._live_processes(record)
                live_descendants = any(
                    candidate.pid != record.process.pid for candidate in live
                )
                if not root_running:
                    with record.lock:
                        record.process_exited = True
                        record.return_code = record.process.poll()
                if not root_running and not live_descendants:
                    break

                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    record.timed_out = True
                    self._terminate_tree(record, 2, "timeout")
                    break
                # Poll often enough to remember short-lived child processes;
                # the output readers run independently and remain non-blocking.
                record.output_event.wait(min(0.1, remaining))
                record.output_event.clear()
        finally:
            self._observe_process_tree(record)
            tree_exited = not self._has_live_processes(record)
            with record.lock:
                record.return_code = record.process.poll()
                record.process_exited = record.return_code is not None
                record.process_tree_exited = tree_exited
                if tree_exited and record.active_readers == 0:
                    record.finished_at = time.monotonic()
                record.output_event.set()

        try:
            record.process.wait(timeout=record.timeout_seconds)
        except subprocess.TimeoutExpired:
            record.timed_out = True
            self._terminate_tree(record, 2, "timeout")
        finally:
            with record.lock:
                record.return_code = record.process.poll()
                record.process_exited = True
                if record.active_readers == 0:
                    record.finished_at = time.monotonic()
                record.output_event.set()

    def _owned(self, command_session_id: str, owner_session_id: str) -> _CommandSession | None:
        if (
            not isinstance(command_session_id, str)
            or not command_session_id.strip()
            or not isinstance(owner_session_id, str)
            or not owner_session_id.strip()
        ):
            return None
        with self._lock:
            record = self._sessions.get(command_session_id)
        return record if record and record.owner_session_id == owner_session_id else None

    def status(
        self,
        command_session_id: str,
        *,
        owner_session_id: str,
        after_sequence: int = 0,
        wait_seconds: int = 0,
    ) -> dict[str, Any]:
        if type(after_sequence) is not int or after_sequence < 0:
            return {"status": "failed", "reason": "after_sequence must be a non-negative integer"}
        if type(wait_seconds) is not int or not 0 <= wait_seconds <= 10:
            return {"status": "failed", "reason": "wait_seconds must be between 0 and 10"}
        record = self._owned(command_session_id, owner_session_id)
        if record is None:
            return {"status": "failed", "reason": "unknown or unauthorized command session"}
        if wait_seconds and (self._has_live_processes(record) or record.active_readers > 0):
            record.output_event.wait(wait_seconds)
            record.output_event.clear()
        with record.lock:
            events = [dict(item) for item in record.output if item["sequence"] > after_sequence]
            # Page output oldest-first. Never advance the cursor past chunks
            # that did not fit in this response, or the model would skip output.
            selected = []
            chars = 0
            for item in events:
                size = len(item["text"])
                if chars + size > MAX_RETURN_CHARS:
                    break
                selected.append(item)
                chars += size
            truncated = after_sequence < record.output_dropped_through
            live_processes = self._live_processes(record)
            live_descendant_count = sum(
                1 for candidate in live_processes
                if candidate.pid != record.process.pid
            )
            root_exited = record.process.poll() is not None
            process_status = (
                "running" if not root_exited or live_descendant_count > 0
                else "timed_out" if record.timed_out
                else "stopped" if record.termination_reason == "operator"
                else "draining" if record.active_readers > 0
                else "completed"
            )
            next_sequence = selected[-1]["sequence"] if selected else after_sequence
            return {
                "status": "completed",
                "process_status": process_status,
                "command_session_id": record.command_session_id,
                "command": record.command,
                "cwd": record.cwd,
                "elapsed_seconds": round(time.monotonic() - record.started_at, 2),
                "return_code": record.process.poll(),
                "root_exited": root_exited,
                "live_descendant_processes": live_descendant_count,
                "process_tree_exited": record.process_tree_exited,
                "termination_reason": record.termination_reason,
                "output": selected,
                "next_sequence": next_sequence,
                "more_output_available": next_sequence < record.output_sequence,
                "output_truncated": truncated,
                "streams_drained": record.active_readers == 0,
            }

    def write_stdin(
        self,
        command_session_id: str,
        text: str,
        *,
        owner_session_id: str,
        send_newline: bool = False,
        approved: bool = False,
    ) -> dict[str, Any]:
        record = self._owned(command_session_id, owner_session_id)
        if record is None:
            return {"status": "failed", "reason": "unknown or unauthorized command session"}
        if not isinstance(text, str) or len(text) > MAX_INPUT_LENGTH or "\x00" in text:
            return {"status": "failed", "reason": f"input must contain at most {MAX_INPUT_LENGTH} non-NUL characters"}
        if type(send_newline) is not bool:
            return {"status": "failed", "reason": "send_newline must be a boolean"}
        if not approved:
            return {
                "status": "awaiting_approval",
                "permission": "computer.execute",
                "command_session_id": command_session_id,
                "input": text,
                "send_newline": send_newline,
            }
        if not self._has_live_processes(record) or record.process.stdin is None:
            return {"status": "failed", "reason": "command session is no longer accepting input"}
        payload = text + ("\r\n" if send_newline and os.name == "nt" else "\n" if send_newline else "")
        try:
            encoded = payload.encode("utf-8")
            with record.input_lock:
                pending = memoryview(encoded)
                while pending:
                    written = record.process.stdin.write(pending)
                    if not written:
                        raise BrokenPipeError("terminal stdin closed before all input was delivered")
                    pending = pending[written:]
                record.process.stdin.flush()
        except (BrokenPipeError, OSError, ValueError, UnicodeEncodeError) as exc:
            return {"status": "failed", "reason": f"terminal input could not be delivered: {exc}"}
        return {
            "status": "completed",
            "process_status": "running",
            "command_session_id": command_session_id,
            "characters_sent": len(payload),
            "newline_sent": send_newline,
        }

    def stop(
        self,
        command_session_id: str,
        *,
        owner_session_id: str,
        grace_seconds: int = 2,
        approved: bool = False,
    ) -> dict[str, Any]:
        record = self._owned(command_session_id, owner_session_id)
        if record is None:
            return {"status": "failed", "reason": "unknown or unauthorized command session"}
        if type(grace_seconds) is not int or not 0 <= grace_seconds <= 10:
            return {"status": "failed", "reason": "grace_seconds must be between 0 and 10"}
        if not approved:
            return {
                "status": "awaiting_approval",
                "permission": "computer.execute",
                "command_session_id": command_session_id,
                "command": record.command,
                "cwd": record.cwd,
                "grace_seconds": grace_seconds,
            }
        if not self._has_live_processes(record):
            return {
                "status": "completed",
                "process_status": "already_exited",
                "command_session_id": command_session_id,
                "return_code": record.process.returncode,
            }
        self._terminate_tree(record, grace_seconds, "operator")
        tree_exited = not self._has_live_processes(record)
        with record.lock:
            record.return_code = record.process.poll()
            record.process_exited = record.return_code is not None
            record.process_tree_exited = tree_exited
            if tree_exited and record.active_readers == 0:
                record.finished_at = time.monotonic()
            record.output_event.set()
        return {
            "status": "completed",
            "process_status": "stopped" if tree_exited else "stopping",
            "command_session_id": command_session_id,
            "return_code": record.return_code,
            "termination_reason": "operator",
            "process_tree_exited": tree_exited,
        }

    def close_all(self) -> None:
        with self._lock:
            records = list(self._sessions.values())
        for record in records:
            if self._has_live_processes(record):
                self._terminate_tree(record, 1, "runtime_shutdown")
