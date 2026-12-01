from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from chimera.agent_runtime import AgentRuntime, AgentSessionStore
from chimera.applications.connectors.git_connector import GitConnector
from chimera.applications.dispatch import (
    APPLICATION_READ_PERMISSIONS,
    application_tool_catalog,
    validate_application_arguments,
)
from chimera.applications.registry import ApplicationRegistry, get_application_registry
from chimera.providers.tool_schemas import openai_tool


def _git(root: Path, *arguments: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *arguments],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
        shell=False,
    )


@pytest.fixture
def repository(tmp_path):
    executable = shutil.which("git")
    if not executable:
        pytest.skip("Git executable is not installed")

    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.name", "Chimera Test")
    _git(root, "config", "user.email", "chimera-test@example.invalid")
    (root / "README.md").write_text("initial content\n", encoding="utf-8")
    _git(root, "add", "--", "README.md")
    _git(root, "commit", "-q", "-m", "initial commit")

    connector = GitConnector(executable=executable)
    connector.discover()
    return root, connector, executable


def _run(connector: GitConnector, root: Path, action: str, arguments=None, approved=False):
    with connector.execution_context("test-session", root):
        return connector.execute_action(action, arguments or {}, approved=approved)


def _verify(connector: GitConnector, root: Path, action: str, arguments, data):
    with connector.execution_context("test-session", root):
        return connector.verify_action(
            action, arguments, {"status": "completed", "data": data}
        )


def test_discovery_and_catalog_expose_read_and_approval_gated_actions(repository):
    _root, connector, _executable = repository
    assert connector.manifest.is_installed is True

    registry = ApplicationRegistry()
    registry.register(connector)
    catalog = {
        item["id"]: item for item in application_tool_catalog(registry)
    }

    assert "git.read" in APPLICATION_READ_PERMISSIONS
    assert catalog["application.git.status"]["permission"] == "git.read"
    assert catalog["application.git.diff"]["requires_approval"] is False
    assert catalog["application.git.stage_paths"]["requires_approval"] is True
    assert catalog["application.git.create_branch"]["requires_approval"] is True
    assert catalog["application.git.commit"]["requires_approval"] is True
    assert "application.git.push" not in catalog

    stage = next(item for item in connector.manifest.actions if item.action_id == "stage_paths")
    validate_application_arguments(stage, {"paths": ["README.md"]})
    with pytest.raises(ValueError, match="must be array"):
        validate_application_arguments(stage, {"paths": "README.md"})
    with pytest.raises(ValueError, match="must be string"):
        validate_application_arguments(stage, {"paths": ["README.md", 42]})
    with pytest.raises(ValueError, match="at least 1 items"):
        validate_application_arguments(stage, {"paths": []})
    with pytest.raises(ValueError, match="at most 32 items"):
        validate_application_arguments(stage, {"paths": [f"file-{i}.txt" for i in range(33)]})

    provider_tool = openai_tool(catalog["application.git.stage_paths"])
    path_schema = provider_tool["function"]["parameters"]["properties"]["paths"]
    assert path_schema == {
        "type": "array",
        "items": {"type": "string"},
        "minItems": 1,
        "maxItems": 32,
    }
    assert provider_tool["function"]["parameters"]["required"] == ["paths"]
    assert "staged" not in openai_tool(catalog["application.git.diff"])["function"]["parameters"]["required"]
    assert "limit" not in openai_tool(catalog["application.git.recent_commits"])["function"]["parameters"]["required"]


def test_optional_property_metadata_is_not_leaked_into_provider_schema(repository):
    _root, connector, _executable = repository
    registry = ApplicationRegistry()
    registry.register(connector)
    catalog = {
        item["id"]: item for item in application_tool_catalog(registry)
    }

    diff_tool = openai_tool(catalog["application.git.diff"])
    recent_tool = openai_tool(catalog["application.git.recent_commits"])

    assert diff_tool["function"]["parameters"]["properties"]["staged"] == {
        "type": "boolean",
        "default": False,
    }
    assert recent_tool["function"]["parameters"]["properties"]["limit"] == {
        "type": "integer",
        "default": 8,
    }


def test_read_action_arguments_have_documented_optional_defaults(repository):
    root, connector, _executable = repository

    with connector.execution_context("test-session", root):
        allowed_diff, reason_diff, _ = connector.validate_action_call(
            "diff", {}, mode="plan"
        )
        allowed_log, reason_log, _ = connector.validate_action_call(
            "recent_commits", {}, mode="plan"
        )
        assert allowed_diff is True, reason_diff
        assert allowed_log is True, reason_log

        diff = connector.execute_action("diff", {})
        history = connector.execute_action("recent_commits", {})

    assert diff["status"] == "completed"
    assert diff["staged"] is False
    assert history["status"] == "completed"
    assert len(history["commits"]) <= 8


def test_read_actions_report_status_diff_history_and_local_branches(repository):
    root, connector, _executable = repository
    (root / "README.md").write_text("modified content\n", encoding="utf-8")
    (root / "draft.txt").write_text("new file\n", encoding="utf-8")

    status = _run(connector, root, "status")
    diff = _run(connector, root, "diff", {"staged": False})
    history = _run(connector, root, "recent_commits", {"limit": 5})
    branches = _run(connector, root, "list_branches")

    assert status["status"] == "completed"
    assert status["repository_scope"] == "selected_workspace_root"
    assert any("README.md" in item for item in status["changed_paths"])
    assert "modified content" in diff["diff"]
    assert history["status"] == "completed"
    assert any("initial commit" in item for item in history["commits"])
    assert branches["status"] == "completed"
    assert status["branch"] not in {"", "unknown"}


def test_connector_requires_context_and_exact_workspace_repository_root(repository):
    root, connector, _executable = repository

    without_context = connector.execute_action("status", {})
    assert without_context["status"] == "failed"
    assert "workspace-scoped" in without_context["error"]

    nested = root / "nested"
    nested.mkdir()
    result = _run(connector, nested, "status")
    assert result["status"] == "failed"
    assert "exactly matches" in result["error"]


def test_staging_requires_approval_and_only_stages_explicit_paths(repository):
    root, connector, _executable = repository
    (root / "notes.txt").write_text("operator-selected\n", encoding="utf-8")

    pending = _run(connector, root, "stage_paths", {"paths": ["notes.txt"]})
    assert pending == {
        "status": "awaiting_approval",
        "permission": "git.stage",
        "paths": ["notes.txt"],
    }
    assert _git(root, "diff", "--cached", "--quiet").returncode == 0

    completed = _run(
        connector, root, "stage_paths", {"paths": ["notes.txt"]}, approved=True
    )
    staged_diff = _run(connector, root, "diff", {"staged": True})

    assert completed["status"] == "completed"
    assert completed["verified"] is True
    assert completed["staged_paths"] == ["notes.txt"]
    assert "operator-selected" in staged_diff["diff"]


def test_staging_rejects_directories_to_avoid_recursive_filter_bypass(repository):
    root, connector, _executable = repository
    nested = root / "nested"
    nested.mkdir()
    (nested / ".gitattributes").write_text("*.txt filter=nested-filter\n", encoding="utf-8")
    (nested / "payload.txt").write_text("nested payload\n", encoding="utf-8")

    result = _run(
        connector, root, "stage_paths",
        {"paths": ["nested"]}, approved=True,
    )

    assert result["status"] == "failed"
    assert "individual files" in result["error"]
    assert _git(root, "diff", "--cached", "--quiet").returncode == 0


@pytest.mark.parametrize(
    "path",
    ["../outside.txt", ".git/config", "C:/outside.txt", "/tmp/outside.txt", "."],
)
def test_staging_rejects_unsafe_or_unbounded_paths(repository, path):
    root, connector, _executable = repository
    result = _run(connector, root, "stage_paths", {"paths": [path]}, approved=True)
    assert result["status"] == "failed"
    assert "path" in result["error"].lower() or "paths" in result["error"].lower() or "staged" in result["error"].lower()


def test_staging_fails_closed_when_attribute_report_is_truncated(repository, monkeypatch):
    root, connector, _executable = repository
    (root / "payload.txt").write_text("must not be staged\n", encoding="utf-8")
    original = connector._run_git

    def truncated_attributes(arguments, **kwargs):
        if arguments[:3] == ["check-attr", "-z", "filter"]:
            return {
                "returncode": 0,
                "stdout": "payload.txt\0filter\0",
                "stderr": "",
                "truncated": True,
            }
        return original(arguments, **kwargs)

    monkeypatch.setattr(connector, "_run_git", truncated_attributes)
    result = _run(
        connector, root, "stage_paths",
        {"paths": ["payload.txt"]}, approved=True,
    )

    assert result["status"] == "failed"
    assert "refusing to stage" in result["error"]
    assert _git(root, "diff", "--cached", "--quiet").returncode == 0


def test_staging_refuses_active_git_clean_filters(repository):
    root, connector, _executable = repository
    (root / ".gitattributes").write_text("*.filtered filter=external-filter\n", encoding="utf-8")
    (root / "payload.filtered").write_text("payload\n", encoding="utf-8")
    _git(root, "config", "filter.external-filter.clean", "python -c pass")

    result = _run(
        connector, root, "stage_paths",
        {"paths": ["payload.filtered"]}, approved=True,
    )

    assert result["status"] == "failed"
    assert "clean filters" in result["error"]
    assert _git(root, "diff", "--cached", "--quiet").returncode == 0


def test_branch_creation_is_approval_gated_and_local_only(repository):
    root, connector, _executable = repository

    pending = _run(connector, root, "create_branch", {"branch_name": "feature/chimera-test"})
    assert pending["status"] == "awaiting_approval"
    assert pending["permission"] == "git.branch"
    assert _git(root, "branch", "--list", "feature/chimera-test").stdout.strip() == ""

    result = _run(
        connector, root, "create_branch",
        {"branch_name": "feature/chimera-test"}, approved=True,
    )

    assert result["status"] == "completed", result
    assert result["verified"] is True
    assert _git(root, "branch", "--show-current").stdout.strip() == "feature/chimera-test"


@pytest.mark.parametrize("name", ["--force", "bad name", "feature/../escape", ""])
def test_branch_creation_rejects_invalid_ref_names(repository, name):
    root, connector, _executable = repository
    result = _run(connector, root, "create_branch", {"branch_name": name}, approved=True)
    assert result["status"] == "failed"


def test_commit_uses_only_staged_changes_and_requires_approval(repository):
    root, connector, _executable = repository
    (root / "staged.txt").write_text("staged change\n", encoding="utf-8")
    (root / "unstaged.txt").write_text("must remain unstaged\n", encoding="utf-8")
    _git(root, "add", "--", "staged.txt")
    before = _git(root, "rev-parse", "HEAD").stdout.strip()

    pending = _run(connector, root, "commit", {"message": "Add staged file"})
    after_pending = _git(root, "rev-parse", "HEAD").stdout.strip()
    assert pending["status"] == "awaiting_approval"
    assert pending["scope"] == "already_staged_changes_only"
    assert after_pending == before

    result = _run(
        connector, root, "commit",
        {"message": "Add staged file"}, approved=True,
    )

    assert result["status"] == "completed", result
    assert result["verified"] is True
    assert result["hooks_executed"] is False
    assert result["signing_used"] is False
    assert result["commit"] != before
    assert _git(root, "status", "--porcelain").stdout.strip() == "?? unstaged.txt"


def test_git_verification_reinspects_staged_index_branch_and_commit(repository):
    root, connector, _executable = repository
    (root / "verified.txt").write_text("verify me\\n", encoding="utf-8")

    stage_arguments = {"paths": ["verified.txt"]}
    staged = _run(connector, root, "stage_paths", stage_arguments, approved=True)
    stage_check = _verify(connector, root, "stage_paths", stage_arguments, staged)
    assert stage_check.status == "verified"
    assert stage_check.evidence["comparison"] == "fresh_git_index_and_worktree_inspection"
    assert stage_check.evidence["worktree_matches_index"] == ["verified.txt"]

    branch_arguments = {"branch_name": "feature/verified-state"}
    created = _run(connector, root, "create_branch", branch_arguments, approved=True)
    branch_check = _verify(connector, root, "create_branch", branch_arguments, created)
    assert branch_check.status == "verified"
    assert branch_check.evidence["active_branch"] == "feature/verified-state"

    commit_arguments = {"message": "Add independently verified file"}
    committed = _run(connector, root, "commit", commit_arguments, approved=True)
    commit_check = _verify(connector, root, "commit", commit_arguments, committed)
    assert commit_check.status == "verified"
    assert commit_check.evidence["commit"] == committed["commit"]


def test_git_verification_detects_lost_staging_state(repository):
    root, connector, _executable = repository
    (root / "verified.txt").write_text("verify me\\n", encoding="utf-8")
    arguments = {"paths": ["verified.txt"]}
    staged = _run(connector, root, "stage_paths", arguments, approved=True)
    _git(root, "reset", "-q", "--", "verified.txt")

    verification = _verify(connector, root, "stage_paths", arguments, staged)

    assert verification.status == "failed"
    assert verification.evidence["missing_paths"] == ["verified.txt"]


def test_git_read_verification_reports_state_race_as_unknown(repository):
    root, connector, _executable = repository
    result = _run(connector, root, "status")
    (root / "later.txt").write_text("new state\\n", encoding="utf-8")

    verification = _verify(connector, root, "status", {}, result)

    assert verification.status == "unknown"
    assert "changed" in verification.reason


def test_commit_refuses_empty_index(repository):
    root, connector, _executable = repository
    result = _run(connector, root, "commit", {"message": "Nothing to commit"}, approved=True)
    assert result["status"] == "failed"
    assert "no staged changes" in result["error"]


class GitStageProvider:
    def __init__(self, path: str):
        self.path = path
        self.calls = 0
        self.catalog = None

    def decide(self, messages, catalog, session=None, cancel_event=None):
        self.calls += 1
        if self.calls == 1:
            self.catalog = catalog
            return {
                "type": "tool_call",
                "tool": "application.git.stage_paths",
                "invocation_id": "git-stage-1",
                "arguments": {"paths": [self.path]},
            }
        return {"type": "message", "content": "The selected file is staged."}


def test_agent_runtime_requires_approval_before_git_staging(repository, tmp_path, monkeypatch):
    root, connector, _executable = repository
    (root / "selected.txt").write_text("selected by operator\n", encoding="utf-8")
    registry = get_application_registry()
    monkeypatch.setitem(registry._connectors, "git", connector)

    provider = GitStageProvider("selected.txt")
    runtime = AgentRuntime(AgentSessionStore(tmp_path / "agent.db"), provider)
    session_id = runtime.create_session(workspace=root, mode="build")

    first = runtime.send(session_id, "Stage selected.txt in the Git repository.")

    assert first["status"] == "awaiting_approval"
    assert any(
        item["id"] == "application.git.stage_paths"
        for item in provider.catalog["tools"]
    )
    assert _git(root, "diff", "--cached", "--quiet").returncode == 0

    completed = runtime.approve_pending(session_id, approve=True)

    assert completed["status"] == "completed"
    assert "staged" in completed["message"].content
    assert "selected.txt" in _git(root, "diff", "--cached", "--name-only").stdout
    events = runtime.store.events(session_id)
    assert any(event.event_type == "tool.permission.required" for event in events)
    assert any(event.event_type == "tool.permission.granted" for event in events)
    assert any(event.event_type == "tool.completed" for event in events)
    task = runtime.task_store.latest_for_session(session_id)
    assert task is not None
    step = next(
        item for item in runtime.task_store.steps(task.task_id)
        if item.get("invocation_id") == "git-stage-1"
    )
    verification = runtime.task_store.verification_for_step(task.task_id, step["step_id"])
    assert verification is not None
    assert verification["status"] == "verified"
    assert verification["verifier_id"] == "application.git.stage_paths.postcondition"


def test_workflow_git_read_receives_workspace_execution_context(repository, tmp_path, monkeypatch):
    root, connector, _executable = repository
    registry = get_application_registry()
    monkeypatch.setitem(registry._connectors, "git", connector)

    runtime = AgentRuntime(
        AgentSessionStore(tmp_path / "workflow-agent.db"),
        object(),
    )
    session_id = runtime.create_session(workspace=root, mode="plan")

    result = runtime.execute_workflow_tool(
        session_id,
        "application.git.status",
        {},
        plan_id="git-workflow-1",
        invocation_id="git-status-1",
    )

    assert result["status"] == "completed"
    assert result["data"]["repository_scope"] == "selected_workspace_root"
    assert result["verification"]["status"] == "verified"
    assert result["verification"]["verifier_id"] == "application.git.status.postcondition"

    blocked = runtime.execute_workflow_tool(
        session_id,
        "application.git.stage_paths",
        {"paths": ["README.md"]},
        plan_id="git-workflow-2",
        invocation_id="git-stage-plan-1",
    )
    assert blocked["status"] == "blocked"
    assert "Plan Mode is read-only" in blocked["error"]
    assert _git(root, "diff", "--cached", "--quiet").returncode == 0


@pytest.mark.skipif(os.name == "nt", reason="Executable Git hook scripts are Unix-specific")
def test_branch_switch_and_commit_never_execute_repository_hooks(repository):
    root, connector, _executable = repository
    hooks_dir = root / ".git" / "hooks"
    marker = root / "hook-executed.txt"
    hook_script = f"#!/bin/sh\necho invoked >> '{marker}'\n"
    for hook_name in ("post-checkout", "pre-commit", "commit-msg", "post-commit", "reference-transaction"):
        hook = hooks_dir / hook_name
        hook.write_text(hook_script, encoding="utf-8")
        hook.chmod(0o755)

    branch = _run(
        connector, root, "create_branch",
        {"branch_name": "feature/no-hooks"}, approved=True,
    )
    (root / "hooked.txt").write_text("safe commit\n", encoding="utf-8")
    _git(root, "add", "--", "hooked.txt")
    commit = _run(
        connector, root, "commit",
        {"message": "Commit without repository hooks"}, approved=True,
    )

    assert branch["status"] == "completed", branch
    assert commit["status"] == "completed", commit
    assert not marker.exists()
