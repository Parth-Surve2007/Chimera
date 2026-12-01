from dataclasses import dataclass, field
from enum import Enum

from chimera.workflow_concurrency import (
    MAX_PARALLEL_READS,
    is_parallel_safe_read_step,
    select_parallel_safe_batch,
)


class Risk(Enum):
    SAFE = "safe"
    LOW = "low"


class State(Enum):
    READY = "ready"
    PENDING = "pending"


@dataclass
class Step:
    step_id: str
    position: int
    capability: str = "workspace"
    tool: str = "list_files"
    arguments: dict = field(default_factory=lambda: {"relative": ".", "recursive": True})
    dependencies: list = field(default_factory=list)
    risk_level: Risk = Risk.SAFE
    required_permissions: list = field(default_factory=lambda: ["workspace.read"])
    approval_required: bool = False
    execution_state: State = State.READY


def test_only_explicit_workspace_read_allowlist_is_parallel_safe():
    assert is_parallel_safe_read_step(Step("one", 0))
    for changes in (
        {"tool": "create_file", "risk_level": Risk.LOW, "required_permissions": ["execution.write"], "approval_required": True},
        {"tool": "run_command", "capability": "computer"},
        {"tool": "extract_strings", "capability": "ghidra"},
        {"dependencies": ["previous-step"]},
        {"arguments": {"path": "{from_step_1}"}},
        {"arguments": {"relative": ["nested", "values"]}},
        {"execution_state": State.PENDING},
        {"risk_level": Risk.LOW},
        {"required_permissions": ["workspace.read", "execution.write"]},
    ):
        step = Step("invalid", 0)
        for key, value in changes.items():
            setattr(step, key, value)
        assert not is_parallel_safe_read_step(step), changes


def test_parallel_batch_is_deterministic_bounded_and_respects_first_barrier():
    steps = [
        Step("three", 2),
        Step("one", 0),
        Step("two", 1),
        Step("write", 3, tool="create_file", risk_level=Risk.LOW,
             required_permissions=["execution.write"], approval_required=True),
        Step("four", 4),
    ]

    batch = select_parallel_safe_batch(steps)

    assert [step.step_id for step in batch] == ["one", "two", "three"]
    assert len(batch) == MAX_PARALLEL_READS
    # One safe read followed by a write barrier is not a parallel batch.
    assert select_parallel_safe_batch([steps[1], steps[3]]) == []
    assert select_parallel_safe_batch([Step("only", 0)]) == []
