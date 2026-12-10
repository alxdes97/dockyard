"""Application-wide dark theme: palette, stylesheet, dark title bars and icon glyphs."""

from __future__ import annotations

import logging

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QColor, QFontDatabase, QPalette
from PySide6.QtWidgets import QApplication, QWidget

from core import win32_utils as w

log = logging.getLogger(__name__)

# Surfaces from darkest (workspace bar) to lightest (controls).
BG_RAIL = "#141619"
BG_SIDEBAR = "#1b1e23"
BG_CONTENT = "#22252b"
BG_SURFACE = "#2a2e35"
BG_HOVER = "#333841"
BORDER = "#30343c"
TEXT = "#dfe2e7"
TEXT_MUTED = "#8b929e"
ACCENT = "#5b8def"
ACCENT_HOVER = "#6e9bf2"
WARNING = "#e5a54a"

STYLESHEET = f"""
QToolTip {{
    background: {BG_SURFACE}; color: {TEXT}; border: 1px solid {BORDER};
    border-radius: 6px; padding: 5px 8px;
}}
QMenu {{
    background: {BG_SURFACE}; color: {TEXT}; border: 1px solid {BORDER};
    border-radius: 8px; padding: 5px;
}}
QMenu::item {{ padding: 6px 22px 6px 12px; border-radius: 5px; }}
QMenu::item:selected {{ background: {BG_HOVER}; }}
QMenu::item:disabled {{ color: #5f6570; }}
QMenu::separator {{ height: 1px; background: {BORDER}; margin: 4px 6px; }}
QMenu::indicator {{ width: 14px; height: 14px; margin-left: 4px; }}

QPushButton {{
    background: {BG_SURFACE}; color: {TEXT}; border: 1px solid {BORDER};
    border-radius: 6px; padding: 6px 16px; min-height: 18px;
}}
QPushButton:hover {{ background: {BG_HOVER}; }}
QPushButton:pressed {{ background: {BORDER}; }}
QPushButton:disabled {{ color: #5f6570; background: #25282e; }}
QPushButton[primary="true"] {{
    background: {ACCENT}; border-color: {ACCENT}; color: white;
}}
QPushButton[primary="true"]:hover {{ background: {ACCENT_HOVER}; }}
QPushButton[primary="true"]:disabled {{
    background: #34415c; border-color: #34415c; color: #8f9bb3;
}}

QLineEdit, QComboBox {{
    background: #1a1c21; color: {TEXT}; border: 1px solid {BORDER};
    border-radius: 6px; padding: 6px 8px; selection-background-color: {ACCENT};
}}
QLineEdit:focus, QComboBox:focus {{ border-color: {ACCENT}; }}
QComboBox QAbstractItemView {{
    background: {BG_SURFACE}; border: 1px solid {BORDER}; selection-background-color: {BG_HOVER}; outline: 0;
}}

QListWidget {{
    background: #1a1c21; border: 1px solid {BORDER}; border-radius: 8px; padding: 4px; outline: 0;
}}

QGroupBox {{
    border: 1px solid {BORDER}; border-radius: 8px; margin-top: 14px; padding: 12px 10px 10px 10px;
}}
QGroupBox::title {{
    subcontrol-origin: margin; left: 10px; padding: 0 4px; color: {TEXT_MUTED};
}}

QScrollBar:vertical {{ background: transparent; width: 8px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: #3a3f48; border-radius: 3px; min-height: 24px; }}
QScrollBar::handle:vertical:hover {{ background: #4a505b; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{
    background: none; height: 0;
}}

QStatusBar {{ background: {BG_SIDEBAR}; color: {TEXT_MUTED}; border-top: 1px solid {BG_RAIL}; }}
QStatusBar::item {{ border: none; }}
QStatusBar QLabel {{ color: {TEXT_MUTED}; padding: 0 8px; }}
"""

# Segoe Fluent Icons (Windows 11) and Segoe MDL2 Assets (Windows 10) share these code points.
GLYPH_ADD = "\ue710"
GLYPH_SETTINGS = "\ue713"
GLYPH_WINDOW = "\ue737"
GLYPH_APPS = "\ue71d"
GLYPH_HIDDEN = "\ue7b3"
_FALLBACK = {GLYPH_ADD: "+", GLYPH_SETTINGS: "⚙", GLYPH_WINDOW: "▢", GLYPH_APPS: "▦", GLYPH_HIDDEN: "◌"}


def icon_font_family() -> str:
    """The installed Windows icon font, or "" if neither is available."""
    families = set(QFontDatabase.families())
    for family in ("Segoe Fluent Icons", "Segoe MDL2 Assets"):
        if family in families:
            return family
    return ""


def glyph(code: str) -> tuple[str, str]:
    """(font family, text) for an icon glyph, falling back to a plain symbol."""
    family = icon_font_family()
    return (family, code) if family else ("Segoe UI Symbol", _FALLBACK.get(code, "?"))


def make_primary(button: QWidget) -> None:
    """Style a button as the main action of its dialog."""
    button.setProperty("primary", True)
    button.style().unpolish(button)
    button.style().polish(button)


def _rgb(color: str) -> tuple[int, int, int]:
    c = QColor(color)
    return c.red(), c.green(), c.blue()


class _DarkTitleBars(QObject):
    """Gives every top-level window and dialog a dark title bar the first time it is shown."""

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt override
        if event.type() == QEvent.Type.Show and isinstance(obj, QWidget) and obj.isWindow():
            if obj.windowType() in (Qt.WindowType.Window, Qt.WindowType.Dialog) and not obj.property("_darkTitle"):
                obj.setProperty("_darkTitle", True)
                try:
                    w.set_dark_title_bar(int(obj.winId()), _rgb(BG_RAIL))
                except Exception:  # noqa: BLE001 - cosmetic only
                    log.debug("Dark title bar failed", exc_info=True)
        return False


def apply_dark_theme(app: QApplication) -> None:
    """Fusion style with a dark palette, the stylesheet and dark title bars."""
    app.setStyle("Fusion")
    palette = QPalette()
    colors = {
        QPalette.ColorRole.Window: BG_CONTENT,
        QPalette.ColorRole.WindowText: TEXT,
        QPalette.ColorRole.Base: "#1a1c21",
        QPalette.ColorRole.AlternateBase: "#202329",
        QPalette.ColorRole.ToolTipBase: BG_SURFACE,
        QPalette.ColorRole.ToolTipText: TEXT,
        QPalette.ColorRole.Text: TEXT,
        QPalette.ColorRole.Button: BG_SURFACE,
        QPalette.ColorRole.ButtonText: TEXT,
        QPalette.ColorRole.Highlight: ACCENT,
        QPalette.ColorRole.HighlightedText: "#ffffff",
        QPalette.ColorRole.PlaceholderText: "#6f7682",
        QPalette.ColorRole.Link: ACCENT,
    }
    for role, color in colors.items():
        palette.setColor(role, QColor(color))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, QColor("#5f6570"))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, QColor("#5f6570"))
    app.setPalette(palette)
    app.setStyleSheet(STYLESHEET)
    title_bars = _DarkTitleBars(app)
    app.installEventFilter(title_bars)
