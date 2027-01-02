"""Constrain small local models to explicit workspace output names.

The grammar only restricts proposals. The runtime still checks tools,
permissions, workspace boundaries and verification.
"""
import json
import re

from .errors import ProviderCapabilityError, ProviderMalformedResponseError


_WRITERS = {
    "txt": "workspace.create_file",
    "md": "workspace.create_file",
    "docx": "workspace.create_document",
    "pdf": "workspace.create_pdf",
}


def _copy_choices(text, messages, functions):
    """An exact text copy needs a verified source before a write is eligible."""
    match = re.fullmatch(
        r"(?:please\s+)?(?:read\s+([\w-]+\.(?:txt|md))\s+and\s+copy\s+(?:its\s+)?"
        r"(?:exact\s+)?contents|copy\s+([\w-]+\.(?:txt|md)))\s+to\s+"
        r"(?:(?:a\s+)?new\s+file\s+)?([\w-]+\.(?:txt|md))[.!]?", text, re.I)
    if not match:
        return None
    source, target = match[1] or match[2], match[3]
    if source.casefold() == target.casefold() or max(len(source), len(target)) > 128:
        return None
    reader, writer = "workspace.read_text", "workspace.create_file"
    for tool, fields in ((reader, {"path"}), (writer, {"path", "content"})):
        if tool not in functions:
            return None
        params = functions[tool]["parameters"]
        if (set(params["required"]) != fields
                or params["properties"] != dict.fromkeys(fields, {"type": "string"})):
            return None
    actions = [(reader, source), (writer, target)]
    turn = []
    for item in reversed(messages):
        if item["role"] == "user":
            break
        if item["role"] == "tool":
            turn.append(item)
    if len(turn) > len(actions):
        raise ProviderCapabilityError("Unexpected actions during the copy.")
    content = None
    for item, (tool, path) in zip(reversed(turn), actions):
        result = _verified_result(item)
        if item.get("tool_name") != tool or result.get("path") != path:
            raise ProviderCapabilityError("The expected copy step could not be verified.")
        if tool == reader:
            content = result.get("content")
            if not isinstance(content, str) or len(content.encode("utf-8")) > 1024 or result.get("truncated"):
                raise ProviderCapabilityError("An exact small-model copy requires up to 1 KiB of verified text.")
    if len(turn) == 2:
        return _schema([])
    tool, path = actions[len(turn)]
    properties = {"path": {"type": "string", "enum": [path]}}
    if tool == writer:
        properties["content"] = {"type": "string", "enum": [content]}
    return _schema([_option(functions[tool], properties)])


def _verified_result(item):
    try:
        evidence = json.loads(item["content"])
        if (evidence["execution_status"] == "completed" and evidence["verification"]["status"] == "verified"
                and isinstance(evidence["result"], dict)):
            return evidence["result"]
    except (KeyError, TypeError, ValueError, RecursionError):
        pass
    return {}


def _option(function, properties):
    params = dict(function["parameters"], properties=properties)
    return {
        "type": "object",
        "properties": {"tool": {"const": function["name"]}, "arguments": params},
        "required": ["tool", "arguments"], "additionalProperties": False,
    }


def file_choices(model, messages, tools):
    if not re.fullmatch(r"(?:library/)?qwen2\.5:0\.5b(?:-instruct)?(?:-q[0-9a-z_]+)?", model or "", re.I):
        return None
    user = next((m for m in reversed(messages) if m["role"] == "user"), {})
    text = (user.get("content") or "").strip()
    functions = {t["function"]["name"]: t["function"] for t in tools}
    if re.match(r"(?i)^(?:please\s+)?(?:read|copy)\s+", text):
        return _copy_choices(text, messages, functions)
    # Avoid inferring a basename from a path, URL, quoted title or loose prose.
    if re.search(r"""[/\\:"'\n]|\b(?:from|using|open|read|then|run|inspect|edit|copy|attach|send)\b""", text, re.I):
        return None
    match = re.match(
        r"(?i)^(?:please\s+)?(?:create|write|draft|generate|make)\s+"
        r"([\w-]+\.(?:txt|md|docx|pdf)(?:\s+and\s+[\w-]+\.(?:txt|md|docx|pdf))?)"
        r"(?=,?\s+(?:with|each|containing|about)\b|[.!]?$)", text)
    if not match:
        return None
    names = re.split(r"\s+and\s+", match[1], flags=re.I)
    tail = text[match.end():]
    if re.search(r"\b[\w-]+\.(?:txt|md|docx|pdf)\b", tail, re.I):
        return None
    # Only bind short, unambiguous literal bodies. Keep punctuation and
    # formatting instructions in the model's hands when the boundary is unclear.
    literal = re.search(r"\b(?:containing|body) exactly ([\w -]{1,192})$", tail, re.I)
    if literal and re.search(
        r"\b(?:without|followed|and|except|including|plus|with|of|in|on|about|"
        r"words?|lines?|characters?|sentences?|paragraphs?|pages?|items?|numbers?|digits?|bytes?)\b",
        literal[1], re.I,
    ):
        literal = None
    if len({name.casefold() for name in names}) != len(names):
        return None
    paths = {}
    for name in names:
        tool = _WRITERS[name.rsplit(".", 1)[1].lower()]
        if tool not in functions or len(name) > 128:
            return None
        paths.setdefault(tool, []).append(name)

    # Only the runtime envelope for this turn can retire an output.
    # Never count a path merely mentioned in generated text or file contents.
    for item in reversed(messages):
        if item["role"] == "user":
            break
        if item["role"] != "tool":
            continue
        allowed = paths.get(item.get("tool_name"))
        if not allowed:
            return None
        path = _verified_result(item).get("path")
        if path not in allowed:
            return None
        allowed.remove(path)

    choices = []
    for tool, allowed in paths.items():
        if not allowed:
            continue
        params = functions[tool]["parameters"]
        if ("path" not in params["required"] or "content" not in params["required"]
                or set(params["properties"]) != set(params["required"])
                or any(spec != {"type": "string"} for spec in params["properties"].values())):
            return None
        properties = dict(params["properties"], path={"type": "string", "enum": allowed})
        if literal:
            properties["content"] = {"type": "string", "enum": [literal[1]]}
        choices.append(_option(functions[tool], properties))
    return _schema(choices)


def _schema(choices):
    reply = "blocked" if choices else "message"
    choices.append({"type": "object", "properties": {reply: {"type": "string"}},
                    "required": [reply], "additionalProperties": False})
    return {"anyOf": choices}


def guidance(schema):
    if len(schema["anyOf"]) == 1:
        return "Reply with a JSON message summarizing only the verified files."
    lines = ["Reply with one JSON object. Propose one file at a time. Copy exact text without "
             "adding punctuation or newlines. Use blocked only if unable to propose the requested output."]
    for option in schema["anyOf"][:-1]:
        props = option["properties"]
        args = props["arguments"]
        lines.append(props["tool"]["const"] + "(" + ", ".join(args["required"]) + ") for "
                     + ", ".join(args["properties"]["path"]["enum"]))
    return "\n".join(lines)


def decode_file_choice(message, schema):
    """Reject mixed responses and validate the narrow contract before dispatch."""
    try:
        if message.get("tool_calls"):
            raise ValueError
        body = json.loads(message["content"])
        if not isinstance(body, dict):
            raise ValueError
        if set(body) == {"blocked"} and isinstance(body["blocked"], str) and len(schema["anyOf"]) > 1:
            raise ProviderCapabilityError("The model stopped before proposing all requested files.")
        if set(body) == {"message"} and isinstance(body["message"], str) and len(schema["anyOf"]) == 1:
            return {"content": body["message"]}
        if set(body) != {"tool", "arguments"} or not isinstance(body["arguments"], dict):
            raise ValueError
        args = body["arguments"]
        for option in schema["anyOf"][:-1]:
            props = option["properties"]
            params = props["arguments"]
            if (body["tool"] == props["tool"]["const"] and set(args) == set(params["required"])
                    and all("enum" not in spec or args[key] in spec["enum"]
                            for key, spec in params["properties"].items())
                    and all(isinstance(v, str) for v in args.values())):
                return {"tool_calls": [{"function": {"name": body["tool"], "arguments": args}}]}
    except (ValueError, TypeError, KeyError, RecursionError):
        pass
    raise ProviderMalformedResponseError("Invalid structured file proposal from Ollama.")
