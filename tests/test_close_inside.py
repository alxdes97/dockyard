"""Closing a managed window from inside Dockyard.

Probe windows imitate the three ways apps react to their close button: destroy the
window, minimize it (Ferdium), or hide it (tray apps). The cursor position is faked
so the test never moves the real mouse.

Run:  .venv\\Scripts\\python tests\\test_close_inside.py
"""

from __future__ import annotations

import atexit
import subprocess
import sys

from test_step2_manager import PROBE, RESULTS, Host, check, pump

from core import app_paths
from core import win32_utils as w
from core.window_manager import WindowManager
from PySide6.QtWidgets import QApplication


def start_probe(title: str, on_close: str) -> tuple[subprocess.Popen, int]:
    proc = subprocess.Popen(
        [sys.executable, str(PROBE), title, "#8e44ad", on_close],
        stdout=subprocess.PIPE, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True,
    )
    hwnd = int(proc.stdout.readline().strip())
    pump(300)
    return proc, hwnd


def main() -> int:
    app_paths.setup_logging(filename="test_close_inside.log")
    app = QApplication(sys.argv)
    host = Host()
    host.setGeometry(150, 150, 1000, 650)
    host.show()
    pump(400)
    manager = WindowManager(host)
    host.manager = manager
    atexit.register(manager.restore_all, False)
    closed: list[str] = []
    background: list[str] = []
    minimize_requests: list[bool] = []
    manager.window_closed.connect(closed.append)
    manager.window_closed_to_background.connect(background.append)
    manager.host_minimize_requested.connect(lambda: minimize_requests.append(True))

    left, top, right, bottom = host.content_rect()
    close_button = (right - 15, top + 12)
    middle = ((left + right) // 2, (top + bottom) // 2)
    cursor = {"pos": middle}
    w.get_cursor_pos = lambda: cursor["pos"]
    procs: list[subprocess.Popen] = []

    def manage(app_id: str, on_close: str) -> int:
        proc, hwnd = start_probe(f"Close probe ({on_close})", on_close)
        procs.append(proc)
        manager.attach(app_id, w.describe_window(hwnd))
        manager.activate(app_id, focus=False)
        pump(400)
        return hwnd

    print("\n[1] Close button, app minimizes itself on close (Ferdium)")
    hwnd = manage("min", "minimize")
    cursor["pos"] = close_button
    w.post_close(hwnd)
    pump(800)
    check("closed-to-background signal", background == ["min"], str(background))
    check("Dockyard itself was not minimized", not minimize_requests and not host.isMinimized())
    check("window released", not manager.is_attached("min") and manager.active_id is None)
    check("window stays minimized", w.is_minimized(hwnd) and w.is_visible(hwnd))
    check("back on the taskbar with its frame", w.is_taskbar_window(hwnd) and bool(w.get_style(hwnd) & w.WS_CAPTION))
    check("owner cleared", w.get_owner(hwnd) == 0)
    w.show_window(hwnd, w.SW_RESTORE)
    pump(200)
    check("restores to a normal window", not w.is_minimized(hwnd) and w.is_visible(hwnd), f"{w.get_window_rect(hwnd)}")

    print("\n[2] Close button, app hides itself on close (tray apps)")
    background.clear()
    hwnd = manage("hide", "hide")
    cursor["pos"] = close_button
    w.post_close(hwnd)
    pump(800)
    check("closed-to-background signal", background == ["hide"], str(background))
    check("window released and stays hidden", not manager.is_attached("hide") and not w.is_visible(hwnd))
    check("original styles back", bool(w.get_style(hwnd) & w.WS_CAPTION)
          and not w.get_exstyle(hwnd) & w.WS_EX_TOOLWINDOW and w.get_owner(hwnd) == 0)

    print("\n[3] Minimize (cursor not on the close button) still minimizes Dockyard")
    background.clear()
    hwnd = manage("keep", "minimize")
    cursor["pos"] = middle
    w.show_window(hwnd, w.SW_MINIMIZE)
    pump(600)
    check("host minimize requested", minimize_requests == [True], str(minimize_requests))
    check("window still managed", manager.is_attached("keep") and not background)
    manager.release("keep")

    print("\n[4] Close button, app destroys its window")
    hwnd = manage("gone", "close")
    cursor["pos"] = close_button
    w.post_close(hwnd)
    pump(800)
    check("window_closed signal", closed == ["gone"], str(closed))
    check("no closed-to-background signal", not background, str(background))

    for proc in procs:
        proc.kill()
    host.close()
    passed = sum(ok for _, ok in RESULTS)
    print(f"\n{passed}/{len(RESULTS)} checks passed")
    _ = app
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
