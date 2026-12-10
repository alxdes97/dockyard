"""Left-hand bars: the workspace switcher and the per-workspace app icons."""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QPoint, QSize, Qt, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QFrame, QMenu, QToolButton, QVBoxLayout, QWidget, QScrollArea

from core.workspace import SavedApp, Workspace
from ui import icons

WORKSPACE_BAR_WIDTH = 56
APP_BAR_WIDTH = 60

STYLE = """
QFrame#WorkspaceBar { background: #16181d; border-right: 1px solid #0d0e11; }
QFrame#AppBar { background: #1e2127; border-right: 1px solid #111317; }
QToolButton { border: none; border-radius: 10px; padding: 4px; background: transparent; }
QToolButton:hover { background: #2c313a; }
QToolButton:checked { background: #353b45; }
QToolButton#WorkspaceButton:checked { background: transparent; border: 2px solid #e6e6e6; }
QScrollArea { background: transparent; border: none; }
QScrollArea > QWidget > QWidget { background: transparent; }
"""


def _button(tooltip: str, icon: QIcon, size: int, icon_size: int, name: str = "") -> QToolButton:
    btn = QToolButton()
    btn.setIcon(icon)
    btn.setIconSize(QSize(icon_size, icon_size))
    btn.setFixedSize(size, size)
    btn.setToolTip(tooltip)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    if name:
        btn.setObjectName(name)
    return btn


class WorkspaceBar(QFrame):
    """Narrow bar with one button per workspace and an "Add workspace" button."""

    workspace_selected = Signal(str)
    add_requested = Signal()
    rename_requested = Signal(str)
    color_requested = Signal(str)
    delete_requested = Signal(str)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("WorkspaceBar")
        self.setFixedWidth(WORKSPACE_BAR_WIDTH)
        self.setStyleSheet(STYLE)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 10, 6, 10)
        layout.setSpacing(8)
        self._list = QVBoxLayout()
        self._list.setSpacing(8)
        layout.addLayout(self._list)
        self._add = _button("Add workspace", icons.plain_icon("+"), 44, 28)
        self._add.clicked.connect(self.add_requested)
        layout.addWidget(self._add, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addStretch(1)
        self._buttons: dict[str, QToolButton] = {}

    def set_workspaces(self, workspaces: list[Workspace], current_id: Optional[str]) -> None:
        """Rebuild the buttons."""
        while self._list.count():
            item = self._list.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._buttons.clear()
        for ws in workspaces:
            btn = _button(ws.name, icons.workspace_icon(ws.name, ws.color), 44, 36, "WorkspaceButton")
            btn.setCheckable(True)
            btn.setChecked(ws.id == current_id)
            btn.clicked.connect(lambda _=False, i=ws.id: self.workspace_selected.emit(i))
            btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            btn.customContextMenuRequested.connect(lambda pos, i=ws.id, b=btn: self._menu(i, b.mapToGlobal(pos)))
            self._list.addWidget(btn, 0, Qt.AlignmentFlag.AlignHCenter)
            self._buttons[ws.id] = btn

    def set_current(self, ws_id: str) -> None:
        """Highlight the current workspace."""
        for i, btn in self._buttons.items():
            btn.setChecked(i == ws_id)

    def _menu(self, ws_id: str, pos: QPoint) -> None:
        menu = QMenu(self)
        menu.addAction("Rename…", lambda: self.rename_requested.emit(ws_id))
        menu.addAction("Change color…", lambda: self.color_requested.emit(ws_id))
        menu.addSeparator()
        delete = menu.addAction("Delete", lambda: self.delete_requested.emit(ws_id))
        delete.setEnabled(len(self._buttons) > 1)
        menu.exec(pos)


class AppSidebar(QFrame):
    """One icon per app in the current workspace, plus "+" and settings at the bottom."""

    app_clicked = Signal(str)
    add_requested = Signal()
    settings_requested = Signal()
    rename_requested = Signal(str)
    move_requested = Signal(str, str)  # app_id, workspace id
    remove_requested = Signal(str)
    reload_icon_requested = Signal(str)
    embed_toggled = Signal(str, bool)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("AppBar")
        self.setFixedWidth(APP_BAR_WIDTH)
        self.setStyleSheet(STYLE)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 10, 0, 10)
        outer.setSpacing(6)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        holder = QWidget()
        self._list = QVBoxLayout(holder)
        self._list.setContentsMargins(6, 0, 6, 0)
        self._list.setSpacing(6)
        self._list.addStretch(1)
        scroll.setWidget(holder)
        outer.addWidget(scroll, 1)

        self._add = _button("Add a window (+)", icons.plain_icon("+"), 48, 30)
        self._add.clicked.connect(self.add_requested)
        self._settings = _button("Settings", icons.plain_icon("⚙"), 48, 28)
        self._settings.clicked.connect(self.settings_requested)
        outer.addWidget(self._add, 0, Qt.AlignmentFlag.AlignHCenter)
        outer.addWidget(self._settings, 0, Qt.AlignmentFlag.AlignHCenter)

        self._buttons: dict[str, QToolButton] = {}
        self._apps: dict[str, SavedApp] = {}
        self._other_workspaces: list[Workspace] = []

    def set_apps(
        self,
        apps: list[SavedApp],
        images: dict,
        attached: set[str],
        active: Optional[str],
        other_workspaces: list[Workspace],
        titles: dict[str, str],
    ) -> None:
        """Rebuild the icon list for a workspace."""
        for btn in self._buttons.values():
            self._list.removeWidget(btn)
            btn.deleteLater()
        self._buttons.clear()
        self._apps = {a.id: a for a in apps}
        self._other_workspaces = other_workspaces
        for index, app in enumerate(apps):
            btn = _button("", icons.app_icon(images.get(app.id), app.id in attached), 48, 32)
            btn.setCheckable(True)
            btn.setChecked(app.id == active)
            btn.clicked.connect(lambda _=False, i=app.id: self.app_clicked.emit(i))
            btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            btn.customContextMenuRequested.connect(lambda pos, i=app.id, b=btn: self._menu(i, b.mapToGlobal(pos)))
            self._list.insertWidget(index, btn, 0, Qt.AlignmentFlag.AlignHCenter)
            self._buttons[app.id] = btn
            self.update_app(app, app.id in attached, titles.get(app.id, ""), images.get(app.id))

    def update_app(self, app: SavedApp, attached: bool, title: str, image=None) -> None:
        """Refresh one icon's tooltip (and icon if ``image`` is given)."""
        btn = self._buttons.get(app.id)
        if btn is None:
            return
        if image is not None:
            btn.setIcon(icons.app_icon(image, attached))
        tip = app.display_name
        if title and title != tip:
            tip += f"\n{title}"
        if not attached:
            tip += "\n(not attached – click to find or start it)"
        if app.embed:
            tip += "\n[embed mode]"
        btn.setToolTip(tip)

    def set_active(self, app_id: Optional[str]) -> None:
        """Highlight the active app."""
        for i, btn in self._buttons.items():
            btn.setChecked(i == app_id)

    def _menu(self, app_id: str, pos: QPoint) -> None:
        app = self._apps.get(app_id)
        if app is None:
            return
        menu = QMenu(self)
        menu.addAction("Rename…", lambda: self.rename_requested.emit(app_id))
        move = menu.addMenu("Move to workspace")
        for ws in self._other_workspaces:
            move.addAction(ws.name, lambda i=ws.id: self.move_requested.emit(app_id, i))
        move.setEnabled(bool(self._other_workspaces))
        menu.addAction("Reload icon", lambda: self.reload_icon_requested.emit(app_id))
        embed = menu.addAction("Embed (experimental)")
        embed.setCheckable(True)
        embed.setChecked(app.embed)
        embed.toggled.connect(lambda on: self.embed_toggled.emit(app_id, on))
        menu.addSeparator()
        menu.addAction("Remove (release window)", lambda: self.remove_requested.emit(app_id))
        menu.exec(pos)
