"""Build reviewable plan templates from currently validated procedures."""
from __future__ import annotations

import re
from typing import Any

from .skill_validation import SkillRegressionHarness, skill_content_sha256
from .task_execution import TaskPolicy
from .task_planning import MAX_PLAN_STEPS

# Every eligible action has an independent verification contract. A template
# never carries past paths, values, coordinates, sessions, or permissions.
SUPPORTED = frozenset({
    "workspace.list_files", "workspace.inspect_file", "workspace.read_text",
    "workspace.read_workbook", "workspace.create_artifact", "workspace.edit_file",
    "workspace.create_document", "workspace.create_pdf", "workspace.create_file",
    "workspace.create_workbook", "application.blender.create_scene",
})


def approved_content(item: dict[str, Any] | None) -> bool:
    return bool(isinstance(item, dict) and item.get("status") == "approved"
                and not item.get("review_required") and item.get("validation_status") == "passed"
                and item.get("validated_content_hash") == skill_content_sha256(item))


def _terms(text):
    return set(re.findall(r"[a-z0-9]{3,}", text.casefold()[:2000])) - {
        "the", "and", "create", "make", "new", "workspace", "application", "workflow",
    }


def rank_key(skill, objective):
    actions = [step.get("action", "") for step in skill.get("reusable_steps", [])[:20]
               if isinstance(step, dict)]
    terms = _terms(" ".join([str(skill.get("name", "")), *map(str, actions)]))
    query = _terms(objective)
    for source, target in (("xlsx", "workbook"), ("excel", "workbook"),
                           ("word", "document"), ("docx", "document")):
        if source in query:
            query.add(target)
    usage = skill.get("usage_count", 0)
    return (not bool(skill.get("pinned")), -len(terms & query),
            -usage if type(usage) is int else 0, str(skill.get("name", "")).casefold())


def plan_template(skill, tools, mode):
    if not approved_content(skill):
        raise ValueError("Skill is missing, changed, unapproved or awaiting review")
    steps = skill.get("reusable_steps")
    if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_PLAN_STEPS:
        raise ValueError(f"Skill plan requires 1 to {MAX_PLAN_STEPS} steps")
    harness = SkillRegressionHarness(tools)
    if harness.validate(skill)["status"] != "passed":
        raise ValueError("Skill no longer matches the current tool catalogue")
    output = []
    for index, step in enumerate(steps, 1):
        tool = step["action"]
        if tool not in SUPPORTED:
            raise ValueError(f"No reusable verification contract for {tool}")
        TaskPolicy.validate(mode, tool, harness.tools[tool]["permission"])
        output.append({
            "key": f"procedure_{index}",
            "description": f"Use {tool} with fresh task inputs and verify its result",
            "allowed_tools": [tool],
            "depends_on": [output[-1]["key"]] if output else [],
        })
    return output
