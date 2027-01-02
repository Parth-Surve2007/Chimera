"""Compact model-facing observations. Never mutate durable tool evidence."""
from __future__ import annotations

import json
import math
import re


def _area(rect):
    if not isinstance(rect, dict):
        return 0
    coords = [rect.get(k) for k in ("left", "top", "right", "bottom")]
    if not all(type(c) is int and abs(c) <= 1_000_000 for c in coords):
        return 0
    left, top, right, bottom = coords
    return max(0, right - left) * max(0, bottom - top)


def _words(value):
    return set(re.findall(r"[\w-]{2,}", str(value)[:1024].casefold()))


def _desktop_view(items, objective, current, query):
    """Select usable controls from a single verified UIA generation."""
    view = {key: items.get(key) for key in ("observation_id", "session_id", "generation",
                                            "backend", "element_count", "limitation")}
    elements = items.get("elements")
    window = items.get("selected_window")
    if not isinstance(window, dict) or not isinstance(elements, list):
        return dict(view, refresh_required=True)
    pid, hwnd = window.get("pid"), window.get("hwnd")
    view["window"] = {"pid": pid, "hwnd": hwnd}
    if (not current or items.get("backend") != "uia"
            or type(pid) is not int or pid <= 0 or type(hwnd) is not int or hwnd <= 0
            or not items.get("session_id") or type(items.get("generation")) is not int):
        return dict(view, refresh_required=True)

    words = _words(objective)
    query = str(query or "")[:96].strip().casefold()
    drawing = bool(words & {"paint", "draw", "drawing", "canvas", "sketch", "illustrate"})
    candidates = []
    for element in elements:
        if not isinstance(element, dict):
            continue
        if (element.get("process_id") != pid or element.get("parent") != hwnd
                or element.get("session_id") != items["session_id"]
                or element.get("observation_generation") != items["generation"]
                or element.get("enabled") is not True or element.get("offscreen") is not False
                or not element.get("reference_id")):
            continue
        role = str(element.get("control_type") or "").casefold()
        terms = _words(element.get("name", "")) | _words(element.get("automation_id", ""))
        area = _area(element.get("rectangle"))
        surface = drawing and role in {"pane", "custom", "document", "canvas"} and area > 0
        labels = [str(element.get(key) or "")[:256].casefold()
                  for key in ("control_type", "name", "automation_id")]
        match = (2 if query in labels else int(any(query in label for label in labels))) if query else 0
        rank = (match, bool(surface and terms & {"canvas", "drawing"}), bool(surface),
                len(terms & words), element.get("focused") is True, area)
        candidates.append((rank, element))
    candidates.sort(key=lambda pair: pair[0], reverse=True)
    controls = []
    for _, element in candidates[:12]:
        control = {key: element[key] for key in (
            "reference_id", "control_type", "rectangle", "focused", "selected",
            "toggle_state", "available_actions") if element.get(key) is not None}
        control["name"] = str(element.get("name") or "")[:96]
        control["automation_id"] = str(element.get("automation_id") or "")[:64]
        controls.append(control)
    view.update(controls=controls, omitted=len(elements) - len(controls),
                refresh_required=not controls, ranked_subset=True)
    return view


def model_observation(message, *, objective="", current=False):
    """Keep runtime status separate from potentially conflicting application data."""
    tool = message.tool_result
    try:
        envelope = json.loads(message.content)
    except (ValueError, TypeError):
        envelope = {}
    if not isinstance(envelope, dict) or envelope.get("tool") != tool.name:
        envelope = {}
    check = envelope.get("verification")
    data = tool.result
    status = tool.status
    if tool.name == "computer.cua_capture_window" and isinstance(data, dict):
        frame = data.get("items", data)
        if isinstance(frame, dict) and "ocr" in frame and (
                not current or status != "completed" or tool.error
                or (isinstance(check, dict) and check.get("status") == "failed")):
            data = {"observation": "OCR frame no longer usable. Recapture before acting."}
    desktop = tool.name == "computer.inspect_elements" and isinstance(data, dict)
    if desktop and isinstance(data.get("items"), dict):
        usable = (current and status == "completed" and isinstance(check, dict)
                  and check.get("status") == "verified")
        args = envelope.get("arguments")
        query = args.get("query") if isinstance(args, dict) else None
        data = {"items": _desktop_view(data["items"], objective, usable, query)}
    # Escape data that could masquerade as the runtime envelope when the
    # Ollama transport serializes the result to text.
    reserved = isinstance(data, str) or (isinstance(data, dict) and "execution_status" in data)
    if status == "completed" and not tool.error and not check and not desktop and not reserved:
        return data

    output = {"execution_status": status, "result": data}
    if tool.error:
        output["error"] = str(tool.error)[:600]
    if isinstance(check, dict):
        output["verification"] = {k: check[k] for k in ("status", "verifier_id", "reason")
                                  if check.get(k) is not None}
    if isinstance(envelope.get("recovery"), dict):
        output["recovery"] = envelope["recovery"]
    return output


def _size(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def compact_history(messages, tools, context_limit, *, max_tokens=None, report=None):
    """Reduce only the model-facing copy, using a soft estimate of the input window.

    Image cost varies by model and resolution. Reserve a planning allowance
    per image without counting base64 bytes as text or dropping visual input.
    """
    reserve = (max_tokens if type(max_tokens) is int and max_tokens > 0
               else min(1024, max(256, context_limit // 6)))
    images = sum(len(m.get("images") or ()) for m in messages)
    image_reserve = 512 * images
    framing = 6 * len(messages) + 8 * len(tools)
    schema_bytes = _size(tools) if tools else 0
    fixed = reserve + image_reserve + framing
    target = max(0, int((context_limit - fixed) * 3.5) - schema_bytes)
    result = list(messages)
    # Count the serialized list, including separators, without copying images.
    sizes = [_size({k: v for k, v in m.items() if k != "images"}) for m in messages]
    initial = remaining = sum(sizes) + 2 + max(0, len(messages) - 1)
    pairs = replies = 0
    latest = max((i for i, m in enumerate(messages) if m.get("role") == "tool"), default=-1)
    for index, message in enumerate(messages):
        if remaining <= target or index >= latest:
            break
        if message.get("role") != "tool" or message.get("images"):
            continue
        name = message.get("tool_name")
        # Only compact the explicit runtime envelope. Treat arbitrary returned
        # data as untrusted and never infer execution status from its body.
        try:
            body = json.loads(message["content"])
        except (TypeError, KeyError, ValueError, RecursionError):
            continue
        if not isinstance(body, dict) or body.get("execution_status") != "completed":
            continue
        check = body.get("verification")
        if not isinstance(check, dict) or check.get("status") != "verified":
            continue
        if body.get("error") or body.get("recovery"):
            continue
        prior = messages[index - 1] if index else {}
        calls = prior.get("tool_calls") or []
        if (prior.get("role") != "assistant" or not isinstance(calls, list) or len(calls) != 1
                or not isinstance(calls[0], dict) or prior.get("content")
                or prior.get("images")):
            continue
        function = calls[0].get("function") or {}
        if not isinstance(function, dict) or not name:
            continue
        args = function.get("arguments")
        if function.get("name") != name or not isinstance(args, dict):
            continue
        # Replace a whole matched assistant/tool pair. Keep the tool name,
        # the target identifiers and evidence status, never a truncated JSON
        # argument that the model might copy as a new action.
        identifiers = {k: v for k, v in args.items()
                       if k in {"path", "name", "session_id", "hwnd", "output_blend_path",
                                "output_render_path"} and type(v) in (str, int) and len(str(v)) <= 240}
        summary = {"execution_status": "completed", "verification": check,
                   "history_only": True, "details_omitted": True,
                   "instruction": "Do not replay. Reinspect current state if needed."}
        replacement = dict(message, content=json.dumps(summary, separators=(",", ":")))
        previous = dict(prior, tool_calls=[dict(calls[0], function=dict(function, arguments=identifiers))])
        saved = sizes[index - 1] + sizes[index] - _size(previous) - _size(replacement)
        if saved > 0:
            result[index - 1] = previous
            result[index] = replacement
            remaining -= saved
            pairs += 1

    # Retain the most recent plain reply (e.g. the question the user just
    # answered), all current-turn content, and every instruction and tool pair.
    if remaining > target:
        last_user = max((i for i, m in enumerate(messages)
                         if m.get("role") == "user" and not m.get("images")), default=-1)
        older = [i for i, m in enumerate(messages) if i < last_user
                 and m.get("role") == "assistant" and not m.get("tool_calls")
                 and not m.get("images") and isinstance(m.get("content"), str)]
        for index in older[:-1]:
            if remaining <= target:
                break
            text = messages[index]["content"]
            if len(text) <= 768:
                continue
            excerpt = (text[:384] + "\n[Earlier reply shortened for context. "
                       "Ask for omitted details before relying on them.]\n" + text[-256:])
            replacement = dict(messages[index], content=excerpt)
            saved = sizes[index] - _size(replacement)
            if saved > 0:
                result[index] = replacement
                remaining -= saved
                replies += 1

    if report is not None:
        estimate = math.ceil((remaining + schema_bytes) / 3.5) + framing + image_reserve
        report.update(
            estimated_input_tokens=estimate,
            reserved_output_tokens=reserve,
            image_allowance_tokens=image_reserve,
            estimated_excess_tokens=max(0, estimate + reserve - context_limit),
            history_bytes_saved=initial - remaining,
            compacted_pairs=pairs,
            shortened_replies=replies,
        )
    return result
