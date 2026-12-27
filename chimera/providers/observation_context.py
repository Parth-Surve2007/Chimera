"""Compact model-facing observations. Never mutate durable tool evidence."""
from __future__ import annotations

import json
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
    desktop = tool.name == "computer.inspect_elements" and isinstance(data, dict)
    if desktop and isinstance(data.get("items"), dict):
        usable = (current and status == "completed" and isinstance(check, dict)
                  and check.get("status") == "verified")
        args = envelope.get("arguments")
        query = args.get("query") if isinstance(args, dict) else None
        data = {"items": _desktop_view(data["items"], objective, usable, query)}
    if status == "completed" and not tool.error and not check and not desktop:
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
