"""Workspaces, saved apps and config.json persistence."""

from __future__ import annotations

import json
import logging
import os
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

from core import app_paths

log = logging.getLogger(__name__)

CONFIG_VERSION = 1
WORKSPACE_COLORS = ["#5b8def", "#e5734a", "#43b581", "#b05be8", "#e8b84a", "#e85b8d", "#4ac6e8", "#8d9aa6"]


def new_id() -> str:
    """Return a short unique id."""
    return uuid.uuid4().hex[:12]


@dataclass
class SavedApp:
    """An app added to a workspace; survives restarts (the HWND does not)."""

    id: str
    exe_path: str
    process_name: str
    title_pattern: str = "*"
    custom_name: str = ""
    embed: bool = False
    last_title: str = ""

    @property
    def display_name(self) -> str:
        """Name shown in the UI."""
        return self.custom_name or self.last_title or self.process_name or "Window"

    @classmethod
    def from_dict(cls, data: dict) -> "SavedApp":
        """Build from config data, ignoring unknown keys."""
        known = {k: data[k] for k in cls.__dataclass_fields__ if k in data}
        known.setdefault("id", new_id())
        known.setdefault("exe_path", "")
        known.setdefault("process_name", "")
        return cls(**known)


@dataclass
class Workspace:
    """A named group of apps."""

    id: str
    name: str
    color: str = WORKSPACE_COLORS[0]
    order: int = 0
    apps: list[SavedApp] = field(default_factory=list)
    last_active_app: Optional[str] = None

    def find_app(self, app_id: str) -> Optional[SavedApp]:
        """Return the app with this id, if it belongs to this workspace."""
        return next((a for a in self.apps if a.id == app_id), None)

    def to_dict(self) -> dict:
        """Serialise for config.json."""
        data = asdict(self)
        data["apps"] = [asdict(a) for a in self.apps]
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "Workspace":
        """Build from config data."""
        return cls(
            id=data.get("id") or new_id(),
            name=data.get("name") or "Workspace",
            color=data.get("color") or WORKSPACE_COLORS[0],
            order=int(data.get("order", 0)),
            apps=[SavedApp.from_dict(a) for a in data.get("apps", []) if isinstance(a, dict)],
            last_active_app=data.get("last_active_app"),
        )


@dataclass
class Settings:
    """User preferences."""

    reattach_on_startup: str = "ask"  # "ask" | "always" | "never"
    clip_oversized: bool = True

    @classmethod
    def from_dict(cls, data: dict) -> "Settings":
        """Build from config data."""
        known = {k: data[k] for k in cls.__dataclass_fields__ if k in data}
        return cls(**known)


class ConfigStore:
    """Loads and saves config.json; owns the list of workspaces."""

    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = path or app_paths.config_path()
        self.workspaces: list[Workspace] = []
        self.last_active_workspace: Optional[str] = None
        self.last_active_app: Optional[str] = None
        self.settings = Settings()
        self.active_session: list[dict] = []
        self.main_geometry: str = ""

    # ------------------------------------------------------------------ persistence

    def load(self) -> None:
        """Read config.json; a corrupt file is backed up and replaced by defaults."""
        data: dict = {}
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    raise ValueError("config root is not an object")
            except (OSError, ValueError) as exc:
                backup = self.path.with_name(f"config.broken-{int(time.time())}.json")
                log.error("Could not read %s (%s); backing it up to %s", self.path, exc, backup)
                try:
                    os.replace(self.path, backup)
                except OSError:
                    log.exception("Backup of broken config failed")
                data = {}
        self.workspaces = [Workspace.from_dict(w) for w in data.get("workspaces", []) if isinstance(w, dict)]
        self.workspaces.sort(key=lambda w: w.order)
        self.last_active_workspace = data.get("last_active_workspace")
        self.last_active_app = data.get("last_active_app")
        self.settings = Settings.from_dict(data.get("settings", {}))
        self.active_session = [e for e in data.get("active_session", []) if isinstance(e, dict)]
        self.main_geometry = str(data.get("main_geometry", ""))
        if not self.workspaces:
            self.add_workspace("Main")
        log.info("Loaded config: %d workspaces, %d session entries", len(self.workspaces), len(self.active_session))

    def save(self) -> None:
        """Write config.json atomically (temp file + replace)."""
        for index, ws in enumerate(self.workspaces):
            ws.order = index
        data = {
            "version": CONFIG_VERSION,
            "workspaces": [w.to_dict() for w in self.workspaces],
            "last_active_workspace": self.last_active_workspace,
            "last_active_app": self.last_active_app,
            "settings": asdict(self.settings),
            "active_session": self.active_session,
            "main_geometry": self.main_geometry,
        }
        tmp = self.path.with_suffix(".json.tmp")
        try:
            tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            log.exception("Saving config to %s failed", self.path)

    # ------------------------------------------------------------------ workspaces

    def workspace(self, ws_id: Optional[str]) -> Optional[Workspace]:
        """Return a workspace by id."""
        return next((w for w in self.workspaces if w.id == ws_id), None)

    def add_workspace(self, name: str, color: Optional[str] = None) -> Workspace:
        """Create and append a workspace."""
        ws = Workspace(
            id=new_id(),
            name=name,
            color=color or WORKSPACE_COLORS[len(self.workspaces) % len(WORKSPACE_COLORS)],
            order=len(self.workspaces),
        )
        self.workspaces.append(ws)
        return ws

    def remove_workspace(self, ws_id: str) -> Optional[Workspace]:
        """Remove a workspace and return it."""
        ws = self.workspace(ws_id)
        if ws is not None:
            self.workspaces.remove(ws)
            if self.last_active_workspace == ws_id:
                self.last_active_workspace = self.workspaces[0].id if self.workspaces else None
        return ws

    # ------------------------------------------------------------------ apps

    def find_app(self, app_id: str) -> tuple[Optional[Workspace], Optional[SavedApp]]:
        """Return (workspace, app) for an app id."""
        for ws in self.workspaces:
            app = ws.find_app(app_id)
            if app is not None:
                return ws, app
        return None, None

    def all_apps(self) -> list[tuple[Workspace, SavedApp]]:
        """Return every saved app with its workspace."""
        return [(ws, app) for ws in self.workspaces for app in ws.apps]

    def remove_app(self, app_id: str) -> Optional[SavedApp]:
        """Remove an app from whichever workspace has it."""
        ws, app = self.find_app(app_id)
        if ws is not None and app is not None:
            ws.apps.remove(app)
            if ws.last_active_app == app_id:
                ws.last_active_app = None
        return app

    def move_app(self, app_id: str, target_ws_id: str) -> bool:
        """Move an app to another workspace."""
        source, app = self.find_app(app_id)
        target = self.workspace(target_ws_id)
        if source is None or app is None or target is None or source is target:
            return False
        source.apps.remove(app)
        if source.last_active_app == app_id:
            source.last_active_app = None
        target.apps.append(app)
        return True
