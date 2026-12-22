"""Configuration management for FrameLoad."""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any, Dict

HOME = os.path.expanduser("~")

def get_steam_dir() -> str:
    """Finds the active Steam directory with userdata folder on SteamOS/Linux."""
    candidates = [
        os.path.join(HOME, ".steam/steam"),
        os.path.join(HOME, ".local/share/Steam"),
        os.path.join(HOME, ".steam/root"),
        os.path.join(HOME, ".var/app/com.valvesoftware.Steam/.local/share/Steam"),
        os.path.join(HOME, ".var/app/com.valvesoftware.Steam/.steam/steam"),
    ]
    for c in candidates:
        if os.path.isdir(os.path.join(c, "userdata")):
            return c
    for c in candidates:
        if os.path.isdir(c):
            return c
    return os.path.join(HOME, ".local/share/Steam")

STEAM_DIR = get_steam_dir()
ANCHOR_DIR = os.path.join(HOME, "Applications/quest-frame")
FRAMELOAD_DIR = os.path.join(HOME, ".local/share/frameload")
CACHE_DIR = os.path.join(FRAMELOAD_DIR, "cache")
DATA_DIR = os.path.join(FRAMELOAD_DIR, "data")
BACKUP_DIR = os.path.join(FRAMELOAD_DIR, "backups")
CONFIG_FILE = os.path.join(FRAMELOAD_DIR, "config.json")

DEFAULT_CONFIG: Dict[str, Any] = {
    "server": {
        "host": "0.0.0.0",
        "port": 5050,
        "auto_open_browser": False,
        "allowed_hosts": [],
    },
    "mirrors": {
        # The VR game mirror is off until the player turns it on (System > Mirror Manager): see mirror_enabled().
        "enabled": None,
        "catalog_url": "",
        "vrp_config_urls": [
            "https://raw.githubusercontent.com/Crypto90/frameload/main/frameload/catalog/vrp-public.json"
        ],
        "custom_mirrors": [],
        "last_updated": 0,
    },
    "download": {
        "max_concurrent": 1,
        "chunk_size_kb": 1024,
        "auto_install_on_download": True,
        "delete_cache_after_install": True,
        "bandwidth_limit_mbps": 0,
    },
    "game_defaults": {},
    "steam": {
        "add_grid_artwork": True,
    },
    # The dashboard's look (System > Appearance): a..f, and Daylight's light or dark version.
    # Also "close_on_vr_start" (System > Starting Games, off unless set): a VR game's launcher closes
    # FrameLoad's window when the game shows its first picture (system/steam_ui.py).
    "ui": {"skin": "a", "daylight": "light"},
    # Where 2D apps come from (Browse > Sources): sources hidden from Browse, repositories the player
    # added ({id, name, url, fingerprint, added}) and the order of the source list.
    "app_sources": {
        "disabled": [],
        "custom": [],
        "order": ["fdroid", "izzyondroid", "guardian"],
    },
    "storage": {
        "default_device_id": "internal",
        "custom_paths": [],
    },
    "porting": {
        "frameport_cli": "",
        "auto": True,
        "auto_setup": True,
    },
    "keyboard": {
        "auto_trigger": True,
        "mode": "auto",
        "sound_feedback": True,
        "haptic_feedback": True,
    }
}


class _ConfigGetDescriptor:
    """Supports both Config.get() -> Config singleton and instance.get(key, default) -> Any."""
    def __init__(self, func):
        self.func = func

    def __get__(self, instance, owner=None):
        if instance is None:
            return lambda: self.func(owner)
        return lambda key=None, default=None: instance._config.get(key, default) if key is not None else instance


class Config:
    _instance: Config | None = None

    def __init__(self) -> None:
        self._config: Dict[str, Any] = copy.deepcopy(DEFAULT_CONFIG)
        self.ensure_dirs()
        self.load()

    @staticmethod
    def _get_singleton(cls):
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    get = _ConfigGetDescriptor(_get_singleton)

    def ensure_dirs(self) -> None:
        for path in (FRAMELOAD_DIR, CACHE_DIR, DATA_DIR, BACKUP_DIR, ANCHOR_DIR):
            os.makedirs(path, exist_ok=True)

    def load(self) -> None:
        if os.path.exists(CONFIG_FILE):
            try:
                with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                    saved = json.load(f)
                    self._deep_update(self._config, saved)
                    if not isinstance(self._config["mirrors"], dict):  # a wrong hand edit: the mirror stays off
                        self._config["mirrors"] = copy.deepcopy(DEFAULT_CONFIG["mirrors"])
            except Exception as e:
                print(f"[FrameLoad] Error loading config: {e}")

    def save(self) -> None:
        try:
            with open(CONFIG_FILE, "w", encoding="utf-8") as f:
                json.dump(self._config, f, indent=2)
        except Exception as e:
            print(f"[FrameLoad] Error saving config: {e}")

    def _deep_update(self, target: dict, source: dict) -> None:
        for k, v in source.items():
            if isinstance(v, dict) and k in target and isinstance(target[k], dict):
                self._deep_update(target[k], v)
            else:
                target[k] = v

    def __getitem__(self, key: str) -> Any:
        return self._config.get(key, {})

    def __setitem__(self, key: str, value: Any) -> None:
        self._config[key] = value
        self.save()

    @property
    def raw(self) -> Dict[str, Any]:
        return self._config


MIRROR_OFF = "The VR game mirror is off. Turn it on under System > Mirror Manager to use it."


def mirror_enabled() -> bool:
    """Whether the player turned the VR game mirror on. Nothing contacts a mirror while this is False.

    None means nobody has chosen yet. That is off, except where a mirror config was applied by hand before
    this switch existed (up to v1.6.0): that player did choose a mirror."""
    mirrors = Config.get()["mirrors"]
    choice = mirrors.get("enabled")
    if choice is None:
        return bool(mirrors.get("custom_mirrors"))
    return choice is True


def has_own_mirror() -> bool:
    """Whether the player applied a mirror config of their own. FrameLoad's default mirror is not used then."""
    return bool(Config.get()["mirrors"].get("custom_mirrors"))
