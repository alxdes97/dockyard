"""Render Dockyard's UI to PNG files with sample data (nothing is shown on screen).

Run:  .venv\\Scripts\\python tests\\render_ui.py [prefix]
Output: .testdata\\shots\\<prefix>-*.png
"""

from __future__ import annotations

import os
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
HOME = ROOT / ".testdata" / "render-home"
shutil.rmtree(HOME, ignore_errors=True)
os.environ["DOCKYARD_HOME"] = str(HOME)
OUT = ROOT / ".testdata" / "shots"
OUT.mkdir(parents=True, exist_ok=True)

from core import win32_utils as w  # noqa: E402

w.enable_per_monitor_dpi_awareness()

from PySide6.QtCore import QEvent, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from core.workspace import ConfigStore, SavedApp  # noqa: E402
from ui import icons, window_picker  # noqa: E402
from ui.main_window import MainWindow  # noqa: E402
from ui.settings_dialog import SettingsDialog  # noqa: E402
from ui.theme import apply_dark_theme  # noqa: E402

SAMPLE_APPS = [
    ("chrome", r"C:\Program Files\Google\Chrome\Application\chrome.exe", "chrome.exe", "Google Chrome"),
    ("code", os.path.expandvars(r"%LOCALAPPDATA%\Programs\Microsoft VS Code\Code.exe"), "Code.exe", "Visual Studio Code"),
    ("ferdium", r"C:\Program Files\Ferdium\Ferdium.exe", "Ferdium.exe", "Ferdium"),
    ("explorer", r"C:\Windows\explorer.exe", "explorer.exe", "File Explorer"),
    ("notepad", r"C:\Windows\System32\notepad.exe", "notepad.exe", "Notepad"),
]


def pump(ms: int = 200) -> None:
    end = time.time() + ms / 1000
    while time.time() < end:
        QApplication.processEvents()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        time.sleep(0.01)


def shot(widget: QWidget, name: str, prefix: str) -> None:
    pump(300)
    path = OUT / f"{prefix}-{name}.png"
    widget.grab().save(str(path))
    print(path)


def show_offscreen(widget: QWidget) -> None:
    widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    widget.show()


def main() -> int:
    prefix = sys.argv[1] if len(sys.argv) > 1 else "ui"
    app = QApplication(sys.argv)
    apply_dark_theme(app)

    config = ConfigStore()
    config.load()
    config.settings.reattach_on_startup = "never"
    main_ws = config.workspaces[0]
    work = config.add_workspace("Work")
    config.add_workspace("Personal")
    for app_id, exe, proc, title in SAMPLE_APPS:
        if os.path.exists(exe):
            main_ws.apps.append(SavedApp(id=app_id, exe_path=exe, process_name=proc, last_title=title))
    config.save()

    window = MainWindow(config)
    attached = {"chrome", "code", "ferdium", "explorer"}
    window.manager.is_attached = lambda app_id: app_id in attached  # type: ignore[method-assign]
    window.resize(1100, 680)
    show_offscreen(window)
    pump(1500)  # icon workers and the delayed startup finish first
    for app_id, exe, *_ in SAMPLE_APPS:
        if os.path.exists(exe):
            window._set_icon(app_id, icons.load_window_icon(0, exe))
    window._rebuild()
    window.sidebar.set_active("code")
    shot(window, "main", prefix)

    window.manager._active = None
    window._update_message()
    window.sidebar.set_active(None)
    shot(window, "pick", prefix)

    window._switch_workspace(work.id)
    shot(window, "empty", prefix)

    fake = [
        (w.WindowInfo(hwnd=0, title=title, class_name="", pid=1000 + i, process_name=proc, exe_path=exe),
         icons.load_window_icon(0, exe))
        for i, (_, exe, proc, title) in enumerate(SAMPLE_APPS) if os.path.exists(exe)
    ]
    window_picker.enumerate_windows = lambda *_a, **_k: fake
    picker = window_picker.WindowPicker(window, set())
    show_offscreen(picker)
    pump(500)
    picker._list.setCurrentRow(1)
    shot(picker, "picker", prefix)
    picker.reject()

    settings = SettingsDialog(config.settings, window)
    show_offscreen(settings)
    shot(settings, "settings", prefix)
    settings.reject()

    window._closing = True
    window.manager.shutdown()
    window.close()
    _ = app
    return 0


if __name__ == "__main__":
    sys.exit(main())
