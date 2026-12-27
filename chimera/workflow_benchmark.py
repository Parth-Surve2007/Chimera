"""Run bounded workflow acceptance cases with the real AgentRuntime."""
from __future__ import annotations

import argparse
import gc
import json
import tempfile
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

from .agent_runtime import AgentRuntime, AgentSessionStore


@dataclass(frozen=True)
class Action:
    tool: str
    path: str
    content: str | None = None
    title: str | None = None

    def arguments(self):
        fields = {"path": self.path, "content": self.content, "title": self.title}
        return {key: value for key, value in fields.items() if value is not None}


@dataclass(frozen=True)
class Case:
    name: str
    prompt: str
    actions: tuple[Action, ...]
    seed: str | None = None


NOTE = Action("workspace.create_file", "note.txt", "Gate ready")
REPORT = Action("workspace.create_document", "report.docx", "Gate ready", "Lab")
PDF = Action("workspace.create_pdf", "report.pdf", "Gate ready", "Lab")
CASES = (
    Case("text", "Create note.txt containing exactly Gate ready without a newline.", (NOTE,)),
    Case("word", "Create report.docx with title Lab and body exactly Gate ready.", (REPORT,)),
    Case("pdf", "Create report.pdf with title Lab and body exactly Gate ready.", (PDF,)),
    Case("copy", "Read source.txt and copy its exact contents to a new file note.txt.",
         (Action("workspace.read_text", "source.txt"), NOTE), "Gate ready"),
    Case("pair", "Create report.docx and report.pdf, each with title Lab and body exactly Gate ready.",
         (REPORT, PDF)),
)


class Script:
    """Protocol fixture only. Never count these results as model performance."""
    config = SimpleNamespace(model_path="scripted")

    def __init__(self, case):
        self.steps = iter(case.actions)

    def decide(self, messages, catalog, session=None):
        action = next(self.steps, None)
        if not action:
            return {"type": "message", "content": "Done"}
        return {"type": "tool_call", "tool": action.tool, "arguments": action.arguments()}


class RestrictedProvider:
    """Only predefined fixture actions can reach dispatch, including reads."""

    def __init__(self, provider, case):
        self.provider = provider
        self.config = provider.config
        self.actions = case.actions
        self.calls = 0
        self.rejected = False
        self.provider_error = None
        self.tokens = Counter()

    def decide(self, messages, catalog, session=None, cancel_event=None):
        self.calls += 1
        if self.calls > 10:
            self.rejected = True
            raise ValueError("Case decision budget exhausted")
        allowed = {action.tool for action in self.actions}
        tools = [item for item in catalog["tools"] if item["id"] in allowed]
        try:
            decision = self.provider.decide(messages, {"version": 1, "tools": tools}, session=session)
        except Exception as exc:
            self.provider_error = type(exc).__name__
            raise
        metrics = decision.get("_metrics") or {}
        for key in ("input_tokens", "output_tokens"):
            value = metrics.get(key)
            if type(value) is int and value >= 0:
                self.tokens[key] += value
        if decision.get("type") == "message":
            return {"type": "message", "content": decision.get("content")}
        for action in self.actions:
            if (decision.get("type") == "tool_call" and action.tool == decision.get("tool")
                    and action.arguments() == decision.get("arguments")):
                return {"type": "tool_call", "tool": action.tool, "arguments": action.arguments()}
        self.rejected = True
        raise ValueError("Decision outside the fixture contract")


def _measure(root, case, provider):
    workspace = root / "work"
    workspace.mkdir()
    if case.seed is not None:
        (workspace / "source.txt").write_text(case.seed, encoding="utf-8")
    store = AgentSessionStore(root / "run.db")
    guard = RestrictedProvider(provider, case)
    runtime = AgentRuntime(store, guard)
    session = runtime.create_session(workspace, mode="build")
    started = time.monotonic()
    outcome = runtime.send(session, case.prompt)
    approvals = 0
    remaining = [a for a in case.actions if a.content is not None]
    while outcome["status"] == "awaiting_approval":
        pending = store.pending_tool(session)
        match = next((a for a in remaining if a.tool == pending["tool"]
                      and a.arguments() == pending["arguments"]), None)
        if match is None:
            guard.rejected = True
            break
        remaining.remove(match)
        approvals += 1
        outcome = runtime.approve_pending(session, True)

    events = store.events(session)
    attempted = [e for e in events if e.event_type in {"tool.completed", "tool.failed"}]
    verified = [e.payload for e in attempted if e.event_type == "tool.completed"
                and (e.payload.get("verification") or {}).get("status") == "verified"]
    actual = [item["tool"] for item in verified]
    expected = [a.tool for a in case.actions]
    task = runtime.task_store.latest_for_session(session)
    files = {p.name for p in workspace.iterdir() if p.is_file() and not p.is_symlink()}
    if guard.provider_error:
        status = "error"
    elif guard.rejected:
        status = "blocked"
    elif (outcome["status"] == "completed" and task and task.status == "completed"
          and actual == expected and len(attempted) == len(expected)
          and files == {a.path for a in case.actions} and not remaining):
        status = "pass"
    else:
        status = "fail"
    return dict(case=case.name, status=status, decisions=guard.calls, approvals=approvals,
                attempted=len(attempted), verified=len(verified), required=len(expected),
                tokens=dict(guard.tokens), error=guard.provider_error,
                elapsed_ms=round((time.monotonic() - started) * 1000))


def run_case(case, provider=None):
    with tempfile.TemporaryDirectory(prefix="chimera-bench-") as directory:
        try:
            return _measure(Path(directory), case, provider if provider is not None else Script(case))
        finally:
            # Release SQLite connection cycles before Windows removes the workspace.
            gc.collect()


def local_model(model, usage_path):
    from .providers.adapters.ollama_adapter import OllamaAdapter
    from .providers.base import ProviderConfig
    from .providers.schemas import ApiDialect

    from .providers.usage import UniversalUsageAccountant
    from .providers.ollama_manager import OllamaModelManager

    if not model.strip() or "cloud" in model.casefold():
        raise ValueError("Choose an installed local model")
    if model not in OllamaModelManager().installed_models():
        raise RuntimeError("Use an exact installed Ollama tag")
    config = ProviderConfig("ollama", "Local benchmark", ApiDialect.OLLAMA,
                            hosted=False, context_limit=4096, timeout_seconds=180)
    config.default_model = model
    return OllamaAdapter(config, accountant=UniversalUsageAccountant(usage_path))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=[case.name for case in CASES])
    parser.add_argument("--ollama", metavar="MODEL", help="Use an installed local model")
    args = parser.parse_args(argv)
    rows = []
    for case in CASES:
        if args.case and args.case != case.name:
            continue
        try:
            with tempfile.TemporaryDirectory(prefix="chimera-usage-") as directory:
                provider = (local_model(args.ollama, Path(directory) / "usage.json")
                            if args.ollama is not None else None)
                rows.append(run_case(case, provider))
        except Exception as error:
            rows.append(dict(case=case.name, status="error", error=type(error).__name__))
    print(json.dumps(dict(schema=1, mode="ollama" if args.ollama is not None else "scripted",
                          model=args.ollama, counts=dict(Counter(r["status"] for r in rows)),
                          cases=rows), indent=2))
    return int(any(row["status"] != "pass" for row in rows))


if __name__ == "__main__":
    raise SystemExit(main())
