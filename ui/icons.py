"""Icon helpers: Win32 BGRA icons to Qt, the on-disk icon cache, and generated workspace icons."""

from __future__ import annotations

import logging
from typing import Optional

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QImage, QPainter, QPixmap

from core import app_paths
from core import win32_utils as w
from ui import theme

log = logging.getLogger(__name__)


def image_from_bgra(icon: Optional[tuple[int, int, bytes]]) -> Optional[QImage]:
    """Convert (width, height, BGRA bytes) to a QImage; safe to call from worker threads."""
    if icon is None:
        return None
    width, height, data = icon
    return QImage(data, width, height, width * 4, QImage.Format.Format_ARGB32).copy()


def load_window_icon(hwnd: int, exe_path: str) -> Optional[QImage]:
    """Extract a window's icon (worker-thread safe)."""
    return image_from_bgra(w.get_icon_bgra(hwnd, exe_path))


def cache_path(app_id: str):
    """Path of an app's cached icon."""
    return app_paths.icons_dir() / f"{app_id}.png"


def save_cached(app_id: str, image: Optional[QImage]) -> None:
    """Store an app icon so it can be shown before the app is re-attached."""
    if image is not None and not image.isNull():
        if not image.save(str(cache_path(app_id)), "PNG"):
            log.warning("Could not save icon cache for %s", app_id)


def load_cached(app_id: str) -> Optional[QImage]:
    """Return the cached icon of an app, if any."""
    path = cache_path(app_id)
    if path.exists():
        image = QImage(str(path))
        if not image.isNull():
            return image
    return None


def delete_cached(app_id: str) -> None:
    """Remove an app's cached icon."""
    try:
        cache_path(app_id).unlink(missing_ok=True)
    except OSError:
        log.warning("Could not delete icon cache for %s", app_id)


def generic_app_icon(size: int = 48) -> QImage:
    """Fallback icon: a neutral rounded square."""
    image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(QColor("#5c6370"))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawRoundedRect(QRectF(4, 4, size - 8, size - 8), 8, 8)
    painter.setBrush(QColor("#abb2bf"))
    painter.drawRect(QRectF(10, 12, size - 20, 4))
    painter.end()
    return image


def app_icon(image: Optional[QImage], attached: bool) -> QIcon:
    """Sidebar icon; apps that are not attached are shown greyed out."""
    pixmap = QPixmap.fromImage(image if image is not None and not image.isNull() else generic_app_icon())
    if attached:
        return QIcon(pixmap)
    grey = QIcon(pixmap).pixmap(pixmap.size(), QIcon.Mode.Disabled)
    return QIcon(grey)


def workspace_icon(name: str, color: str, size: int = 64) -> QIcon:
    """A coloured rounded square with the workspace's initials."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(QColor(color))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawRoundedRect(QRectF(0, 0, size, size), size * 0.28, size * 0.28)
    words = [p for p in name.replace("-", " ").split() if p]
    initials = "".join(p[0] for p in words[:2]).upper() or "?"
    font = QFont()
    font.setBold(True)
    font.setPixelSize(int(size * (0.42 if len(initials) == 1 else 0.36)))
    painter.setFont(font)
    painter.setPen(QColor("white"))
    painter.drawText(QRectF(0, 0, size, size), Qt.AlignmentFlag.AlignCenter, initials)
    painter.end()
    return QIcon(pixmap)


def app_logo() -> QIcon:
    """Dockyard's own icon: a sidebar with app dots next to a docked window."""
    icon = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        s = size / 64
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(theme.ACCENT))
        painter.drawRoundedRect(QRectF(2 * s, 2 * s, 60 * s, 60 * s), 15 * s, 15 * s)
        painter.setBrush(QColor(255, 255, 255, 235))
        for i in range(3):
            painter.drawEllipse(QRectF(11 * s, (15 + i * 13) * s, 9 * s, 9 * s))
        painter.drawRoundedRect(QRectF(26 * s, 13 * s, 27 * s, 38 * s), 5 * s, 5 * s)
        painter.end()
        icon.addPixmap(pixmap)
    return icon


def glyph_pixmap(code: str, size: int = 64, color: str = "#c8ccd4") -> QPixmap:
    """A Segoe Fluent/MDL2 icon glyph (or a plain symbol fallback) drawn into a square pixmap."""
    family, text = theme.glyph(code)
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    font = QFont(family)
    font.setPixelSize(int(size * 0.8))
    painter.setFont(font)
    painter.setPen(QColor(color))
    painter.drawText(QRectF(0, 0, size, size), Qt.AlignmentFlag.AlignCenter, text)
    painter.end()
    return pixmap


def glyph_icon(code: str, size: int = 64, color: str = "#c8ccd4") -> QIcon:
    """Icon from :func:`glyph_pixmap`."""
    return QIcon(glyph_pixmap(code, size, color))
