"""Bounded local-model planning over the trusted workspace tool family."""
from pathlib import Path
import json, uuid
from .tools import WorkspaceTools, tool_catalog
from .audit import AuditRecord, AuditStore

def _workspace_operations():
    return {key: spec for key, spec in tool_catalog()["operations"].items()
            if spec["permission"] in {"workspace.read", "execution.write"} and "." not in key}


def plan_prompt(objective: str) -> str:
    return ('Return ONLY JSON object {"operations":[{"operation_id":string,"arguments":object}],'
            '"completion":string}. Choose 1 to 6 operations from this catalog. '
            'Use no shell, code, or invented tools: '
            + json.dumps(_workspace_operations(), separators=(",", ":")) + " Objective: " + objective)


def execute_objective(objective: str, workspace: Path, output: Path, provider, approve_writes=False, plan_data=None, *, artifact_output=None) -> dict:
    run_id = uuid.uuid4().hex
    trace = {"run_id": run_id, "objective": objective, "workspace": str(Path(workspace).resolve()), "capability": {"capability_id": "builtin.workspace", "version": "1.0.0"}, "approval": {"writes": bool(approve_writes)}, "operations": [], "status": "blocked"}
    if provider.status().state != "ready": trace["error"] = "local model unavailable"; return _persist(trace, output)
    try:
        data, metrics = (plan_data, {"reused_plan": True}) if plan_data is not None else provider.structured_with_metrics(plan_prompt(objective))
        if not isinstance(data, dict) or not isinstance(data.get("operations"), list): raise ValueError("model plan must contain an operations array")
        operations = data["operations"]
        if not 1 <= len(operations) <= 6:
            raise ValueError("model plan must contain between 1 and 6 operations")
        available = _workspace_operations()
        for item in operations:
            if not isinstance(item, dict) or not isinstance(item.get("arguments", {}), dict):
                raise ValueError("operation plan item is malformed")
            operation_id = item.get("operation_id")
            if not isinstance(operation_id, str) or operation_id not in available:
                raise ValueError(f"model selected unavailable operation: {operation_id}")
        trace["plan"] = data
        trace["inference"] = metrics
        tools = WorkspaceTools(workspace, artifact_output or output)
        for item in operations:
            operation_id = item["operation_id"]
            result = tools.run(operation_id, item.get("arguments", {}), approve_writes)
            trace["operations"].append({"operation_id": operation_id, "arguments": item.get("arguments", {}), "result": result.__dict__})
            if result.status != "completed":
                trace["status"] = result.status
                trace["error"] = result.error
                return _persist(trace, output)
        trace["status"] = "completed"; trace["verification"] = {"operations_completed": len(trace["operations"]), "artifacts": [x["result"]["data"].get("artifact") for x in trace["operations"] if x["result"]["data"].get("artifact")]}
        return _persist(trace, output)
    except Exception as exc: trace["error"] = str(exc); return _persist(trace, output)

def _persist(trace, output):
    output = Path(output); output.mkdir(parents=True, exist_ok=True)
    (output / "execution-trace.json").write_text(json.dumps(trace, indent=2, default=str), encoding="utf-8")
    try:
        AuditStore(output.parents[2] / "chimera.db").record(AuditRecord(trace["run_id"], "builtin.workspace", __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(), model_state="ready", duration_ms=trace.get("inference", {}).get("duration_ms"), verification="pass" if trace["status"] == "completed" else "not_run", final_status=trace["status"], error=trace.get("error")))
    except Exception: pass
    return trace
