"""Deterministic, explainable tool-catalog routing for compact agent models.

Routing changes only which eligible tool schemas are shown to a model. It is
not an authorization boundary: every invocation is still validated by
AgentRuntime and the capability's normal permission/approval policy.
"""
from __future__ import annotations

import re
from typing import Any

ROUTING_STRATEGY = "intent-ranked-v1"

_INTENT_TERMS: dict[str, tuple[str, ...]] = {
    "workspace_read": (
        "inspect", "read", "find", "search", "list", "review", "audit",
        "analyze", "analyse", "summarize", "explain", "understand", "explore",
        "scan", "project", "repository", "repo", "codebase", "source", "file",
        "files", "folder", "directory",
    ),
    "workspace_write": (
        "create", "write", "edit", "modify", "change", "update", "implement",
        "fix", "refactor", "generate", "add", "remove", "delete", "rename",
        "patch", "save", "overwrite", "make", "build", "new file", "copy", "duplicate",
    ),
    "terminal": (
        "terminal", "shell", "powershell", "command prompt", "command line",
        "run", "execute", "pytest", "test", "tests", "compile", "install",
        "npm", "pip", "venv", "git", "script", "debug", "lint", "build",
    ),
    "desktop_discovery": (
        "desktop", "launch", "open app", "open application", "launch application",
        "start app", "installed app", "installed applications",
    ),
    "desktop_observe": (
        "window", "windows", "screen", "screens", "screenshot", "controls",
        "inspect controls", "inspect window", "ui automation", "observe screen",
        "read screen", "visible windows", "ocr", "visible labels", "visible text",
    ),
    "desktop_action": (
        "click", "type", "interact", "press", "select", "toggle", "scroll",
        "draw", "drag", "enter text", "operate",
    ),
    "documents": (
        "document", "docx", "word", "resume", "letter", "memo",
        "create report", "write report", "generate report",
    ),
    "pdf": ("pdf",),
    "spreadsheets": (
        "spreadsheet", "excel", "xlsx", "workbook", "worksheet", "csv", "calc",
    ),
    "presentations": (
        "presentation", "powerpoint", "pptx", "slides", "slide deck", "deck",
    ),
}

_APPLICATION_HINTS: dict[str, tuple[str, ...]] = {
    "blender": ("blender", "3d scene", "3d model", "mesh", "render a scene"),
    "git": ("git", "commit", "stage", "staging", "branch", "branches", "working tree", "repository status", "git diff"),
    "sandbox": ("container sandbox", "docker image", "container image", "sandboxed command", "isolated command", "run in a container", "run in sandbox"),
    "filewatch": ("file watcher", "watch workspace", "watch files", "monitor workspace", "monitor file changes", "watch for changes", "changed files", "file change events"),
    "repl": ("python repl", "node repl", "javascript repl", "python interpreter", "node interpreter", "run python", "execute python", "run javascript", "execute javascript", "evaluate python", "repl session"),
    "ghidra": (
        "ghidra", "reverse engineer", "reverse engineering", "disassemble",
        "decompile", "firmware analysis", "binary analysis", "extract strings",
    ),
    "github": ("github", "pull request", "pull requests", "github issue"),
    "libreoffice": (
        "libreoffice", "writer", "calc", "impress", "excel", "xlsx",
        "spreadsheet", "workbook", "docx", "word document", "pptx",
        "powerpoint", "presentation",
    ),
    "obsidian": ("obsidian", "vault note", "obsidian vault"),
    "vscode": ("vscode", "visual studio code", "vs code"),
}

_WORKSPACE_READ_IDS = {
    "workspace.list_files", "workspace.inspect_file", "workspace.search_files",
    "workspace.search_text", "workspace.read_text", "workspace.read_document",
}
_WORKSPACE_WRITE_IDS = {
    "workspace.create_artifact", "workspace.create_file", "workspace.edit_file",
}
_TERMINAL_IDS = {
    "computer.run_command", "computer.start_command",
    "computer.command_status", "computer.write_command_stdin",
    "computer.stop_command",
}
_DESKTOP_DISCOVERY_IDS = {
    "computer.launch", "computer.list_applications",
    "computer.list_installed_applications", "computer.cua_list_apps",
}


def _normalise(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "").casefold()).strip()


def _tokens(value: str) -> set[str]:
    return {
        token for token in re.findall(r"[a-z0-9_]+", _normalise(value))
        if len(token) > 1
    }


def _contains_phrase(text: str, phrase: str) -> bool:
    phrase = _normalise(phrase)
    if not phrase:
        return False
    return bool(re.search(r"(?<![a-z0-9_])" + re.escape(phrase) + r"(?![a-z0-9_])", text))


def _is_exploration_request(text: str) -> bool:
    phrases = (
        "what tools", "which tools", "available tools", "all tools",
        "list tools", "show tools", "tool catalog", "tool catalogue",
        "what capabilities", "available capabilities", "list capabilities",
        "show capabilities", "all capabilities", "available integrations",
        "list integrations", "show integrations", "what can you do",
    )
    return any(_contains_phrase(text, phrase) for phrase in phrases)


def _intent_scores(text: str, tokens: set[str]) -> dict[str, int]:
    scores: dict[str, int] = {}
    for intent, terms in _INTENT_TERMS.items():
        score = 0
        for term in terms:
            if " " in term:
                if _contains_phrase(text, term):
                    score += 3
            elif term in tokens:
                score += 1
        if score:
            scores[intent] = score
    return scores


def _tool_category(tool: dict[str, Any]) -> str:
    tool_id = str(tool.get("id") or "")
    if tool_id.startswith("agent."):
        return "agent"
    if tool_id.startswith("application."):
        return "application"
    if tool_id in _WORKSPACE_READ_IDS:
        return "workspace_read"
    if tool_id == "workspace.create_presentation":
        return "presentations"
    if tool_id == "workspace.create_document":
        return "documents"
    if tool_id in {"workspace.create_workbook", "workspace.read_workbook"}:
        return "spreadsheets"
    if tool_id == "workspace.create_pdf":
        return "pdf"
    if tool_id in _WORKSPACE_WRITE_IDS:
        return "workspace_write"
    if tool_id in _TERMINAL_IDS:
        return "terminal"
    if tool_id in _DESKTOP_DISCOVERY_IDS:
        return "desktop_discovery"
    if tool_id.startswith("computer."):
        permission = str(tool.get("permission") or "")
        if permission in {"computer.input", "computer.input.foreground", "computer.invoke", "computer.close"}:
            return "desktop_action"
        return "desktop_observe"
    # Preserve future extension tools unless a future router explicitly owns
    # their category. Unknown tools must not silently disappear.
    return "other"


def _matched_applications(tools: list[dict[str, Any]], text: str, tokens: set[str]) -> set[str]:
    app_ids = {
        str(tool.get("app_id") or str(tool.get("id") or "").split(".")[1])
        for tool in tools
        if str(tool.get("id") or "").startswith("application.")
    }
    matched: set[str] = set()
    for app_id in app_ids:
        app_key = app_id.casefold()
        if app_key in tokens or any(
            _contains_phrase(text, hint)
            for hint in _APPLICATION_HINTS.get(app_key, ())
        ):
            matched.add(app_id)
    return matched


def route_tool_catalog(catalog: dict[str, Any], objective: str) -> dict[str, Any]:
    """Return a focused catalog and an explainable, non-sensitive route trace.

    Low-confidence and explicit discovery requests keep the complete eligible
    catalog. Built-in agent bookkeeping and unknown extension tools are never
    removed. The input catalog and its tool entries are not mutated.
    """
    if not isinstance(catalog, dict) or not isinstance(catalog.get("tools"), list):
        raise ValueError("catalog must contain a tools list")
    tools = [item for item in catalog["tools"] if isinstance(item, dict)]
    text = _normalise(objective)
    tokens = _tokens(text)
    total = len(tools)

    def result(selected: list[dict[str, Any]], mode: str, reason: str,
               intents: list[str] | None = None, apps: set[str] | None = None) -> dict[str, Any]:
        routed = dict(catalog)
        routed["tools"] = selected
        ids = [str(item.get("id") or "") for item in selected]
        routed["routing"] = {
            "strategy": ROUTING_STRATEGY,
            "mode": mode,
            "reason": reason,
            "matched_intents": list(intents or []),
            "matched_applications": sorted(apps or set()),
            "candidate_count": total,
            "exposed_count": len(selected),
            "hidden_tool_count": max(0, total - len(selected)),
            "selected_tool_ids": ids[:40],
        }
        return routed

    if not text:
        return result(tools, "full", "empty objective; retain full catalog")
    if _is_exploration_request(text):
        return result(tools, "full", "explicit capability discovery request")

    scores = _intent_scores(text, tokens)
    matched_apps = _matched_applications(tools, text, tokens)
    explicit_ids = {
        str(item.get("id") or "")
        for item in tools
        if str(item.get("id") or "") and _contains_phrase(text, str(item.get("id")))
    }

    if not scores and not matched_apps and not explicit_ids:
        return result(tools, "full", "low intent confidence; retain full catalog")

    # A single explicit tool name is sufficient to focus the catalog even if
    # its operation family has no natural-language intent rule yet.
    selected_categories = set(scores)
    if "workspace_write" in selected_categories:
        selected_categories.add("workspace_read")
    if selected_categories & {"documents", "pdf", "spreadsheets", "presentations"}:
        selected_categories.add("workspace_read")
    if "terminal" in selected_categories:
        selected_categories.add("workspace_read")
    if "desktop_action" in selected_categories:
        selected_categories.update({"desktop_observe", "desktop_discovery"})
    if "desktop_observe" in selected_categories:
        selected_categories.add("desktop_discovery")

    selected = []
    for item in tools:
        tool_id = str(item.get("id") or "")
        category = _tool_category(item)
        keep = (
            category in {"agent", "other"}
            or category in selected_categories
            or tool_id in explicit_ids
        )
        if category == "application":
            app_id = str(item.get("app_id") or tool_id.split(".")[1])
            keep = app_id in matched_apps or tool_id in explicit_ids
        if keep:
            selected.append(item)

    # Never return a focused catalog unless at least one eligible tool
    # belongs to the inferred category, is explicitly named, or belongs to a
    # connector matched above. Unknown extensions remain visible, but they do
    # not create false confidence that a requested operation is supported.
    actionable = [
        item for item in selected
        if (
            _tool_category(item) in selected_categories
            or str(item.get("id") or "") in explicit_ids
            or (
                _tool_category(item) == "application"
                and str(item.get("app_id") or str(item.get("id") or "").split(".")[1]) in matched_apps
            )
        )
    ]
    if not actionable:
        return result(tools, "full", "no eligible tool matched; retain full catalog")

    # A route that removes very little context is not worth the risk of hiding
    # a useful extension. Keep the full catalog in that case.
    if len(selected) >= max(1, int(total * 0.85)):
        return result(tools, "full", "focused route would save too little context",
                      sorted(scores), matched_apps)

    return result(
        selected,
        "focused",
        "matched objective intent; kept core and relevant capability tools",
        sorted(scores),
        matched_apps,
    )
