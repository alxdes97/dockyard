"""SetWinEventHook listener for managed-window lifecycle events.

Hooks are out-of-context, so Windows delivers the callbacks through the message
loop of the thread that installed them (the Qt UI thread). No locking is needed.
"""

from __future__ import annotations

import logging

from PySide6.QtCore import QObject, Signal

from core import win32_utils as w

log = logging.getLogger(__name__)

EVENT_SYSTEM_FOREGROUND = 0x0003
EVENT_SYSTEM_MINIMIZESTART = 0x0016
EVENT_OBJECT_DESTROY = 0x8001
EVENT_OBJECT_SHOW = 0x8002
EVENT_OBJECT_HIDE = 0x8003
OBJID_WINDOW = 0
CHILDID_SELF = 0


class WindowEventListener(QObject):
    """Turns WinEvents for watched windows into Qt signals."""

    window_destroyed = Signal(int)
    window_shown = Signal(int)
    window_hidden = Signal(int)
    window_minimize_started = Signal(int)
    foreground_changed = Signal(int)  # emitted for every foreground change in other processes

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._watched: set[int] = set()
        self._hooks: list[int] = []
        self._procs: list[object] = []  # keep ctypes callbacks alive

    def start(self) -> bool:
        """Install the hooks; returns False if any hook failed (callers fall back to polling)."""
        if self._hooks:
            return True
        ok = True
        for low, high in (
            (EVENT_SYSTEM_FOREGROUND, EVENT_SYSTEM_FOREGROUND),
            (EVENT_SYSTEM_MINIMIZESTART, EVENT_SYSTEM_MINIMIZESTART),
            (EVENT_OBJECT_DESTROY, EVENT_OBJECT_HIDE),
        ):
            try:
                hook, proc = w.set_win_event_hook(low, high, self._callback)
            except w.Win32Error:
                ok = False
                continue
            self._hooks.append(hook)
            self._procs.append(proc)
        log.info("WinEvent hooks installed: %d", len(self._hooks))
        return ok

    def stop(self) -> None:
        """Remove all hooks."""
        for hook in self._hooks:
            w.unhook_win_event(hook)
        self._hooks.clear()
        self._procs.clear()

    def watch(self, hwnd: int) -> None:
        """Start reporting show/hide/destroy/minimize events for ``hwnd``."""
        self._watched.add(int(hwnd))

    def unwatch(self, hwnd: int) -> None:
        """Stop reporting events for ``hwnd``."""
        self._watched.discard(int(hwnd))

    def _callback(self, _hook: int, event: int, hwnd: int, id_object: int, id_child: int, _thread: int, _time: int) -> None:
        """WINEVENTPROC; must never raise into ctypes."""
        try:
            if not hwnd or id_object != OBJID_WINDOW or id_child != CHILDID_SELF:
                return
            hwnd = int(hwnd)
            if event == EVENT_SYSTEM_FOREGROUND:
                self.foreground_changed.emit(hwnd)
                return
            if hwnd not in self._watched:
                return
            if event == EVENT_OBJECT_DESTROY:
                self.window_destroyed.emit(hwnd)
            elif event == EVENT_OBJECT_SHOW:
                self.window_shown.emit(hwnd)
            elif event == EVENT_OBJECT_HIDE:
                self.window_hidden.emit(hwnd)
            elif event == EVENT_SYSTEM_MINIMIZESTART:
                self.window_minimize_started.emit(hwnd)
        except Exception:  # noqa: BLE001 - exceptions must not cross the ctypes boundary
            log.exception("WinEvent callback failed")
