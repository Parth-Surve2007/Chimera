"""Application SDK dispatch helpers for AgentRuntime integration.

Provides:
- application_tool_catalog(): convert ApplicationRegistry manifests to tool schema entries
- validate_application_arguments(): schema validation against manifest action definitions
- APPLICATION_TOOL_PREFIX: stable namespace prefix used in all tool IDs
- encode_tool_id / decode_tool_id: safe bijective mapping with no parsing ambiguity
"""
from __future__ import annotations

from typing import Any

APPLICATION_TOOL_PREFIX = "application."

# Map Python type-name strings in argument_schema to Python types for validation
_TYPE_MAP: dict[str, type] = {
    "string": str,
    "str": str,
    "integer": int,
    "int": int,
    "boolean": bool,
    "bool": bool,
    "number": float,
    "float": float,
    "array": list,
    "object": dict,
    "dict": dict,
}

# Read-only application permissions — actions with these permissions do NOT require
# operator approval in Build Mode (same semantics as workspace.read / computer.observe).
APPLICATION_READ_PERMISSIONS = {
    "ghidra.read",
    "rea.read",
    "browser.read",
    "git.read",
    "sandbox.read",
    "repl.read",
    "filewatch.read",
}


def encode_tool_id(app_id: str, action_id: str) -> str:
    """Return the stable external tool identifier for a registered application action.

    Format: ``application.{app_id}.{action_id}``
    Both segments are stored verbatim; decoding is unambiguous because we split
    on the *second* dot only (splitting on prefix length, not on arbitrary dots).
    """
    return f"{APPLICATION_TOOL_PREFIX}{app_id}.{action_id}"


def decode_tool_id(tool_id: str) -> tuple[str, str] | None:
    """Return (app_id, action_id) from an application tool identifier, or None.

    Splitting strategy: strip the ``application.`` prefix, then split on the
    first remaining dot to separate app_id from action_id.  action_id may itself
    contain dots (e.g. ``ghidra.extract_strings``).
    """
    if not tool_id.startswith(APPLICATION_TOOL_PREFIX):
        return None
    remainder = tool_id[len(APPLICATION_TOOL_PREFIX):]
    if "." not in remainder:
        return None
    app_id, action_id = remainder.split(".", 1)
    return app_id, action_id


def application_tool_catalog(registry) -> list[dict[str, Any]]:
    """Build a list of tool-schema entries from all registered connectors.

    Only actions on connectors that have been discovered (is_installed=True) or
    whose risk_level is LEVEL_0 (observe/read) are exposed.  Stubs and actions
    marked as unavailable are excluded.

    Each entry mirrors the shape of workspace tool entries::

        {
            "id": "application.ghidra.extract_strings",
            "description": "...",
            "arguments": {"binary_path": "string", "min_length": "integer"},
            "permission": "ghidra.read",
            "requires_approval": False,
            "risk_level": 0,
            "app_id": "ghidra",
            "action_id": "extract_strings",
        }
    """
    from .manifest import ActionRiskLevel

    tools = []
    for connector in registry._connectors.values():
        manifest = connector.manifest
        for action in manifest.actions:
            # Skip actions explicitly marked as not yet implemented
            if getattr(action, "unavailable", False):
                continue
            # Skip high-risk actions on uninstalled applications
            # (read-only/observe actions are always safe to expose)
            if action.risk_level > ActionRiskLevel.LEVEL_0_OBSERVE and not manifest.is_installed:
                continue
            tools.append({
                "id": encode_tool_id(manifest.application_id, action.action_id),
                "description": action.description,
                "arguments": action.arguments_schema,
                "permission": action.permission,
                "requires_approval": action.requires_approval,
                "risk_level": action.risk_level.value,
                "app_id": manifest.application_id,
                "action_id": action.action_id,
            })
    return tools


def _validate_argument_value(
    action_id: str,
    argument_path: str,
    value: Any,
    specification: Any,
) -> None:
    """Validate one compact or JSON-Schema-like application argument declaration."""
    if isinstance(specification, str):
        type_name = specification.casefold()
        constraints = {}
    elif isinstance(specification, dict):
        type_name = str(specification.get("type", "")).casefold()
        constraints = specification
    else:
        return

    expected_type = _TYPE_MAP.get(type_name)
    if expected_type is int:
        valid = type(value) is int
    elif expected_type is float:
        valid = type(value) in {int, float}
    elif expected_type is bool:
        valid = type(value) is bool
    elif expected_type is not None:
        valid = isinstance(value, expected_type)
    else:
        valid = True
    if not valid:
        raise ValueError(
            f"Argument '{argument_path}' for action '{action_id}' "
            f"must be {type_name or 'a valid value'}, got {type(value).__name__}"
        )

    if type_name == "array" and isinstance(value, list):
        minimum = constraints.get("minItems")
        maximum = constraints.get("maxItems")
        if type(minimum) is int and len(value) < minimum:
            raise ValueError(
                f"Argument '{argument_path}' for action '{action_id}' must contain at least {minimum} items"
            )
        if type(maximum) is int and len(value) > maximum:
            raise ValueError(
                f"Argument '{argument_path}' for action '{action_id}' must contain at most {maximum} items"
            )
        item_spec = constraints.get("items")
        if item_spec is not None:
            for index, item in enumerate(value):
                _validate_argument_value(
                    action_id, f"{argument_path}[{index}]", item, item_spec
                )


def validate_application_arguments(action, arguments: dict[str, Any]) -> None:
    """Validate arguments against an action's compact or JSON-Schema-like contract.

    Raises ValueError for unknown keys, invalid types or violated array bounds.
    Missing keys remain optional; connectors reject missing values that an
    individual action cannot execute without.
    """
    schema: dict[str, Any] = action.arguments_schema
    unknown = set(arguments) - set(schema)
    if unknown:
        raise ValueError(f"Unexpected arguments for action '{action.action_id}': {unknown}")
    for arg_name, specification in schema.items():
        if arg_name not in arguments:
            continue
        _validate_argument_value(
            action.action_id, arg_name, arguments[arg_name], specification
        )
