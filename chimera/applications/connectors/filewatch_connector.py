"""Workspace-scoped polling file watcher with bounded, metadata-only events.

The watcher never reads file contents, follows symlinks, traverses common
generated/dependency directories, or invokes the model by itself. It exposes
a bounded change queue that AgentRuntime can consume through read-only tools.
"""
from __future__ import annotations

import contextvars
import os
import threading
import time
import uuid
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator


_MAX_WATCHERS = 8
_MAX_WATCHERS_PER_CONVERSATION = 2
_MAX_FILES = 5000
_MAX_DIRECTORIES = 2000
_MAX_EVENTS = 250
_MAX_POLL_EVENTS = 100
_MAX_INTERVAL_SECONDS = 30
_MIN_INTERVAL_SECONDS = 1
_DEFAULT_INTERVAL_SECONDS = 3
_DEBOUNCE_SECONDS = 1.25
_DEFAULT_WAIT_SECONDS = 0
_MAX_WAIT_SECONDS = 5

_IGNORED_DIRECTORIES = frozenset({
    ".git", ".hg", ".svn", ".venv", "venv", "env", "node_modules",
    "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    ".tox", ".nox", ".idea", ".vscode", ".next", ".nuxt",
    "dist", "build", "target", "coverage", ".gradle",
    ".chimera-agent-artifacts", ".chimera",
})
_IGNORED_FILES = frozenset({
    ".ds_store", "thumbs.db", "desktop.ini", "ntuser.dat",
})
_IGNORED_SUFFIXES = frozenset({
    ".swp", ".swo", ".tmp", ".temp", ".part", ".crdownload",
    ".lock", ".pyc", ".pyo",
})


@dataclass
class _WatchRecord:
    watch_id: str
    owner_session_id: str
    workspace: Path
    interval_seconds: int
    baseline: dict[str, tuple[int, int, int]]
    snapshot_truncated: bool
    created_at: float = field(default_factory=time.monotonic)
    last_scan_at: float = field(default_factory=time.monotonic)
    last_event_at: float = field(default_factory=time.monotonic)
    stop_event: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None
    on_events: Any = None
    lock: threading.RLock = field(default_factory=threading.RLock)
    events: deque = field(default_factory=deque)
    next_sequence: int = 1
    dropped_through: int = 0
    pending: dict[str, dict[str, Any]] = field(default_factory=dict)
    stopped: bool = False
    scans: int = 0


class WorkspaceFileWatcher:
    """Poll one explicitly selected workspace and queue bounded change summaries."""

    def __init__(self):
        self._workspace: contextvars.ContextVar[tuple[str, Path] | None] = (
            contextvars.ContextVar("chimera_filewatch_workspace", default=None)
        )
        self._records: dict[str, _WatchRecord] = {}
        self._lock = threading.RLock()

    @contextmanager
    def execution_context(self, session_id: str, workspace: Path | None) -> Iterator[None]:
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("file watching requires a valid owner conversation")
        if workspace is None:
            raise ValueError("file watching requires a selected workspace")
        root = Path(workspace).expanduser().resolve()
        if not root.is_dir():
            raise ValueError("selected workspace is not an existing directory")
        token = self._workspace.set((session_id, root))
        try:
            yield
        finally:
            self._workspace.reset(token)

    def _scope(self) -> tuple[str, Path]:
        value = self._workspace.get()
        if not value:
            raise PermissionError("file watcher actions require an active workspace-scoped execution context")
        owner, root = value
        if not root.is_dir():
            raise ValueError("selected workspace is no longer available")
        return owner, root

    @staticmethod
    def _ignored_name(name: str) -> bool:
        lowered = name.casefold()
        suffix = Path(lowered).suffix
        return (
            lowered in _IGNORED_FILES
            or suffix in _IGNORED_SUFFIXES
            or lowered.startswith(".~")
        )

    @staticmethod
    def _safe_stat(path: Path) -> tuple[int, int, int] | None:
        try:
            metadata = path.stat(follow_symlinks=False)
            return (
                int(getattr(metadata, "st_mtime_ns", int(metadata.st_mtime * 1_000_000_000))),
                int(metadata.st_size),
                int(getattr(metadata, "st_ino", 0)),
            )
        except OSError:
            return None

    def _snapshot(self, root: Path) -> tuple[dict[str, tuple[int, int, int]], bool]:
        """Metadata-only tree snapshot; never follows symlinks or Windows reparse points."""
        snapshot: dict[str, tuple[int, int, int]] = {}
        pending = [root]
        visited_dirs = 0
        truncated = False
        while pending:
            if visited_dirs >= _MAX_DIRECTORIES or len(snapshot) >= _MAX_FILES:
                truncated = True
                break
            current = pending.pop()
            visited_dirs += 1
            try:
                with os.scandir(current) as iterator:
                    entries = sorted(iterator, key=lambda item: item.name.casefold())
            except OSError:
                continue
            directories: list[Path] = []
            for entry in entries:
                name = entry.name
                if self._ignored_name(name):
                    continue
                try:
                    if entry.is_symlink():
                        continue
                    info = entry.stat(follow_symlinks=False)
                    attributes = getattr(info, "st_file_attributes", 0)
                    if os.name == "nt" and attributes & 0x400:
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        if name.casefold() not in _IGNORED_DIRECTORIES:
                            directories.append(Path(entry.path))
                        continue
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    relative = Path(entry.path).relative_to(root).as_posix()
                    snapshot[relative] = (
                        int(getattr(info, "st_mtime_ns", int(info.st_mtime * 1_000_000_000))),
                        int(info.st_size),
                        int(getattr(info, "st_ino", 0)),
                    )
                    if len(snapshot) >= _MAX_FILES:
                        truncated = True
                        break
                except (OSError, ValueError):
                    continue
            pending.extend(reversed(directories))
        return snapshot, truncated

    def _append_event(
        self,
        record: _WatchRecord,
        path: str,
        change: str,
        metadata: tuple[int, int, int] | None,
        observed_at: float,
    ) -> None:
        event = {
            "sequence": record.next_sequence,
            "event_id": uuid.uuid4().hex,
            "path": path,
            "change": change,
            "observed_at": observed_at,
            "size_bytes": metadata[1] if metadata else None,
            "modified_at_ns": metadata[0] if metadata else None,
        }
        record.next_sequence += 1
        record.events.append(event)
        while len(record.events) > _MAX_EVENTS:
            removed = record.events.popleft()
            record.dropped_through = removed["sequence"]
        record.last_event_at = observed_at
        return event

    @staticmethod
    def _merge_change(previous: str | None, current: str) -> str | None:
        if previous is None:
            return current
        if previous == "created" and current == "deleted":
            return None
        if previous == "deleted" and current == "created":
            return "modified"
        if previous == "created":
            return "created"
        return current

    def _observe(self, record: _WatchRecord, now: float | None = None) -> None:
        observed_at = time.time() if now is None else now
        snapshot, truncated = self._snapshot(record.workspace)
        with record.lock:
            old = record.baseline
            changed_paths = set(old) | set(snapshot)
            for relative in sorted(changed_paths):
                before = old.get(relative)
                after = snapshot.get(relative)
                if before == after:
                    continue
                current = "created" if before is None else "deleted" if after is None else "modified"
                pending = record.pending.get(relative)
                merged = self._merge_change(pending["change"] if pending else None, current)
                if merged is None:
                    record.pending.pop(relative, None)
                    continue
                record.pending[relative] = {
                    "change": merged,
                    "metadata": after,
                    "last_changed_at": observed_at,
                }
            record.baseline = snapshot
            record.snapshot_truncated = truncated
            record.last_scan_at = time.monotonic()
            record.scans += 1
            ready = [
                (relative, value)
                for relative, value in record.pending.items()
                if observed_at - value["last_changed_at"] >= _DEBOUNCE_SECONDS
            ]
            emitted = []
            for relative, value in sorted(ready, key=lambda item: item[0]):
                emitted.append(self._append_event(
                    record, relative, value["change"], value["metadata"], observed_at
                ))
                record.pending.pop(relative, None)
        if emitted and callable(record.on_events):
            try:
                record.on_events(record.watch_id, tuple(dict(item) for item in emitted))
            except Exception:
                # A UI/runtime listener must never terminate filesystem polling.
                pass

    def _run(self, record: _WatchRecord) -> None:
        while not record.stop_event.wait(record.interval_seconds):
            if not record.workspace.is_dir():
                record.stop_event.set()
                break
            try:
                self._observe(record)
            except Exception:
                # A transient permission or filesystem error must not crash the
                # workbench. The next bounded polling interval retries.
                continue
        with record.lock:
            record.stopped = True

    def start(
        self,
        interval_seconds: int = _DEFAULT_INTERVAL_SECONDS,
        on_events: Any = None,
    ) -> dict[str, Any]:
        owner, root = self._scope()
        if type(interval_seconds) is not int or not (
            _MIN_INTERVAL_SECONDS <= interval_seconds <= _MAX_INTERVAL_SECONDS
        ):
            raise ValueError(
                f"interval_seconds must be an integer from {_MIN_INTERVAL_SECONDS} to {_MAX_INTERVAL_SECONDS}"
            )
        baseline, truncated = self._snapshot(root)
        with self._lock:
            active = [
                item for item in self._records.values()
                if not item.stopped and item.thread and item.thread.is_alive()
            ]
            if len(active) >= _MAX_WATCHERS:
                raise RuntimeError(f"the limit of {_MAX_WATCHERS} active workspace watches has been reached")
            owned = [item for item in active if item.owner_session_id == owner]
            if len(owned) >= _MAX_WATCHERS_PER_CONVERSATION:
                raise RuntimeError(
                    f"a conversation may own at most {_MAX_WATCHERS_PER_CONVERSATION} active workspace watches"
                )
            record = _WatchRecord(
                watch_id=uuid.uuid4().hex,
                owner_session_id=owner,
                workspace=root,
                interval_seconds=interval_seconds,
                baseline=baseline,
                snapshot_truncated=truncated,
                on_events=on_events,
            )
            record.thread = threading.Thread(
                target=self._run,
                args=(record,),
                name=f"chimera-filewatch-{record.watch_id[:8]}",
                daemon=True,
            )
            self._records[record.watch_id] = record
            record.thread.start()
        return {
            "status": "completed",
            "watch_id": record.watch_id,
            "workspace": str(root),
            "interval_seconds": interval_seconds,
            "debounce_seconds": _DEBOUNCE_SECONDS,
            "initial_files_indexed": len(baseline),
            "initial_snapshot_truncated": truncated,
            "ignored_directories": sorted(_IGNORED_DIRECTORIES),
            "event_content": "metadata only; file contents are never read",
        }

    def _owned(self, watch_id: Any, owner: str, root: Path) -> _WatchRecord:
        if not isinstance(watch_id, str) or not watch_id.strip():
            raise ValueError("watch_id must be a non-empty string")
        with self._lock:
            record = self._records.get(watch_id)
        if record is None or record.owner_session_id != owner:
            raise PermissionError("unknown or unauthorized workspace watch")
        if record.workspace != root:
            raise PermissionError("workspace watch is bound to a different workspace")
        return record

    def poll(
        self,
        watch_id: Any,
        after_sequence: int = 0,
        max_events: int = _MAX_POLL_EVENTS,
        wait_seconds: int = _DEFAULT_WAIT_SECONDS,
    ) -> dict[str, Any]:
        owner, root = self._scope()
        record = self._owned(watch_id, owner, root)
        if type(after_sequence) is not int or after_sequence < 0:
            raise ValueError("after_sequence must be a non-negative integer")
        if type(max_events) is not int or not 1 <= max_events <= _MAX_POLL_EVENTS:
            raise ValueError(f"max_events must be between 1 and {_MAX_POLL_EVENTS}")
        if type(wait_seconds) is not int or not 0 <= wait_seconds <= _MAX_WAIT_SECONDS:
            raise ValueError(f"wait_seconds must be between 0 and {_MAX_WAIT_SECONDS}")
        if wait_seconds:
            deadline = time.monotonic() + wait_seconds
            while time.monotonic() < deadline:
                with record.lock:
                    if any(item["sequence"] > after_sequence for item in record.events):
                        break
                    if record.stopped:
                        break
                time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))
        with record.lock:
            events = [
                dict(item) for item in record.events
                if item["sequence"] > after_sequence
            ][:max_events]
            next_sequence = events[-1]["sequence"] if events else after_sequence
            return {
                "status": "completed",
                "watch_id": record.watch_id,
                "events": events,
                "count": len(events),
                "next_sequence": next_sequence,
                "more_events_available": bool(
                    record.events and record.events[-1]["sequence"] > next_sequence
                ),
                "events_dropped": after_sequence < record.dropped_through,
                "dropped_through_sequence": record.dropped_through,
                "watch_status": "stopped" if record.stopped else "running",
                "snapshot_truncated": record.snapshot_truncated,
                "scans_completed": record.scans,
            }

    def status(self, watch_id: Any) -> dict[str, Any]:
        owner, root = self._scope()
        record = self._owned(watch_id, owner, root)
        with record.lock:
            return {
                "status": "completed",
                "watch_id": record.watch_id,
                "watch_status": "stopped" if record.stopped else "running",
                "workspace": str(record.workspace),
                "interval_seconds": record.interval_seconds,
                "elapsed_seconds": round(time.monotonic() - record.created_at, 1),
                "scans_completed": record.scans,
                "queued_events": len(record.events),
                "pending_debounce_paths": len(record.pending),
                "snapshot_truncated": record.snapshot_truncated,
            }

    def stop(self, watch_id: Any) -> dict[str, Any]:
        owner, root = self._scope()
        record = self._owned(watch_id, owner, root)
        record.stop_event.set()
        if record.thread and record.thread is not threading.current_thread():
            record.thread.join(timeout=2)
        with record.lock:
            record.stopped = True
            record.pending.clear()
        return {
            "status": "completed" if not record.thread or not record.thread.is_alive() else "failed",
            "watch_id": record.watch_id,
            "watch_status": "stopped" if record.stopped else "stopping",
        }

    def close_all(self) -> None:
        with self._lock:
            records = list(self._records.values())
        for record in records:
            record.stop_event.set()
        for record in records:
            if record.thread and record.thread is not threading.current_thread():
                record.thread.join(timeout=2)
            with record.lock:
                record.stopped = True
                record.pending.clear()

    def remove(self, watch_id: str) -> None:
        with self._lock:
            self._records.pop(watch_id, None)


__all__ = ["WorkspaceFileWatcher"]


import atexit

from ..base import BaseApplicationConnector
from ..manifest import (
    ActionRiskLevel,
    ApplicationAction,
    ApplicationManifest,
    IntegrationSurface,
)


class FileWatcherConnector(BaseApplicationConnector):
    """Expose workspace watch lifecycle and queued changes as governed app tools."""

    def __init__(self):
        self.watcher = WorkspaceFileWatcher()
        self._event_callbacks: dict[str, Any] = {}
        self._callback_lock = threading.RLock()
        actions = [
            ApplicationAction(
                action_id="start",
                display_name="Watch Workspace Files",
                description=(
                    "Start a background, metadata-only polling watcher for the exact selected workspace. "
                    "It reports debounced created, modified and deleted paths without reading file contents. "
                    "Requires Build Mode operator approval."
                ),
                risk_level=ActionRiskLevel.LEVEL_3_PROTECTED,
                permission="filewatch.manage",
                arguments_schema={
                    "interval_seconds": {
                        "type": "integer",
                        "minimum": _MIN_INTERVAL_SECONDS,
                        "maximum": _MAX_INTERVAL_SECONDS,
                        "optional": True,
                        "default": _DEFAULT_INTERVAL_SECONDS,
                    }
                },
                expected_side_effects=["Starts a bounded background metadata watcher for the selected workspace"],
                reversibility="reversible",
                requires_approval=True,
            ),
            ApplicationAction(
                action_id="poll",
                display_name="Read Workspace Change Events",
                description=(
                    "Read queued metadata-only workspace changes for an owned watch. "
                    "Use returned relative paths with workspace.read_text or workspace.inspect_file for analysis."
                ),
                risk_level=ActionRiskLevel.LEVEL_0_OBSERVE,
                permission="filewatch.read",
                arguments_schema={
                    "watch_id": "string",
                    "after_sequence": {
                        "type": "integer",
                        "minimum": 0,
                        "optional": True,
                        "default": 0,
                    },
                    "max_events": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": _MAX_POLL_EVENTS,
                        "optional": True,
                        "default": _MAX_POLL_EVENTS,
                    },
                    "wait_seconds": {
                        "type": "integer",
                        "minimum": 0,
                        "maximum": _MAX_WAIT_SECONDS,
                        "optional": True,
                        "default": _DEFAULT_WAIT_SECONDS,
                    },
                },
            ),
            ApplicationAction(
                action_id="status",
                display_name="Workspace Watch Status",
                description="Inspect an owned workspace watch without changing its state.",
                risk_level=ActionRiskLevel.LEVEL_0_OBSERVE,
                permission="filewatch.read",
                arguments_schema={"watch_id": "string"},
            ),
            ApplicationAction(
                action_id="stop",
                display_name="Stop Workspace Watch",
                description="Stop a background metadata-only watch owned by the active conversation. Requires approval.",
                risk_level=ActionRiskLevel.LEVEL_3_PROTECTED,
                permission="filewatch.manage",
                arguments_schema={"watch_id": "string"},
                expected_side_effects=["Stops the background watcher thread"],
                reversibility="reversible",
                requires_approval=True,
            ),
        ]
        manifest = ApplicationManifest(
            application_id="filewatch",
            display_name="Workspace File Watcher",
            vendor="Chimera",
            connector_version="1.0.0",
            supported_surfaces=[IntegrationSurface.LOCAL_SERVICE],
            actions=actions,
            known_limitations=[
                "Polling uses metadata snapshots and may not observe changes that occur and disappear between scans.",
                "Only the exact selected workspace is watched; symlinks and Windows reparse points are not traversed.",
                "Common dependency, VCS, cache and build directories are excluded.",
                "No file contents are read by the watcher; the agent must use separately governed workspace read tools for analysis.",
                "Change notifications are queued for the agent to inspect; the watcher does not autonomously invoke a model.",
                "The event queue and active watches are in-memory and are cleared when Chimera exits.",
            ],
            preconditions=[
                "A valid workspace must be selected",
                "Build Mode and explicit approval are required to start or stop a watcher",
            ],
        )
        super().__init__(manifest)
        self.manifest.is_installed = True
        atexit.register(self.close_all)

    def set_event_callback(self, session_id: str, callback: Any) -> None:
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("watch callback requires a valid conversation ID")
        if not callable(callback):
            raise ValueError("watch callback must be callable")
        with self._callback_lock:
            self._event_callbacks[session_id] = callback

    def clear_event_callback(self, session_id: str) -> None:
        with self._callback_lock:
            self._event_callbacks.pop(session_id, None)

    @contextmanager
    def execution_context(self, session_id: str, workspace: Path | None) -> Iterator[None]:
        with self.watcher.execution_context(session_id, workspace):
            yield

    def discover(self) -> ApplicationManifest:
        self.manifest.is_installed = True
        self.manifest.metadata["watcher_backend"] = "stdlib_polling"
        self.manifest.metadata["content_access"] = "metadata_only"
        self.manifest.metadata["active_watches"] = sum(
            1 for item in self.watcher._records.values() if not item.stopped
        )
        return self.manifest

    def execute_action(
        self,
        action_id: str,
        arguments: dict[str, Any],
        approved: bool = False,
    ) -> dict[str, Any]:
        if not isinstance(arguments, dict):
            return {"status": "failed", "error": "file watcher arguments must be an object"}
        try:
            if action_id == "start":
                interval = arguments.get("interval_seconds", _DEFAULT_INTERVAL_SECONDS)
                if type(interval) is not int or not _MIN_INTERVAL_SECONDS <= interval <= _MAX_INTERVAL_SECONDS:
                    raise ValueError(
                        f"interval_seconds must be an integer from {_MIN_INTERVAL_SECONDS} to {_MAX_INTERVAL_SECONDS}"
                    )
                owner, root = self.watcher._scope()
                if not approved:
                    return {
                        "status": "awaiting_approval",
                        "permission": "filewatch.manage",
                        "workspace": str(root),
                        "interval_seconds": interval,
                        "event_content": "metadata only",
                        "automatic_model_calls": False,
                    }
                with self._callback_lock:
                    callback = self._event_callbacks.get(owner)
                return self.watcher.start(interval, on_events=callback)
            if action_id == "poll":
                return self.watcher.poll(
                    arguments.get("watch_id"),
                    after_sequence=arguments.get("after_sequence", 0),
                    max_events=arguments.get("max_events", _MAX_POLL_EVENTS),
                    wait_seconds=arguments.get("wait_seconds", _DEFAULT_WAIT_SECONDS),
                )
            if action_id == "status":
                return self.watcher.status(arguments.get("watch_id"))
            if action_id == "stop":
                owner, root = self.watcher._scope()
                record = self.watcher._owned(arguments.get("watch_id"), owner, root)
                if not approved:
                    return {
                        "status": "awaiting_approval",
                        "permission": "filewatch.manage",
                        "watch_id": record.watch_id,
                        "workspace": str(root),
                    }
                result = self.watcher.stop(record.watch_id)
                with self.watcher._lock:
                    still_active = any(
                        item.owner_session_id == owner and not item.stopped
                        for item in self.watcher._records.values()
                    )
                if not still_active:
                    self.clear_event_callback(owner)
                return result
            return {"status": "failed", "error": f"unknown file watcher action: {action_id}"}
        except Exception as exc:
            return {"status": "failed", "error": str(exc)}

    def close_all(self) -> None:
        self.watcher.close_all()
        with self._callback_lock:
            self._event_callbacks.clear()


__all__.append("FileWatcherConnector")
