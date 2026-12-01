"""Non-executing regression checks for proposed reusable skills.

The harness validates skill structure against currently registered capability
contracts. It never invokes a tool, launches an application, reads a workspace,
or replays a recorded side effect.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any


_CONTENT_FIELDS = (
    "name", "description", "version", "required_permissions",
    "parameters_schema", "reusable_steps", "expected_outputs",
    "lessons", "trace_fingerprint",
)
_PRIMITIVE_TYPES = {"string", "integer", "number", "boolean", "array", "object", "null", "any"}
_VERSION_PATTERN = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-[0-9A-Za-z.-]+)?$")


def skill_content_sha256(skill: dict[str, Any]) -> str:
    """Hash only executable skill content, excluding usage and validation metadata."""
    payload = {key: skill.get(key) for key in _CONTENT_FIELDS}
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class SkillRegressionHarness:
    """Validate proposed skill contracts without executing their operations."""

    def __init__(self, tools: list[dict[str, Any]] | None = None):
        self.tools = {
            str(item.get("id")): dict(item)
            for item in (tools if tools is not None else self._registered_tools())
            if isinstance(item, dict) and isinstance(item.get("id"), str)
        }

    @staticmethod
    def _registered_tools() -> list[dict[str, Any]]:
        from .tools import tool_catalog

        operations = tool_catalog().get("operations", {})
        tools: list[dict[str, Any]] = []
        for operation, spec in operations.items():
            tool_id = operation if operation.startswith("computer.") else "workspace." + operation
            tools.append({"id": tool_id, **spec})

        # Application discovery is read-only. Actions on unavailable connectors
        # are not considered promotable until the connector is installed and
        # registered locally.
        try:
            from .applications.dispatch import application_tool_catalog
            from .applications.registry import get_application_registry

            registry = get_application_registry()
            registry.discover_all()
            tools.extend(application_tool_catalog(registry))
        except Exception:
            pass
        return tools

    @staticmethod
    def _value_is_shape(value: Any) -> bool:
        if isinstance(value, str):
            return value in _PRIMITIVE_TYPES
        if isinstance(value, dict):
            if value.get("type") == "array":
                return set(value).issubset({"type", "items"}) and SkillRegressionHarness._value_is_shape(value.get("items", "any"))
            if value.get("type") == "object":
                properties = value.get("properties", {})
                return isinstance(properties, dict) and all(
                    SkillRegressionHarness._value_is_shape(item)
                    for item in properties.values()
                )
            return all(
                isinstance(key, str) and SkillRegressionHarness._value_is_shape(item)
                for key, item in value.items()
            )
        return False

    @staticmethod
    def _shape_matches(expected: Any, observed: Any) -> bool:
        if isinstance(expected, str):
            if expected == "array":
                return isinstance(observed, dict) and observed.get("type") == "array"
            if expected == "object":
                return isinstance(observed, dict)
            if expected == "number":
                return isinstance(observed, str) and observed in {"number", "integer"}
            return observed == expected
        if isinstance(expected, dict):
            expected_type = expected.get("type")
            if isinstance(observed, str):
                return observed == expected_type or (
                    expected_type == "number" and observed == "integer"
                )
            if not isinstance(observed, dict):
                return False
            observed_type = observed.get("type")
            if expected_type and observed_type != expected_type:
                return False
            if expected_type == "array":
                return SkillRegressionHarness._shape_matches(
                    expected.get("items", "any"),
                    observed.get("items", "any"),
                )
            expected_properties = expected.get("properties")
            observed_properties = observed.get("properties")
            if isinstance(expected_properties, dict):
                if not isinstance(observed_properties, dict):
                    return False
                return all(
                    key in observed_properties
                    and SkillRegressionHarness._shape_matches(value, observed_properties[key])
                    for key, value in expected_properties.items()
                )
            return True
        return False

    def validate(self, skill: dict[str, Any] | Any) -> dict[str, Any]:
        data = skill.to_dict() if callable(getattr(skill, "to_dict", None)) else dict(skill or {})
        checks: list[dict[str, str]] = []

        def check(check_id: str, passed: bool, message: str) -> None:
            checks.append({
                "id": check_id,
                "status": "passed" if passed else "failed",
                "message": message[:240],
            })

        name = data.get("name")
        description = data.get("description")
        check("identity", isinstance(name, str) and bool(name.strip()) and isinstance(description, str) and bool(description.strip()),
              "Skill name and description are present.")
        version = data.get("version")
        check("version", isinstance(version, str) and bool(_VERSION_PATTERN.fullmatch(version)),
              "Skill version follows semantic version syntax.")

        steps = data.get("reusable_steps")
        if not isinstance(steps, list) or not 1 <= len(steps) <= 20:
            steps = []
            check("steps", False, "A skill must contain between 1 and 20 reusable steps.")
        else:
            check("steps", True, "Step count is within the supported bound.")

        declared_permissions = data.get("required_permissions")
        if not isinstance(declared_permissions, list) or not all(
            isinstance(item, str) and item.strip() for item in declared_permissions
        ):
            declared_permissions = []
            check("permissions_shape", False, "Required permissions must be a list of non-empty permission IDs.")
        else:
            check("permissions_shape", True, "Required permission declarations are well formed.")

        parameters = data.get("parameters_schema")
        check("parameters", isinstance(parameters, dict) and all(
            isinstance(key, str) and self._value_is_shape(value)
            for key, value in (parameters.items() if isinstance(parameters, dict) else [])
        ), "Parameter definitions contain only type shapes, not recorded values.")

        outputs = data.get("expected_outputs")
        check("outputs", isinstance(outputs, list) and all(
            isinstance(item, str) and item.strip() for item in outputs
        ), "Expected outputs are a list of field names.")

        resolved_permissions: set[str] = set()
        for index, step in enumerate(steps, 1):
            if not isinstance(step, dict):
                check(f"step_{index}_shape", False, f"Step {index} is not an object.")
                continue

            action = step.get("action")
            if not isinstance(action, str) or not action.strip() or not action.startswith(
                ("workspace.", "computer.", "application.")
            ) or action.startswith("agent."):
                check(f"step_{index}_action", False, f"Step {index} has an unsupported action identifier.")
                continue

            tool = self.tools.get(action)
            check(f"step_{index}_registered", tool is not None,
                  f"Step {index} references a currently registered capability." if tool else
                  f"Step {index} references an unavailable or unregistered tool: {action}.")
            if tool is None:
                continue

            permission = tool.get("permission")
            if not isinstance(permission, str) or not permission:
                check(f"step_{index}_permission", False, f"Step {index} has no registered permission declaration.")
            else:
                resolved_permissions.add(permission)
                check(f"step_{index}_permission", True, f"Step {index} resolves to {permission}.")

            position = step.get("position")
            check(f"step_{index}_position", position is None or position == index,
                  f"Step {index} keeps its declared sequence position.")

            if step.get("revalidate_permissions") is not True:
                check(f"step_{index}_reauthorization", False,
                      f"Step {index} must revalidate current permissions at execution time.")
            else:
                check(f"step_{index}_reauthorization", True,
                      f"Step {index} revalidates current permissions.")

            if action.startswith("computer."):
                check(f"step_{index}_fresh_observation", step.get("requires_fresh_observation") is True,
                      f"Desktop step {index} requires a fresh observation before acting.")
            else:
                check(f"step_{index}_fresh_observation", True,
                      f"Step {index} does not require a desktop observation marker.")

            arguments = step.get("sanitized_arguments", {})
            if not isinstance(arguments, dict):
                check(f"step_{index}_arguments_shape", False,
                      f"Step {index} sanitized arguments must be a schema object.")
                continue

            allowed_arguments = tool.get("arguments", {})
            if not isinstance(allowed_arguments, dict):
                allowed_arguments = {}
            unknown = sorted(set(arguments) - set(allowed_arguments))
            check(f"step_{index}_argument_names", not unknown,
                  f"Step {index} argument names match the registered schema." if not unknown else
                  f"Step {index} contains unsupported arguments: {', '.join(str(x) for x in unknown[:6])}.")

            value_shapes_valid = all(self._value_is_shape(value) for value in arguments.values())
            check(f"step_{index}_argument_shapes", value_shapes_valid,
                  f"Step {index} stores type shapes rather than run-specific values.")
            compatible = value_shapes_valid and all(
                key not in allowed_arguments
                or self._shape_matches(allowed_arguments[key], value)
                for key, value in arguments.items()
            )
            check(f"step_{index}_schema_compatibility", compatible,
                  f"Step {index} argument shapes are compatible with the current tool contract.")

            expected_fields = step.get("expected_result_fields", [])
            check(f"step_{index}_result_fields", isinstance(expected_fields, list) and all(
                isinstance(item, str) and item.strip() for item in expected_fields
            ), f"Step {index} expected result fields are well formed.")

        check(
            "permission_scope",
            set(declared_permissions) == resolved_permissions,
            "Declared skill permissions exactly match the permissions required by its registered steps.",
        )

        failed = [item for item in checks if item["status"] == "failed"]
        content_hash = skill_content_sha256(data)
        return {
            "schema_version": 1,
            "status": "failed" if failed else "passed",
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "content_sha256": content_hash,
            "checks": checks,
            "passed_checks": len(checks) - len(failed),
            "failed_checks": len(failed),
            "step_count": len(steps),
            "registered_tool_count": len(self.tools),
            "execution_performed": False,
            "tool_invocations": 0,
        }
