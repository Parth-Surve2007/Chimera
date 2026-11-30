"""Headless startup smoke for the real Chimera Flet workbench.

This constructs the production MainWindow through Flet's normal desktop runner.
It uses a temporary data directory and does not configure, start, or download a
model. CI owns the virtual display and terminates the process after readiness.
"""
import os
from pathlib import Path

from chimera.registry import Registry
from chimera.ui import MainWindow, ft


def main() -> None:
    if ft is None:
        raise RuntimeError("Flet is required for the live desktop smoke")

    configured = os.environ.get("CHIMERA_DATA_DIR")
    data_dir = Path(configured).expanduser() if configured else Path(".chimera-ui-smoke")
    data_dir.mkdir(parents=True, exist_ok=True)
    registry = Registry(data_dir)

    def start(page) -> None:
        # Flet's Linux desktop client initially negotiates a 1280x720
        # surface. Keep the smoke window at that supported size so the test
        # validates a presented first frame, not just Python-side construction.
        MainWindow(page, registry)
        page.window.width = 1280
        page.window.height = 720
        page.update()
        print("CHIMERA_GUI_READY", flush=True)

    ft.run(start)


if __name__ == "__main__":
    main()
