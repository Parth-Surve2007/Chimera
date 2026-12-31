"""Dependency-aware outcome plans layered over the durable AgentRuntime task store.

Plans are append-only versions. A tool call is permitted only when it belongs
to the single active plan step and that step's dependencies are settled.
Completion requires evidence IDs that point to successful tool executions
recorded against the same durable task.
"""
from __future__ import annotations

from .database import transaction
import json
import re
import sqlite3
import uuid
from pathlib import Path
from typing import Any

from .task_execution import TaskStore, _now


MAX_PLAN_STEPS = 16
MAX_PLAN_TOOLS_PER_STEP = 8
MAX_PLAN_EVIDENCE_PER_STEP = 12
_PLAN_KEY = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_ALLOWED_TOOL_PREFIXES = ("workspace.", "computer.", "application.")


class OutcomeTaskStore(TaskStore):
    """TaskStore with versioned dependency graphs and evidence-gated completion."""

    def __init__(self, db_path: Path):
        super().__init__(db_path)
        with transaction(self.db_path) as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS agent_task_plans (
                    plan_id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    rationale TEXT NOT NULL,
                    active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    UNIQUE(task_id, version)
                );
                CREATE INDEX IF NOT EXISTS idx_agent_task_plans_active
                    ON agent_task_plans(task_id, active, version);
                CREATE TABLE IF NOT EXISTS agent_task_plan_steps (
                    plan_step_id TEXT PRIMARY KEY,
                    plan_id TEXT NOT NULL,
                    step_key TEXT NOT NULL,
                    position INTEGER NOT NULL,
                    description TEXT NOT NULL,
                    allowed_tools TEXT NOT NULL,
                    depends_on TEXT NOT NULL,
                    status TEXT NOT NULL,
                    evidence_step_ids TEXT NOT NULL,
                    note TEXT,
                    updated_at TEXT NOT NULL,
                    UNIQUE(plan_id, step_key)
                );
                CREATE INDEX IF NOT EXISTS idx_agent_task_plan_steps_plan
                    ON agent_task_plan_steps(plan_id, position);
                CREATE TABLE IF NOT EXISTS agent_plan_execution_windows (
                    plan_step_id TEXT PRIMARY KEY,
                    last_position INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS agent_task_verifications (
                    verification_id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL,
                    execution_step_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    verifier_id TEXT NOT NULL,
                    evidence TEXT NOT NULL,
                    reason TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_agent_task_verifications_step
                    ON agent_task_verifications(task_id, execution_step_id, created_at);
                """
            )
            columns = {
                row[1] for row in db.execute("PRAGMA table_info(agent_task_verifications)")
            }
            if "source_event_id" not in columns:
                db.execute(
                    "ALTER TABLE agent_task_verifications ADD COLUMN source_event_id TEXT"
                )
            db.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_task_verifications_source_event "
                "ON agent_task_verifications(source_event_id) WHERE source_event_id IS NOT NULL"
            )

    @staticmethod
    def _decode_plan_step(row: tuple) -> dict[str, Any]:
        keys = (
            "plan_step_id", "step_key", "position", "description",
            "allowed_tools", "depends_on", "status", "evidence_step_ids",
            "note", "updated_at",
        )
        item = dict(zip(keys, row))
        for key in ("allowed_tools", "depends_on", "evidence_step_ids"):
            try:
                decoded = json.loads(item[key] or "[]")
            except (TypeError, json.JSONDecodeError):
                decoded = []
            item[key] = decoded if isinstance(decoded, list) else []
        return item

    def _active_plan_row(self, db: sqlite3.Connection, task_id: str):
        return db.execute(
            "SELECT plan_id,version,rationale,created_at FROM agent_task_plans "
            "WHERE task_id=? AND active=1 ORDER BY version DESC LIMIT 1",
            (task_id,),
        ).fetchone()

    def _plan_step_rows(self, db: sqlite3.Connection, plan_id: str):
        return db.execute(
            "SELECT plan_step_id,step_key,position,description,allowed_tools,depends_on,"
            "status,evidence_step_ids,note,updated_at FROM agent_task_plan_steps "
            "WHERE plan_id=? ORDER BY position",
            (plan_id,),
        ).fetchall()

    @staticmethod
    def _normalise_definitions(steps: Any) -> list[dict[str, Any]]:
        if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_PLAN_STEPS:
            raise ValueError(f"plan steps must contain between 1 and {MAX_PLAN_STEPS} items")

        cleaned: list[dict[str, Any]] = []
        seen: set[str] = set()
        for position, item in enumerate(steps, 1):
            if not isinstance(item, dict) or set(item) != {
                "key", "description", "allowed_tools", "depends_on"
            }:
                raise ValueError(
                    "each plan step must contain only key, description, allowed_tools, and depends_on"
                )
            key = item.get("key")
            description = item.get("description")
            tools = item.get("allowed_tools")
            dependencies = item.get("depends_on")
            if not isinstance(key, str) or not _PLAN_KEY.fullmatch(key):
                raise ValueError("plan step keys must match ^[a-z][a-z0-9_-]{0,31}$")
            if key in seen:
                raise ValueError(f"duplicate plan step key: {key}")
            seen.add(key)
            if not isinstance(description, str) or not description.strip() or len(description.strip()) > 400:
                raise ValueError("plan step descriptions must contain 1 to 400 characters")
            if (
                not isinstance(tools, list)
                or not 1 <= len(tools) <= MAX_PLAN_TOOLS_PER_STEP
                or any(not isinstance(tool, str) or not tool.startswith(_ALLOWED_TOOL_PREFIXES) for tool in tools)
            ):
                raise ValueError(
                    f"allowed_tools must contain 1 to {MAX_PLAN_TOOLS_PER_STEP} registered workspace, computer, or application tool IDs"
                )
            if len(set(tools)) != len(tools):
                raise ValueError("allowed_tools cannot contain duplicates")
            if not isinstance(dependencies, list) or len(dependencies) > MAX_PLAN_STEPS:
                raise ValueError("depends_on must be an array of known step keys")
            if any(not isinstance(dep, str) or not _PLAN_KEY.fullmatch(dep) for dep in dependencies):
                raise ValueError("dependency keys must be valid plan step keys")
            if len(set(dependencies)) != len(dependencies):
                raise ValueError(f"step {key} contains duplicate dependencies")
            if key in dependencies:
                raise ValueError(f"step {key} cannot depend on itself")
            cleaned.append({
                "key": key,
                "description": description.strip(),
                "allowed_tools": list(tools),
                "depends_on": list(dependencies),
                "position": position,
            })

        by_key = {item["key"]: item for item in cleaned}
        for item in cleaned:
            unknown = set(item["depends_on"]) - set(by_key)
            if unknown:
                raise ValueError(f"step {item['key']} depends on unknown steps: {sorted(unknown)}")

        # Kahn's algorithm: reject cycles before touching the database.
        incoming = {key: set(item["depends_on"]) for key, item in by_key.items()}
        ready = [key for key, dependencies in incoming.items() if not dependencies]
        visited = 0
        while ready:
            key = ready.pop()
            visited += 1
            for other, dependencies in incoming.items():
                if key in dependencies:
                    dependencies.remove(key)
                    if not dependencies:
                        ready.append(other)
        if visited != len(cleaned):
            raise ValueError("plan dependencies contain a cycle")
        return cleaned

    def write_plan(
        self,
        task_id: str,
        steps: Any,
        rationale: str = "",
    ) -> dict[str, Any]:
        """Create a new append-only plan version, preserving unchanged completed work."""
        task = self.get(task_id)
        if task is None:
            raise KeyError("task not found")
        if task.status in {"completed", "failed", "cancelled"}:
            raise ValueError("terminal tasks cannot receive a new plan")
        if not isinstance(rationale, str) or len(rationale.strip()) > 800:
            raise ValueError("plan rationale must be a string of at most 800 characters")
        cleaned = self._normalise_definitions(steps)

        with transaction(self.db_path) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            previous = self._active_plan_row(db, task_id)
            previous_steps: dict[str, dict[str, Any]] = {}
            previous_plan_id = None
            if previous:
                previous_plan_id = previous[0]
                rows = self._plan_step_rows(db, previous_plan_id)
                previous_steps = {
                    item["step_key"]: self._decode_plan_step(item)
                    for item in rows
                }
                if any(item["status"] == "in_progress" for item in previous_steps.values()):
                    raise ValueError(
                        "the active plan has a step in progress; settle or block it before replanning"
                    )

            new_by_key = {item["key"]: item for item in cleaned}
            for key, old in previous_steps.items():
                if old["status"] in {"completed", "skipped"}:
                    new = new_by_key.get(key)
                    if new is None:
                        raise ValueError(
                            f"replanning cannot discard settled step {key}; preserve it unchanged"
                        )
                    if (
                        old["description"] != new["description"]
                        or old["allowed_tools"] != new["allowed_tools"]
                        or old["depends_on"] != new["depends_on"]
                    ):
                        raise ValueError(
                            f"replanning cannot change settled step {key}; add new steps around it"
                        )

            version_row = db.execute(
                "SELECT COALESCE(MAX(version),0)+1 FROM agent_task_plans WHERE task_id=?",
                (task_id,),
            ).fetchone()
            version = int(version_row[0])
            plan_id = uuid.uuid4().hex
            now = _now()
            db.execute(
                "UPDATE agent_task_plans SET active=0 WHERE task_id=? AND active=1",
                (task_id,),
            )
            db.execute(
                "INSERT INTO agent_task_plans VALUES(?,?,?,?,?,?)",
                (plan_id, task_id, version, rationale.strip(), 1, now),
            )
            for item in cleaned:
                old = previous_steps.get(item["key"])
                preserve = bool(
                    old
                    and old["status"] in {"completed", "skipped"}
                    and old["description"] == item["description"]
                    and old["allowed_tools"] == item["allowed_tools"]
                    and old["depends_on"] == item["depends_on"]
                )
                status = old["status"] if preserve else "pending"
                evidence = old["evidence_step_ids"] if preserve else []
                note = old["note"] if preserve else None
                db.execute(
                    "INSERT INTO agent_task_plan_steps VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        uuid.uuid4().hex, plan_id, item["key"], item["position"],
                        item["description"], json.dumps(item["allowed_tools"]),
                        json.dumps(item["depends_on"]), status,
                        json.dumps(evidence), note, now,
                    ),
                )
            self._event(db, task_id, "task.plan.created", {
                "plan_id": plan_id,
                "version": version,
                "step_count": len(cleaned),
                "preserved_completed_steps": sum(
                    1 for item in cleaned
                    if previous_steps.get(item["key"], {}).get("status") in {"completed", "skipped"}
                ),
                "rationale": rationale.strip()[:800],
            })
        return self.read_plan(task_id)

    @staticmethod
    def _invalidated_steps(db, task_id, steps):
        """Return settled steps whose evidence no longer proves completion."""
        invalid = set()
        for item in steps:
            if item["status"] != "completed":
                continue
            if not item["evidence_step_ids"]:
                invalid.add(item["step_key"])
                continue
            for evidence_id in item["evidence_step_ids"]:
                row = db.execute(
                    "SELECT s.status, v.status FROM agent_task_steps s "
                    "JOIN agent_task_verifications v ON v.task_id=s.task_id "
                    "AND v.execution_step_id=s.step_id WHERE s.task_id=? AND s.step_id=? "
                    "ORDER BY v.created_at DESC,v.rowid DESC LIMIT 1",
                    (task_id, evidence_id),
                ).fetchone()
                if not row or row[0] != "completed" or row[1] != "verified":
                    invalid.add(item["step_key"])
                    break
        # Plans are small and dependency order need not match display order.
        for _ in range(len(steps)):
            before = len(invalid)
            invalid.update(item["step_key"] for item in steps if invalid.intersection(item["depends_on"]))
            if len(invalid) == before:
                break
        return invalid

    def read_plan(self, task_id: str) -> dict[str, Any]:
        """Return the active dependency graph, ready steps, and bounded execution evidence."""
        if self.get(task_id) is None:
            raise KeyError("task not found")
        self._recover_missing_verifications(task_id)
        with transaction(self.db_path) as db:
            plan = self._active_plan_row(db, task_id)
            if plan is None:
                return {"task_id": task_id, "plan": None, "ready_steps": [], "execution_evidence": []}
            rows = self._plan_step_rows(db, plan[0])
            steps = [self._decode_plan_step(row) for row in rows]
            invalid = self._invalidated_steps(db, task_id, steps)
        by_key = {item["step_key"]: item for item in steps}
        ready = [
            item["step_key"] for item in steps
            if item["status"] in {"pending", "blocked"}
            and item["step_key"] not in invalid
            and all(by_key[dep]["status"] in {"completed", "skipped"} for dep in item["depends_on"])
        ]
        evidence = []
        for item in self.steps(task_id)[-30:]:
            verification = self.verification_for_step(task_id, item["step_id"])
            evidence.append({
                "step_id": item["step_id"],
                "tool": item["tool"],
                "status": item["status"],
                "description": item["description"],
                "verification": verification,
            })
        return {
            "task_id": task_id,
            "plan": {
                "plan_id": plan[0],
                "version": plan[1],
                "rationale": plan[2],
                "created_at": plan[3],
                "steps": steps,
            },
            "ready_steps": ready,
            "invalidated_steps": sorted(invalid),
            "execution_evidence": evidence,
        }

    def active_plan_step(self, task_id: str) -> dict[str, Any] | None:
        context = self.read_plan(task_id)
        plan = context.get("plan")
        if not plan:
            return None
        active = [item for item in plan["steps"] if item["status"] == "in_progress"]
        return active[0] if len(active) == 1 else None

    def plan_tool_allowed(self, task_id: str, tool_id: str) -> tuple[bool, str]:
        """Fail closed when a plan exists but the tool is outside its active step."""
        context = self.read_plan(task_id)
        plan = context.get("plan")
        if not plan:
            return True, "no dependency plan is active"
        active = [item for item in plan["steps"] if item["status"] == "in_progress"]
        if len(active) != 1:
            return False, "a dependency plan is active, but no single plan step is marked in progress"
        step = active[0]
        if step["step_key"] in context.get("invalidated_steps", []):
            return False, "Dependency verification changed. Reinspect prior outputs before continuing."
        if tool_id not in step["allowed_tools"]:
            return False, (
                f"tool {tool_id} is outside active plan step {step['step_key']}; "
                f"permitted tools are {step['allowed_tools']}"
            )
        return True, "tool belongs to the active dependency-ready plan step"

    def update_plan_step(
        self,
        task_id: str,
        step_key: str,
        status: str,
        evidence_step_ids: Any = None,
        note: str = "",
    ) -> dict[str, Any]:
        """Advance one plan step, requiring actual completed tool steps as completion evidence."""
        if self.get(task_id) is None:
            raise KeyError("task not found")
        if not isinstance(step_key, str) or not _PLAN_KEY.fullmatch(step_key):
            raise ValueError("step_key is invalid")
        if status not in {"in_progress", "completed", "blocked", "skipped"}:
            raise ValueError("status must be in_progress, completed, blocked, or skipped")
        if not isinstance(note, str) or len(note.strip()) > 800:
            raise ValueError("note must be a string of at most 800 characters")
        evidence_ids = evidence_step_ids if evidence_step_ids is not None else []
        if not isinstance(evidence_ids, list) or len(evidence_ids) > MAX_PLAN_EVIDENCE_PER_STEP:
            raise ValueError(f"evidence_step_ids must contain at most {MAX_PLAN_EVIDENCE_PER_STEP} IDs")
        if any(not isinstance(item, str) or not item.strip() for item in evidence_ids):
            raise ValueError("evidence_step_ids must contain non-empty tool step IDs")
        if len(set(evidence_ids)) != len(evidence_ids):
            raise ValueError("evidence_step_ids cannot contain duplicates")
        if status in {"blocked", "skipped"} and len(note.strip()) < 8:
            raise ValueError(f"{status} plan updates require an explanatory note")
        if status == "completed":
            if len(note.strip()) < 12:
                raise ValueError("completed plan steps require a verification note of at least 12 characters")
            if not evidence_ids:
                raise ValueError("completed plan steps require IDs of successful tool executions")

        with transaction(self.db_path) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            plan = self._active_plan_row(db, task_id)
            if plan is None:
                raise ValueError("no active dependency plan exists")
            rows = self._plan_step_rows(db, plan[0])
            steps = {item["step_key"]: self._decode_plan_step(item) for item in rows}
            step = steps.get(step_key)
            if step is None:
                raise KeyError(f"unknown plan step: {step_key}")
            current = step["status"]
            if status in {"in_progress", "completed"} and step_key in self._invalidated_steps(
                db, task_id, list(steps.values())
            ):
                raise ValueError("Dependency verification no longer supports this plan step")
            if current in {"completed", "skipped"}:
                raise ValueError(f"settled plan step {step_key} is immutable; create a new plan version")
            if status == "in_progress":
                if current not in {"pending", "blocked"}:
                    raise ValueError(f"plan step {step_key} cannot move from {current} to in_progress")
                unsettled = [
                    item["step_key"] for item in steps.values()
                    if item["status"] == "in_progress" and item["step_key"] != step_key
                ]
                if unsettled:
                    raise ValueError(f"plan step {unsettled[0]} is already in progress")
                unresolved = [
                    dep for dep in step["depends_on"]
                    if steps[dep]["status"] not in {"completed", "skipped"}
                ]
                if unresolved:
                    raise ValueError(
                        f"plan step {step_key} is not ready; dependencies remain: {unresolved}"
                    )
                # Record the boundary in the same transaction as activation.
                # A restarted process must not borrow earlier results from another
                # step with the same tool allowlist.
                db.execute(
                    "INSERT OR REPLACE INTO agent_plan_execution_windows "
                    "SELECT ?, COALESCE(MAX(position),0) FROM agent_task_steps WHERE task_id=?",
                    (step["plan_step_id"], task_id),
                )
            if status == "completed":
                if current != "in_progress":
                    raise ValueError("a plan step must be in progress before it can be completed")
                settled_dependencies = all(
                    steps[dep]["status"] in {"completed", "skipped"}
                    for dep in step["depends_on"]
                )
                if not settled_dependencies:
                    raise ValueError("plan step dependencies are not settled")

                boundary = db.execute(
                    "SELECT last_position FROM agent_plan_execution_windows WHERE plan_step_id=?",
                    (step["plan_step_id"],),
                ).fetchone()
                if boundary is None:
                    raise ValueError("Missing legacy activation boundary. Review the previous outcome before replanning. Do not replay it.")
                actual_steps = {item["step_id"]: item for item in self.steps(task_id)}
                for evidence_id in evidence_ids:
                    evidence = actual_steps.get(evidence_id)
                    if evidence is None:
                        raise ValueError(f"evidence step {evidence_id} does not belong to this task")
                    if evidence["status"] != "completed":
                        raise ValueError(f"evidence step {evidence_id} is not a successful completed tool execution")
                    if evidence["tool"] not in step["allowed_tools"]:
                        raise ValueError(
                            f"evidence tool {evidence['tool']} is not allowed for plan step {step_key}"
                        )
                    if evidence["position"] <= boundary[0]:
                        raise ValueError(f"evidence step {evidence_id} was recorded before step {step_key} started")
                    verification = db.execute(
                        "SELECT status,verifier_id FROM agent_task_verifications "
                        "WHERE task_id=? AND execution_step_id=? "
                        "ORDER BY created_at DESC,rowid DESC LIMIT 1",
                        (task_id, evidence_id),
                    ).fetchone()
                    verification_status = verification[0] if verification else "missing"
                    if verification_status != "verified":
                        raise ValueError(
                            f"evidence step {evidence_id} lacks independent verification "
                            f"(latest status: {verification_status})"
                        )
            now = _now()
            db.execute(
                "UPDATE agent_task_plan_steps SET status=?,evidence_step_ids=?,note=?,updated_at=? "
                "WHERE plan_id=? AND step_key=?",
                (
                    status,
                    json.dumps(evidence_ids if status == "completed" else []),
                    note.strip() or None,
                    now,
                    plan[0],
                    step_key,
                ),
            )
            self._event(db, task_id, "task.plan.step.updated", {
                "plan_id": plan[0],
                "step_key": step_key,
                "status": status,
                "evidence_step_count": len(evidence_ids) if status == "completed" else 0,
                "note": note.strip()[:800],
            })
        return self.read_plan(task_id)

    def record_verification(
        self,
        task_id: str,
        execution_step_id: str,
        verification: dict[str, Any],
        *,
        source_event_id: str | None = None,
    ) -> dict[str, Any]:
        """Append a verifier outcome bound to one completed execution from this task."""
        if not isinstance(execution_step_id, str) or not execution_step_id.strip():
            raise ValueError("execution_step_id must be a non-empty string")
        if not isinstance(verification, dict):
            raise ValueError("verification must be an object")
        status = verification.get("status")
        verifier_id = verification.get("verifier_id")
        evidence = verification.get("evidence", {})
        reason = verification.get("reason")
        if status not in {"verified", "failed", "unknown"}:
            raise ValueError("verification status must be verified, failed, or unknown")
        if not isinstance(verifier_id, str) or not verifier_id.strip() or len(verifier_id) > 180:
            raise ValueError("verification verifier_id must be non-empty text of at most 180 characters")
        if not isinstance(evidence, dict):
            raise ValueError("verification evidence must be an object")
        encoded_evidence = json.dumps(evidence, ensure_ascii=False, separators=(",", ":"))
        if len(encoded_evidence) > 16000:
            raise ValueError("verification evidence exceeds the 16 KB limit")
        if reason is not None and (not isinstance(reason, str) or len(reason) > 1000):
            raise ValueError("verification reason must be text of at most 1000 characters")
        if self.get(task_id) is None:
            raise KeyError("task not found")

        if source_event_id is not None and (
            not isinstance(source_event_id, str) or not source_event_id.strip()
            or len(source_event_id) > 128
        ):
            raise ValueError("source_event_id must be non-empty text of at most 128 characters")
        verification_id = uuid.uuid4().hex
        created_at = _now()
        with transaction(self.db_path) as db:
            db.execute("BEGIN IMMEDIATE")
            if source_event_id is not None:
                existing = db.execute(
                    "SELECT verification_id FROM agent_task_verifications WHERE source_event_id=?",
                    (source_event_id,),
                ).fetchone()
                if existing is not None:
                    existing_id = existing[0]
                    return self.verification_for_step(task_id, execution_step_id) or {"verification_id": existing_id}
            step = db.execute(
                "SELECT tool,status FROM agent_task_steps WHERE task_id=? AND step_id=?",
                (task_id, execution_step_id),
            ).fetchone()
            if step is None:
                raise ValueError("verification step does not belong to this task")
            if step[1] != "completed":
                raise ValueError("verification can only be attached to a completed tool execution")
            if str(step[0] or "").startswith("agent."):
                raise ValueError("internal agent bookkeeping is not an action-verification target")
            db.execute(
                "INSERT INTO agent_task_verifications "
                "(verification_id,task_id,execution_step_id,status,verifier_id,evidence,reason,created_at,source_event_id) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    verification_id, task_id, execution_step_id, status, verifier_id,
                    encoded_evidence, reason, created_at, source_event_id,
                ),
            )
            self._event(db, task_id, "task.step.verification", {
                "verification_id": verification_id,
                "execution_step_id": execution_step_id,
                "status": status,
                "verifier_id": verifier_id,
                "reason": (reason or "")[:1000],
            })
        return self.verification_for_step(task_id, execution_step_id) or {}

    def verification_for_step(self, task_id: str, execution_step_id: str) -> dict[str, Any] | None:
        """Return the latest append-only verification result for one task step."""
        with transaction(self.db_path) as db:
            row = db.execute(
                "SELECT verification_id,status,verifier_id,evidence,reason,created_at "
                "FROM agent_task_verifications WHERE task_id=? AND execution_step_id=? "
                "ORDER BY created_at DESC,rowid DESC LIMIT 1",
                (task_id, execution_step_id),
            ).fetchone()
        if row is None:
            return None
        try:
            evidence = json.loads(row[3])
        except (TypeError, json.JSONDecodeError):
            evidence = {}
        return {
            "verification_id": row[0],
            "status": row[1],
            "verifier_id": row[2],
            "evidence": evidence if isinstance(evidence, dict) else {},
            "reason": row[4],
            "created_at": row[5],
        }

    def _recover_missing_verifications(self, task_id: str) -> None:
        """Rebuild verification rows from durable completion events after a crash."""
        with transaction(self.db_path) as db:
            rows = db.execute(
                "SELECT e.event_id,e.payload FROM agent_task_events e "
                "WHERE e.task_id=? AND e.event_type='tool.completed' "
                "AND NOT EXISTS (SELECT 1 FROM agent_task_verifications v "
                "WHERE v.source_event_id=e.event_id) ORDER BY e.rowid DESC LIMIT 500",
                (task_id,),
            ).fetchall()
        for event_id, encoded_payload in reversed(rows):
            try:
                payload = json.loads(encoded_payload)
            except (TypeError, json.JSONDecodeError):
                continue
            if not isinstance(payload, dict):
                continue
            verification = payload.get("verification")
            invocation_id = payload.get("invocation_id")
            if not isinstance(verification, dict) or not invocation_id:
                continue
            with transaction(self.db_path) as db:
                step = db.execute(
                    "SELECT s.step_id,s.status,s.tool FROM agent_task_steps s "
                    "WHERE s.task_id=? AND s.invocation_id=? "
                    "AND NOT EXISTS (SELECT 1 FROM agent_task_verifications v "
                    "WHERE v.task_id=s.task_id AND v.execution_step_id=s.step_id) "
                    "ORDER BY s.position DESC LIMIT 1",
                    (task_id, invocation_id),
                ).fetchone()
            if not step or step[1] != "completed" or step[2] != payload.get("tool"):
                continue
            self.record_verification(
                task_id, step[0], verification, source_event_id=event_id
            )

    def plan_blockers(self, task_id: str) -> list[dict[str, Any]]:
        context = self.read_plan(task_id)
        plan = context.get("plan")
        if not plan:
            return []
        return [
            {
                "kind": "plan_step",
                "id": item["plan_step_id"],
                "step_key": item["step_key"],
                "status": "blocked" if item["step_key"] in context["invalidated_steps"] else item["status"],
                "description": item["description"],
            }
            for item in plan["steps"]
            if item["status"] not in {"completed", "skipped"} or item["step_key"] in context["invalidated_steps"]
        ]

    def _resolved_edit_conflicts(self, task_id: str) -> set[str]:
        """Keep rejected preflights in history, never as completion evidence.

        An edit stopped before approval can be superseded by the same patch
        after verified inspection and separately approved execution. Derive
        this from current verification rows so revoked evidence fails closed.
        """
        conflicts = {}
        inspected = {}
        resolved = set()
        for step in self.steps(task_id):
            tool = step["tool"]
            if tool not in {"workspace.edit_file", "workspace.inspect_file"}:
                continue
            try:
                args = json.loads(step["arguments"] or "{}")
                result = json.loads(step["result"] or "{}")
            except (TypeError, ValueError):
                continue
            if not isinstance(args, dict) or not isinstance(result, dict):
                continue
            path = args.get("path")
            if not isinstance(path, str) or not path:
                continue
            patch = (path, args.get("old_text"), args.get("new_text"))
            key = step["step_id"]
            if tool == "workspace.edit_file":
                if not all(isinstance(field, str) for field in patch):
                    continue
                if (step["status"] == "blocked" and not step["approval_required"]
                        and result.get("conflict") is True
                        and result.get("expected_sha256") == args.get("expected_sha256")):
                    conflicts.setdefault(patch, []).append(key)
                    inspected.pop(path, None)
                    continue
            if not conflicts or step["status"] != "completed":
                continue
            check = self.verification_for_step(task_id, key) or {}
            if check.get("status") != "verified" or check.get("verifier_id") != tool + ".postcondition":
                continue
            evidence = check.get("evidence", {})
            if tool == "workspace.inspect_file":
                digest = evidence.get("sha256")
                if isinstance(digest, str) and re.fullmatch("[a-f0-9]{64}", digest):
                    inspected[path] = digest
            else:
                before = inspected.pop(path, None)
                if (before and step["approval_required"]
                        and str(args.get("expected_sha256")).casefold() == before == evidence.get("sha256_before")
                        and evidence.get("sha256") == result.get("sha256")
                        and evidence.get("sha256") and before != evidence["sha256"]):
                    resolved.update(conflicts.pop(patch, []))
        return resolved

    def completion_blockers(self, task_id):
        blockers = super().completion_blockers(task_id)
        if any(b.get("tool") == "workspace.edit_file" and b["status"] == "blocked" for b in blockers):
            resolved = self._resolved_edit_conflicts(task_id)
            blockers = [b for b in blockers if b["kind"] != "step" or b["id"] not in resolved]
        blockers.extend(self.plan_blockers(task_id))
        return blockers

    def can_complete(self, task_id):
        return not self.completion_blockers(task_id)

    def context(self, task_id):
        context = super().context(task_id)
        if context is not None:
            context["plan"] = self.read_plan(task_id)
        return context

    def apply_runtime_event(self, task_id, runtime_event_id, event_type, payload):
        tool_id = str(payload.get("tool") or "")
        if tool_id.startswith("agent.plan_"):
            with transaction(self.db_path) as db:
                if db.execute(
                    "SELECT 1 FROM agent_task_processed_events WHERE runtime_event_id=?",
                    (runtime_event_id,),
                ).fetchone():
                    return
                self._event(db, task_id, event_type, payload)
                db.execute(
                    "INSERT INTO agent_task_processed_events VALUES(?,?)",
                    (runtime_event_id, task_id),
                )
            return
        with transaction(self.db_path) as db:
            already_processed = db.execute(
                "SELECT 1 FROM agent_task_processed_events WHERE runtime_event_id=?",
                (runtime_event_id,),
            ).fetchone()
        if not already_processed:
            super().apply_runtime_event(task_id, runtime_event_id, event_type, payload)
        if event_type == "tool.completed":
            self._recover_missing_verifications(task_id)
