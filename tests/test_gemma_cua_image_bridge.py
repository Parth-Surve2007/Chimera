from pathlib import Path
from types import SimpleNamespace

from chimera.computer_runtime import ComputerSessionManager


class FakeScreenshotImage:
    def __init__(self):
        self.thumbnail_size = None
        self.saved_to = None

    def thumbnail(self, size):
        self.thumbnail_size = size

    def save(self, path, format, quality, optimize):
        self.saved_to = Path(path)
        assert format == "JPEG"
        assert quality == 88
        assert optimize is True
        self.saved_to.write_bytes(bytes((255, 216, 255, 217)))


class FakeCuaBackend:
    def __init__(self, image):
        self.image = image
        self.snapshot_calls = []

    def inspect_window(self, owner_session_id, pid, window_id, include_screenshot=False):
        assert include_screenshot is True
        return {
            "status": "completed",
            "snapshot_ref": "fresh-ref",
            "screenshot_available": True,
            "screenshot_width": 1920,
            "screenshot_height": 1080,
        }

    def snapshot_image(self, owner_session_id, pid, window_id, snapshot_ref):
        self.snapshot_calls.append((owner_session_id, pid, window_id, snapshot_ref))
        return self.image, None


def test_cua_capture_exports_exact_approved_snapshot_for_gemma(tmp_path, monkeypatch):
    manager = ComputerSessionManager()
    image = FakeScreenshotImage()
    backend = FakeCuaBackend(image)
    manager.cua = backend
    identity = SimpleNamespace(pid=4321, executable="C:/Apps/TestApp.exe")
    monkeypatch.setattr(manager, "_cua_authorized_identity", lambda app_id, owner_id: identity)
    monkeypatch.setattr(manager, "_validate_cua_window_identity", lambda identity, window_id: None)
    destination = tmp_path / "private-artifacts" / "fresh-window.jpg"

    result = manager.cua_inspect_window(
        "app-session",
        "owner-session",
        88,
        include_screenshot=True,
        screenshot_path=destination,
    )

    assert result["status"] == "completed"
    assert result["vision_image_path"] == str(destination.resolve())
    assert destination.read_bytes().startswith(bytes((255, 216, 255)))
    assert image.thumbnail_size == (1600, 1600)
    assert backend.snapshot_calls == [("owner-session", 4321, 88, "fresh-ref")]


def test_cua_capture_does_not_export_pixels_without_explicit_screenshot_approval(tmp_path, monkeypatch):
    manager = ComputerSessionManager()
    image = FakeScreenshotImage()
    backend = FakeCuaBackend(image)
    manager.cua = backend
    identity = SimpleNamespace(pid=4321, executable="C:/Apps/TestApp.exe")
    monkeypatch.setattr(manager, "_cua_authorized_identity", lambda app_id, owner_id: identity)
    monkeypatch.setattr(manager, "_validate_cua_window_identity", lambda identity, window_id: None)
    destination = tmp_path / "private-artifacts" / "not-approved.jpg"

    result = manager.cua_inspect_window(
        "app-session",
        "owner-session",
        88,
        include_screenshot=False,
        screenshot_path=destination,
    )

    assert result["status"] == "completed"
    assert "vision_image_path" not in result
    assert backend.snapshot_calls == []
    assert not destination.exists()
