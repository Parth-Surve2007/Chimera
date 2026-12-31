"""Translate local server failures without persisting raw server replies."""
from __future__ import annotations

import json
from http.client import HTTPException

from .errors import ProviderConnectionError


class OllamaRequestError(ProviderConnectionError):
    """Only locally constructed diagnostic messages are safe to show on resume."""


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
    reason = raw.casefold()
    if any(key in reason for key in ("requires more system memory", "model requires more",
                                     "not enough system memory", "insufficient system memory")):
        return "capacity"
    if any(key in reason for key in ("out of memory", "failed to allocate", "cannot allocate memory",
                                     "cuda_error_out_of_memory", "insufficient memory", "cudamalloc")):
        return "allocation"
    if any(key in reason for key in ("context length", "context window", "input length exceeds",
                                     "prompt too long", "too many tokens", "input is too long")):
        return "context"
    if "does not support" in reason or "not support tools" in reason:
        return "capability"
    if any(key in reason for key in ("runner process", "runner has terminated", "runner crashed",
                                     "unexpected eof", "connection reset by peer")):
        return "runner"
    return "unknown"


def diagnostic(code, kind, payload):
    hints = {
        "capacity": "Ollama reports insufficient system memory for the model. Free RAM or select a smaller installed model.",
        "allocation": "Ollama reported a memory allocation failure. Close other GPU or memory-heavy apps and check ollama ps.",
        "context": "The input exceeds the available context. Split the task or start a fresh conversation.",
        "capability": "Ollama reports an unsupported feature. Check model support for tools, thinking and image input.",
        "runner": "The Ollama runner stopped unexpectedly. Check the server log before restarting Ollama.",
        "unknown": "Ollama did not supply a recognized cause. Check the server log for the failure time.",
    }
    options = payload["options"]
    stats = (f"num_ctx={options['num_ctx']}, tools={len(payload.get('tools', []))}, "
             f"messages={len(payload['messages'])}, "
             f"images={sum(len(m.get('images', [])) for m in payload['messages'])}")
    retry = " Retried inference once with batch size 64." if "num_batch" in options else ""
    return (f"Local Ollama request failed with HTTP {code}. {hints[kind]}{retry} "
            f"({stats}) Windows log: %LOCALAPPDATA%\\Ollama\\server.log")
