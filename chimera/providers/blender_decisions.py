"""Constrained one- and two-object proposals for a small, local Ollama model."""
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


# Horizontal offsets follow the camera's right vector (10, 8, 0).
OFFSETS = {"left of": (-1.4, -1.12, 0), "right of": (1.4, 1.12, 0),
           "above": (0, 0, 2), "below": (0, 0, -2)}
OBJECT = r"(?:a |one )?([a-z]+) ([a-z]+)"
REQUEST = re.compile(
    rf"(?:please )?(?:create|make|render|model) {OBJECT}"
    rf"(?: ((?:to the )?(?:left|right) of|above|below) {OBJECT})? in blender[.!]?"
)


@dataclass(frozen=True)
class Primitive:
    shape: str
    color: str

    @property
    def name(self):
        return f"{self.color}-{self.shape}"

    def mesh(self, position, suffix=""):
        return {"name": self.name + suffix, "type": self.shape,
                "color": COLORS[self.color], "location": position}


@dataclass(frozen=True)
class SceneChoice:
    folder: Path
    first: Primitive
    verified: bool
    relation: str = ""
    second: Primitive | None = None

    def output_stem(self):
        base = self.first.name
        if self.second:
            base += "-" + self.relation.replace(" ", "-") + "-" + self.second.name
        # Reserve neither file before approval. The connector enforces exclusive creation.
        for number in range(1, 101):
            stem = base if number == 1 else f"{base}-{number}"
            paths = [self.folder / (stem + ext) for ext in (".blend", ".png")]
            if not any(path.exists() or path.is_symlink() for path in paths):
                return stem
        raise ProviderCapabilityError("Choose another workspace. All Blender output names are occupied.")

    def proposal(self):
        fields = {"type": self.first.shape, "color": self.first.color}
        if self.second:
            fields.update(relation=self.relation, second_type=self.second.shape,
                          second_color=self.second.color)
        return fields

    def recipe(self):
        if not self.second:
            objects = [self.first.mesh([0, 0, 0])]
        else:
            offset = OFFSETS[self.relation]
            objects = [self.first.mesh(list(offset)),
                       self.second.mesh([-v for v in offset], "-2" if self.first == self.second else "")]
        return {"objects": objects, "resolution": [512, 512], "samples": 16 if self.second else 4}

    def schema(self):
        if self.verified:
            fields = {"message": {"type": "string"}}
        elif self.second:
            # A small model can swap attributes across objects. Bind each slot to the
            # parsed request during generation and still check the returned payload.
            fields = {key: {"type": "string", "enum": [value]}
                      for key, value in self.proposal().items()}
        else:
            fields = {"type": {"type": "string", "enum": sorted(set(SHAPES.values()))},
                      "color": {"type": "string", "enum": list(COLORS)}}
        return {"type": "object", "properties": fields, "required": list(fields),
                "additionalProperties": False}

    def guidance(self):
        if self.verified:
            return "Summarize the verified Blender result in a JSON message. No more actions."
        if self.second:
            return ("Read both objects in sentence order. Return JSON with type, color, relation, "
                    "second_type and second_color. Use left of, right of, above or below. "
                    "Use sphere for ball, cube for box and torus for ring or donut.")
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
            if body != self.proposal():
                raise ValueError
        except (TypeError, KeyError, ValueError, RecursionError) as exc:
            raise ProviderMalformedResponseError("Blender proposal did not match the requested scene.") from exc

        stem = self.output_stem()
        args = {"output_blend_path": str(self.folder / (stem + ".blend")),
                "output_render_path": str(self.folder / (stem + ".png")),
                "recipe_json": json.dumps(self.recipe())}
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
    request = " ".join(messages[index]["content"].lower().split())
    match = REQUEST.fullmatch(request)
    if not match or match[1] not in COLORS or match[2] not in SHAPES:
        return None
    first = Primitive(SHAPES[match[2]], match[1])
    second = None
    if match[3]:
        if match[4] not in COLORS or match[5] not in SHAPES:
            return None
        second = Primitive(SHAPES[match[5]], match[4])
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
    return SceneChoice(folder, first, bool(results), (match[3] or "").removeprefix("to the "), second)
