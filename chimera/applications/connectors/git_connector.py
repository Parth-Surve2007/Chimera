"""Workspace-scoped, approval-governed local Git connector.

The connector never accepts an arbitrary repository path or shell command. Its
repository root is the exact workspace attached to the active Chimera session.
Remote writes (including push) are intentionally outside this connector.
"""
from __future__ import annotations

import contextvars
import hashlib
import os
import shutil
import subprocess
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Iterator

from ..base import BaseApplicationConnector
from ..manifest import (
    ActionRiskLevel,
    ApplicationAction,
    ApplicationManifest,
    IntegrationSurface,
)

_MAX_CAPTURE = 32_000
_MAX_STAGE_PATHS = 32
_MAX_PATH_LENGTH = 320


class GitConnector(BaseApplicationConnector):
    """Expose bounded Git inspection and explicitly approved local mutations."""

    def __init__(self, executable: str | None = None):
        self._configured_executable = executable
        self._workspace: contextvars.ContextVar[Path | None] = contextvars.ContextVar(
            "chimera_git_workspace", default=None
        )
        manifest = ApplicationManifest(
            application_id="git",
            display_name="Git",
            vendor="Git Project",
            connector_version="1.0.0",
            supported_surfaces=[IntegrationSurface.CLI],
            actions=[
                ApplicationAction(
                    action_id="status",
                    display_name="Repository Status",
                    description=(
                        "Inspect the attached workspace's Git branch and changed-file "
                        "summary. Read-only; the repository root must equal the selected workspace."
                    ),
                    risk_level=ActionRiskLevel.LEVEL_0_OBSERVE,
                    permission="git.read",
                    arguments_schema={},
                ),
                ApplicationAction(
                    action_id="diff",
                    display_name="Preview Git Diff",
                    description=(
                        "Read a bounded, no-color diff preview from the attached workspace. "
                        "Choose staged=true to inspect the index. Read-only."
                    ),
                    risk_level=ActionRiskLevel.LEVEL_0_OBSERVE,
                    permission="git.read",
                    arguments_schema={
                        "staged": {
                            "type": "boolean",
                            "optional": True,
                            "default": False,
                        }
                    },
                ),
                ApplicationAction(
                    action_id="recent_commits",
                    display_name="Recent Commits",
                    description="List up to 20 recent local commits in the attached workspace.",
                    risk_level=ActionRiskLevel.LEVEL_0_OBSERVE,
                    permission="git.read",
                    arguments_schema={
                        "limit": {
                            "type": "integer",
                            "optional": True,
                            "default": 8,
                        }
                    },
                ),
                ApplicationAction(
                    action_id="list_branches",
                    display_name="List Local Branches",
                    description="List local branch names in the attached workspace.",
                    risk_level=ActionRiskLevel.LEVEL_0_OBSERVE,
                    permission="git.read",
                    arguments_schema={},
                ),
                ApplicationAction(
                    action_id="stage_paths",
                    display_name="Stage Selected Paths",
                    description=(
                        "Stage only existing, explicitly listed workspace-relative files. "
                        "Directories and deleted paths are not supported. Requires approval."
                    ),
                    risk_level=ActionRiskLevel.LEVEL_3_PROTECTED,
                    permission="git.stage",
                    arguments_schema={
                        "paths": {
                            "type": "array",
                            "items": "string",
                            "minItems": 1,
                            "maxItems": _MAX_STAGE_PATHS,
                        }
                    },
                    expected_side_effects=["Updates the repository index for the listed paths"],
                    reversibility="reversible",
                    requires_approval=True,
                ),
                ApplicationAction(
                    action_id="create_branch",
                    display_name="Create Local Branch",
                    description=(
                        "Create and switch to a new local branch after validating its Git ref name. "
                        "Does not contact a remote. Requires approval."
                    ),
                    risk_level=ActionRiskLevel.LEVEL_3_PROTECTED,
                    permission="git.branch",
                    arguments_schema={"branch_name": "string"},
                    expected_side_effects=["Creates a local branch and switches the worktree to it"],
                    reversibility="reversible",
                    requires_approval=True,
                ),
                ApplicationAction(
                    action_id="commit",
                    display_name="Commit Staged Changes",
                    description=(
                        "Create a local commit from already staged changes using the supplied message. "
                        "Does not stage additional files or push to a remote. Git hooks and signing are "
                        "disabled for this bounded commit action. Requires approval."
                    ),
                    risk_level=ActionRiskLevel.LEVEL_3_PROTECTED,
                    permission="git.commit",
                    arguments_schema={"message": "string"},
                    expected_side_effects=["Creates one local commit from the current index"],
                    reversibility="reversible",
                    requires_approval=True,
                ),
            ],
            supported_file_extensions=[".git"],
            known_limitations=[
                "Only the exact selected workspace root may be operated on; parent or nested repositories are refused.",
                "No remote fetch, pull, push, publish, or credential operations are exposed.",
                "Staging is limited to 32 explicit existing regular files per action; directories and deleted paths are refused.",
                "Staging refuses paths with active Git clean filters to avoid executing repository-provided filter programs.",
                "Commit hooks and GPG signing are disabled for the connector's commit operation.",
            ],
            preconditions=["Git must be installed and the selected workspace must be the repository root"],
        )
        super().__init__(manifest)

    def _find_executable(self) -> str | None:
        candidate = self._configured_executable or shutil.which("git")
        if not candidate:
            return None
        path = Path(candidate).expanduser()
        if path.is_file():
            return str(path.resolve())
        return None

    def discover(self) -> ApplicationManifest:
        executable = self._find_executable()
        self.manifest.is_installed = executable is not None
        self.manifest.installation_path = str(Path(executable).parent) if executable else None
        self.manifest.metadata["executable"] = executable
        return self.manifest

    @contextmanager
    def execution_context(self, session_id: str, workspace: Path | None) -> Iterator[None]:
        """Bind Git access to this call's exact session workspace, safely per context."""
        if workspace is None:
            raise ValueError("Git requires a selected workspace")
        root = Path(workspace).expanduser().resolve()
        if not root.is_dir():
            raise ValueError("selected Git workspace is not an existing directory")
        token = self._workspace.set(root)
        try:
            yield
        finally:
            self._workspace.reset(token)

    def _workspace_root(self) -> Path:
        root = self._workspace.get()
        if root is None:
            raise PermissionError("Git actions require an active workspace-scoped execution context")
        if not root.is_dir():
            raise ValueError("selected Git workspace is no longer available")
        return root

    @staticmethod
    def _decode(value: bytes) -> str:
        return value.decode("utf-8", errors="replace")

    def _run_git(
        self,
        arguments: list[str],
        *,
        timeout: int = 20,
        max_capture: int = _MAX_CAPTURE,
        extra_config: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        """Run a fixed Git argument vector and drain output into bounded buffers."""
        root = self._workspace_root()
        executable = self._find_executable()
        if not executable:
            raise RuntimeError("Git is not installed or could not be located")

        env = os.environ.copy()
        # Environment overrides can redirect Git to another index, worktree,
        # object store, executable path or config. Keep the user's normal HOME
        # and PATH, but remove Git's command/config redirection variables.
        for key in tuple(env):
            if key.upper().startswith("GIT_"):
                env.pop(key, None)
        env.update({
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_PAGER": "cat",
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_ATTR_NOSYSTEM": "1",
            "LC_ALL": "C",
            "LANG": "C",
        })

        extra_config_args = [
            token
            for setting in extra_config
            for token in ("-c", setting)
        ]
        command = [
            executable,
            "-c", "core.fsmonitor=false",
            "-c", "color.ui=false",
            "-c", "diff.external=",
            *extra_config_args,
            *arguments,
        ]
        process = subprocess.Popen(
            command,
            cwd=str(root),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
        )
        stdout_buffer = bytearray()
        stderr_buffer = bytearray()
        truncated = {"stdout": False, "stderr": False}

        def drain(stream, buffer: bytearray, key: str) -> None:
            while True:
                chunk = stream.read(8192)
                if not chunk:
                    return
                remaining = max_capture - len(buffer)
                if remaining > 0:
                    buffer.extend(chunk[:remaining])
                if len(chunk) > max(0, remaining):
                    truncated[key] = True

        readers = [
            threading.Thread(target=drain, args=(process.stdout, stdout_buffer, "stdout"), daemon=True),
            threading.Thread(target=drain, args=(process.stderr, stderr_buffer, "stderr"), daemon=True),
        ]
        for reader in readers:
            reader.start()
        try:
            returncode = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            returncode = 124
            truncated["stderr"] = True
            marker = b"\n[Chimera: Git command timed out]"
            if len(stderr_buffer) < max_capture:
                stderr_buffer.extend(marker[: max_capture - len(stderr_buffer)])
        finally:
            for reader in readers:
                reader.join(timeout=2)

        return {
            "returncode": returncode,
            "stdout": self._decode(bytes(stdout_buffer)),
            "stderr": self._decode(bytes(stderr_buffer)),
            "truncated": truncated["stdout"] or truncated["stderr"],
        }

    def _repository_root(self) -> Path:
        workspace = self._workspace_root()
        result = self._run_git(["rev-parse", "--show-toplevel"], max_capture=4096)
        if result["returncode"] != 0:
            detail = result["stderr"].strip()[:600]
            raise ValueError(detail or "selected workspace is not a Git repository")
        reported = Path(result["stdout"].strip()).expanduser().resolve()
        if reported != workspace:
            raise PermissionError(
                "Git access is limited to a repository whose root exactly matches the selected workspace"
            )
        inside = self._run_git(["rev-parse", "--is-inside-work-tree"], max_capture=1024)
        if inside["returncode"] != 0 or inside["stdout"].strip().lower() != "true":
            raise ValueError("selected workspace is not a non-bare Git worktree")
        return workspace

    @staticmethod
    def _relative_paths(raw_paths: Any, root: Path) -> list[str]:
        if not isinstance(raw_paths, list) or not 1 <= len(raw_paths) <= _MAX_STAGE_PATHS:
            raise ValueError(f"paths must contain between 1 and {_MAX_STAGE_PATHS} explicit paths")
        normalized: list[str] = []
        seen: set[str] = set()
        for raw in raw_paths:
            if not isinstance(raw, str) or not raw.strip() or len(raw) > _MAX_PATH_LENGTH:
                raise ValueError("each staged path must be non-empty text of at most 320 characters")
            value = raw.strip()
            posix = PurePosixPath(value.replace("\\", "/"))
            windows = PureWindowsPath(value)
            if posix.is_absolute() or windows.is_absolute() or windows.drive:
                raise ValueError("staged paths must be workspace-relative")
            parts = posix.parts
            if not parts or value in {".", "./"} or any(part in {"", ".", ".."} for part in parts):
                raise ValueError("staged paths cannot be empty, dot paths, or parent traversals")
            if any(part.casefold() == ".git" for part in parts):
                raise ValueError("the .git directory cannot be staged through this connector")
            candidate = root.joinpath(*parts).resolve()
            if candidate != root and root not in candidate.parents:
                raise ValueError("staged path resolves outside the selected workspace")
            if not candidate.exists():
                raise ValueError("staged paths must refer to existing files; deleted paths are not supported")
            if not candidate.is_file():
                raise ValueError("only individual files can be staged; directories and special files are refused")
            canonical = "/".join(parts)
            marker = canonical.casefold() if os.name == "nt" else canonical
            if marker not in seen:
                normalized.append(canonical)
                seen.add(marker)
        if not normalized:
            raise ValueError("at least one distinct path is required")
        return normalized

    @staticmethod
    def _require_success(result: dict[str, Any], action: str) -> str:
        if result["returncode"] != 0:
            detail = result["stderr"].strip() or result["stdout"].strip()
            raise RuntimeError(f"Git {action} failed: {detail[:1800] or 'unknown error'}")
        return result["stdout"]

    def _status(self) -> dict[str, Any]:
        self._repository_root()
        result = self._run_git(
            ["status", "--porcelain=v1", "--branch", "--untracked-files=all", "--no-renames"],
            max_capture=16_000,
        )
        output = self._require_success(result, "status")
        lines = output.splitlines()
        branch = lines[0][3:].strip() if lines and lines[0].startswith("## ") else "unknown"
        entries = lines[1:] if lines and lines[0].startswith("## ") else lines
        return {
            "status": "completed",
            "branch": branch[:240],
            "changed_paths": entries[:200],
            "entry_count": len(entries),
            "truncated": result["truncated"] or len(entries) > 200,
            "repository_scope": "selected_workspace_root",
        }

    def _diff(self, staged: Any) -> dict[str, Any]:
        if staged is not None and type(staged) is not bool:
            raise ValueError("staged must be a boolean")
        self._repository_root()
        args = ["diff"]
        if staged:
            args.append("--cached")
        args.extend([
            "--no-ext-diff", "--no-textconv", "--no-color", "--no-renames", "--unified=3"
        ])
        result = self._run_git(args, timeout=25, max_capture=_MAX_CAPTURE)
        output = self._require_success(result, "diff")
        return {
            "status": "completed",
            "staged": bool(staged),
            "diff": output,
            "bytes_returned": len(output.encode("utf-8")),
            "truncated": result["truncated"],
        }

    def _recent_commits(self, limit: Any) -> dict[str, Any]:
        if limit is None:
            limit = 8
        if type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError("limit must be an integer from 1 to 20")
        self._repository_root()
        result = self._run_git(
            ["log", f"-n{limit}", "--date=short", "--format=%h%x09%ad%x09%s"],
            max_capture=10_000,
        )
        output = self._require_success(result, "log")
        return {
            "status": "completed",
            "commits": output.splitlines()[:20],
            "truncated": result["truncated"],
        }

    def _list_branches(self) -> dict[str, Any]:
        self._repository_root()
        result = self._run_git(
            ["branch", "--no-color", "--format=%(refname:short)"],
            max_capture=10_000,
        )
        output = self._require_success(result, "branch listing")
        branches = output.splitlines()
        return {
            "status": "completed",
            "branches": branches[:100],
            "branch_count": len(branches),
            "truncated": result["truncated"] or len(branches) > 100,
        }

    def _stage_paths(self, raw_paths: Any, approved: bool) -> dict[str, Any]:
        root = self._repository_root()
        paths = self._relative_paths(raw_paths, root)
        if not approved:
            return {
                "status": "awaiting_approval",
                "permission": "git.stage",
                "paths": paths,
            }

        pathspecs = [f":(literal){path}" for path in paths]
        attributes = self._run_git(
            ["check-attr", "-z", "filter", "--", *pathspecs],
            max_capture=256_000,
        )
        output = self._require_success(attributes, "attribute inspection")
        if attributes["truncated"]:
            raise RuntimeError(
                "Git attribute inspection exceeded its output limit; refusing to stage without a complete filter check"
            )
        if not output.endswith("\0"):
            raise RuntimeError(
                "Git attribute inspection returned an incomplete report; refusing to stage"
            )
        fields = output.split("\0")
        if (len(fields) - 1) % 3 != 0:
            raise RuntimeError(
                "Git attribute inspection returned malformed records; refusing to stage"
            )
        active_filters = []
        for index in range(0, len(fields) - 2, 3):
            path, attribute, value = fields[index:index + 3]
            if attribute == "filter" and value.strip().lower() not in {"unspecified", "unset", ""}:
                active_filters.append(path)
        if active_filters:
            raise ValueError(
                "refusing to stage paths with Git clean filters because filters can execute external programs: "
                + ", ".join(active_filters[:12])
            )

        result = self._run_git(["add", "--", *pathspecs], timeout=25, max_capture=8000)
        self._require_success(result, "add")
        return {
            "status": "completed",
            "staged_paths": paths,
            "count": len(paths),
            "verified": True,
        }

    def _create_branch(self, raw_name: Any, approved: bool) -> dict[str, Any]:
        if not isinstance(raw_name, str) or not raw_name.strip() or len(raw_name) > 120:
            raise ValueError("branch_name must be non-empty text of at most 120 characters")
        name = raw_name.strip()
        self._repository_root()
        validation = self._run_git(["check-ref-format", "--branch", name], max_capture=2000)
        if validation["returncode"] != 0:
            raise ValueError("branch_name is not a valid Git branch name")
        if not approved:
            return {"status": "awaiting_approval", "permission": "git.branch", "branch_name": name}
        # Branch switches can invoke post-checkout hooks. Use an empty
        # temporary hooks directory so repository-provided programs are never
        # executed as an implicit side effect of this connector operation.
        with tempfile.TemporaryDirectory(prefix="chimera-git-hooks-") as hooks_dir:
            result = self._run_git(
                ["switch", "--no-guess", "-c", name],
                timeout=20,
                max_capture=4000,
                extra_config=(f"core.hooksPath={Path(hooks_dir).as_posix()}",),
            )
        self._require_success(result, "branch creation")
        return {"status": "completed", "branch_name": name, "switched": True, "verified": True}

    def _commit(self, raw_message: Any, approved: bool) -> dict[str, Any]:
        if not isinstance(raw_message, str) or not raw_message.strip() or len(raw_message) > 1200:
            raise ValueError("message must be non-empty text of at most 1200 characters")
        message = raw_message.strip()
        self._repository_root()
        staged = self._run_git(["diff", "--cached", "--quiet"], max_capture=2000)
        if staged["returncode"] == 0:
            return {"status": "failed", "error": "there are no staged changes to commit"}
        if staged["returncode"] != 1:
            detail = staged["stderr"].strip()[:800]
            raise RuntimeError(detail or "could not inspect the Git index")
        if not approved:
            return {
                "status": "awaiting_approval",
                "permission": "git.commit",
                "message": message,
                "scope": "already_staged_changes_only",
            }

        # A repository's hooks are arbitrary programs. This connector disables
        # hooks and signing so the approved operation remains a single local
        # commit rather than silently executing project scripts or opening a
        # signing prompt.
        with tempfile.TemporaryDirectory(prefix="chimera-git-hooks-") as hooks_dir:
            result = self._run_git(
                ["commit", "--no-verify", "-m", message],
                timeout=30,
                max_capture=8000,
                extra_config=(
                    f"core.hooksPath={Path(hooks_dir).as_posix()}",
                    "commit.gpgsign=false",
                ),
            )
        self._require_success(result, "commit")
        head = self._run_git(["rev-parse", "HEAD"], max_capture=1024)
        commit_sha = self._require_success(head, "commit verification").strip()
        if len(commit_sha) not in {40, 64} or any(ch not in "0123456789abcdef" for ch in commit_sha.lower()):
            raise RuntimeError("Git created a commit but returned an invalid commit identifier")
        return {
            "status": "completed",
            "commit": commit_sha,
            "message": message[:240],
            "scope": "already_staged_changes_only",
            "verified": True,
            "hooks_executed": False,
            "signing_used": False,
        }

    def verify_action(
        self,
        action_id: str,
        arguments: dict[str, Any],
        execution: dict[str, Any],
    ):
        """Re-inspect Git state after an action instead of trusting its return flag."""
        from ...action_verification import VerificationResult

        verifier_id = f"application.git.{action_id}.postcondition"
        data = execution.get("data") if isinstance(execution, dict) else None
        if not isinstance(data, dict):
            data = {}
        if execution.get("status") != "completed":
            return VerificationResult(
                "unknown", verifier_id, {"execution_status": execution.get("status")},
                "The action did not return a completed execution result.",
            )
        try:
            self._repository_root()
            if action_id == "stage_paths":
                paths = self._relative_paths(arguments.get("paths"), self._workspace_root())
                result = self._run_git(
                    ["diff", "--cached", "--name-only", "-z", "--no-renames"],
                    max_capture=256_000,
                )
                if result["returncode"] != 0 or result["truncated"]:
                    return VerificationResult(
                        "unknown", verifier_id, {"returncode": result["returncode"], "truncated": result["truncated"]},
                        "Could not inspect the complete Git index after staging.",
                    )
                observed = {item for item in result["stdout"].split("\\0") if item}
                missing = sorted(set(paths) - observed)
                if missing:
                    return VerificationResult(
                        "failed", verifier_id, {"expected_paths": paths, "observed_staged_paths": sorted(observed)[:32], "missing_paths": missing},
                        "One or more requested paths are not present in the Git index.",
                    )
                worktree_matches = []
                for path in paths:
                    comparison = self._run_git(
                        ["diff", "--quiet", "--", f":(literal){path}"],
                        max_capture=1024,
                    )
                    if comparison["returncode"] == 1:
                        return VerificationResult(
                            "failed", verifier_id,
                            {"path": path, "comparison": "worktree_differs_from_index"},
                            "The requested path is staged, but its current worktree contents differ from the staged index.",
                        )
                    if comparison["returncode"] != 0:
                        return VerificationResult(
                            "unknown", verifier_id,
                            {"path": path, "returncode": comparison["returncode"]},
                            "Could not confirm that the staged index matches current worktree contents.",
                        )
                    worktree_matches.append(path)
                return VerificationResult(
                    "verified", verifier_id,
                    {"staged_paths": paths, "observed_staged_paths": sorted(observed)[:32], "worktree_matches_index": worktree_matches, "comparison": "fresh_git_index_and_worktree_inspection"},
                )

            if action_id == "create_branch":
                name = arguments.get("branch_name")
                if not isinstance(name, str) or not name.strip():
                    return VerificationResult("unknown", verifier_id, {}, "The requested branch name was unavailable.")
                name = name.strip()
                ref = self._run_git(
                    ["show-ref", "--verify", "--quiet", f"refs/heads/{name}"],
                    max_capture=1024,
                )
                if ref["returncode"] not in {0, 1}:
                    return VerificationResult("unknown", verifier_id, {"returncode": ref["returncode"]}, "Could not inspect the requested branch ref.")
                active = self._run_git(["symbolic-ref", "--short", "HEAD"], max_capture=1024)
                if active["returncode"] != 0:
                    return VerificationResult("unknown", verifier_id, {"returncode": active["returncode"]}, "Could not inspect the active branch.")
                current = active["stdout"].strip()
                if ref["returncode"] != 0 or current != name:
                    return VerificationResult(
                        "failed", verifier_id, {"requested_branch": name, "branch_exists": ref["returncode"] == 0, "active_branch": current},
                        "The requested branch is not both present and checked out.",
                    )
                return VerificationResult(
                    "verified", verifier_id,
                    {"branch": name, "active_branch": current, "comparison": "fresh_ref_and_HEAD_inspection"},
                )

            if action_id == "commit":
                commit = data.get("commit")
                message = arguments.get("message")
                if (
                    not isinstance(commit, str)
                    or len(commit) not in {40, 64}
                    or any(char not in "0123456789abcdef" for char in commit.lower())
                    or not isinstance(message, str)
                    or not message.strip()
                ):
                    return VerificationResult("unknown", verifier_id, {}, "The commit identifier or requested message was unavailable.")
                exists = self._run_git(["cat-file", "-e", f"{commit}^{{commit}}"], max_capture=1024)
                if exists["returncode"] != 0:
                    return VerificationResult(
                        "failed", verifier_id, {"commit": commit},
                        "The reported commit object cannot be found in the repository.",
                    )
                head = self._run_git(["rev-parse", "HEAD"], max_capture=1024)
                if head["returncode"] != 0:
                    return VerificationResult("unknown", verifier_id, {"commit": commit}, "Could not inspect the repository's current HEAD.")
                current_head = head["stdout"].strip()
                if current_head.lower() != commit.lower():
                    return VerificationResult(
                        "failed", verifier_id, {"reported_commit": commit, "current_head": current_head},
                        "The reported commit exists, but it is no longer the current branch HEAD.",
                    )
                subject = self._run_git(["show", "-s", "--format=%B", commit], max_capture=4000)
                if subject["returncode"] != 0 or subject["truncated"]:
                    return VerificationResult("unknown", verifier_id, {"commit": commit}, "Could not inspect the complete committed message.")
                observed_message = subject["stdout"].rstrip("\\r\\n")
                if observed_message != message.strip():
                    return VerificationResult(
                        "failed", verifier_id, {"commit": commit, "observed_message": observed_message[:1000]},
                        "The commit exists, but its stored message does not match the approved message.",
                    )
                return VerificationResult(
                    "verified", verifier_id,
                    {"commit": commit, "message": observed_message[:1000], "comparison": "fresh_git_object_inspection"},
                )

            if action_id in {"status", "diff", "recent_commits", "list_branches"}:
                fresh = {
                    "status": lambda: self._status(),
                    "diff": lambda: self._diff(arguments.get("staged", False)),
                    "recent_commits": lambda: self._recent_commits(arguments.get("limit", 8)),
                    "list_branches": lambda: self._list_branches(),
                }[action_id]()
                if fresh.get("status") != "completed":
                    return VerificationResult("unknown", verifier_id, {}, "The fresh read-only Git inspection did not complete.")
                compare_keys = {
                    "status": ("branch", "changed_paths", "entry_count", "truncated"),
                    "diff": ("staged", "diff", "bytes_returned", "truncated"),
                    "recent_commits": ("commits", "truncated"),
                    "list_branches": ("branches", "branch_count", "truncated"),
                }[action_id]
                changed = [key for key in compare_keys if fresh.get(key) != data.get(key)]
                if changed:
                    observed = {}
                    for key in changed:
                        value = fresh.get(key)
                        if key == "diff":
                            observed["diff_sha256"] = hashlib.sha256(str(value or "").encode("utf-8")).hexdigest()
                            observed["diff_bytes"] = len(str(value or "").encode("utf-8"))
                        elif key in {"changed_paths", "branches"} and isinstance(value, list):
                            observed[key] = value[:24]
                            observed[f"{key}_count"] = len(value)
                        elif key == "commits" and isinstance(value, list):
                            observed[key] = value[:8]
                        else:
                            observed[key] = value
                    return VerificationResult(
                        "unknown", verifier_id,
                        {"changed_fields": changed, "observed": observed},
                        "Git state changed or differed between the action and its independent read-back.",
                    )
                return VerificationResult(
                    "verified", verifier_id,
                    {"compared_fields": list(compare_keys), "comparison": "fresh_read_only_Git_inspection"},
                )

            return VerificationResult(
                "unknown", verifier_id, {"action": action_id},
                "No independent postcondition contract exists for this Git action.",
            )
        except Exception as exc:
            return VerificationResult(
                "unknown", verifier_id, {},
                f"Independent Git inspection failed: {str(exc)[:500]}",
            )

    def execute_action(
        self,
        action_id: str,
        arguments: dict[str, Any],
        approved: bool = False,
    ) -> dict[str, Any]:
        """Execute one declared Git operation; never interprets model text as a command."""
        try:
            if not isinstance(arguments, dict):
                raise ValueError("Git action arguments must be an object")
            if action_id == "status":
                return self._status()
            if action_id == "diff":
                return self._diff(arguments.get("staged", False))
            if action_id == "recent_commits":
                return self._recent_commits(arguments.get("limit", 8))
            if action_id == "list_branches":
                return self._list_branches()
            if action_id == "stage_paths":
                return self._stage_paths(arguments.get("paths"), approved)
            if action_id == "create_branch":
                return self._create_branch(arguments.get("branch_name"), approved)
            if action_id == "commit":
                return self._commit(arguments.get("message"), approved)
            return {"status": "failed", "error": f"unknown Git action: {action_id}"}
        except Exception as exc:
            return {"status": "failed", "error": str(exc)}
