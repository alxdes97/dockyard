"""Application data locations and logging setup."""

from __future__ import annotations

import logging
import logging.handlers
import os
import sys
from pathlib import Path

APP_NAME = "Dockyard"


def app_data_dir() -> Path:
    """Return %APPDATA%\\Dockyard (or $DOCKYARD_HOME for tests), creating it if needed."""
    override = os.environ.get("DOCKYARD_HOME")
    base = Path(override) if override else Path(os.environ.get("APPDATA", Path.home())) / APP_NAME
    base.mkdir(parents=True, exist_ok=True)
    return base


def config_path() -> Path:
    """Return the path of config.json."""
    return app_data_dir() / "config.json"


def logs_dir() -> Path:
    """Return the log folder, creating it if needed."""
    path = app_data_dir() / "logs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def icons_dir() -> Path:
    """Return the folder with cached app icons, creating it if needed."""
    path = app_data_dir() / "icons"
    path.mkdir(parents=True, exist_ok=True)
    return path


def setup_logging(level: int = logging.INFO, filename: str = "dockyard.log") -> Path:
    """Log to a rotating file in the logs folder and to stderr; return the log file path."""
    log_file = logs_dir() / filename
    root = logging.getLogger()
    if getattr(root, "_dockyard_configured", False):
        return log_file
    root.setLevel(level)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")

    file_handler = logging.handlers.RotatingFileHandler(
        log_file, maxBytes=2_000_000, backupCount=5, encoding="utf-8"
    )
    file_handler.setFormatter(fmt)
    root.addHandler(file_handler)

    if sys.stderr is not None:
        console = logging.StreamHandler(sys.stderr)
        console.setFormatter(fmt)
        root.addHandler(console)

    root._dockyard_configured = True  # type: ignore[attr-defined]
    return log_file
