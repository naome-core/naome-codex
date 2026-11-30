"""Per-user locations for configuration, durable state and managed archives."""

import os
import sys
from pathlib import Path


def xdg_directory(variable, fallback):
    configured = Path(os.environ.get(variable, ""))
    return (configured if configured.is_absolute() else Path.home() / fallback) / "naome-codex"


if sys.platform.startswith("linux"):
    CONFIG_DIR = xdg_directory("XDG_CONFIG_HOME", ".config")
    STATE_DIR = xdg_directory("XDG_STATE_HOME", ".local/state")
    DATA_DIR = xdg_directory("XDG_DATA_HOME", ".local/share")
    # Honor existing installations that predate the Linux release.
    legacy = Path.home() / "Library/Application Support/NAOME Codex"
    if not (CONFIG_DIR / "config.json").exists() and (legacy / "config.json").is_file():
        CONFIG_DIR = STATE_DIR = DATA_DIR = legacy
elif os.name == "nt":
    CONFIG_DIR = STATE_DIR = DATA_DIR = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local") / "NAOME Codex"
else:
    CONFIG_DIR = STATE_DIR = DATA_DIR = Path.home() / "Library/Application Support/NAOME Codex"
