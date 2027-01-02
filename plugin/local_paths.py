"""Per-user locations for configuration, durable state and managed archives."""

import os
import sys
from pathlib import Path


def data_root(bridge):
    """Keep automatic storage in the same profile as a custom configuration."""
    return bridge.config_path.parent if "NAOME_CODEX_CONFIG" in os.environ else DATA_DIR


def exchange_path(lab):
    """Resolve the configured destination without creating a directory during discovery."""
    setting = lab["protocol"].get("exchange_directory")
    if "exchange_directory" in lab["protocol"] and not isinstance(setting, str):
        raise ValueError("Configure a separate absolute exchange directory.")
    path = Path(setting) if setting is not None else Path(lab["path"]) / "exchange"
    if not path.is_absolute() or path.is_symlink() or path.resolve() == Path(lab["path"]).resolve():
        raise ValueError("Configure a separate absolute exchange directory.")
    return path.resolve()


def xdg_directory(variable, fallback):
    configured = Path(os.environ.get(variable, ""))
    return (configured if configured.is_absolute() else Path.home() / fallback) / "naome-codex"


if sys.platform.startswith("linux"):
    CONFIG_DIR = xdg_directory("XDG_CONFIG_HOME", ".config")
    STATE_DIR = xdg_directory("XDG_STATE_HOME", ".local/state")
    DATA_DIR = xdg_directory("XDG_DATA_HOME", ".local/share")
elif os.name == "nt":
    CONFIG_DIR = STATE_DIR = DATA_DIR = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local") / "NAOME Codex"
else:
    CONFIG_DIR = STATE_DIR = DATA_DIR = Path.home() / "Library/Application Support/NAOME Codex"
