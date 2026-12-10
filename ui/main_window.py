"""Main window: workspace bar, app sidebar and the content area managed windows cover."""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import time
from ctypes import wintypes
from typing import Optional

from PySide6.QtCore import QByteArray, QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QColorDialog,
    QDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QStatusBar,
    QVBoxLayout,
    QWidget,
)

from core import app_paths
from core import win32_utils as w
from core.window_manager import (
    ELEVATED_MESSAGE,
    EMBED_WARNING,
    UWP_WARNING,
    ManageError,
    WindowManager,
    find_reattach_candidates,
)
from core.workspace import ConfigStore, SavedApp, Workspace, new_id
from ui import icons, theme
from ui.settings_dialog import SettingsDialog
from ui.sidebar import AppSidebar, WorkspaceBar
from ui.window_picker import WindowPicker
from ui.workers import run_async

log = logging.getLogger(__name__)

WM_ACTIVATE = 0x0006
WM_ENDSESSION = 0x0016
WM_MOVING = 0x0216
WM_EXITSIZEMOVE = 0x0232
WM_DPICHANGED = 0x02E0
WA_INACTIVE = 0
WA_CLICKACTIVE = 2
LAUNCH_TIMEOUT_S = 30


class ContentArea(QWidget):
    """Native child window that managed windows cover (overlay) or live in (embed).

    While no window covers it, it shows an empty state: glyph, heading, explanation and
    an optional action button.
    """

    action_clicked = Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        self.setAttribute(Qt.WidgetAttribute.WA_DontCreateNativeAncestors)
        self._message = ""
        self._glyph = ""

        self._icon = QLabel()
        self._icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._title = QLabel()
        self._title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._title.setStyleSheet(f"color:{theme.TEXT}; font-size:17px; font-weight:600;")
        self._body = QLabel()
        self._body.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._body.setWordWrap(True)
        self._body.setMaximumWidth(440)
        self._body.setStyleSheet(f"color:{theme.TEXT_MUTED}; font-size:13px;")
        self._action = QPushButton()
        theme.make_primary(self._action)
        self._action.setCursor(Qt.CursorShape.PointingHandCursor)
        self._action.clicked.connect(self.action_clicked)

        layout = QVBoxLayout(self)
        layout.addStretch(1)
        layout.addWidget(self._icon, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addSpacing(10)
        layout.addWidget(self._title, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addSpacing(2)
        body_row = QHBoxLayout()  # centred via stretches: an aligned item would not grow to its wrapped height
        body_row.addStretch(1)
        body_row.addWidget(self._body, 10)
        body_row.addStretch(1)
        layout.addLayout(body_row)
        layout.addSpacing(14)
        layout.addWidget(self._action, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addStretch(1)
        self.set_state("", "")

    def set_state(self, title: str, body: str, glyph: str = "", action: str = "") -> None:
        """Empty-state content; an empty ``title`` hides it (a window covers the area)."""
        self._message = f"{title}\n\n{body}" if title else ""
        visible = bool(title)
        if glyph != self._glyph:
            self._glyph = glyph
            self._icon.setPixmap(icons.glyph_pixmap(glyph, 56, "#4b515c") if glyph else QPixmap())
        self._icon.setVisible(visible and bool(glyph))
        self._title.setText(title)
        self._title.setVisible(visible)
        self._body.setText(body)
        self._body.setVisible(visible and bool(body))
        self._action.setText(action)
        self._action.setVisible(visible and bool(action))

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt override
        """Background behind the empty state."""
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(theme.BG_CONTENT))


class MainWindow(QMainWindow):
    """Dockyard's main window; implements the WindowManager host protocol."""

    def __init__(self, config: ConfigStore, recovered: Optional[list[str]] = None, force_reattach: bool = False) -> None:
        super().__init__()
        self.config = config
        # Created first: creating native handles below already delivers move/resize events.
        self.manager = WindowManager(
            self, session_saver=self._save_session, clip_oversized=config.settings.clip_oversized, parent=self
        )
        self._images: dict[str, QImage] = {}
        self._note: Optional[tuple[str, str]] = None  # (heading, explanation) shown instead of the default empty state
        self._closing = False
        self._launch_deadlines: dict[str, float] = {}
        self._launch_check_running = False
        self._elevated = w.is_current_process_elevated()

        self.setWindowTitle(app_paths.APP_NAME)
        self.setMinimumSize(640, 420)
        self.resize(1280, 820)
        if config.main_geometry:
            self.restoreGeometry(QByteArray.fromBase64(config.main_geometry.encode()))

        self.workspace_bar = WorkspaceBar()
        self.sidebar = AppSidebar()
        self.content = ContentArea()
        central = QWidget()
        layout = QHBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.workspace_bar)
        layout.addWidget(self.sidebar)
        layout.addWidget(self.content, 1)
        self.setCentralWidget(central)
        status = QStatusBar()
        status.setSizeGripEnabled(False)
        self._summary = QLabel()
        status.addPermanentWidget(self._summary)
        self.setStatusBar(status)
        self.content.action_clicked.connect(self.add_window)

        self.winId()  # native handles must exist before the manager uses them
        self.content.winId()
        self.content.installEventFilter(self)

        self.manager.active_changed.connect(self._on_active_changed)
        self.manager.window_closed.connect(self._on_window_closed)
        self.manager.window_closed_to_background.connect(self._on_window_closed_to_background)
        self.manager.window_hidden_by_app.connect(self._on_hidden_by_app)
        self.manager.window_wants_focus.connect(self._on_wants_focus)
        self.manager.host_minimize_requested.connect(self.showMinimized)
        self.manager.title_changed.connect(self._on_title_changed)
        self.manager.status.connect(lambda text: self.statusBar().showMessage(text, 10000))

        self.workspace_bar.workspace_selected.connect(self._switch_workspace)
        self.workspace_bar.add_requested.connect(self._add_workspace)
        self.workspace_bar.rename_requested.connect(self._rename_workspace)
        self.workspace_bar.color_requested.connect(self._recolor_workspace)
        self.workspace_bar.delete_requested.connect(self._delete_workspace)
        self.sidebar.app_clicked.connect(self._on_app_clicked)
        self.sidebar.add_requested.connect(self.add_window)
        self.sidebar.settings_requested.connect(self._open_settings)
        self.sidebar.rename_requested.connect(self._rename_app)
        self.sidebar.move_requested.connect(self._move_app)
        self.sidebar.remove_requested.connect(self._remove_app)
        self.sidebar.reload_icon_requested.connect(self._reload_icon)
        self.sidebar.embed_toggled.connect(self._toggle_embed)

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(800)
        self._save_timer.timeout.connect(self.config.save)
        self._launch_timer = QTimer(self)
        self._launch_timer.setInterval(1000)
        self._launch_timer.timeout.connect(self._check_launched)

        self.current_ws: Workspace = config.workspace(config.last_active_workspace) or config.workspaces[0]
        self._load_icons()
        self._rebuild()
        QTimer.singleShot(300, lambda: self._startup(recovered or [], force_reattach))

    # ------------------------------------------------------------------ host protocol

    def host_hwnd(self) -> int:
        """HWND of the main window."""
        return int(self.winId())

    def content_hwnd(self) -> int:
        """HWND of the content area."""
        return int(self.content.winId())

    def content_rect(self) -> tuple[int, int, int, int]:
        """Content area in physical screen pixels (GetWindowRect of the native widget is DPI-exact)."""
        return w.get_window_rect(self.content_hwnd())

    def host_minimized(self) -> bool:
        """Whether the main window is minimized."""
        return self.isMinimized()

    # ------------------------------------------------------------------ persistence

    def _save_session(self, entries: list[dict]) -> None:
        """Crash-recovery data is written immediately, before any window is modified."""
        self.config.active_session = entries
        self.config.save()

    def _schedule_save(self) -> None:
        self._save_timer.start()

    def emergency_restore(self) -> None:
        """Give every window back (crash hooks, console close, session end)."""
        self.manager.restore_all(save=True)

    # ------------------------------------------------------------------ startup

    def _startup(self, recovered: list[str], force_reattach: bool) -> None:
        if recovered:
            self.statusBar().showMessage(
                f"Restored {len(recovered)} window(s) left behind by a previous crash.", 15000
            )
        mode = "always" if force_reattach else self.config.settings.reattach_on_startup
        apps = [app for _, app in self.config.all_apps()]
        if mode != "never" and apps:
            exclude = self.manager.managed_hwnds()
            run_async(lambda: find_reattach_candidates(apps, exclude), lambda m: self._on_startup_matches(m, mode))
        else:
            self._show_current_workspace(focus=False)

    def _on_startup_matches(self, matches: dict, mode: str) -> None:
        used: set[int] = set()
        plan: list[tuple[SavedApp, w.WindowInfo]] = []
        for _, app in self.config.all_apps():
            if self.manager.is_attached(app.id):
                continue
            candidates = [c for c in matches.get(app.id, []) if c.hwnd not in used]
            if candidates:
                plan.append((app, candidates[0]))
                used.add(candidates[0].hwnd)
        if plan and mode == "ask":
            names = "\n".join(f"•  {app.display_name}  —  {info.title}" for app, info in plan)
            answer = QMessageBox.question(
                self, "Re-attach windows",
                f"These apps from your workspaces are running:\n\n{names}\n\nAttach their windows to Dockyard now?",
            )
            if answer != QMessageBox.StandardButton.Yes:
                plan = []
        for app, info in plan:
            self._attach(app, info, quiet=True)
        self._rebuild()
        self._show_current_workspace()

    # ------------------------------------------------------------------ UI refresh

    def _rebuild(self) -> None:
        """Rebuild both bars for the current workspace."""
        self.workspace_bar.set_workspaces(self.config.workspaces, self.current_ws.id)
        others = [ws for ws in self.config.workspaces if ws is not self.current_ws]
        attached = {a.id for a in self.current_ws.apps if self.manager.is_attached(a.id)}
        titles = {a.id: self.manager.get(a.id).title for a in self.current_ws.apps if self.manager.get(a.id)}
        self.sidebar.set_apps(self.current_ws.apps, self._images, attached, self.manager.active_id, others, titles)
        self._update_message()
        self._update_title()

    def _refresh_app(self, app_id: str) -> None:
        ws, app = self.config.find_app(app_id)
        if ws is self.current_ws and app is not None:
            mw = self.manager.get(app_id)
            self.sidebar.update_app(app, mw is not None, mw.title if mw else app.last_title, self._images.get(app_id))

    def _update_message(self) -> None:
        apps = self.current_ws.apps
        if self._note:
            self.content.set_state(*self._note, glyph=theme.GLYPH_HIDDEN)
        elif not apps:
            self.content.set_state(
                f"{self.current_ws.name} is empty",
                "Add a running app and its window will live here instead of on the taskbar.",
                glyph=theme.GLYPH_APPS, action="Add a window",
            )
        elif self.manager.active_id is None:
            if any(self.manager.is_attached(a.id) for a in apps):
                body = "Click an icon in the sidebar to show its window here."
            else:
                body = "None of these apps are attached yet. Click an icon to find its window or start the app."
            self.content.set_state("Pick an app", body, glyph=theme.GLYPH_WINDOW)
        else:
            self.content.set_state("", "")
        attached = sum(1 for a in apps if self.manager.is_attached(a.id))
        summary = f"{self.current_ws.name}  ·  {len(apps)} app{'s' if len(apps) != 1 else ''}"
        if apps and attached < len(apps):
            summary += f"  ·  {len(apps) - attached} not attached"
        if self._elevated:
            summary += "  ·  Administrator"
        self._summary.setText(summary)

    def _update_title(self) -> None:
        parts = [app_paths.APP_NAME, self.current_ws.name]
        mw = self.manager.get(self.manager.active_id) if self.manager.active_id else None
        if mw is not None and mw.title:
            parts.append(mw.title)
        self.setWindowTitle(" – ".join(parts))

    def _load_icons(self) -> None:
        for _, app in self.config.all_apps():
            image = icons.load_cached(app.id)
            if image is not None:
                self._images[app.id] = image
            elif app.exe_path:
                exe = app.exe_path
                run_async(lambda e=exe: icons.load_window_icon(0, e), lambda img, i=app.id: self._set_icon(i, img))

    def _set_icon(self, app_id: str, image: Optional[QImage]) -> None:
        if image is None or image.isNull():
            return
        self._images[app_id] = image
        icons.save_cached(app_id, image)
        self._refresh_app(app_id)

    # ------------------------------------------------------------------ attaching

    def _attach(self, app: SavedApp, info: w.WindowInfo, image: Optional[QImage] = None, quiet: bool = False) -> bool:
        """Hand a window to the manager for ``app``; falls back from embed to overlay mode."""
        try:
            self.manager.attach(app.id, info, embed=app.embed)
        except ManageError as exc:
            if app.embed and w.is_window(info.hwnd):
                try:
                    self.manager.attach(app.id, info, embed=False)
                except ManageError:
                    pass
                else:
                    app.embed = False
                    self.statusBar().showMessage(f"Embed mode failed for “{app.display_name}”; using overlay mode.", 10000)
            if not self.manager.is_attached(app.id):
                if quiet:
                    self.statusBar().showMessage(str(exc), 15000)
                else:
                    QMessageBox.warning(self, "Cannot manage this window", str(exc))
                return False
        app.last_title = info.title
        if info.exe_path:
            app.exe_path = info.exe_path
            app.process_name = info.process_name or app.process_name
        if image is not None:
            self._set_icon(app.id, image)
        else:
            hwnd, exe = info.hwnd, info.exe_path
            run_async(lambda: icons.load_window_icon(hwnd, exe), lambda img, i=app.id: self._set_icon(i, img))
        self._schedule_save()
        return True

    def _confirm_warnings(self, info: w.WindowInfo, embed: bool) -> Optional[bool]:
        """Show elevation/UWP/embed warnings. Returns the embed choice, or None to cancel."""
        name = info.process_name or info.title
        if info.elevated and not w.is_current_process_elevated():
            QMessageBox.warning(self, "Administrator window", ELEVATED_MESSAGE.format(name=name))
            return None
        if info.is_uwp:
            answer = QMessageBox.question(self, "Windows Store app", UWP_WARNING.format(name=name) + "\n\nAdd it anyway?")
            if answer != QMessageBox.StandardButton.Yes:
                return None
        if embed:
            answer = QMessageBox.question(self, "Embed mode (experimental)", EMBED_WARNING + "\n\nUse embed mode?")
            embed = answer == QMessageBox.StandardButton.Yes
        return embed

    def add_window(self) -> None:
        """Open the picker and add the chosen window to the current workspace."""
        picker = WindowPicker(self, self.manager.managed_hwnds())
        if picker.exec() != QDialog.DialogCode.Accepted or picker.selected() is None:
            return
        info, image = picker.selected()
        embed = self._confirm_warnings(info, picker.embed_requested())
        if embed is None:
            return
        if not w.is_window(info.hwnd):
            QMessageBox.warning(self, "Window closed", "That window was closed in the meantime.")
            return
        app = SavedApp(
            id=new_id(),
            exe_path=info.exe_path,
            process_name=info.process_name,
            title_pattern=w.suggest_title_pattern(info.title, exact_fallback=info.is_uwp),
            embed=embed,
            last_title=info.title,
        )
        if self._attach(app, info, image):
            self.current_ws.apps.append(app)
            self._note = None
            self.config.save()
            self._rebuild()
            self.manager.activate(app.id)

    def _on_app_clicked(self, app_id: str) -> None:
        if self.manager.is_attached(app_id):
            self._note = None
            self.manager.activate(app_id)
            return
        self.sidebar.set_active(self.manager.active_id)
        _, app = self.config.find_app(app_id)
        if app is None:
            return
        self.statusBar().showMessage(f"Looking for a “{app.display_name}” window…", 5000)
        exclude = self.manager.managed_hwnds()
        run_async(
            lambda: find_reattach_candidates([app], exclude),
            lambda matches: self._on_reattach_candidates(app_id, matches.get(app_id, [])),
        )

    def _on_reattach_candidates(self, app_id: str, candidates: list[w.WindowInfo]) -> None:
        _, app = self.config.find_app(app_id)
        if app is None:
            return
        info: Optional[w.WindowInfo] = None
        if len(candidates) == 1:
            info = candidates[0]
        elif len(candidates) > 1:
            picker = WindowPicker(
                self, self.manager.managed_hwnds(), exe_filter=app.exe_path,
                title=f"Choose the “{app.display_name}” window", show_embed_option=False,
            )
            if picker.exec() != QDialog.DialogCode.Accepted or picker.selected() is None:
                return
            info = picker.selected()[0]
        if info is not None:
            if self._confirm_warnings(info, False) is None:
                return
            if self._attach(app, info):
                self._note = None
                self._rebuild()
                self._activate_in_its_workspace(app_id)
            return
        if app.exe_path and os.path.exists(app.exe_path):
            answer = QMessageBox.question(self, "Start app", f"“{app.display_name}” is not running. Start it now?")
            if answer == QMessageBox.StandardButton.Yes:
                self._launch(app)
        else:
            QMessageBox.information(
                self, "App not found",
                f"No window of “{app.display_name}” is open and its program could not be found.\n{app.exe_path}",
            )

    def _launch(self, app: SavedApp) -> None:
        """Start an app without blocking and watch for its window."""
        try:
            subprocess.Popen([app.exe_path], cwd=os.path.dirname(app.exe_path), close_fds=True)
        except OSError:
            try:
                os.startfile(app.exe_path)  # noqa: S606 - user-chosen program
            except OSError as exc:
                QMessageBox.warning(self, "Could not start app", f"Starting “{app.display_name}” failed: {exc}")
                return
        self._launch_deadlines[app.id] = time.time() + LAUNCH_TIMEOUT_S
        self._launch_timer.start()
        self.statusBar().showMessage(f"Starting “{app.display_name}”…", 10000)

    def _check_launched(self) -> None:
        now = time.time()
        for app_id, deadline in list(self._launch_deadlines.items()):
            if now > deadline:
                del self._launch_deadlines[app_id]
                _, app = self.config.find_app(app_id)
                self.statusBar().showMessage(f"“{app.display_name if app else app_id}” did not open a window.", 10000)
        if not self._launch_deadlines:
            self._launch_timer.stop()
            return
        if self._launch_check_running:
            return
        apps = [app for _, app in self.config.all_apps() if app.id in self._launch_deadlines]
        exclude = self.manager.managed_hwnds()
        self._launch_check_running = True
        run_async(lambda: find_reattach_candidates(apps, exclude), self._on_launch_matches, self._on_launch_failed)

    def _on_launch_failed(self, _message: str) -> None:
        self._launch_check_running = False

    def _on_launch_matches(self, matches: dict) -> None:
        self._launch_check_running = False
        for app_id, candidates in matches.items():
            if candidates and app_id in self._launch_deadlines:
                del self._launch_deadlines[app_id]
                _, app = self.config.find_app(app_id)
                if app is not None and self._attach(app, candidates[0]):
                    self._rebuild()
                    self._activate_in_its_workspace(app_id)

    def _activate_in_its_workspace(self, app_id: str) -> None:
        ws, _ = self.config.find_app(app_id)
        if ws is None:
            return
        if ws is self.current_ws:
            self.manager.activate(app_id)
        else:
            self._switch_workspace(ws.id, preferred=app_id)

    # ------------------------------------------------------------------ app context menu

    def _rename_app(self, app_id: str) -> None:
        _, app = self.config.find_app(app_id)
        if app is None:
            return
        name, ok = QInputDialog.getText(self, "Rename", "Name shown in Dockyard:", text=app.display_name)
        if ok:
            app.custom_name = name.strip()
            self._refresh_app(app_id)
            self.config.save()

    def _move_app(self, app_id: str, ws_id: str) -> None:
        if self.config.move_app(app_id, ws_id):
            self.config.save()
            self._rebuild()
            self._show_current_workspace()

    def _remove_app(self, app_id: str) -> None:
        self._launch_deadlines.pop(app_id, None)
        errors = self.manager.release(app_id)
        if errors:
            QMessageBox.warning(self, "Restore incomplete", f"Windows reported an error while restoring the window:\n{errors[0]}")
        self.config.remove_app(app_id)
        icons.delete_cached(app_id)
        self._images.pop(app_id, None)
        self.config.save()
        self._rebuild()
        self._show_current_workspace()

    def _reload_icon(self, app_id: str) -> None:
        _, app = self.config.find_app(app_id)
        if app is None:
            return
        mw = self.manager.get(app_id)
        hwnd, exe = (mw.hwnd if mw else 0), app.exe_path
        run_async(lambda: icons.load_window_icon(hwnd, exe), lambda img: self._set_icon(app_id, img))

    def _toggle_embed(self, app_id: str, enabled: bool) -> None:
        _, app = self.config.find_app(app_id)
        if app is None:
            return
        if enabled:
            answer = QMessageBox.question(self, "Embed mode (experimental)", EMBED_WARNING + "\n\nEnable embed mode?")
            if answer != QMessageBox.StandardButton.Yes:
                return
        app.embed = enabled
        if self.manager.is_attached(app_id):
            try:
                self.manager.set_embed(app_id, enabled)
            except ManageError as exc:
                app.embed = False
                QMessageBox.warning(self, "Embed mode", str(exc))
        self.config.save()
        self._refresh_app(app_id)

    # ------------------------------------------------------------------ workspaces

    def _switch_workspace(self, ws_id: str, preferred: Optional[str] = None) -> None:
        ws = self.config.workspace(ws_id)
        if ws is None:
            return
        self.current_ws = ws
        self.config.last_active_workspace = ws.id
        self._note = None
        self._rebuild()
        self._show_current_workspace(preferred)
        self._schedule_save()

    def _show_current_workspace(self, preferred: Optional[str] = None, focus: bool = True) -> None:
        """Hide other workspaces' windows and show the last active window of this one."""
        ids = [a.id for a in self.current_ws.apps]
        self.manager.show_workspace(ids, preferred or self.current_ws.last_active_app, focus=focus)
        self.sidebar.set_active(self.manager.active_id)
        self._update_message()
        self._update_title()

    def _add_workspace(self) -> None:
        name, ok = QInputDialog.getText(self, "Add workspace", "Name:", text=f"Workspace {len(self.config.workspaces) + 1}")
        if ok and name.strip():
            ws = self.config.add_workspace(name.strip())
            self.config.save()
            self._switch_workspace(ws.id)

    def _rename_workspace(self, ws_id: str) -> None:
        ws = self.config.workspace(ws_id)
        if ws is None:
            return
        name, ok = QInputDialog.getText(self, "Rename workspace", "Name:", text=ws.name)
        if ok and name.strip():
            ws.name = name.strip()
            self.config.save()
            self._rebuild()

    def _recolor_workspace(self, ws_id: str) -> None:
        ws = self.config.workspace(ws_id)
        if ws is None:
            return
        color = QColorDialog.getColor(QColor(ws.color), self, "Workspace color")
        if color.isValid():
            ws.color = color.name()
            self.config.save()
            self._rebuild()

    def _delete_workspace(self, ws_id: str) -> None:
        ws = self.config.workspace(ws_id)
        if ws is None or len(self.config.workspaces) <= 1:
            return
        detail = f"\n\nIts {len(ws.apps)} window(s) will be given back to the desktop." if ws.apps else ""
        if QMessageBox.question(self, "Delete workspace", f"Delete “{ws.name}”?{detail}") != QMessageBox.StandardButton.Yes:
            return
        for app in list(ws.apps):
            self.manager.release(app.id)
            icons.delete_cached(app.id)
            self._images.pop(app.id, None)
        self.config.remove_workspace(ws_id)
        self.config.save()
        if ws is self.current_ws:
            self._switch_workspace(self.config.workspaces[0].id)
        else:
            self._rebuild()

    # ------------------------------------------------------------------ settings / elevation

    def _open_settings(self) -> None:
        dialog = SettingsDialog(self.config.settings, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        dialog.apply_to(self.config.settings)
        self.manager.clip_oversized = self.config.settings.clip_oversized
        self.config.save()
        if dialog.restart_as_admin_requested:
            self._restart_as_admin()

    def _restart_as_admin(self) -> None:
        answer = QMessageBox.question(
            self, "Restart as administrator",
            "Dockyard will give all windows back, restart as administrator (Windows will ask for permission) "
            "and then re-attach them. Continue?",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.manager.restore_all(save=True)
        script = os.path.abspath(sys.argv[0])
        params = subprocess.list2cmdline([script, "--reattach"])
        if w.relaunch_as_admin(sys.executable, params, os.path.dirname(script)):
            self._closing = True
            self.config.main_geometry = bytes(self.saveGeometry().toBase64()).decode()
            self.config.save()
            QApplication.quit()
            return
        self.manager.resume()
        self.statusBar().showMessage("Restart as administrator was cancelled; re-attaching windows.", 10000)
        self._startup([], force_reattach=True)

    # ------------------------------------------------------------------ manager signals

    def _on_active_changed(self, app_id: Optional[str]) -> None:
        self.sidebar.set_active(app_id)
        if app_id and self.current_ws.find_app(app_id):
            self.current_ws.last_active_app = app_id
            self.config.last_active_app = app_id
            self._note = None
            self._schedule_save()
        self._update_message()
        self._update_title()

    def _on_window_closed(self, app_id: str) -> None:
        self._forget_closed_app(app_id, "")

    def _on_window_closed_to_background(self, app_id: str) -> None:
        self._forget_closed_app(app_id, " It keeps running in the background; add it again with + to bring it back.")

    def _forget_closed_app(self, app_id: str, detail: str) -> None:
        ws, app = self.config.find_app(app_id)
        name = app.display_name if app else "The window"
        self.config.remove_app(app_id)
        icons.delete_cached(app_id)
        self._images.pop(app_id, None)
        self.config.save()
        if ws is self.current_ws:
            self._note = None
            self._rebuild()
        where = ws.name if ws else "its workspace"
        self.statusBar().showMessage(f"“{name}” was closed and removed from {where}.{detail}", 15000)

    def _on_hidden_by_app(self, app_id: str) -> None:
        _, app = self.config.find_app(app_id)
        name = app.display_name if app else "The app"
        self._note = (
            f"{name} is hidden",
            "It hid its own window, for example by going to the system tray. Click its icon to show it again.",
        )
        self.sidebar.set_active(None)
        self._update_message()

    def _on_wants_focus(self, app_id: str) -> None:
        self._activate_in_its_workspace(app_id)

    def _on_title_changed(self, app_id: str, title: str) -> None:
        _, app = self.config.find_app(app_id)
        if app is not None:
            app.last_title = title
            self._refresh_app(app_id)
        if app_id == self.manager.active_id:
            self._update_title()

    # ------------------------------------------------------------------ geometry / native events

    def moveEvent(self, event) -> None:  # noqa: N802 - Qt override
        """Keep the shown window on top of the content area."""
        super().moveEvent(event)
        self.manager.sync_geometry()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt override
        """Keep the shown window the size of the content area."""
        super().resizeEvent(event)
        self.manager.sync_geometry()

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt override
        """The content area itself moved or resized (layout changes, DPI changes)."""
        if obj is self.content and event.type() in (QEvent.Type.Resize, QEvent.Type.Move):
            self.manager.sync_geometry()
        return super().eventFilter(obj, event)

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt override
        """Hide the shown window when minimized and show it again when restored."""
        if event.type() == QEvent.Type.WindowStateChange:
            if self.isMinimized():
                self.manager.on_host_minimized()
            elif event.oldState() & Qt.WindowState.WindowMinimized:
                QTimer.singleShot(0, self.manager.on_host_restored)
        super().changeEvent(event)

    def nativeEvent(self, event_type, message):  # noqa: N802 - Qt override
        """WM_MOVING for lag-free tracking, WM_ACTIVATE for focus forwarding, WM_ENDSESSION for restore."""
        try:
            if bytes(event_type) == b"windows_generic_MSG":
                msg = wintypes.MSG.from_address(int(message))
                if msg.message == WM_MOVING and msg.lParam:
                    self.manager.sync_geometry(w.RECT.from_address(msg.lParam).as_tuple())
                elif msg.message in (WM_EXITSIZEMOVE,):
                    self.manager.sync_geometry()
                elif msg.message == WM_ACTIVATE:
                    state, minimized = msg.wParam & 0xFFFF, (msg.wParam >> 16) & 0xFFFF
                    if state != WA_INACTIVE and not minimized:
                        self._schedule_activation(by_click=state == WA_CLICKACTIVE)
                elif msg.message == WM_DPICHANGED:
                    for delay in (50, 400):
                        QTimer.singleShot(delay, self.manager.sync_geometry)
                elif msg.message == WM_ENDSESSION and msg.wParam:
                    log.info("Windows session is ending; restoring windows")
                    self.emergency_restore()
        except Exception:  # noqa: BLE001 - never let a native event handler raise
            log.exception("nativeEvent failed")
        return super().nativeEvent(event_type, message)

    def _schedule_activation(self, by_click: bool) -> None:
        # A click is processed first (it may switch apps); then focus goes to whatever is shown.
        delay = 350 if by_click else 0

        def forward() -> None:
            if QApplication.activePopupWidget() is None and QApplication.activeModalWidget() is None:
                self.manager.on_host_activated(by_click=by_click)

        QTimer.singleShot(delay, forward)

    # ------------------------------------------------------------------ shutdown

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt override
        """Give every window back before the main window (their owner) is destroyed."""
        if not self._closing:
            self._closing = True
            self._launch_timer.stop()
            self.config.main_geometry = bytes(self.saveGeometry().toBase64()).decode()
            self.manager.shutdown()
            self.config.active_session = self.manager.session_entries()
            self.config.save()
            log.info("Main window closed; %d window(s) left in the session", len(self.config.active_session))
        super().closeEvent(event)
