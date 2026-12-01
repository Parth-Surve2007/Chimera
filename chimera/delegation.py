"""Persistent governance records for bounded child-agent delegation.

Delegated children are separate sessions, always Plan Mode, and restricted by
AgentRuntime to a small workspace-read allowlist. Their prose findings are
untrusted summaries, not verified task evidence.
"""
from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


MAX_DELEGATIONS_PER_TASK = 3
MAX_DELEGATION_OBJECTIVE_LENGTH = 800
MAX_DELEGATION_SUMMARY_LENGTH = 2400

DELEGATED_WORKSPACE_READ_TOOLS = frozenset({
    "workspace.list_files",
    "workspace.inspect_file",
    "workspace.search_files",
    "workspace.search_text",
    "workspace.read_text",
})
DELEGATED_AGENT_TOOLS = frozenset({
    "agent.todo_read",
    "agent.todo_write",
    "agent.skill_list",
    "agent.skill_read",
})
DELEGATED_TOOL_IDS = DELEGATED_WORKSPACE_READ_TOOLS | DELEGATED_AGENT_TOOLS


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class DelegationStore:
    """SQLite ledger for parent/child session relationships and outcomes."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        with sqlite3.connect(self.db_path) as db:
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS agent_delegations (
                    delegation_id TEXT PRIMARY KEY,
                    parent_task_id TEXT NOT NULL,
                    parent_session_id TEXT NOT NULL,
                    child_session_id TEXT UNIQUE,
                    child_task_id TEXT UNIQUE,
                    objective TEXT NOT NULL,
                    mode TEXT NOT NULL DEFAULT 'plan',
                    status TEXT NOT NULL,
                    summary TEXT,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    completed_at TEXT
                )
                """
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_agent_delegations_parent "
                "ON agent_delegations(parent_task_id, created_at)"
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_agent_delegations_parent_session "
                "ON agent_delegations(parent_session_id, status)"
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_agent_delegations_child_session "
                "ON agent_delegations(child_session_id)"
            )

    @staticmethod
    def validate_objective(objective: Any) -> str:
        if not isinstance(objective, str) or not objective.strip():
            raise ValueError("delegated objective must be a non-empty string")
        normalized = " ".join(objective.split())
        if len(normalized) > MAX_DELEGATION_OBJECTIVE_LENGTH:
            raise ValueError(
                f"delegated objective exceeds {MAX_DELEGATION_OBJECTIVE_LENGTH} characters"
            )
        return normalized

    def reserve(self, parent_task_id: str, parent_session_id: str, objective: str) -> str:
        objective = self.validate_objective(objective)
        if not isinstance(parent_task_id, str) or not parent_task_id:
            raise ValueError("parent task ID is invalid")
        if not isinstance(parent_session_id, str) or not parent_session_id:
            raise ValueError("parent session ID is invalid")

        delegation_id = uuid.uuid4().hex
        now = _now()
        with sqlite3.connect(self.db_path) as db:
            db.execute("BEGIN IMMEDIATE")
            parent = db.execute(
                "SELECT session_id,status,mode FROM agent_tasks WHERE task_id=?",
                (parent_task_id,),
            ).fetchone()
            if parent is None or parent[0] != parent_session_id:
                raise ValueError("delegation parent task does not belong to this session")
            if parent[1] not in {"running", "ready"}:
                raise ValueError("only an active parent task can delegate work")
            session = db.execute(
                "SELECT state,workspace,mode FROM agent_sessions WHERE session_id=?",
                (parent_session_id,),
            ).fetchone()
            if session is None or session[0] not in {"reasoning", "idle"}:
                raise ValueError("parent session is unavailable for delegation")
            if not session[1] or session[2] not in {"plan", "build"}:
                raise ValueError("delegation requires a workspace-scoped parent session")
            existing = db.execute(
                "SELECT COUNT(*) FROM agent_delegations WHERE parent_task_id=?",
                (parent_task_id,),
            ).fetchone()[0]
            if existing >= MAX_DELEGATIONS_PER_TASK:
                raise ValueError(
                    f"a task may create at most {MAX_DELEGATIONS_PER_TASK} child agents"
                )
            db.execute(
                """
                INSERT INTO agent_delegations (
                    delegation_id,parent_task_id,parent_session_id,objective,
                    mode,status,created_at,updated_at
                ) VALUES (?,?,?,?,?,?,?,?)
                """,
                (
                    delegation_id, parent_task_id, parent_session_id, objective,
                    "plan", "preparing", now, now,
                ),
            )
        return delegation_id

    def attach_child(
        self,
        delegation_id: str,
        child_session_id: str,
        child_task_id: str,
    ) -> dict[str, Any]:
        if not all(isinstance(item, str) and item for item in (
            delegation_id, child_session_id, child_task_id
        )):
            raise ValueError("child delegation identifiers are invalid")
        now = _now()
        with sqlite3.connect(self.db_path) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT parent_session_id,status FROM agent_delegations WHERE delegation_id=?",
                (delegation_id,),
            ).fetchone()
            if row is None or row[1] != "preparing":
                raise ValueError("delegation reservation is missing or no longer preparing")
            parent = db.execute(
                "SELECT workspace FROM agent_sessions WHERE session_id=?",
                (row[0],),
            ).fetchone()
            child = db.execute(
                "SELECT workspace,mode FROM agent_sessions WHERE session_id=?",
                (child_session_id,),
            ).fetchone()
            task = db.execute(
                "SELECT session_id,mode,status FROM agent_tasks WHERE task_id=?",
                (child_task_id,),
            ).fetchone()
            if not parent or not child or not task:
                raise ValueError("parent, child session, or child task does not exist")
            if child[0] != parent[0] or child[1] != "plan":
                raise ValueError("child must use the exact parent workspace in Plan Mode")
            if task[0] != child_session_id or task[1] != "plan":
                raise ValueError("child task must belong to the child Plan Mode session")
            cursor = db.execute(
                """
                UPDATE agent_delegations
                SET child_session_id=?,child_task_id=?,status='running',updated_at=?
                WHERE delegation_id=? AND status='preparing'
                """,
                (child_session_id, child_task_id, now, delegation_id),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("delegation reservation changed before child attachment")
        result = self.get(delegation_id)
        assert result is not None
        return result

    def finish(
        self,
        delegation_id: str,
        status: str,
        *,
        summary: str | None = None,
        error: str | None = None,
    ) -> bool:
        if status not in {"completed", "failed", "blocked", "cancelled"}:
            raise ValueError("delegation terminal status is invalid")
        summary_value = (
            " ".join(summary.split())[:MAX_DELEGATION_SUMMARY_LENGTH]
            if isinstance(summary, str) else None
        )
        error_value = (
            " ".join(error.split())[:1000]
            if isinstance(error, str) else None
        )
        now = _now()
        with sqlite3.connect(self.db_path) as db:
            cursor = db.execute(
                """
                UPDATE agent_delegations
                SET status=?,summary=?,error=?,updated_at=?,completed_at=?
                WHERE delegation_id=? AND status IN ('preparing','running')
                """,
                (status, summary_value, error_value, now, now, delegation_id),
            )
            return cursor.rowcount == 1

    def get(self, delegation_id: str) -> dict[str, Any] | None:
        with sqlite3.connect(self.db_path) as db:
            row = db.execute(
                "SELECT * FROM agent_delegations WHERE delegation_id=?",
                (delegation_id,),
            ).fetchone()
        return self._decode(row) if row else None

    def get_for_parent(self, delegation_id: str, parent_task_id: str) -> dict[str, Any] | None:
        item = self.get(delegation_id)
        if item is None or item["parent_task_id"] != parent_task_id:
            return None
        return item

    def list_for_parent_task(self, parent_task_id: str, limit: int = 10) -> list[dict[str, Any]]:
        if type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError("delegation list limit must be between 1 and 20")
        with sqlite3.connect(self.db_path) as db:
            rows = db.execute(
                """
                SELECT * FROM agent_delegations WHERE parent_task_id=?
                ORDER BY created_at,delegation_id LIMIT ?
                """,
                (parent_task_id, limit),
            ).fetchall()
        return [self._decode(row) for row in rows]

    def is_child_session(self, session_id: str) -> bool:
        with sqlite3.connect(self.db_path) as db:
            return db.execute(
                "SELECT 1 FROM agent_delegations WHERE child_session_id=? LIMIT 1",
                (session_id,),
            ).fetchone() is not None

    def running_children_for_parent_session(self, session_id: str) -> list[str]:
        with sqlite3.connect(self.db_path) as db:
            rows = db.execute(
                """
                SELECT child_session_id FROM agent_delegations
                WHERE parent_session_id=? AND status IN ('preparing','running')
                  AND child_session_id IS NOT NULL
                ORDER BY created_at
                """,
                (session_id,),
            ).fetchall()
        return [row[0] for row in rows]

    @staticmethod
    def _decode(row) -> dict[str, Any]:
        keys = (
            "delegation_id", "parent_task_id", "parent_session_id",
            "child_session_id", "child_task_id", "objective", "mode",
            "status", "summary", "error", "created_at", "updated_at",
            "completed_at",
        )
        return dict(zip(keys, row))
