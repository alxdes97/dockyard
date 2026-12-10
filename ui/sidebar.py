"""Left-hand bars: the workspace switcher and the per-workspace app icons."""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QPoint, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter
from PySide6.QtWidgets import QFrame, QMenu, QScrollArea, QToolButton, QVBoxLayout, QWidget

from core.workspace import SavedApp, Workspace
from ui import icons, theme

WORKSPACE_BAR_WIDTH = 60
APP_BAR_WIDTH = 64
TILE = 44

STYLE = f"""
QFrame#WorkspaceBar {{ background: {theme.BG_RAIL}; }}
QFrame#AppBar {{ background: {theme.BG_SIDEBAR}; border-right: 1px solid {theme.BG_RAIL}; }}
QFrame#BarSeparator {{ background: {theme.BORDER}; border: none; }}
QScrollArea {{ background: transparent; border: none; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}
"""


class SideButton(QToolButton):
    """Square sidebar button with a hover tile and a selection pill on the bar's left edge.

    ``kind`` is "app" (accent pill, tile background when selected), "workspace" (white pill,
    the icon is the tile and is dimmed when not selected) or "action" (hover tile only).
    """

    def __init__(self, kind: str, icon: QIcon, icon_size: int, tooltip: str, width: int) -> None:
        super().__init__()
        self.kind = kind
        self.setIcon(icon)
        self.setIconSize(QSize(icon_size, icon_size))
        self.setFixedSize(width, TILE + 6)
        self.setToolTip(tooltip)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt override
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt override
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt override
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        hover = self.underMouse()
        checked = self.isChecked()
        pressed = self.isDown()
        tile = QRectF((self.width() - TILE) / 2, (self.height() - TILE) / 2, TILE, TILE)

        if self.kind != "workspace" and (checked or hover):
            color = QColor(theme.BG_SURFACE if checked else theme.BG_HOVER)
            if hover and checked:
                color = QColor(theme.BG_HOVER)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            painter.drawRoundedRect(tile, 12, 12)

        if self.kind != "action" and (checked or hover):
            height = 30 if checked else 14
            pill = QRectF(-3, (self.height() - height) / 2, 6, height)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme.ACCENT if self.kind == "app" else "#ffffff"))
            painter.drawRoundedRect(pill, 3, 3)

        size = self.iconSize()
        if pressed:
            size = size * 0.92
        dpr = self.devicePixelRatioF()
        pixmap = self.icon().pixmap(size, dpr)
        if self.kind == "workspace" and not checked and not hover:
            painter.setOpacity(0.55)
        x = (self.width() - size.width()) / 2
        y = (self.height() - size.height()) / 2
        painter.drawPixmap(QRectF(x, y, size.width(), size.height()), pixmap, QRectF(pixmap.rect()))
        painter.end()


def _separator(width: int) -> QFrame:
    line = QFrame()
    line.setObjectName("BarSeparator")
    line.setFixedSize(width, 1)
    return line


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
        layout.setContentsMargins(0, 8, 0, 8)
        layout.setSpacing(2)
        self._list = QVBoxLayout()
        self._list.setSpacing(2)
        layout.addLayout(self._list)
        layout.addSpacing(4)
        layout.addWidget(_separator(28), 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addSpacing(4)
        self._add = SideButton("action", icons.glyph_icon(theme.GLYPH_ADD), 18, "Add workspace", WORKSPACE_BAR_WIDTH)
        self._add.clicked.connect(self.add_requested)
        layout.addWidget(self._add)
        layout.addStretch(1)
        self._buttons: dict[str, SideButton] = {}

    def set_workspaces(self, workspaces: list[Workspace], current_id: Optional[str]) -> None:
        """Rebuild the buttons."""
        while self._list.count():
            item = self._list.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()
        self._buttons.clear()
        for ws in workspaces:
            count = len(ws.apps)
            tip = f"{ws.name}\n{count} app{'s' if count != 1 else ''}"
            btn = SideButton("workspace", icons.workspace_icon(ws.name, ws.color), TILE - 4, tip, WORKSPACE_BAR_WIDTH)
            btn.setCheckable(True)
            btn.setChecked(ws.id == current_id)
            btn.clicked.connect(lambda _=False, i=ws.id: self.workspace_selected.emit(i))
            btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            btn.customContextMenuRequested.connect(lambda pos, i=ws.id, b=btn: self._menu(i, b.mapToGlobal(pos)))
            self._list.addWidget(btn)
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
        outer.setContentsMargins(0, 8, 0, 8)
        outer.setSpacing(2)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        holder = QWidget()
        self._list = QVBoxLayout(holder)
        self._list.setContentsMargins(0, 0, 0, 0)
        self._list.setSpacing(2)
        self._list.addStretch(1)
        scroll.setWidget(holder)
        outer.addWidget(scroll, 1)

        self._add = SideButton("action", icons.glyph_icon(theme.GLYPH_ADD), 20, "Add a window", APP_BAR_WIDTH)
        self._add.clicked.connect(self.add_requested)
        self._settings = SideButton("action", icons.glyph_icon(theme.GLYPH_SETTINGS), 20, "Settings", APP_BAR_WIDTH)
        self._settings.clicked.connect(self.settings_requested)
        outer.addSpacing(4)
        outer.addWidget(_separator(28), 0, Qt.AlignmentFlag.AlignHCenter)
        outer.addSpacing(4)
        outer.addWidget(self._add)
        outer.addWidget(self._settings)

        self._buttons: dict[str, SideButton] = {}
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
            btn.hide()
            btn.deleteLater()
        self._buttons.clear()
        self._apps = {a.id: a for a in apps}
        self._other_workspaces = other_workspaces
        for index, app in enumerate(apps):
            btn = SideButton("app", icons.app_icon(images.get(app.id), app.id in attached), 30, "", APP_BAR_WIDTH)
            btn.setCheckable(True)
            btn.setChecked(app.id == active)
            btn.clicked.connect(lambda _=False, i=app.id: self.app_clicked.emit(i))
            btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            btn.customContextMenuRequested.connect(lambda pos, i=app.id, b=btn: self._menu(i, b.mapToGlobal(pos)))
            self._list.insertWidget(index, btn)
            self._buttons[app.id] = btn
            self.update_app(app, app.id in attached, titles.get(app.id, ""), images.get(app.id))

    def update_app(self, app: SavedApp, attached: bool, title: str, image=None) -> None:
        """Refresh one icon's tooltip (and icon if ``image`` is given)."""
        btn = self._buttons.get(app.id)
        if btn is None:
            return
        if image is not None:
            btn.setIcon(icons.app_icon(image, attached))
        tip = f"<b>{_html(app.display_name)}</b>"
        if title and title != app.display_name:
            tip += f"<br>{_html(title)}"
        if not attached:
            tip += f"<br><span style='color:{theme.TEXT_MUTED}'>Not attached – click to find or start it</span>"
        if app.embed:
            tip += f"<br><span style='color:{theme.WARNING}'>Embed mode</span>"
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


def _html(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
