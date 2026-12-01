from __future__ import annotations

import os
from pathlib import Path


import pytest

from chimera.agent_runtime import AgentRuntime, AgentSessionStore
from chimera.applications.connectors.filewatch_connector import (
    FileWatcherConnector,
    _MAX_EVENTS,
)
from chimera.applications.dispatch import (
    APPLICATION_READ_PERMISSIONS,
    application_tool_catalog,
)
from chimera.applications.registry import ApplicationRegistry
from chimera.builtin_capabilities import BUILTIN_CAPABILITIES
from chimera.capability_routing import _APPLICATION_HINTS
from chimera.providers.tool_schemas import openai_tool


@pytest.fixture
def watch_env(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    connector = FileWatcherConnector()
    return {
        "connector": connector,
        "workspace": workspace,
        "other": other,
        "tmp": tmp_path,
    }


def _context(connector, owner, workspace):
    return connector.execution_context(owner, workspace)


def _start(connector, workspace, *, owner="conversation-a", interval=30):
    with _context(connector, owner, workspace):
        return connector.execute_action(
            "start",
            {"interval_seconds": interval},
            approved=True,
        )


def _flush_after_debounce(connector, watch_id, created_at=100.0):
    record = connector.watcher._records[watch_id]
    connector.watcher._observe(record, now=created_at)
    connector.watcher._observe(record, now=created_at + 1.3)


def test_manifest_catalog_and_permissions_expose_governed_watch_lifecycle(watch_env):
    connector = watch_env["connector"]
    registry = ApplicationRegistry()
    registry.register(connector)
    catalog = {item["id"]: item for item in application_tool_catalog(registry)}

    assert "filewatch.read" in APPLICATION_READ_PERMISSIONS
    assert catalog["application.filewatch.poll"]["permission"] == "filewatch.read"
    assert catalog["application.filewatch.status"]["permission"] == "filewatch.read"
    assert catalog["application.filewatch.poll"]["requires_approval"] is False
    assert catalog["application.filewatch.status"]["requires_approval"] is False
    for action_id in ("start", "stop"):
        item = catalog[f"application.filewatch.{action_id}"]
        assert item["permission"] == "filewatch.manage"
        assert item["requires_approval"] is True
        assert item["risk_level"] == 3
    assert openai_tool(catalog["application.filewatch.poll"])["function"]["parameters"]["required"] == ["watch_id"]


def test_builtin_inventory_and_intent_routing_include_filewatch():
    by_id = {item["capability_id"]: item for item in BUILTIN_CAPABILITIES}
    assert "development.filewatch" in by_id
    assert by_id["development.filewatch"]["actions"] == (
        "application.filewatch.start",
        "application.filewatch.poll",
        "application.filewatch.status",
        "application.filewatch.stop",
    )
    assert "watch workspace" in _APPLICATION_HINTS["filewatch"]
    assert "monitor file changes" in _APPLICATION_HINTS["filewatch"]


def test_start_requires_approval_and_reports_exact_workspace(watch_env):
    connector = watch_env["connector"]
    with _context(connector, "conversation-a", watch_env["workspace"]):
        pending = connector.execute_action("start", {"interval_seconds": 4})
    assert pending["status"] == "awaiting_approval"
    assert pending["workspace"] == str(watch_env["workspace"].resolve())
    assert pending["permission"] == "filewatch.manage"
    assert pending["automatic_model_calls"] is False
    assert connector.watcher._records == {}


@pytest.mark.parametrize("interval", [0, 31, True, "3"])
def test_start_rejects_invalid_poll_intervals(watch_env, interval):
    connector = watch_env["connector"]
    with _context(connector, "conversation-a", watch_env["workspace"]):
        result = connector.execute_action(
            "start", {"interval_seconds": interval}, approved=True
        )
    assert result["status"] == "failed"
    assert "interval_seconds" in result["error"]
    connector.close_all()


def test_detects_debounced_created_modified_and_deleted_files(watch_env):
    connector = watch_env["connector"]
    started = _start(connector, watch_env["workspace"])
    watch_id = started["watch_id"]
    try:
        target = watch_env["workspace"] / "alpha.py"
        target.write_text("print('first')\n", encoding="utf-8")
        _flush_after_debounce(connector, watch_id, 100.0)

        target.write_text("print('second version')\n", encoding="utf-8")
        _flush_after_debounce(connector, watch_id, 102.0)

        target.unlink()
        _flush_after_debounce(connector, watch_id, 104.0)

        with _context(connector, "conversation-a", watch_env["workspace"]):
            result = connector.execute_action(
                "poll",
                {"watch_id": watch_id, "after_sequence": 0, "max_events": 20},
            )

        assert result["status"] == "completed"
        assert [(item["path"], item["change"]) for item in result["events"]] == [
            ("alpha.py", "created"),
            ("alpha.py", "modified"),
            ("alpha.py", "deleted"),
        ]
        assert all("content" not in item for item in result["events"])
        assert all("sha256" not in item for item in result["events"])
        assert result["next_sequence"] == 3
    finally:
        connector.close_all()


def test_ignores_generated_dependency_and_vcs_directories(watch_env):
    root = watch_env["workspace"]
    for directory in (".git", "node_modules", ".venv", "build", "dist", "__pycache__"):
        child = root / directory
        child.mkdir()
        (child / "generated.py").write_text("ignored", encoding="utf-8")
    visible = root / "src"
    visible.mkdir()
    (visible / "main.py").write_text("visible", encoding="utf-8")

    snapshot, truncated = watch_env["connector"].watcher._snapshot(root)
    assert sorted(snapshot) == ["src/main.py"]
    assert truncated is False


def test_does_not_follow_symlinks_outside_workspace(watch_env):
    outside = watch_env["tmp"] / "outside"
    outside.mkdir()
    secret = outside / "secret.txt"
    secret.write_text("not read", encoding="utf-8")
    link = watch_env["workspace"] / "external"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is unavailable on this runner")
    (watch_env["workspace"] / "inside.txt").write_text("ok", encoding="utf-8")

    snapshot, _ = watch_env["connector"].watcher._snapshot(watch_env["workspace"])
    assert "inside.txt" in snapshot
    assert not any("secret" in item for item in snapshot)
    assert not any(item.startswith("external/") for item in snapshot)


def test_watch_is_bound_to_owner_and_exact_workspace(watch_env):
    connector = watch_env["connector"]
    started = _start(connector, watch_env["workspace"])
    watch_id = started["watch_id"]
    try:
        with _context(connector, "conversation-b", watch_env["workspace"]):
            unauthorized = connector.execute_action("status", {"watch_id": watch_id})
        with _context(connector, "conversation-a", watch_env["other"]):
            wrong_workspace = connector.execute_action("status", {"watch_id": watch_id})

        assert unauthorized["status"] == "failed"
        assert "unauthorized" in unauthorized["error"]
        assert wrong_workspace["status"] == "failed"
        assert "different workspace" in wrong_workspace["error"]
    finally:
        connector.close_all()


def test_status_is_read_only_and_stop_requires_approval(watch_env):
    connector = watch_env["connector"]
    started = _start(connector, watch_env["workspace"])
    watch_id = started["watch_id"]
    try:
        with _context(connector, "conversation-a", watch_env["workspace"]):
            status = connector.execute_action("status", {"watch_id": watch_id})
            pending = connector.execute_action("stop", {"watch_id": watch_id})
        assert status["watch_status"] == "running"
        assert pending["status"] == "awaiting_approval"
        assert pending["permission"] == "filewatch.manage"
        assert connector.watcher._records[watch_id].thread.is_alive()

        with _context(connector, "conversation-a", watch_env["workspace"]):
            stopped = connector.execute_action(
                "stop", {"watch_id": watch_id}, approved=True
            )
        assert stopped["status"] == "completed"
        assert stopped["watch_status"] == "stopped"
    finally:
        connector.close_all()


def test_event_queue_is_bounded_and_reports_dropped_history(watch_env):
    connector = watch_env["connector"]
    started = _start(connector, watch_env["workspace"])
    watch_id = started["watch_id"]
    record = connector.watcher._records[watch_id]
    try:
        with record.lock:
            for index in range(_MAX_EVENTS + 10):
                connector.watcher._append_event(
                    record,
                    f"file-{index}.py",
                    "modified",
                    (index, index, index),
                    float(index),
                )
        with _context(connector, "conversation-a", watch_env["workspace"]):
            result = connector.execute_action(
                "poll",
                {"watch_id": watch_id, "after_sequence": 0, "max_events": 5},
            )
        assert result["events_dropped"] is True
        assert result["dropped_through_sequence"] == 10
        assert len(result["events"]) == 5
        assert result["next_sequence"] == 15
        assert result["more_events_available"] is True
    finally:
        connector.close_all()


def test_poll_validates_sequence_limits_and_wait_bounds(watch_env):
    connector = watch_env["connector"]
    started = _start(connector, watch_env["workspace"])
    watch_id = started["watch_id"]
    try:
        with _context(connector, "conversation-a", watch_env["workspace"]):
            bad_sequence = connector.execute_action(
                "poll", {"watch_id": watch_id, "after_sequence": -1}
            )
            bad_limit = connector.execute_action(
                "poll", {"watch_id": watch_id, "max_events": 101}
            )
            bad_wait = connector.execute_action(
                "poll", {"watch_id": watch_id, "wait_seconds": 6}
            )
        assert bad_sequence["status"] == "failed"
        assert bad_limit["status"] == "failed"
        assert bad_wait["status"] == "failed"
    finally:
        connector.close_all()


def test_global_and_per_conversation_watcher_limits(watch_env):
    connector = watch_env["connector"]
    started = _start(connector, watch_env["workspace"])
    try:
        # A conversation can own two watches but not a third.
        second = _start(connector, watch_env["workspace"], interval=30)
        assert second["status"] == "completed"
        with _context(connector, "conversation-a", watch_env["workspace"]):
            third = connector.execute_action("start", {}, approved=True)
        assert third["status"] == "failed"
        assert "at most 2" in third["error"]
    finally:
        connector.close_all()


def test_close_all_stops_background_threads(watch_env):
    connector = watch_env["connector"]
    started = _start(connector, watch_env["workspace"], interval=30)
    record = connector.watcher._records[started["watch_id"]]
    assert record.thread.is_alive()
    connector.close_all()
    assert not record.thread.is_alive()
    assert record.stopped is True



def test_runtime_receives_durable_metadata_only_change_events(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    connector = FileWatcherConnector()
    runtime = AgentRuntime(
        AgentSessionStore(tmp_path / "agent.db"),
        object(),
    )
    session_id = runtime.create_session(workspace=workspace, mode="plan")
    runtime._bind_filewatch_event_sink(connector, session_id)

    try:
        with _context(connector, session_id, workspace):
            started = connector.execute_action("start", {"interval_seconds": 30}, approved=True)
        watch_id = started["watch_id"]
        target = workspace / "changed.py"
        target.write_text("print('changed')\n", encoding="utf-8")
        record = connector.watcher._records[watch_id]
        connector.watcher._observe(record, now=200.0)
        connector.watcher._observe(record, now=201.3)

        events = runtime.store.events(session_id)
        change_events = [
            item for item in events
            if item.event_type == "workspace.watch.change_detected"
        ]
        assert len(change_events) == 1
        payload = change_events[0].payload
        assert payload["watch_id"] == watch_id
        assert payload["metadata_only"] is True
        assert payload["events"][0]["path"] == "changed.py"
        assert payload["events"][0]["change"] == "created"
        assert "content" not in payload["events"][0]
    finally:
        connector.close_all()


def test_filewatch_intent_is_reachable_through_application_routing(watch_env):
    from chimera.capability_routing import route_tool_catalog

    connector = watch_env["connector"]
    registry = ApplicationRegistry()
    registry.register(connector)
    catalog = {"tools": application_tool_catalog(registry)}
    routed = route_tool_catalog(catalog, "watch workspace for file changes")
    ids = {item["id"] for item in routed["tools"]}
    assert "filewatch" in routed["routing"]["matched_applications"]
    assert "application.filewatch.start" in ids
    assert "application.filewatch.poll" in ids
    assert "application.filewatch.stop" in ids
