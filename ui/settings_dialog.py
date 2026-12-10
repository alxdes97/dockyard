"""Settings dialog."""

from __future__ import annotations

import os
from typing import Optional

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core import app_paths
from core import win32_utils as w
from core.workspace import Settings

REATTACH_CHOICES = [("ask", "Ask me"), ("always", "Always"), ("never", "Never")]


class SettingsDialog(QDialog):
    """Edit :class:`Settings`; can also request a restart as administrator."""

    def __init__(self, settings: Settings, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Dockyard settings")
        self.restart_as_admin_requested = False

        self._reattach = QComboBox()
        for key, label in REATTACH_CHOICES:
            self._reattach.addItem(label, key)
        keys = [key for key, _ in REATTACH_CHOICES]
        self._reattach.setCurrentIndex(keys.index(settings.reattach_on_startup) if settings.reattach_on_startup in keys else 0)
        self._clip = QCheckBox("Clip windows that cannot shrink to the content area")
        self._clip.setChecked(settings.clip_oversized)

        form = QFormLayout()
        form.addRow("Re-attach running apps on startup:", self._reattach)
        form.addRow("", self._clip)

        elevated = w.is_current_process_elevated()
        admin = QLabel(
            "Dockyard is running <b>as administrator</b>." if elevated else
            "Dockyard is <b>not</b> running as administrator, so it cannot manage apps that run as administrator."
        )
        admin.setWordWrap(True)
        restart = QPushButton("Restart as administrator")
        restart.setEnabled(not elevated)
        restart.clicked.connect(self._request_restart)

        folders = QHBoxLayout()
        for label, path in (("Open config folder", app_paths.app_data_dir()), ("Open log folder", app_paths.logs_dir())):
            btn = QPushButton(label)
            btn.clicked.connect(lambda _=False, p=str(path): os.startfile(p))  # noqa: S606 - opens Explorer
            folders.addWidget(btn)
        folders.addStretch(1)

        info = QLabel(
            f"DPI awareness: {'Per-Monitor V2' if w.is_per_monitor_v2() else 'not Per-Monitor V2'}<br>"
            f"Config: {app_paths.config_path()}"
        )
        info.setStyleSheet("color:#888")
        info.setWordWrap(True)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addSpacing(8)
        layout.addWidget(admin)
        layout.addWidget(restart)
        layout.addSpacing(8)
        layout.addLayout(folders)
        layout.addWidget(info)
        layout.addWidget(buttons)

    def _request_restart(self) -> None:
        self.restart_as_admin_requested = True
        self.accept()

    def apply_to(self, settings: Settings) -> None:
        """Write the chosen values into ``settings``."""
        settings.reattach_on_startup = self._reattach.currentData()
        settings.clip_oversized = self._clip.isChecked()
