"""Configuration management for FrameLoad."""
from __future__ import annotations

import contextlib
import copy
import errno
import json
import os
import shutil
import threading
from typing import Any, Dict, Optional

from .system.fsutil import write_json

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
        "allowed_hosts": [],  # `frameload allow-host`; the port is not a setting, see server_port()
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
        "chunk_size_kb": 1024,
        "auto_install_on_download": True,
        "delete_cache_after_install": True,
    },
    "game_defaults": {},
    # Whether covers for installed games are looked for on GitHub (installer/artwork.py).
    "artwork": {"look_online": True},
    # The dashboard's look (System > Appearance): a..f, and Daylight's light or dark version.
    # Also "close_on_vr_start" (System > Starting Games, off unless set): a VR game's launcher closes
    # FrameLoad's window when the game shows its first picture (system/steam_ui.py).
    # And "first_steps" (not there until the dashboard was opened once): "open" while the Library shows its
    # checklist for somebody new, then "done" (manager/first_steps.py). "language": "auto" or not there (what the
    # browser asks for), "en", "de".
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
        # A FramePort of the player's own (a path, or a command as a list), only ever set in this file by hand.
        # Up to v1.6.0 it was called "frameport_cli" and a paired phone or PC could set it: that one is ignored.
        "frameport_command": None,
        "auto": True,
        "auto_setup": True,
    },
    "keyboard": {
        "auto_trigger": True,
        "mode": "auto",
        "sound_feedback": True,
        "haptic_feedback": True,
    },
    # Filled by the module named here, where the defaults are too.
    "guard": {"version": 1},  # manager/guard.py
    "power": {},              # server.py
    "compat": {},             # manager/compat_reports.py
    "reports": {},            # manager/github_reports.py
    "auto_quality": {},       # manager/quality.py
}


def server_port() -> int:
    """The port of FrameLoad's server: FRAMELOAD_PORT, else 5050, as in run.sh. install.sh's service is always on 5050."""
    value = os.environ.get("FRAMELOAD_PORT") or "5050"
    if not (value.isascii() and value.isdigit() and 0 < int(value) < 65536):
        raise ValueError(f"FRAMELOAD_PORT is not a port number: {value}")
    return int(value)


class SettingsNotSaved(OSError):
    """config.json could not be written, and the settings are as they were before. The message is for the player."""


def _read_settings(path: str) -> Optional[Dict[str, Any]]:
    """The settings in a file; None when there are none that can be read (missing, empty, cut off, not JSON)."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            saved = json.load(f)
    except (OSError, ValueError, RecursionError):
        return None
    return saved if isinstance(saved, dict) else None


def _fits(default: Any, value: Any) -> bool:
    """Whether a value has the type its default has. A number or a switch may be any number, True and False included."""
    if default is None:
        return True
    if isinstance(default, (bool, int, float)):
        return isinstance(value, (bool, int, float))
    return isinstance(value, type(default))


class _ConfigGetDescriptor:
    """Supports both Config.get() -> Config singleton and instance.get(key, default) -> Any."""
    def __init__(self, func):
        self.func = func

    def __get__(self, instance, owner=None):
        if instance is None:
            return lambda: self.func(owner)
        return lambda key=None, default=None: instance._config.get(key, default) if key is not None else instance


class Config:
    """The settings in config.json. Code that changes several values, or reads one to change it, does so
    `with Config.lock:`, together with the save."""
    lock = threading.RLock()
    _instance: Config | None = None

    def __init__(self) -> None:
        self._config: Dict[str, Any] = copy.deepcopy(DEFAULT_CONFIG)
        self._saved: Dict[str, Any] = copy.deepcopy(self._config)  # what save() goes back to when it fails
        self._held: Dict[str, Dict[str, Any]] = {}  # see hold()
        self.ensure_dirs()
        self.load()

    @staticmethod
    def _get_singleton(cls):
        if cls._instance is None:
            with cls.lock:
                if cls._instance is None:
                    cls._instance = cls()
        return cls._instance

    get = _ConfigGetDescriptor(_get_singleton)

    def ensure_dirs(self) -> None:
        for path in (FRAMELOAD_DIR, CACHE_DIR, DATA_DIR, BACKUP_DIR, ANCHOR_DIR):
            os.makedirs(path, exist_ok=True)

    def load(self) -> None:
        """Reads config.json into the current settings, or its last good copy when it is empty or broken."""
        with Config.lock:
            saved = _read_settings(CONFIG_FILE)
            if saved is not None:
                self._keep_copy(saved)
            elif os.path.exists(CONFIG_FILE):
                saved = self._recover()
            if saved is not None:
                self._deep_update(self._config, saved, DEFAULT_CONFIG)
                for key in ("max_concurrent", "bandwidth_limit_mbps"):  # up to v1.6.1, without any effect
                    self._config["download"].pop(key, None)
            self._saved = copy.deepcopy(self._config)
            self._apply_held()

    def save(self) -> None:
        """Writes config.json in one step. When that fails, the settings go back to what the file holds and
        SettingsNotSaved says why: whoever changed a setting has to tell the player."""
        with Config.lock:
            try:
                self._write()
            except OSError as e:
                self._config = copy.deepcopy(self._saved)
                self._apply_held()
                print(f"[FrameLoad] Error saving config: {e}")
                if e.errno in (errno.ENOSPC, errno.EDQUOT):
                    raise SettingsNotSaved("The drive is full, so this was not saved. Free some space under Storage, "
                                           "then try again.") from e
                raise SettingsNotSaved(f"This was not saved: config.json could not be written ({e.strerror or e}).") from e

    def _write(self) -> None:
        write_json(CONFIG_FILE, self._config)
        self._saved = copy.deepcopy(self._config)
        self._held.clear()
        self._keep_copy(self._config)

    def hold(self, section: str, **values: Any) -> None:
        """For what has to go off even when it cannot be saved: these values stay for the running program, whatever
        is read or fails to be saved, until a save works."""
        with Config.lock:
            self._held.setdefault(section, {}).update(values)
            self._apply_held()

    def _apply_held(self) -> None:
        for section, values in self._held.items():
            self._config[section].update(copy.deepcopy(values))

    def save_held(self) -> None:
        """Saves what hold() kept once there is room again. The server asks every few seconds."""
        with Config.lock:
            if self._held:
                with contextlib.suppress(OSError):
                    self._write()

    @staticmethod
    def _keep_copy(settings: Dict[str, Any]) -> None:
        """config.json.bak: the settings as they were last read or written without a problem."""
        backup = CONFIG_FILE + ".bak"
        if _read_settings(backup) != settings:
            with contextlib.suppress(OSError):
                write_json(backup, settings)
                shutil.copymode(CONFIG_FILE, backup)

    @staticmethod
    def _recover() -> Optional[Dict[str, Any]]:
        """The last good copy in place of a config.json that cannot be read. That file is kept as
        config.json.broken; config.json itself stays as it is until a setting is saved."""
        with contextlib.suppress(OSError):
            if os.path.getsize(CONFIG_FILE):
                shutil.copy(CONFIG_FILE, CONFIG_FILE + ".broken")
        saved = _read_settings(CONFIG_FILE + ".bak")
        print("[FrameLoad] config.json is empty or broken: "
              + ("using its last good copy, config.json.bak." if saved is not None else "using the default settings."))
        return saved

    def _deep_update(self, target: dict, source: dict, defaults: dict, where: str = "") -> None:
        for k, v in source.items():
            default = defaults.get(k)
            if not _fits(default, v):  # a wrong hand edit
                print(f"[FrameLoad] config.json: {where}{k} has the wrong type, so its default is used.")
                target[k] = copy.deepcopy(default)
            elif isinstance(v, dict) and isinstance(target.get(k), dict):
                self._deep_update(target[k], v, default or {}, f"{where}{k}.")
            else:
                target[k] = v

    def __getitem__(self, key: str) -> Any:
        return self._config.get(key, {})

    def __setitem__(self, key: str, value: Any) -> None:
        with Config.lock:  # set and saved at once: a load() in between would bring the old value back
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
