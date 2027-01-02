"""Live acceptance for an isolated Windows runner with a disposable desktop."""
import os
import re
import tempfile
from pathlib import Path

from chimera.computer_runtime import ComputerSessionManager
from chimera.workflow_benchmark import local_model


def require(condition, detail):
    if not condition:
        raise RuntimeError(detail)


def propose(provider):
    """Require a real tool proposal and generate a bounded piece of test text."""
    catalog = {"tools": [{"id": "computer.launch", "description": "Launch an application by name",
                          "arguments": {"executable": "string"}}]}
    decision = provider.decide([{"role": "user", "content":
        "Open Notepad now. Use computer.launch once with executable Notepad."}], catalog)
    require(decision.get("type") == "tool_call" and decision.get("tool") == "computer.launch"
            and decision.get("arguments") == {"executable": "Notepad"}, "Unexpected launch proposal")
    answer = provider.decide([{"role": "user", "content": "Reply with only one English color name."}],
                             {"tools": []})
    word = (answer.get("content") or "").strip()
    require(answer.get("type") == "message" and re.fullmatch("[A-Za-z]{3,20}", word),
            "Expected a single word for this disposable document")
    return decision["arguments"]["executable"], "Chimera " + word


def editor(manager, sid, hwnd):
    observation = manager.observe(sid, hwnd=hwnd, depth=5, limit=150)
    fields = [e for e in observation.elements if e.get("control_type") in {"Edit", "Document"}]
    require(observation.backend == "uia" and len(fields) == 1,
            f"Expected one UIA editor, got {len(fields)} using {observation.backend}: {observation.limitation}")
    return fields[0]["reference_id"]


def run(root):
    manager = ComputerSessionManager(root)
    app, text = propose(local_model("qwen2.5:0.5b", root / "usage.json"))
    print("Qwen proposed Notepad and generated the text", flush=True)
    backend = manager.backend
    require(backend.launch(app)["status"] == "awaiting_approval", "Launch approval missing")
    try:
        result = backend.launch(app, approved=True)
        require(result["status"] == "completed", result.get("reason", "Launch failed"))
        pid = result["pid"]
        require(pid == result["spawned_pid"] and pid in backend._processes,
                "Refusing to edit a pre-existing Notepad process")
        identity = manager.create(pid, result["executable"], owner_session_id="live-test",
                                  authorized_windows=result["windows"])
        hwnd, = identity.authorized_hwnds
        sid = identity.session_id
        print("Confirmed a fresh Notepad window", flush=True)
        ref = editor(manager, sid, hwnd)
        args = (sid, ref, "set_value")
        require(manager.act_reference(*args, value=text)["status"] == "awaiting_approval",
                "Input approval missing")
        written = manager.act_reference(*args, value=text, approved=True)
        require(written.get("verified"), written.get("reason", "Write not verified"))
        fresh = editor(manager, sid, hwnd)
        read = manager.act_reference(sid, fresh, "read_text")
        require(read.get("verified") and read.get("value", "").rstrip("\r\n") == text,
                f"Read-back mismatch using {read.get('source')}")
        print("PASS: UIA write, re-observation and exact text read-back", read["source"])
    finally:
        for process in backend._processes.values():
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=10)


if __name__ == "__main__":
    require(os.name == "nt" and os.getenv("RUNNER_ENVIRONMENT") == "github-hosted",
            "This acceptance test needs an isolated GitHub-hosted Windows runner")
    with tempfile.TemporaryDirectory() as folder:
        run(Path(folder))
