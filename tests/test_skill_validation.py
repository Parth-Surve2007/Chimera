from chimera.learning import ProposedSkill
from chimera.skill_validation import SkillRegressionHarness, skill_content_sha256


def _tool_catalog():
    return [
        {
            "id": "workspace.list_files",
            "description": "List workspace files",
            "arguments": {"relative": "string", "recursive": "boolean"},
            "permission": "workspace.read",
        },
        {
            "id": "workspace.create_file",
            "description": "Create a file",
            "arguments": {"path": "string", "content": "string"},
            "permission": "execution.write",
        },
        {
            "id": "computer.inspect_window",
            "description": "Inspect an authorized window",
            "arguments": {"session_id": "string"},
            "permission": "computer.observe",
        },
        {
            "id": "application.blender.render_scene",
            "description": "Render a scene",
            "arguments": {"scene_id": "string"},
            "permission": "blender.render",
            "app_id": "blender",
            "action_id": "render_scene",
        },
    ]


def _valid_skill(**overrides):
    value = ProposedSkill(
        skill_id="skill-validation",
        name="Inspect workspace files",
        description="List the workspace files with a bounded read operation.",
        version="1.0.0",
        source_session_id="session-1",
        required_permissions=["workspace.read"],
        parameters_schema={"relative": "string"},
        reusable_steps=[{
            "position": 1,
            "action": "workspace.list_files",
            "sanitized_arguments": {"relative": "string", "recursive": "boolean"},
            "expected_result_fields": ["files", "truncated"],
            "requires_fresh_observation": False,
            "revalidate_permissions": True,
        }],
        expected_outputs=["files"],
    ).to_dict()
    value.update(overrides)
    return value


def test_valid_skill_passes_non_executing_contract_regression_checks():
    report = SkillRegressionHarness(_tool_catalog()).validate(_valid_skill())

    assert report["status"] == "passed"
    assert report["failed_checks"] == 0
    assert report["step_count"] == 1
    assert report["execution_performed"] is False
    assert report["tool_invocations"] == 0
    assert report["content_sha256"] == skill_content_sha256(_valid_skill())


def test_unregistered_action_fails_closed():
    skill = _valid_skill()
    skill["reusable_steps"][0]["action"] = "workspace.delete_everything"
    report = SkillRegressionHarness(_tool_catalog()).validate(skill)

    assert report["status"] == "failed"
    assert any(item["id"] == "step_1_registered" and item["status"] == "failed" for item in report["checks"])


def test_argument_values_are_rejected_and_not_treated_as_schema_shapes():
    skill = _valid_skill()
    skill["reusable_steps"][0]["sanitized_arguments"]["relative"] = "Private/ClientA"
    report = SkillRegressionHarness(_tool_catalog()).validate(skill)

    assert report["status"] == "failed"
    assert any(item["id"] == "step_1_argument_shapes" and item["status"] == "failed" for item in report["checks"])


def test_argument_type_mismatch_fails_contract_compatibility():
    skill = _valid_skill()
    skill["reusable_steps"][0]["sanitized_arguments"]["recursive"] = "string"
    report = SkillRegressionHarness(_tool_catalog()).validate(skill)

    assert report["status"] == "failed"
    assert any(item["id"] == "step_1_schema_compatibility" and item["status"] == "failed" for item in report["checks"])


def test_unknown_argument_name_fails_contract_compatibility():
    skill = _valid_skill()
    skill["reusable_steps"][0]["sanitized_arguments"]["command"] = "string"
    report = SkillRegressionHarness(_tool_catalog()).validate(skill)

    assert report["status"] == "failed"
    assert any(item["id"] == "step_1_argument_names" and item["status"] == "failed" for item in report["checks"])


def test_malformed_nested_argument_shape_fails_without_raising():
    skill = _valid_skill()
    skill["reusable_steps"][0]["sanitized_arguments"]["relative"] = {}
    report = SkillRegressionHarness(_tool_catalog()).validate(skill)

    assert report["status"] == "failed"
    assert any(item["id"] == "step_1_schema_compatibility" and item["status"] == "failed" for item in report["checks"])


def test_json_schema_tool_contracts_match_sanitized_type_shapes():
    tools = [{
        "id": "workspace.list_files",
        "description": "List files",
        "arguments": {
            "relative": {"type": "string"},
            "recursive": {"type": "boolean"},
        },
        "permission": "workspace.read",
    }]
    report = SkillRegressionHarness(tools).validate(_valid_skill())

    assert report["status"] == "passed", report


def test_computer_step_requires_fresh_observation_and_permission_revalidation():
    skill = _valid_skill(
        required_permissions=["computer.observe"],
        reusable_steps=[{
            "position": 1,
            "action": "computer.inspect_window",
            "sanitized_arguments": {"session_id": "string"},
            "expected_result_fields": [],
            "requires_fresh_observation": False,
            "revalidate_permissions": False,
        }],
    )
    report = SkillRegressionHarness(_tool_catalog()).validate(skill)

    failures = {item["id"] for item in report["checks"] if item["status"] == "failed"}
    assert "step_1_fresh_observation" in failures
    assert "step_1_reauthorization" in failures


def test_permission_scope_must_match_registered_steps():
    skill = _valid_skill(required_permissions=["workspace.read", "execution.write"])
    report = SkillRegressionHarness(_tool_catalog()).validate(skill)

    assert report["status"] == "failed"
    assert any(item["id"] == "permission_scope" and item["status"] == "failed" for item in report["checks"])


def test_only_registered_application_tools_can_be_validated():
    skill = _valid_skill(
        required_permissions=["blender.render"],
        reusable_steps=[{
            "position": 1,
            "action": "application.blender.render_scene",
            "sanitized_arguments": {"scene_id": "string"},
            "expected_result_fields": ["render_path"],
            "requires_fresh_observation": False,
            "revalidate_permissions": True,
        }],
    )
    report = SkillRegressionHarness(_tool_catalog()).validate(skill)

    assert report["status"] == "passed"
    assert report["tool_invocations"] == 0


def test_internal_agent_bookkeeping_is_not_a_promotable_skill_action():
    skill = _valid_skill()
    skill["reusable_steps"][0]["action"] = "agent.todo_write"
    report = SkillRegressionHarness(_tool_catalog()).validate(skill)

    assert report["status"] == "failed"
    assert any(item["id"] == "step_1_action" and item["status"] == "failed" for item in report["checks"])
