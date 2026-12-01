"""Conservative context-window estimates for AgentRuntime requests.

The estimate is intentionally heuristic and local. It never sends content to a
tokenizer service, truncates history, or changes model settings.
"""
from __future__ import annotations

import json
import math
from typing import Any


_ESTIMATOR = "utf8-bytes/3.5 + message/tool framing"


def _positive_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if parsed > 0 else None


def estimate_tokens(text: str) -> int:
    """Estimate token count conservatively from UTF-8 bytes.

    This is not a tokenizer. Real token counts vary by model, language and
    tokenizer vocabulary; callers must present the result as approximate.
    """
    value = str(text or "")
    return math.ceil(len(value.encode("utf-8")) / 3.5)


def _model_limits(provider: Any) -> tuple[int | None, int]:
    profile = getattr(provider, "profile", None)
    config = getattr(provider, "config", None)
    local_provider = getattr(provider, "local_provider", None)
    local_config = getattr(local_provider, "config", None)

    context_limit = (
        _positive_int(getattr(profile, "context_limit", None))
        or _positive_int(getattr(config, "context_limit", None))
        or _positive_int(getattr(config, "context", None))
        or _positive_int(getattr(local_config, "context", None))
    )
    output_reserve = (
        _positive_int(getattr(config, "max_tokens", None))
        or _positive_int(getattr(local_config, "max_tokens", None))
        or 0
    )
    return context_limit, output_reserve


def estimate_context_budget(messages, catalog: dict[str, Any], provider: Any) -> dict[str, Any]:
    """Estimate prompt cost and compare it with the selected model's limits."""
    message_items = []
    message_framing = 0
    for message in messages or []:
        role = str(getattr(message, "role", "user") or "user")
        content = str(getattr(message, "content", "") or "")
        message_items.append({"role": role, "content": content})
        message_framing += 6

    message_tokens = estimate_tokens(json.dumps(
        message_items, ensure_ascii=False, separators=(",", ":")
    )) + message_framing

    tools = catalog.get("tools", []) if isinstance(catalog, dict) else []
    if not isinstance(tools, list):
        tools = []
    tool_payload = [
        item for item in tools
        if isinstance(item, dict)
    ]
    tool_schema_tokens = (
        estimate_tokens(json.dumps(
            tool_payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True
        ))
        + (8 * len(tool_payload))
    )

    estimated_prompt_tokens = message_tokens + tool_schema_tokens
    context_limit, output_reserve = _model_limits(provider)
    input_budget = (
        max(0, context_limit - output_reserve)
        if context_limit is not None else None
    )

    if input_budget is None:
        status = "unknown"
        utilization_percent = None
        remaining = None
    else:
        utilization_percent = round(
            (estimated_prompt_tokens / max(1, input_budget)) * 100, 1
        )
        remaining = max(0, input_budget - estimated_prompt_tokens)
        if estimated_prompt_tokens > input_budget:
            status = "exceeds"
        elif utilization_percent >= 90:
            status = "critical"
        elif utilization_percent >= 80:
            status = "warning"
        else:
            status = "ok"

    profile = getattr(provider, "profile", None)
    provider_config = getattr(provider, "config", None)
    local_config = getattr(getattr(provider, "local_provider", None), "config", None)
    model_id = (
        getattr(profile, "model_id", None)
        or getattr(provider_config, "default_model", None)
    )
    # Never copy a local filesystem path into persisted telemetry. A generic
    # family label is enough when no model identifier was configured.
    if not model_id and (
        getattr(provider_config, "model_path", None)
        or getattr(local_config, "model_path", None)
    ):
        model_id = "Local GGUF"
    return {
        "estimator": _ESTIMATOR,
        "confidence": "rough_estimate",
        "status": status,
        "model": str(model_id)[:160] if model_id else None,
        "message_count": len(message_items),
        "tool_count": len(tool_payload),
        "estimated_message_tokens": message_tokens,
        "estimated_tool_schema_tokens": tool_schema_tokens,
        "estimated_prompt_tokens": estimated_prompt_tokens,
        "context_limit_tokens": context_limit,
        "reserved_output_tokens": output_reserve,
        "available_input_tokens": input_budget,
        "remaining_input_tokens": remaining,
        "utilization_percent": utilization_percent,
        "action": (
            "Review the conversation or choose a model with a larger context window; "
            "Chimera has not removed or rewritten any history."
            if status in {"warning", "critical", "exceeds"}
            else None
        ),
    }
