"""Shared normalization of Chimera tool contracts into provider JSON schemas."""
from __future__ import annotations

from typing import Any

SUPPORTED_PREFIXES = ("workspace.", "computer.", "application.", "agent.")

_TYPE_ALIASES = {
    "str": "string",
    "string": "string",
    "int": "integer",
    "integer": "integer",
    "float": "number",
    "number": "number",
    "bool": "boolean",
    "boolean": "boolean",
    "dict": "object",
    "object": "object",
    "list": "array",
    "array": "array",
}


def _normalize_spec(spec: Any) -> dict[str, Any]:
    """Convert Chimera's compact argument declarations into JSON Schema."""
    if isinstance(spec, type):
        spec = spec.__name__.casefold()
    if isinstance(spec, str):
        value = spec.strip().casefold()
        if "|" in value:
            choices = [item.strip() for item in value.split("|") if item.strip()]
            return {"type": "string", "enum": choices}
        return {"type": _TYPE_ALIASES.get(value, "string")}
    if isinstance(spec, list):
        item_spec = spec[0] if spec else "any"
        return {"type": "array", "items": _normalize_spec(item_spec)}
    if isinstance(spec, dict):
        if "type" in spec:
            # "optional" is Chimera's property-level contract metadata; it is
            # removed before the provider receives the JSON Schema.
            explicit_required = spec.get("required")
            normalized = {key: value for key, value in spec.items() if key != "optional"}
            type_value = normalized.get("type")
            if isinstance(type_value, str):
                normalized["type"] = _TYPE_ALIASES.get(type_value.casefold(), type_value)
            if isinstance(normalized.get("properties"), dict):
                raw_properties = normalized["properties"]
                normalized["properties"] = {
                    str(key): _normalize_spec(value)
                    for key, value in raw_properties.items()
                }
                if isinstance(explicit_required, list):
                    normalized["required"] = [
                        str(key) for key in explicit_required
                    ]
                else:
                    required = [
                        str(key)
                        for key, value in raw_properties.items()
                        if not (isinstance(value, dict) and value.get("optional") is True)
                    ]
                    if required:
                        normalized["required"] = required
            if isinstance(normalized.get("items"), (str, list, dict, type)):
                normalized["items"] = _normalize_spec(normalized["items"])
            return normalized
        return {
            "type": "object",
            "properties": {
                str(key): _normalize_spec(value)
                for key, value in spec.items()
            },
            "required": [
                str(key)
                for key, value in spec.items()
                if not (isinstance(value, dict) and value.get("optional") is True)
            ],
            "additionalProperties": False,
        }
    return {}


def argument_schema(arguments: Any) -> dict[str, Any]:
    """Build a strict object schema from an operation's argument declarations."""
    if not isinstance(arguments, dict):
        arguments = {}
    return {
        "type": "object",
        "properties": {
            str(name): _normalize_spec(spec)
            for name, spec in arguments.items()
        },
        "required": [
            str(name)
            for name, spec in arguments.items()
            if not (isinstance(spec, dict) and spec.get("optional") is True)
        ],
        "additionalProperties": False,
    }


def is_supported_tool(tool_id: Any) -> bool:
    return isinstance(tool_id, str) and tool_id.startswith(SUPPORTED_PREFIXES)


def openai_tool(item: dict[str, Any]) -> dict[str, Any] | None:
    tool_id = item.get("id")
    if not is_supported_tool(tool_id):
        return None
    return {
        "type": "function",
        "function": {
            "name": tool_id,
            "description": str(item.get("description") or ""),
            "parameters": argument_schema(item.get("arguments")),
        },
    }


def responses_tool(item: dict[str, Any]) -> dict[str, Any] | None:
    tool_id = item.get("id")
    if not is_supported_tool(tool_id):
        return None
    return {
        "type": "function",
        "name": tool_id,
        "description": str(item.get("description") or ""),
        "parameters": argument_schema(item.get("arguments")),
    }


def anthropic_tool(item: dict[str, Any]) -> dict[str, Any] | None:
    tool_id = item.get("id")
    if not is_supported_tool(tool_id):
        return None
    schema = argument_schema(item.get("arguments"))
    schema.pop("additionalProperties", None)
    return {
        "name": tool_id,
        "description": str(item.get("description") or ""),
        "input_schema": schema,
    }


def gemini_tool(item: dict[str, Any]) -> dict[str, Any] | None:
    tool_id = item.get("id")
    if not is_supported_tool(tool_id):
        return None

    def uppercase_types(value: Any) -> Any:
        if isinstance(value, dict):
            return {
                key: (item.upper() if key == "type" and isinstance(item, str) else uppercase_types(item))
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [uppercase_types(item) for item in value]
        return value

    schema = argument_schema(item.get("arguments"))

    def strip_additional_properties(value: Any) -> Any:
        if isinstance(value, dict):
            return {
                key: strip_additional_properties(item)
                for key, item in value.items()
                if key != "additionalProperties"
            }
        if isinstance(value, list):
            return [strip_additional_properties(item) for item in value]
        return value

    return {
        "name": tool_id,
        "description": str(item.get("description") or ""),
        "parameters": uppercase_types(strip_additional_properties(schema)),
    }
