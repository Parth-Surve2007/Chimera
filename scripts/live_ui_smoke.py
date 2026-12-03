"""Headless startup smoke for the real Chimera Flet workbench.

This constructs the production MainWindow through Flet's normal desktop runner.
It uses a temporary data directory and does not configure, start, or download a
model. CI owns the virtual display and terminates the process after readiness.
"""
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path

from chimera.registry import Registry
from chimera.ui import MainWindow, ft
from chimera.workflow_engine import RiskLevel, StepState, WorkflowPlan, WorkflowStep


def main() -> None:
    if ft is None:
        raise RuntimeError("Flet is required for the live desktop smoke")

    configured = os.environ.get("CHIMERA_DATA_DIR")
    data_dir = Path(configured).expanduser() if configured else Path(".chimera-ui-smoke")
    data_dir.mkdir(parents=True, exist_ok=True)
    registry = Registry(data_dir)

    def start(page) -> None:
        # Flet's Linux desktop client initially negotiates a 1280x720
        # surface. Keep the smoke window at that supported size so the test
        # validates a presented first frame, not just Python-side construction.
        window = MainWindow(page, registry)

        # Exercise the recovery-specific Workflow Studio controls and dialog
        # during the real desktop smoke. This fixture is isolated in the
        # temporary smoke data directory and never dispatches a tool.
        step_id = uuid.uuid4().hex
        invocation_id = f"smoke-{uuid.uuid4().hex}"
        smoke_plan = WorkflowPlan(
            plan_id=uuid.uuid4().hex,
            task_id=f"smoke-task-{uuid.uuid4().hex}",
            objective="Smoke-test operator-controlled workflow recovery",
            steps=[
                WorkflowStep(
                    step_id=step_id,
                    position=0,
                    objective="Reinspect an interrupted action",
                    capability="workspace",
                    tool="create_file",
                    arguments={"path": "not-created.txt", "content": "smoke"},
                    dependencies=[],
                    expected_output="A verified file",
                    risk_level=RiskLevel.LOW,
                    required_permissions=["workspace.write"],
                    approval_required=True,
                    execution_state=StepState.RECOVERY_REQUIRED,
                    result_data={
                        "reinspection": {
                            "invocation_id": invocation_id,
                            "reinspected_at": datetime.now(timezone.utc).isoformat(),
                        }
                    },
                    verification_status="unknown",
                    invocation_id=invocation_id,
                )
            ],
            created_at=datetime.now(timezone.utc).isoformat(),
            status="recovery_required",
        )
        window.workflow_orchestrator.plan_store.save_plan(smoke_plan)
        window._show_workflow_studio()
        window._show_recovery_confirmation(smoke_plan.plan_id, step_id)

        page.window.width = 1280
        page.window.height = 720
        page.update()
        print("CHIMERA_GUI_READY", flush=True)

    ft.run(start)


if __name__ == "__main__":
    main()
