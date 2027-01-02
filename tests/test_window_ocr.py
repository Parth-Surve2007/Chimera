import io
import os
from types import SimpleNamespace

import pytest
from PIL import Image

from chimera.agent_runtime import AgentRuntime
from chimera.computer_runtime import ComputerSessionManager
from chimera.window_ocr import _matches, read_frame


def row(word, x, confidence=95, line=1):
    return f"5\t1\t1\t1\t{line}\t1\t{x}\t10\t30\t18\t{confidence}\t{word}"


def test_exact_phrases_and_duplicates():
    rows = [row("Save", 5), row("As", 42), row("Save", 100), row("As", 138)]
    result = _matches("\n".join(rows), (200, 50), "SAVE as")
    assert result["ambiguous"]
    assert [hit["x"] for hit in result["matches"]] == [38, 134]
    assert result["matches"][0]["bounds"] == [5, 10, 72, 28]
    assert not result["verified"]


@pytest.mark.parametrize("tail", [
    row("As", 42, 45), row("As", 42, line=2), row("As", 180), row("As", 120),
    row("As", 42, float("nan")), row("Aside", 42),
])
def test_do_not_join_weak_unrelated_or_invalid_text(tail):
    assert not _matches(row("Save", 5) + "\n" + tail, (200, 50), "Save As")["matches"]


def test_bounded_word_list():
    result = _matches("\n".join(row("Search", i) for i in range(30)), (200, 50), "*")
    assert result["truncated"] and len(result["matches"]) == 24


@pytest.mark.parametrize("args", [{"ocr_query": ""}, {"ocr_query": "x" * 97},
                                   {"ocr_query": "*", "question": "Explain"}])
def test_invalid_before_approval(args):
    with pytest.raises(ValueError):
        AgentRuntime._validate_arguments("computer.cua_capture_window",
                                         dict(session_id="app", window_id=9, **args))


def test_missing_engine_does_not_use_other_provider(monkeypatch):
    monkeypatch.setenv("CHIMERA_TESSERACT", "relative.exe")
    assert read_frame(Image.new("RGB", (32, 32)), "*")["status"] == "unavailable"


def manager_for(monkeypatch, image, valid=True):
    manager = ComputerSessionManager()
    identity = SimpleNamespace(pid=31, executable="example.exe")
    monkeypatch.setattr(manager, "_cua_authorized_identity", lambda app, owner: identity)
    monkeypatch.setattr(manager, "_validate_cua_window_identity", lambda identity, window: None)

    def snapshot(owner, pid, window, ref):
        assert (owner, pid, window, ref) == ("owner", 31, 9, "fresh")
        return image, None

    manager.cua = SimpleNamespace(
        inspect_window=lambda *a, **k: dict(status="completed", snapshot_ref="fresh",
            screenshot_available=True, screenshot_frame_valid=valid,
            screenshot_width=1920, screenshot_height=1080),
        snapshot_image=snapshot)
    return manager


@pytest.mark.parametrize("approved,valid,size", [
    (False, True, (1920, 1080)), (True, False, (1920, 1080)), (True, True, (960, 540)),
])
def test_require_approved_original_frame(monkeypatch, approved, valid, size):
    manager = manager_for(monkeypatch, Image.new("RGB", size), valid)
    monkeypatch.setattr("chimera.window_ocr.read_frame", lambda *a: pytest.fail("unexpected OCR"))
    result = manager.cua_inspect_window("app", "owner", 9, include_screenshot=approved, ocr_query="*")
    assert result["status"] == "blocked"


@pytest.mark.skipif(os.getenv("CHIMERA_TEST_OCR") != "1", reason="requires Chromium and Tesseract")
def test_real_browser_pixels_and_state_change(monkeypatch, tmp_path):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("CHIMERA_CHROMIUM"))
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        page.set_content("""<style>button{position:absolute; font:32px Arial; padding:20px;
            background:white; color:black; border:0}</style>
            <button style="top:100px; left:200px">Details</button>
            <button style="top:400px; left:200px">Details</button>
            <button style="top:630px; left:1650px" onclick="this.textContent='Finished'">Run Check</button>""")

        def capture(query):
            frame = Image.open(io.BytesIO(page.screenshot()))
            manager = manager_for(monkeypatch, frame)
            result = manager.cua_inspect_window("app", "owner", 9, include_screenshot=True,
                                                screenshot_path=tmp_path / "private.jpg", ocr_query=query)
            assert result["status"] == "completed", result
            assert result["snapshot_ref"] == "fresh" and "vision_image_path" not in result
            assert not (tmp_path / "private.jpg").exists()
            return result["ocr"]

        assert capture("Details")["ambiguous"]
        hit, = capture("Run Check")["matches"]
        assert hit["x"] > 1600
        page.mouse.click(hit["x"], hit["y"])
        assert capture("Finished")["matches"]
        assert not capture("Run Check")["matches"]
        browser.close()


def test_stale_ocr_coordinates_hidden_from_ollama():
    from chimera.providers.adapters.ollama_adapter import OllamaAdapter
    from chimera.providers.schemas import NormalizedMessage, ToolResult

    frame = {"status": "completed", "snapshot_ref": "old-ref", "ocr": {"matches": [{"x": 123}]}}
    tool = ToolResult(tool_call_id="capture", name="computer.cua_capture_window", result=frame)
    message = NormalizedMessage(role="tool", content="", tool_result=tool)
    fresh, = OllamaAdapter._format_messages((message,))
    assert "old-ref" in fresh["content"] and "images" not in fresh
    stale, _ = OllamaAdapter._format_messages((message, NormalizedMessage(role="user", content="Next")))
    assert "old-ref" not in stale["content"] and "123" not in stale["content"]


def test_agent_waits_for_approval_and_returns_text(monkeypatch, tmp_path):
    from chimera.agent_runtime import AgentSessionStore
    from chimera.computer_runtime import ApplicationIdentity

    calls = []

    class Reader:
        def decide(self, messages, catalog, session=None):
            if calls:
                assert "Run Check" in str(messages) and "fresh" in str(messages)
                return {"type": "message", "content": "Found Run Check"}
            assert "computer.cua_capture_window" in {tool["id"] for tool in catalog["tools"]}
            return {"type": "tool_call", "tool": "computer.cua_capture_window",
                    "arguments": {"session_id": "app", "window_id": 9, "ocr_query": "*"}}

    def read(image, query):
        calls.append(query)
        return {"status": "completed", "matches": [{"text": "Run Check"}], "verified": False}

    monkeypatch.setattr("chimera.window_ocr.read_frame", read)
    runtime = AgentRuntime(AgentSessionStore(tmp_path / "session.db"), Reader())
    sid = runtime.create_session(tmp_path, mode="build")
    manager = manager_for(monkeypatch, Image.new("RGB", (1920, 1080)))
    manager.sessions["app"] = ApplicationIdentity(31, "example.exe", 1.0, sid, "app")
    monkeypatch.setattr(manager, "_identity_is_current", lambda identity: True)
    manager.cua.snapshot_image = lambda owner, *args: (Image.new("RGB", (1920, 1080)), None)
    runtime.computer = manager
    pending = runtime.send(sid, "Read the visible labels")
    assert pending["status"] == "awaiting_approval" and not calls, pending
    result = runtime.approve_pending(sid, True)
    assert calls == ["*"]
    assert result["status"] == "completed", result


def test_small_context_exposes_capture_and_optional_ocr():
    from chimera.capability_routing import route_tool_catalog
    from chimera.providers.ollama_discovery import focus
    from chimera.providers.tool_schemas import openai_tool
    from chimera.tools import tool_catalog

    eligible = {"tools": [dict(id=key if "." in key else "workspace." + key, **spec)
                          for key, spec in tool_catalog()["operations"].items()]}
    for prompt in ("Read the visible labels", "Find Export using OCR"):
        catalog = focus(route_tool_catalog(eligible, prompt), eligible, prompt, 2048, [])
        capture = next(t for t in catalog["tools"] if t["id"] == "computer.cua_capture_window")
        schema = openai_tool(capture)["function"]["parameters"]
        assert set(schema["required"]) == {"session_id", "window_id"}
        assert "ocr_query" in schema["properties"]
