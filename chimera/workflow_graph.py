"""Read-only dependency graph projection for persisted Chimera workflows."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class WorkflowGraph:
    """Deterministic topological layout and edge metadata for a workflow plan."""

    layers: tuple[tuple[str, ...], ...]
    edges: tuple[dict[str, Any], ...]
    warnings: tuple[str, ...]
    unresolved_step_ids: tuple[str, ...]


def build_workflow_graph(plan) -> WorkflowGraph:
    """Project a WorkflowPlan into topological stages without mutating execution state.

    Missing references and cycles are surfaced as unresolved nodes. They are not
    silently treated as ready work. Multiple dependency types between the same
    pair of steps are kept as separate labeled edges but count as one prerequisite
    for topological ordering.
    """
    steps = list(getattr(plan, "steps", []) or [])
    warnings: list[str] = []
    by_id: dict[str, Any] = {}
    positions: dict[str, int] = {}
    duplicate_ids: set[str] = set()

    for step in steps:
        step_id = getattr(step, "step_id", None)
        if not isinstance(step_id, str) or not step_id:
            warnings.append("A workflow step has no usable ID and cannot be placed in the graph.")
            continue
        if step_id in by_id:
            duplicate_ids.add(step_id)
            warnings.append(f"Duplicate step ID {step_id[:12]} prevents an unambiguous graph.")
            continue
        by_id[step_id] = step
        positions[step_id] = int(getattr(step, "position", 0))

    edges: list[dict[str, Any]] = []
    parents: dict[str, set[str]] = {step_id: set() for step_id in by_id}
    children: dict[str, set[str]] = {step_id: set() for step_id in by_id}
    missing_targets: set[str] = set()
    seen_edges: set[tuple[str, str, str]] = set()

    for target_id, step in by_id.items():
        for dependency in getattr(step, "dependencies", []) or []:
            source_id = getattr(dependency, "step_id", None)
            dependency_type = str(getattr(dependency, "dependency_type", "unknown") or "unknown")
            key = (str(source_id), target_id, dependency_type)
            if key in seen_edges:
                continue
            seen_edges.add(key)
            exists = source_id in by_id
            edges.append({
                "from_step_id": source_id,
                "to_step_id": target_id,
                "dependency_type": dependency_type,
                "missing": not exists,
            })
            if not exists:
                missing_targets.add(target_id)
                warnings.append(
                    f"Step {target_id[:12]} references missing prerequisite "
                    f"{str(source_id)[:12]} ({dependency_type})."
                )
                continue
            parents[target_id].add(source_id)
            children[source_id].add(target_id)

    indegree = {
        step_id: len(parent_ids)
        for step_id, parent_ids in parents.items()
    }
    unresolved = set(missing_targets) | duplicate_ids
    # Missing prerequisites are intentionally never made ready. Their
    # descendants remain unresolved as Kahn's topological pass cannot release
    # them, which makes the whole dependent chain visible as unsafe to schedule.
    ready = sorted(
        (
            step_id for step_id, degree in indegree.items()
            if degree == 0 and step_id not in unresolved
        ),
        key=lambda step_id: (positions[step_id], step_id),
    )
    layers: list[tuple[str, ...]] = []
    processed: set[str] = set()

    while ready:
        current = ready
        layers.append(tuple(current))
        next_ready: list[str] = []
        for step_id in current:
            processed.add(step_id)
            for child_id in sorted(children[step_id], key=lambda item: (positions[item], item)):
                indegree[child_id] -= 1
                if indegree[child_id] == 0 and child_id not in unresolved:
                    next_ready.append(child_id)
        ready = sorted(set(next_ready), key=lambda item: (positions[item], item))

    unresolved.update(set(by_id) - processed)
    if unresolved:
        cyclic_or_dependent = sorted(unresolved, key=lambda item: (positions.get(item, 0), item))
        warnings.append(
            "Some steps cannot be placed into executable stages because of a dependency "
            "cycle or an unresolved prerequisite: "
            + ", ".join(item[:12] for item in cyclic_or_dependent)
            + "."
        )

    return WorkflowGraph(
        layers=tuple(layers),
        edges=tuple(edges),
        warnings=tuple(dict.fromkeys(warnings)),
        unresolved_step_ids=tuple(sorted(
            unresolved, key=lambda item: (positions.get(item, 0), item)
        )),
    )
