import hashlib

import pytest

from chimera.agent_runtime import AgentRuntime
from chimera.task_execution import TaskPolicy
from chimera.tools import WorkspaceTools, tool_catalog


def _arguments(path, content, old_text, new_text):
    return {
        "path": path,
        "expected_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
        "old_text": old_text,
        "new_text": new_text,
    }


def test_edit_file_requires_approval_then_atomically_verifies_patch(tmp_path):
    target = tmp_path / "src" / "module.py"
    target.parent.mkdir()
    source = "def greet(name):\n    return f'Hello, {name}'\n"
    target.write_text(source, encoding="utf-8", newline="")
    tools = WorkspaceTools(tmp_path, tmp_path / "out")
    arguments = _arguments(
        "src/module.py",
        source,
        "return f'Hello, {name}'",
        "return f'Welcome, {name}'",
    )

    pending = tools.run("edit_file", arguments, approved=False)
    assert pending.status == "awaiting_approval"
    assert pending.data["match_count"] == 1
    assert target.read_text(encoding="utf-8") == source

    edited = tools.run("edit_file", arguments, approved=True)
    assert edited.status == "completed"
    assert edited.data["atomic_write"] is True
    assert edited.data["independent_verification"] is True
    assert edited.data["matches_replaced"] == 1
    assert edited.data["sha256_before"] == arguments["expected_sha256"]
    assert edited.data["sha256"] == hashlib.sha256(target.read_bytes()).hexdigest()
    assert target.read_text(encoding="utf-8") == source.replace(
        "return f'Hello, {name}'", "return f'Welcome, {name}'"
    )
    assert not list(target.parent.glob("*.tmp"))


def test_edit_file_rejects_stale_hash_without_overwriting_newer_content(tmp_path):
    target = tmp_path / "main.py"
    original = "VALUE = 1\n"
    target.write_text(original, encoding="utf-8")
    tools = WorkspaceTools(tmp_path, tmp_path / "out")
    arguments = _arguments("main.py", original, "VALUE = 1", "VALUE = 2")

    pending = tools.run("edit_file", arguments, approved=False)
    assert pending.status == "awaiting_approval"

    newer = "VALUE = 3  # operator edit\n"
    target.write_text(newer, encoding="utf-8")
    result = tools.run("edit_file", arguments, approved=True)

    assert result.status == "blocked"
    assert result.data["conflict"] is True
    assert result.data["current_sha256"] == hashlib.sha256(newer.encode()).hexdigest()
    assert target.read_text(encoding="utf-8") == newer


def test_edit_file_refuses_ambiguous_anchor_and_no_match(tmp_path):
    target = tmp_path / "main.py"
    source = "VALUE = 1\nVALUE = 1\n"
    target.write_text(source, encoding="utf-8")
    tools = WorkspaceTools(tmp_path, tmp_path / "out")

    duplicate = tools.run(
        "edit_file",
        _arguments("main.py", source, "VALUE = 1", "VALUE = 2"),
        approved=True,
    )
    missing = tools.run(
        "edit_file",
        _arguments("main.py", source, "MISSING = 0", "MISSING = 1"),
        approved=True,
    )

    assert duplicate.status == "failed"
    assert duplicate.data["match_count"] == 2
    assert missing.status == "failed"
    assert missing.data["match_count"] == 0
    assert target.read_text(encoding="utf-8") == source


def test_edit_file_refuses_workspace_escape_symlinks_and_unsupported_types(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    source = workspace / "source.py"
    source.write_text("VALUE = 1\n", encoding="utf-8")
    tools = WorkspaceTools(workspace, workspace / "out")
    arguments = _arguments("source.py", "VALUE = 1\n", "VALUE = 1", "VALUE = 2")

    escaped = tools.run("edit_file", {**arguments, "path": "../outside.py"}, approved=True)
    unsupported = tools.run("edit_file", {**arguments, "path": "archive.bin"}, approved=True)

    assert escaped.status == "failed"
    assert unsupported.status == "failed"

    linked = workspace / "linked.py"
    try:
        linked.symlink_to(source)
    except (OSError, NotImplementedError):
        return
    symlink = tools.run("edit_file", {**arguments, "path": "linked.py"}, approved=True)
    assert symlink.status == "failed"
    assert "symlink" in symlink.error


def test_edit_file_argument_contract_and_build_mode_policy(tmp_path):
    tool = tool_catalog()["operations"]["edit_file"]
    assert tool["permission"] == "execution.write"
    assert TaskPolicy.validate("build", "workspace.edit_file", tool["permission"])
    with pytest.raises(PermissionError, match="Plan Mode is read-only"):
        TaskPolicy.validate("plan", "workspace.edit_file", tool["permission"])

    AgentRuntime._validate_arguments(
        "edit_file",
        {
            "path": "main.py",
            "expected_sha256": "a" * 64,
            "old_text": "old",
            "new_text": "new",
        },
    )
    with pytest.raises(ValueError, match="SHA-256"):
        AgentRuntime._validate_arguments(
            "edit_file",
            {
                "path": "main.py",
                "expected_sha256": "not-a-hash",
                "old_text": "old",
                "new_text": "new",
            },
        )
    with pytest.raises(ValueError, match="required arguments"):
        AgentRuntime._validate_arguments("edit_file", {"path": "main.py"})
