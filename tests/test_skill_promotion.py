from __future__ import annotations

import pytest

from chimera.learning import ProposedSkill, SkillStore
from chimera.skill_validation import SkillRegressionHarness


def _tool_catalog():
    return [{
        "id": "workspace.list_files",
        "description": "List files",
        "arguments": {"relative": "string", "recursive": "boolean"},
        "permission": "workspace.read",
    }]


def _skill(name="Inspect project"):
    return ProposedSkill(
        skill_id="skill-promotion",
        name=name,
        description="A bounded workspace inspection procedure.",
        version="1.0.0",
        source_session_id="session-1",
        required_permissions=["workspace.read"],
        parameters_schema={"relative": "string"},
        reusable_steps=[{
            "position": 1,
            "action": "workspace.list_files",
            "sanitized_arguments": {"relative": "string", "recursive": "boolean"},
            "expected_result_fields": ["files"],
            "requires_fresh_observation": False,
            "revalidate_permissions": True,
        }],
        expected_outputs=["files"],
    )


def _record_pass(store, skill):
    report = SkillRegressionHarness(_tool_catalog()).validate(skill)
    assert report["status"] == "passed"
    assert store.record_validation(skill.skill_id, report) is True
    return report


def test_store_blocks_promotion_until_a_passed_validation_is_recorded(tmp_path):
    store = SkillStore(tmp_path / "skills.json")
    store.save(_skill())

    with pytest.raises(PermissionError, match="regression checks"):
        store.approve("skill-promotion")

    report = _record_pass(store, _skill())
    saved = store.get("skill-promotion")
    assert saved["validation_status"] == "passed"
    assert saved["validation_report"]["content_sha256"] == report["content_sha256"]
    assert saved["validation_report"]["execution_performed"] is False
    assert store.approve("skill-promotion") is True
    assert store.get("skill-promotion")["status"] == "approved"


def test_skill_revision_invalidates_prior_validation(tmp_path):
    store = SkillStore(tmp_path / "skills.json")
    original = _skill()
    store.save(original)
    _record_pass(store, original)

    revised = _skill(name="Inspect repository")
    store.save(revised)

    saved = store.get("skill-promotion")
    assert saved["validation_status"] == "not_run"
    assert saved["validation_report"] == {}
    with pytest.raises(PermissionError, match="regression checks"):
        store.approve("skill-promotion")


def test_validation_report_cannot_be_replayed_against_changed_content(tmp_path):
    store = SkillStore(tmp_path / "skills.json")
    skill = _skill()
    store.save(skill)
    report = SkillRegressionHarness(_tool_catalog()).validate(skill)
    assert report["status"] == "passed"

    changed = _skill(name="Changed after checks")
    with pytest.raises(ValueError, match="does not match"):
        store.record_validation("skill-promotion", report)


def test_rollback_requires_fresh_validation_after_content_restore(tmp_path):
    store = SkillStore(tmp_path / "skills.json")
    original = _skill()
    store.save(original)
    revised = _skill(name="Revised inspection")
    store.save(revised)

    assert store.rollback("skill-promotion") is True
    saved = store.get("skill-promotion")
    assert saved["name"] == "Inspect project"
    assert saved["validation_status"] == "not_run"
    with pytest.raises(PermissionError, match="regression checks"):
        store.approve("skill-promotion")


def test_failed_validation_is_persisted_but_never_promoted(tmp_path):
    store = SkillStore(tmp_path / "skills.json")
    skill = _skill()
    store.save(skill)
    invalid = skill.to_dict()
    invalid["reusable_steps"][0]["action"] = "workspace.unknown_operation"
    report = SkillRegressionHarness(_tool_catalog()).validate(invalid)

    assert report["status"] == "failed"
    assert store.record_validation(skill.skill_id, report) is True
    assert store.get(skill.skill_id)["validation_status"] == "failed"
    with pytest.raises(PermissionError, match="regression checks"):
        store.approve(skill.skill_id)
