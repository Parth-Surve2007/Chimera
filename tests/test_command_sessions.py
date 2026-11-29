import sys
import time

from chimera.command_sessions import CommandSessionManager


def _command_for(script):
    return f'"{sys.executable}" -u "{script}"'


def _collect_until(manager, command_session_id, owner, expected, timeout=10):
    deadline = time.monotonic() + timeout
    cursor = 0
    collected = []
    latest = None
    while time.monotonic() < deadline:
        latest = manager.status(
            command_session_id,
            owner_session_id=owner,
            after_sequence=cursor,
            wait_seconds=1,
        )
        assert latest["status"] == "completed"
        collected.extend(latest["output"])
        cursor = latest["next_sequence"]
        text = "".join(item["text"] for item in collected)
        if expected in text:
            return latest, text
        if latest["process_status"] not in {"running", "draining"}:
            # Give the output reader one final chance to drain the closed pipe.
            latest = manager.status(
                command_session_id,
                owner_session_id=owner,
                after_sequence=cursor,
                wait_seconds=1,
            )
            collected.extend(latest["output"])
            text = "".join(item["text"] for item in collected)
            if expected in text:
                return latest, text
            if latest["process_status"] not in {"running", "draining"}:
                break
    raise AssertionError(f"expected terminal output {expected!r}; got {collected!r}")


def test_interactive_command_session_supports_stdout_stdin_and_completion(tmp_path):
    script = tmp_path / "interactive.py"
    script.write_text(
        "import sys\n"
        "print('ready-for-input', flush=True)\n"
        "line = sys.stdin.readline()\n"
        "print('received:' + line.strip(), flush=True)\n",
        encoding="utf-8",
    )
    manager = CommandSessionManager()
    try:
        preflight = manager.start(
            _command_for(script), tmp_path, 30,
            owner_session_id="conversation-a", approved=False,
        )
        assert preflight["status"] == "awaiting_approval"
        assert preflight["elevation"] == "none"

        started = manager.start(
            _command_for(script), tmp_path, 30,
            owner_session_id="conversation-a", approved=True,
        )
        assert started["status"] == "completed"
        assert started["process_status"] == "running"
        command_session_id = started["command_session_id"]

        _ready, ready_text = _collect_until(
            manager, command_session_id, "conversation-a", "ready-for-input"
        )
        assert "ready-for-input" in ready_text

        input_preflight = manager.write_stdin(
            command_session_id, "confirm",
            owner_session_id="conversation-a", send_newline=True, approved=False,
        )
        assert input_preflight["status"] == "awaiting_approval"
        sent = manager.write_stdin(
            command_session_id, "confirm",
            owner_session_id="conversation-a", send_newline=True, approved=True,
        )
        assert sent["status"] == "completed"
        completed, output = _collect_until(
            manager, command_session_id, "conversation-a", "received:confirm"
        )
        assert "received:confirm" in output
        deadline = time.monotonic() + 5
        while completed["process_status"] in {"running", "draining"} and time.monotonic() < deadline:
            completed = manager.status(
                command_session_id,
                owner_session_id="conversation-a",
                wait_seconds=1,
            )
        assert completed["process_status"] == "completed"
        assert completed["return_code"] == 0
    finally:
        manager.close_all()


def test_command_sessions_are_isolated_between_conversations(tmp_path):
    script = tmp_path / "wait.py"
    script.write_text("import time\nprint('private-output', flush=True)\ntime.sleep(20)\n", encoding="utf-8")
    manager = CommandSessionManager()
    try:
        started = manager.start(
            _command_for(script), tmp_path, 60,
            owner_session_id="owner-a", approved=True,
        )
        command_session_id = started["command_session_id"]

        denied = manager.status(
            command_session_id, owner_session_id="owner-b"
        )
        assert denied["status"] == "failed"
        assert "unauthorized" in denied["reason"]

        stop_denied = manager.stop(
            command_session_id, owner_session_id="owner-b", approved=True
        )
        assert stop_denied["status"] == "failed"

        pending = manager.stop(
            command_session_id, owner_session_id="owner-a", approved=False
        )
        assert pending["status"] == "awaiting_approval"
        stopped = manager.stop(
            command_session_id, owner_session_id="owner-a",
            grace_seconds=1, approved=True,
        )
        assert stopped["status"] == "completed"
        assert stopped["process_status"] == "stopped"
    finally:
        manager.close_all()


def test_command_session_output_is_continuously_drained_and_bounded(tmp_path):
    script = tmp_path / "large_output.py"
    script.write_text(
        "import sys\n"
        "sys.stdout.write('x' * 200000)\n"
        "sys.stdout.flush()\n",
        encoding="utf-8",
    )
    manager = CommandSessionManager()
    try:
        started = manager.start(
            _command_for(script), tmp_path, 30,
            owner_session_id="conversation-a", approved=True,
        )
        command_session_id = started["command_session_id"]
        deadline = time.monotonic() + 10
        latest = None
        while time.monotonic() < deadline:
            latest = manager.status(
                command_session_id,
                owner_session_id="conversation-a",
                wait_seconds=1,
            )
            if latest["process_status"] != "running" and latest["next_sequence"] > 0:
                # Reader threads may finish just after the process watcher.
                time.sleep(0.1)
                latest = manager.status(
                    command_session_id,
                    owner_session_id="conversation-a",
                )
                if latest["output_truncated"]:
                    break
        assert latest is not None
        assert latest["status"] == "completed"
        assert len("".join(item["text"] for item in latest["output"])) <= 24000
        assert latest["output_truncated"] is True
    finally:
        manager.close_all()


def test_command_session_runtime_timeout_stops_the_process(tmp_path):
    script = tmp_path / "timeout.py"
    script.write_text("import time\nprint('started', flush=True)\ntime.sleep(20)\n", encoding="utf-8")
    manager = CommandSessionManager()
    try:
        started = manager.start(
            _command_for(script), tmp_path, 1,
            owner_session_id="conversation-a", approved=True,
        )
        command_session_id = started["command_session_id"]
        deadline = time.monotonic() + 8
        latest = None
        while time.monotonic() < deadline:
            latest = manager.status(
                command_session_id,
                owner_session_id="conversation-a",
                wait_seconds=1,
            )
            if latest["process_status"] == "timed_out":
                break
        assert latest is not None
        assert latest["process_status"] == "timed_out"
        assert latest["termination_reason"] == "timeout"
    finally:
        manager.close_all()


def test_command_status_pages_output_without_skipping_unread_chunks(tmp_path):
    script = tmp_path / "paged_output.py"
    script.write_text(
        "import sys\n"
        "sys.stdout.write('x' * 40000)\n"
        "sys.stdout.flush()\n",
        encoding="utf-8",
    )
    manager = CommandSessionManager()
    try:
        started = manager.start(
            _command_for(script), tmp_path, 30,
            owner_session_id="conversation-a", approved=True,
        )
        command_session_id = started["command_session_id"]
        deadline = time.monotonic() + 10
        latest = None
        while time.monotonic() < deadline:
            latest = manager.status(
                command_session_id,
                owner_session_id="conversation-a",
                wait_seconds=1,
            )
            if latest["process_status"] == "completed":
                break
        assert latest is not None
        assert latest["process_status"] == "completed"

        first = manager.status(
            command_session_id,
            owner_session_id="conversation-a",
            after_sequence=0,
        )
        first_text = "".join(item["text"] for item in first["output"])
        assert 0 < len(first_text) <= 24000
        assert first["more_output_available"] is True
        assert first["output_truncated"] is False

        second = manager.status(
            command_session_id,
            owner_session_id="conversation-a",
            after_sequence=first["next_sequence"],
        )
        second_text = "".join(item["text"] for item in second["output"])
        assert first["next_sequence"] < second["next_sequence"]
        assert first_text + second_text == "x" * 40000
        assert second["more_output_available"] is False
        assert second["output_truncated"] is False
    finally:
        manager.close_all()


def test_terminal_reader_preserves_utf8_split_across_pipe_chunks():
    from collections import deque
    from types import SimpleNamespace
    import threading

    class ChunkPipe:
        def __init__(self):
            self.chunks = deque([b"hello \xf0\x9f", b"\x98\x80", b""])

        def read(self, _size):
            return self.chunks.popleft()

        def close(self):
            return None

    record = SimpleNamespace(
        lock=threading.RLock(),
        output=deque(),
        output_chars=0,
        output_sequence=0,
        output_dropped_through=0,
        output_event=threading.Event(),
        active_readers=1,
        process_exited=True,
        process_tree_exited=True,
        finished_at=None,
    )
    manager = CommandSessionManager()
    manager._drain(record, "stdout", ChunkPipe())

    assert "".join(item["text"] for item in record.output) == "hello 😀"
    assert record.active_readers == 0
    assert record.finished_at is not None


def test_command_status_waits_for_pipe_drain_after_process_exit():
    from collections import deque
    from types import SimpleNamespace
    import threading

    class WaitProbe:
        def __init__(self):
            self.wait_seconds = None

        def wait(self, seconds):
            self.wait_seconds = seconds
            return False

        def clear(self):
            return None

    manager = CommandSessionManager()
    probe = WaitProbe()
    record = SimpleNamespace(
        command_session_id="session-draining",
        owner_session_id="conversation-a",
        command="example",
        cwd=".",
        process=SimpleNamespace(poll=lambda: 0),
        started_at=time.monotonic(),
        output=deque(),
        output_sequence=0,
        output_dropped_through=0,
        output_chars=0,
        output_event=probe,
        lock=threading.RLock(),
        active_readers=1,
        observed_processes={},
        process_tree_exited=False,
        timed_out=False,
        termination_reason=None,
    )
    manager._sessions[record.command_session_id] = record

    result = manager.status(
        record.command_session_id,
        owner_session_id="conversation-a",
        wait_seconds=3,
    )

    assert probe.wait_seconds == 3
    assert result["process_status"] == "draining"
    assert result["streams_drained"] is False


def test_command_session_tracks_background_child_after_shell_exits_and_can_stop_it(tmp_path):
    import base64
    import os
    import shlex
    import subprocess
    import sys
    import time

    import psutil

    child_code = "import time; time.sleep(30)"
    encoded_child = base64.b64encode(child_code.encode("utf-8")).decode("ascii")
    parent_code = (
        "import base64,subprocess,sys,time; "
        f"child=subprocess.Popen([sys.executable,'-c',base64.b64decode('{encoded_child}').decode()]); "
        "print(child.pid,flush=True); time.sleep(0.5)"
    )
    parts = [sys.executable, "-u", "-c", parent_code]
    command = subprocess.list2cmdline(parts) if os.name == "nt" else shlex.join(parts)

    manager = CommandSessionManager()
    try:
        started = manager.start(
            command, tmp_path, 20,
            owner_session_id="conversation-a", approved=True,
        )
        command_session_id = started["command_session_id"]
        cursor = 0
        output = []
        child_pid = None
        latest = None
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            latest = manager.status(
                command_session_id,
                owner_session_id="conversation-a",
                after_sequence=cursor,
                wait_seconds=1,
            )
            assert latest["status"] == "completed"
            output.extend(latest["output"])
            cursor = latest["next_sequence"]
            text = "".join(item["text"] for item in output)
            if child_pid is None:
                for line in text.splitlines():
                    if line.strip().isdigit():
                        child_pid = int(line.strip())
                        break
            if (
                child_pid is not None
                and latest["root_exited"]
                and latest["live_descendant_processes"] > 0
            ):
                break
        assert latest is not None
        assert child_pid is not None, output
        assert latest["root_exited"] is True
        assert latest["process_status"] == "running"
        assert latest["live_descendant_processes"] >= 1

        pending = manager.stop(
            command_session_id,
            owner_session_id="conversation-a",
            approved=False,
        )
        assert pending["status"] == "awaiting_approval"

        stopped = manager.stop(
            command_session_id,
            owner_session_id="conversation-a",
            grace_seconds=1,
            approved=True,
        )
        assert stopped["status"] == "completed"
        assert stopped["process_status"] == "stopped"
        assert stopped["process_tree_exited"] is True

        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            try:
                child = psutil.Process(child_pid)
                if not child.is_running() or child.status() == psutil.STATUS_ZOMBIE:
                    break
            except psutil.NoSuchProcess:
                break
            time.sleep(0.05)
        else:
            pytest.fail(f"background terminal child {child_pid} survived approved stop")
    finally:
        manager.close_all()
