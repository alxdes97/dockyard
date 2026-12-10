"""Dialog that lists running top-level windows so the user can add one."""

from __future__ import annotations

import logging
import os
from typing import Iterable, Optional

from PySide6.QtCore import QModelIndex, QRect, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

from core import win32_utils as w
from ui import icons, theme
from ui.workers import run_async

log = logging.getLogger(__name__)

ROLE_INDEX = Qt.ItemDataRole.UserRole + 1
ROLE_SUBTITLE = Qt.ItemDataRole.UserRole + 2
ROLE_TAG = Qt.ItemDataRole.UserRole + 3
ROW_HEIGHT = 52


def _html(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


class WindowRowDelegate(QStyledItemDelegate):
    """Two-line rows: icon, title, process name and an optional tag (e.g. "Administrator")."""

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:  # noqa: N802 - Qt override
        if index.data(ROLE_INDEX) is None:
            return QSize(option.rect.width(), 40)
        return QSize(option.rect.width(), ROW_HEIGHT)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = option.rect.adjusted(2, 1, -2, -1)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hover = bool(option.state & QStyle.StateFlag.State_MouseOver)
        if selected or hover:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#2f4a7a" if selected else theme.BG_SURFACE))
            painter.drawRoundedRect(rect, 6, 6)

        if index.data(ROLE_INDEX) is None:  # "Loading…" / "No windows" rows
            painter.setPen(QColor(theme.TEXT_MUTED))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, index.data(Qt.ItemDataRole.DisplayRole) or "")
            painter.restore()
            return

        dimmed = index.data(ROLE_TAG) == "Administrator"
        icon = index.data(Qt.ItemDataRole.DecorationRole)
        icon_rect = QRect(rect.left() + 10, rect.top() + (rect.height() - 32) // 2, 32, 32)
        if isinstance(icon, QPixmap) and not icon.isNull():
            painter.drawPixmap(icon_rect, icon)

        text_left = icon_rect.right() + 12
        tag = index.data(ROLE_TAG) or ""
        tag_width = 0
        if tag:
            font = QFont(option.font)
            font.setPointSizeF(max(option.font.pointSizeF() - 1, 7))
            painter.setFont(font)
            tag_width = painter.fontMetrics().horizontalAdvance(tag) + 14
            tag_rect = QRect(rect.right() - tag_width - 8, rect.top() + (rect.height() - 20) // 2, tag_width, 20)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#4a3a1f"))
            painter.drawRoundedRect(tag_rect, 10, 10)
            painter.setPen(QColor(theme.WARNING))
            painter.drawText(tag_rect, Qt.AlignmentFlag.AlignCenter, tag)
            tag_width += 12
        text_width = rect.right() - text_left - tag_width - 8

        title_font = QFont(option.font)
        title_font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(title_font)
        painter.setPen(QColor(theme.TEXT_MUTED if dimmed else theme.TEXT))
        metrics = painter.fontMetrics()
        title = metrics.elidedText(index.data(Qt.ItemDataRole.DisplayRole) or "", Qt.TextElideMode.ElideRight, text_width)
        painter.drawText(QRect(text_left, rect.top() + 7, text_width, metrics.height()), Qt.AlignmentFlag.AlignLeft, title)

        painter.setFont(option.font)
        painter.setPen(QColor(theme.TEXT_MUTED))
        metrics = painter.fontMetrics()
        subtitle = metrics.elidedText(index.data(ROLE_SUBTITLE) or "", Qt.TextElideMode.ElideMiddle, text_width)
        painter.drawText(
            QRect(text_left, rect.bottom() - metrics.height() - 6, text_width, metrics.height()),
            Qt.AlignmentFlag.AlignLeft, subtitle,
        )
        painter.restore()


def enumerate_windows(exclude_hwnds: Iterable[int], exe_filter: str = "") -> list[tuple[w.WindowInfo, Optional[QImage]]]:
    """Worker-thread function: candidate windows with their icons."""
    infos = w.enum_candidate_windows(exclude_pids=[os.getpid()], exclude_hwnds=exclude_hwnds)
    if exe_filter:
        infos = [i for i in infos if i.exe_path.lower() == exe_filter.lower()]
    return [(info, icons.load_window_icon(info.hwnd, info.exe_path)) for info in infos]


class WindowPicker(QDialog):
    """Pick a window: icon, title and process for every visible top-level window, with a live preview."""

    def __init__(
        self,
        parent: Optional[QWidget],
        exclude_hwnds: Iterable[int],
        exe_filter: str = "",
        title: str = "Add window",
        show_embed_option: bool = True,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(940, 560)
        self._exclude = set(exclude_hwnds)
        self._exe_filter = exe_filter
        self._entries: list[tuple[w.WindowInfo, Optional[QImage]]] = []
        self._thumb = 0
        self._self_elevated = w.is_current_process_elevated()

        heading = QLabel(title)
        heading.setStyleSheet("font-size:16px; font-weight:600;")
        hint = QLabel(
            "Pick a running window. It leaves the taskbar and is shown inside Dockyard; "
            "removing it or closing Dockyard gives it back."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color:{theme.TEXT_MUTED};")

        self._search = QLineEdit()
        self._search.setPlaceholderText("Search by title or process…")
        self._search.setClearButtonEnabled(True)
        self._search.textChanged.connect(self._apply_filter)
        refresh = QPushButton("Refresh")
        refresh.setToolTip("List the open windows again")
        refresh.clicked.connect(self.refresh)
        top = QHBoxLayout()
        top.addWidget(self._search, 1)
        top.addWidget(refresh)

        self._list = QListWidget()
        self._list.setIconSize(QSize(32, 32))
        self._list.setItemDelegate(WindowRowDelegate(self._list))
        self._list.setMouseTracking(True)
        self._list.setUniformItemSizes(False)
        self._list.currentRowChanged.connect(self._on_selection)
        self._list.itemDoubleClicked.connect(lambda _: self._accept_if_valid())
        self._count = QLabel()
        self._count.setStyleSheet(f"color:{theme.TEXT_MUTED};")

        self._preview = QFrame()
        self._preview.setObjectName("Preview")
        self._preview.setMinimumSize(380, 250)
        self._preview.setStyleSheet(
            f"QFrame#Preview {{ background:#16181c; border:1px solid {theme.BORDER}; border-radius:8px; }}"
        )
        self._preview_hint = QLabel("Select a window to see a live preview", self._preview)
        self._preview_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._preview_hint.setStyleSheet("color:#5f6570; background:transparent; border:none;")
        preview_layout = QVBoxLayout(self._preview)
        preview_layout.addWidget(self._preview_hint)
        self._details = QLabel()
        self._details.setWordWrap(True)
        self._details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._warning = QLabel()
        self._warning.setWordWrap(True)
        self._warning.setStyleSheet(
            f"color:{theme.WARNING}; background:#2e2719; border:1px solid #4a3a1f; border-radius:6px; padding:8px;"
        )
        self._warning.hide()
        self._embed = QCheckBox("Embed inside Dockyard (experimental)")
        self._embed.setToolTip(
            "Puts the window inside Dockyard with SetParent. Some apps then stop redrawing or accepting input."
        )
        self._embed.setVisible(show_embed_option)

        right = QVBoxLayout()
        right.setSpacing(8)
        preview_label = QLabel("Live preview")
        preview_label.setStyleSheet(f"color:{theme.TEXT_MUTED};")
        right.addWidget(preview_label)
        right.addWidget(self._preview, 1)
        right.addWidget(self._details)
        right.addWidget(self._warning)
        right.addWidget(self._embed)

        left = QVBoxLayout()
        left.setSpacing(8)
        left.addLayout(top)
        left.addWidget(self._list, 1)
        left.addWidget(self._count)
        body = QHBoxLayout()
        body.setSpacing(16)
        body.addLayout(left, 3)
        body.addLayout(right, 2)

        self._buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        add = self._buttons.button(QDialogButtonBox.StandardButton.Ok)
        add.setText("Add window")
        theme.make_primary(add)
        self._buttons.accepted.connect(self._accept_if_valid)
        self._buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(10)
        layout.addWidget(heading)
        layout.addWidget(hint)
        layout.addSpacing(4)
        layout.addLayout(body, 1)
        layout.addWidget(self._buttons)
        add.setEnabled(False)

        self._thumb_timer = QTimer(self)
        self._thumb_timer.setInterval(500)
        self._thumb_timer.timeout.connect(self._update_thumbnail)
        QTimer.singleShot(0, self.refresh)

    # ------------------------------------------------------------------ data

    def refresh(self) -> None:
        """Re-enumerate windows in a worker thread."""
        self._list.clear()
        self._list.addItem("Loading windows…")
        self._list.setEnabled(False)
        exclude, exe_filter = set(self._exclude), self._exe_filter
        run_async(lambda: enumerate_windows(exclude, exe_filter), self._on_loaded, self._on_load_failed)

    def _on_loaded(self, entries: list) -> None:
        self._entries = entries
        self._list.clear()
        self._list.setEnabled(True)
        for index, (info, image) in enumerate(entries):
            item = QListWidgetItem(info.title)
            pixmap = QPixmap.fromImage(image if image is not None else icons.generic_app_icon())
            item.setData(Qt.ItemDataRole.DecorationRole, pixmap)
            item.setData(ROLE_INDEX, index)
            item.setData(ROLE_SUBTITLE, info.display_process)
            if info.elevated and not self._self_elevated:
                item.setData(ROLE_TAG, "Administrator")
            elif info.is_uwp:
                item.setData(ROLE_TAG, "Store app")
            item.setToolTip(info.exe_path)
            self._list.addItem(item)
        if not entries:
            self._list.addItem("No windows found." if not self._exe_filter else "No matching windows are open.")
            self._list.setEnabled(False)
        self._apply_filter(self._search.text())

    def _on_load_failed(self, message: str) -> None:
        self._list.clear()
        self._list.addItem(f"Could not list windows: {message}")

    def _apply_filter(self, text: str) -> None:
        needle = text.lower().strip()
        shown = 0
        for row in range(self._list.count()):
            item = self._list.item(row)
            index = item.data(ROLE_INDEX)
            if index is None:
                continue
            info = self._entries[index][0]
            hidden = bool(needle) and needle not in info.title.lower() and needle not in info.process_name.lower()
            item.setHidden(hidden)
            shown += not hidden
        total = len(self._entries)
        if not total:
            self._count.setText("")
        elif needle:
            self._count.setText(f"{shown} of {total} windows")
        else:
            self._count.setText(f"{total} window{'s' if total != 1 else ''}")

    def _current(self) -> Optional[tuple[w.WindowInfo, Optional[QImage]]]:
        item = self._list.currentItem()
        if item is None or item.data(ROLE_INDEX) is None:
            return None
        return self._entries[item.data(ROLE_INDEX)]

    # ------------------------------------------------------------------ selection

    def _on_selection(self, _row: int) -> None:
        entry = self._current()
        self._unregister_thumbnail()
        ok_button = self._buttons.button(QDialogButtonBox.StandardButton.Ok)
        if entry is None:
            ok_button.setEnabled(False)
            self._details.setText("")
            self._warning.hide()
            self._preview_hint.setText("Select a window to see a live preview")
            return
        info = entry[0]
        self._details.setText(
            f"<b>{_html(info.title)}</b><br>{_html(info.display_process)} "
            f"<span style='color:{theme.TEXT_MUTED}'>· PID {info.pid}</span><br>"
            f"<span style='color:#6f7682'>{_html(info.exe_path)}</span>"
        )
        warnings = []
        blocked = bool(info.elevated) and not self._self_elevated
        if blocked:
            warnings.append("This app runs as administrator. Restart Dockyard as administrator to manage it.")
        if info.is_uwp:
            warnings.append("Windows Store app: it may redraw incorrectly or resist being hidden.")
        self._warning.setText("\n".join(warnings))
        self._warning.setVisible(bool(warnings))
        self._preview_hint.setText("No preview available")
        ok_button.setEnabled(not blocked and w.is_window(info.hwnd))
        self._register_thumbnail(info.hwnd)

    def _accept_if_valid(self) -> None:
        if self._buttons.button(QDialogButtonBox.StandardButton.Ok).isEnabled() and self._current() is not None:
            self.accept()

    def selected(self) -> Optional[tuple[w.WindowInfo, Optional[QImage]]]:
        """The chosen (WindowInfo, icon) after the dialog was accepted."""
        return self._current()

    def embed_requested(self) -> bool:
        """Whether the user ticked "Embed (experimental)"."""
        return self._embed.isChecked()

    # ------------------------------------------------------------------ DWM thumbnail

    def _register_thumbnail(self, hwnd: int) -> None:
        try:
            self._thumb = w.register_thumbnail(int(self.winId()), hwnd)
        except w.Win32Error:
            self._thumb = 0
            return
        self._preview_hint.setText("")
        self._update_thumbnail()
        self._thumb_timer.start()

    def _unregister_thumbnail(self) -> None:
        self._thumb_timer.stop()
        if self._thumb:
            w.unregister_thumbnail(self._thumb)
            self._thumb = 0

    def _update_thumbnail(self) -> None:
        """Fit the thumbnail into the preview frame (physical pixels relative to the dialog's client area)."""
        if not self._thumb:
            return
        dpr = self.devicePixelRatioF()
        origin = self._preview.mapTo(self, self._preview.rect().topLeft())
        box_x, box_y = origin.x() * dpr + 4, origin.y() * dpr + 4
        box_w, box_h = self._preview.width() * dpr - 8, self._preview.height() * dpr - 8
        src_w, src_h = w.thumbnail_source_size(self._thumb)
        if src_w <= 0 or src_h <= 0:
            return
        scale = min(box_w / src_w, box_h / src_h, 1.0)
        tw, th = src_w * scale, src_h * scale
        left = int(box_x + (box_w - tw) / 2)
        top = int(box_y + (box_h - th) / 2)
        w.update_thumbnail(self._thumb, (left, top, int(left + tw), int(top + th)))

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt override
        """Keep the thumbnail inside the preview frame."""
        super().resizeEvent(event)
        self._update_thumbnail()

    def done(self, result: int) -> None:
        """Release the thumbnail before closing."""
        self._unregister_thumbnail()
        super().done(result)
