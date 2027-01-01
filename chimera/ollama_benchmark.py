"""Opt-in local capabilities and inference checks with synthetic inputs only."""
from __future__ import annotations

import json
from http.client import HTTPConnection, HTTPException

from .providers.errors import ProviderConnectionError, ProviderMalformedResponseError
from .providers.ollama_failures import OllamaRequestError
from .providers.schemas import GenerationRequest, NormalizedMessage, ToolResult


def declarations(tag):
    """Read only known fields from the selected model on the local Ollama server."""
    conn = HTTPConnection("127.0.0.1", 11434, timeout=5)
    unavailable = {"stage": "metadata", "status": "unknown"}
    try:
        conn.request("POST", "/api/show", json.dumps({"model": tag}).encode(),
                     {"Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            return dict(unavailable, http=response.status)
        body = response.read(2_000_001)
        if len(body) > 2_000_000:
            return unavailable
        data = json.loads(body)
    except (OSError, HTTPException, ValueError, RecursionError):
        return unavailable
    finally:
        conn.close()
    if not isinstance(data, dict):
        return unavailable
    capabilities = data.get("capabilities")
    known = {"completion", "vision", "tools", "thinking", "embedding"}
    declared = sorted(known.intersection(c for c in capabilities if isinstance(c, str))) \
        if isinstance(capabilities, list) else []
    info = data.get("model_info")
    context = None
    if isinstance(info, dict):
        architecture = info.get("general.architecture")
        if isinstance(architecture, str):
            value = info.get(architecture + ".context_length")
            if type(value) is int and 0 < value < 2 ** 31:
                context = value
    return {"stage": "metadata", "status": "reported" if declared or context else "unknown",
            "declared": declared, "max_context": context}


def attempt_inference(adapter, stage, messages, tools=()):
    report = {}
    request = GenerationRequest(model=adapter.model_id, messages=messages, tools=tools)
    try:
        response = adapter.generate(request, diagnostics=report)
    except OllamaRequestError as exc:
        return None, {"stage": stage, "status": "failed", "http": exc.status_code, **exc.report}
    except ProviderConnectionError as exc:
        return None, {"stage": stage, "status": "failed", "http": exc.status_code,
                      "kind": "model_missing" if exc.status_code == 404 else "connection"}
    except ProviderMalformedResponseError:
        return None, {"stage": stage, "status": "failed", "kind": "malformed_response"}
    return response, {"stage": stage, "status": "received", **report}


def _grade(row, passed, reason):
    return dict(row, status="passed" if passed else "failed", kind="correct" if passed else reason)


def benchmark(adapter):
    """Stop on transport failures. Continue independent checks after wrong answers."""
    # The adapter may start the installed runtime on the first inference.
    first = (NormalizedMessage(role="user", content="Reply with exactly OK and nothing else."),)
    result, row = attempt_inference(adapter, "short", first)
    yield row if result is None else _grade(
        row, not result.tool_calls and result.content.strip() == "OK", "wrong_answer")
    # A runner failure does not imply the server cannot report model features.
    yield declarations(adapter.model_id)
    if result is None:
        return

    rows = "\n".join(f"Row {i}: inventory count {i % 7}." for i in range(160))
    long = (NormalizedMessage(role="user", content=rows + "\nReply only with the count for row 135."),)
    result, row = attempt_inference(adapter, "retrieval", long)
    if result is None:
        yield row
        return
    yield _grade(row, not result.tool_calls and result.content.strip() == str(135 % 7), "wrong_answer")

    name = "workspace.read_text"
    tools = ({"id": "workspace.list_files", "description": "List files in a directory.",
              "arguments": {"relative": "string", "recursive": "boolean"}},
             {"id": name, "description": "Read a text file.", "arguments": {"path": "string"}})
    goal = NormalizedMessage(role="user", content=(
        "Read sample.txt with exactly one tool call. Return only the inventory code from the result."))
    result, row = attempt_inference(adapter, "tool_selection", (goal,), tools)
    if result is None:
        yield row
        return
    valid = (row.get("proposed_tools") == 1 and len(result.tool_calls) == 1
             and result.tool_calls[0].name == name
             and result.tool_calls[0].arguments == {"path": "sample.txt"})
    yield _grade(row, valid, "unexpected_tool_call")
    if not valid:
        yield {"stage": "continuation", "status": "skipped", "kind": "invalid_proposal"}
        return
    # Never dispatch the proposed action or touch the filesystem.
    call = result.tool_calls[0]
    observation = ToolResult(call.id, name, {"content": "Inventory code: VIOLET-482"})
    messages = (goal, NormalizedMessage(role="assistant", tool_calls=(call,)),
                NormalizedMessage(role="tool", tool_result=observation))
    result, row = attempt_inference(adapter, "continuation", messages, tools)
    if result is None:
        yield row
        return
    yield _grade(row, not result.tool_calls and result.content.strip() == "VIOLET-482", "wrong_continuation")
