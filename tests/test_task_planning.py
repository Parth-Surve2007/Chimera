from __future__ import annotations

import json

import pytest

from chimera.agent_runtime import AgentRuntime, AgentSessionStore
from chimera.task_planning import OutcomeTaskStore


def _steps():
    return [
        {
            "key": "inspect",
            "description": "Inspect the selected project files",
            "allowed_tools": ["workspace.list_files", "workspace.read_text"],
            "depends_on": [],
        },
        {
            "key": "summarize",
            "description": "Prepare the final project summary",
            "allowed_tools": ["workspace.create_artifact"],
            "depends_on": ["inspect"],
        },
    ]


def _create_task(store, tmp_path):
    session_id = "planning-conversation"
    task_id = store.create(session_id, "Inspect a project and prepare a report", mode="build")
    return task_id


def _completed_evidence(store, task_id, tool="workspace.list_files", verification_status="verified"):
    step_id = store.add_step(task_id, "Observed the selected project", tool, {})
    store.step_transition(
        step_id,
        "completed",
        result={"status": "completed", "files": ["main.py"]},
    )
    store.record_verification(task_id, step_id, {
        "status": verification_status,
        "verifier_id": "tests.synthetic_independent_inspection",
        "evidence": {"observed": "main.py"},
        "reason": None if verification_status == "verified" else "synthetic inspection did not prove the postcondition",
    })
    return step_id


def test_dependency_plan_persists_and_exposes_only_ready_steps(tmp_path):
    store = OutcomeTaskStore(tmp_path / "tasks.db")
    task_id = _create_task(store, tmp_path)

    result = store.write_plan(task_id, _steps(), "Inspect before creating a summary.")

    assert result["plan"]["version"] == 1
    assert result["ready_steps"] == ["inspect"]
    assert [item["step_key"] for item in result["plan"]["steps"]] == ["inspect", "summarize"]
    assert store.can_complete(task_id) is False


def test_plan_tool_gate_requires_one_active_step_and_enforces_allowlist(tmp_path):
    store = OutcomeTaskStore(tmp_path / "tasks.db")
    task_id = _create_task(store, tmp_path)
    store.write_plan(task_id, _steps())

    allowed, reason = store.plan_tool_allowed(task_id, "workspace.list_files")
    assert allowed is False
    assert "no single plan step" in reason

    store.update_plan_step(task_id, "inspect", "in_progress")
    assert store.plan_tool_allowed(task_id, "workspace.list_files")[0] is True
    denied, reason = store.plan_tool_allowed(task_id, "workspace.create_artifact")
    assert denied is False
    assert "outside active plan step inspect" in reason


def test_dependencies_and_evidence_gate_plan_completion(tmp_path):
    store = OutcomeTaskStore(tmp_path / "tasks.db")
    task_id = _create_task(store, tmp_path)
    store.write_plan(task_id, _steps())

    with pytest.raises(ValueError, match="dependencies remain"):
        store.update_plan_step(task_id, "summarize", "in_progress")

    store.update_plan_step(task_id, "inspect", "in_progress")
    with pytest.raises(ValueError, match="does not belong to this task"):
        store.update_plan_step(
            task_id,
            "inspect",
            "completed",
            evidence_step_ids=["not-a-real-tool-step"],
            note="The inspection succeeded and the requested project files were observed.",
        )

    evidence_id = _completed_evidence(store, task_id)
    updated = store.update_plan_step(
        task_id,
        "inspect",
        "completed",
        evidence_step_ids=[evidence_id],
        note="The selected project files were listed successfully and recorded.",
    )
    assert updated["ready_steps"] == ["summarize"]
    assert store.can_complete(task_id) is False

    store.update_plan_step(task_id, "summarize", "in_progress")
    report_evidence = _completed_evidence(store, task_id, "workspace.create_artifact")
    store.update_plan_step(
        task_id,
        "summarize",
        "completed",
        evidence_step_ids=[report_evidence],
        note="The final report artifact was created and its output was verified.",
    )
    assert store.can_complete(task_id) is True


def test_plan_completion_requires_latest_independent_verification(tmp_path):
    store = OutcomeTaskStore(tmp_path / "tasks.db")
    task_id = _create_task(store, tmp_path)
    store.write_plan(task_id, _steps())
    store.update_plan_step(task_id, "inspect", "in_progress")

    step_id = store.add_step(task_id, "List selected project files", "workspace.list_files", {})
    store.step_transition(step_id, "completed", result={"files": ["main.py"]})

    with pytest.raises(ValueError, match="lacks independent verification"):
        store.update_plan_step(
            task_id,
            "inspect",
            "completed",
            evidence_step_ids=[step_id],
            note="The project listing was complete and inspected.",
        )

    store.record_verification(task_id, step_id, {
        "status": "unknown",
        "verifier_id": "tests.inconclusive",
        "evidence": {"reason": "comparison unavailable"},
        "reason": "The observation could not be compared.",
    })
    with pytest.raises(ValueError, match="latest status: unknown"):
        store.update_plan_step(
            task_id,
            "inspect",
            "completed",
            evidence_step_ids=[step_id],
            note="The project listing was complete and inspected.",
        )

    store.record_verification(task_id, step_id, {
        "status": "verified",
        "verifier_id": "tests.fresh_readback",
        "evidence": {"file_list": ["main.py"]},
    })
    completed = store.update_plan_step(
        task_id,
        "inspect",
        "completed",
        evidence_step_ids=[step_id],
        note="The project listing was complete and independently inspected.",
    )
    assert completed["plan"]["steps"][0]["status"] == "completed"
    evidence = next(item for item in completed["execution_evidence"] if item["step_id"] == step_id)
    assert evidence["verification"]["status"] == "verified"


def test_read_plan_recovers_verification_after_journal_crash_window(tmp_path):
    store = OutcomeTaskStore(tmp_path / "tasks.db")
    task_id = _create_task(store, tmp_path)
    store.write_plan(task_id, _steps())
    store.update_plan_step(task_id, "inspect", "in_progress")
    step_id = store.add_step(task_id, "List selected project files", "workspace.list_files", {})
    store.step_transition(
        step_id,
        "completed",
        result={"status": "completed", "files": ["main.py"]},
        invocation_id="invocation-crash-window",
    )
    payload = {
        "tool": "workspace.list_files",
        "invocation_id": "invocation-crash-window",
        "status": "completed",
        "verification": {
            "status": "verified",
            "verifier_id": "tests.recovered_readback",
            "evidence": {"files": ["main.py"]},
        },
    }
    with __import__("sqlite3").connect(store.db_path) as db:
        store._event(db, task_id, "tool.completed", payload)
        db.execute(
            "INSERT INTO agent_task_processed_events VALUES(?,?)",
            ("runtime-event-already-processed", task_id),
        )

    # Simulate restart: runtime event was journalled, but verifier persistence
    # had not happened yet when the process exited.
    first = store.read_plan(task_id)
    evidence = next(item for item in first["execution_evidence"] if item["step_id"] == step_id)
    assert evidence["verification"]["status"] == "verified"
    first_id = evidence["verification"]["verification_id"]

    # Re-reading after recovery is idempotent and does not append duplicates.
    second = store.read_plan(task_id)
    recovered = next(item for item in second["execution_evidence"] if item["step_id"] == step_id)
    assert recovered["verification"]["verification_id"] == first_id
    with __import__("sqlite3").connect(store.db_path) as db:
        count = db.execute(
            "SELECT COUNT(*) FROM agent_task_verifications WHERE source_event_id IS NOT NULL"
        ).fetchone()[0]
    assert count == 1


def test_plan_rejects_unknown_dependencies_cycles_and_invalid_tools(tmp_path):
    store = OutcomeTaskStore(tmp_path / "tasks.db")
    task_id = _create_task(store, tmp_path)

    unknown = _steps()
    unknown[1]["depends_on"] = ["missing"]
    with pytest.raises(ValueError, match="unknown steps"):
        store.write_plan(task_id, unknown)

    cyclic = [
        {
            "key": "alpha",
            "description": "First dependent action",
            "allowed_tools": ["workspace.list_files"],
            "depends_on": ["beta"],
        },
        {
            "key": "beta",
            "description": "Second dependent action",
            "allowed_tools": ["workspace.list_files"],
            "depends_on": ["alpha"],
        },
    ]
    with pytest.raises(ValueError, match="cycle"):
        store.write_plan(task_id, cyclic)

    invalid_tool = _steps()
    invalid_tool[0]["allowed_tools"] = ["agent.todo_write"]
    with pytest.raises(ValueError, match="allowed_tools"):
        store.write_plan(task_id, invalid_tool)


def test_completed_plan_steps_are_immutable_and_preserved_across_replanning(tmp_path):
    store = OutcomeTaskStore(tmp_path / "tasks.db")
    task_id = _create_task(store, tmp_path)
    first = store.write_plan(task_id, _steps())
    store.update_plan_step(task_id, "inspect", "in_progress")
    evidence_id = _completed_evidence(store, task_id)
    store.update_plan_step(
        task_id,
        "inspect",
        "completed",
        evidence_step_ids=[evidence_id],
        note="The project inventory was read and its result was saved.",
    )

    changed = _steps()
    changed[0]["description"] = "Changed after the previous inspection"
    with pytest.raises(ValueError, match="cannot change settled step inspect"):
        store.write_plan(task_id, changed)

    removed = [{
        "key": "replacement",
        "description": "Replace the remaining unfinished work",
        "allowed_tools": ["workspace.list_files"],
        "depends_on": [],
    }]
    with pytest.raises(ValueError, match="cannot discard settled step inspect"):
        store.write_plan(task_id, removed)

    expanded = _steps() + [{
        "key": "verify",
        "description": "Verify the generated report",
        "allowed_tools": ["workspace.inspect_file"],
        "depends_on": ["summarize"],
    }]
    second = store.write_plan(task_id, expanded, "Add a final verification stage.")
    assert second["plan"]["version"] == 2
    inspect = next(item for item in second["plan"]["steps"] if item["step_key"] == "inspect")
    assert inspect["status"] == "completed"
    assert inspect["evidence_step_ids"] == [evidence_id]
    assert second["ready_steps"] == ["summarize"]
    assert first["plan"]["version"] == 1


def test_evidence_must_belong_to_the_same_task_and_an_allowed_tool(tmp_path):
    store = OutcomeTaskStore(tmp_path / "tasks.db")
    task_id = _create_task(store, tmp_path)
    other_task_id = store.create("another-conversation", "Other project", mode="build")
    store.write_plan(task_id, _steps())
    store.update_plan_step(task_id, "inspect", "in_progress")

    foreign_evidence = _completed_evidence(store, other_task_id)
    with pytest.raises(ValueError, match="does not belong to this task"):
        store.update_plan_step(
            task_id,
            "inspect",
            "completed",
            evidence_step_ids=[foreign_evidence],
            note="Evidence from another task must never be accepted here.",
        )

    wrong_tool = _completed_evidence(store, task_id, "workspace.search_text")
    with pytest.raises(ValueError, match="not allowed for plan step"):
        store.update_plan_step(
            task_id,
            "inspect",
            "completed",
            evidence_step_ids=[wrong_tool],
            note="The evidence tool does not match this plan step's allowed tools.",
        )


def test_plan_tool_events_do_not_pollute_real_execution_evidence(tmp_path):
    store = OutcomeTaskStore(tmp_path / "tasks.db")
    task_id = _create_task(store, tmp_path)
    store.write_plan(task_id, _steps())
    before = store.steps(task_id)

    for event_type in ("tool.call.requested", "tool.started", "tool.completed"):
        store.apply_runtime_event(
            task_id,
            f"runtime-{event_type}",
            event_type,
            {
                "tool": "agent.plan_write",
                "invocation_id": "plan-invocation",
                "status": "completed",
                "arguments": {"steps": _steps()},
                "data": {"status": "completed"},
            },
        )

    assert store.steps(task_id) == before


def test_agent_runtime_uses_plan_gate_and_requires_evidence_before_final_message(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "main.py").write_text("print('hello')\n", encoding="utf-8")

    class PlanFlowProvider:
        config = type("Config", (), {"model_path": "local.gguf"})()

        def __init__(self):
            self.runtime = None
            self.session_id = None
            self.calls = 0

        def decide(self, messages, catalog, session=None):
            self.calls += 1
            if self.calls == 1:
                return {
                    "type": "tool_call",
                    "tool": "agent.plan_write",
                    "arguments": {
                        "rationale": "Inspect project files before summarizing them.",
                        "steps": [{
                            "key": "inspect",
                            "description": "List the files in the selected workspace",
                            "allowed_tools": ["workspace.list_files"],
                            "depends_on": [],
                        }],
                    },
                }
            if self.calls == 2:
                # This must be blocked: the plan exists but no step is active.
                return {
                    "type": "tool_call",
                    "tool": "workspace.list_files",
                    "arguments": {"relative": ".", "recursive": True},
                }
            if self.calls == 3:
                return {
                    "type": "tool_call",
                    "tool": "agent.plan_step_update",
                    "arguments": {"step_key": "inspect", "status": "in_progress"},
                }
            if self.calls == 4:
                return {
                    "type": "tool_call",
                    "tool": "workspace.list_files",
                    "arguments": {"relative": ".", "recursive": True},
                }
            if self.calls == 5:
                return {"type": "tool_call", "tool": "agent.plan_read", "arguments": {}}
            if self.calls == 6:
                task_id = self.runtime._tasks[self.session_id]
                evidence = self.runtime.task_store.steps(task_id)[-1]["step_id"]
                return {
                    "type": "tool_call",
                    "tool": "agent.plan_step_update",
                    "arguments": {
                        "step_key": "inspect",
                        "status": "completed",
                        "evidence_step_ids": [evidence],
                        "note": "The workspace listing completed and main.py was observed.",
                    },
                }
            if self.calls == 7:
                return {
                    "type": "message",
                    "content": "I inspected the selected workspace and found main.py.",
                }
            raise AssertionError("unexpected extra model turn")

    provider = PlanFlowProvider()
    store = AgentSessionStore(tmp_path / "agent.db")
    runtime = AgentRuntime(store, provider)
    session_id = runtime.create_session(workspace, mode="plan")
    provider.runtime = runtime
    provider.session_id = session_id

    result = runtime.send(session_id, "Inspect this project and summarize its files.")

    assert result["status"] == "completed", result
    assert provider.calls == 7
    assert any(
        event.event_type == "tool.plan.blocked"
        for event in store.events(session_id)
    )
    task = runtime.task_store.latest_for_session(session_id)
    assert task is not None
    task_id = task.task_id
    plan = runtime.task_store.read_plan(task_id)["plan"]
    assert plan["steps"][0]["status"] == "completed"
    assert plan["steps"][0]["evidence_step_ids"]
    assert runtime.task_store.can_complete(task_id) is True


def test_model_cannot_finalize_while_plan_steps_remain_open(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    class Provider:
        config = type("Config", (), {"model_path": "local.gguf"})()

        def __init__(self):
            self.calls = 0
            self.runtime = None
            self.session_id = None

        def decide(self, messages, catalog, session=None):
            self.calls += 1
            if self.calls == 1:
                return {
                    "type": "tool_call",
                    "tool": "agent.plan_write",
                    "arguments": {"steps": [{
                        "key": "inspect",
                        "description": "Inspect the target project",
                        "allowed_tools": ["workspace.list_files"],
                        "depends_on": [],
                    }]},
                }
            return {"type": "message", "content": "Everything is done."}

    provider = Provider()
    store = AgentSessionStore(tmp_path / "agent.db")
    runtime = AgentRuntime(store, provider)
    session_id = runtime.create_session(workspace, mode="plan")
    provider.runtime = runtime
    provider.session_id = session_id

    result = runtime.send(session_id, "Inspect the project.")
    assert result["status"] == "failed"
    assert not any(
        item.role == "assistant" and item.content == "Everything is done."
        for item in store.messages(session_id)
    )
    assert any(
        event.event_type == "task.plan.completion.blocked"
        for event in store.events(session_id)
    )



def test_approval_revalidates_plan_before_protected_action_execution(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    class Provider:
        config = type("Config", (), {"model_path": "local.gguf"})()

        def __init__(self):
            self.calls = 0

        def decide(self, messages, catalog, session=None):
            self.calls += 1
            if self.calls == 1:
                return {
                    "type": "tool_call",
                    "tool": "agent.plan_write",
                    "arguments": {"steps": [{
                        "key": "create",
                        "description": "Create the approved report artifact",
                        "allowed_tools": ["workspace.create_artifact"],
                        "depends_on": [],
                    }]},
                }
            if self.calls == 2:
                return {
                    "type": "tool_call",
                    "tool": "agent.plan_step_update",
                    "arguments": {"step_key": "create", "status": "in_progress"},
                }
            return {
                "type": "tool_call",
                "tool": "workspace.create_artifact",
                "arguments": {"name": "report.md", "content": "report content"},
            }

    provider = Provider()
    store = AgentSessionStore(tmp_path / "agent.db")
    runtime = AgentRuntime(store, provider)
    session_id = runtime.create_session(workspace, mode="build")

    pending = runtime.send(session_id, "Create a report artifact.")
    assert pending["status"] == "awaiting_approval"
    task = runtime.task_store.latest_for_session(session_id)
    assert task is not None
    task_id = task.task_id

    # Simulate a replan or operator intervention while the approval card is open.
    runtime.task_store.update_plan_step(
        task_id,
        "create",
        "blocked",
        note="The target workspace changed while approval was pending.",
    )
    approved = runtime.approve_pending(session_id, True)

    assert approved["status"] == "blocked"
    assert "no single plan step" in approved["error"]
    assert store.pending_tool(session_id) is None
    assert not list(workspace.rglob("report.md"))
    assert any(
        event.event_type == "tool.plan.approval_blocked"
        for event in store.events(session_id)
    )


def test_plan_completion_rejects_pending_tool_evidence(tmp_path):
    store = OutcomeTaskStore(tmp_path / "tasks.db")
    task_id = _create_task(store, tmp_path)
    store.write_plan(task_id, [{
        "key": "create",
        "description": "Create the requested report",
        "allowed_tools": ["workspace.create_artifact"],
        "depends_on": [],
    }])
    store.update_plan_step(task_id, "create", "in_progress")
    pending_id = store.add_step(
        task_id,
        "Prepare report artifact",
        "workspace.create_artifact",
        {"name": "report.md"},
    )

    with pytest.raises(ValueError, match="not a successful completed tool execution"):
        store.update_plan_step(
            task_id,
            "create",
            "completed",
            evidence_step_ids=[pending_id],
            note="The report artifact was created and independently inspected.",
        )
