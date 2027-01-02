"""Request-local schema selection. Only the runtime can authorize an action."""
from __future__ import annotations

import json
import re

from .tool_schemas import openai_tool

LOOKUP = "agent.find_tools"
_DISCOVERY = {
    "id": LOOKUP,
    "description": "Missing a tool? Search eligible tools once by action, app or exact ID. No action executes.",
    "arguments": {"query": {"type": "string", "minLength": 1, "maxLength": 160}},
    "permission": "agent.progress",
}
_STOP = set("a the and or it to of in for from with on this my please tool tools".split())
_ALIASES = {"docx": "document", "word": "document", "xlsx": "workbook", "excel": "workbook",
            "pptx": "presentation", "slides": "presentation", "modify": "edit", "patch": "edit",
            "write": "create", "make": "create", "find": "search", "open": "launch",
            "txt": "text", "files": "file", "folder": "list"}


def _words(text):
    words = set(re.findall(r"[a-z0-9]+", text.casefold())) - _STOP
    return words | {_ALIASES[word] for word in words if word in _ALIASES}


def _bytes(tool):
    schema = openai_tool(tool)
    return len(json.dumps(schema, ensure_ascii=False, separators=(",", ":")).encode()) if schema else 0


def _rank(item, terms, explicit):
    name = item["id"]
    action = _words(name.rsplit(".", 1)[-1])
    family = _words(name.rsplit(".", 1)[0])
    score = 10 * len(terms & action) + 5 * len(terms & family)
    if name.startswith("agent.") and not (terms & {"todo", "checklist", "plan", "skill", "delegate"}):
        score = 0
    else:
        score += min(4, len(terms & _words(str(item.get("description", ""))[:512])))
    if name == "computer.cua_capture_window" and (
            terms & {"ocr", "screenshot"} or ("visible" in terms and terms & {"labels", "text"})):
        score += 24
    if name in {"workspace.read_text", "workspace.inspect_file"} and "edit" in terms:
        score += 9
    if name in {"workspace.list_files", "workspace.read_text"} and terms & {"summarize", "analyse", "analyze", "review"}:
        score += 8
    if name in {"workspace.read_text", "workspace.create_file"} and terms & {"copy", "duplicate"}:
        score += 12
    if name == "workspace.create_file" and terms & {"txt", "md"}:
        score += 8
    return (name.casefold() in explicit, score)


def select(catalog, objective, context_limit, *, pinned=(), lookup=False):
    """Keep original definitions intact. Charge the actual converted schema size."""
    items = catalog["tools"]
    text = objective.casefold()
    terms = _words(text)
    explicit = set(re.findall(r"[a-z0-9_]+(?:\.[a-z0-9_]+)+", text))
    pinned = set(pinned)
    if lookup and text.strip() in explicit and text.strip().startswith(("workspace.", "computer.", "agent.", "application.")):
        return [item for item in items if item["id"].casefold() == text.strip()]
    ranked = []
    for item in items:
        name = item["id"]
        exact, score = _rank(item, terms, explicit)
        if not (exact or score or name in pinned):
            if lookup or name not in {"workspace.list_files", "workspace.read_text", "computer.launch",
                                      "agent.plan_write", "agent.skill_list"}:
                continue
        ranked.append(((exact, name in pinned, score), item))
    ranked.sort(key=lambda pair: pair[0], reverse=True)
    limit = max(2048, min(262144, int(context_limit or 4096)))
    # Aim for a third of the window. Keep exact requests and active steps
    # even when one schema alone exceeds the soft target.
    budget = int(limit * 3.5 / 3)
    selected = [] if lookup else [dict(_DISCOVERY)]
    used = sum(_bytes(item) + 1 for item in selected) + 1
    minimum = len(selected) + 1
    for (exact, active, _), item in ranked:
        cost = _bytes(item) + 1
        if len(selected) >= minimum and not (exact or active) and used + cost > budget:
            continue
        selected.append(item)
        used += cost
    return selected


def focus(catalog, eligible, objective, context_limit, pinned):
    """Apply after normal intent routing. Never introduce a new session capability."""
    route = catalog["routing"]
    if route["reason"] == "explicit capability discovery request":
        return catalog
    visible = {t["id"] for t in catalog["tools"]} | set(pinned)
    candidates = [t for t in eligible["tools"] if t["id"] in visible]
    if not candidates:
        return catalog
    selected = select({"tools": candidates}, objective, context_limit, pinned=pinned)
    hidden = len(eligible["tools"]) - (len(selected) - 1)
    if hidden <= 0 or (len(candidates) == len(eligible["tools"])
                       and sum(map(_bytes, selected)) >= sum(map(_bytes, candidates))):
        if len(candidates) == len(catalog["tools"]):
            return catalog
        selected = candidates
        hidden = 0
    trace = dict(route, strategy="ollama-discovery-v1", mode="focused",
                 reason="ranked eligible schemas with local lookup",
                 exposed_count=len(selected), hidden_tool_count=hidden,
                 selected_tool_ids=[t["id"] for t in selected][:40])
    return dict(catalog, tools=selected, routing=trace)
