"""Translate local server failures without persisting raw server replies."""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from http.client import HTTPException

from .errors import ProviderConnectionError


class OllamaRequestError(ProviderConnectionError):
    """Only locally constructed diagnostic messages are safe to show on resume."""

    def __init__(self, message, provider_id="", model_id="", status_code=None, *, report=None):
        super().__init__(message, provider_id, model_id, status_code)
        self.report = report or {}


def request_report(payload, size, started, kind, retried):
    """Allowlist counters only. Never attach a request or server response."""
    tools = payload.get("tools", [])
    messages = payload["messages"]
    return {
        "time_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "kind": kind,
        "elapsed_ms": int((time.perf_counter() - started) * 1000),
        "request_bytes": size,
        "tool_bytes": len(json.dumps(tools, ensure_ascii=False, separators=(",", ":")).encode()) if tools else 0,
        "num_ctx": payload["options"]["num_ctx"],
        "tools": len(tools),
        "messages": len(messages),
        "images": sum(len(m.get("images", [])) for m in messages),
        "attempts": 2 if retried else 1,
    }


def failure_kind(error):
    # Ollama may include file paths or snippets of prompts in server errors.
    # Match known signals in memory and discard the original body.
    try:
        raw = error.read(8192).decode("utf-8", errors="replace")
    except (AttributeError, OSError, ValueError, TypeError, HTTPException):
        return "unknown"
    try:
        parsed = json.loads(raw)
    except (ValueError, RecursionError):
        parsed = None
    if isinstance(parsed, dict):
        raw = str(parsed.get("error", ""))
    return classify_reason(raw)


def classify_reason(raw):
    if not isinstance(raw, str):
        return "unknown"
    reason = raw[:8192].casefold()
    if any(key in reason for key in ("requires more system memory", "model requires more",
                                     "not enough system memory", "insufficient system memory")):
        return "capacity"
    if any(key in reason for key in ("out of memory", "failed to allocate", "cannot allocate memory",
                                     "cuda_error_out_of_memory", "insufficient memory", "cudamalloc")):
        return "allocation"
    if any(key in reason for key in ("context length", "context window", "input length exceeds",
                                     "prompt too long", "too many tokens", "input is too long")):
        return "context"
    if any(key in reason for key in ("invalid tool schema", "invalid json schema", "invalid tool format")):
        return "schema"
    if ("does not support thinking" in reason or "thinking is not supported" in reason
            or "does not support think mode" in reason):
        return "thinking"
    if "does not support" in reason or "not support tools" in reason:
        return "capability"
    if any(key in reason for key in ("runner process", "runner has terminated", "runner crashed",
                                     "unexpected eof", "connection reset by peer")):
        return "runner"
    return "unknown"


def diagnostic(code, report):
    hints = {
        "schema": "Ollama rejected a tool schema. Compare the text and tool diagnostic runs.",
        "timeout": "Local Ollama inference timed out. Check ollama ps and the server log.",
        "interrupted": "The connection closed during inference. Check whether the Ollama runner restarted.",
        "capacity": "Ollama reports insufficient system memory for the model. Free RAM or select a smaller installed model.",
        "allocation": "Ollama reported a memory allocation failure. Close other GPU or memory-heavy apps and check ollama ps.",
        "context": "The input exceeds the available context. Split the task or start a fresh conversation.",
        "thinking": "The selected model rejected optional thinking mode.",
        "capability": "Ollama reports an unsupported feature. Check model support for tools, thinking and image input.",
        "runner": "The Ollama runner stopped unexpectedly. Check the server log before restarting Ollama.",
        "unknown": "Ollama did not supply a recognized cause. Check the server log for the failure time.",
    }
    prefix = f"Local Ollama request failed with HTTP {code}. " if code else ""
    if code == 200:
        prefix = "Ollama returned an error in an HTTP 200 response. "
    retry = {
        "allocation": " Retried inference once with batch size 64 after allocation failure.",
        "thinking": " Retried inference once without optional thinking mode.",
    }.get(report.get("retry_reason"), "")
    stats = ", ".join(f"{key}={value}" for key, value in report.items())
    return (f"{prefix}{hints[report['kind']]}{retry} ({stats}) "
            r"Windows log: %LOCALAPPDATA%\Ollama\server.log")
