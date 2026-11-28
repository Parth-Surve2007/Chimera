"""Explicit downloader and local-server manager for Ollama models.

The application never installs Ollama or downloads model weights at startup.
Downloads happen only after the operator presses the Model Hub download action.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from threading import Lock
from typing import Any


DEFAULT_MODEL = "gemma4:31b"
DEFAULT_BASE_URL = "http://127.0.0.1:11434"
_SERVER_LOCK = Lock()
_SERVER_PROCESS: subprocess.Popen | None = None


def _hidden_process_kwargs() -> dict[str, Any]:
    if os.name != "nt":
        return {}
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = 0
    return {
        "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
        "startupinfo": startup,
    }


class OllamaModelManager:
    """Manage an already-installed Ollama runtime without hosted requests."""

    def __init__(self, base_url: str = DEFAULT_BASE_URL):
        self.base_url = base_url.rstrip("/")
        if self.base_url != DEFAULT_BASE_URL:
            raise ValueError("OllamaModelManager is restricted to the default loopback endpoint.")

    @staticmethod
    def executable() -> str | None:
        found = shutil.which("ollama")
        if found:
            return found
        if os.name == "nt":
            candidates = [
                Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Programs" / "Ollama" / "ollama.exe",
                Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Ollama" / "ollama.exe",
            ]
            for candidate in candidates:
                if candidate.is_file():
                    return str(candidate.resolve())
        return None

    def server_ready(self) -> bool:
        request = urllib.request.Request(self.base_url + "/api/tags", method="GET")
        try:
            with urllib.request.urlopen(request, timeout=1.5) as response:
                payload = json.loads(response.read().decode("utf-8"))
            return isinstance(payload, dict) and isinstance(payload.get("models"), list)
        except (OSError, urllib.error.URLError, json.JSONDecodeError):
            return False

    def ensure_server(self, startup_timeout: float = 20.0) -> None:
        global _SERVER_PROCESS
        if self.server_ready():
            return
        executable = self.executable()
        if not executable:
            raise RuntimeError(
                "Ollama is not installed. Install the Ollama desktop runtime, then retry the model download."
            )
        with _SERVER_LOCK:
            if self.server_ready():
                return
            if _SERVER_PROCESS is None or _SERVER_PROCESS.poll() is not None:
                try:
                    _SERVER_PROCESS = subprocess.Popen(
                        [executable, "serve"],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        shell=False,
                        close_fds=True,
                        **_hidden_process_kwargs(),
                    )
                except OSError as exc:
                    raise RuntimeError(f"Could not start the local Ollama server: {exc}") from exc

        deadline = time.monotonic() + startup_timeout
        while time.monotonic() < deadline:
            if self.server_ready():
                return
            if _SERVER_PROCESS is not None and _SERVER_PROCESS.poll() is not None:
                raise RuntimeError("Ollama server exited before becoming ready.")
            time.sleep(0.25)
        raise RuntimeError("Ollama server did not become ready on 127.0.0.1:11434.")

    def installed_models(self) -> list[str]:
        self.ensure_server()
        request = urllib.request.Request(self.base_url + "/api/tags", method="GET")
        try:
            with urllib.request.urlopen(request, timeout=5.0) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except (OSError, urllib.error.URLError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"Could not query local Ollama models: {exc}") from exc
        return [
            item["name"]
            for item in payload.get("models", [])
            if isinstance(item, dict) and isinstance(item.get("name"), str)
        ]

    def model_installed(self, model: str = DEFAULT_MODEL) -> bool:
        return any(
            item == model or item.startswith(model + ":")
            for item in self.installed_models()
        )

    def pull_model(self, model: str = DEFAULT_MODEL) -> str:
        """Download the named public model through the local Ollama CLI."""
        if model != DEFAULT_MODEL:
            raise ValueError("Only the reviewed default model can be pulled by this UI action.")
        self.ensure_server()
        executable = self.executable()
        if not executable:
            raise RuntimeError("Ollama CLI was not found after the local server became ready.")
        try:
            result = subprocess.run(
                [executable, "pull", model],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=3600,
                shell=False,
                **_hidden_process_kwargs(),
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("Gemma 4 31B download timed out. Check the connection and retry.") from exc
        except OSError as exc:
            raise RuntimeError(f"Could not run 'ollama pull': {exc}") from exc
        output = (result.stdout or "").strip()
        if result.returncode != 0:
            detail = output[-1200:] if output else "No CLI details were returned."
            raise RuntimeError(f"Ollama could not download {model}: {detail}")
        if not self.model_installed(model):
            raise RuntimeError(
                f"Ollama reported a successful pull, but {model} is not present in its local model list."
            )
        return output[-1200:] or f"Downloaded {model}."
