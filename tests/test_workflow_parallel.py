from __future__ import annotations

import threading
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

from chimera.agent_runtime import AgentRuntime, AgentSessionStore
from chimera.task_execution import TaskStore
from chimera.workflow_engine import (
    RiskLevel,
    StepState,
    WorkflowPlan,
    WorkflowStep,
)
from chimera.workflow_integration import AgenticWorkflowOrchestrator


class NoInferenceProvider:
    def __init__(self):
        self.config = SimpleNamespace(model_path=None)


def _environment(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "main.py").write_text(
        "print('Chimera')\n", encoding="utf-8"
    )
    (workspace / "README.md").write_text(
        "Chimera workspace fixture\n", encoding="utf-8"
    )

    db_path = tmp_path / "chimera.db"
    store = AgentSessionStore(db_path)
    task_store = TaskStore(db_path)
    runtime = AgentRuntime(store, NoInferenceProvider())
    session_id = runtime.create_session(workspace=workspace, mode="build")
    task_id = task_store.create(
        session_id, "Inspect the workspace safely", mode="build"
    )
    task_store.transition(task_id, "running")
    runtime._tasks[session_id] = task_id
    orchestrator = AgenticWorkflowOrchestrator(runtime, task_store, workspace)
    return {
        "workspace": workspace,
        "store": store,
        "task_store": task_store,
        "runtime": runtime,
        "session_id": session_id,
        "task_id": task_id,
        "orchestrator": orchestrator,
    }


def _step(position, tool, arguments, *, permission="workspace.read",
          risk=RiskLevel.SAFE, approval=False, dependencies=None):
    return WorkflowStep(
        step_id=uuid.uuid4().hex,
        position=position,
        objective=f"Run {tool}",
        capability="workspace",
        tool=tool,
        arguments=arguments,
        dependencies=list(dependencies or []),
        expected_output=f"Result for {tool}",
        risk_level=risk,
        required_permissions=[permission],
        approval_required=approval,
        execution_state=StepState.PENDING,
    )


def _save_plan(env, steps):
    plan = WorkflowPlan(
        plan_id=uuid.uuid4().hex,
        task_id=env["task_id"],
        objective="Inspect independent workspace facts",
        steps=steps,
        created_at=datetime.now(timezone.utc).isoformat(),
    )
    env["orchestrator"].plan_store.save_plan(plan)
    return plan


def test_independent_workspace_reads_overlap_through_agent_runtime(tmp_path, monkeypatch):
    env = _environment(tmp_path)
    steps = [
        _step(0, "list_files", {"relative": ".", "recursive": True}),
        _step(1, "search_files", {"pattern": "*.py"}),
        _step(2, "search_text", {"query": "Chimera"}),
    ]
    plan = _save_plan(env, steps)

    original = env["runtime"].execute_workflow_tool
    lock = threading.Lock()
    active = 0
    max_active = 0
    overlap_observed = threading.Event()

    def overlapping_dispatch(*args, **kwargs):
        nonlocal active, max_active
        with lock:
            active += 1
            max_active = max(max_active, active)
            if active >= 2:
                overlap_observed.set()
        # Every invocation is durably persisted before the first worker is
        # submitted, and the batch-start audit record precedes tool dispatch.
        persisted = env["orchestrator"].plan_store.get_plan(plan.plan_id)
        assert all(
            step.execution_state == StepState.RUNNING and step.invocation_id
            for step in persisted.steps
        )
        timeline = env["orchestrator"].plan_store.list_events(plan.plan_id)
        assert any(
            event["event_type"] == "parallel.batch.started"
            for event in timeline
        )
        # Hold the first entrant briefly until a second worker reaches the
        # real AgentRuntime dispatch boundary. Sequential execution times out
        # here and is detected by the max_active assertion below.
        overlap_observed.wait(timeout=1.0)
        try:
            return original(*args, **kwargs)
        finally:
            with lock:
                active -= 1

    monkeypatch.setattr(
        env["runtime"], "execute_workflow_tool", overlapping_dispatch
    )

    status = env["orchestrator"]._execute_plan_sync(
        plan, env["session_id"]
    )

    assert status == "completed"
    assert max_active >= 2
    assert max_active <= 3
    assert all(step.execution_state == StepState.COMPLETED for step in plan.steps)
    assert all(step.verification_status == "verified" for step in plan.steps)

    runtime_events = env["store"].events(env["session_id"])
    sequences = [event.sequence for event in runtime_events]
    assert sequences == sorted(sequences)
    assert len(sequences) == len(set(sequences))
    completed_task_steps = [
        step for step in env["task_store"].steps(env["task_id"])
        if step["status"] == "completed"
    ]
    assert len(completed_task_steps) == 3

    timeline = env["orchestrator"].plan_store.list_events(plan.plan_id)
    batch_events = [
        event for event in timeline
        if event["event_type"].startswith("parallel.batch.")
    ]
    assert [event["event_type"] for event in batch_events] == [
        "parallel.batch.started",
        "parallel.batch.completed",
    ]
    assert batch_events[0]["payload"]["step_count"] == 3
    assert batch_events[0]["payload"]["max_workers"] == 3
    assert batch_events[1]["payload"]["outcomes"]["completed"] == 3
    # Audit events carry only IDs and bounded outcome counts, never arguments
    # or tool results.
    serialized = str(batch_events)
    assert "recursive" not in serialized
    assert "Chimera workspace fixture" not in serialized


def test_write_approval_is_a_serial_barrier_and_later_reads_do_not_run(
    tmp_path, monkeypatch
):
    env = _environment(tmp_path)
    first = _step(
        0, "list_files", {"relative": ".", "recursive": True}
    )
    write = _step(
        1,
        "create_file",
        {"path": "generated.txt", "content": "approved only"},
        permission="execution.write",
        risk=RiskLevel.LOW,
        approval=True,
    )
    later_read = _step(
        2, "search_files", {"pattern": "*.py"}
    )
    plan = _save_plan(env, [first, write, later_read])

    original = env["runtime"].execute_workflow_tool
    calls = []

    def capture_dispatch(session_id, tool_id, arguments, **kwargs):
        calls.append(tool_id)
        return original(session_id, tool_id, arguments, **kwargs)

    monkeypatch.setattr(
        env["runtime"], "execute_workflow_tool", capture_dispatch
    )

    status = env["orchestrator"]._execute_plan_sync(
        plan, env["session_id"]
    )

    assert status == "awaiting_approval"
    assert calls == ["workspace.list_files", "workspace.create_file"]
    assert first.execution_state == StepState.COMPLETED
    assert write.execution_state == StepState.AWAITING_APPROVAL
    assert later_read.execution_state == StepState.READY
    assert not (env["workspace"] / "generated.txt").exists()

    pending = env["store"].pending_tool(env["session_id"])
    assert pending is not None
    assert pending["tool"] == "workspace.create_file"
    timeline = env["orchestrator"].plan_store.list_events(plan.plan_id)
    assert not any(
        event["event_type"].startswith("parallel.batch.")
        for event in timeline
    )
