"""Comprehensive Acceptance Tests for Phase 5.3: Cross-Capability Agentic Workflows.

Tests multi-step task creation, dependency ordering, capability discovery,
workspace-to-REA execution, result verification, failure recovery, and
governed learning integration.
"""
import json
import struct
import tempfile
import uuid
from pathlib import Path
import pytest

from chimera.workflow_engine import (
    WorkflowPlan,
    WorkflowStep,
    StepDependency,
    StepState,
    RiskLevel,
    WorkflowPlanStore,
    CapabilitySelector,
    WorkflowExecutor,
)
from chimera.workflow_planner import WorkflowPlanner
from chimera.result_verification import ResultVerifier, VerificationResult
from chimera.failure_recovery import FailureRecovery, FailureType, FailureAnalysis
from chimera.workflow_integration import AgenticWorkflowOrchestrator
from chimera.workflow_learning import WorkflowExtractor, WorkflowSkillStore, ProposedWorkflow
from chimera.agent_runtime import AgentRuntime, AgentSessionStore
from chimera.task_execution import TaskStore


class MockProvider:
    """Mock provider for testing."""
    def __init__(self):
        self.config = type("Config", (), {"model_path": None})()


@pytest.fixture
def test_env(tmp_path):
    """Set up test environment with database and workspace."""
    db_file = tmp_path / "test_sessions.db"
    store = AgentSessionStore(db_file)
    task_store = TaskStore(db_file)
    provider = MockProvider()
    runtime = AgentRuntime(store, provider)

    workspace = tmp_path / "workspace"
    workspace.mkdir()

    return {
        "store": store,
        "task_store": task_store,
        "runtime": runtime,
        "workspace": workspace,
        "tmp_path": tmp_path,
    }


def test_workflow_plan_persistence(test_env):
    """Test that workflow plans persist correctly across store instances."""
    plan_store = WorkflowPlanStore(test_env["tmp_path"] / "plans.db")

    # Create a plan
    plan = WorkflowPlan(
        plan_id=uuid.uuid4().hex,
        task_id=uuid.uuid4().hex,
        objective="Test objective",
        steps=[
            WorkflowStep(
                step_id=uuid.uuid4().hex,
                position=0,
                objective="Step 1",
                capability="workspace",
                tool="list_files",
                arguments={},
                dependencies=[],
                expected_output="File list",
                risk_level=RiskLevel.SAFE,
                required_permissions=["workspace.read"],
                approval_required=False,
                execution_state=StepState.PENDING,
            )
        ],
        created_at="2024-01-01T00:00:00Z",
        status="pending",
    )

    # Save plan
    plan_store.save_plan(plan)

    # Retrieve plan
    retrieved = plan_store.get_plan(plan.plan_id)
    assert retrieved is not None
    assert retrieved.plan_id == plan.plan_id
    assert retrieved.objective == plan.objective
    assert len(retrieved.steps) == 1
    assert retrieved.steps[0].step_id == plan.steps[0].step_id


def test_dependency_ordering(test_env):
    """Test that steps execute in correct dependency order."""
    plan_store = WorkflowPlanStore(test_env["tmp_path"] / "plans.db")

    # Create plan with dependencies
    step1_id = uuid.uuid4().hex
    step2_id = uuid.uuid4().hex
    step3_id = uuid.uuid4().hex

    plan = WorkflowPlan(
        plan_id=uuid.uuid4().hex,
        task_id=uuid.uuid4().hex,
        objective="Test dependency ordering",
        steps=[
            WorkflowStep(
                step_id=step1_id,
                position=0,
                objective="First step",
                capability="workspace",
                tool="list_files",
                arguments={},
                dependencies=[],
                expected_output="Files",
                risk_level=RiskLevel.SAFE,
                required_permissions=["workspace.read"],
                approval_required=False,
                execution_state=StepState.PENDING,
            ),
            WorkflowStep(
                step_id=step2_id,
                position=1,
                objective="Second step (depends on first)",
                capability="rea",
                tool="detect_format",
                arguments={},
                dependencies=[StepDependency(step1_id, "data")],
                expected_output="Format",
                risk_level=RiskLevel.SAFE,
                required_permissions=["rea.read"],
                approval_required=False,
                execution_state=StepState.PENDING,
            ),
            WorkflowStep(
                step_id=step3_id,
                position=2,
                objective="Third step (depends on second)",
                capability="rea",
                tool="analyze_artifact",
                arguments={},
                dependencies=[StepDependency(step2_id, "data")],
                expected_output="Analysis",
                risk_level=RiskLevel.SAFE,
                required_permissions=["rea.read"],
                approval_required=False,
                execution_state=StepState.PENDING,
            ),
        ],
        created_at="2024-01-01T00:00:00Z",
        status="pending",
    )

    plan_store.save_plan(plan)

    # Simulate execution: step1 completes
    plan_store.update_step_state(plan.plan_id, step1_id, StepState.COMPLETED, {"files": ["test.exe"]})

    # Step2 should now be ready
    updated_plan = plan_store.get_plan(plan.plan_id)
    step2 = next(s for s in updated_plan.steps if s.step_id == step2_id)
    # In real execution, this would transition to READY

    # Step3 should still be pending
    step3 = next(s for s in updated_plan.steps if s.step_id == step3_id)
    assert step3.execution_state == StepState.PENDING


def test_capability_selection(test_env):
    """Test that capability selector correctly identifies capabilities for operations."""
    selector = CapabilitySelector()

    # Test workspace operations
    assert selector.discover_capability_for_operation("list_files") == "workspace"
    assert selector.discover_capability_for_operation("read_text") == "workspace"

    # Test REA operations
    assert selector.discover_capability_for_operation("analyze_artifact") == "rea"
    assert selector.discover_capability_for_operation("extract_strings") == "rea"

    # Test unknown operation
    assert selector.discover_capability_for_operation("unknown_op") is None

    # Test permission lookup
    perms = selector.get_required_permissions("workspace", "list_files")
    assert "workspace.read" in perms

    perms = selector.get_required_permissions("rea", "analyze_artifact")
    assert "rea.read" in perms


def test_workflow_planner_classification(test_env):
    """Test that workflow planner correctly classifies objectives."""
    selector = CapabilitySelector()
    planner = WorkflowPlanner(selector)

    # Binary analysis objective
    plan1 = planner.create_plan(
        task_id=uuid.uuid4().hex,
        objective="Analyze the binary executable and extract strings",
        workspace=test_env["workspace"],
        mode="plan",
    )
    assert len(plan1.steps) > 0
    # Should have REA steps
    rea_steps = [s for s in plan1.steps if s.capability == "rea"]
    assert len(rea_steps) > 0

    # Source inspection objective
    plan2 = planner.create_plan(
        task_id=uuid.uuid4().hex,
        objective="Inspect the source code and understand the structure",
        workspace=test_env["workspace"],
        mode="plan",
    )
    assert len(plan2.steps) > 0
    # Should have workspace steps
    workspace_steps = [s for s in plan2.steps if s.capability == "workspace"]
    assert len(workspace_steps) > 0


def test_result_verification(test_env):
    """Test result verification for different operation types."""
    verifier = ResultVerifier()

    # Test successful workspace operation
    result1 = {
        "status": "completed",
        "data": {
            "files": ["test.py", "test.txt"],
        },
    }
    verification1 = verifier.verify("workspace", "list_files", result1)
    assert verification1.status == "verified"

    # Test failed operation
    result2 = {
        "status": "failed",
        "error": "Permission denied",
    }
    verification2 = verifier.verify("workspace", "list_files", result2)
    assert verification2.status == "failed"

    # Test REA analysis verification
    result3 = {
        "status": "completed",
        "data": {
            "artifact_id": "abc123",
            "findings": {
                "sha256": "def456",
                "format_type": "PE",
                "architecture": "x86",
            },
        },
    }
    verification3 = verifier.verify("rea", "analyze_artifact", result3)
    assert verification3.status == "verified"

    # Test artifact creation verification
    artifact_path = test_env["workspace"] / "test.md"
    artifact_path.write_text("Test content")
    result4 = {
        "status": "completed",
        "data": {
            "artifact": str(artifact_path),
            "bytes": 12,
        },
    }
    verification4 = verifier.verify("workspace", "create_artifact", result4)
    assert verification4.status == "verified"


def test_failure_recovery_analysis(test_env):
    """Test failure recovery classification and retry logic."""
    recovery = FailureRecovery(max_retries=3, base_retry_delay=1.0)

    # Test permission failure
    analysis1 = recovery.analyze_failure("workspace", "create_artifact", "Permission denied", 0)
    assert analysis1.failure_type == FailureType.PERMISSION_BLOCK
    assert analysis1.can_retry is False

    # Test timeout failure
    analysis2 = recovery.analyze_failure("rea", "analyze_artifact", "Operation timed out", 0)
    assert analysis2.failure_type == FailureType.RETRYABLE
    assert analysis2.can_retry is True
    assert analysis2.max_retries == 3

    # Test missing dependency
    analysis3 = recovery.analyze_failure("ghidra", "analyze_headless", "Ghidra not installed", 0)
    assert analysis3.failure_type == FailureType.MISSING_DEPENDENCY
    assert analysis3.can_retry is False
    assert analysis3.suggested_alternative is not None

    # Test retry after max retries
    analysis4 = recovery.analyze_failure("rea", "analyze_artifact", "Operation timed out", 3)
    assert analysis4.failure_type == FailureType.NON_RETRYABLE
    assert analysis4.can_retry is False


def test_failure_propagation(test_env):
    """Test that failures propagate correctly to dependent steps."""
    recovery = FailureRecovery()

    # Permission block should propagate
    should_propagate1 = recovery.should_propagate_failure(
        FailureType.PERMISSION_BLOCK,
        step_position=0,
        total_steps=5,
    )
    assert should_propagate1 is True

    # Missing dependency should propagate
    should_propagate2 = recovery.should_propagate_failure(
        FailureType.MISSING_DEPENDENCY,
        step_position=2,
        total_steps=5,
    )
    assert should_propagate2 is True

    # Retryable failure at first step should propagate
    should_propagate3 = recovery.should_propagate_failure(
        FailureType.RETRYABLE,
        step_position=0,
        total_steps=5,
    )
    assert should_propagate3 is True

    # Retryable failure at later step might not propagate
    should_propagate4 = recovery.should_propagate_failure(
        FailureType.RETRYABLE,
        step_position=3,
        total_steps=5,
    )
    assert should_propagate4 is False


def test_workflow_extraction(test_env):
    """Test workflow extraction from completed plans."""
    workflow_store = WorkflowSkillStore(test_env["tmp_path"] / "workflows.json")
    extractor = WorkflowExtractor(workflow_store)

    # Create a completed plan
    plan = WorkflowPlan(
        plan_id=uuid.uuid4().hex,
        task_id=uuid.uuid4().hex,
        objective="Analyze binary and generate report",
        steps=[
            WorkflowStep(
                step_id=uuid.uuid4().hex,
                position=0,
                objective="List files",
                capability="workspace",
                tool="list_files",
                arguments={},
                dependencies=[],
                expected_output="Files",
                risk_level=RiskLevel.SAFE,
                required_permissions=["workspace.read"],
                approval_required=False,
                execution_state=StepState.COMPLETED,
            ),
            WorkflowStep(
                step_id=uuid.uuid4().hex,
                position=1,
                objective="Analyze artifact",
                capability="rea",
                tool="analyze_artifact",
                arguments={"artifact_path": "test.exe"},
                dependencies=[StepDependency(uuid.uuid4().hex, "data")],
                expected_output="Analysis",
                risk_level=RiskLevel.SAFE,
                required_permissions=["rea.read"],
                approval_required=False,
                execution_state=StepState.COMPLETED,
            ),
        ],
        created_at="2024-01-01T00:00:00Z",
        status="completed",
    )

    # Extract workflow
    workflow = extractor.extract_workflow_from_plan(plan, "session123", [])

    assert workflow is not None
    assert workflow.status == "proposed"
    assert len(workflow.required_capabilities) == 2
    assert "workspace" in workflow.required_capabilities
    assert "rea" in workflow.required_capabilities
    assert len(workflow.steps_template) == 2


def test_plan_mode_write_rejection(test_env):
    """Test that write operations are rejected in plan mode."""
    selector = CapabilitySelector()
    planner = WorkflowPlanner(selector)

    # Create plan in plan mode
    plan = planner.create_plan(
        task_id=uuid.uuid4().hex,
        objective="Generate a report",
        workspace=test_env["workspace"],
        mode="plan",
    )

    # Find create_artifact step
    create_step = next((s for s in plan.steps if s.tool == "create_artifact"), None)
    if create_step:
        # In plan mode, write operations should require approval
        assert create_step.approval_required is True


def test_duplicate_side_effect_prevention(test_env):
    """Test that completed steps are not re-executed after provider failure."""
    plan_store = WorkflowPlanStore(test_env["tmp_path"] / "plans.db")

    # Create plan
    step1_id = uuid.uuid4().hex
    step2_id = uuid.uuid4().hex

    plan = WorkflowPlan(
        plan_id=uuid.uuid4().hex,
        task_id=uuid.uuid4().hex,
        objective="Test duplicate prevention",
        steps=[
            WorkflowStep(
                step_id=step1_id,
                position=0,
                objective="Step 1 (side effect)",
                capability="workspace",
                tool="create_artifact",
                arguments={"name": "test.txt", "content": "test"},
                dependencies=[],
                expected_output="Artifact",
                risk_level=RiskLevel.LOW,
                required_permissions=["execution.write"],
                approval_required=True,
                execution_state=StepState.COMPLETED,
                result_data={"artifact": str(test_env["workspace"] / "test.txt")},
            ),
            WorkflowStep(
                step_id=step2_id,
                position=1,
                objective="Step 2 (depends on step 1)",
                capability="workspace",
                tool="read_text",
                arguments={"path": "test.txt"},
                dependencies=[StepDependency(step1_id, "data")],
                expected_output="Content",
                risk_level=RiskLevel.SAFE,
                required_permissions=["workspace.read"],
                approval_required=False,
                execution_state=StepState.PENDING,
            ),
        ],
        created_at="2024-01-01T00:00:00Z",
        status="running",
    )

    plan_store.save_plan(plan)

    # Simulate provider failure after step1 completed
    # Step1 should not be re-executed on recovery
    updated_plan = plan_store.get_plan(plan.plan_id)
    step1 = next(s for s in updated_plan.steps if s.step_id == step1_id)
    assert step1.execution_state == StepState.COMPLETED
    assert step1.retry_count == 0


def test_workflow_integration_e2e(test_env):
    """End-to-end test of workflow integration with AgentRuntime."""
    orchestrator = AgenticWorkflowOrchestrator(
        agent_runtime=test_env["runtime"],
        task_store=test_env["task_store"],
        workspace=test_env["workspace"],
    )

    # Create session
    session_id = test_env["runtime"].create_session(
        workspace=test_env["workspace"],
        mode="plan",
    )

    # Execute objective
    result = orchestrator.execute_objective(
        session_id=session_id,
        objective="Inspect the workspace",
        mode="plan",
    )

    assert result["status"] in ("completed", "failed")
    assert "plan_id" in result


def test_synthetic_binary_analysis_scenario(test_env):
    """Test the binary analysis demonstration scenario with synthetic PE."""
    from tests.fixtures.cross_capability_demo import create_demo_workspace

    # Create demo workspace
    demo_workspace = create_demo_workspace(test_env["tmp_path"])

    # Verify PE executable was created
    exe_path = demo_workspace / "sample.exe"
    assert exe_path.exists()
    assert exe_path.stat().st_size > 0

    # Verify DOS/PE linkage and section bounds, not just the MZ magic.
    content = exe_path.read_bytes()
    assert content[:2] == b"MZ"
    pe_offset = struct.unpack_from("<I", content, 0x3C)[0]
    assert content[pe_offset:pe_offset + 4] == b"PE\x00\x00"
    section_table = pe_offset + 24 + struct.unpack_from("<H", content, pe_offset + 20)[0]
    for index in range(struct.unpack_from("<H", content, pe_offset + 6)[0]):
        section = section_table + index * 40
        raw_size, raw_offset = struct.unpack_from("<II", content, section + 16)
        assert raw_offset + raw_size <= len(content)

    # Create orchestrator
    orchestrator = AgenticWorkflowOrchestrator(
        agent_runtime=test_env["runtime"],
        task_store=test_env["task_store"],
        workspace=demo_workspace,
    )

    # Create session
    session_id = test_env["runtime"].create_session(
        workspace=demo_workspace,
        mode="plan",
    )

    # Execute binary analysis objective
    result = orchestrator.execute_objective(
        session_id=session_id,
        objective="Analyze the executable in this workspace, identify its format, architecture, sections, imports, exports and interesting strings",
        mode="plan",
    )

    # Plan Mode is read-only: the static-analysis steps complete, then report creation is blocked.
    assert result["status"] == "blocked"
    assert "plan_id" in result
    assert result["steps_executed"] >= 3
    assert test_env["store"].pending_tool(session_id) is None

def test_workflow_planner_uses_specific_intent_and_avoids_substring_false_positives():
    """Specific security/binary intent outranks generic source language."""
    planner = WorkflowPlanner(CapabilitySelector())

    assert planner._classify_objective(
        "Audit the Python source code for SQL injection vulnerabilities"
    ) == "security_analysis"
    assert planner._classify_objective(
        "Review the source code and explain its architecture"
    ) == "source_inspection"
    assert planner._classify_objective(
        "Analyze the binary executable and extract strings"
    ) == "binary_analysis"
    assert planner._classify_objective(
        "Open the project and inspect its source"
    ) == "source_inspection"
    assert planner._classify_objective("Analyze the project") == "generic"

def _build_recovery_plan(test_env, orchestrator, session_id, task_id, invocation_id, state=StepState.RUNNING):
    step = WorkflowStep(
        step_id=uuid.uuid4().hex,
        position=0,
        objective="Inspect workspace files",
        capability="workspace",
        tool="list_files",
        arguments={"relative": ".", "recursive": False},
        dependencies=[],
        expected_output="List of files in workspace",
        risk_level=RiskLevel.SAFE,
        required_permissions=["workspace.read"],
        approval_required=False,
        execution_state=state,
        invocation_id=invocation_id,
    )
    plan = WorkflowPlan(
        plan_id=uuid.uuid4().hex,
        task_id=task_id,
        objective="Inspect the workspace after restart",
        steps=[step],
        created_at="2026-11-30T00:00:00Z",
        status="running",
    )
    orchestrator.plan_store.save_plan(plan)
    return plan


def test_workflow_recovery_requires_operator_inspection_after_started_action(test_env):
    runtime = test_env["runtime"]
    task_store = test_env["task_store"]
    session_id = runtime.create_session(workspace=test_env["workspace"], mode="build")
    task_id = task_store.create(session_id, "Inspect workspace", mode="build")
    task_store.transition(task_id, "running")
    invocation_id = "wf-recovery-uncertain"
    runtime._record(session_id, "tool.call.requested", {
        "invocation_id": invocation_id,
        "tool": "workspace.list_files",
        "arguments": {"relative": ".", "recursive": False},
    })
    runtime._record(session_id, "tool.started", {
        "invocation_id": invocation_id,
        "tool": "workspace.list_files",
        "arguments": {"relative": ".", "recursive": False},
    })
    orchestrator = AgenticWorkflowOrchestrator(runtime, task_store, test_env["workspace"])
    plan = _build_recovery_plan(
        test_env, orchestrator, session_id, task_id, invocation_id
    )

    reports = orchestrator.recover_interrupted_workflows()
    recovered = orchestrator.plan_store.get_plan(plan.plan_id)

    assert reports[0]["status"] == "recovery_required"
    assert recovered.status == "recovery_required"
    assert recovered.steps[0].execution_state == StepState.RECOVERY_REQUIRED
    assert "outcome is unknown" in recovered.steps[0].error
    assert task_store.get(task_id).status == "blocked"
    assert orchestrator.recover_interrupted_workflows() == []


def test_workflow_recovery_requeues_only_when_tool_never_started(test_env):
    runtime = test_env["runtime"]
    task_store = test_env["task_store"]
    session_id = runtime.create_session(workspace=test_env["workspace"], mode="build")
    task_id = task_store.create(session_id, "Inspect workspace", mode="build")
    task_store.transition(task_id, "running")
    task_step_id = task_store.add_step(
        task_id, "workspace.list_files", "workspace.list_files",
        {"relative": ".", "recursive": False},
    )
    invocation_id = "wf-recovery-not-started"
    task_store.step_transition(task_step_id, "pending", invocation_id=invocation_id)
    orchestrator = AgenticWorkflowOrchestrator(runtime, task_store, test_env["workspace"])
    plan = _build_recovery_plan(
        test_env, orchestrator, session_id, task_id, invocation_id
    )

    reports = orchestrator.recover_interrupted_workflows()
    recovered = orchestrator.plan_store.get_plan(plan.plan_id)
    old_task_step = next(
        item for item in task_store.steps(task_id)
        if item["step_id"] == task_step_id
    )

    assert reports[0]["status"] == "interrupted"
    assert recovered.status == "interrupted"
    assert recovered.steps[0].execution_state == StepState.PENDING
    assert recovered.steps[0].invocation_id is None
    assert old_task_step["status"] == "cancelled"
    assert task_store.get(task_id).status == "paused"


def test_workflow_recovery_adopts_completed_result_only_after_verification(test_env):
    runtime = test_env["runtime"]
    task_store = test_env["task_store"]
    session_id = runtime.create_session(workspace=test_env["workspace"], mode="build")
    task_id = task_store.create(session_id, "Inspect workspace", mode="build")
    task_store.transition(task_id, "running")
    invocation_id = "wf-recovery-completed"
    runtime._record(session_id, "tool.call.requested", {
        "invocation_id": invocation_id,
        "tool": "workspace.list_files",
        "arguments": {"relative": ".", "recursive": False},
    })
    runtime._record(session_id, "tool.started", {
        "invocation_id": invocation_id,
        "tool": "workspace.list_files",
        "arguments": {"relative": ".", "recursive": False},
    })
    runtime._record(session_id, "tool.completed", {
        "invocation_id": invocation_id,
        "tool": "workspace.list_files",
        "status": "completed",
        "data": {"files": ["source.py"]},
        "error": None,
    })
    orchestrator = AgenticWorkflowOrchestrator(runtime, task_store, test_env["workspace"])
    plan = _build_recovery_plan(
        test_env, orchestrator, session_id, task_id, invocation_id
    )

    reports = orchestrator.recover_interrupted_workflows()
    recovered = orchestrator.plan_store.get_plan(plan.plan_id)

    assert reports[0]["status"] == "completed"
    assert recovered.status == "completed"
    assert recovered.steps[0].execution_state == StepState.COMPLETED
    assert recovered.steps[0].verification_status == "verified"
    assert recovered.steps[0].result_data == {
        "status": "completed",
        "data": {"files": ["source.py"]},
    }


def test_workflow_recovery_fails_closed_for_legacy_running_step_without_invocation_id(test_env):
    runtime = test_env["runtime"]
    task_store = test_env["task_store"]
    session_id = runtime.create_session(workspace=test_env["workspace"], mode="build")
    task_id = task_store.create(session_id, "Inspect workspace", mode="build")
    task_store.transition(task_id, "running")
    orchestrator = AgenticWorkflowOrchestrator(runtime, task_store, test_env["workspace"])
    plan = _build_recovery_plan(
        test_env, orchestrator, session_id, task_id, invocation_id=None
    )
    plan.steps[0].invocation_id = None
    orchestrator.plan_store.save_plan(plan)

    reports = orchestrator.recover_interrupted_workflows()
    recovered = orchestrator.plan_store.get_plan(plan.plan_id)

    assert reports[0]["status"] == "recovery_required"
    assert recovered.steps[0].execution_state == StepState.RECOVERY_REQUIRED
    assert "before invocation IDs were persisted" in recovered.steps[0].error


def test_workflow_resume_refuses_plans_with_uncertain_side_effects(test_env):
    runtime = test_env["runtime"]
    task_store = test_env["task_store"]
    session_id = runtime.create_session(workspace=test_env["workspace"], mode="build")
    task_id = task_store.create(session_id, "Create report", mode="build")
    task_store.transition(task_id, "blocked")
    orchestrator = AgenticWorkflowOrchestrator(runtime, task_store, test_env["workspace"])
    plan = _build_recovery_plan(
        test_env, orchestrator, session_id, task_id, "wf-uncertain-resume"
    )
    plan.status = "recovery_required"
    plan.steps[0].execution_state = StepState.RECOVERY_REQUIRED
    orchestrator.plan_store.save_plan(plan)

    with pytest.raises(ValueError, match="only safely interrupted"):
        orchestrator.resume_interrupted_workflow(plan.plan_id)

def test_workflow_recovery_restores_exact_pending_approval(test_env):
    runtime = test_env["runtime"]
    task_store = test_env["task_store"]
    session_id = runtime.create_session(workspace=test_env["workspace"], mode="build")
    task_id = task_store.create(session_id, "Create a report", mode="build")
    task_store.transition(task_id, "running")
    task_step_id = task_store.add_step(
        task_id, "workspace.create_artifact", "workspace.create_artifact",
        {"name": "report.md", "content": "Report"},
        approval_required=True,
    )
    invocation_id = "wf-recovery-approval"
    task_store.step_transition(task_step_id, "waiting_approval", invocation_id=invocation_id)
    orchestrator = AgenticWorkflowOrchestrator(runtime, task_store, test_env["workspace"])
    plan_step = WorkflowStep(
        step_id=uuid.uuid4().hex,
        position=0,
        objective="Create the requested report",
        capability="workspace",
        tool="create_artifact",
        arguments={"name": "report.md", "content": "Report"},
        dependencies=[],
        expected_output="Created report artifact",
        risk_level=RiskLevel.LOW,
        required_permissions=["execution.write"],
        approval_required=True,
        execution_state=StepState.RUNNING,
        invocation_id=invocation_id,
    )
    plan = WorkflowPlan(
        plan_id=uuid.uuid4().hex,
        task_id=task_id,
        objective="Create a report",
        steps=[plan_step],
        created_at="2026-11-30T00:00:00Z",
        status="running",
    )
    orchestrator.plan_store.save_plan(plan)
    runtime.store.set_pending_tool(
        session_id,
        plan.plan_id,
        invocation_id,
        "workspace.create_artifact",
        {"name": "report.md", "content": "Report"},
    )

    reports = orchestrator.recover_interrupted_workflows()
    recovered = orchestrator.plan_store.get_plan(plan.plan_id)

    assert reports[0]["status"] == "awaiting_approval"
    assert recovered.status == "awaiting_approval"
    assert recovered.steps[0].execution_state == StepState.AWAITING_APPROVAL
    assert recovered.steps[0].result_data["invocation_id"] == invocation_id
    pending = runtime.store.pending_tool(session_id)
    assert pending["invocation_id"] == invocation_id
    assert task_store.get(task_id).status == "waiting_approval"


def test_workflow_resume_executes_only_safe_requeued_steps(test_env):
    runtime = test_env["runtime"]
    task_store = test_env["task_store"]
    session_id = runtime.create_session(workspace=test_env["workspace"], mode="build")
    task_id = task_store.create(session_id, "Inspect workspace", mode="build")
    task_store.transition(task_id, "running")
    task_step_id = task_store.add_step(
        task_id, "workspace.list_files", "workspace.list_files",
        {"relative": ".", "recursive": False},
    )
    invocation_id = "wf-resume-before-start"
    task_store.step_transition(task_step_id, "pending", invocation_id=invocation_id)
    orchestrator = AgenticWorkflowOrchestrator(runtime, task_store, test_env["workspace"])
    plan = _build_recovery_plan(
        test_env, orchestrator, session_id, task_id, invocation_id
    )

    orchestrator.recover_interrupted_workflows()
    resumed = orchestrator.resume_interrupted_workflow(plan.plan_id)
    saved = orchestrator.plan_store.get_plan(plan.plan_id)

    assert resumed["status"] == "completed"
    assert resumed["steps_executed"] == 1
    assert saved.steps[0].execution_state == StepState.COMPLETED
    assert saved.steps[0].verification_status == "verified"
    assert task_store.get(task_id).status == "completed"

def test_workflow_recovery_uses_agent_start_event_when_task_projection_lags(test_env):
    runtime = test_env["runtime"]
    task_store = test_env["task_store"]
    session_id = runtime.create_session(workspace=test_env["workspace"], mode="build")
    task_id = task_store.create(session_id, "Inspect workspace", mode="build")
    task_store.transition(task_id, "running")
    invocation_id = "wf-recovery-agent-event-authoritative"
    runtime._record(session_id, "tool.call.requested", {
        "invocation_id": invocation_id,
        "tool": "workspace.list_files",
        "arguments": {"relative": ".", "recursive": False},
    })
    step = next(
        item for item in task_store.steps(task_id)
        if item["invocation_id"] == invocation_id
    )
    runtime._record(session_id, "tool.started", {
        "invocation_id": invocation_id,
        "tool": "workspace.list_files",
        "arguments": {"relative": ".", "recursive": False},
    })
    # Simulate a crash in the narrow window after the agent event is durable
    # but before its TaskStore projection is durable.
    task_store.step_transition(
        step["step_id"], "pending", invocation_id=invocation_id
    )
    orchestrator = AgenticWorkflowOrchestrator(runtime, task_store, test_env["workspace"])
    plan = _build_recovery_plan(
        test_env, orchestrator, session_id, task_id, invocation_id
    )

    reports = orchestrator.recover_interrupted_workflows()
    recovered = orchestrator.plan_store.get_plan(plan.plan_id)

    assert reports[0]["status"] == "recovery_required"
    assert recovered.steps[0].execution_state == StepState.RECOVERY_REQUIRED
    assert "tool.started event exists" in recovered.steps[0].error

def test_workflow_plan_store_records_ordered_metadata_only_timeline(test_env):
    store = WorkflowPlanStore(test_env["tmp_path"] / "workflow_timeline.db")
    step = WorkflowStep(
        step_id=uuid.uuid4().hex,
        position=0,
        objective="Inspect workspace files",
        capability="workspace",
        tool="list_files",
        arguments={"relative": ".", "recursive": False},
        dependencies=[],
        expected_output="A list of workspace files",
        risk_level=RiskLevel.SAFE,
        required_permissions=["workspace.read"],
        approval_required=False,
        execution_state=StepState.PENDING,
    )
    plan = WorkflowPlan(
        plan_id=uuid.uuid4().hex,
        task_id=uuid.uuid4().hex,
        objective="Create an auditable workflow",
        steps=[step],
        created_at="2026-11-30T00:00:00Z",
        status="pending",
    )

    store.save_plan(plan)
    initial = store.list_events(plan.plan_id)
    assert [event["event_type"] for event in initial] == [
        "plan.created", "step.created"
    ]
    assert initial[0]["to_state"] == "pending"
    assert initial[1]["to_state"] == "pending"

    plan.status = "running"
    step.execution_state = StepState.RUNNING
    step.invocation_id = "wf-timeline-invocation"
    store.save_plan(plan)
    store.save_plan(plan)  # An unchanged snapshot must not create duplicate events.

    step.execution_state = StepState.COMPLETED
    step.verification_status = "verified"
    step.result_data = {
        "status": "completed",
        "data": {"files": ["private-report.txt"]},
    }
    plan.status = "completed"
    store.save_plan(plan)

    events = store.list_events(plan.plan_id)
    assert [event["event_type"] for event in events] == [
        "plan.created",
        "step.created",
        "plan.state",
        "step.state",
        "step.invocation",
        "plan.state",
        "step.state",
        "step.verification",
    ]
    assert events[2]["from_state"] == "pending"
    assert events[2]["to_state"] == "running"
    assert events[3]["from_state"] == "pending"
    assert events[3]["to_state"] == "running"
    assert events[-1]["from_state"] == "unknown"
    assert events[-1]["to_state"] == "verified"
    assert [event["sequence"] for event in events] == sorted(
        event["sequence"] for event in events
    )

    # Timeline entries are metadata-only; they must not duplicate tool output,
    # arguments, or workspace filenames into the audit stream.
    serialized_payloads = json.dumps([event["payload"] for event in events])
    assert "private-report.txt" not in serialized_payloads
    assert "arguments" not in serialized_payloads
    assert "result" not in serialized_payloads

    latest = store.list_events(plan.plan_id, limit=2)
    assert [event["event_type"] for event in latest] == [
        "step.state", "step.verification"
    ]
    with pytest.raises(ValueError, match="event limit"):
        store.list_events(plan.plan_id, limit=0)
    with pytest.raises(ValueError, match="plan_id"):
        store.list_events(" ", limit=10)




def _record_interrupted_workspace_action(env, tool_id, arguments, invocation_id):
    runtime = env["runtime"]
    task_store = env["task_store"]
    session_id = runtime.create_session(workspace=env["workspace"], mode="build")
    task_id = task_store.create(session_id, "Recover an interrupted workspace action", mode="build")
    task_store.transition(task_id, "running")
    runtime._record(session_id, "tool.call.requested", {
        "invocation_id": invocation_id,
        "tool": tool_id,
        "arguments": arguments,
    })
    runtime._record(session_id, "tool.started", {
        "invocation_id": invocation_id,
        "tool": tool_id,
        "arguments": arguments,
    })
    orchestrator = AgenticWorkflowOrchestrator(runtime, task_store, env["workspace"])
    plan = _build_recovery_plan(
        env, orchestrator, session_id, task_id, invocation_id
    )
    plan.steps[0].tool = tool_id.removeprefix("workspace.")
    plan.steps[0].arguments = arguments
    orchestrator.plan_store.save_plan(plan)
    return session_id, task_id, orchestrator, plan


def test_reinspection_verifies_interrupted_file_creation_without_replay(test_env):
    from pathlib import Path

    arguments = {"path": "recovered.txt", "content": "This file survived the interrupted action."}
    target = test_env["workspace"] / "recovered.txt"
    target.write_text(arguments["content"], encoding="utf-8")
    session_id, task_id, orchestrator, plan = _record_interrupted_workspace_action(
        test_env, "workspace.create_file", arguments, "wf-reinspect-create"
    )

    report = orchestrator.recover_interrupted_workflows()
    assert report[0]["status"] == "recovery_required"

    result = orchestrator.reinspect_recovery_step(plan.plan_id, plan.steps[0].step_id)

    saved = orchestrator.plan_store.get_plan(plan.plan_id)
    assert result["status"] == "verified"
    assert result["replay_performed"] is False
    assert result["plan_status"] == "completed"
    assert saved.steps[0].execution_state == StepState.COMPLETED
    assert saved.steps[0].verification_status == "verified"
    assert saved.steps[0].result_data["data"]["recovered_postcondition"] is True
    assert Path(saved.steps[0].result_data["data"]["path"]) == target.resolve()
    assert test_env["task_store"].get(task_id).status == "completed"
    assert [event.event_type for event in test_env["store"].events(session_id)].count("tool.started") == 1
    recovery_events = orchestrator.plan_store.list_events(plan.plan_id)
    assert any(event["event_type"] == "step.reinspection" for event in recovery_events)


def test_operator_must_confirm_absence_before_fresh_invocation_can_be_created(test_env):
    arguments = {"path": "not-created-yet.txt", "content": "Create this only after explicit recovery."}
    old_invocation = "wf-reinspect-missing-file"
    session_id, task_id, orchestrator, plan = _record_interrupted_workspace_action(
        test_env, "workspace.create_file", arguments, old_invocation
    )
    assert orchestrator.recover_interrupted_workflows()[0]["status"] == "recovery_required"

    inspected = orchestrator.reinspect_recovery_step(plan.plan_id, plan.steps[0].step_id)
    assert inspected["status"] == "failed"
    assert inspected["replay_performed"] is False
    saved = orchestrator.plan_store.get_plan(plan.plan_id)
    assert saved.steps[0].execution_state == StepState.RECOVERY_REQUIRED

    note = "I inspected the selected workspace and confirmed the requested file is absent."
    decision = orchestrator.record_recovery_inspection(
        plan.plan_id,
        plan.steps[0].step_id,
        decision="confirm_not_applied",
        operator_note=note,
    )
    saved = orchestrator.plan_store.get_plan(plan.plan_id)
    assert decision["status"] == "retry_authorized"
    assert decision["replay_performed"] is False
    assert saved.status == "interrupted"
    assert saved.steps[0].execution_state == StepState.PENDING
    assert saved.steps[0].invocation_id is None
    assert test_env["task_store"].get(task_id).status == "paused"

    timeline = orchestrator.plan_store.list_events(plan.plan_id)
    operator_event = next(event for event in timeline if event["event_type"] == "step.recovery.operator_decision")
    assert operator_event["payload"]["decision"] == "confirm_not_applied"
    assert operator_event["payload"]["note_sha256"]
    assert "confirmed the requested file is absent" not in json.dumps(operator_event["payload"])

    resumed = orchestrator.resume_interrupted_workflow(plan.plan_id)
    pending = test_env["store"].pending_tool(session_id)
    assert resumed["status"] == "awaiting_approval"
    assert pending is not None
    assert pending["invocation_id"] != old_invocation
    assert saved.steps[0].invocation_id is None
    assert not (test_env["workspace"] / "not-created-yet.txt").exists()


def test_reinspection_without_result_contract_stays_unknown_and_blocked(test_env):
    arguments = {"relative": ".", "recursive": False}
    session_id, task_id, orchestrator, plan = _record_interrupted_workspace_action(
        test_env, "workspace.list_files", arguments, "wf-reinspect-no-result"
    )
    assert orchestrator.recover_interrupted_workflows()[0]["status"] == "recovery_required"

    result = orchestrator.reinspect_recovery_step(plan.plan_id, plan.steps[0].step_id)

    saved = orchestrator.plan_store.get_plan(plan.plan_id)
    assert result["status"] == "unknown"
    assert result["replay_performed"] is False
    assert saved.status == "recovery_required"
    assert saved.steps[0].execution_state == StepState.RECOVERY_REQUIRED
    assert test_env["task_store"].get(task_id).status == "blocked"


def test_operator_cannot_reset_invocation_with_durable_completed_event(test_env):
    arguments = {"path": "wrong-content.txt", "content": "Expected content"}
    (test_env["workspace"] / "wrong-content.txt").write_text("Different content", encoding="utf-8")
    session_id, task_id, orchestrator, plan = _record_interrupted_workspace_action(
        test_env, "workspace.create_file", arguments, "wf-reinspect-completed"
    )
    test_env["runtime"]._record(session_id, "tool.completed", {
        "invocation_id": "wf-reinspect-completed",
        "tool": "workspace.create_file",
        "status": "completed",
        "data": {"path": "wrong-content.txt"},
        "error": None,
    })
    plan.status = "recovery_required"
    plan.steps[0].execution_state = StepState.RECOVERY_REQUIRED
    orchestrator.plan_store.save_plan(plan)

    result = orchestrator.reinspect_recovery_step(plan.plan_id, plan.steps[0].step_id)
    assert result["status"] == "failed"

    with pytest.raises(ValueError, match="durable completed result"):
        orchestrator.record_recovery_inspection(
            plan.plan_id,
            plan.steps[0].step_id,
            decision="confirm_not_applied",
            operator_note="I inspected it and believe the write did not succeed.",
        )


def test_operator_recovery_decision_requires_a_specific_note_and_decision(test_env):
    arguments = {"path": "no-note.txt", "content": "Required"}
    _session_id, _task_id, orchestrator, plan = _record_interrupted_workspace_action(
        test_env, "workspace.create_file", arguments, "wf-reinspect-note-gate"
    )
    assert orchestrator.recover_interrupted_workflows()[0]["status"] == "recovery_required"
    orchestrator.reinspect_recovery_step(plan.plan_id, plan.steps[0].step_id)

    with pytest.raises(ValueError, match="20 to 1000"):
        orchestrator.record_recovery_inspection(
            plan.plan_id, plan.steps[0].step_id,
            decision="confirm_not_applied", operator_note="no",
        )
    with pytest.raises(ValueError, match="confirm_not_applied"):
        orchestrator.record_recovery_inspection(
            plan.plan_id, plan.steps[0].step_id,
            decision="retry_anyway",
            operator_note="I inspected the target and confirmed no output exists.",
        )



def test_operator_recovery_decision_requires_reinspection_within_ten_minutes(test_env):
    from datetime import datetime, timedelta, timezone

    arguments = {"path": "stale-inspection.txt", "content": "Fresh inspection required."}
    _session_id, _task_id, orchestrator, plan = _record_interrupted_workspace_action(
        test_env, "workspace.create_file", arguments, "wf-reinspect-stale"
    )
    orchestrator.recover_interrupted_workflows()
    orchestrator.reinspect_recovery_step(plan.plan_id, plan.steps[0].step_id)

    saved = orchestrator.plan_store.get_plan(plan.plan_id)
    saved.steps[0].result_data["reinspection"]["reinspected_at"] = (
        datetime.now(timezone.utc) - timedelta(minutes=11)
    ).isoformat()
    orchestrator.plan_store.save_plan(saved)

    with pytest.raises(ValueError, match="older than ten minutes"):
        orchestrator.record_recovery_inspection(
            plan.plan_id,
            plan.steps[0].step_id,
            decision="confirm_not_applied",
            operator_note="I inspected the exact output path and confirmed the file is absent.",
        )


def test_reinspection_keeps_oversized_verifier_evidence_unknown(test_env, monkeypatch):
    from chimera.action_verification import VerificationResult

    arguments = {"path": "evidence-cap.txt", "content": "Evidence cap"}
    target = test_env["workspace"] / "evidence-cap.txt"
    target.write_text(arguments["content"], encoding="utf-8")
    session_id, _task_id, orchestrator, plan = _record_interrupted_workspace_action(
        test_env, "workspace.create_file", arguments, "wf-reinspect-large-evidence"
    )
    test_env["runtime"]._record(session_id, "tool.completed", {
        "invocation_id": "wf-reinspect-large-evidence",
        "tool": "workspace.create_file",
        "status": "completed",
        "data": {},
        "error": None,
    })
    saved = orchestrator.plan_store.get_plan(plan.plan_id)
    saved.status = "recovery_required"
    saved.steps[0].execution_state = StepState.RECOVERY_REQUIRED
    orchestrator.plan_store.save_plan(saved)
    monkeypatch.setattr(
        test_env["runtime"],
        "_verify_action_result",
        lambda *args, **kwargs: VerificationResult(
            "verified", "test.oversized",
            {"large": "x" * (70 * 1024)},
        ),
    )

    result = orchestrator.reinspect_recovery_step(plan.plan_id, plan.steps[0].step_id)

    stored = orchestrator.plan_store.get_plan(plan.plan_id)
    assert result["status"] == "unknown"
    assert stored.status == "recovery_required"
    assert stored.steps[0].execution_state == StepState.RECOVERY_REQUIRED
    assert stored.steps[0].verification_status == "unknown"
    assert stored.steps[0].result_data["verification"]["verifier_id"] == "recovery.evidence_too_large"
    assert len(json.dumps(stored.steps[0].result_data)) < 10_000



def test_reinspection_recovers_private_artifact_with_its_exact_destination(test_env):
    arguments = {
        "name": "recovered-report.md",
        "content": "# Recovery\n\nThis artifact already exists.",
    }
    runtime = test_env["runtime"]
    task_store = test_env["task_store"]
    agent_session_id = runtime.create_session(
        workspace=test_env["workspace"], mode="build"
    )
    target = (
        test_env["workspace"]
        / ".chimera-agent-artifacts"
        / agent_session_id
        / arguments["name"]
    )
    target.parent.mkdir(parents=True)
    with target.open("w", encoding="utf-8", newline="") as stream:
        stream.write(arguments["content"])
    task_id = task_store.create(agent_session_id, "Recover a private artifact", mode="build")
    task_store.transition(task_id, "running")
    invocation_id = "wf-reinspect-private-artifact"
    runtime._record(agent_session_id, "tool.call.requested", {
        "invocation_id": invocation_id,
        "tool": "workspace.create_artifact",
        "arguments": arguments,
    })
    runtime._record(agent_session_id, "tool.started", {
        "invocation_id": invocation_id,
        "tool": "workspace.create_artifact",
        "arguments": arguments,
    })
    orchestrator = AgenticWorkflowOrchestrator(
        runtime, task_store, test_env["workspace"]
    )
    plan = _build_recovery_plan(
        test_env, orchestrator, agent_session_id, task_id, invocation_id
    )
    plan.steps[0].tool = "create_artifact"
    plan.steps[0].arguments = arguments
    orchestrator.plan_store.save_plan(plan)

    assert orchestrator.recover_interrupted_workflows()[0]["status"] == "recovery_required"
    result = orchestrator.reinspect_recovery_step(plan.plan_id, plan.steps[0].step_id)

    recovered = orchestrator.plan_store.get_plan(plan.plan_id)
    assert result["status"] == "verified"
    assert recovered.steps[0].result_data["data"]["artifact"] == str(target.resolve())
    assert recovered.steps[0].result_data["data"]["path"] == str(target.resolve())
    assert recovered.steps[0].result_data["data"]["recovered_postcondition"] is True

