from __future__ import annotations

import pytest

from chimera.delegation import MAX_DELEGATIONS_PER_TASK, DelegationStore
from chimera.agent_runtime import AgentSessionStore
from chimera.task_execution import TaskStore


def _parent(tmp_path):
    db_path = tmp_path / "chimera.db"
    store = AgentSessionStore(db_path)
    tasks = TaskStore(db_path)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    parent_session = store.create_session(workspace, model=None, mode="build")
    parent_task = tasks.create(parent_session, "Parent inspection", mode="build")
    tasks.transition(parent_task, "running")
    return db_path, store, tasks, workspace, parent_session, parent_task


def test_delegation_reservation_is_bounded_per_parent_task(tmp_path):
    db_path, store, tasks, workspace, parent_session, parent_task = _parent(tmp_path)
    delegations = DelegationStore(db_path)

    created = [
        delegations.reserve(parent_task, parent_session, f"Inspect area {index}")
        for index in range(MAX_DELEGATIONS_PER_TASK)
    ]

    assert len(set(created)) == MAX_DELEGATIONS_PER_TASK
    with pytest.raises(ValueError, match="at most"):
        delegations.reserve(parent_task, parent_session, "One more child")


def test_delegation_requires_parent_task_ownership_and_active_state(tmp_path):
    db_path, store, tasks, workspace, parent_session, parent_task = _parent(tmp_path)
    other_session = store.create_session(workspace, model=None, mode="plan")
    delegations = DelegationStore(db_path)

    with pytest.raises(ValueError, match="does not belong"):
        delegations.reserve(parent_task, other_session, "Wrong parent")
    tasks.transition(parent_task, "paused")
    with pytest.raises(ValueError, match="active parent"):
        delegations.reserve(parent_task, parent_session, "Paused parent")


def test_child_attachment_requires_same_workspace_and_plan_mode(tmp_path):
    db_path, store, tasks, workspace, parent_session, parent_task = _parent(tmp_path)
    delegations = DelegationStore(db_path)
    delegation_id = delegations.reserve(parent_task, parent_session, "Inspect source files")

    other_workspace = tmp_path / "other"
    other_workspace.mkdir()
    wrong_session = store.create_session(other_workspace, model=None, mode="plan")
    wrong_task = tasks.create(wrong_session, "Wrong workspace", mode="plan")

    with pytest.raises(ValueError, match="exact parent workspace"):
        delegations.attach_child(delegation_id, wrong_session, wrong_task)


def test_child_session_is_permanently_marked_as_delegated(tmp_path):
    db_path, store, tasks, workspace, parent_session, parent_task = _parent(tmp_path)
    delegations = DelegationStore(db_path)
    delegation_id = delegations.reserve(parent_task, parent_session, "Inspect source files")
    child_session = store.create_session(workspace, model=None, mode="plan")
    child_task = tasks.create(child_session, "Inspect source files", mode="plan")

    attached = delegations.attach_child(delegation_id, child_session, child_task)

    assert attached["status"] == "running"
    assert delegations.is_child_session(child_session)
    assert delegations.running_children_for_parent_session(parent_session) == [child_session]
    assert delegations.get_for_parent(delegation_id, parent_task)["child_task_id"] == child_task
    assert delegations.get_for_parent(delegation_id, "different-task") is None


def test_delegation_outcomes_are_bounded_and_terminal(tmp_path):
    db_path, store, tasks, workspace, parent_session, parent_task = _parent(tmp_path)
    delegations = DelegationStore(db_path)
    delegation_id = delegations.reserve(parent_task, parent_session, "Inspect the workspace")
    assert delegations.finish(delegation_id, "failed", error="provider unavailable")
    assert not delegations.finish(delegation_id, "completed", summary="late result")
    item = delegations.get(delegation_id)
    assert item["status"] == "failed"
    assert item["error"] == "provider unavailable"
    assert item["completed_at"]
