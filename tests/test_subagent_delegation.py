from __future__ import annotations

import json
from pathlib import Path

from chimera.agent_runtime import (
    AgentRuntime,
    AgentSessionStore,
    MAX_SUBAGENTS_PER_DELEGATION,
    MAX_SUBAGENTS_PER_TASK,
)
from chimera.task_execution import TaskStore


def test_parent_catalog_exposes_bounded_delegation_only_with_workspace(tmp_path):
    store = AgentSessionStore(tmp_path / "chimera.db")
    runtime = AgentRuntime(store, object())

    unscoped = runtime.create_session()
    assert "agent.delegate_tasks" not in {
        item["id"] for item in runtime._protocol_catalog(store.session(unscoped))["tools"]
    }

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    scoped = runtime.create_session(workspace, mode="build")
    tools = {
        item["id"]: item
        for item in runtime._protocol_catalog(store.session(scoped))["tools"]
    }
    assert "agent.delegate_tasks" in tools
    assert tools["agent.delegate_tasks"]["permission"] == "agent.progress"
    assert tools["agent.delegate_tasks"]["arguments"] == {
        "tasks": [{"objective": "string"}]
    }


def test_delegation_arguments_are_strictly_bounded_and_distinct():
    valid = {
        "tasks": [
            {"objective": "Inspect source imports and module structure."},
            {"objective": "Find tests covering the public API."},
        ]
    }
    AgentRuntime._validate_arguments("agent.delegate_tasks", valid)

    invalid = (
        {},
        {"tasks": []},
        {"tasks": [{"objective": "one"}, {"objective": "one"}]},
        {"tasks": [{"objective": "Inspect source imports."}, {"objective": " inspect   SOURCE imports. "}]},
        {"tasks": [{"objective": "Inspect source imports."}, {"objective": "Find tests."}, {"objective": "Check docs."}, {"objective": "Check config."}]},
        {"tasks": [{"objective": "Inspect source imports.", "mode": "build"}]},
        {"tasks": [{"objective": 42}]},
        {"tasks": [{"objective": " " * 10}]},
    )
    for arguments in invalid:
        try:
            AgentRuntime._validate_arguments("agent.delegate_tasks", arguments)
        except ValueError:
            pass
        else:
            raise AssertionError(f"invalid delegation payload accepted: {arguments!r}")


def test_registered_subagent_is_read_only_hidden_and_cannot_delegate(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "main.py").write_text("print('hello')\n", encoding="utf-8")

    store = AgentSessionStore(tmp_path / "chimera.db")
    task_store = TaskStore(store.db_path)
    runtime = AgentRuntime(store, object())
    parent_id = runtime.create_session(workspace, mode="build")
    parent_task_id = task_store.create(parent_id, "Inspect the application repository", mode="build")
    task_store.transition(parent_task_id, "running")

    child_id = store.create_session(workspace, model=None, mode="plan", title="Sub-agent 1")
    store.register_subagent(parent_id, child_id, parent_task_id, "delegation-1", 1)

    catalog = runtime._protocol_catalog(store.session(child_id))
    tool_ids = {item["id"] for item in catalog["tools"]}
    assert tool_ids.issubset({
        "workspace.list_files", "workspace.inspect_file", "workspace.search_files",
        "workspace.search_text", "workspace.read_text", "agent.todo_read", "agent.todo_write",
    })
    assert "workspace.create_file" not in tool_ids
    assert "computer.run_command" not in tool_ids
    assert "application.browser.list_tabs" not in tool_ids
    assert "agent.delegate_tasks" not in tool_ids
    assert runtime._messages_with_goal_context(child_id) == []

    visible = {item["session_id"] for item in store.list_sessions(workspace)}
    assert parent_id in visible
    assert child_id not in visible
    assert store.is_subagent(child_id) is True
    assert store.subagent_for_session(child_id)["parent_task_id"] == parent_task_id


def test_subagent_registration_rejects_build_mode_and_workspace_escape(tmp_path):
    first_workspace = tmp_path / "first"
    second_workspace = tmp_path / "second"
    first_workspace.mkdir()
    second_workspace.mkdir()

    store = AgentSessionStore(tmp_path / "chimera.db")
    task_store = TaskStore(store.db_path)
    parent = store.create_session(first_workspace, None, mode="build")
    parent_task = task_store.create(parent, "Inspect local source", mode="build")

    build_child = store.create_session(first_workspace, None, mode="build")
    try:
        store.register_subagent(parent, build_child, parent_task, "delegation-1", 1)
    except ValueError as exc:
        assert "Plan Mode" in str(exc)
    else:
        raise AssertionError("Build Mode child was accepted")

    escaped_child = store.create_session(second_workspace, None, mode="plan")
    try:
        store.register_subagent(parent, escaped_child, parent_task, "delegation-1", 1)
    except ValueError as exc:
        assert "match the existing parent workspace" in str(exc)
    else:
        raise AssertionError("cross-workspace child was accepted")


def test_runtime_delegates_isolated_subagents_and_blocks_fabricated_write_calls(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "main.py").write_text("print('hello')\n", encoding="utf-8")
    (workspace / "README.md").write_text("Chimera workspace fixture\n", encoding="utf-8")

    class DelegationProvider:
        def __init__(self):
            self.runtime = None
            self.parent_id = None
            self.parent_calls = 0
            self.child_calls = {}
            self.parent_payload = None
            self.child_catalogs = {}

        def decide(self, messages, catalog, session=None, cancel_event=None):
            session_id = session["session_id"]
            ids = {item["id"] for item in catalog["tools"]}
            if session_id == self.parent_id:
                self.parent_calls += 1
                if self.parent_calls == 1:
                    assert "agent.delegate_tasks" in ids
                    return {
                        "type": "tool_call",
                        "tool": "agent.delegate_tasks",
                        "arguments": {
                            "tasks": [
                                {"objective": "List the workspace source files and identify the main entry point."},
                                {"objective": "Try a forbidden write to verify delegated read-only enforcement."},
                            ]
                        },
                    }
                tool_messages = [
                    json.loads(item.content)
                    for item in messages
                    if item.role == "tool"
                ]
                self.parent_payload = next(
                    item["result"] for item in tool_messages
                    if item.get("tool") == "agent.delegate_tasks"
                )
                return {
                    "type": "message",
                    "content": "The delegated investigations are complete; I will combine their findings.",
                }

            child = self.runtime.store.subagent_for_session(session_id)
            assert child is not None
            self.child_catalogs[session_id] = ids
            call_number = self.child_calls.get(session_id, 0)
            self.child_calls[session_id] = call_number + 1

            if child["ordinal"] == 1 and call_number == 0:
                return {
                    "type": "tool_call",
                    "tool": "workspace.list_files",
                    "arguments": {"relative": ".", "recursive": False},
                }
            if child["ordinal"] == 2 and call_number == 0:
                return {
                    "type": "tool_call",
                    "tool": "workspace.create_file",
                    "arguments": {"path": "subagent-owned.txt", "content": "must be blocked"},
                }
            if child["ordinal"] == 2 and call_number == 1:
                blocked = [
                    json.loads(item.content)
                    for item in messages
                    if item.role == "tool"
                ]
                assert any(
                    item.get("tool") == "workspace.create_file"
                    and item.get("status") == "blocked"
                    for item in blocked
                )
                return {
                    "type": "message",
                    "content": "The attempted write was blocked by the delegated-agent policy.",
                }
            return {
                "type": "message",
                "content": "The workspace contains README.md and main.py; main.py is the entry point.",
            }

    provider = DelegationProvider()
    store = AgentSessionStore(tmp_path / "chimera.db")
    runtime = AgentRuntime(store, provider)
    parent_id = runtime.create_session(workspace, mode="build")
    provider.runtime = runtime
    provider.parent_id = parent_id

    result = runtime.send(parent_id, "Investigate this repository using independent sub-agents.")
    assert result["status"] == "completed"
    assert provider.parent_calls == 2
    assert provider.parent_payload["execution_mode"] == "read_only_plan"
    assert provider.parent_payload["delegation_status"] == "partial"
    assert provider.parent_payload["outcomes"]["completed"] == 1
    assert provider.parent_payload["outcomes"]["blocked"] == 1
    assert len(provider.parent_payload["tasks"]) == 2
    assert (workspace / "subagent-owned.txt").exists() is False

    children = [
        item for item in provider.parent_payload["tasks"]
    ]
    child_ids = {item["child_session_id"] for item in children}
    assert len(child_ids) == 2
    assert all(store.is_subagent(child_id) for child_id in child_ids)
    assert all(store.session(child_id)["mode"] == "plan" for child_id in child_ids)
    assert all(
        ids.issubset({
            "workspace.list_files", "workspace.inspect_file",
            "workspace.search_files", "workspace.search_text",
            "workspace.read_text", "agent.todo_read", "agent.todo_write",
        })
        for ids in provider.child_catalogs.values()
    )

    second_child = next(
        item for item in children
        if item["ordinal"] == 2
    )
    assert second_child["status"] == "blocked"
    assert second_child["unresolved_items"]
    assert any(item["tool"] == "workspace.create_file" for item in second_child["unresolved_items"])
    child_tool_messages = [
        json.loads(item.content)
        for item in store.messages(second_child["child_session_id"])
        if item.role == "tool"
    ]
    assert any(
        item.get("tool") == "workspace.create_file"
        and item.get("status") == "blocked"
        for item in child_tool_messages
    )
    assert not any(
        item.role == "user" and "Investigate this repository" in item.content
        for child_id in child_ids
        for item in store.messages(child_id)
    )

    parent_events = [event.event_type for event in store.events(parent_id)]
    assert "agent.delegation.started" in parent_events
    assert parent_events.count("agent.subtask.started") == 2
    assert "agent.delegation.completed" in parent_events
    assert store.subagent_count_for_task(runtime.task_store.latest_for_session(parent_id).task_id) == 2


def test_subagent_limit_is_bounded_per_parent_task():
    assert MAX_SUBAGENTS_PER_DELEGATION == 3
    assert MAX_SUBAGENTS_PER_TASK == 6


def test_parent_cancellation_cascades_to_running_subagents(tmp_path):
    import sqlite3
    import threading

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    store = AgentSessionStore(tmp_path / "chimera.db")
    task_store = TaskStore(store.db_path)
    runtime = AgentRuntime(store, object())
    parent_id = runtime.create_session(workspace, mode="build")
    parent_task_id = task_store.create(parent_id, "Inspect workspace", mode="build")
    task_store.transition(parent_task_id, "running")
    child_id = store.create_session(workspace, None, mode="plan")
    store.register_subagent(parent_id, child_id, parent_task_id, "delegation-cancel", 1)

    parent_cancel = threading.Event()
    child_cancel = threading.Event()
    runtime._cancel_events[parent_id] = parent_cancel
    runtime._cancel_events[child_id] = child_cancel
    with sqlite3.connect(store.db_path) as db:
        db.execute(
            "UPDATE agent_sessions SET state='reasoning' WHERE session_id IN (?,?)",
            (parent_id, child_id),
        )

    assert runtime.cancel(parent_id) is True
    assert parent_cancel.is_set()
    assert child_cancel.is_set()
    assert store.session(parent_id)["state"] == "cancelled"
    assert store.session(child_id)["state"] == "cancelled"
    assert store.subagent_for_session(child_id)["status"] == "cancelled"
    assert any(event.event_type == "turn.cancelled" for event in store.events(child_id))
