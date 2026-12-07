"""Persistent user settings, stored per-OS in the standard config location. Never stores the passcode."""

from __future__ import annotations

import json
import os
import sys
import tempfile
from typing import Any, Dict

APP_NAME = "TekServe Local"

DEFAULTS: Dict[str, Any] = {
    "folder": "",
    "port": 12000,
    "allow_uploads": True,
    "allow_modify": False,
    "https": False,
    "max_upload_mb": 2048,
}


def config_dir() -> str:
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        return os.path.join(base, "TekServeLocal")
    if sys.platform == "darwin":
        return os.path.join(os.path.expanduser("~"), "Library", "Application Support", APP_NAME)
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "tekserve-local")


def config_path() -> str:
    return os.path.join(config_dir(), "config.json")


def load() -> Dict[str, Any]:
    settings = dict(DEFAULTS)
    try:
        with open(config_path(), "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return settings
    if isinstance(data, dict):
        for key, default in DEFAULTS.items():
            value = data.get(key, default)
            if type(value) is type(default):  # exact match: rejects bool-for-int and similar
                settings[key] = value
    return settings


def save(settings: Dict[str, Any]) -> None:
    """Atomic write; failures are non-fatal (the app works without persistence)."""
    payload = {key: settings.get(key, default) for key, default in DEFAULTS.items()}
    try:
        os.makedirs(config_dir(), exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=config_dir(), suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2)
        os.replace(tmp, config_path())
    except OSError:
        pass
