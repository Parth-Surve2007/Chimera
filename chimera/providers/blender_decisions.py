"""Constrained single-object proposals for a small, local Ollama model."""
import json
import re
from dataclasses import dataclass
from pathlib import Path

from .errors import ProviderCapabilityError, ProviderMalformedResponseError

SCENE = "application.blender.create_scene"
SHAPES = {name: name for name in ("cube", "cone", "cylinder", "sphere", "torus", "plane")}
SHAPES.update(ring="torus", ball="sphere", box="cube", donut="torus")
COLORS = {"red": [1, 0, 0], "green": [0, 1, 0], "blue": [0, 0, 1],
          "black": [0, 0, 0], "white": [1, 1, 1]}
PREFIX = "Local execution context (trusted metadata):\n"


@dataclass(frozen=True)
class SceneChoice:
    folder: Path
    shape: str
    color: str
    verified: bool

    @property
    def stem(self):
        return f"{self.color}-{self.shape}"

    def schema(self):
        if self.verified:
            fields = {"message": {"type": "string"}}
        else:
            fields = {"type": {"type": "string", "enum": sorted(set(SHAPES.values()))},
                      "color": {"type": "string", "enum": list(COLORS)}}
        return {"type": "object", "properties": fields, "required": list(fields),
                "additionalProperties": False}

    def guidance(self):
        if self.verified:
            return "Summarize the verified Blender result in a JSON message. No more actions."
        return ("Choose a type from cube, sphere, cylinder, cone, plane, torus and a color from "
                "red, green, blue, black, white. A torus is a ring or donut, a sphere is a ball, "
                "a cube is a box. Return JSON with type and color.")

    def decode(self, message):
        try:
            body = json.loads(message["content"])
            if message.get("tool_calls") or not isinstance(body, dict):
                raise ValueError
            if self.verified:
                if set(body) == {"message"} and isinstance(body["message"], str):
                    return {"content": body["message"]}
                raise ValueError
            if body != {"type": self.shape, "color": self.color}:
                raise ValueError
        except (TypeError, KeyError, ValueError, RecursionError) as exc:
            raise ProviderMalformedResponseError("Blender proposal did not match the requested scene.") from exc

        recipe = {"objects": [{"name": self.stem, "type": self.shape,
                               "color": COLORS[self.color], "location": [0, 0, 0]}],
                  "resolution": [512, 512], "samples": 4}
        args = {"output_blend_path": str(self.folder / (self.stem + ".blend")),
                "output_render_path": str(self.folder / (self.stem + ".png")),
                "recipe_json": json.dumps(recipe)}
        return {"tool_calls": [{"function": {"name": SCENE, "arguments": args}}]}


def scene_choice(model, messages, tools):
    if (model != "qwen2.5:0.5b" or not messages or messages[0]["role"] != "system"
            or not any(tool["function"]["name"] == SCENE for tool in tools)):
        return None
    context = messages[0]["content"] or ""
    if not context.startswith(PREFIX) or '"dependency_plan":' in context:
        return None
    try:
        runtime = json.loads(context[len(PREFIX):].split("\n", 1)[0])
        folder = Path(runtime["active_workspace"])
        if runtime["mode"] != "build" or not folder.is_absolute():
            return None
    except (TypeError, ValueError, KeyError):
        return None
    index = next((i for i in reversed(range(len(messages))) if messages[i]["role"] == "user"), None)
    if index is None or (index != len(messages) - 1 and not any(
            item["role"] == "tool" for item in messages[index + 1:])):
        return None
    match = re.fullmatch(
        r"(?:please )?(?:create|make|render|model) (?:a |one )?([a-z]+) ([a-z]+) in blender[.!]?",
        messages[index]["content"].strip().lower())
    if not match or match[1] not in COLORS or match[2] not in SHAPES:
        return None
    results = [item for item in messages[index + 1:] if item["role"] == "tool"]
    if results:
        if len(results) != 1 or results[0].get("tool_name") != SCENE:
            return None
        try:
            evidence = json.loads(results[0]["content"])
            if evidence["execution_status"] != "completed" or evidence["verification"]["status"] != "verified":
                raise ValueError
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderCapabilityError("Blender output was not verified. Inspect before retrying.") from exc
    return SceneChoice(folder, SHAPES[match[2]], match[1], bool(results))
