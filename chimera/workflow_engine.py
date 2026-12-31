"""Multi-Capability Agentic Workflow Engine for Chimera Phase 5.3.

Implements structured planning, dependency management, capability selection,
execution orchestration, result verification, and failure recovery for multi-step
objectives that combine different capability domains.
"""
from __future__ import annotations

from .database import transaction
import json
import sqlite3
import uuid
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Callable
from .workflow_concurrency import MAX_PARALLEL_READS


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class StepState(Enum):
    """Explicit states for workflow step execution."""
    PENDING = "pending"
    READY = "ready"
    RUNNING = "running"
    AWAITING_APPROVAL = "awaiting_approval"
    COMPLETED = "completed"
    FAILED = "failed"
    BLOCKED = "blocked"
    RECOVERY_REQUIRED = "recovery_required"
    CANCELLED = "cancelled"


class RiskLevel(Enum):
    """Risk classification for workflow steps."""
    SAFE = "safe"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


@dataclass(frozen=True)
class StepDependency:
    """Dependency relationship between workflow steps."""
    step_id: str
    dependency_type: str  # "data", "order", "exclusive"


@dataclass
class WorkflowStep:
    """A single step in a multi-capability workflow."""
    step_id: str
    position: int
    objective: str
    capability: str  # e.g., "workspace", "rea", "ghidra", "computer"
    tool: str | None  # Specific tool within capability
    arguments: dict[str, Any]
    dependencies: list[StepDependency]
    expected_output: str | None
    risk_level: RiskLevel
    required_permissions: list[str]
    approval_required: bool
    execution_state: StepState = StepState.PENDING
    result_reference: str | None = None
    result_data: dict[str, Any] | None = None
    error: str | None = None
    verification_status: str = "unknown"  # "verified", "failed", "unknown"
    started_at: str | None = None
    completed_at: str | None = None
    retry_count: int = 0
    invocation_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "step_id": self.step_id,
            "position": self.position,
            "objective": self.objective,
            "capability": self.capability,
            "tool": self.tool,
            "arguments": self.arguments,
            "dependencies": [
                {"step_id": d.step_id, "dependency_type": d.dependency_type}
                for d in self.dependencies
            ],
            "expected_output": self.expected_output,
            "risk_level": self.risk_level.value,
            "required_permissions": self.required_permissions,
            "approval_required": self.approval_required,
            "execution_state": self.execution_state.value,
            "result_reference": self.result_reference,
            "result_data": self.result_data,
            "error": self.error,
            "verification_status": self.verification_status,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "retry_count": self.retry_count,
            "invocation_id": self.invocation_id,
        }


@dataclass
class WorkflowPlan:
    """A structured execution plan for a multi-step objective."""
    plan_id: str
    task_id: str
    objective: str
    steps: list[WorkflowStep]
    created_at: str
    status: str = "pending"  # "pending", "running", "completed", "failed", "cancelled"

    def to_dict(self) -> dict[str, Any]:
        return {
            "plan_id": self.plan_id,
            "task_id": self.task_id,
            "objective": self.objective,
            "steps": [step.to_dict() for step in self.steps],
            "created_at": self.created_at,
            "status": self.status,
        }


class WorkflowPlanStore:
    """Persistent storage for workflow plans and step state."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self):
        with transaction(self.db_path) as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS workflow_plans (
                    plan_id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL,
                    objective TEXT NOT NULL,
                    plan_data TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS workflow_step_events (
                    event_id TEXT PRIMARY KEY,
                    plan_id TEXT NOT NULL,
                    step_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_workflow_plans_task ON workflow_plans(task_id);
                CREATE INDEX IF NOT EXISTS idx_workflow_step_events_plan ON workflow_step_events(plan_id, step_id);
                CREATE TABLE IF NOT EXISTS workflow_plan_events (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_id TEXT NOT NULL UNIQUE,
                    plan_id TEXT NOT NULL,
                    step_id TEXT,
                    event_type TEXT NOT NULL,
                    from_state TEXT,
                    to_state TEXT,
                    payload TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_workflow_plan_events_timeline
                    ON workflow_plan_events(plan_id, sequence);
                """
            )

    def save_plan(self, plan: WorkflowPlan, recovery_event: dict[str, Any] | None = None) -> None:
        """Persist a plan snapshot and optional recovery event in one transaction."""
        if recovery_event is not None:
            if not isinstance(recovery_event, dict) or set(recovery_event) != {"step_id", "event_type", "payload"}:
                raise ValueError("recovery_event must contain step_id, event_type, and payload")
            step_id = recovery_event.get("step_id")
            event_type = recovery_event.get("event_type")
            payload = recovery_event.get("payload")
            if not isinstance(step_id, str) or not any(step.step_id == step_id for step in plan.steps):
                raise ValueError("recovery event step_id must identify a step in this plan")
            if event_type not in {"step.reinspection", "step.recovery.operator_decision"}:
                raise ValueError("unsupported recovery event type")
            allowed_payload = {
                "invocation_id", "source", "verification_status", "verifier_id",
                "evidence_sha256", "decision", "note_sha256", "note_length",
                "started_event_sequence", "completed_event_sequence",
            }
            if not isinstance(payload, dict) or set(payload) - allowed_payload:
                raise ValueError("recovery event payload contains unsupported fields")
            for key in ("invocation_id", "source", "verifier_id", "evidence_sha256", "decision", "note_sha256"):
                value = payload.get(key)
                if value is not None and (not isinstance(value, str) or len(value) > 128):
                    raise ValueError(f"recovery event {key} is invalid")
            if payload.get("verification_status") not in {None, "verified", "failed", "unknown"}:
                raise ValueError("recovery event verification_status is invalid")
            if payload.get("note_length") is not None and (
                type(payload["note_length"]) is not int or not 1 <= payload["note_length"] <= 1000
            ):
                raise ValueError("recovery event note_length is invalid")
            for key in ("started_event_sequence", "completed_event_sequence"):
                if payload.get(key) is not None and (type(payload[key]) is not int or payload[key] < 1):
                    raise ValueError(f"recovery event {key} is invalid")

        snapshot = plan.to_dict()
        plan_data = json.dumps(snapshot, separators=(",", ":"))
        now = _now()
        with transaction(self.db_path) as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT plan_data, status FROM workflow_plans WHERE plan_id=?",
                (plan.plan_id,),
            ).fetchone()
            previous = json.loads(existing[0]) if existing else None
            db.execute(
                """
                INSERT OR REPLACE INTO workflow_plans
                (plan_id, task_id, objective, plan_data, status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (plan.plan_id, plan.task_id, plan.objective, plan_data, plan.status, plan.created_at, now),
            )

            if previous is None:
                self._append_timeline_event(
                    db, plan.plan_id, None, "plan.created", None, plan.status,
                    {"step_count": len(plan.steps)}, now,
                )
                for step in plan.steps:
                    self._append_timeline_event(
                        db, plan.plan_id, step.step_id, "step.created", None,
                        step.execution_state.value,
                        {"position": step.position, "tool": step.tool}, now,
                    )
                if recovery_event is not None:
                    self._append_recovery_event(db, plan.plan_id, recovery_event, now)
                return

            previous_status = previous.get("status", existing[1])
            if previous_status != plan.status:
                self._append_timeline_event(
                    db, plan.plan_id, None, "plan.state", previous_status, plan.status,
                    {}, now,
                )

            previous_steps = {
                item.get("step_id"): item for item in previous.get("steps", [])
                if item.get("step_id")
            }
            current_steps = {step.step_id: step for step in plan.steps}
            for step_id, step in current_steps.items():
                old = previous_steps.get(step_id)
                if old is None:
                    self._append_timeline_event(
                        db, plan.plan_id, step.step_id, "step.created", None,
                        step.execution_state.value,
                        {"position": step.position, "tool": step.tool}, now,
                    )
                    continue

                old_state = old.get("execution_state", "pending")
                new_state = step.execution_state.value
                if old_state != new_state:
                    self._append_timeline_event(
                        db, plan.plan_id, step.step_id, "step.state",
                        old_state, new_state,
                        {
                            "position": step.position,
                            "tool": step.tool,
                            "invocation_id": step.invocation_id,
                            "verification_status": step.verification_status,
                        },
                        now,
                    )

                old_invocation = old.get("invocation_id")
                if old_invocation != step.invocation_id:
                    self._append_timeline_event(
                        db, plan.plan_id, step.step_id, "step.invocation", None, None,
                        {
                            "previous_invocation_id": old_invocation,
                            "invocation_id": step.invocation_id,
                        },
                        now,
                    )

                old_verification = old.get("verification_status", "unknown")
                if old_verification != step.verification_status:
                    self._append_timeline_event(
                        db, plan.plan_id, step.step_id, "step.verification",
                        old_verification, step.verification_status,
                        {"position": step.position, "tool": step.tool}, now,
                    )

            for step_id, old in previous_steps.items():
                if step_id not in current_steps:
                    self._append_timeline_event(
                        db, plan.plan_id, step_id, "step.removed",
                        old.get("execution_state"), None,
                        {"position": old.get("position")}, now,
                    )
            if recovery_event is not None:
                self._append_recovery_event(db, plan.plan_id, recovery_event, now)

    @staticmethod
    def _append_recovery_event(db: sqlite3.Connection, plan_id: str, recovery_event: dict[str, Any], created_at: str) -> None:
        step_id = recovery_event["step_id"]
        event_type = recovery_event["event_type"]
        payload = recovery_event["payload"]
        event_id = uuid.uuid4().hex
        WorkflowPlanStore._append_timeline_event(
            db, plan_id, step_id, event_type, None, None, payload, created_at
        )
        db.execute(
            """
            INSERT INTO workflow_step_events
            (event_id, plan_id, step_id, event_type, payload, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (event_id, plan_id, step_id, event_type, json.dumps(payload, separators=(",", ":")), created_at),
        )

    @staticmethod
    def _append_timeline_event(
        db: sqlite3.Connection,
        plan_id: str,
        step_id: str | None,
        event_type: str,
        from_state: str | None,
        to_state: str | None,
        payload: dict[str, Any],
        created_at: str,
    ) -> None:
        """Append a local audit event without arguments, file contents, or tool results."""
        db.execute(
            """
            INSERT INTO workflow_plan_events
            (event_id, plan_id, step_id, event_type, from_state, to_state, payload, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                uuid.uuid4().hex, plan_id, step_id, event_type,
                from_state, to_state,
                json.dumps(payload, separators=(",", ":")), created_at,
            ),
        )

    def list_events(self, plan_id: str, limit: int = 100) -> list[dict[str, Any]]:
        """Return the newest events for a plan in chronological order."""
        if not isinstance(plan_id, str) or not plan_id.strip():
            raise ValueError("plan_id must be a non-empty string")
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("workflow event limit must be between 1 and 500")
        with transaction(self.db_path) as db:
            rows = db.execute(
                """
                SELECT sequence, event_id, step_id, event_type, from_state,
                       to_state, payload, created_at
                FROM (
                    SELECT sequence, event_id, step_id, event_type, from_state,
                           to_state, payload, created_at
                    FROM workflow_plan_events
                    WHERE plan_id=?
                    ORDER BY sequence DESC
                    LIMIT ?
                )
                ORDER BY sequence ASC
                """,
                (plan_id, limit),
            ).fetchall()
        return [
            {
                "sequence": row[0],
                "event_id": row[1],
                "step_id": row[2],
                "event_type": row[3],
                "from_state": row[4],
                "to_state": row[5],
                "payload": json.loads(row[6]),
                "created_at": row[7],
            }
            for row in rows
        ]

    def record_parallel_event(
        self,
        plan_id: str,
        event_type: str,
        step_ids: list[str],
        max_workers: int,
        counts: dict[str, int] | None = None,
    ) -> None:
        """Append a bounded batch lifecycle event without arguments or results."""
        if event_type not in {"parallel.batch.started", "parallel.batch.completed"}:
            raise ValueError("unsupported parallel workflow event")
        if not isinstance(plan_id, str) or not plan_id.strip():
            raise ValueError("plan_id must be a non-empty string")
        if (
            not isinstance(step_ids, list)
            or not 2 <= len(step_ids) <= MAX_PARALLEL_READS
            or not all(isinstance(item, str) and item for item in step_ids)
            or len(set(step_ids)) != len(step_ids)
        ):
            raise ValueError("parallel event step IDs are invalid")
        if type(max_workers) is not int or not 2 <= max_workers <= MAX_PARALLEL_READS:
            raise ValueError("parallel event worker count is invalid")
        payload = {
            "step_ids": list(step_ids),
            "step_count": len(step_ids),
            "max_workers": max_workers,
        }
        if counts is not None:
            allowed = {"completed", "failed", "blocked", "cancelled", "awaiting_approval", "retry_pending"}
            if not isinstance(counts, dict) or set(counts) - allowed:
                raise ValueError("parallel event outcome counts are invalid")
            if any(type(value) is not int or value < 0 for value in counts.values()):
                raise ValueError("parallel event outcome counts must be non-negative integers")
            payload["outcomes"] = dict(counts)
        with transaction(self.db_path) as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute(
                "SELECT 1 FROM workflow_plans WHERE plan_id=?", (plan_id,)
            ).fetchone():
                raise KeyError("workflow plan not found")
            self._append_timeline_event(
                db, plan_id, None, event_type, None, None, payload, _now()
            )

    def get_plan(self, plan_id: str) -> WorkflowPlan | None:
        with transaction(self.db_path) as db:
            row = db.execute(
                "SELECT plan_data FROM workflow_plans WHERE plan_id=?",
                (plan_id,),
            ).fetchone()
        if not row:
            return None
        data = json.loads(row[0])
        steps = [
            WorkflowStep(
                step_id=s["step_id"],
                position=s["position"],
                objective=s["objective"],
                capability=s["capability"],
                tool=s.get("tool"),
                arguments=s["arguments"],
                dependencies=[
                    StepDependency(d["step_id"], d["dependency_type"])
                    for d in s["dependencies"]
                ],
                expected_output=s.get("expected_output"),
                risk_level=RiskLevel(s["risk_level"]),
                required_permissions=s["required_permissions"],
                approval_required=s["approval_required"],
                execution_state=StepState(s["execution_state"]),
                result_reference=s.get("result_reference"),
                result_data=s.get("result_data"),
                error=s.get("error"),
                verification_status=s.get("verification_status", "unknown"),
                started_at=s.get("started_at"),
                completed_at=s.get("completed_at"),
                retry_count=s.get("retry_count", 0),
                invocation_id=s.get("invocation_id"),
            )
            for s in data["steps"]
        ]
        return WorkflowPlan(
            plan_id=data["plan_id"],
            task_id=data["task_id"],
            objective=data["objective"],
            steps=steps,
            created_at=data["created_at"],
            status=data["status"],
        )


    def list_plans(
        self,
        limit: int = 50,
        statuses: set[str] | None = None,
        task_id: str | None = None,
    ) -> list[WorkflowPlan]:
        """Return persisted plans newest first, optionally filtered by task or status."""
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("workflow plan limit must be between 1 and 500")
        clauses = []
        parameters: list[Any] = []
        if task_id is not None:
            if not isinstance(task_id, str) or not task_id.strip():
                raise ValueError("task_id must be a non-empty string")
            clauses.append("task_id=?")
            parameters.append(task_id)
        if statuses is not None:
            if not isinstance(statuses, set) or not statuses or any(
                not isinstance(item, str) or not item.strip() for item in statuses
            ):
                raise ValueError("statuses must be a non-empty set of strings")
            ordered_statuses = sorted(statuses)
            clauses.append("status IN (" + ",".join("?" for _ in ordered_statuses) + ")")
            parameters.extend(ordered_statuses)
        query = "SELECT plan_id FROM workflow_plans"
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY updated_at DESC, created_at DESC LIMIT ?"
        parameters.append(limit)
        with transaction(self.db_path) as db:
            rows = db.execute(query, parameters).fetchall()
        plans = []
        for (plan_id,) in rows:
            plan = self.get_plan(plan_id)
            if plan is not None:
                plans.append(plan)
        return plans

    def update_plan_status(self, plan_id: str, status: str) -> None:
        plan = self.get_plan(plan_id)
        if plan is None:
            raise KeyError("plan not found")
        plan.status = status
        self.save_plan(plan)

    def update_step_state(
        self,
        plan_id: str,
        step_id: str,
        state: StepState,
        result_data: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> None:
        plan = self.get_plan(plan_id)
        if not plan:
            raise KeyError("plan not found")
        step = next((s for s in plan.steps if s.step_id == step_id), None)
        if not step:
            raise KeyError("step not found")

        # Update step
        step.execution_state = state
        step.result_data = result_data
        step.error = error
        if state == StepState.RUNNING:
            step.started_at = _now()
        elif state in (StepState.COMPLETED, StepState.FAILED, StepState.CANCELLED):
            step.completed_at = _now()

        # Save updated plan
        self.save_plan(plan)

        # Record event
        self._record_event(plan_id, step_id, f"step.{state.value}", {
            "result": result_data,
            "error": error,
        })

    def _record_event(self, plan_id: str, step_id: str, event_type: str, payload: dict[str, Any]) -> None:
        with transaction(self.db_path) as db:
            db.execute(
                """
                INSERT INTO workflow_step_events
                (event_id, plan_id, step_id, event_type, payload, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (uuid.uuid4().hex, plan_id, step_id, event_type, json.dumps(payload, separators=(",", ":")), _now()),
            )

    def get_step_events(self, plan_id: str, step_id: str) -> list[dict[str, Any]]:
        with transaction(self.db_path) as db:
            rows = db.execute(
                """
                SELECT event_id, event_type, payload, created_at
                FROM workflow_step_events
                WHERE plan_id=? AND step_id=?
                ORDER BY created_at
                """,
                (plan_id, step_id),
            ).fetchall()
        return [
            {
                "event_id": row[0],
                "event_type": row[1],
                "payload": json.loads(row[2]),
                "created_at": row[3],
            }
            for row in rows
        ]


class CapabilitySelector:
    """Discovers and selects appropriate capabilities for planned operations."""

    def __init__(self):
        self._capabilities = {}
        self._initialize_capabilities()

    def _initialize_capabilities(self):
        """Register known capability domains."""
        # Workspace capabilities
        self._capabilities["workspace"] = {
            "operations": ["list_files", "inspect_file", "read_text", "search_files", "search_text", "create_artifact"],
            "permissions": ["workspace.read", "execution.write"],
        }
        # REA capabilities
        self._capabilities["rea"] = {
            "operations": ["analyze_artifact", "extract_strings", "detect_format", "analyze_unknown"],
            "permissions": ["rea.read"],
        }
        # Ghidra capabilities
        self._capabilities["ghidra"] = {
            "operations": ["extract_strings", "enumerate_functions", "analyze_headless"],
            "permissions": ["ghidra.read", "ghidra.write"],
        }
        # Computer capabilities
        self._capabilities["computer"] = {
            "operations": ["list_applications", "list_windows", "inspect_controls", "screenshot"],
            "permissions": ["computer.observe", "computer.input", "computer.screenshot"],
        }

    def discover_capability_for_operation(self, operation: str) -> str | None:
        """Identify which capability domain can perform an operation."""
        for capability, data in self._capabilities.items():
            if operation in data["operations"]:
                return capability
        return None

    def verify_capability_available(self, capability: str) -> bool:
        """Check if a capability is currently available."""
        if capability not in self._capabilities:
            return False
        # For now, assume all registered capabilities are available
        # In production, this would check actual connector status
        return True

    def get_required_permissions(self, capability: str, operation: str) -> list[str]:
        """Get permissions required for a specific operation."""
        if capability not in self._capabilities:
            return []
        data = self._capabilities[capability]
        if operation not in data["operations"]:
            return []
        return data["permissions"]


class WorkflowExecutor:
    """Orchestrates execution of multi-step workflow plans."""

    def __init__(
        self,
        plan_store: WorkflowPlanStore,
        capability_selector: CapabilitySelector,
        agent_runtime,
        approval_callback: Callable[[str, dict[str, Any]], bool] | None = None,
    ):
        self.plan_store = plan_store
        self.capability_selector = capability_selector
        self.agent_runtime = agent_runtime
        self.approval_callback = approval_callback
        self._executing_plans: dict[str, threading.Thread] = {}
        self._cancel_events: dict[str, threading.Event] = {}

    def execute_plan(self, plan: WorkflowPlan) -> str:
        """Execute a workflow plan asynchronously."""
        if plan.plan_id in self._executing_plans:
            raise ValueError("plan is already executing")

        cancel_event = threading.Event()
        self._cancel_events[plan.plan_id] = cancel_event

        def _execute():
            try:
                self._execute_plan_impl(plan, cancel_event)
            except Exception as exc:
                plan.status = "failed"
                self.plan_store.save_plan(plan)
                raise
            finally:
                self._executing_plans.pop(plan.plan_id, None)
                self._cancel_events.pop(plan.plan_id, None)

        thread = threading.Thread(target=_execute, daemon=True)
        thread.start()
        self._executing_plans[plan.plan_id] = thread

        return plan.plan_id

    def cancel_plan(self, plan_id: str) -> bool:
        """Cancel an executing workflow plan."""
        if plan_id not in self._cancel_events:
            return False
        self._cancel_events[plan_id].set()
        plan = self.plan_store.get_plan(plan_id)
        if plan:
            plan.status = "cancelled"
            self.plan_store.save_plan(plan)
        return True

    def _execute_plan_impl(self, plan: WorkflowPlan, cancel_event: threading.Event) -> None:
        """Synchronous implementation of plan execution."""
        plan.status = "running"
        self.plan_store.save_plan(plan)

        # Execute steps in dependency order
        while True:
            if cancel_event.is_set():
                plan.status = "cancelled"
                self.plan_store.save_plan(plan)
                return

            # Find next ready step
            ready_step = self._find_next_ready_step(plan)
            if not ready_step:
                # Check if all steps are completed
                states = {s.execution_state for s in plan.steps}
                if states and states.issubset({StepState.COMPLETED}):
                    plan.status = "completed"
                    self.plan_store.save_plan(plan)
                    return
                if StepState.AWAITING_APPROVAL in states:
                    plan.status = "awaiting_approval"
                    self.plan_store.save_plan(plan)
                    return
                if StepState.FAILED in states:
                    plan.status = "failed"
                    self.plan_store.save_plan(plan)
                    return
                if StepState.CANCELLED in states:
                    plan.status = "cancelled"
                    self.plan_store.save_plan(plan)
                    return
                # No ready steps but not all done - blocked
                plan.status = "blocked"
                self.plan_store.save_plan(plan)
                return

            # Execute the step
            self._execute_step(plan, ready_step, cancel_event)

    def _find_next_ready_step(self, plan: WorkflowPlan) -> WorkflowStep | None:
        """Find a step whose dependencies are satisfied and is ready to execute."""
        for step in plan.steps:
            if step.execution_state != StepState.PENDING:
                continue

            # Check dependencies
            dependencies_satisfied = True
            for dep in step.dependencies:
                dep_step = next((s for s in plan.steps if s.step_id == dep.step_id), None)
                if not dep_step or dep_step.execution_state != StepState.COMPLETED:
                    dependencies_satisfied = False
                    break

            if dependencies_satisfied:
                step.execution_state = StepState.READY
                self.plan_store.save_plan(plan)
                return step

        return None

    def _execute_step(self, plan: WorkflowPlan, step: WorkflowStep, cancel_event: threading.Event) -> None:
        """Execute a single workflow step."""
        # Update state to running
        step.execution_state = StepState.RUNNING
        self.plan_store.save_plan(plan)

        try:
            # Check approval requirement
            if step.approval_required:
                if self.approval_callback:
                    approved = self.approval_callback(step.step_id, step.to_dict())
                    if not approved:
                        step.execution_state = StepState.FAILED
                        step.error = "approval denied"
                        self.plan_store.save_plan(plan)
                        return
                else:
                    step.execution_state = StepState.AWAITING_APPROVAL
                    self.plan_store.save_plan(plan)
                    # In real implementation, this would wait for external approval
                    # For now, we mark as failed
                    step.execution_state = StepState.FAILED
                    step.error = "approval required but no callback available"
                    self.plan_store.save_plan(plan)
                    return

            # Execute the operation through AgentRuntime
            result = self._execute_operation(step)

            # Update step with result
            step.execution_state = StepState.COMPLETED
            step.result_data = result
            step.verification_status = self._verify_result(step, result)
            self.plan_store.save_plan(plan)

        except Exception as exc:
            step.execution_state = StepState.FAILED
            step.error = str(exc)
            self.plan_store.save_plan(plan)

    def _execute_operation(self, step: WorkflowStep) -> dict[str, Any]:
        """Fail closed when no real AgentRuntime dispatcher is configured."""
        raise NotImplementedError(
            "No direct workflow execution backend exists. "
            "Use AgenticWorkflowOrchestrator and AgentRuntime."
        )

    def _verify_result(self, step: WorkflowStep, result: dict[str, Any]) -> str:
        """Verify that the result meets expectations."""
        if not result or result.get("status") != "completed":
            return "failed"

        # Basic verification based on capability
        if step.capability == "workspace" and step.tool == "create_artifact":
            # Verify file was created
            if "artifact" in result.get("data", {}):
                return "verified"
            return "failed"

        if step.capability == "rea" and step.tool == "analyze_artifact":
            # Verify analysis data is present
            if "findings" in result.get("data", {}):
                return "verified"
            return "failed"

        # Default to unknown if no specific verification
        return "unknown"
