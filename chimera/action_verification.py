"""Independent postcondition checks for governed Chimera actions.

A connector's successful return value is not proof that the requested state
exists. These verifiers re-open workspace artifacts or ask a connector to
inspect its target system after execution. Unsupported actions stay unknown.
"""
from __future__ import annotations

import hashlib
import json
import ntpath
import os
import stat
import zipfile
from xml.etree import ElementTree as ET
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Callable


MAX_VERIFY_FILE_BYTES = 2_000_000
MAX_VERIFY_LIST_FILES = 200


@dataclass(frozen=True)
class VerificationResult:
    """Outcome of an independent postcondition check."""

    status: str  # verified, failed, or unknown
    verifier_id: str
    evidence: dict[str, Any]
    reason: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "verifier_id": self.verifier_id,
            "evidence": self.evidence,
            "reason": self.reason,
        }


class ActionVerifier:
    """Dispatch action-family checks without trusting the action's success flag."""

    def verify(
        self,
        tool_id: str,
        arguments: dict[str, Any],
        execution: dict[str, Any],
        *,
        workspace: Path | None = None,
        artifact_output: Path | None = None,
        connector: Any = None,
        action_id: str | None = None,
        session_id: str | None = None,
    ) -> VerificationResult:
        if not isinstance(execution, dict) or execution.get("status") != "completed":
            return VerificationResult(
                "unknown",
                "runtime.no_completed_action",
                {"tool": tool_id, "execution_status": execution.get("status") if isinstance(execution, dict) else None},
                "Independent verification is only attempted after a completed tool execution.",
            )
        if not isinstance(arguments, dict):
            return VerificationResult(
                "unknown", "runtime.invalid_arguments", {},
                "The execution arguments were not an object.",
            )

        if tool_id.startswith("workspace."):
            return self._verify_workspace(
                tool_id.removeprefix("workspace."),
                arguments,
                execution.get("data") if isinstance(execution.get("data"), dict) else {},
                workspace,
                artifact_output,
            )

        if tool_id.startswith("computer.") and connector is not None:
            verifier_id = f"computer.{action_id or 'unknown'}.postcondition"
            verifier = getattr(connector, "verify_action", None) if connector is not None else None
            if not callable(verifier) or not action_id:
                return VerificationResult(
                    "unknown", verifier_id, {"tool": tool_id},
                    "No independent desktop postcondition contract is registered for this action.",
                )
            try:
                outcome = verifier(
                    action_id, arguments, execution,
                    owner_session_id=session_id,
                    workspace=workspace,
                )
                if isinstance(outcome, VerificationResult):
                    return outcome
                if isinstance(outcome, dict):
                    status = str(outcome.get("status", "unknown"))
                    if status not in {"verified", "failed", "unknown"}:
                        status = "unknown"
                    return VerificationResult(
                        status,
                        str(outcome.get("verifier_id", verifier_id)),
                        outcome.get("evidence") if isinstance(outcome.get("evidence"), dict) else {},
                        outcome.get("reason"),
                    )
                return VerificationResult(
                    "unknown", "computer.invalid_contract_result", {"tool": tool_id},
                    "The desktop verifier returned an unsupported result.",
                )
            except Exception as exc:
                return VerificationResult(
                    "unknown", f"{verifier_id}.error", {},
                    f"Independent desktop inspection failed: {str(exc)[:500]}",
                )

        if tool_id.startswith("application.") and connector is not None:
            verifier = getattr(connector, "verify_action", None)
            if not callable(verifier) or not action_id:
                return VerificationResult(
                    "unknown", "application.no_contract",
                    {"tool": tool_id},
                    "This application action has no independent postcondition contract yet.",
                )
            try:
                context_factory = getattr(connector, "execution_context", None)
                if callable(context_factory) and workspace is not None:
                    with context_factory(session_id, workspace):
                        outcome = verifier(action_id, arguments, execution)
                else:
                    outcome = verifier(action_id, arguments, execution)
                if isinstance(outcome, VerificationResult):
                    return outcome
                if isinstance(outcome, dict):
                    return VerificationResult(
                        str(outcome.get("status", "unknown")),
                        str(outcome.get("verifier_id", f"{tool_id}.verification")),
                        outcome.get("evidence") if isinstance(outcome.get("evidence"), dict) else {},
                        outcome.get("reason"),
                    )
                return VerificationResult(
                    "unknown", "application.invalid_contract_result", {"tool": tool_id},
                    "The connector returned an unsupported verification result.",
                )
            except Exception as exc:
                return VerificationResult(
                    "unknown", f"{tool_id}.verification_error", {},
                    f"Independent connector inspection failed: {str(exc)[:500]}",
                )

        return VerificationResult(
            "unknown", "runtime.no_contract",
            {"tool": tool_id},
            "No independent postcondition contract is registered for this action family.",
        )

    @staticmethod
    def _unknown(verifier_id: str, reason: str, evidence: dict[str, Any] | None = None):
        return VerificationResult("unknown", verifier_id, evidence or {}, reason)

    @staticmethod
    def _failed(verifier_id: str, reason: str, evidence: dict[str, Any] | None = None):
        return VerificationResult("failed", verifier_id, evidence or {}, reason)

    @staticmethod
    def _safe_location(root: Path, relative: Any, *, base: Path | None = None, allow_dot: bool = False) -> Path:
        """Resolve a workspace-relative path while refusing links and escapes."""
        if not isinstance(relative, str) or not relative.strip():
            raise ValueError("path must be non-empty workspace-relative text")
        normalized = relative.replace("\\", "/")
        drive, _tail = ntpath.splitdrive(relative)
        pure = PurePosixPath(normalized)
        if pure.is_absolute() or drive or any(part == ".." for part in pure.parts):
            raise ValueError("path is absolute or escapes the selected workspace")
        parts = [part for part in pure.parts if part not in {"", "."}]
        if not parts and not allow_dot:
            raise ValueError("path must identify a concrete item")

        root = Path(root).resolve(strict=True)
        start = Path(base).resolve(strict=True) if base is not None else root
        if base is None and root == Path(root.anchor).resolve() and parts and parts[0].casefold() == "desktop":
            from .tools import WorkspaceTools
            start = WorkspaceTools._known_desktop_directory().resolve(strict=True)
            parts = parts[1:]
        if start != root and root not in start.parents:
            raise ValueError("verification base is outside the selected workspace")
        if not parts and not allow_dot and start == root:
            raise ValueError("path must identify a concrete item")

        target = start
        for part in parts:
            target = target / part
            info = target.lstat()
            if stat.S_ISLNK(info.st_mode):
                raise ValueError("verification refuses symlinked paths")
            if os.name == "nt" and getattr(info, "st_file_attributes", 0) & 0x400:
                raise ValueError("verification refuses Windows reparse points and junctions")

        resolved = target.resolve(strict=True)
        if resolved != root and root not in resolved.parents:
            raise ValueError("verified path resolved outside the selected workspace")
        return resolved

    def _operation_target(self, root: Path, arguments: dict[str, Any], data: dict[str, Any]) -> Path:
        """Bind the tool's requested path to the workspace-relative path it reported."""
        requested = self._safe_location(root, arguments.get("path"))
        reported_value = data.get("path")
        if not isinstance(reported_value, str) or not reported_value.strip():
            return requested
        reported = self._safe_location(root, reported_value)
        if requested != reported:
            raise ValueError("the action-reported path does not resolve to the requested target")
        return reported

    def _verify_workspace(
        self,
        operation: str,
        arguments: dict[str, Any],
        data: dict[str, Any],
        workspace: Path | None,
        artifact_output: Path | None,
    ) -> VerificationResult:
        verifier_id = f"workspace.{operation}.postcondition"
        if workspace is None:
            return self._unknown(verifier_id, "No selected workspace was available for independent inspection.")
        try:
            root = Path(workspace).expanduser().resolve(strict=True)
            if not root.is_dir():
                return self._unknown(verifier_id, "The selected workspace is no longer a directory.")

            if operation in {"create_file", "read_text", "inspect_file"}:
                target = self._operation_target(root, arguments, data)
                return self._verify_file_operation(operation, arguments, data, target)

            if operation == "read_document":
                from .document_reader import read_document
                target = self._operation_target(root, arguments, data)
                fresh = read_document(target, arguments)
                fresh["path"] = target.relative_to(root).as_posix()
                if json.dumps(data, sort_keys=True) != json.dumps(fresh, sort_keys=True):
                    return self._failed(verifier_id, "Document or extracted text changed during inspection")
                return VerificationResult("verified", verifier_id, {
                    key: fresh[key] for key in ("sha256", "bytes", "page", "offset", "characters", "has_text")
                })

            if operation == "read_workbook":
                from .workbooks import read_workbook
                target = self._operation_target(root, arguments, data)
                fresh = read_workbook(target, arguments)
                fresh["path"] = target.relative_to(root).as_posix()
                if json.dumps(data, sort_keys=True) != json.dumps(fresh, sort_keys=True):
                    return self._failed(verifier_id, "Workbook page changed during inspection")
                return VerificationResult("verified", verifier_id, {
                    key: fresh[key] for key in ("sha256", "bytes", "start_row", "start_column", "returned_rows")
                })

            if operation == "create_presentation":
                from .presentations import read_back
                target = self._operation_target(root, arguments, data)
                evidence = read_back(root, target, arguments, data)
                return VerificationResult("verified", verifier_id, evidence)

            if operation == "create_workbook":
                from .workbooks import read_back
                target = self._operation_target(root, arguments, data)
                if not data.get("sha256"):
                    return self._unknown(verifier_id, "Missing workbook creation fingerprint")
                evidence = read_back(target, arguments.get("recipe_json"), data)
                return VerificationResult("verified", verifier_id, evidence)

            if operation in {"create_document", "create_pdf"}:
                target = self._operation_target(root, arguments, data)
                if operation == "create_document":
                    return self._verify_docx(arguments, data, target)
                return self._verify_pdf(arguments, data, target)

            if operation == "create_artifact":
                name = arguments.get("name")
                if not isinstance(name, str) or Path(name).name != name:
                    return self._failed(verifier_id, "The requested artifact name is not a simple filename.")
                if artifact_output is None:
                    return self._unknown(verifier_id, "The artifact output directory was unavailable.")
                target = self._safe_location(root, name, base=Path(artifact_output))
                return self._verify_created_file(verifier_id, target, arguments.get("content"), data)

            if operation == "edit_file":
                target = self._operation_target(root, arguments, data)
                return self._verify_edit_file(arguments, data, target)

            if operation == "list_files":
                return self._verify_list_files(root, arguments, data)

            return self._unknown(
                verifier_id,
                "This workspace action does not yet have an independent postcondition contract.",
                {"operation": operation},
            )
        except FileNotFoundError:
            return self._failed(verifier_id, "The expected output or observation target does not exist.")
        except (OSError, UnicodeError, ValueError, TypeError, zipfile.BadZipFile) as exc:
            return self._failed(verifier_id, f"Independent workspace inspection failed: {str(exc)[:500]}")

    def _verify_file_operation(
        self,
        operation: str,
        arguments: dict[str, Any],
        data: dict[str, Any],
        target: Path,
    ) -> VerificationResult:
        verifier_id = f"workspace.{operation}.postcondition"
        info = target.lstat()
        if not stat.S_ISREG(info.st_mode):
            return self._failed(verifier_id, "The observed target is not a regular file.", {"path": str(target)})
        if info.st_size > MAX_VERIFY_FILE_BYTES:
            return self._unknown(verifier_id, "The file exceeds the independent verification size limit.", {"size_bytes": info.st_size})
        actual = target.read_bytes()
        digest = hashlib.sha256(actual).hexdigest()

        if operation == "read_text":
            reported = data.get("content")
            try:
                observed_text = actual.decode("utf-8")
            except UnicodeDecodeError:
                return self._failed(verifier_id, "The observed file is not valid UTF-8.", {"path": str(target)})
            if not isinstance(reported, str) or observed_text != reported:
                return self._failed(verifier_id, "The file changed between the read action and independent inspection.", {"path": str(target), "sha256": digest})
            return VerificationResult("verified", verifier_id, {"path": str(target), "sha256": digest, "bytes": len(actual), "comparison": "exact_utf8_content"})

        if operation == "inspect_file":
            if data.get("sha256") != digest or data.get("bytes") != len(actual):
                return self._failed(verifier_id, "Fresh file metadata does not match the action's observation.", {"path": str(target), "sha256": digest, "bytes": len(actual)})
            return VerificationResult("verified", verifier_id, {"path": str(target), "sha256": digest, "bytes": len(actual), "comparison": "fresh_metadata"})

        expected = arguments.get("content")
        if not isinstance(expected, str):
            return self._unknown(verifier_id, "The expected file content was unavailable.")
        expected_bytes = expected.encode("utf-8")
        if actual != expected_bytes:
            return self._failed(verifier_id, "The created file does not exactly match the requested content.", {"path": str(target), "sha256": digest, "bytes": len(actual), "expected_sha256": hashlib.sha256(expected_bytes).hexdigest()})
        if data.get("sha256") not in (None, digest) or data.get("bytes") not in (None, len(actual)):
            return self._failed(verifier_id, "The action's reported file metadata does not match the independently observed file.", {"path": str(target), "sha256": digest, "bytes": len(actual)})
        return VerificationResult("verified", verifier_id, {"path": str(target), "sha256": digest, "bytes": len(actual), "comparison": "exact_requested_bytes"})

    def _verify_created_file(
        self,
        verifier_id: str,
        target: Path,
        expected_content: Any,
        data: dict[str, Any],
    ) -> VerificationResult:
        if not isinstance(expected_content, str):
            return self._unknown(verifier_id, "The expected artifact content was unavailable.")
        info = target.lstat()
        if not stat.S_ISREG(info.st_mode):
            return self._failed(verifier_id, "The artifact is not a regular file.", {"path": str(target)})
        actual = target.read_bytes()
        expected = expected_content.encode("utf-8")
        digest = hashlib.sha256(actual).hexdigest()
        if actual != expected:
            return self._failed(verifier_id, "The artifact bytes do not match the requested content.", {"path": str(target), "sha256": digest, "bytes": len(actual)})
        reported_path = data.get("artifact")
        if reported_path and Path(str(reported_path)).resolve() != target:
            return self._failed(verifier_id, "The action reported a different artifact path.", {"expected_path": str(target), "reported_path": str(reported_path)})
        if data.get("bytes") not in (None, len(actual)):
            return self._failed(verifier_id, "The action's reported byte count does not match the artifact.", {"path": str(target), "bytes": len(actual)})
        return VerificationResult("verified", verifier_id, {"path": str(target), "sha256": digest, "bytes": len(actual), "comparison": "exact_requested_bytes"})

    def _verify_docx(
        self,
        arguments: dict[str, Any],
        data: dict[str, Any],
        target: Path,
    ) -> VerificationResult:
        verifier_id = "workspace.create_document.postcondition"
        info = target.lstat()
        if not stat.S_ISREG(info.st_mode):
            return self._failed(verifier_id, "The Word document is not a regular file.", {"path": str(target)})
        if info.st_size > MAX_VERIFY_FILE_BYTES:
            return self._unknown(verifier_id, "The Word document exceeds the independent verification size limit.")
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        if data.get("sha256") not in (None, digest) or data.get("bytes") not in (None, info.st_size):
            return self._failed(verifier_id, "The action's reported document metadata does not match the observed file.", {"path": str(target), "sha256": digest, "bytes": info.st_size})

        namespace = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        try:
            with zipfile.ZipFile(target, "r") as archive:
                required = {"[Content_Types].xml", "word/document.xml", "word/styles.xml", "_rels/.rels"}
                names = set(archive.namelist())
                missing = sorted(required - names)
                if missing:
                    return self._failed(verifier_id, "The OOXML package is missing required parts.", {"missing_parts": missing})
                if sum(item.file_size for item in archive.infolist()) > MAX_VERIFY_FILE_BYTES * 4:
                    return self._unknown(verifier_id, "The expanded Word package exceeds the independent inspection limit.")
                root = ET.fromstring(archive.read("word/document.xml"))
        except (zipfile.BadZipFile, KeyError, ET.ParseError, OSError) as exc:
            return self._failed(verifier_id, f"The Word document package could not be independently parsed: {str(exc)[:300]}")

        if root.tag != namespace + "document":
            return self._failed(verifier_id, "The OOXML main document root is invalid.")
        paragraphs = []
        for paragraph in root.findall(".//" + namespace + "p"):
            parts = []
            for node in paragraph.iter():
                if node.tag == namespace + "t":
                    parts.append(node.text or "")
                elif node.tag == namespace + "br":
                    parts.append("\n")
            paragraphs.append("".join(parts))

        title = arguments.get("title")
        content = arguments.get("content")
        if not isinstance(title, str) or not isinstance(content, str):
            return self._unknown(verifier_id, "The requested title or document content was unavailable.")
        title = title.strip()
        expected_paragraphs = [title]
        normalized = content.replace("\r\n", "\n").replace("\r", "\n")
        for block in normalized.split("\n\n"):
            lines = [line.rstrip() for line in block.split("\n")]
            text = "\n".join(line for line in lines if line.strip())
            if not text:
                expected_paragraphs.append("")
                continue
            first = text.split("\n", 1)[0]
            if first.startswith("### "):
                text = text[4:]
            elif first.startswith("## "):
                text = text[3:]
            elif first.startswith("# "):
                text = text[2:]
            elif first.startswith(("- ", "* ")):
                text = "• " + text[2:]
            expected_paragraphs.append(text)

        if paragraphs != expected_paragraphs:
            return self._failed(
                verifier_id,
                "Independently extracted Word paragraphs do not match the requested title and content.",
                {"path": str(target), "paragraph_count": len(paragraphs), "expected_paragraph_count": len(expected_paragraphs), "extracted_preview": [item[:240] for item in paragraphs[:8]]},
            )
        return VerificationResult(
            "verified", verifier_id,
            {"path": str(target), "sha256": digest, "bytes": info.st_size, "paragraph_count": len(paragraphs), "comparison": "fresh_ooxml_readback"},
        )

    def _verify_pdf(
        self,
        arguments: dict[str, Any],
        data: dict[str, Any],
        target: Path,
    ) -> VerificationResult:
        verifier_id = "workspace.create_pdf.postcondition"
        info = target.lstat()
        if not stat.S_ISREG(info.st_mode):
            return self._failed(verifier_id, "The PDF output is not a regular file.", {"path": str(target)})
        if info.st_size > MAX_VERIFY_FILE_BYTES * 8:
            return self._unknown(verifier_id, "The PDF exceeds the independent verification size limit.")
        raw = target.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if not raw.startswith(b"%PDF-"):
            return self._failed(verifier_id, "The observed file does not have a valid PDF signature.", {"path": str(target)})
        if data.get("sha256") not in (None, digest) or data.get("bytes") not in (None, len(raw)):
            return self._failed(verifier_id, "The action's reported PDF metadata does not match the observed file.", {"path": str(target), "sha256": digest, "bytes": len(raw)})
        try:
            from pypdf import PdfReader
            reader = PdfReader(str(target), strict=True)
            if reader.is_encrypted or not reader.pages:
                return self._failed(verifier_id, "The PDF is encrypted or contains no pages.", {"path": str(target)})
            extracted = "\n".join(page.extract_text() or "" for page in reader.pages)
        except Exception as exc:
            return self._failed(verifier_id, f"The PDF could not be independently parsed: {str(exc)[:400]}")
        title = arguments.get("title")
        content = arguments.get("content")
        if not isinstance(title, str) or not isinstance(content, str):
            return self._unknown(verifier_id, "The requested PDF title or content was unavailable.")
        normalize = lambda value: " ".join(str(value or "").split())
        expected = normalize(title.strip() + "\n" + content)
        observed = normalize(extracted)
        if observed != expected:
            return self._failed(
                verifier_id,
                "Independently extracted PDF text does not match the requested title and content.",
                {"path": str(target), "sha256": digest, "page_count": len(reader.pages), "expected_text_length": len(expected), "observed_text_length": len(observed)},
            )
        return VerificationResult(
            "verified", verifier_id,
            {"path": str(target), "sha256": digest, "bytes": len(raw), "page_count": len(reader.pages), "extracted_text_length": len(observed), "comparison": "fresh_pdf_text_extraction"},
        )

    def _verify_edit_file(
        self,
        arguments: dict[str, Any],
        data: dict[str, Any],
        target: Path,
    ) -> VerificationResult:
        verifier_id = "workspace.edit_file.postcondition"
        info = target.lstat()
        if not stat.S_ISREG(info.st_mode):
            return self._failed(verifier_id, "The edited target is not a regular file.", {"path": str(target)})
        if info.st_size > MAX_VERIFY_FILE_BYTES:
            return self._unknown(verifier_id, "The edited file exceeds the independent verification size limit.")
        actual = target.read_bytes()
        digest = hashlib.sha256(actual).hexdigest()
        before = arguments.get("expected_sha256")
        old_text = arguments.get("old_text")
        new_text = arguments.get("new_text")
        if not isinstance(before, str) or not isinstance(old_text, str) or not old_text or not isinstance(new_text, str):
            return self._unknown(verifier_id, "The edit precondition or patch text was unavailable.")
        before = before.casefold()
        if data.get("sha256_before") != before or data.get("sha256") != digest:
            return self._failed(verifier_id, "The post-edit file hash does not match the recorded precondition/result hashes.", {"path": str(target), "sha256_before": data.get("sha256_before"), "observed_sha256": digest, "reported_sha256": data.get("sha256")})
        if digest == before:
            return self._failed(verifier_id, "The file hash did not change after the requested edit.", {"path": str(target), "sha256": digest})
        try:
            observed_text = actual.decode("utf-8")
        except UnicodeDecodeError:
            return self._failed(verifier_id, "The edited file is no longer valid UTF-8.", {"path": str(target), "sha256": digest})
        if new_text and new_text not in observed_text:
            return self._failed(verifier_id, "The requested replacement text is absent from the edited file.", {"path": str(target), "sha256": digest})
        if "replacement_offset" in data:
            offset = data["replacement_offset"]
            if (type(offset) is not int or not 0 <= offset <= len(observed_text)
                    or not observed_text.startswith(new_text, offset)):
                return self._failed(verifier_id, "The replacement is not at the reported offset.")
            original = observed_text[:offset] + old_text + observed_text[offset + len(new_text):]
            if hashlib.sha256(original.encode("utf-8")).hexdigest() != before:
                return self._failed(verifier_id, "Reversing the patch did not recover the inspected file.")
        elif old_text not in new_text and old_text in observed_text:
            return self._failed(verifier_id, "The old anchor text remains in the edited file.", {"path": str(target), "sha256": digest})
        if data.get("matches_replaced") != 1:
            return self._failed(verifier_id, "The action did not report exactly one replaced anchor.", {"path": str(target), "matches_replaced": data.get("matches_replaced")})
        return VerificationResult("verified", verifier_id, {"path": str(target), "sha256_before": before, "sha256": digest, "bytes": len(actual), "comparison": "fresh_hash_and_patch_postconditions"})

    def _verify_list_files(self, root: Path, arguments: dict[str, Any], data: dict[str, Any]) -> VerificationResult:
        verifier_id = "workspace.list_files.postcondition"
        relative = arguments.get("relative", ".")
        directory = self._safe_location(root, relative, allow_dot=True)
        if not directory.is_dir():
            return self._failed(verifier_id, "The listing target is no longer a directory.", {"path": str(directory)})
        if data.get("truncated") is True:
            return self._unknown(verifier_id, "The original file listing was truncated and cannot be compared completely.")
        recursive = arguments.get("recursive", True)
        if type(recursive) is not bool:
            return self._unknown(verifier_id, "The listing recursion option was invalid.")
        pending = [directory]
        observed: list[str] = []
        visited_dirs = 0
        while pending and visited_dirs < 5000:
            current = pending.pop()
            visited_dirs += 1
            try:
                with os.scandir(current) as entries:
                    children = sorted(entries, key=lambda item: item.name.casefold())
            except OSError as exc:
                return self._unknown(
                    verifier_id,
                    f"The independent listing could not inspect a directory: {str(exc)[:240]}",
                    {"path": str(current)},
                )
            child_dirs: list[Path] = []
            for entry in children:
                try:
                    if entry.is_symlink():
                        continue
                    info = entry.stat(follow_symlinks=False)
                    if os.name == "nt" and getattr(info, "st_file_attributes", 0) & 0x400:
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        if recursive:
                            child_dirs.append(Path(entry.path))
                    elif stat.S_ISREG(info.st_mode):
                        observed.append(Path(entry.path).relative_to(root).as_posix())
                        if len(observed) > MAX_VERIFY_LIST_FILES:
                            return self._unknown(verifier_id, "The independent listing exceeded the verification item limit.", {"limit": MAX_VERIFY_LIST_FILES})
                except OSError as exc:
                    return self._unknown(
                        verifier_id,
                        f"The independent listing could not inspect an entry: {str(exc)[:240]}",
                        {"directory": str(current), "entry": entry.name[:160]},
                    )
            pending.extend(reversed(child_dirs))
        if pending:
            return self._unknown(verifier_id, "The independent listing exceeded its directory traversal limit.")
        actual = sorted(observed)
        reported = data.get("files")
        if not isinstance(reported, list):
            return self._failed(verifier_id, "The tool did not return a file array.")
        if sorted(reported) != actual:
            return self._failed(verifier_id, "Fresh workspace contents differ from the tool's file listing.", {"reported_count": len(reported), "observed_count": len(actual), "reported_sample": sorted(str(item) for item in reported)[:12], "observed_sample": actual[:12]})
        return VerificationResult("verified", verifier_id, {"path": str(directory), "file_count": len(actual), "comparison": "fresh_directory_walk"})
