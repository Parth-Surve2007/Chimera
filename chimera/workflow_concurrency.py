"""Conservative policy for parallel workflow execution.

Only explicitly enumerated, independent, read-only workspace operations may
share a batch. This module never grants permissions; AgentRuntime remains the
execution authority for every step.
"""
from __future__ import annotations

from typing import Any

MAX_PARALLEL_READS = 3

_PARALLEL_SAFE_WORKSPACE_READS = frozenset({
    "list_files",
    "inspect_file",
    "search_files",
    "search_text",
    "read_text",
})


def is_parallel_safe_read_step(step: Any) -> bool:
    """Return True only for a small, statically governed read-only subset."""
    if getattr(step, "capability", None) != "workspace":
        return False
    if getattr(step, "tool", None) not in _PARALLEL_SAFE_WORKSPACE_READS:
        return False
    if getattr(getattr(step, "risk_level", None), "value", getattr(step, "risk_level", None)) != "safe":
        return False
    if getattr(step, "approval_required", True) is not False:
        return False
    if set(getattr(step, "required_permissions", []) or []) != {"workspace.read"}:
        return False
    if getattr(step, "dependencies", None):
        return False
    if getattr(getattr(step, "execution_state", None), "value", getattr(step, "execution_state", None)) != "ready":
        return False

    arguments = getattr(step, "arguments", None)
    if not isinstance(arguments, dict):
        return False
    for value in arguments.values():
        # Parallel reads must not depend on run-time outputs or opaque objects.
        if isinstance(value, str) and value.startswith("{") and value.endswith("}"):
            return False
        if not isinstance(value, (str, int, float, bool, type(None))):
            return False
    return True


def select_parallel_safe_batch(
    ready_steps: list[Any],
    limit: int = MAX_PARALLEL_READS,
) -> list[Any]:
    """Select the leading safe batch without crossing a serial/approval barrier."""
    if type(limit) is not int or limit < 2:
        raise ValueError("parallel read limit must be an integer of at least 2")
    ordered = sorted(
        (step for step in ready_steps if step is not None),
        key=lambda step: getattr(step, "position", 0),
    )
    batch: list[Any] = []
    for step in ordered:
        if not is_parallel_safe_read_step(step):
            break
        batch.append(step)
        if len(batch) >= min(limit, MAX_PARALLEL_READS):
            break
    return batch if len(batch) >= 2 else []
