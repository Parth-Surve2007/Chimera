"""Live local-model acceptance. Approve only one known scene in an empty sandbox."""
import gc
import json
import tempfile
from pathlib import Path

from chimera.agent_runtime import AgentRuntime, AgentSessionStore
from chimera.workflow_benchmark import local_model


def run(folder):
    sandbox = folder / "work"
    sandbox.mkdir()
    model = local_model("qwen2.5:0.5b", folder / "usage.json")
    runtime = AgentRuntime(AgentSessionStore(folder / "session.db"), model)
    sid = runtime.create_session(sandbox, mode="build")
    proposal = runtime.send(sid, "Create a blue ring in Blender.")
    if (proposal.get("status") != "awaiting_approval"
            or proposal.get("tool") != "application.blender.create_scene"):
        raise RuntimeError("Unexpected Blender decision: " + str(proposal.get("error", proposal.get("status"))))
    args = proposal["arguments"]
    project, preview = sandbox / "blue-torus.blend", sandbox / "blue-torus.png"
    expected = {"objects": [{"name": "blue-torus", "type": "torus", "color": [0, 0, 1],
                             "location": [0, 0, 0]}], "resolution": [512, 512], "samples": 4}
    if (set(args) != {"output_blend_path", "output_render_path", "recipe_json"}
            or Path(args["output_blend_path"]) != project or Path(args["output_render_path"]) != preview
            or json.loads(args["recipe_json"]) != expected or any(sandbox.iterdir())):
        raise RuntimeError("Unexpected paths, recipe or pre-approval write")
    print("Qwen selected the blue torus. Approving only the checked scene.", flush=True)
    result = runtime.approve_pending(sid, True)
    completed = [e.payload for e in runtime.store.events(sid) if e.event_type == "tool.completed"]
    if (result["status"] != "completed" or len(completed) != 1
            or completed[0]["tool"] != proposal["tool"]
            or completed[0]["verification"]["status"] != "verified"
            or not project.stat().st_size or not preview.stat().st_size):
        raise RuntimeError("Blender did not verify both outputs: " + str(result.get("error", result["status"])))
    print("PASS: verified project and preview", project.stat().st_size, preview.stat().st_size)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        try:
            run(Path(temp).resolve())
        finally:
            gc.collect()
