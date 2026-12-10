"""Managed windows: saving/applying/restoring their state, and switching between them."""

from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import asdict, dataclass
from typing import Callable, Iterable, Optional, Protocol

from PySide6.QtCore import QObject, QTimer, Signal

from core import win32_utils as w
from core.events import WindowEventListener

log = logging.getLogger(__name__)

Rect = tuple[int, int, int, int]

ELEVATED_MESSAGE = (
    "“{name}” is running as administrator. Windows does not allow a normal app to change an "
    "administrator window. Restart Dockyard as administrator (Settings → Restart as administrator) "
    "to manage it."
)
UWP_WARNING = (
    "“{name}” is a Windows Store (UWP) app hosted by ApplicationFrameHost. These windows can "
    "redraw incorrectly, refuse to resize, or briefly reappear when hidden."
)
EMBED_WARNING = (
    "Embed mode puts the window inside Dockyard as a child window (SetParent). Many apps do not "
    "support this: they may stop redrawing, lose keyboard input, or freeze together with Dockyard. "
    "If Dockyard crashes while a window is embedded, that window may be closed by Windows."
)

# Top-right corner of the content area (logical px) where apps draw their close button.
# Wide enough for Windows-style 46 px caption buttons, narrow enough to exclude minimize.
CLOSE_BUTTON_ZONE = (56, 48)
CLOSE_SETTLE_MS = 200


class ManageError(Exception):
    """A user-facing explanation of why a window could not be managed."""


def find_reattach_candidates(apps: Iterable, exclude_hwnds: Iterable[int]) -> dict[str, list[w.WindowInfo]]:
    """Match saved apps (HWNDs change between sessions) to running windows by exe path and title pattern.

    Windows whose title matches the app's pattern come first. Runs in worker threads.
    """
    infos = w.enum_candidate_windows(exclude_pids=[os.getpid()], exclude_hwnds=exclude_hwnds)
    result: dict[str, list[w.WindowInfo]] = {}
    for app in apps:
        if not app.exe_path:
            continue
        same_exe = [i for i in infos if i.exe_path.lower() == app.exe_path.lower()]
        by_title = [i for i in same_exe if w.title_matches(i.title, app.title_pattern)]
        if os.path.basename(app.exe_path).lower() == w.UWP_FRAME_PROCESS:
            result[app.id] = by_title  # every Store app shares this exe; only the title tells them apart
        else:
            result[app.id] = by_title + [i for i in same_exe if i not in by_title]
    return result


class HostProtocol(Protocol):
    """What the window manager needs from the main window."""

    def host_hwnd(self) -> int:
        """HWND of the main window (owner of overlay windows)."""

    def content_hwnd(self) -> int:
        """HWND of the native content-area widget (parent of embedded windows)."""

    def content_rect(self) -> Rect:
        """Content area in physical screen pixels."""

    def host_minimized(self) -> bool:
        """Whether the main window is minimized."""


@dataclass
class OriginalState:
    """Everything needed to give a window back exactly as it was."""

    style: int
    exstyle: int
    owner: int
    parent: int
    placement: dict
    visible: bool
    rect: Rect

    @classmethod
    def capture(cls, hwnd: int) -> "OriginalState":
        """Read the current state of a window."""
        return cls(
            style=w.get_style(hwnd),
            exstyle=w.get_exstyle(hwnd),
            owner=w.get_owner(hwnd),
            parent=w.get_parent(hwnd),
            placement=w.get_placement(hwnd),
            visible=w.is_visible(hwnd),
            rect=w.get_window_rect(hwnd),
        )

    def to_dict(self) -> dict:
        """Serialise for the crash-recovery session."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "OriginalState":
        """Inverse of :meth:`to_dict`."""
        return cls(
            style=int(data["style"]),
            exstyle=int(data["exstyle"]),
            owner=int(data.get("owner", 0)),
            parent=int(data.get("parent", 0)),
            placement=dict(data["placement"]),
            visible=bool(data.get("visible", True)),
            rect=tuple(data.get("rect", (0, 0, 0, 0))),  # type: ignore[arg-type]
        )


_RESTORE_SHOW = {w.SW_SHOWMINIMIZED: 7, w.SW_SHOWMAXIMIZED: w.SW_SHOWMAXIMIZED}  # 7 = SW_SHOWMINNOACTIVE


class ManagedWindow:
    """One foreign window under Dockyard's control."""

    def __init__(self, app_id: str, info: w.WindowInfo, embed: bool = False) -> None:
        self.app_id = app_id
        self.hwnd = info.hwnd
        self.info = info
        self.title = info.title
        self.embed = embed  # requested mode
        self.embedded = False  # mode currently applied
        self.unowned = False  # overlay without owner (the app rejected one); z-order kept in sync by hand
        self.original: Optional[OriginalState] = None
        self.applied = False
        self.clipped = False
        self.oversized = False
        self.margins: Optional[tuple[int, int, int, int]] = None
        self.target: Optional[Rect] = None

    @property
    def name(self) -> str:
        """Short name for messages."""
        return self.info.process_name or self.title or f"{self.hwnd:#x}"

    # ------------------------------------------------------------------ apply / restore

    def ensure_controllable(self) -> None:
        """Raise ManageError if the window is gone, elevated (and we are not), or hung."""
        if not w.is_window(self.hwnd):
            raise ManageError(f"The window of “{self.name}” no longer exists.")
        if self.info.elevated and not w.is_current_process_elevated():
            raise ManageError(ELEVATED_MESSAGE.format(name=self.name))
        if not w.is_responsive(self.hwnd):
            raise ManageError(f"“{self.name}” is not responding. Try again when it responds.")

    def apply(self, owner_hwnd: int, content_hwnd: int, before_modify: Optional[Callable[[], None]] = None) -> None:
        """Take the window over: hide it, remove it from the taskbar and strip its frame.

        ``before_modify`` runs after the original state is captured and before
        anything changes, so the crash-recovery session can be persisted first.
        """
        self.ensure_controllable()
        if self.original is None:
            self.original = OriginalState.capture(self.hwnd)
            log.info(
                "Captured %s %#x: style=%#010x exstyle=%#010x owner=%#x showCmd=%s",
                self.name, self.hwnd, self.original.style, self.original.exstyle,
                self.original.owner, self.original.placement.get("showCmd"),
            )
        if before_modify is not None:
            before_modify()
        self.applied = True
        try:
            if w.is_minimized(self.hwnd) or w.is_maximized(self.hwnd):
                w.show_window(self.hwnd, w.SW_RESTORE)
            w.show_window(self.hwnd, w.SW_HIDE)
            if self.embed:
                self._apply_embed(content_hwnd)
            else:
                self._apply_overlay(owner_hwnd)
            w.apply_frame_change(self.hwnd)
            self.margins = None
        except w.Win32Error as exc:
            log.error("Applying %s to %s failed, rolling back: %s", "embed" if self.embed else "overlay", self.name, exc)
            self.restore()
            raise ManageError(self.explain(exc)) from exc
        log.info("Now managing %s %#x (%s)", self.name, self.hwnd, "embedded" if self.embedded else "overlay")

    def _apply_overlay(self, owner_hwnd: int) -> None:
        """Tool window owned by the main window, without caption/border."""
        ex = w.get_exstyle(self.hwnd)
        w.set_exstyle(self.hwnd, (ex | w.WS_EX_TOOLWINDOW) & ~(w.WS_EX_APPWINDOW | w.WS_EX_WINDOWEDGE | w.WS_EX_DLGMODALFRAME))
        try:
            w.set_owner(self.hwnd, owner_hwnd)
            self.unowned = False
        except w.Win32Error as exc:
            if exc.access_denied:
                raise
            # ApplicationFrameHost (UWP) rejects owner changes with ERROR_INVALID_PARAMETER.
            log.warning("%s refuses an owner (%s); keeping it unowned and syncing z-order manually", self.name, exc.code)
            self.unowned = True
        style = w.get_style(self.hwnd)
        w.set_style(self.hwnd, style & ~(w.WS_CAPTION | w.WS_THICKFRAME))
        self.embedded = False

    def _apply_embed(self, content_hwnd: int) -> None:
        """WS_CHILD of the content area via SetParent."""
        style = w.get_style(self.hwnd)
        w.set_style(self.hwnd, (style & ~(w.WS_POPUP | w.WS_CAPTION | w.WS_THICKFRAME)) | w.WS_CHILD)
        ex = w.get_exstyle(self.hwnd)
        w.set_exstyle(self.hwnd, ex & ~(w.WS_EX_APPWINDOW | w.WS_EX_WINDOWEDGE | w.WS_EX_DLGMODALFRAME))
        self.embedded = True
        w.set_parent(self.hwnd, content_hwnd)

    def unapply(self, final: bool, end_state: Optional[str] = None) -> list[w.Win32Error]:
        """Undo the styles/owner/parent changes; with ``final`` also restore position and visibility.

        ``end_state`` ("minimized" or "hidden") keeps the state the app itself put the
        window in instead of showing it the way it was captured.
        Every step is attempted even if an earlier one fails; failures are returned.
        """
        errors: list[w.Win32Error] = []
        if self.original is None or not self.applied:
            return errors
        o = self.original

        def attempt(func: Callable, *args: object) -> None:
            try:
                func(*args)
            except w.Win32Error as exc:
                errors.append(exc)

        keep = 0
        if end_state == "minimized":
            try:
                keep = w.get_style(self.hwnd) & w.WS_MINIMIZE  # clearing it by hand would corrupt the minimized state
            except w.Win32Error as exc:
                errors.append(exc)
        attempt(w.show_window, self.hwnd, w.SW_HIDE)
        if self.clipped:
            attempt(w.set_clip_region, self.hwnd, None, None)
            self.clipped = False
        if self.embedded:
            attempt(w.set_parent, self.hwnd, 0)
            self.embedded = False
        attempt(w.set_style, self.hwnd, (o.style & ~(0x10000000 | w.WS_MINIMIZE | w.WS_MAXIMIZE)) | keep)  # 0x10000000 = WS_VISIBLE
        attempt(w.set_exstyle, self.hwnd, o.exstyle)
        attempt(w.set_owner, self.hwnd, o.owner if o.owner and w.is_window(o.owner) else 0)
        attempt(w.apply_frame_change, self.hwnd)
        if final:
            attempt(w.set_placement, self.hwnd, {**o.placement, "showCmd": w.SW_HIDE})
            if end_state == "minimized":
                attempt(w.show_window, self.hwnd, 7)  # SW_SHOWMINNOACTIVE: back on the taskbar, minimized
            elif end_state == "hidden":
                pass
            elif o.visible:
                show_cmd = int(o.placement.get("showCmd", w.SW_SHOWNORMAL))
                attempt(w.show_window, self.hwnd, _RESTORE_SHOW.get(show_cmd, w.SW_SHOWNOACTIVATE))
            self.applied = False
        return errors

    def restore(self, end_state: Optional[str] = None) -> list[w.Win32Error]:
        """Give the window back as it was before Dockyard touched it (see :meth:`unapply` for ``end_state``)."""
        if not w.is_window(self.hwnd):
            self.applied = False
            return []
        errors = self.unapply(final=True, end_state=end_state)
        if errors:
            log.error("Restoring %s %#x finished with %d error(s): %s", self.name, self.hwnd, len(errors), errors[0])
        else:
            log.info("Restored %s %#x", self.name, self.hwnd)
        return errors

    def explain(self, exc: w.Win32Error) -> str:
        """Turn a Win32Error into a message for the user."""
        if exc.access_denied:
            return ELEVATED_MESSAGE.format(name=self.name)
        if exc.window_gone or not w.is_window(self.hwnd):
            return f"The window of “{self.name}” was closed."
        return f"Windows refused to change “{self.name}”: {exc}"

    # ------------------------------------------------------------------ showing

    def _target_rect(self, content: Rect, content_hwnd: int) -> Rect:
        """Window rect (physical px; client coords when embedded) that makes the visible frame fill the content area."""
        if self.embedded:
            _, _, cw, ch = w.get_client_rect(content_hwnd)
            return (0, 0, cw, ch)
        ml, mt, mr, mb = self.margins or (0, 0, 0, 0)
        left, top, right, bottom = content
        return (left - ml, top - mt, right + mr, bottom + mb)

    def show(self, content: Rect, content_hwnd: int) -> None:
        """Show the window covering the content area (without activating it)."""
        if not w.is_window(self.hwnd):
            raise ManageError(f"The window of “{self.name}” was closed.")
        responsive = w.is_responsive(self.hwnd)
        if w.is_minimized(self.hwnd):
            w.show_window(self.hwnd, w.SW_SHOWNOACTIVATE, asynchronous=not responsive)
        self._place(content, content_hwnd, show=True, asynchronous=not responsive)
        if responsive and self.margins is None and not self.embedded:
            self.margins = w.get_frame_margins(self.hwnd)
            if self.margins != (0, 0, 0, 0):
                log.info("%s has invisible borders %s; compensating", self.name, self.margins)
                self._place(content, content_hwnd, show=False, asynchronous=False)

    def reposition(self, content: Rect, content_hwnd: int) -> None:
        """Move/resize without blocking (used while the main window is dragged)."""
        if w.is_window(self.hwnd) and w.is_visible(self.hwnd):
            self._place(content, content_hwnd, show=False, asynchronous=True)

    def _place(self, content: Rect, content_hwnd: int, show: bool, asynchronous: bool) -> None:
        left, top, right, bottom = self._target_rect(content, content_hwnd)
        flags = w.SWP_NOACTIVATE | w.SWP_NOZORDER | w.SWP_NOOWNERZORDER
        if show:
            flags |= w.SWP_SHOWWINDOW
        if asynchronous:
            flags |= w.SWP_ASYNCWINDOWPOS
        self.target = (left, top, right, bottom)
        w.set_window_pos(self.hwnd, left, top, right - left, bottom - top, flags)

    def check_fit(self, clip: bool) -> bool:
        """Detect windows that refuse to be as small as the content area; clip them if allowed.

        Returns True if the window is larger than the content area.
        """
        if self.target is None or not w.is_window(self.hwnd) or not w.is_visible(self.hwnd):
            return False
        left, top, right, bottom = w.get_window_rect(self.hwnd)
        if self.embedded:
            return False  # children are clipped by their parent automatically
        tw, th = self.target[2] - self.target[0], self.target[3] - self.target[1]
        aw, ah = right - left, bottom - top
        self.oversized = aw > tw + 1 or ah > th + 1
        try:
            if self.oversized and clip:
                w.set_clip_region(self.hwnd, tw, th)
                if not self.clipped:
                    log.info("%s minimum size %dx%d exceeds content %dx%d; clipping", self.name, aw, ah, tw, th)
                self.clipped = True
            elif self.clipped:
                w.set_clip_region(self.hwnd, None, None)
                self.clipped = False
        except w.Win32Error:
            pass
        return self.oversized

    def hide(self) -> None:
        """Hide the window (never blocks on a hung app)."""
        if w.is_window(self.hwnd) and w.is_visible(self.hwnd):
            w.show_window(self.hwnd, w.SW_HIDE, asynchronous=not w.is_responsive(self.hwnd, 100))

    def focus(self) -> None:
        """Give the window keyboard focus."""
        if self.embedded:
            w.focus_child_window(self.hwnd)
        else:
            w.bring_to_foreground(self.hwnd)

    # ------------------------------------------------------------------ session

    def session_entry(self) -> dict:
        """Data needed to restore this window after a crash."""
        return {
            "app_id": self.app_id,
            "hwnd": self.hwnd,
            "pid": self.info.pid,
            "exe_path": self.info.exe_path,
            "process_name": self.info.process_name,
            "title": self.title,
            "embedded": self.embed,
            "original": self.original.to_dict() if self.original else None,
            "saved_at": time.time(),
        }

    @classmethod
    def from_session(cls, entry: dict) -> Optional["ManagedWindow"]:
        """Rebuild a ManagedWindow from a crash session if its HWND still belongs to the same process."""
        hwnd = int(entry.get("hwnd", 0))
        if not entry.get("original") or not w.is_window(hwnd):
            return None
        if w.get_pid(hwnd) != int(entry.get("pid", -1)):
            log.info("HWND %#x now belongs to another process; skipping recovery", hwnd)
            return None
        info = w.WindowInfo(
            hwnd=hwnd, title=w.get_window_text(hwnd), class_name=w.get_class_name(hwnd), pid=int(entry["pid"]),
            process_name=entry.get("process_name", ""), exe_path=entry.get("exe_path", ""),
        )
        mw = cls(entry.get("app_id", ""), info, embed=bool(entry.get("embedded")))
        mw.original = OriginalState.from_dict(entry["original"])
        mw.applied = True
        mw.embedded = bool(entry.get("embedded")) and bool(w.get_style(hwnd) & w.WS_CHILD)
        mw.clipped = True  # unknown after a crash; clearing a region that does not exist is harmless
        return mw


class WindowManager(QObject):
    """Owns all managed windows and decides which one is shown in the content area."""

    window_closed = Signal(str)  # app_id: the app destroyed its window
    window_closed_to_background = Signal(str)  # app_id: closed by the user, but the app only minimized/hid itself
    window_hidden_by_app = Signal(str)  # app_id: the app hid its own (active) window
    window_wants_focus = Signal(str)  # app_id: the app showed its own hidden window
    host_minimize_requested = Signal()  # the active window minimized itself
    active_changed = Signal(object)  # app_id or None
    title_changed = Signal(str, str)  # app_id, new title
    status = Signal(str)  # short message for the status bar

    def __init__(
        self,
        host: HostProtocol,
        session_saver: Optional[Callable[[list[dict]], None]] = None,
        clip_oversized: bool = True,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self.host = host
        self.session_saver = session_saver
        self.clip_oversized = clip_oversized
        self._windows: dict[str, ManagedWindow] = {}
        self._active: Optional[str] = None
        self._lock = threading.RLock()
        self._shutting_down = False
        self._fake_nc_active = False

        self.events = WindowEventListener(self)
        if not self.events.start():
            log.warning("Some WinEvent hooks failed; relying on 1 s polling")
        self.events.window_destroyed.connect(self._on_destroyed)
        self.events.window_shown.connect(self._on_shown)
        self.events.window_hidden.connect(self._on_hidden)
        self.events.window_minimize_started.connect(self._on_minimize_started)
        self.events.foreground_changed.connect(self._on_foreground)

        self._poll = QTimer(self)
        self._poll.setInterval(1000)
        self._poll.timeout.connect(self._poll_windows)
        self._poll.start()

        self._fit_timer = QTimer(self)
        self._fit_timer.setSingleShot(True)
        self._fit_timer.setInterval(250)
        self._fit_timer.timeout.connect(self._verify_active_geometry)

    # ------------------------------------------------------------------ queries

    @property
    def active_id(self) -> Optional[str]:
        """App id of the window currently shown in the content area."""
        return self._active

    def get(self, app_id: str) -> Optional[ManagedWindow]:
        """Return a managed window by app id."""
        return self._windows.get(app_id)

    def is_attached(self, app_id: str) -> bool:
        """True if the app currently has a live managed window."""
        return app_id in self._windows

    def managed_hwnds(self) -> set[int]:
        """All HWNDs under management."""
        return {mw.hwnd for mw in self._windows.values()}

    def _by_hwnd(self, hwnd: int) -> Optional[ManagedWindow]:
        return next((mw for mw in self._windows.values() if mw.hwnd == hwnd), None)

    # ------------------------------------------------------------------ attach / release

    def attach(self, app_id: str, info: w.WindowInfo, embed: bool = False) -> ManagedWindow:
        """Take over a window (it stays hidden until :meth:`activate`)."""
        if info.hwnd in self.managed_hwnds():
            raise ManageError("This window is already in Dockyard.")
        if info.pid == os.getpid():
            raise ManageError("Dockyard cannot manage its own windows.")
        mw = ManagedWindow(app_id, info, embed)
        with self._lock:
            self._windows[app_id] = mw
        try:
            mw.apply(self.host.host_hwnd(), self.host.content_hwnd(), before_modify=self._save_session)
        except ManageError:
            with self._lock:
                self._windows.pop(app_id, None)
            self._save_session()
            raise
        self.events.watch(mw.hwnd)
        self._save_session()
        return mw

    def release(self, app_id: str) -> list[w.Win32Error]:
        """Give a window back (restored to its original state)."""
        with self._lock:
            mw = self._windows.pop(app_id, None)
        if mw is None:
            return []
        self.events.unwatch(mw.hwnd)
        if self._active == app_id:
            self._active = None
            self.active_changed.emit(None)
        errors = mw.restore()
        if errors and w.is_window(mw.hwnd):
            with self._lock:
                self._windows[app_id] = mw  # keep it in the session so a later attempt can restore it
            self.status.emit(f"Could not fully restore “{mw.name}”: {errors[0]}")
        self._save_session()
        return errors

    def set_embed(self, app_id: str, enabled: bool) -> None:
        """Switch a window between overlay and embed mode; falls back to overlay on failure."""
        mw = self._windows.get(app_id)
        if mw is None or mw.embed == enabled:
            if mw is not None:
                mw.embed = enabled
            return
        was_active = self._active == app_id
        mw.hide()
        mw.unapply(final=False)
        mw.embed = enabled
        try:
            mw.apply(self.host.host_hwnd(), self.host.content_hwnd(), before_modify=self._save_session)
        except ManageError as exc:
            mw.embed = False
            try:
                mw.apply(self.host.host_hwnd(), self.host.content_hwnd())
            except ManageError:
                self._handle_gone(mw)
            raise ManageError(f"Embed mode failed, using overlay mode instead. {exc}") from exc
        finally:
            self._save_session()
        if was_active:
            self.activate(app_id)

    # ------------------------------------------------------------------ switching

    def activate(self, app_id: str, focus: bool = True) -> bool:
        """Hide the current window and show ``app_id`` over the content area."""
        mw = self._windows.get(app_id)
        if mw is None:
            return False
        previous = self._windows.get(self._active) if self._active else None
        self._active = app_id
        if previous is not None and previous is not mw:
            try:
                previous.hide()
            except w.Win32Error:
                pass
        if not self.host.host_minimized():
            try:
                mw.show(self.host.content_rect(), self.host.content_hwnd())
                if focus:
                    mw.focus()
            except (ManageError, w.Win32Error) as exc:
                if not w.is_window(mw.hwnd):
                    self._handle_gone(mw)
                    return False
                self.status.emit(str(exc) if isinstance(exc, ManageError) else mw.explain(exc))
            self._fit_timer.start()
        self.active_changed.emit(app_id)
        return True

    def deactivate(self) -> None:
        """Hide the active window and show nothing."""
        mw = self._windows.get(self._active) if self._active else None
        self._active = None
        if mw is not None:
            try:
                mw.hide()
            except w.Win32Error:
                pass
        self.active_changed.emit(None)

    def show_workspace(self, app_ids: Iterable[str], preferred: Optional[str], focus: bool = True) -> Optional[str]:
        """Hide every window not in ``app_ids`` and show ``preferred`` (or the first attached one)."""
        ids = list(app_ids)
        for app_id, mw in list(self._windows.items()):
            if app_id not in ids:
                if app_id == self._active:
                    self._active = None
                try:
                    mw.hide()
                except w.Win32Error:
                    pass
        target = preferred if preferred in ids and preferred in self._windows else None
        if target is None:
            target = next((i for i in ids if i in self._windows), None)
        if target is not None:
            self.activate(target, focus=focus)
        else:
            self.deactivate()
        return target

    def focus_active(self) -> None:
        """Forward keyboard focus to the active window (e.g. when Dockyard is activated from the taskbar)."""
        mw = self._windows.get(self._active) if self._active else None
        if mw is not None and w.is_window(mw.hwnd) and w.is_visible(mw.hwnd) and not w.is_minimized(mw.hwnd):
            mw.focus()

    # ------------------------------------------------------------------ geometry

    def sync_geometry(self, proposed_host_rect: Optional[Rect] = None) -> None:
        """Re-cover the content area; ``proposed_host_rect`` comes from WM_MOVING for lag-free dragging."""
        mw = self._windows.get(self._active) if self._active else None
        if mw is None or self.host.host_minimized():
            return
        try:
            content = self.host.content_rect()
            if proposed_host_rect is not None and not mw.embedded:
                hl, ht, _, _ = w.get_window_rect(self.host.host_hwnd())
                dx, dy = proposed_host_rect[0] - hl, proposed_host_rect[1] - ht
                content = (content[0] + dx, content[1] + dy, content[2] + dx, content[3] + dy)
            mw.reposition(content, self.host.content_hwnd())
        except w.Win32Error as exc:
            log.debug("sync_geometry failed: %s", exc)
        self._fit_timer.start()

    def _verify_active_geometry(self) -> None:
        """After moves settle: fix drift (e.g. WM_DPICHANGED resizes) and clip oversized windows."""
        mw = self._windows.get(self._active) if self._active else None
        if mw is None or self.host.host_minimized() or not w.is_window(mw.hwnd) or not w.is_visible(mw.hwnd):
            return
        try:
            content = self.host.content_rect()
            expected = mw._target_rect(content, self.host.content_hwnd())
            actual = w.get_window_rect(mw.hwnd)
            if not mw.embedded and actual[:2] != expected[:2]:
                mw.show(content, self.host.content_hwnd())
            was_oversized = mw.oversized
            if mw.check_fit(self.clip_oversized) and not was_oversized:
                self.status.emit(f"“{mw.name}” cannot be made as small as the content area; it is clipped.")
        except w.Win32Error as exc:
            log.debug("Geometry verification failed: %s", exc)

    def on_host_minimized(self) -> None:
        """The main window was minimized: hide the shown window."""
        mw = self._windows.get(self._active) if self._active else None
        if mw is not None:
            try:
                mw.hide()
            except w.Win32Error:
                pass

    def on_host_restored(self) -> None:
        """The main window was restored: show the active window again."""
        if self._active:
            self.activate(self._active, focus=True)

    def on_host_activated(self, by_click: bool = False) -> None:
        """The main window became active; forward focus to the shown window when appropriate.

        Owned overlays rise with the main window on their own, so they only get focus
        when activation did not come from a click inside Dockyard (taskbar, Alt+Tab).
        Unowned overlays cannot be raised above the foreground window by another
        process, so they are always activated; the foreground hook then puts the main
        window directly beneath them.
        """
        self._fake_nc_active = False
        mw = self._windows.get(self._active) if self._active else None
        if mw is None or self.host.host_minimized() or not w.is_window(mw.hwnd) or not w.is_visible(mw.hwnd):
            return
        if w.is_minimized(mw.hwnd):
            return  # it is minimizing itself (minimize or close button); focusing would restore it
        if w.get_foreground_window() != self.host.host_hwnd():
            return  # a dialog or another app took over in the meantime
        if mw.unowned or not by_click:
            mw.focus()

    # ------------------------------------------------------------------ events

    def _handle_gone(self, mw: ManagedWindow) -> None:
        with self._lock:
            if self._windows.get(mw.app_id) is not mw:
                return
            del self._windows[mw.app_id]
        self.events.unwatch(mw.hwnd)
        log.info("Managed window %s %#x was closed by its app", mw.name, mw.hwnd)
        if self._active == mw.app_id:
            self._active = None
            self.active_changed.emit(None)
        self._save_session()
        self.window_closed.emit(mw.app_id)

    def _on_destroyed(self, hwnd: int) -> None:
        mw = self._by_hwnd(hwnd)
        if mw is not None and not w.is_window(hwnd):
            self._handle_gone(mw)

    def _on_shown(self, hwnd: int) -> None:
        mw = self._by_hwnd(hwnd)
        if mw is None or self._shutting_down or mw.app_id == self._active:
            return
        if w.is_visible(hwnd) and not self.host.host_minimized():
            log.info("%s showed its own window; switching to it", mw.name)
            self.window_wants_focus.emit(mw.app_id)

    def _on_hidden(self, hwnd: int) -> None:
        mw = self._by_hwnd(hwnd)
        if mw is None or self._shutting_down or mw.app_id != self._active or self.host.host_minimized():
            return
        closing = self._close_intended(mw)
        # Closing a window hides it right before destroying it; wait to tell the two apart.
        QTimer.singleShot(300, lambda: self._confirm_hidden_by_app(mw, closing))

    def _confirm_hidden_by_app(self, mw: ManagedWindow, closing: bool) -> None:
        if self._windows.get(mw.app_id) is not mw or mw.app_id != self._active:
            return
        if self._shutting_down or self.host.host_minimized():
            return
        if not w.is_window(mw.hwnd):
            self._handle_gone(mw)
        elif closing:
            self._finish_close_to_background(mw)
        elif not w.is_visible(mw.hwnd):
            log.info("%s hid its own window", mw.name)
            self._active = None
            self.active_changed.emit(None)
            self.window_hidden_by_app.emit(mw.app_id)

    def _on_minimize_started(self, hwnd: int) -> None:
        mw = self._by_hwnd(hwnd)
        if mw is None or mw.app_id != self._active or self._shutting_down:
            return
        if self._close_intended(mw):
            # Apps that keep running in the background (Ferdium, chat clients) minimize on close.
            QTimer.singleShot(CLOSE_SETTLE_MS, lambda: self._finish_close_to_background(mw))
        elif not mw.embedded:
            self.host_minimize_requested.emit()

    def _close_intended(self, mw: ManagedWindow) -> bool:
        """Whether the user just pressed the window's close button (or Alt+F4) rather than minimize.

        Called while the app reacts to the input, so the cursor is still on the button it clicked.
        Apps with a native caption answer WM_NCHITTEST with HTCLOSE; apps that draw their own
        title bar answer HTCLIENT, so the position of the click decides.
        """
        if w.is_key_down(w.VK_F4) and w.is_key_down(w.VK_MENU):
            return True
        pos = w.get_cursor_pos()
        if pos is None:
            return False
        try:
            left, top, right, bottom = self.host.content_rect()
            scale = w.get_window_dpi(self.host.host_hwnd()) / 96
        except w.Win32Error:
            return False
        x, y = pos
        if not (left <= x < right and top <= y < bottom):
            return False
        hit = w.hit_test(mw.hwnd, x, y)
        if hit == w.HTCLOSE:
            return True
        if hit in (w.HTMINBUTTON, w.HTMAXBUTTON):
            return False
        zone_w, zone_h = CLOSE_BUTTON_ZONE
        return x >= right - zone_w * scale and y < top + zone_h * scale

    def _finish_close_to_background(self, mw: ManagedWindow) -> None:
        """The user closed the window but the app only minimized or hid it: give it back in that state."""
        if self._windows.get(mw.app_id) is not mw or self._shutting_down:
            return
        if not w.is_window(mw.hwnd):
            self._handle_gone(mw)
            return
        if w.is_visible(mw.hwnd) and not w.is_minimized(mw.hwnd):
            return  # the app did not go away after all (e.g. it asked to save changes)
        end_state = "minimized" if w.is_visible(mw.hwnd) else "hidden"
        with self._lock:
            del self._windows[mw.app_id]
        self.events.unwatch(mw.hwnd)
        log.info("%s was closed from Dockyard and keeps running in the background (%s)", mw.name, end_state)
        if self._active == mw.app_id:
            self._active = None
            self.active_changed.emit(None)
        errors = mw.restore(end_state)
        if errors and w.is_window(mw.hwnd):
            with self._lock:
                self._windows[mw.app_id] = mw  # keep it in the session so the exit restore retries
        self._save_session()
        self.window_closed_to_background.emit(mw.app_id)

    def _on_foreground(self, hwnd: int) -> None:
        """Keep the main window directly under an activated overlay window and its title bar looking active."""
        if self._shutting_down:
            return
        host = self.host.host_hwnd()
        mw = self._by_hwnd(hwnd)
        if mw is not None and not mw.embedded:
            try:
                w.place_below(host, hwnd)
            except w.Win32Error:
                pass
            if not self._fake_nc_active:
                w.set_nc_active(host, True)
                self._fake_nc_active = True
        elif self._fake_nc_active:
            w.set_nc_active(host, False)
            self._fake_nc_active = False

    def _poll_windows(self) -> None:
        """Backup for missed destroy events, plus title tracking for tooltips."""
        for mw in list(self._windows.values()):
            if not w.is_window(mw.hwnd):
                self._handle_gone(mw)
                continue
            title = w.get_window_text(mw.hwnd)
            if title and title != mw.title:
                mw.title = title
                self.title_changed.emit(mw.app_id, title)

    # ------------------------------------------------------------------ session / shutdown

    def session_entries(self) -> list[dict]:
        """Crash-recovery data for every managed window."""
        with self._lock:
            return [mw.session_entry() for mw in self._windows.values() if mw.original is not None]

    def _save_session(self) -> None:
        if self.session_saver is not None:
            try:
                self.session_saver(self.session_entries())
            except Exception:  # noqa: BLE001 - persistence must not break window handling
                log.exception("Saving the crash-recovery session failed")

    def restore_all(self, save: bool = True) -> int:
        """Give every window back. Safe to call repeatedly and from any thread.

        Returns the number of windows that could not be fully restored.
        """
        with self._lock:
            self._shutting_down = True
            self._active = None
            failures: dict[str, ManagedWindow] = {}
            for app_id, mw in list(self._windows.items()):
                try:
                    errors = mw.restore()
                except Exception:  # noqa: BLE001 - keep restoring the others
                    log.exception("Restoring %s crashed", mw.name)
                    errors = [w.Win32Error("restore", 0, mw.hwnd)]
                if errors and w.is_window(mw.hwnd):
                    failures[app_id] = mw
            self._windows = failures
            if failures:
                log.error("%d window(s) could not be fully restored; kept for the next start", len(failures))
            if save:
                self._save_session()
            return len(failures)

    def resume(self) -> None:
        """Accept windows again after :meth:`restore_all` (e.g. a cancelled restart)."""
        self._shutting_down = False

    def shutdown(self) -> None:
        """Restore everything and remove hooks (UI thread only)."""
        self.restore_all()
        self._poll.stop()
        self.events.stop()

    @staticmethod
    def recover_session(entries: list[dict]) -> tuple[list[str], list[dict]]:
        """Restore windows left behind by a crash. Returns (restored names, entries still pending)."""
        restored: list[str] = []
        pending: list[dict] = []
        for entry in entries:
            mw = ManagedWindow.from_session(entry)
            if mw is None:
                continue
            errors = mw.restore()
            if errors and w.is_window(mw.hwnd):
                pending.append(entry)
            else:
                restored.append(entry.get("title") or mw.name)
        if restored:
            log.info("Recovered %d window(s) from a previous crash: %s", len(restored), restored)
        return restored, pending
