"""Governed multi-capability workflow orchestration.

Every workflow operation is dispatched through AgentRuntime. The orchestrator
never calls connector handlers or workspace tools directly.
"""
from __future__ import annotations

from .database import transaction
import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from concurrent.futures import ThreadPoolExecutor, as_completed

from .agent_runtime import AgentRuntime, _now
from .task_execution import TaskStore
from .workflow_engine import WorkflowPlan, WorkflowPlanStore, CapabilitySelector, WorkflowStep, StepState
from .workflow_planner import WorkflowPlanner
from .workflow_concurrency import MAX_PARALLEL_READS, select_parallel_safe_batch
from .result_verification import ResultVerifier
from .failure_recovery import FailureRecovery


class AgenticWorkflowOrchestrator:
    """Execute persisted dependency plans using AgentRuntime's governed dispatcher."""

    BINARY_EXTENSIONS = {
        ".exe", ".dll", ".so", ".dylib", ".elf", ".bin", ".o", ".a",
        ".lib", ".apk", ".dex", ".macho", ".zip", ".7z", ".tar", ".gz",
    }

    def __init__(self, agent_runtime: AgentRuntime, task_store: TaskStore, workspace: Path | None = None):
        self.agent_runtime = agent_runtime
        self.task_store = task_store
        self.workspace = Path(workspace).resolve() if workspace else None
        db_path = Path(agent_runtime.store.db_path).parent / "workflow_plans.db"
        self.plan_store = WorkflowPlanStore(db_path)
        self.capability_selector = CapabilitySelector()
        self.planner = WorkflowPlanner(self.capability_selector)
        self.verifier = ResultVerifier()
        self.recovery = FailureRecovery(max_retries=2, base_retry_delay=0.5)

    def recover_interrupted_workflows(self, limit: int = 250) -> list[dict[str, Any]]:
        """Reconcile plans left running by a previous desktop process.

        TaskStore's tool-start event is the side-effect boundary:
        - completed results are adopted only after result verification;
        - waiting approvals remain approvals;
        - requests with no tool-start record are safe to re-queue;
        - started-but-unfinished actions require operator inspection and are
          never replayed automatically.
        """
        reports: list[dict[str, Any]] = []
        plans = self.plan_store.list_plans(limit=limit, statuses={"running"})
        for plan in plans:
            task = self.task_store.get(plan.task_id)
            if task is None:
                for step in plan.steps:
                    if step.execution_state == StepState.RUNNING:
                        step.execution_state = StepState.RECOVERY_REQUIRED
                        step.error = "The durable task record is missing. The action outcome cannot be established; inspect the target before taking another action."
                plan.status = "recovery_required"
                self.plan_store.save_plan(plan)
                reports.append({"plan_id": plan.plan_id, "task_id": plan.task_id, "status": plan.status})
                continue

            if task.status not in {"completed", "failed", "cancelled"}:
                self.task_store.resume(plan.task_id)

            task_steps = self.task_store.steps(plan.task_id)
            steps_by_invocation = {
                item.get("invocation_id"): item
                for item in task_steps
                if item.get("invocation_id")
            }
            agent_events = self.agent_runtime.store.events(task.session_id)
            events_by_invocation: dict[str, list[Any]] = {}
            for event in agent_events:
                invocation = event.payload.get("invocation_id")
                if invocation:
                    events_by_invocation.setdefault(invocation, []).append(event)

            for step in plan.steps:
                if step.execution_state == StepState.READY:
                    # READY is written before _execute_step crosses the durable
                    # invocation boundary, so no external action has started.
                    step.execution_state = StepState.PENDING
                    step.error = "Recovered before invocation creation. This step is safe to re-evaluate."
                    continue
                if step.execution_state != StepState.RUNNING:
                    continue
                if not step.invocation_id:
                    step.execution_state = StepState.RECOVERY_REQUIRED
                    step.error = (
                        "This workflow step was running before invocation IDs were persisted. "
                        "Its side-effect outcome cannot be correlated safely; inspect the target "
                        "and verify the postcondition before deciding what to do next."
                    )
                    continue

                invocation_events = sorted(
                    events_by_invocation.get(step.invocation_id, []),
                    key=lambda item: item.sequence,
                )
                task_step = steps_by_invocation.get(step.invocation_id)
                pending_tool = self.agent_runtime.store.pending_tool(task.session_id)
                pending_matches = bool(
                    pending_tool
                    and pending_tool.get("invocation_id") == step.invocation_id
                )
                permission_event = next(
                    (item for item in reversed(invocation_events)
                     if item.event_type == "tool.permission.required"),
                    None,
                )
                start_event = next(
                    (item for item in reversed(invocation_events)
                     if item.event_type == "tool.started"),
                    None,
                )
                completed_event = next(
                    (item for item in reversed(invocation_events)
                     if item.event_type == "tool.completed"
                     and item.payload.get("status") == "completed"),
                    None,
                )
                failed_event = next(
                    (item for item in reversed(invocation_events)
                     if item.event_type in {"tool.failed", "tool.permission.denied"}),
                    None,
                )

                # A durable start event wins over a stale approval row: the
                # action was already approved and dispatched before the crash.
                if start_event is not None and pending_matches:
                    self.agent_runtime.store.clear_pending_tool(task.session_id)
                    pending_matches = False

                # Approval persistence may have succeeded immediately before a
                # crash that prevented the task-step projection from updating.
                # Restore it only when no tool-start event exists.
                if start_event is None and (pending_matches or permission_event is not None):
                    if not pending_matches and permission_event is not None:
                        payload = permission_event.payload
                        pending_tool_id = payload.get("tool")
                        pending_arguments = payload.get("arguments")
                        if isinstance(pending_tool_id, str) and isinstance(pending_arguments, dict):
                            self.agent_runtime.store.set_pending_tool(
                                task.session_id,
                                str(payload.get("turn_id") or plan.plan_id),
                                step.invocation_id,
                                pending_tool_id,
                                pending_arguments,
                            )
                            pending_matches = True
                    if pending_matches:
                        pending_tool = self.agent_runtime.store.pending_tool(task.session_id)
                        step.execution_state = StepState.AWAITING_APPROVAL
                        step.result_data = {
                            "tool": pending_tool["tool"],
                            "arguments": pending_tool["arguments"],
                            "invocation_id": step.invocation_id,
                        }
                        step.error = None
                        continue
                    step.execution_state = StepState.RECOVERY_REQUIRED
                    step.error = (
                        "An approval-required event exists, but the exact pending approval "
                        "could not be restored. Inspect the action before continuing."
                    )
                    continue

                # The original agent event log is authoritative for the external
                # start boundary. TaskStore is a projection and may lag a crash.
                if start_event is not None:
                    if completed_event is not None and completed_event.sequence > start_event.sequence:
                        data = completed_event.payload.get("data")
                        if data is not None:
                            result = {"status": "completed", "data": data}
                            verification = self.verifier.verify(
                                step.capability, step.tool or "", result, step.expected_output
                            )
                            if verification.status == "verified":
                                step.execution_state = StepState.COMPLETED
                                step.result_data = result
                                step.verification_status = verification.status
                                step.completed_at = completed_event.created_at or _now()
                                step.error = None
                                continue
                        step.execution_state = StepState.RECOVERY_REQUIRED
                        step.error = (
                            "The durable tool-completed event exists, but its result could not "
                            "be verified. Inspect the target before taking another action."
                        )
                        continue

                    if failed_event is not None and failed_event.sequence > start_event.sequence:
                        failure_payload = failed_event.payload
                        failure_status = failure_payload.get("status")
                        step.execution_state = (
                            StepState.BLOCKED if failure_status == "blocked" else StepState.FAILED
                        )
                        step.error = failure_payload.get("error") or "The tool runtime recorded a failure."
                        continue

                    step.execution_state = StepState.RECOVERY_REQUIRED
                    step.error = (
                        "The durable tool.started event exists, but no verified completion "
                        "or failure followed it. The side-effect outcome is unknown. Inspect "
                        "the target and verify the postcondition before taking another action."
                    )
                    continue

                # Older TaskStore resume markers remain fail-closed even when
                # the corresponding agent event is unavailable.
                task_error = (task_step or {}).get("error") or ""
                if "outcome is unknown" in task_error.casefold() or "interrupted after the action started" in task_error.casefold():
                    step.execution_state = StepState.RECOVERY_REQUIRED
                    step.error = task_error
                    continue

                if failed_event is not None:
                    failure_payload = failed_event.payload
                    failure_status = failure_payload.get("status")
                    step.execution_state = (
                        StepState.BLOCKED if failure_status == "blocked" else StepState.FAILED
                    )
                    step.error = failure_payload.get("error") or "The tool runtime rejected this action before it started."
                    continue

                if task_step is None or task_step.get("status") == "pending":
                    # A request with no durable tool.started event cannot have
                    # crossed the external side-effect boundary.
                    if task_step is not None:
                        self.task_store.step_transition(
                            task_step["step_id"],
                            "cancelled",
                            error="Recovered before tool.started; safe to create a new invocation.",
                            invocation_id=step.invocation_id,
                        )
                    step.execution_state = StepState.PENDING
                    step.invocation_id = None
                    step.error = "Recovered before tool.started. This step is safe to re-evaluate."
                    continue

                step.execution_state = StepState.RECOVERY_REQUIRED
                step.error = (
                    f"The task projection is '{task_step.get('status')}', but no matching "
                    "agent lifecycle event proves the outcome. Inspect the target before continuing."
                )

            states = {item.execution_state for item in plan.steps}
            if StepState.RECOVERY_REQUIRED in states:
                plan.status = "recovery_required"
                self.task_store.transition(plan.task_id, "blocked")
                session_state = "idle"
            elif StepState.AWAITING_APPROVAL in states:
                plan.status = "awaiting_approval"
                self.task_store.transition(plan.task_id, "waiting_approval")
                session_state = "awaiting_approval"
            elif StepState.FAILED in states:
                plan.status = "failed"
                self.task_store.transition(plan.task_id, "failed")
                session_state = "idle"
            elif StepState.BLOCKED in states:
                plan.status = "blocked"
                self.task_store.transition(plan.task_id, "blocked")
                session_state = "idle"
            elif states and states.issubset({StepState.COMPLETED}):
                plan.status = "completed"
                self.task_store.transition(plan.task_id, "completed")
                session_state = "idle"
            else:
                plan.status = "interrupted"
                self.task_store.transition(plan.task_id, "paused")
                session_state = "idle"

            with transaction(self.agent_runtime.store.db_path) as db:
                pending = db.execute(
                    "SELECT 1 FROM agent_pending_tools WHERE session_id=?",
                    (task.session_id,),
                ).fetchone()
                if pending and plan.status != "awaiting_approval":
                    # An unrelated approval belongs to the session. Do not
                    # overwrite that session's state while reconciling this plan.
                    pass
                else:
                    db.execute(
                        "UPDATE agent_sessions SET state=?,updated_at=? WHERE session_id=?",
                        (session_state, _now(), task.session_id),
                    )
            self.plan_store.save_plan(plan)
            reports.append({
                "plan_id": plan.plan_id,
                "task_id": plan.task_id,
                "status": plan.status,
                "reconciled_steps": sum(
                    item.execution_state in {
                        StepState.PENDING, StepState.AWAITING_APPROVAL,
                        StepState.COMPLETED, StepState.FAILED,
                        StepState.BLOCKED, StepState.RECOVERY_REQUIRED,
                    }
                    for item in plan.steps
                ),
                "step_count": len(plan.steps),
            })
        return reports

    def resume_interrupted_workflow(self, plan_id: str) -> dict[str, Any]:
        """Resume only steps proven not to have crossed the tool-start boundary."""
        plan = self.plan_store.get_plan(plan_id)
        if plan is None:
            raise KeyError("workflow plan not found")
        if plan.status != "interrupted":
            raise ValueError("only safely interrupted workflows can be resumed")
        if any(
            step.execution_state not in {StepState.PENDING, StepState.COMPLETED}
            for step in plan.steps
        ):
            raise ValueError("workflow contains unresolved steps and cannot be resumed automatically")
        task = self.task_store.get(plan.task_id)
        if task is None:
            raise KeyError("workflow task not found")
        session = self.agent_runtime.store.session(task.session_id)
        if not session:
            raise KeyError("workflow agent session not found")
        if self.agent_runtime.store.pending_tool(task.session_id):
            raise RuntimeError("this session already has an action awaiting approval")
        workspace_value = session.get("workspace")
        workspace = Path(workspace_value).expanduser().resolve() if workspace_value else None
        if workspace is None or not workspace.is_dir():
            raise ValueError("workflow requires its original, existing workspace")
        if self.workspace is not None and self.workspace != workspace:
            raise ValueError("workflow workspace does not match the persisted session workspace")
        self.workspace = workspace
        self.task_store.transition(plan.task_id, "running")
        self.agent_runtime._tasks[task.session_id] = plan.task_id
        with transaction(self.agent_runtime.store.db_path) as db:
            db.execute(
                "UPDATE agent_sessions SET state='reasoning',updated_at=? WHERE session_id=?",
                (_now(), task.session_id),
            )
        status = self._execute_plan_sync(plan, task.session_id)
        self._finish_task(task.session_id, plan.task_id, status)
        return {
            "status": status,
            "plan_id": plan.plan_id,
            "task_id": plan.task_id,
            "steps_executed": sum(item.execution_state == StepState.COMPLETED for item in plan.steps),
            "steps_total": len(plan.steps),
        }

    def reinspect_recovery_step(self, plan_id: str, step_id: str) -> dict[str, Any]:
        """Re-open a recovery target without re-dispatching its original tool call.

        When a durable completed event exists, its exact result is passed back
        through the current independent verifier. When only tool.started exists,
        only workspace creation actions with argument-defined postconditions are
        eligible for direct read-back. Everything else remains recovery_required.
        """
        import hashlib
        from .action_verification import VerificationResult

        plan = self.plan_store.get_plan(plan_id)
        if plan is None:
            raise KeyError("workflow plan not found")
        if plan.status != "recovery_required":
            raise ValueError("only recovery_required workflows can be re-inspected")
        step = next((item for item in plan.steps if item.step_id == step_id), None)
        if step is None:
            raise KeyError("workflow step not found")
        if step.execution_state != StepState.RECOVERY_REQUIRED:
            raise ValueError("workflow step is not awaiting recovery inspection")
        if not step.invocation_id:
            raise ValueError("recovery step has no invocation ID; its original action cannot be correlated")

        task = self.task_store.get(plan.task_id)
        if task is None:
            raise KeyError("workflow task not found")
        session = self.agent_runtime.store.session(task.session_id)
        if not session:
            raise KeyError("workflow agent session not found")

        events = [
            event for event in self.agent_runtime.store.events(task.session_id)
            if event.payload.get("invocation_id") == step.invocation_id
        ]
        starts = [event for event in events if event.event_type == "tool.started"]
        if len(starts) != 1:
            raise ValueError("recovery requires exactly one durable tool.started event for this invocation")
        start_event = starts[0]
        tool_id = start_event.payload.get("tool")
        arguments = start_event.payload.get("arguments")
        if not isinstance(tool_id, str) or not isinstance(arguments, dict):
            raise ValueError("the durable start event does not contain a usable tool and arguments object")

        completed_events = [
            event for event in events
            if event.event_type == "tool.completed"
            and event.sequence > start_event.sequence
            and event.payload.get("status") == "completed"
        ]
        if len(completed_events) > 1:
            raise ValueError("multiple completed results exist for this invocation; manual review is required")
        completed_event = completed_events[0] if completed_events else None
        if completed_event is not None and completed_event.payload.get("tool") not in (None, tool_id):
            raise ValueError("the completed result tool does not match the original started action")
        if completed_event is not None:
            data = completed_event.payload.get("data")
            source = "recorded_completion"
            if not isinstance(data, dict):
                data = {}
        else:
            data = {}
            source = "started_event_postcondition"
            direct_readback_tools = {
                "workspace.create_file",
                "workspace.create_artifact",
                "workspace.create_document",
                "workspace.create_pdf",
            }
            if tool_id not in direct_readback_tools:
                verification = VerificationResult(
                    "unknown",
                    "recovery.no_durable_result_contract",
                    {"tool": tool_id, "invocation_id": step.invocation_id},
                    "No completed result was recorded and this action has no argument-only recovery verifier. Inspect the target manually; the action will not be replayed.",
                )
            else:
                verification = None

        workspace_value = session.get("workspace")
        workspace = Path(workspace_value).expanduser().resolve() if workspace_value else None
        connector = None
        action_id = None
        connector_error = None
        if completed_event is not None and tool_id.startswith("application."):
            try:
                from .applications.registry import get_application_registry
                from .applications.dispatch import decode_tool_id

                decoded = decode_tool_id(tool_id)
                if not decoded:
                    raise ValueError("malformed application action ID")
                app_id, action_id = decoded
                connector = get_application_registry().get(app_id)
                if connector is None:
                    raise ValueError(f"application connector {app_id} is unavailable")
                manifest = connector.discover()
                if manifest is not None:
                    connector.manifest = manifest
                if not any(item.action_id == action_id for item in connector.manifest.actions):
                    raise ValueError("application action is no longer present in its manifest")
            except Exception as exc:
                connector_error = str(exc)[:300]

        if completed_event is not None or tool_id in {
            "workspace.create_file", "workspace.create_artifact",
            "workspace.create_document", "workspace.create_pdf",
        }:
            if connector_error:
                verification = VerificationResult(
                    "unknown", "recovery.connector_unavailable",
                    {"tool": tool_id}, connector_error,
                )
            else:
                verification = self.agent_runtime._verify_action_result(
                    task.session_id,
                    tool_id,
                    arguments,
                    "completed",
                    data,
                    workspace=workspace,
                    connector=connector,
                    action_id=action_id,
                )

        # Normalize connector outputs before persistence. The recovery journal
        # accepts only the three explicit verification states and bounded JSON data.
        if (
            verification.status not in {"verified", "failed", "unknown"}
            or not isinstance(verification.evidence, dict)
        ):
            verification = VerificationResult(
                "unknown", "recovery.invalid_verifier_result", {},
                "The independent verifier returned a malformed status or evidence object.",
            )
        else:
            verification = VerificationResult(
                verification.status,
                str(verification.verifier_id)[:128],
                verification.evidence,
                str(verification.reason)[:1000] if verification.reason is not None else None,
            )

        # Recovery must not duplicate unbounded tool results or connector evidence
        # into the plan snapshot. Oversized or malformed evidence stays unknown.
        try:
            data_json = json.dumps(
                data, sort_keys=True, ensure_ascii=False,
                separators=(",", ":"), default=str,
            ).encode("utf-8")
        except (TypeError, ValueError, RecursionError):
            data_json = b""
        if not data_json or len(data_json) > 512 * 1024:
            verification = VerificationResult(
                "unknown", "recovery.result_too_large",
                {"result_bytes": len(data_json)},
                "The durable action result is malformed or exceeds the bounded recovery record limit.",
            )
            data = {}

        try:
            evidence_json = json.dumps(
                verification.evidence, sort_keys=True, ensure_ascii=False,
                separators=(",", ":"), default=str,
            ).encode("utf-8")
        except (TypeError, ValueError, RecursionError):
            evidence_json = b""
        if not evidence_json or len(evidence_json) > 64 * 1024:
            verification = VerificationResult(
                "unknown", "recovery.evidence_too_large",
                {"evidence_bytes": len(evidence_json)},
                "Independent verification evidence is malformed or exceeds the bounded recovery record limit.",
            )
            evidence_json = json.dumps(
                verification.evidence, sort_keys=True, separators=(",", ":")
            ).encode("utf-8")
        else:
            # The persisted plan and TaskStore use strict JSON serialization.
            # Normalize connector evidence here so both stores receive the
            # exact same bounded, JSON-safe evidence object.
            verification = VerificationResult(
                verification.status,
                verification.verifier_id,
                json.loads(evidence_json.decode("utf-8")),
                verification.reason,
            )

        if verification.status == "verified" and completed_event is None:
            # Reconstruct only output facts independently observed from the
            # current target. Never pretend the interrupted tool returned them.
            data = {
                key: verification.evidence[key]
                for key in ("path", "bytes", "sha256", "page_count", "paragraph_count")
                if key in verification.evidence
            }
            if tool_id == "workspace.create_artifact":
                data["artifact"] = verification.evidence.get("path")
            data["recovered_postcondition"] = True

        verification_payload = verification.as_dict()
        evidence_sha256 = hashlib.sha256(evidence_json).hexdigest()
        evidence_data = {
            "status": "completed" if verification.status == "verified" else "reinspection",
            "data": data,
            "verification": verification_payload,
            "reinspection": {
                "source": source,
                "invocation_id": step.invocation_id,
                "replay_performed": False,
                "reinspected_at": _now(),
                "started_event_sequence": start_event.sequence,
                "completed_event_sequence": completed_event.sequence if completed_event else None,
            },
        }
        step.result_data = evidence_data
        step.verification_status = verification.status
        if verification.status == "verified":
            step.execution_state = StepState.COMPLETED
            step.completed_at = _now()
            step.error = None
        else:
            step.execution_state = StepState.RECOVERY_REQUIRED
            step.error = (verification.reason or "The current target could not be independently verified.")[:1000]

        task_step = next(
            (
                item for item in self.task_store.steps(plan.task_id)
                if item.get("invocation_id") == step.invocation_id
            ),
            None,
        )
        if task_step is not None:
            if verification.status == "verified":
                self.task_store.step_transition(
                    task_step["step_id"], "completed",
                    result=evidence_data, invocation_id=step.invocation_id,
                )
            else:
                self.task_store.step_transition(
                    task_step["step_id"], "blocked",
                    result=evidence_data, error=step.error,
                    invocation_id=step.invocation_id,
                )

        states = {item.execution_state for item in plan.steps}
        if StepState.RECOVERY_REQUIRED in states:
            plan.status = "recovery_required"
            self.task_store.transition(plan.task_id, "blocked")
            resume_available = False
        elif states.issubset({StepState.PENDING, StepState.COMPLETED}):
            if states and states == {StepState.COMPLETED}:
                plan.status = "completed"
                self.task_store.reconcile_completion(plan.task_id, "completed")
                resume_available = False
            else:
                plan.status = "interrupted"
                self.task_store.transition(plan.task_id, "paused")
                resume_available = True
        elif StepState.FAILED in states:
            plan.status = "failed"
            self.task_store.transition(plan.task_id, "failed")
            resume_available = False
        elif StepState.BLOCKED in states:
            plan.status = "blocked"
            self.task_store.transition(plan.task_id, "blocked")
            resume_available = False
        else:
            plan.status = "recovery_required"
            self.task_store.transition(plan.task_id, "blocked")
            resume_available = False

        with transaction(self.agent_runtime.store.db_path) as db:
            pending = db.execute(
                "SELECT 1 FROM agent_pending_tools WHERE session_id=?",
                (task.session_id,),
            ).fetchone()
            if not pending:
                db.execute(
                    "UPDATE agent_sessions SET state='idle',updated_at=? WHERE session_id=?",
                    (_now(), task.session_id),
                )

        self.plan_store.save_plan(plan, recovery_event={
            "step_id": step_id,
            "event_type": "step.reinspection",
            "payload": {
                "invocation_id": step.invocation_id,
                "source": source,
                "verification_status": verification.status,
                "verifier_id": verification.verifier_id[:128],
                "evidence_sha256": evidence_sha256,
                "started_event_sequence": start_event.sequence,
                "completed_event_sequence": completed_event.sequence if completed_event else None,
            },
        })
        return {
            "status": verification.status,
            "plan_id": plan_id,
            "step_id": step_id,
            "invocation_id": step.invocation_id,
            "verification": verification_payload,
            "plan_status": plan.status,
            "resume_available": resume_available,
            "replay_performed": False,
            "next_action": (
                "Explicitly resume this safely interrupted workflow."
                if resume_available else
                "Keep this action blocked and inspect it manually before making another decision."
            ),
        }

    def record_recovery_inspection(
        self,
        plan_id: str,
        step_id: str,
        *,
        decision: str,
        operator_note: str,
    ) -> dict[str, Any]:
        """Retire an uncertain invocation only after an explicit operator confirmation.

        This records a human inspection; it does not mark the old action verified.
        A retry becomes eligible for a separate explicit resume call and receives
        a fresh invocation ID through the normal workflow dispatcher.
        """
        import hashlib

        if decision != "confirm_not_applied":
            raise ValueError("decision must be confirm_not_applied")
        if not isinstance(operator_note, str) or not 20 <= len(operator_note.strip()) <= 1000:
            raise ValueError("operator_note must contain 20 to 1000 non-whitespace characters")

        plan = self.plan_store.get_plan(plan_id)
        if plan is None:
            raise KeyError("workflow plan not found")
        if plan.status != "recovery_required":
            raise ValueError("only recovery_required workflows accept operator inspection decisions")
        step = next((item for item in plan.steps if item.step_id == step_id), None)
        if step is None:
            raise KeyError("workflow step not found")
        if step.execution_state != StepState.RECOVERY_REQUIRED or not step.invocation_id:
            raise ValueError("workflow step has no unresolved invocation to retire")
        if not isinstance(step.result_data, dict) or not isinstance(step.result_data.get("reinspection"), dict):
            raise ValueError("run reinspect_recovery_step before recording an operator decision")
        reinspection = step.result_data["reinspection"]
        if reinspection.get("invocation_id") != step.invocation_id:
            raise ValueError("the saved reinspection belongs to a different invocation")
        try:
            reinspected_at = datetime.fromisoformat(str(reinspection.get("reinspected_at")))
        except (TypeError, ValueError):
            raise ValueError("the saved reinspection has no valid timestamp")
        age_seconds = (datetime.now(timezone.utc) - reinspected_at.astimezone(timezone.utc)).total_seconds()
        if not 0 <= age_seconds <= 600:
            raise ValueError("the target inspection is older than ten minutes; re-inspect before deciding")
        if step.verification_status not in {"failed", "unknown"}:
            raise ValueError("only failed or unknown reinspection results can be referred for operator review")

        task = self.task_store.get(plan.task_id)
        if task is None:
            raise KeyError("workflow task not found")
        events = [
            event for event in self.agent_runtime.store.events(task.session_id)
            if event.payload.get("invocation_id") == step.invocation_id
        ]
        starts = [event for event in events if event.event_type == "tool.started"]
        if len(starts) != 1:
            raise ValueError("the original invocation cannot be uniquely correlated")
        start_event = starts[0]
        completed = [
            event for event in events
            if event.event_type == "tool.completed"
            and event.sequence > start_event.sequence
            and event.payload.get("status") == "completed"
        ]
        if completed:
            raise ValueError("an invocation with a durable completed result cannot be manually reset as not applied")

        previous_invocation = step.invocation_id
        reinspection_status = step.verification_status
        note = operator_note.strip()
        note_digest = hashlib.sha256(note.encode("utf-8")).hexdigest()
        task_step = next(
            (
                item for item in self.task_store.steps(plan.task_id)
                if item.get("invocation_id") == previous_invocation
            ),
            None,
        )
        if task_step is not None:
            self.task_store.step_transition(
                task_step["step_id"], "cancelled",
                error="Retired after the operator explicitly confirmed the interrupted action was not applied.",
                invocation_id=previous_invocation,
            )

        step.execution_state = StepState.PENDING
        step.invocation_id = None
        step.result_data = None
        step.verification_status = "unknown"
        step.started_at = None
        step.completed_at = None
        step.error = (
            "Operator inspected the target and explicitly confirmed the prior action was not applied. "
            "A new invocation may be created only by explicitly resuming this workflow."
        )

        states = {item.execution_state for item in plan.steps}
        if states.issubset({StepState.PENDING, StepState.COMPLETED}):
            plan.status = "interrupted"
            task_status = "paused"
            resume_available = True
        else:
            plan.status = "recovery_required"
            task_status = "blocked"
            resume_available = False
        self.task_store.transition(plan.task_id, task_status)
        with transaction(self.agent_runtime.store.db_path) as db:
            pending = db.execute(
                "SELECT 1 FROM agent_pending_tools WHERE session_id=?",
                (task.session_id,),
            ).fetchone()
            if not pending:
                db.execute(
                    "UPDATE agent_sessions SET state='idle',updated_at=? WHERE session_id=?",
                    (_now(), task.session_id),
                )

        self.plan_store.save_plan(plan, recovery_event={
            "step_id": step_id,
            "event_type": "step.recovery.operator_decision",
            "payload": {
                "invocation_id": previous_invocation,
                "decision": decision,
                "note_sha256": note_digest,
                "note_length": len(note),
                "verification_status": reinspection_status,
            },
        })
        return {
            "status": "retry_authorized" if resume_available else "recovery_required",
            "plan_id": plan_id,
            "step_id": step_id,
            "retired_invocation_id": previous_invocation,
            "plan_status": plan.status,
            "resume_available": resume_available,
            "replay_performed": False,
            "note_content_persisted": False,
            "note_sha256": note_digest,
            "next_action": (
                "Explicitly resume the workflow to create a fresh invocation."
                if resume_available else
                "Other recovery-required steps remain blocked and must be inspected separately."
            ),
        }

    def execute_objective(self, session_id: str, objective: str, mode: str | None = None) -> dict[str, Any]:
        session = self.agent_runtime.store.session(session_id)
        if not session:
            raise KeyError("agent session not found")
        if not isinstance(objective, str) or not objective.strip():
            raise ValueError("workflow objective must be non-empty")
        if self.agent_runtime.store.pending_tool(session_id):
            raise RuntimeError("this session already has an action awaiting approval")

        session_workspace = Path(session["workspace"]).resolve() if session.get("workspace") else None
        if self.workspace is None:
            self.workspace = session_workspace
        if self.workspace is None or not self.workspace.is_dir() or session_workspace != self.workspace:
            raise ValueError("workflow requires the session's existing, validated workspace")
        active_mode = session.get("mode", "plan")
        if mode is not None and mode != active_mode:
            raise ValueError("workflow mode must match the active session mode")

        task_id = self.task_store.create(
            session_id, objective.strip(), mode=active_mode,
            provider=None, model=session.get("model"),
        )
        self.task_store.transition(task_id, "running")
        self.agent_runtime._tasks[session_id] = task_id
        try:
            plan = self.planner.create_plan(
                task_id=task_id, objective=objective.strip(),
                workspace=self.workspace, mode=active_mode,
            )
            self.plan_store.save_plan(plan)
        except Exception:
            self.task_store.transition(task_id, "failed")
            self.agent_runtime._tasks.pop(session_id, None)
            raise
        self.agent_runtime._record(session_id, "workflow.created", {
            "plan_id": plan.plan_id, "task_id": task_id, "objective": objective.strip(),
        })

        status = self._execute_plan_sync(plan, session_id)
        self._finish_task(session_id, task_id, status)
        return {
            "status": status, "plan_id": plan.plan_id, "task_id": task_id,
            "steps_executed": sum(step.execution_state == StepState.COMPLETED for step in plan.steps),
            "steps_total": len(plan.steps),
            "pending_step": next((step.step_id for step in plan.steps if step.execution_state == StepState.AWAITING_APPROVAL), None),
            "step_summary": [
                f"{step.position}:{step.tool}:{step.execution_state.value}:{(step.error or '')[:200]}"
                for step in plan.steps
            ],
            "step_results": [
                {
                    "step_id": step.step_id,
                    "position": step.position,
                    "tool": step.tool,
                    "status": step.execution_state.value,
                    "error": step.error,
                    "verification_status": step.verification_status,
                }
                for step in plan.steps
            ],
        }

    def _finish_task(self, session_id: str, task_id: str, status: str) -> None:
        task_state = {
            "completed": "completed",
            "failed": "failed",
            "blocked": "blocked",
            "cancelled": "cancelled",
            "awaiting_approval": "waiting_approval",
            "recovery_required": "blocked",
            "interrupted": "paused",
        }.get(status, "blocked")
        self.task_store.transition(task_id, task_state)
        if status != "awaiting_approval":
            session_state = "idle" if status in {"completed", "blocked", "failed", "cancelled", "recovery_required", "interrupted"} else status
            with transaction(self.agent_runtime.store.db_path) as db:
                db.execute("UPDATE agent_sessions SET state=?,updated_at=? WHERE session_id=?", (session_state, _now(), session_id))
            self.agent_runtime._tasks.pop(session_id, None)

    def _execute_plan_sync(self, plan: WorkflowPlan, session_id: str) -> str:
        plan.status = "running"
        self.plan_store.save_plan(plan)
        while True:
            if session_id in self.agent_runtime._cancelled:
                self.agent_runtime._cancelled.discard(session_id)
                plan.status = "cancelled"
                self.plan_store.save_plan(plan)
                return "cancelled"
            if any(step.execution_state == StepState.AWAITING_APPROVAL for step in plan.steps):
                plan.status = "awaiting_approval"
                self.plan_store.save_plan(plan)
                return "awaiting_approval"

            ready_steps = self._find_ready_steps(plan)
            if ready_steps:
                batch = select_parallel_safe_batch(ready_steps)
                if len(batch) >= 2:
                    self._execute_parallel_read_batch(batch, plan, session_id)
                else:
                    self._execute_step(ready_steps[0], plan, session_id)
                continue

            states = {item.execution_state for item in plan.steps}
            if states and states.issubset({StepState.COMPLETED}):
                plan.status = "completed"
                self.plan_store.save_plan(plan)
                return "completed"
            if StepState.AWAITING_APPROVAL in states:
                plan.status = "awaiting_approval"
                self.plan_store.save_plan(plan)
                return "awaiting_approval"
            if StepState.RECOVERY_REQUIRED in states:
                plan.status = "recovery_required"
                self.plan_store.save_plan(plan)
                return "recovery_required"
            if StepState.FAILED in states:
                plan.status = "failed"
                self.plan_store.save_plan(plan)
                return "failed"
            if StepState.CANCELLED in states:
                plan.status = "cancelled"
                self.plan_store.save_plan(plan)
                return "cancelled"
            plan.status = "blocked"
            self.plan_store.save_plan(plan)
            return "blocked"

    def _find_ready_steps(self, plan: WorkflowPlan) -> list[WorkflowStep]:
        """Mark every currently runnable step READY, preserving dependency barriers."""
        by_id = {step.step_id: step for step in plan.steps}
        ready: list[WorkflowStep] = []
        changed = False
        for step in plan.steps:
            if step.execution_state == StepState.READY:
                ready.append(step)
                continue
            if step.execution_state != StepState.PENDING:
                continue
            dependencies = [by_id.get(dep.step_id) for dep in step.dependencies]
            if any(dep is None for dep in dependencies):
                step.execution_state = StepState.BLOCKED
                step.error = "workflow dependency references an unknown step"
                changed = True
                continue
            failed = next(
                (
                    dep for dep in dependencies
                    if dep.execution_state in {
                        StepState.FAILED, StepState.BLOCKED,
                        StepState.RECOVERY_REQUIRED, StepState.CANCELLED,
                    }
                ),
                None,
            )
            if failed:
                step.execution_state = StepState.BLOCKED
                step.error = f"dependency {failed.step_id} did not complete"
                changed = True
                continue
            if all(dep.execution_state == StepState.COMPLETED for dep in dependencies):
                step.execution_state = StepState.READY
                ready.append(step)
                changed = True
        if changed:
            self.plan_store.save_plan(plan)
        return sorted(ready, key=lambda step: step.position)

    def _execute_parallel_read_batch(
        self,
        batch: list[WorkflowStep],
        plan: WorkflowPlan,
        session_id: str,
    ) -> None:
        """Run only independent, allowlisted workspace reads in a bounded pool."""
        if len(batch) < 2 or len(batch) > MAX_PARALLEL_READS:
            raise ValueError("parallel workflow batch size is outside the supported bound")
        # Recheck policy at the dispatch boundary. The selector is not an
        # authorization mechanism and callers cannot bypass this validation.
        if batch != select_parallel_safe_batch(batch):
            raise ValueError("parallel workflow batch failed the read-only safety policy")

        prepared = []
        for step in batch:
            arguments = self._resolve_arguments(step, plan)
            tool_id = self._tool_id(step)
            invocation_id = f"wf:{plan.plan_id}:{step.step_id}:{uuid.uuid4().hex}"
            prepared.append({
                "step": step,
                "arguments": arguments,
                "tool_id": tool_id,
                "invocation_id": invocation_id,
            })

        # Persist every invocation boundary before submitting any worker. If the
        # process dies mid-batch, existing recovery reconciliation will inspect
        # each invocation independently and never replay an uncertain action.
        for item in prepared:
            step = item["step"]
            step.invocation_id = item["invocation_id"]
            step.execution_state = StepState.RUNNING
            step.started_at = datetime.now(timezone.utc).isoformat()
        self.plan_store.save_plan(plan)
        max_workers = min(MAX_PARALLEL_READS, len(prepared))
        step_ids = [item["step"].step_id for item in prepared]
        self.plan_store.record_parallel_event(
            plan.plan_id, "parallel.batch.started", step_ids, max_workers
        )

        outcomes = {
            "completed": 0,
            "failed": 0,
            "blocked": 0,
            "cancelled": 0,
            "awaiting_approval": 0,
            "retry_pending": 0,
        }

        def invoke(item: dict[str, Any]) -> dict[str, Any]:
            return self.agent_runtime.execute_workflow_tool(
                session_id,
                item["tool_id"],
                item["arguments"],
                plan_id=plan.plan_id,
                invocation_id=item["invocation_id"],
                approved=False,
            )

        with ThreadPoolExecutor(
            max_workers=max_workers,
            thread_name_prefix="chimera-workflow-read",
        ) as executor:
            futures = {executor.submit(invoke, item): item for item in prepared}
            for future in as_completed(futures):
                item = futures[future]
                step = item["step"]
                try:
                    result = future.result()
                    result_status = result.get("status") if isinstance(result, dict) else None
                    if result_status == "awaiting_approval":
                        step.execution_state = StepState.AWAITING_APPROVAL
                        step.result_data = {
                            "tool": item["tool_id"],
                            "arguments": item["arguments"],
                            "invocation_id": item["invocation_id"],
                        }
                        outcomes["awaiting_approval"] += 1
                        continue
                    if result_status == "blocked":
                        step.execution_state = StepState.BLOCKED
                        step.error = (
                            result.get("error") if isinstance(result, dict) else None
                        ) or "read-only workflow operation was blocked by policy"
                        outcomes["blocked"] += 1
                        continue
                    if result_status != "completed":
                        raise RuntimeError(
                            (result.get("error") if isinstance(result, dict) else None)
                            or f"tool returned {result_status}"
                        )
                    verification = self.verifier.verify(
                        step.capability, step.tool or "", result, step.expected_output
                    )
                    if verification.status == "failed":
                        raise RuntimeError(
                            verification.reason or "result verification failed"
                        )
                    step.execution_state = StepState.COMPLETED
                    step.result_data = result
                    step.verification_status = verification.status
                    step.completed_at = datetime.now(timezone.utc).isoformat()
                    outcomes["completed"] += 1
                except InterruptedError as exc:
                    step.execution_state = StepState.CANCELLED
                    step.error = str(exc)
                    outcomes["cancelled"] += 1
                except Exception as exc:
                    failure = self.recovery.analyze_failure(
                        step.capability, step.tool or "", str(exc), step.retry_count
                    )
                    if failure.can_retry and step.retry_count < failure.max_retries:
                        step.retry_count += 1
                        step.execution_state = StepState.PENDING
                        step.error = str(exc)
                        outcomes["retry_pending"] += 1
                    else:
                        step.execution_state = StepState.FAILED
                        step.error = str(exc)
                        outcomes["failed"] += 1

        self.plan_store.save_plan(plan)
        self.plan_store.record_parallel_event(
            plan.plan_id,
            "parallel.batch.completed",
            step_ids,
            max_workers,
            counts=outcomes,
        )

    def _find_next_ready_step(self, plan: WorkflowPlan) -> WorkflowStep | None:
        by_id = {step.step_id: step for step in plan.steps}
        for step in plan.steps:
            if step.execution_state != StepState.PENDING:
                continue
            dependencies = [by_id.get(dep.step_id) for dep in step.dependencies]
            if any(dep is None for dep in dependencies):
                step.execution_state = StepState.BLOCKED
                step.error = "workflow dependency references an unknown step"
                self.plan_store.save_plan(plan)
                continue
            failed = next((dep for dep in dependencies if dep.execution_state in {StepState.FAILED, StepState.BLOCKED, StepState.RECOVERY_REQUIRED, StepState.CANCELLED}), None)
            if failed:
                step.execution_state = StepState.BLOCKED
                step.error = f"dependency {failed.step_id} did not complete"
                self.plan_store.save_plan(plan)
                continue
            if all(dep.execution_state == StepState.COMPLETED for dep in dependencies):
                step.execution_state = StepState.READY
                self.plan_store.save_plan(plan)
                return step
        return None

    @staticmethod
    def _tool_id(step: WorkflowStep) -> str:
        if not step.tool:
            raise ValueError("workflow step has no registered tool")
        if step.capability == "workspace":
            return "workspace." + step.tool
        if step.capability in {"rea", "ghidra"}:
            return f"application.{step.capability}.{step.tool}"
        raise ValueError(f"unsupported workflow capability: {step.capability}")

    def _execute_step(self, step: WorkflowStep, plan: WorkflowPlan, session_id: str) -> None:
        try:
            args = self._resolve_arguments(step, plan)
            tool_id = self._tool_id(step)
            invocation_id = f"wf:{plan.plan_id}:{step.step_id}:{uuid.uuid4().hex}"
            # Persist the exact invocation before crossing into AgentRuntime.
            # On restart, TaskStore's tool-start event can then prove whether
            # this invocation ever reached the external side-effect boundary.
            step.invocation_id = invocation_id
            step.execution_state = StepState.RUNNING
            step.started_at = datetime.now(timezone.utc).isoformat()
            self.plan_store.save_plan(plan)
            result = self.agent_runtime.execute_workflow_tool(
                session_id, tool_id, args, plan_id=plan.plan_id,
                invocation_id=invocation_id, approved=False,
            )
            if result.get("status") == "awaiting_approval":
                step.execution_state = StepState.AWAITING_APPROVAL
                step.result_data = {"tool": tool_id, "arguments": args, "invocation_id": invocation_id}
                plan.status = "awaiting_approval"
                self.plan_store.save_plan(plan)
                return
            if result.get("status") == "blocked":
                step.execution_state = StepState.BLOCKED
                step.error = result.get("error", "action blocked by policy")
                self.plan_store.save_plan(plan)
                return
            if result.get("status") != "completed":
                raise RuntimeError(result.get("error") or f"tool returned {result.get('status')}")
            verification = self.verifier.verify(step.capability, step.tool or "", result, step.expected_output)
            if verification.status == "failed":
                raise RuntimeError(verification.reason or "result verification failed")
            step.execution_state = StepState.COMPLETED
            step.result_data = result
            step.verification_status = verification.status
            step.completed_at = datetime.now(timezone.utc).isoformat()
        except InterruptedError as exc:
            step.execution_state = StepState.CANCELLED
            step.error = str(exc)
        except Exception as exc:
            failure = self.recovery.analyze_failure(step.capability, step.tool or "", str(exc), step.retry_count)
            read_only = (
                step.capability == "workspace"
                and step.tool in {"list_files", "inspect_file", "search_files", "search_text", "read_text"}
            ) or step.capability in {"rea", "ghidra"}
            if read_only and failure.can_retry and step.retry_count < failure.max_retries:
                step.retry_count += 1
                step.execution_state = StepState.PENDING
                step.error = str(exc)
            else:
                step.execution_state = StepState.FAILED
                step.error = str(exc)
        self.plan_store.save_plan(plan)

    def _resolve_arguments(self, step: WorkflowStep, plan: WorkflowPlan) -> dict[str, Any]:
        """Resolve supported placeholders from actual completed dependency results."""
        resolved: dict[str, Any] = {}
        for key, value in step.arguments.items():
            if not isinstance(value, str) or not (value.startswith("{") and value.endswith("}")):
                resolved[key] = value
                continue
            if key == "artifact_path" and value == "{from_step_1}":
                discovery = next((item for item in plan.steps if item.position == 0), None)
                if not discovery or discovery.execution_state != StepState.COMPLETED or not discovery.result_data:
                    raise ValueError("workspace discovery has no completed result")
                files = discovery.result_data.get("data", {}).get("files", [])
                candidates = [name for name in files if isinstance(name, str) and Path(name).suffix.casefold() in self.BINARY_EXTENSIONS]
                if len(candidates) != 1:
                    raise ValueError(f"expected exactly one supported binary artifact; found {len(candidates)}")
                target = (self.workspace / candidates[0]).resolve()
                if target != self.workspace and self.workspace not in target.parents:
                    raise ValueError("discovered artifact escapes the selected workspace")
                if not target.is_file():
                    raise ValueError("discovered artifact no longer exists")
                resolved[key] = str(target)
                continue
            if key == "content" and value == "{from_steps_3_4}":
                source_steps = [item for item in plan.steps if item.position in {2, 3}]
                if len(source_steps) != 2 or any(item.execution_state != StepState.COMPLETED or not item.result_data for item in source_steps):
                    raise ValueError("analysis results required for report generation are unavailable")
                sections = ["# Binary Analysis Report", "", f"Objective: {plan.objective}", ""]
                for item in source_steps:
                    payload = item.result_data.get("data", item.result_data)
                    sections.extend([f"## {item.objective}", "", json.dumps(payload, indent=2, sort_keys=True)[:50000], ""])
                resolved[key] = "\n".join(sections)
                continue
            raise ValueError(f"unsupported or unresolved workflow placeholder for {key}: {value}")
        return resolved

    def approve_pending(self, session_id: str, approved: bool, *, expected=None) -> dict[str, Any]:
        pending = self.agent_runtime.store.pending_tool(session_id)
        if not pending:
            raise ValueError("no pending workflow approval")
        if expected is not None and pending != expected:
            raise ValueError("approval changed since review")
        match = re.fullmatch(r"wf:([0-9a-f]+):([0-9a-f]+):([0-9a-f]+)", pending.get("invocation_id", ""))
        if not match:
            raise ValueError("pending action does not belong to a workflow")
        plan_id, step_id, _nonce = match.groups()
        plan = self.plan_store.get_plan(plan_id)
        if plan is None:
            raise KeyError("workflow plan not found")
        step = next((item for item in plan.steps if item.step_id == step_id), None)
        if step is None or step.execution_state != StepState.AWAITING_APPROVAL:
            raise ValueError("workflow step is no longer awaiting approval")
        task = self.task_store.get(plan.task_id)
        if (not task or task.session_id != session_id or pending["turn_id"] != plan_id
                or step.invocation_id != pending["invocation_id"]
                or self._tool_id(step) != pending["tool"]
                or (step.result_data or {}).get("arguments") != pending["arguments"]):
            raise ValueError("approval no longer matches the stored workflow step")
        self.agent_runtime._tasks[session_id] = plan.task_id

        if not approved:
            self.agent_runtime._claim_approval(pending)
            self.agent_runtime.store.add_message(session_id, "tool", json.dumps({
                "invocation_id": pending["invocation_id"], "tool": pending["tool"],
                "arguments": pending["arguments"], "status": "denied", "error": "operator denied workflow action",
            }, separators=(",", ":")))
            self.agent_runtime._record(session_id, "tool.permission.denied", {
                "turn_id": plan_id, "invocation_id": pending["invocation_id"],
                "tool": pending["tool"], "source": "operator",
            })
            step.execution_state = StepState.BLOCKED
            step.error = "operator denied workflow action"
            plan.status = "blocked"
            self.plan_store.save_plan(plan)
            status = "blocked"
        else:
            result = self.agent_runtime.execute_workflow_tool(
                session_id, pending["tool"], pending["arguments"],
                plan_id=plan_id, invocation_id=pending["invocation_id"], approved=True, expected=pending,
            )
            if result.get("status") == "completed":
                verification = self.verifier.verify(step.capability, step.tool or "", result, step.expected_output)
                if verification.status == "failed":
                    step.verification_status = "failed"
                    step.execution_state = StepState.FAILED
                    step.error = verification.reason or "approved step failed verification"
                else:
                    step.execution_state = StepState.COMPLETED
                    step.result_data = result
                    step.verification_status = verification.status
                    step.completed_at = datetime.now(timezone.utc).isoformat()
            else:
                step.execution_state = StepState.BLOCKED if result.get("status") == "blocked" else StepState.FAILED
                step.error = result.get("error") or f"approved action returned {result.get('status')}"
            self.plan_store.save_plan(plan)
            status = self._execute_plan_sync(plan, session_id)

        self._finish_task(session_id, plan.task_id, status)
        self.agent_runtime._record(session_id, "workflow.resumed", {
            "plan_id": plan_id, "step_id": step_id, "approved": approved, "status": status,
        })
        return {
            "status": status, "plan_id": plan_id, "task_id": plan.task_id,
            "steps_executed": sum(item.execution_state == StepState.COMPLETED for item in plan.steps),
            "steps_total": len(plan.steps),
        }

    def get_plan_status(self, plan_id: str) -> dict[str, Any]:
        plan = self.plan_store.get_plan(plan_id)
        if not plan:
            return {"error": "plan not found"}
        return {
            "plan_id": plan.plan_id, "task_id": plan.task_id,
            "status": plan.status, "objective": plan.objective,
            "steps": [{
                "step_id": step.step_id, "position": step.position,
                "objective": step.objective, "tool": step.tool,
                "execution_state": step.execution_state.value,
                "invocation_id": step.invocation_id,
                "verification_status": step.verification_status, "error": step.error,
            } for step in plan.steps],
        }
