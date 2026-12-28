"""First steps: the checklist at the top of the Library for somebody new.

config `ui.first_steps` says whether it is there: nothing until the dashboard was opened once, "open" until every step is done
or the player pressed Hide, then "done". Who installed or played anything before gets "done" at that first look."""
from __future__ import annotations

import math
import os
import shutil
import threading
import time
from typing import Any, Dict, List, Optional

from .. import config
from ..config import Config, SettingsNotSaved
from ..installer import porting
from ..system import access, steam_session
from ..system.fsutil import is_valid_package
from ..system.shortcuts import get_steam_users, tiles_there
from ..system.steamos import lepton_status
from . import sessions
from .guard import installed_games
from .installed import InstalledManager, play_stats

ASK_AGAIN = 60  # seconds after which FramePort is asked again whether its tools are complete, as long as they are not
_lock = threading.Lock()
_tools: Dict[str, Any] = {"ready": None, "asked": -math.inf, "asking": False}


def _saved() -> Optional[str]:
    choice = Config.get()["ui"].get("first_steps")
    return choice if choice in ("open", "done") else None


def is_done() -> bool:
    """Whether the page has nothing to ask for (server.serve_index)."""
    return _saved() == "done"


def _keep(choice: str) -> None:
    """Saves it. On a full drive it holds for the running program, which saves it once there is room again."""
    with Config.lock:
        cfg = Config.get()
        cfg.raw["ui"]["first_steps"] = choice
        try:
            cfg.save()
        except SettingsNotSaved:
            cfg.hold("ui", first_steps=choice)


def show(wanted: bool) -> None:
    _keep("open" if wanted else "done")


def _names(folder: str) -> List[str]:
    """What is in a folder, hidden files aside. Raises OSError when that cannot be told, also for a link that leads nowhere:
    the player's games are on a card that is out."""
    try:
        return [name for name in os.listdir(folder) if not name.startswith(".")]
    except FileNotFoundError:
        if os.path.islink(folder):
            raise
        return []


def _was_here_before() -> bool:
    """Whether anything shows that somebody installed or played a game with FrameLoad: an empty library alone does not
    tell, its card can be out. Raises OSError when a folder that would tell cannot be read."""
    storage = Config.get()["storage"]
    if storage.get("default_device_id", "internal") != "internal" or storage.get("custom_paths"):
        return True
    if any(_names(place["path"]) for place in InstalledManager.get_all_anchor_dirs()):
        return True  # whatever is there, also a game whose record cannot be read
    if any("/quest-frame/" in path for path in {*tiles_there(), *steam_session.known_launchers()}):
        return True
    # What fsutil.game_change (since v1.6.1) leaves of every game that was installed, moved or uninstalled, with a tile or not.
    if any(is_valid_package(name) for name in _names(os.path.join(config.DATA_DIR, "locks"))):
        return True
    return bool(_names(sessions.SESSION_DIR)) or any(name.endswith(".tar.gz") for name in _names(config.BACKUP_DIR))


def _is_open() -> bool:
    choice = _saved()
    if choice is None:
        try:
            choice = "done" if _was_here_before() else "open"
        except OSError as e:
            print(f"[FrameLoad] First steps: cannot tell yet whether they are needed: {e}")
            return False  # nothing is decided: the next visit looks again
        _keep(choice)
    return choice == "open"


def look() -> Dict[str, Any]:
    """What the card shows."""
    if not _is_open():
        return {"shown": False}
    games = installed_games()
    steps = [_headset(), _install(games), _porting_tools(), _steam(games), _start(games), _devices()]
    finished = all(step["state"] in ("done", "optional") for step in steps)
    if finished:
        _keep("done")  # the page that asked says so once
    return {"shown": True, "finished": finished, "steps": steps}


def _step(name: str, state: str, text: str, **more: Any) -> Dict[str, Any]:
    """state: done, todo, working, problem or optional."""
    return {"id": name, "state": state, "text": text, **more}


def _headset() -> Dict[str, Any]:
    """The first checks of the self-test (system/doctor.py), which are quick."""
    missing: List[str] = []  # one sentence each: the page looks them up one by one
    lepton, podman = lepton_status()["installed"], shutil.which("podman")
    if not lepton:
        missing += ["Lepton was not found.", "It comes with the Steam Frame and runs every Android game and app."]
    if not podman:
        missing += ["podman was not found.", "It is a part of SteamOS that Lepton needs."]
    if not lepton and not podman:  # the page does not see that a sentence ends before a small letter
        missing[1:3] = ["It comes with the Steam Frame and runs every Android game and app. podman was not found."]
    if not get_steam_users():
        missing += ["No Steam account was found.", "Sign in to Steam on this headset once."]
    if missing:
        return _step("headset", "problem", " ".join(missing))
    return _step("headset", "done", "Lepton, podman and your Steam library were found.")


def _install(games: List[Dict[str, Any]]) -> Dict[str, Any]:
    count = len({game["package"] for game in games})
    if count:
        return _step("install", "done", "1 game or app is in your library." if count == 1 else
                     f"{count} games and apps are in your library.")
    return _step("install", "todo", "Install something you already have (an APK, a ZIP or a folder), or pick a free 2D app.")


def _porting_tools() -> Dict[str, Any]:
    needed_for = "Quest games need them, most 2D apps do not."
    job = porting.PortingJobs.active()
    if job and job["kind"] != "port":
        with _lock:
            _tools.update(ready=None, asked=-math.inf)  # asked anew when it has ended
        return _step("tools", "working", f"They are being set up: {job['progress']}%. {needed_for}")
    ready = True if job else _tools_ready()
    if ready:
        return _step("tools", "done", "The tools that make Quest games run here are ready.")
    if ready is None:
        return _step("tools", "working", f"FrameLoad is looking whether they are there. {needed_for}")
    if porting.PortingJobs.last_error("setup"):
        return _step("tools", "problem", f"The setup did not work. Set Up Now tries again and shows what happens. {needed_for}")
    if not porting.auto_setup_enabled():
        return _step("tools", "optional", f"Their automatic download is switched off. {needed_for}")
    return _step("tools", "todo", f"FrameLoad downloads them by itself, or when you press Set Up Now. {needed_for}")


def _tools_ready() -> Optional[bool]:
    """Whether the porting tools are complete, None while that is not known yet. FramePort takes seconds to say it, so it is
    asked beside this, and a yes is kept."""
    if not porting.find_cli():
        return False
    with _lock:
        if not _tools["ready"] and not _tools["asking"] and time.monotonic() - _tools["asked"] > ASK_AGAIN:
            _tools["asking"] = True
            threading.Thread(target=_ask_frameport, daemon=True, name="first-steps-tools").start()
        return _tools["ready"]


def _ask_frameport() -> None:
    ready = False
    try:
        info = porting.status()
        ready = bool(info["installed"] and info["tools_ready"])
    finally:
        with _lock:
            _tools.update(ready=ready, asked=time.monotonic(), asking=False)


def _steam(games: List[Dict[str, Any]]) -> Dict[str, Any]:
    if not games:
        return _step("steam", "todo", "After an install, Steam shows the new game only when it was restarted.")
    status = steam_session.status()
    new = status["pending"]
    if not new:
        return _step("steam", "done", "No new game is waiting for Steam to restart.")
    missing = f"{new[0]} is not in your Steam library yet." if len(new) == 1 else \
        f"{new[0]} and {len(new) - 1} more are not in your Steam library yet."
    how = "Steam shows new games after a restart." if status["can_restart"] else "Quit Steam and start it again."
    return _step("steam", "todo", " ".join([missing, how, "FrameLoad can start games without it."]),
                 restart=status["can_restart"],
                 # The banner above the page has nothing to add to this.
                 whole=not status["removed"] and not status["damaged_accounts"])


def _start(games: List[Dict[str, Any]]) -> Dict[str, Any]:
    if any(play_stats(game["base"])["last_played"] for game in games):
        return _step("start", "done", "You have started a game or app.")
    return _step("start", "todo", "Start what you installed from your library here, or from Steam.")


def _devices() -> Dict[str, Any]:
    count = len(access.devices())
    if count:
        return _step("devices", "done", "1 device is paired." if count == 1 else f"{count} devices are paired.")
    return _step("devices", "optional", "Pair it once on your Wi-Fi, then upload files to this headset from its browser.")
