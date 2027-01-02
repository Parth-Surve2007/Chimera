"""Check agent approval and actual camera-relative output with scripted model replies."""
import io
import json
import os

import pytest
from PIL import Image

from chimera.agent_runtime import AgentRuntime, AgentSessionStore
from chimera.providers.ollama_manager import OllamaModelManager
from chimera.workflow_benchmark import local_model


@pytest.mark.skipif(os.getenv("CHIMERA_TEST_BLENDER") != "1", reason="requires installed Blender")
@pytest.mark.parametrize("relation", ["left of", "right of", "above", "below"])
def test_render_pair(monkeypatch, tmp_path, relation):
    tag = "qwen2.5:0.5b"
    monkeypatch.setattr(OllamaModelManager, "installed_models", lambda self: [tag])
    monkeypatch.setattr(OllamaModelManager, "ensure_server", lambda self: None)
    calls = []

    def reply(request, timeout):
        payload = json.loads(request.data)
        calls.append(payload["format"]["required"])
        decision = ({"type": "sphere", "color": "red", "relation": relation,
                     "second_type": "cube", "second_color": "blue"}
                    if len(calls) == 1 else {"message": "Rendered both objects."})
        message = {"role": "assistant", "content": json.dumps(decision)}
        return io.BytesIO(json.dumps({"message": message, "done": True}).encode())

    monkeypatch.setattr("urllib.request.urlopen", reply)
    workspace = tmp_path / "work"
    workspace.mkdir()
    model = local_model(tag, tmp_path / "usage.json")
    runtime = AgentRuntime(AgentSessionStore(tmp_path / "run.db"), model)
    sid = runtime.create_session(workspace, mode="build")
    pending = runtime.send(sid, f"Create a red sphere {relation} a blue cube in Blender.")
    assert pending["status"] == "awaiting_approval", pending
    assert pending["tool"] == "application.blender.create_scene"
    assert not list(workspace.iterdir())
    result = runtime.approve_pending(sid, True)
    assert result["status"] == "completed", result
    assert calls == [["type", "color", "relation", "second_type", "second_color"], ["message"]]
    events = [e.payload for e in runtime.store.events(sid) if e.event_type == "tool.completed"]
    assert len(events) == 1 and events[0]["verification"]["status"] == "verified"
    stem = "red-sphere-" + relation.replace(" ", "-") + "-blue-cube"
    assert (workspace / (stem + ".blend")).stat().st_size > 0
    with Image.open(workspace / (stem + ".png")) as preview:
        pixels = preview.convert("RGB")
        red, blue = [], []
        for y in range(pixels.height):
            for x in range(pixels.width):
                r, g, b = pixels.getpixel((x, y))
                axis = x if relation.endswith("of") else y
                if r > max(b, g) + 60:
                    red.append(axis)
                if b > max(r, g) + 60:
                    blue.append(axis)
    assert min(len(red), len(blue)) > 1000
    low, high = (red, blue) if relation in ("left of", "above") else (blue, red)
    # Reflected light can tint pixels on the opposite mesh. Compare the central 90%.
    assert sorted(low)[int(len(low) * .95)] < sorted(high)[int(len(high) * .05)]
