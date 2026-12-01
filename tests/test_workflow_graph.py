import uuid

from chimera.workflow_engine import (
    RiskLevel,
    StepDependency,
    StepState,
    WorkflowPlan,
    WorkflowStep,
)
from chimera.workflow_graph import build_workflow_graph


def make_step(position, objective, dependencies=()):
    return WorkflowStep(
        step_id=uuid.uuid4().hex,
        position=position,
        objective=objective,
        capability="workspace",
        tool="list_files",
        arguments={},
        dependencies=list(dependencies),
        expected_output="Verified workflow output",
        risk_level=RiskLevel.SAFE,
        required_permissions=["workspace.read"],
        approval_required=False,
        execution_state=StepState.PENDING,
    )


def make_plan(steps):
    return WorkflowPlan(
        plan_id=uuid.uuid4().hex,
        task_id=uuid.uuid4().hex,
        objective="Visualize a dependency-aware workflow",
        steps=steps,
        created_at="2026-11-30T00:00:00Z",
        status="pending",
    )


def test_dependency_graph_builds_parallel_stages_and_converging_edges():
    first = make_step(0, "Inspect source")
    second = make_step(1, "Analyze source", [StepDependency(first.step_id, "data")])
    third = make_step(2, "Inspect metadata", [StepDependency(first.step_id, "order")])
    fourth = make_step(3, "Create summary", [
        StepDependency(second.step_id, "data"),
        StepDependency(third.step_id, "data"),
    ])
    plan = make_plan([first, second, third, fourth])

    graph = build_workflow_graph(plan)

    assert graph.layers == (
        (first.step_id,),
        (second.step_id, third.step_id),
        (fourth.step_id,),
    )
    assert {
        (edge["from_step_id"], edge["to_step_id"], edge["dependency_type"])
        for edge in graph.edges
    } == {
        (first.step_id, second.step_id, "data"),
        (first.step_id, third.step_id, "order"),
        (second.step_id, fourth.step_id, "data"),
        (third.step_id, fourth.step_id, "data"),
    }
    assert graph.unresolved_step_ids == ()
    assert graph.warnings == ()


def test_independent_steps_share_the_first_stage_and_plan_is_not_mutated():
    first = make_step(0, "Read files")
    second = make_step(1, "Inspect running applications")
    plan = make_plan([first, second])
    original_states = [step.execution_state for step in plan.steps]

    graph = build_workflow_graph(plan)

    assert graph.layers == ((first.step_id, second.step_id),)
    assert graph.edges == ()
    assert [step.execution_state for step in plan.steps] == original_states


def test_missing_prerequisite_and_dependents_are_marked_unresolved():
    missing_id = "missing-source-step"
    first = make_step(0, "Analyze unavailable artifact", [
        StepDependency(missing_id, "data")
    ])
    second = make_step(1, "Create report", [
        StepDependency(first.step_id, "data")
    ])
    graph = build_workflow_graph(make_plan([first, second]))

    assert graph.layers == ()
    assert set(graph.unresolved_step_ids) == {first.step_id, second.step_id}
    missing_edges = [edge for edge in graph.edges if edge["missing"]]
    assert len(missing_edges) == 1
    assert missing_edges[0]["from_step_id"] == missing_id
    assert missing_edges[0]["to_step_id"] == first.step_id
    assert any("references missing prerequisite" in warning for warning in graph.warnings)


def test_dependency_cycle_and_downstream_steps_are_not_placed_in_ready_stages():
    first_id, second_id = uuid.uuid4().hex, uuid.uuid4().hex
    first = make_step(0, "First cyclic step", [StepDependency(second_id, "order")])
    second = make_step(1, "Second cyclic step", [StepDependency(first_id, "order")])
    third = make_step(2, "Depends on cycle", [StepDependency(second_id, "data")])
    first.step_id = first_id
    second.step_id = second_id

    graph = build_workflow_graph(make_plan([first, second, third]))

    assert graph.layers == ()
    assert set(graph.unresolved_step_ids) == {first_id, second_id, third.step_id}
    assert any("dependency cycle" in warning for warning in graph.warnings)


def test_duplicate_step_ids_are_reported_as_graph_ambiguity():
    shared_id = uuid.uuid4().hex
    first = make_step(0, "First identity")
    second = make_step(1, "Duplicate identity")
    first.step_id = shared_id
    second.step_id = shared_id

    graph = build_workflow_graph(make_plan([first, second]))

    assert shared_id in graph.unresolved_step_ids
    assert any("Duplicate step ID" in warning for warning in graph.warnings)
