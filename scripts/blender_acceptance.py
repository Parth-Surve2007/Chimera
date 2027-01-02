"""Live local-model acceptance. Approve only one known scene in an empty sandbox."""
import gc
import json
import tempfile
from pathlib import Path

from chimera.agent_runtime import AgentRuntime, AgentSessionStore
from chimera.workflow_benchmark import local_model


def run(folder, prompt, stem, expected):
    sandbox = folder / "work"
    sandbox.mkdir()
    model = local_model("qwen2.5:0.5b", folder / "usage.json")
    runtime = AgentRuntime(AgentSessionStore(folder / "session.db"), model)
    sid = runtime.create_session(sandbox, mode="build")
    proposal = runtime.send(sid, prompt)
    if (proposal.get("status") != "awaiting_approval"
            or proposal.get("tool") != "application.blender.create_scene"):
        raise RuntimeError("Unexpected Blender decision: " + str(proposal.get("error", proposal.get("status"))))
    args = proposal["arguments"]
    project, preview = sandbox / (stem + ".blend"), sandbox / (stem + ".png")
    if (set(args) != {"output_blend_path", "output_render_path", "recipe_json"}
            or Path(args["output_blend_path"]) != project or Path(args["output_render_path"]) != preview
            or json.loads(args["recipe_json"]) != expected or any(sandbox.iterdir())):
        raise RuntimeError("Unexpected paths, recipe or pre-approval write")
    print("Approving checked scene:", stem, flush=True)
    result = runtime.approve_pending(sid, True)
    completed = [e.payload for e in runtime.store.events(sid) if e.event_type == "tool.completed"]
    if (result["status"] != "completed" or len(completed) != 1
            or completed[0]["tool"] != proposal["tool"]
            or completed[0]["verification"]["status"] != "verified"
            or not project.stat().st_size or not preview.stat().st_size):
        raise RuntimeError("Blender did not verify both outputs: " + str(result.get("error", result["status"])))
    print("PASS: verified project and preview", project.stat().st_size, preview.stat().st_size)


if __name__ == "__main__":
    cases = [
        ("Create a blue ring in Blender.", "blue-torus",
         {"objects": [{"name": "blue-torus", "type": "torus", "color": [0, 0, 1],
                       "location": [0, 0, 0]}], "resolution": [512, 512], "samples": 4}),
        ("Create a red sphere left of a blue cube in Blender.", "red-sphere-left-of-blue-cube",
         {"objects": [
             {"name": "red-sphere", "type": "sphere", "color": [1, 0, 0], "location": [-1.4, -1.12, 0]},
             {"name": "blue-cube", "type": "cube", "color": [0, 0, 1], "location": [1.4, 1.12, 0]},
         ], "resolution": [512, 512], "samples": 16}),
    ]
    for case in cases:
        with tempfile.TemporaryDirectory() as temp:
            try:
                run(Path(temp).resolve(), *case)
            finally:
                gc.collect()
