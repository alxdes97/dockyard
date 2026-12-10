"""Step 3 check: the real MainWindow driven programmatically (uses a separate test config folder).

Run:  .venv\\Scripts\\python tests\\test_step3_ui.py [--pause SECONDS]
"""

from __future__ import annotations

import argparse
import atexit
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TEST_HOME = ROOT / ".testdata" / "ui"
shutil.rmtree(TEST_HOME, ignore_errors=True)
os.environ["DOCKYARD_HOME"] = str(TEST_HOME)

from core import app_paths  # noqa: E402
from core import win32_utils as w  # noqa: E402

w.enable_per_monitor_dpi_awareness()
w.allow_mixed_dpi_hosting()

from PySide6.QtWidgets import QApplication, QToolButton  # noqa: E402

from core.workspace import ConfigStore, SavedApp, new_id  # noqa: E402
from ui.main_window import MainWindow  # noqa: E402
from ui.theme import apply_dark_theme  # noqa: E402
from ui.window_picker import WindowPicker  # noqa: E402

PROBE = ROOT / "tests" / "probe_window.py"
RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    RESULTS.append((name, bool(ok)))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""), flush=True)
    return bool(ok)


def pump(ms: int) -> None:
    end = time.time() + ms / 1000
    while time.time() < end:
        QApplication.processEvents()
        time.sleep(0.01)


def wait_for(predicate, ms: int = 5000) -> bool:
    end = time.time() + ms / 1000
    while time.time() < end:
        QApplication.processEvents()
        if predicate():
            return True
        time.sleep(0.02)
    return False


def find_window(predicate, timeout: float = 15.0) -> int:
    end = time.time() + timeout
    while time.time() < end:
        for hwnd in w.enum_top_level_windows():
            if predicate(hwnd):
                return hwnd
        time.sleep(0.25)
    return 0


def sidebar_buttons(window: MainWindow) -> list[QToolButton]:
    return list(window.sidebar._buttons.values())


def add(window: MainWindow, hwnd: int) -> SavedApp:
    """Same steps as MainWindow.add_window after the picker returns."""
    info = w.describe_window(hwnd)
    app = SavedApp(id=new_id(), exe_path=info.exe_path, process_name=info.process_name,
                   title_pattern=w.suggest_title_pattern(info.title, exact_fallback=info.is_uwp), last_title=info.title)
    assert window._attach(app, info)
    window.current_ws.apps.append(app)
    window.config.save()
    window._rebuild()
    window.manager.activate(app.id)
    return app


def covers(window: MainWindow, hwnd: int) -> bool:
    return w.is_visible(hwnd) and w.get_window_rect(hwnd) == window.content_rect()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pause", type=float, default=0.0)
    args = parser.parse_args()
    app_paths.setup_logging(filename="test_step3.log")
    qapp = QApplication(sys.argv)
    apply_dark_theme(qapp)

    notepad = find_window(lambda h: w.get_class_name(h) == "Notepad" and w.is_taskbar_window(h), timeout=1)
    if not notepad:
        subprocess.Popen(["notepad.exe"])
        notepad = find_window(lambda h: w.get_class_name(h) == "Notepad" and w.is_taskbar_window(h))
    calc_before = set(w.enum_top_level_windows())
    subprocess.Popen(["calc.exe"])
    calc = find_window(lambda h: h not in calc_before and w.get_class_name(h) == w.UWP_FRAME_CLASS
                       and w.get_window_text(h) == "Calculator")
    pump(1500)
    second_proc = None
    calc_name = "Calculator"
    if not calc or w.is_cloaked(calc):
        print("NOTE: Calculator is cloaked by Windows (the session is disconnected), using a second probe window instead")
        if calc:
            w.post_close(calc)
        second_proc = subprocess.Popen([sys.executable, str(PROBE), "Dockyard probe B", "#3cb371"],
                                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, text=True)
        calc = int(second_proc.stdout.readline())
        calc_name = "Probe B"
    probe_proc = subprocess.Popen([sys.executable, str(PROBE), "Dockyard probe (UI test)", "#d84f3c"],
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, text=True)
    probe = int(probe_proc.stdout.readline())
    originals = {h: (w.get_style(h), w.get_exstyle(h), w.get_window_rect(h)) for h in (notepad, calc)}

    config = ConfigStore()
    config.load()
    window = MainWindow(config)
    atexit.register(window.emergency_restore)
    window.setGeometry(150, 120, 1200, 760)
    window.show()
    pump(800)
    print(f"Main window {window.host_hwnd():#x}, content {window.content_rect()}, DPR {window.devicePixelRatioF()}")

    print("\n1. Window picker")
    picker = WindowPicker(window, window.manager.managed_hwnds())
    picker.show()
    loaded = wait_for(lambda: bool(picker._entries), 10000)
    hwnds = [info.hwnd for info, _ in picker._entries]
    check(f"Picker lists Notepad and {calc_name}", loaded and notepad in hwnds and calc in hwnds, f"{len(hwnds)} windows")
    check("Picker excludes Dockyard's own windows", all(info.pid != os.getpid() for info, _ in picker._entries))
    check("Icons extracted for listed windows", sum(1 for _, img in picker._entries if img is not None) >= len(hwnds) - 1)
    calc_row = hwnds.index(calc) if calc in hwnds else 0
    picker._list.setCurrentRow(calc_row)
    pump(300)
    check("Live DWM thumbnail registered", picker._thumb != 0)
    if calc_name == "Calculator":
        check("UWP warning shown for Calculator", "Store app" in picker._warning.text() and picker._warning.isVisible())
    if args.pause:
        print(f"  pausing {args.pause}s (picker)", flush=True)
        pump(int(args.pause * 1000))
    picker.reject()

    print("\n2. Add windows to the workspace")
    a_notepad = add(window, notepad)
    a_calc = add(window, calc)
    a_probe = add(window, probe)
    pump(800)
    check("Three sidebar icons", len(sidebar_buttons(window)) == 3)
    check("All three are off the taskbar", not any(w.is_taskbar_window(h) for h in (notepad, calc, probe)))
    check("Last added (probe) is shown over the content area", covers(window, probe))

    print("\n3. Clicking sidebar icons")
    window.sidebar._buttons[a_notepad.id].click()
    pump(600)
    check("Notepad shown, others hidden", covers(window, notepad) and not w.is_visible(calc) and not w.is_visible(probe))
    check("Notepad icon highlighted", window.sidebar._buttons[a_notepad.id].isChecked())
    window.sidebar._buttons[a_calc.id].click()
    pump(600)
    check("Calculator shown", covers(window, calc) and not w.is_visible(notepad))
    if args.pause:
        print(f"  pausing {args.pause}s (calculator shown)", flush=True)
        pump(int(args.pause * 1000))

    print("\n4. Workspaces")
    window.config.add_workspace("Work")
    work = window.config.workspaces[-1]
    window._move_app(a_probe.id, work.id)
    pump(300)
    check("Probe moved to 'Work'", work.find_app(a_probe.id) is not None and len(sidebar_buttons(window)) == 2)
    window._switch_workspace(work.id)
    pump(700)
    check("Switching to 'Work' hides Main's windows and shows the probe",
          covers(window, probe) and not w.is_visible(calc) and not w.is_visible(notepad))
    main_ws = window.config.workspaces[0]
    window._switch_workspace(main_ws.id)
    pump(700)
    check("Switching back restores Main's last active window (Calculator)", covers(window, calc) and not w.is_visible(probe))

    print("\n5. Move, resize, maximize, minimize")
    window.move(window.x() + 120, window.y() + 60)
    pump(600)
    check("After move", covers(window, calc), str(w.get_window_rect(calc)))
    window.resize(1000, 650)
    pump(800)
    check("After resize", covers(window, calc), str(w.get_window_rect(calc)))
    window.showMaximized()
    pump(1000)
    check("After maximize", covers(window, calc), str(w.get_window_rect(calc)))
    window.showNormal()
    pump(800)
    window.showMinimized()
    pump(700)
    check("Minimized: hidden", not w.is_visible(calc))
    window.showNormal()
    pump(1000)
    check("Restored: shown again", covers(window, calc))

    print("\n6. A managed window closed by its own app")
    window._switch_workspace(work.id)
    pump(500)
    w.post_close(probe)
    gone = wait_for(lambda: work.find_app(a_probe.id) is None, 4000)
    check("Probe icon removed and config updated", gone and len(sidebar_buttons(window)) == 0)
    check("Placeholder text shown", "empty" in window.content._message, repr(window.content._message[:40]))
    window._switch_workspace(main_ws.id)
    pump(500)

    print("\n7. Close Dockyard")
    window.close()
    pump(800)
    for name, hwnd in (("Notepad", notepad), (calc_name, calc)):
        style, exstyle, rect = originals[hwnd]
        check(f"{name} back on the taskbar with original style/position",
              w.is_taskbar_window(hwnd) and w.get_style(hwnd) == style and w.get_exstyle(hwnd) == exstyle
              and w.get_window_rect(hwnd) == rect,
              f"style {w.get_style(hwnd):#x} rect {w.get_window_rect(hwnd)} (original {rect})")
    saved = ConfigStore()
    saved.load()
    check("Config: session empty, 2 workspaces, apps remembered",
          saved.active_session == [] and len(saved.workspaces) == 2 and len(saved.workspaces[0].apps) == 2)

    print("\n8. Restart: re-attach by exe path")
    saved.settings.reattach_on_startup = "always"
    saved.save()
    config2 = ConfigStore()
    config2.load()
    window2 = MainWindow(config2)
    atexit.register(window2.emergency_restore)
    window2.show()
    reattached = wait_for(lambda: window2.manager.is_attached(a_notepad.id) and window2.manager.is_attached(a_calc.id), 10000)
    pump(800)
    check(f"Notepad and {calc_name} re-attached automatically", reattached)
    check(f"Last active window ({calc_name}) shown again", covers(window2, calc))
    window2.close()
    pump(800)
    check("Both back on the taskbar after second close", w.is_taskbar_window(notepad) and w.is_taskbar_window(calc))

    w.post_close(calc)
    for proc in (probe_proc, second_proc):
        if proc is None:
            continue
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
    failed = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
