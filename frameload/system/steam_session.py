"""What the running Steam client knows about FrameLoad's shortcuts.

Steam reads shortcuts.vdf once, when it starts, and writes its own copy back when it exits. A game
installed while Steam is running is therefore not in the library yet, `steam://rungameid` cannot
start it, and the entry can be overwritten on Steam's way out. FrameLoad tracks which shortcuts first
appeared after Steam started, launches those games itself, and can restart Steam the safe way:
stop it, write every shortcut again, start it.

The same goes for a game that was moved or uninstalled meanwhile: Steam brings its old tile back. So
STATE_FILE also keeps, under GONE, which launchers FrameLoad moved ("to": where to) or removed ("to": ""),
until a Steam that started later has read a list without them. Only what is written down there is ever
changed or removed: a tile whose launcher is missing can also belong to a card that is out.
"""
from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import threading
import time
from typing import Any, Dict, Iterator, List, Optional

from ..config import FRAMELOAD_DIR
from .fsutil import file_lock, write_json

STATE_FILE = os.path.join(FRAMELOAD_DIR, "steam_shortcuts.json")
STEAM_UNIT = "steam.service"
GONE = "(gone)"  # no launcher has such a path; older versions leave the entry alone
_lock = threading.Lock()


def steam_pid() -> Optional[int]:
    try:
        out = subprocess.run(["pgrep", "-o", "-x", "steam"], capture_output=True, text=True, timeout=3)
        return int(out.stdout.split()[0]) if out.returncode == 0 and out.stdout.strip() else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def process_start_time(pid: int) -> Optional[float]:
    """Wall-clock start time of a process, from /proc."""
    try:
        with open(f"/proc/{pid}/stat", "r", encoding="utf-8", errors="replace") as f:
            stat = f.read()
        ticks = int(stat[stat.rindex(")") + 2:].split()[19])  # field 22: starttime
        with open("/proc/stat", "r", encoding="utf-8") as f:
            boot = next(int(line.split()[1]) for line in f if line.startswith("btime"))
        return boot + ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, StopIteration, AttributeError, IndexError):
        return None


def steam_started_at() -> Optional[float]:
    pid = steam_pid()
    return process_start_time(pid) if pid else None


def _load() -> Dict[str, Dict[str, Any]]:
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


@contextlib.contextmanager
def _state() -> Iterator[Dict[str, Dict[str, Any]]]:
    """The tracked shortcuts by launcher, and what is under GONE, to change: saved when the block ends."""
    with _lock, file_lock(STATE_FILE + ".lock"):
        data = _load()
        before = json.dumps(data)
        yield data
        if json.dumps(data) != before:
            with contextlib.suppress(OSError):
                write_json(STATE_FILE, data, indent=None)


def _gone(data: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    return data.setdefault(GONE, {})


def _titles(entry: Dict[str, Any], *more: str) -> List[str]:
    """The names FrameLoad gave a tile, the newest last: a name that is none of them is the player's."""
    names = [*(entry.get("titles") or [entry.get("title")]), *more]
    return [t for i, t in enumerate(names) if t and t not in names[i + 1:]][-5:]


def note_written(launch_script: str, title: str, existed: bool = False) -> None:
    """Records that a shortcut was written now. existed: shortcuts.vdf already held it, so this only
    changed it, and the time it first appeared there is kept: that time decides whether the running
    Steam loaded it."""
    with _state() as data:
        now = time.time()
        entry = data.get(launch_script) or {}
        # No record: it is older than this tracking. A record from before "first" existed holds
        # its last write, which errs towards starting the game directly.
        first = entry.get("first", entry.get("time", 0)) if existed else now
        data[launch_script] = {"title": title, "time": now, "first": first, "titles": _titles(entry, title)}
        _gone(data).pop(launch_script, None)


def note_moved(old_script: str, launch_script: str, title: str = "") -> None:
    """Records that the tile of old_script starts launch_script from now on, once Steam has read it."""
    if old_script == launch_script:
        return
    with _state() as data:
        now, gone = time.time(), _gone(data)
        entry = data.pop(old_script, None) or {}
        known = data.get(launch_script) or gone.get(old_script) or {}
        titles = _titles({"titles": [*_titles(entry), *_titles(known)]}, title)
        data[launch_script] = {"title": title or (titles or [""])[-1], "time": now, "first": now, "titles": titles}
        for other in gone.values():
            if other.get("to") == old_script:
                other["to"] = launch_script
        # A tile Steam has never read under its old name needs no other one: the moved one is simply new.
        first = min((e["first"] for e in (entry, gone.get(old_script) or {}) if "first" in e), default=0)
        gone[old_script] = {"to": launch_script, "title": data[launch_script]["title"], "time": now, "first": first}
        gone.pop(launch_script, None)


def note_removed(launch_script: str, title: Optional[str] = None) -> None:
    """Records that a game's tile was removed, with the ones it had before the game was moved. title: its name, None
    when no list had one: then Steam shows nothing either, unless FrameLoad knows better (a copy has no tile)."""
    with _state() as data:
        now, gone = time.time(), _gone(data)
        entry = data.pop(launch_script, None) or gone.get(launch_script) or {}  # there already: Steam had brought it back
        if entry or title is not None:
            gone[launch_script] = {"to": "", "title": entry.get("title") or title or "", "time": now,
                                   "first": entry.get("first", 0)}
        for other in gone.values():
            if other.get("to") == launch_script:
                other.update(to="", time=now)


def former_scripts(launch_script: str) -> List[str]:
    """The launchers a game had before it was moved to where it is."""
    return [old for old, entry in _gone(_load()).items() if entry.get("to") == launch_script]


def titles_of(launch_script: str) -> List[str]:
    return _titles(_load().get(launch_script) or {})


def out_of_reach() -> Dict[str, str]:
    """package -> name of the games with a tile that are on a card or USB drive which is not connected."""
    found = {}
    for script, entry in _load().items():
        library, package = os.path.split(os.path.dirname(script))
        if script != GONE and os.path.basename(library) == "quest-frame" and not os.path.isdir(os.path.dirname(library)):
            found[package] = str(entry.get("title") or package)
    return found


def known_launchers() -> List[str]:
    """The launcher of every game FrameLoad gave a tile, also when its drive is out or it was moved or removed."""
    data = _load()
    return [*(path for path in data if path != GONE), *_gone(data)]


def apply_changes(launch_script: str = "") -> bool:
    """Moves and removes the tiles that a Steam which was running at the time wrote back, of one game (its launcher now)
    or of all. Lasting only while Steam is stopped, or until it exits. True when there were any."""
    from .shortcuts import move_shortcut, tiles_there, unregister_game_from_steam
    changed, there = False, tiles_there()
    for old, entry in _gone(_load()).items():
        new = entry.get("to", "")
        if old not in there or (launch_script and new != launch_script) or (
                new and os.path.isfile(old) and not os.path.isfile(new)):  # the game is back where it was
            continue
        try:
            if new and move_shortcut(old, new, os.path.dirname(new)):
                note_moved(old, new)
                changed = True
            elif not new and not os.path.isfile(old):  # a game that is there again keeps its tile
                changed = unregister_game_from_steam(old) or changed
        except OSError as e:
            print(f"[FrameLoad] The Steam tile of {old} could not be changed: {e}")
    return changed


def _dead_tiles(started: float) -> List[Dict[str, Any]]:
    """What the running Steam still shows of games that were moved or uninstalled. Forgets the ones it has read a list
    without: from then on only the player could bring such a tile back."""
    from .shortcuts import tiles_there
    dead, settled, there = [], {}, tiles_there()
    for old, entry in _gone(_load()).items():
        if entry.get("time", 0) > started:
            if entry.get("first", 0) <= started:
                dead.append(entry)
        elif old in there:
            dead.append(entry)
        else:
            settled[old] = entry
    if settled:
        with _state() as data:
            for old, entry in settled.items():
                if _gone(data).get(old) == entry:
                    del _gone(data)[old]
    return dead


def settle() -> None:
    """For the server, now and then: while Steam is not running, what it wrote back when it exited is put right."""
    if _gone(_load()):
        started = steam_started_at()
        if started is None:
            apply_changes()
        else:
            _dead_tiles(started)


def pending(started: Optional[float] = None) -> List[Dict[str, Any]]:
    """Games whose shortcut first appeared after the running Steam started: not in its library yet.
    A shortcut Steam already had and FrameLoad rewrote since (port, update) is not one of them, and
    FrameLoad's own shortcut is not a game."""
    from .shortcuts import is_frameload_itself

    started = steam_started_at() if started is None else started
    if started is None:
        return []  # Steam is not running: it reads the file fresh on its next start
    with _lock:
        data = _load()
    return [{"launch_script": path, "title": entry.get("title", "")}
            for path, entry in data.items()
            if path != GONE and entry.get("first", entry.get("time", 0)) > started and os.path.isfile(path)
            and not is_frameload_itself({"Exe": path}, title="")]


def is_pending(launch_script: str) -> bool:
    return any(p["launch_script"] == launch_script for p in pending())


APP_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def resync_shortcuts() -> int:
    """Writes the shortcut of every installed game again, and FrameLoad's own where it is missing. Run
    while Steam is stopped: a Steam that exits writes back the list it read at its start, which can lack
    them, and still has the tiles of games that were moved or uninstalled meanwhile. FrameLoad's own entry
    is left alone where it is there (the player may have renamed it or given it other pictures)."""
    from ..installer.artwork import steam_icon
    from ..manager.installed import InstalledManager
    from .shortcuts import know_own_pictures, register_frameload, register_game_in_steam

    count = 0
    games = InstalledManager.list_installed()
    know_own_pictures(games)
    apply_changes()
    if os.path.isfile(os.path.join(APP_DIR, "run.sh")):
        count += 1 if register_frameload(APP_DIR).get("users") else 0
    for game in games:
        anchor = game.get("anchor", "")
        launch_script = os.path.join(anchor, "launch.sh")
        if not os.path.isfile(launch_script) or (InstalledManager.get_game(game["package"]) or {}).get("moved_from"):
            continue  # its shortcut still names another folder, and moves along (StorageManager.repair_returned_games)
        art_dir = os.path.join(anchor, "artwork")
        result = register_game_in_steam(
            title=game.get("title", game["package"]), launch_script_path=launch_script, anchor_dir=anchor,
            icon_path=steam_icon(art_dir), artwork_dir=art_dir, is_vr=bool(game.get("is_vr", True)),
            appid=game.get("appid"))
        count += 1 if result.get("success") else 0
    return count


def can_restart() -> bool:
    """True when Steam runs as the user service FrameLoad knows how to restart (the Frame's session)."""
    try:
        return subprocess.run(["systemctl", "--user", "cat", STEAM_UNIT], capture_output=True, timeout=5).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def restart_steam() -> Dict[str, Any]:
    """Stops Steam, rewrites every shortcut, starts Steam again, in a unit of its own.

    Anything Steam started (this dashboard's window, a running game) ends with it."""
    if not can_restart():
        return {"success": False, "error": "Steam does not run as a user service here. Restart Steam yourself to see new games."}
    repo = APP_DIR
    python = sys.executable or "/usr/bin/python3"
    script = (f"systemctl --user stop {STEAM_UNIT}; sleep 3; "
              f"'{python}' -m frameload.cli sync-shortcuts; "
              f"systemctl --user start {STEAM_UNIT}")
    cmd = ["systemd-run", "--user", "--collect", "--unit", f"frameload-steam-restart-{int(time.time())}",
           f"--working-directory={repo}", f"--setenv=PYTHONPATH={repo}", "bash", "-c", script]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError) as e:
        return {"success": False, "error": str(e)}
    if proc.returncode:
        return {"success": False, "error": (proc.stderr or proc.stdout).strip()[-300:]}
    return {"success": True, "message": "Steam is restarting. New games will be in your library when it is back."}


def status() -> Dict[str, Any]:
    from .shortcuts import damaged_lists
    started = steam_started_at()
    waiting = [p["title"] for p in pending(started)]
    dead = _dead_tiles(started) if started is not None else []
    # A game whose tile Steam brought back from before it was moved: Steam cannot start it either.
    waiting += [title for title in dict.fromkeys(e.get("title", "") for e in dead if e.get("to")) if title not in waiting]
    removed = list(dict.fromkeys(e.get("title") or "a game" for e in dead if not e.get("to")))
    return {
        "running": started is not None,
        "started_at": started,
        "pending": waiting,
        "removed": removed,
        "restart_needed": bool(waiting or removed),
        "can_restart": bool(waiting or removed) and can_restart(),
        "damaged_accounts": damaged_lists(),
    }
