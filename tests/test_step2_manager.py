"""Step 2 check: WindowManager with a minimal Qt host window.

Covers switching, geometry tracking, z-order, minimize/restore, embed mode,
close detection, crash recovery after a hard kill, and restore on exit.

Run:  .venv\\Scripts\\python tests\\test_step2_manager.py
"""

from __future__ import annotations

import atexit
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DOCKYARD_HOME", str(ROOT / ".testdata"))

from core import app_paths  # noqa: E402
from core import win32_utils as w  # noqa: E402

w.enable_per_monitor_dpi_awareness()

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QFrame, QHBoxLayout, QWidget  # noqa: E402

from core.window_manager import WindowManager  # noqa: E402

SESSION_FILE = ROOT / ".testdata" / "session.json"
PROBE = ROOT / "tests" / "probe_window.py"
RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    """Record and print one check."""
    RESULTS.append((name, ok))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""), flush=True)
    return ok


def pump(ms: int) -> None:
    """Run the Qt event loop for ``ms`` milliseconds."""
    end = time.time() + ms / 1000
    while time.time() < end:
        QApplication.processEvents()
        time.sleep(0.01)


class Host(QWidget):
    """Stand-in for the main window: a sidebar strip and a native content area."""

    def __init__(self) -> None:
        super().__init__()
        self.manager: WindowManager | None = None
        self.setWindowTitle("Dockyard test host")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        bar = QFrame()
        bar.setFixedWidth(64)
        bar.setStyleSheet("background:#20232a")
        self.content = QWidget()
        self.content.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        self.content.setStyleSheet("background:#2b2f37")
        layout.addWidget(bar)
        layout.addWidget(self.content, 1)

    def host_hwnd(self) -> int:
        return int(self.winId())

    def content_hwnd(self) -> int:
        return int(self.content.winId())

    def content_rect(self) -> tuple[int, int, int, int]:
        return w.get_window_rect(self.content_hwnd())

    def host_minimized(self) -> bool:
        return self.isMinimized()

    def moveEvent(self, event) -> None:  # noqa: N802
        if self.manager:
            self.manager.sync_geometry()

    def resizeEvent(self, event) -> None:  # noqa: N802
        if self.manager:
            self.manager.sync_geometry()

    def changeEvent(self, event) -> None:  # noqa: N802
        if self.manager and event.type() == event.Type.ActivationChange and self.isActiveWindow():
            self.manager.on_host_activated()
        if self.manager and event.type() == event.Type.WindowStateChange:
            if self.isMinimized():
                self.manager.on_host_minimized()
            elif event.oldState() & Qt.WindowState.WindowMinimized:
                self.manager.on_host_restored()


def save_session(entries: list[dict]) -> None:
    SESSION_FILE.write_text(json.dumps(entries, indent=2), encoding="utf-8")


def start_probe(title: str, color: str) -> tuple[subprocess.Popen, int]:
    """Start a probe window process and return (process, hwnd)."""
    proc = subprocess.Popen([sys.executable, str(PROBE), title, color], stdout=subprocess.PIPE, text=True)
    hwnd = int(proc.stdout.readline().strip())
    time.sleep(0.3)
    return proc, hwnd


def find_window(predicate, timeout: float = 15.0) -> int:
    end = time.time() + timeout
    while time.time() < end:
        for hwnd in w.enum_top_level_windows():
            if predicate(hwnd):
                return hwnd
        time.sleep(0.25)
    return 0


def rect_str(r) -> str:
    return f"{r[0]},{r[1]} {r[2]-r[0]}x{r[3]-r[1]}"


def crash_child() -> None:
    """Child process: manage a probe window, then die without cleanup (like a hard crash)."""
    app = QApplication(sys.argv)
    host = Host()
    host.setGeometry(200, 200, 900, 600)
    host.show()
    pump(300)
    manager = WindowManager(host, session_saver=save_session)
    host.manager = manager
    hwnd = int(sys.argv[2])
    manager.attach("probe-crash", w.describe_window(hwnd))
    manager.activate("probe-crash")
    pump(500)
    print("attached", flush=True)
    os._exit(3)
    _ = app


def main() -> int:
    app_paths.setup_logging(filename="test_step2.log")
    app = QApplication(sys.argv)
    host = Host()
    host.setGeometry(120, 120, 1100, 700)
    host.show()
    pump(400)
    manager = WindowManager(host, session_saver=save_session)
    host.manager = manager
    atexit.register(manager.restore_all)
    closed: list[str] = []
    manager.window_closed.connect(closed.append)
    print(f"Host hwnd={host.host_hwnd():#x} content hwnd={host.content_hwnd():#x} content={rect_str(host.content_rect())}"
          f" dpi={w.get_window_dpi(host.host_hwnd())}")

    # ---------------------------------------------------------------- windows under test
    notepad = find_window(lambda h: w.get_class_name(h) == "Notepad" and w.is_taskbar_window(h), timeout=1)
    if not notepad:
        subprocess.Popen(["notepad.exe"])
        notepad = find_window(lambda h: w.get_class_name(h) == "Notepad" and w.is_taskbar_window(h))
    calc_before = {h for h in w.enum_top_level_windows() if w.get_window_text(h) == "Calculator"}
    subprocess.Popen(["calc.exe"])
    calc = find_window(lambda h: h not in calc_before and w.get_class_name(h) == w.UWP_FRAME_CLASS
                       and w.get_window_text(h) == "Calculator" and w.is_visible(h))
    pump(1500)  # let the UWP app finish starting
    probe_proc, probe = start_probe("Dockyard probe (managed)", "#d84f3c")
    other_proc, other = start_probe("Dockyard probe (other app)", "#3cb371")

    print("\nA. Attach")
    infos = {}
    for app_id, hwnd in (("notepad", notepad), ("calc", calc), ("probe", probe)):
        info = w.describe_window(hwnd)
        infos[app_id] = info
        original = (w.get_style(hwnd), w.get_exstyle(hwnd))
        manager.attach(app_id, info)
        check(f"{app_id}: attached and off the taskbar", not w.is_taskbar_window(hwnd),
              f"{info.display_process}, style {original[0]:#x} -> {w.get_style(hwnd):#x}")
    check("Calculator detected as UWP", infos["calc"].is_uwp, infos["calc"].display_process)
    check("Session persisted with 3 entries", len(json.loads(SESSION_FILE.read_text())) == 3)

    print("\nB/C. Switching")
    for app_id, hwnd in (("notepad", notepad), ("calc", calc)):
        manager.activate(app_id)
        pump(600)
        others = [h for a, h in (("notepad", notepad), ("calc", calc), ("probe", probe)) if a != app_id]
        check(f"{app_id}: covers content area exactly", w.get_window_rect(hwnd) == host.content_rect(),
              f"window {rect_str(w.get_window_rect(hwnd))} vs content {rect_str(host.content_rect())}")
        check(f"{app_id}: is foreground", w.get_foreground_window() == hwnd)
        check(f"{app_id}: other managed windows hidden", not any(w.is_visible(h) for h in others))

    print("\nD. Move and resize the host")
    host.move(host.x() + 160, host.y() + 90)
    pump(500)
    check("After move: calc follows", w.get_window_rect(calc) == host.content_rect(), rect_str(w.get_window_rect(calc)))
    host.resize(1250, 760)
    pump(800)
    check("After resize: calc follows", w.get_window_rect(calc) == host.content_rect(), rect_str(w.get_window_rect(calc)))

    print("\nE. Z-order against another app")
    manager.activate("notepad")
    pump(500)
    w.bring_to_foreground(other)
    pump(500)
    zi = {name: w.zorder_index(h) for name, h in (("other", other), ("notepad", notepad), ("host", host.host_hwnd()))}
    check("Other app is above the managed window", zi["other"] < zi["notepad"], str(zi))
    check("Managed window stays directly above the host", zi["notepad"] < zi["host"])
    w.bring_to_foreground(host.host_hwnd())
    pump(500)
    zi = {name: w.zorder_index(h) for name, h in (("other", other), ("notepad", notepad), ("host", host.host_hwnd()))}
    check("Activating the host brings the managed window above the other app", zi["notepad"] < zi["other"], str(zi))
    w.bring_to_foreground(notepad)  # clicking the managed window while the host is behind the other app
    pump(500)
    zi = {name: w.zorder_index(h) for name, h in (("other", other), ("notepad", notepad), ("host", host.host_hwnd()))}
    check("Clicking the managed window pulls the host up with it", zi["notepad"] < zi["host"] < zi["other"], str(zi))
    manager.activate("calc")
    pump(500)
    check("Calculator mode", True, "unowned fallback" if manager.get("calc").unowned else "owned")
    w.bring_to_foreground(other)
    pump(400)
    w.bring_to_foreground(host.host_hwnd())
    pump(600)
    zi = {name: w.zorder_index(h) for name, h in (("other", other), ("calc", calc), ("host", host.host_hwnd()))}
    check("Calc: activating the host keeps it above host and other app", zi["calc"] < zi["host"] < zi["other"], str(zi))
    w.bring_to_foreground(other)
    pump(400)
    zi = {name: w.zorder_index(h) for name, h in (("other", other), ("calc", calc), ("host", host.host_hwnd()))}
    check("Calc: another app covers it when activated", zi["other"] < zi["calc"], str(zi))
    manager.activate("notepad")
    pump(400)

    print("\nF. Minimize / restore the host")
    host.showMinimized()
    pump(700)
    check("Minimized: managed window hidden", not w.is_visible(notepad))
    host.showNormal()
    pump(900)
    check("Restored: managed window visible again", w.is_visible(notepad))
    check("Restored: covers content area", w.get_window_rect(notepad) == host.content_rect(), rect_str(w.get_window_rect(notepad)))

    print("\nG. Embed mode (probe window)")
    manager.set_embed("probe", True)
    manager.activate("probe")
    pump(600)
    check("Embedded: parent is the content area", w.get_parent(probe) == host.content_hwnd(), f"{w.get_parent(probe):#x}")
    check("Embedded: WS_CHILD set", bool(w.get_style(probe) & w.WS_CHILD))
    check("Embedded: fills content", w.get_window_rect(probe) == host.content_rect(), rect_str(w.get_window_rect(probe)))
    manager.set_embed("probe", False)
    pump(400)
    check("Back to overlay: owner is the host", w.get_owner(probe) == host.host_hwnd() and not w.get_style(probe) & w.WS_CHILD)

    print("\nH. Managed window closed by its own app")
    w.post_close(probe)
    pump(1500)
    check("window_closed emitted for the probe", closed == ["probe"], str(closed))
    check("Probe removed from the session", "probe" not in [e["app_id"] for e in json.loads(SESSION_FILE.read_text())])

    print("\nI. Crash recovery after a hard kill")
    crash_proc, crash_probe = start_probe("Dockyard probe (crash)", "#a64ce0")
    probe_original = (w.get_style(crash_probe), w.get_exstyle(crash_probe))
    child_session = ROOT / ".testdata" / "session.json"
    main_session = child_session.read_text()
    child = subprocess.run([sys.executable, __file__, "--crash-child", str(crash_probe)], capture_output=True, text=True, timeout=60)
    entries = json.loads(child_session.read_text())
    child_session.write_text(main_session)
    check("Child exited abruptly", child.returncode == 3, f"exit {child.returncode}")
    check("Probe survived the crash", w.is_window(crash_probe))
    check("Probe is stranded (hidden, off the taskbar) before recovery", not w.is_taskbar_window(crash_probe))
    restored, pending = WindowManager.recover_session(entries)
    pump(300)
    check("recover_session restored it", restored and not pending, str(restored))
    check("Probe back on the taskbar with original styles",
          w.is_taskbar_window(crash_probe) and (w.get_style(crash_probe), w.get_exstyle(crash_probe)) == probe_original)
    w.post_close(crash_probe)

    print("\nJ. Restore everything on exit")
    originals = {name: infos[name] for name in ("notepad", "calc")}
    failures = manager.restore_all()
    pump(600)
    check("restore_all reported no failures", failures == 0)
    for name, info in originals.items():
        check(f"{name}: back on the taskbar with a title bar",
              w.is_taskbar_window(info.hwnd) and bool(w.get_style(info.hwnd) & w.WS_CAPTION),
              f"style {w.get_style(info.hwnd):#x} exstyle {w.get_exstyle(info.hwnd):#x}")
    check("Session cleared", json.loads(SESSION_FILE.read_text()) == [])
    manager.shutdown()

    w.post_close(calc)
    w.post_close(other)
    for proc in (probe_proc, other_proc, crash_proc):
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
    host.close()
    failed = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed", flush=True)
    app.processEvents()
    return 1 if failed else 0


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--crash-child":
        crash_child()
    sys.exit(main())
