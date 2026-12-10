"""Step 1 check: hide a Notepad window from the taskbar and restore it with core.win32_utils.

Run:  .venv\\Scripts\\python tests\\test_step1_win32.py [--pause SECONDS]
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DOCKYARD_HOME", str(ROOT / ".testdata"))

import win32gui  # noqa: E402

from core import app_paths  # noqa: E402
from core import win32_utils as w  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    """Record and print one check."""
    RESULTS.append((name, ok, detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))
    return ok


def find_new_window(class_name: str, before: set[int], timeout: float = 15.0) -> int:
    """Wait for a new visible top-level window of ``class_name``."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        for hwnd in w.enum_top_level_windows():
            if hwnd not in before and w.get_class_name(hwnd) == class_name and w.is_visible(hwnd):
                return hwnd
        time.sleep(0.2)
    return 0


def snapshot(hwnd: int) -> dict:
    """Capture the state Dockyard saves before managing a window."""
    return {
        "style": w.get_style(hwnd),
        "exstyle": w.get_exstyle(hwnd),
        "owner": w.get_owner(hwnd),
        "placement": w.get_placement(hwnd),
        "rect": w.get_window_rect(hwnd),
        "visible": w.is_visible(hwnd),
    }


def hide_from_taskbar(hwnd: int, owner: int) -> None:
    """Apply the overlay-mode changes (same sequence the window manager uses)."""
    w.show_window(hwnd, w.SW_HIDE)
    w.set_exstyle(hwnd, (w.get_exstyle(hwnd) | w.WS_EX_TOOLWINDOW) & ~w.WS_EX_APPWINDOW)
    w.set_owner(hwnd, owner)
    w.set_style(hwnd, w.get_style(hwnd) & ~(w.WS_CAPTION | w.WS_THICKFRAME))
    w.apply_frame_change(hwnd)


def restore(hwnd: int, original: dict) -> None:
    """Undo :func:`hide_from_taskbar`."""
    w.show_window(hwnd, w.SW_HIDE)
    w.set_owner(hwnd, original["owner"])
    w.set_style(hwnd, original["style"])
    w.set_exstyle(hwnd, original["exstyle"])
    w.apply_frame_change(hwnd)
    w.set_placement(hwnd, {**original["placement"], "showCmd": w.SW_HIDE})
    if original["visible"]:
        w.show_window(hwnd, original["placement"]["showCmd"] or w.SW_SHOWNORMAL)


def main() -> int:
    """Run the checks."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--pause", type=float, default=0.0, help="seconds to wait in the hidden state (for screenshots)")
    args = parser.parse_args()

    log_file = app_paths.setup_logging(filename="test_step1.log")
    print(f"Log file: {log_file}")
    print(f"DPI awareness: {w.enable_per_monitor_dpi_awareness()}, PMv2={w.is_per_monitor_v2()}")
    print(f"Running elevated: {w.is_current_process_elevated()}")

    existing = [h for h in w.enum_top_level_windows() if w.get_class_name(h) == "Notepad" and w.is_taskbar_window(h)]
    if existing:
        hwnd = existing[0]
    else:
        before = set(w.enum_top_level_windows())
        subprocess.Popen(["notepad.exe"])
        hwnd = find_new_window("Notepad", before)
    if not check("Notepad window appeared", bool(hwnd), f"hwnd={hwnd:#x}"):
        return 1
    time.sleep(1.0)

    info = w.describe_window(hwnd)
    print(f"  window: title={info.title!r} process={info.process_name} exe={info.exe_path} uwp={info.is_uwp} elevated={info.elevated}")
    check("Notepad is listed as a candidate window", any(c.hwnd == hwnd for c in w.enum_candidate_windows(exclude_pids=[os.getpid()])))
    icon = w.get_icon_bgra(hwnd, info.exe_path)
    check("Icon extracted", icon is not None, f"{icon[0]}x{icon[1]}" if icon else "none")
    check("Starts on the taskbar", w.is_taskbar_window(hwnd))

    owner = win32gui.CreateWindowEx(0, "STATIC", "Dockyard test owner", 0, 0, 0, 10, 10, 0, 0, 0, None)
    check("Created owner window", bool(owner), f"owner={owner:#x}")

    original = snapshot(hwnd)
    print(f"  original: style={original['style']:#010x} exstyle={original['exstyle']:#010x} owner={original['owner']:#x} rect={original['rect']}")

    print("\nPhase 1: hide from taskbar")
    hide_from_taskbar(hwnd, owner)
    check("Hidden", not w.is_visible(hwnd))
    check("WS_EX_TOOLWINDOW set", bool(w.get_exstyle(hwnd) & w.WS_EX_TOOLWINDOW))
    check("WS_EX_APPWINDOW cleared", not w.get_exstyle(hwnd) & w.WS_EX_APPWINDOW)
    check("Owner is helper window", w.get_owner(hwnd) == owner)
    check("Caption + thick frame removed", not w.get_style(hwnd) & (w.WS_CAPTION | w.WS_THICKFRAME))

    print("\nPhase 2: show borderless at 200,200 800x500 (still off the taskbar)")
    w.set_window_pos(hwnd, 200, 200, 800, 500, w.SWP_SHOWWINDOW | w.SWP_NOZORDER)
    w.bring_to_foreground(hwnd)
    time.sleep(0.5)
    check("Visible", w.is_visible(hwnd))
    check("Not a taskbar window while shown", not w.is_taskbar_window(hwnd))
    check("Positioned exactly", w.get_window_rect(hwnd) == (200, 200, 1000, 700), str(w.get_window_rect(hwnd)))
    if args.pause:
        print(f"  pausing {args.pause}s for inspection...", flush=True)
        time.sleep(args.pause)

    print("\nPhase 3: restore")
    restore(hwnd, original)
    time.sleep(0.5)
    now = snapshot(hwnd)
    check("Style restored", now["style"] == original["style"], f"{now['style']:#010x}")
    check("ExStyle restored", now["exstyle"] == original["exstyle"], f"{now['exstyle']:#010x}")
    check("Owner restored", now["owner"] == original["owner"])
    check("Rect restored", now["rect"] == original["rect"], str(now["rect"]))
    check("Visible again", now["visible"])
    check("Back on the taskbar", w.is_taskbar_window(hwnd))

    print("\nPhase 4: what happens to an owned window when its owner is destroyed (crash safety)")
    hide_from_taskbar(hwnd, owner)
    win32gui.DestroyWindow(owner)
    time.sleep(0.5)
    survived = w.is_window(hwnd)
    check("Managed window survives owner destruction", survived)
    if survived:
        print(f"  owner after destroy: {w.get_owner(hwnd):#x}, visible={w.is_visible(hwnd)}")
        restore(hwnd, original)
        time.sleep(0.3)
        check("Restored after owner destruction", w.is_taskbar_window(hwnd))
    print("  (Notepad is left open so no unsaved tabs are touched)")

    failed = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
