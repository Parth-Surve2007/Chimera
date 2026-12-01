from __future__ import annotations

import hashlib

import pytest

from chimera.action_verification import ActionVerifier
from chimera.tools import WorkspaceTools


def _verify(verifier, tool, arguments, result, workspace, output=None):
    return verifier.verify(
        tool,
        arguments,
        {"status": result.status, "data": result.data},
        workspace=workspace,
        artifact_output=output,
    )


def test_create_file_is_independently_reopened_and_compared(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    tools = WorkspaceTools(workspace, workspace / ".chimera-out")
    verifier = ActionVerifier()
    arguments = {"path": "src/main.py", "content": "print('hello')\n"}

    result = tools.run("create_file", arguments, approved=True)
    verification = _verify(verifier, "workspace.create_file", arguments, result, workspace)

    assert result.status == "completed"
    assert verification.status == "verified"
    assert verification.verifier_id == "workspace.create_file.postcondition"
    assert verification.evidence["comparison"] == "exact_requested_bytes"
    assert verification.evidence["sha256"] == hashlib.sha256(
        (workspace / "src/main.py").read_bytes()
    ).hexdigest()


def test_create_file_detects_post_action_tampering(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    tools = WorkspaceTools(workspace, workspace / ".chimera-out")
    arguments = {"path": "main.py", "content": "VALUE = 1\n"}
    result = tools.run("create_file", arguments, approved=True)
    (workspace / "main.py").write_text("VALUE = 2\n", encoding="utf-8")

    verification = _verify(ActionVerifier(), "workspace.create_file", arguments, result, workspace)

    assert verification.status == "failed"
    assert "does not exactly match" in verification.reason


def test_create_artifact_is_reopened_from_private_output_directory(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    output = workspace / ".chimera-agent-artifacts" / "conversation"
    tools = WorkspaceTools(workspace, output)
    arguments = {"name": "summary.md", "content": "# Summary\nEvidence-backed.\n"}
    result = tools.run("create_artifact", arguments, approved=True)

    verification = _verify(
        ActionVerifier(), "workspace.create_artifact", arguments, result, workspace, output
    )

    assert verification.status == "verified"
    assert verification.evidence["path"] == result.data["artifact"]
    assert verification.evidence["comparison"] == "exact_requested_bytes"


def test_read_text_is_compared_with_a_fresh_file_read(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    target = workspace / "notes.txt"
    target.write_text("current state\n", encoding="utf-8")
    tools = WorkspaceTools(workspace, workspace / "out")
    arguments = {"path": "notes.txt"}
    result = tools.run("read_text", arguments)
    assert _verify(ActionVerifier(), "workspace.read_text", arguments, result, workspace).status == "verified"

    target.write_text("changed after observation\n", encoding="utf-8")
    verification = _verify(ActionVerifier(), "workspace.read_text", arguments, result, workspace)
    assert verification.status == "failed"
    assert "changed between" in verification.reason


def test_inspect_file_compares_fresh_hash_and_size(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    target = workspace / "main.py"
    target.write_text("print('ok')\n", encoding="utf-8")
    tools = WorkspaceTools(workspace, workspace / "out")
    arguments = {"path": "main.py"}
    result = tools.run("inspect_file", arguments)
    assert _verify(ActionVerifier(), "workspace.inspect_file", arguments, result, workspace).status == "verified"

    target.write_text("print('tampered')\n", encoding="utf-8")
    verification = _verify(ActionVerifier(), "workspace.inspect_file", arguments, result, workspace)
    assert verification.status == "failed"


def test_list_files_is_rewalked_and_detects_directory_changes(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "main.py").write_text("print('ok')\n", encoding="utf-8")
    tools = WorkspaceTools(workspace, workspace / "out")
    arguments = {"relative": ".", "recursive": True}
    result = tools.run("list_files", arguments)
    assert _verify(ActionVerifier(), "workspace.list_files", arguments, result, workspace).status == "verified"

    (workspace / "new.py").write_text("print('new')\n", encoding="utf-8")
    verification = _verify(ActionVerifier(), "workspace.list_files", arguments, result, workspace)
    assert verification.status == "failed"
    assert "differ from" in verification.reason


def test_docx_is_independently_reopened_and_paragraphs_are_compared(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    tools = WorkspaceTools(workspace, workspace / "out")
    arguments = {
        "path": "report.docx",
        "title": "  Project Report  ",
        "content": "# Summary\\n\\nFirst paragraph.\\nSecond line.\\n\\n- Item one\\n- Item two",
    }
    result = tools.run("create_document", arguments, approved=True)
    verification = _verify(ActionVerifier(), "workspace.create_document", arguments, result, workspace)

    assert result.status == "completed"
    assert verification.status == "verified"
    assert verification.evidence["comparison"] == "fresh_ooxml_readback"


def test_pdf_is_independently_reopened_and_extracted_text_is_compared(tmp_path):
    pytest.importorskip("reportlab")
    pytest.importorskip("pypdf")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    tools = WorkspaceTools(workspace, workspace / "out")
    arguments = {
        "path": "report.pdf",
        "title": "  Project Report  ",
        "content": "First paragraph.\\nSecond line.",
    }
    result = tools.run("create_pdf", arguments, approved=True)
    verification = _verify(ActionVerifier(), "workspace.create_pdf", arguments, result, workspace)

    assert result.status == "completed"
    assert verification.status == "verified"
    assert verification.evidence["comparison"] == "fresh_pdf_text_extraction"


def test_edit_file_verification_reopens_hash_and_patch_postconditions(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    target = workspace / "main.py"
    original = "VALUE = 1\n"
    target.write_text(original, encoding="utf-8")
    import hashlib
    arguments = {
        "path": "main.py",
        "expected_sha256": hashlib.sha256(original.encode()).hexdigest(),
        "old_text": "VALUE = 1",
        "new_text": "VALUE = 2",
    }
    tools = WorkspaceTools(workspace, workspace / "out")
    result = tools.run("edit_file", arguments, approved=True)
    verification = _verify(ActionVerifier(), "workspace.edit_file", arguments, result, workspace)

    assert result.status == "completed"
    assert verification.status == "verified"
    assert verification.evidence["comparison"] == "fresh_hash_and_patch_postconditions"


def test_verification_refuses_symlink_targets(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside.py"
    outside.write_text("SECRET = 1\n", encoding="utf-8")
    linked = workspace / "linked.py"
    try:
        linked.symlink_to(outside)
    except (OSError, NotImplementedError):
        return

    result = ActionVerifier().verify(
        "workspace.read_text",
        {"path": "linked.py"},
        {"status": "completed", "data": {"path": "linked.py", "content": "SECRET = 1\n"}},
        workspace=workspace,
    )
    assert result.status == "failed"
    assert "symlink" in result.reason


def test_unsupported_actions_remain_unknown_not_fake_success():
    result = ActionVerifier().verify(
        "computer.visual_action",
        {"action": "click"},
        {"status": "completed", "data": {"status": "completed"}},
    )
    assert result.status == "unknown"
    assert result.verifier_id == "runtime.no_contract"
