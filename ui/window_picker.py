"""Dialog that lists running top-level windows so the user can add one."""

from __future__ import annotations

import logging
import os
from typing import Iterable, Optional

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QImage, QPixmap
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
    QVBoxLayout,
    QWidget,
)

from core import win32_utils as w
from ui import icons
from ui.workers import run_async

log = logging.getLogger(__name__)

ROLE_INDEX = Qt.ItemDataRole.UserRole + 1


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
        self.resize(900, 520)
        self._exclude = set(exclude_hwnds)
        self._exe_filter = exe_filter
        self._entries: list[tuple[w.WindowInfo, Optional[QImage]]] = []
        self._thumb = 0
        self._self_elevated = w.is_current_process_elevated()

        self._search = QLineEdit()
        self._search.setPlaceholderText("Filter by title or process…")
        self._search.textChanged.connect(self._apply_filter)
        refresh = QPushButton("Refresh")
        refresh.clicked.connect(self.refresh)
        top = QHBoxLayout()
        top.addWidget(self._search, 1)
        top.addWidget(refresh)

        self._list = QListWidget()
        self._list.setIconSize(QSize(32, 32))
        self._list.setAlternatingRowColors(True)
        self._list.currentRowChanged.connect(self._on_selection)
        self._list.itemDoubleClicked.connect(lambda _: self._accept_if_valid())

        self._preview = QFrame()
        self._preview.setMinimumSize(360, 240)
        self._preview.setStyleSheet("background:#1b1d22; border:1px solid #333;")
        self._details = QLabel("Select a window")
        self._details.setWordWrap(True)
        self._warning = QLabel()
        self._warning.setWordWrap(True)
        self._warning.setStyleSheet("color:#e5a54a;")
        self._embed = QCheckBox("Embed (experimental) – put the window inside Dockyard with SetParent")
        self._embed.setToolTip("Some apps do not support being embedded and may stop redrawing or accepting input.")
        self._embed.setVisible(show_embed_option)

        right = QVBoxLayout()
        right.addWidget(QLabel("Live preview"))
        right.addWidget(self._preview, 1)
        right.addWidget(self._details)
        right.addWidget(self._warning)
        right.addWidget(self._embed)

        body = QHBoxLayout()
        left = QVBoxLayout()
        left.addLayout(top)
        left.addWidget(self._list, 1)
        body.addLayout(left, 3)
        body.addLayout(right, 2)

        self._buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self._buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Add")
        self._buttons.accepted.connect(self._accept_if_valid)
        self._buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(body, 1)
        layout.addWidget(self._buttons)
        self._buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)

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
            item = QListWidgetItem(f"{info.title}\n{info.display_process}")
            item.setIcon(QPixmap.fromImage(image if image is not None else icons.generic_app_icon()))
            item.setData(ROLE_INDEX, index)
            item.setToolTip(info.exe_path)
            if info.elevated and not self._self_elevated:
                item.setForeground(Qt.GlobalColor.gray)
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
        for row in range(self._list.count()):
            item = self._list.item(row)
            index = item.data(ROLE_INDEX)
            if index is None:
                continue
            info = self._entries[index][0]
            item.setHidden(bool(needle) and needle not in info.title.lower() and needle not in info.process_name.lower())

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
            return
        info = entry[0]
        self._details.setText(
            f"<b>{info.title}</b><br>{info.display_process} (PID {info.pid})<br>"
            f"<span style='color:#888'>{info.exe_path}</span>"
        )
        warnings = []
        blocked = bool(info.elevated) and not self._self_elevated
        if blocked:
            warnings.append("This app runs as administrator. Restart Dockyard as administrator to manage it.")
        if info.is_uwp:
            warnings.append("Windows Store (UWP) app: it may redraw incorrectly or resist being hidden.")
        self._warning.setText("\n".join(warnings))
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
