"""A throwaway top-level window in its own process, used as a safe target in tests.

Usage: python tests/probe_window.py "Title" [#rrggbb] [close|minimize|hide]

The last argument is what the window does on WM_CLOSE; "minimize" and "hide"
imitate apps that keep running in the background (Ferdium, chat clients).
"""

from __future__ import annotations

import ctypes
import sys

import win32api
import win32con
import win32gui


def main() -> None:
    """Create the window and pump messages until it is closed."""
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    title = sys.argv[1] if len(sys.argv) > 1 else "Dockyard probe"
    color = sys.argv[2] if len(sys.argv) > 2 else "#3c78d8"
    on_close = sys.argv[3] if len(sys.argv) > 3 else "close"
    r, g, b = (int(color[i : i + 2], 16) for i in (1, 3, 5))

    def wndproc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if msg == win32con.WM_CLOSE and on_close in ("minimize", "hide"):
            win32gui.ShowWindow(hwnd, win32con.SW_MINIMIZE if on_close == "minimize" else win32con.SW_HIDE)
            return 0
        if msg == win32con.WM_DESTROY:
            win32gui.PostQuitMessage(0)
            return 0
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

    hinst = win32api.GetModuleHandle(None)
    wc = win32gui.WNDCLASS()
    wc.lpszClassName = "DockyardProbe"
    wc.hInstance = hinst
    wc.hbrBackground = int(win32gui.CreateSolidBrush(win32api.RGB(r, g, b)))
    wc.lpfnWndProc = wndproc
    atom = win32gui.RegisterClass(wc)
    hwnd = win32gui.CreateWindow(
        atom, title, win32con.WS_OVERLAPPEDWINDOW | win32con.WS_VISIBLE, 300, 300, 640, 420, 0, 0, hinst, None
    )
    print(hwnd, flush=True)
    win32gui.PumpMessages()


if __name__ == "__main__":
    main()
