"""Step 4 check: crash safety of the real entry point (main.py).

A. Dockyard is killed hard while managing a window; the next start of main.py restores it.
B. An unhandled exception in a Qt slot triggers sys.excepthook, which restores windows and exits.

Run:  .venv\\Scripts\\python tests\\test_step4_crash.py
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
HOME = ROOT / ".testdata" / "crash"
PROBE = ROOT / "tests" / "probe_window.py"
RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    RESULTS.append((name, bool(ok)))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""), flush=True)
    return bool(ok)


def child(mode: str, hwnd: int) -> None:
    """Run the real main() and attach ``hwnd``; then crash the way ``mode`` says."""
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QMessageBox

    import main as dockyard
    from core import win32_utils as w
    from core.workspace import SavedApp, new_id

    QMessageBox.critical = staticmethod(lambda *a, **k: None)  # no modal crash dialog in tests

    def attach() -> None:
        window = dockyard._restorers[0].__self__
        info = w.describe_window(hwnd)
        app = SavedApp(id=new_id(), exe_path=info.exe_path, process_name=info.process_name, last_title=info.title)
        window._attach(app, info)
        window.current_ws.apps.append(app)
        window.config.save()
        window._rebuild()
        window.manager.activate(app.id)
        print("attached", flush=True)
        if mode == "hard":
            QTimer.singleShot(500, lambda: os._exit(9))
        else:
            QTimer.singleShot(500, lambda: (_ for _ in ()).throw(RuntimeError("simulated bug in a slot")))

    import ui.main_window

    original_show = ui.main_window.MainWindow.show

    def show_then_attach(self) -> None:
        original_show(self)
        QTimer.singleShot(1500, attach)

    ui.main_window.MainWindow.show = show_then_attach
    sys.exit(dockyard.main([sys.argv[0]]))


def env() -> dict:
    return {**os.environ, "DOCKYARD_HOME": str(HOME), "PYTHONUNBUFFERED": "1"}


def start_probe(title: str) -> tuple[subprocess.Popen, int]:
    proc = subprocess.Popen([sys.executable, str(PROBE), title, "#a64ce0"], stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, text=True)
    return proc, int(proc.stdout.readline())


def dockyard_windows(pid: int) -> list[int]:
    """Visible Dockyard windows of ``pid`` or its children (the venv python.exe is a launcher)."""
    import psutil

    from core import win32_utils as w
    try:
        pids = {pid} | {c.pid for c in psutil.Process(pid).children(recursive=True)}
    except psutil.NoSuchProcess:
        return []
    return [h for h in w.enum_top_level_windows()
            if w.get_pid(h) in pids and w.get_window_text(h).startswith("Dockyard") and w.is_visible(h)]


def main() -> int:
    from core import win32_utils as w

    w.enable_per_monitor_dpi_awareness()
    shutil.rmtree(HOME, ignore_errors=True)
    HOME.mkdir(parents=True)

    print("A. Hard kill, then restart main.py")
    probe_proc, probe = start_probe("Dockyard probe (hard kill)")
    original = (w.get_style(probe), w.get_exstyle(probe), w.get_window_rect(probe))
    result = subprocess.run([sys.executable, __file__, "--child", "hard", str(probe)], env=env(),
                            capture_output=True, text=True, timeout=60)
    check("Dockyard was killed while managing the window", result.returncode == 9 and "attached" in result.stdout,
          f"exit {result.returncode}")
    config = json.loads((HOME / "config.json").read_text())
    check("config.json still lists the window in active_session", len(config["active_session"]) == 1)
    check("Window is stranded (hidden, off the taskbar)", w.is_window(probe) and not w.is_taskbar_window(probe))

    config["settings"]["reattach_on_startup"] = "never"  # avoid the "re-attach?" question in this test
    (HOME / "config.json").write_text(json.dumps(config))
    dockyard = subprocess.Popen([sys.executable, str(ROOT / "main.py")], env=env(),
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.time() + 20
    while time.time() < deadline and not dockyard_windows(dockyard.pid):
        time.sleep(0.3)
    time.sleep(1)
    check("Startup recovery restored it to the taskbar",
          w.is_taskbar_window(probe) and (w.get_style(probe), w.get_exstyle(probe), w.get_window_rect(probe)) == original)
    for hwnd in dockyard_windows(dockyard.pid):
        w.post_close(hwnd)
    try:
        code = dockyard.wait(timeout=15)
    except subprocess.TimeoutExpired:
        dockyard.kill()
        code = None
    check("Dockyard exits cleanly when its window is closed", code == 0, f"exit {code}")
    log_text = (HOME / "logs" / "dockyard.log").read_text(encoding="utf-8")
    check("Log mentions the recovery", "Recovered 1 window(s) from a previous crash" in log_text)
    w.post_close(probe)
    probe_proc.wait(timeout=5)

    print("\nB. Unhandled exception in a Qt slot")
    probe_proc, probe = start_probe("Dockyard probe (exception)")
    original = (w.get_style(probe), w.get_exstyle(probe), w.get_window_rect(probe))
    result = subprocess.run([sys.executable, __file__, "--child", "exception", str(probe)], env=env(),
                            capture_output=True, text=True, timeout=60)
    check("Dockyard exited with an error code", result.returncode == 1 and "attached" in result.stdout, f"exit {result.returncode}")
    check("excepthook restored the window",
          w.is_taskbar_window(probe) and (w.get_style(probe), w.get_exstyle(probe), w.get_window_rect(probe)) == original)
    config = json.loads((HOME / "config.json").read_text())
    check("active_session is empty afterwards", config["active_session"] == [])
    log_text = (HOME / "logs" / "dockyard.log").read_text(encoding="utf-8")
    check("Traceback is in the log", "simulated bug in a slot" in log_text and "Unhandled exception" in log_text)
    w.post_close(probe)
    probe_proc.wait(timeout=5)

    failed = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    if len(sys.argv) > 3 and sys.argv[1] == "--child":
        child(sys.argv[2], int(sys.argv[3]))
    sys.exit(main())
