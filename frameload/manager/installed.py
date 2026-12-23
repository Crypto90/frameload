"""Installed games scanner and manager."""
from __future__ import annotations

import contextlib
import glob
import json
import os
import subprocess
import time
from typing import Any, Dict, List, Optional, Set, Tuple

from ..config import ANCHOR_DIR
from ..installer.artwork import artwork_info
from ..system import fsutil
from ..system.fsutil import is_valid_package, tree_stats

# What deployment.json holds as text. The file comes from the drive it lies on, which can be anybody's card.
TEXT_FIELDS = ("title", "kind", "engine", "version_name", "version_code", "xr_runtime", "hand_tracking", "headset",
               "port_error", "installed_by")
_left_out: Set[str] = set()  # folders the log has already named


def read_record(dep_path: str, place: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """A game's deployment.json, with where the game is now: place is the library folder it was found in
    (get_all_anchor_dirs), whatever path and drive were true when the file was written. None when the file is
    unreadable or not this folder's: every action finds a game by its package, which names its folder.

    A card can come back under another path (SD1 while SD is taken). `moved_from` is then where the record says
    the game was; its launcher and Steam shortcut still say so too (StorageManager.repair_returned_games)."""
    folder = os.path.dirname(dep_path)
    package = os.path.basename(folder)
    try:
        with open(dep_path, "r", encoding="utf-8") as f:
            dep = json.load(f)
        if not isinstance(dep, dict):
            raise ValueError("not a record")
    except (OSError, ValueError, RecursionError) as e:
        _leave_out(folder, f"its deployment.json cannot be read ({e})")
        return None
    if not is_valid_package(package) or (dep.get("package") or package) != package:
        _leave_out(folder, "the folder is not named after a game's package")
        return None

    dep["package"] = package
    for key in TEXT_FIELDS:
        if key in dep and not isinstance(dep[key], str):
            value = dep.pop(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                dep[key] = str(value)
    if not isinstance(dep.get("time", 0), (int, float)):
        del dep["time"]
    if "time" not in dep and isinstance(dep.get("installed_at"), (int, float)):
        dep["time"] = dep["installed_at"]  # Windows and Linux apps installed by v1.6.1 and older
    if "appid" in dep:
        try:
            dep["appid"] = int(dep["appid"] or 0)
        except (ValueError, TypeError, OverflowError):
            dep["appid"] = 0

    for key in ("anchor", "base", "moved_from"):
        if key in dep and not (isinstance(dep[key], str) and os.path.isabs(dep[key])):
            del dep[key]
    stored = dep.setdefault("anchor", folder)
    if stored != folder and os.path.realpath(stored) != os.path.realpath(folder):
        if dep.get("base") == stored:
            dep["base"] = folder  # any other base is a game's own folder elsewhere (FramePort on a card): kept
        dep["anchor"] = folder
        if "moved_from" not in dep or _has_game(stored):
            dep["moved_from"] = stored
    dep.setdefault("base", dep["anchor"])
    dep.update(device_id=place["device_id"], device_name=place["device_name"], is_external=place["is_external"])
    return dep


def _leave_out(folder: str, why: str) -> None:
    if folder not in _left_out:
        _left_out.add(folder)
        print(f"[FrameLoad] {folder!r} is not shown in the library: {why}.")


def _has_game(folder: str) -> bool:
    return os.path.exists(os.path.join(folder, "deployment.json"))


def _on_a_card(folder: str) -> bool:
    """Whether a game's folder is on a card or USB drive (<drive>/quest-frame/<package>), going by its path alone:
    the drive can be out. On the internal storage, also under an older home folder, it is in Applications."""
    return os.path.basename(os.path.dirname(os.path.dirname(folder))) != "Applications"


def _at_home(dep: Dict[str, Any]) -> bool:
    """Whether a game's folder is where it was installed or moved to, maybe under a new path (a card is SD1 while SD
    is taken). Else its record names another folder: it is a copy of that one, or what a move made of it."""
    old = dep.get("moved_from")
    return not old or old == dep["anchor"] or (bool(dep["is_external"]) == _on_a_card(old) and not _has_game(old))


def away(dep: Dict[str, Any]) -> str:
    """Where the game itself is when only a copy of it, or what an unfinished move had copied so far, is on the
    internal storage and its card is not connected: that folder, else "". Nothing is to be started from such a copy
    or saved into it: with the card back, the game there is the one that counts again."""
    old = dep.get("moved_from")
    if not old or dep["is_external"] or not _on_a_card(old) or os.path.isdir(os.path.dirname(old)):
        return ""
    # A drive that is connected but has no games folder any more: it was emptied, or its games were moved by hand.
    from .storage import StorageManager
    drive = os.path.realpath(os.path.dirname(os.path.dirname(old)))
    return "" if any(os.path.realpath(d["path"]) == drive for d in StorageManager.get_devices()) else old


def require_drive(dep: Dict[str, Any]) -> None:
    """Raises FileNotFoundError when the game is on a drive that is not connected (away)."""
    if away(dep):
        raise FileNotFoundError(f"{dep.get('title', dep['package'])} is in {away(dep)}, on a drive that is not "
                                "connected. Connect that drive, then try again. If you no longer have it, "
                                f"`frameload move {dep['package']} internal` goes on with the copy that is here.")


def pick_game(found: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Which of a game's folders on several drives is the game: the one its launcher and Steam shortcut start, so
    the one that is played, backed up, updated, moved and uninstalled. The others are copies somebody made, what a
    move that was cut off left (up to v1.6.0 under the game's own name), or a second install by an older version."""
    if len(found) < 2:
        return found[0] if found else None

    game = min(found, key=lambda dep: (not _at_home(dep), -_last_played(dep["base"])))  # else the first
    for dep in found:
        if dep is not game and os.path.realpath(dep.get("moved_from") or "/") == os.path.realpath(game["anchor"]) \
                and is_a_rest(game, dep):
            return dep
    return game


# What every whole game has, whoever installed it, and never loses while it is not played.
PARTS = ("launch.sh", ".last_played", "lepton-app/game.apk", "lepton-data", "lepton-data/internal", "app", "pfx",
         "bin", "data")


# What FrameLoad writes into a game's folder when a setting is saved, v1.6.0 also into what a move had left of one.
WRITTEN = ("launch.sh", "deployment.json", "settings.conf", ".refresh_rate", "framebridge.conf", "artwork.json")


def _files(folder: str) -> Optional[Dict[str, Tuple[int, int]]]:
    """Size and time of every file in a game's folder, looked at inside the container namespace: an app's private
    saves belong to it, and this user may not even list them. None when some of them could not be looked at."""
    if fsutil.podman():
        with contextlib.suppress(ValueError):  # a file name that is not UTF-8
            code, out = fsutil.unshare(["find", folder, "!", "-type", "d", "-printf", "%s %T@ %P\\0"])
            if code == 0:
                entries = (entry.split(" ", 2) for entry in out.split("\0") if entry)
                return {name: (int(size), int(float(when))) for size, when, name in entries}
    found, hidden = {}, []
    for root, _, files in os.walk(folder, onerror=hidden.append):
        for name in files:
            path = os.path.join(root, name)
            with contextlib.suppress(FileNotFoundError):
                found[os.path.relpath(path, folder)] = (os.lstat(path).st_size, int(os.lstat(path).st_mtime))
    return None if hidden else found


def _has_more(here: str, there: str, but: Tuple[str, ...] = (), unplayed: bool = False) -> bool:
    """Whether here has a file that there lacks, or a newer one. Deleting only ever takes files away: then somebody
    went on using here (a mod was added, a setting saved), and it must not be taken for what a move left.
    unplayed: nobody played either since, so a save that differs at all, an older one put back too, says the same."""
    one, two = _files(here), _files(there)
    if one is None or two is None:
        return True  # nothing is given up that cannot be looked at
    for path, (size, when) in one.items():
        name = os.path.basename(path)
        if name in but:
            continue
        if path not in two or when > two[path][1]:
            return True
        if unplayed and path.startswith("lepton-data/") and name != "framebridge.conf" and (size, when) != two[path]:
            return True
    return False


def is_a_rest(old: Dict[str, Any], new: Dict[str, Any]) -> bool:
    """Whether old's folder is only what is left of a game that was moved to new's. Up to v1.6.0 a move deleted the old
    folder under its own name: one that was cut off then left half a game there, its record included."""
    if any(old.get(key) != new.get(key) for key in ("package", "time", "installed_at")):
        return False  # another install: updated since it was copied, or the copy is from another headset
    here, there = old["anchor"], new["anchor"]
    played, then = (play_stats(folder)["last_played"] for folder in (here, there))
    if played and played != then and not (_last_played(there) and not _last_played(here)):
        return False  # it was played after it was copied, so nobody was deleting it
    lost = any(os.path.exists(os.path.join(there, p)) and not os.path.exists(os.path.join(here, p)) for p in PARTS)
    # A game deletes files of its own, too: its saves tell only when it was not played since.
    inside = ["lepton-app/obb", *([f"lepton-data/internal/{old['package']}"] if played else [])]
    if not lost and not any(tree_stats(os.path.join(here, p))[0] < tree_stats(os.path.join(there, p))[0] for p in inside):
        return False
    return not _has_more(here, there, WRITTEN if lost else (), played == then)


def former_places(dep: Dict[str, Any]) -> List[str]:
    """The folders a game's launcher and Steam shortcut may name: where it is, and where it was before its drive
    came back under another path. Not when that place still holds a game, or may (its drive is out): then this one is
    only a copy of it."""
    places, old = [dep["anchor"]], dep.get("moved_from")
    if old and old != dep["anchor"] and not _has_game(old) and not away(dep):
        name = os.path.basename(old)
        if name == dep["package"] or not is_valid_package(name):  # never another game's shortcut
            places.append(old)
    return places


def _last_played(base: str) -> int:
    try:
        with open(os.path.join(base, ".last_played"), "r", encoding="utf-8") as f:
            return int(float(f.read().strip() or 0))
    except (OSError, ValueError, OverflowError):
        return 0


def play_stats(base: str, running: bool = False, now: Optional[float] = None) -> Dict[str, int]:
    """When a game was last played and for how long in total, from what its launch.sh records.
    A game last played before launchers kept these records counts from its launch log's time."""
    now = now or time.time()
    last = _last_played(base)
    total = 0
    try:
        with open(os.path.join(base, ".playtime"), "r", encoding="utf-8") as f:
            for line in f:
                parts = line.split()
                if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                    length = int(parts[1]) - int(parts[0])
                    if 0 < length < 86400:  # a broken clock is not a 3-day session
                        total += length
    except OSError:
        pass
    if not last:
        try:
            last = int(os.path.getmtime(os.path.join(base, "launch.log")))
        except OSError:
            pass
    if running and last and now > last:
        total += min(int(now - last), 86400)  # the session that is still going
    return {"last_played": last, "playtime_seconds": total}


class InstalledManager:
    @staticmethod
    def get_all_anchor_dirs() -> List[Dict[str, Any]]:
        """Returns all anchor directories across internal SSD and mounted MicroSD/external drives."""
        from .storage import StorageManager
        anchors = [{
            "device_id": "internal",
            "device_name": "Internal Storage",
            "path": ANCHOR_DIR,
            "is_external": False,
            "mount_path": os.path.expanduser("~"),
        }]
        seen_paths = {os.path.realpath(ANCHOR_DIR)}
        try:
            for dev in StorageManager.get_devices():
                if dev.get("is_external"):
                    ext_anchor = os.path.join(dev["path"], "quest-frame")
                    rp = os.path.realpath(ext_anchor) if os.path.exists(ext_anchor) else ext_anchor
                    if rp not in seen_paths:
                        anchors.append({
                            "device_id": dev["id"],
                            "device_name": dev["name"],
                            "path": ext_anchor,
                            "is_external": True,
                            "mount_path": dev["path"],
                        })
                        seen_paths.add(rp)
        except Exception:
            pass
        return anchors

    @staticmethod
    def list_installed() -> List[Dict[str, Any]]:
        """Scans internal SSD and mounted MicroSD cards for installed games. A game with folders on two drives is
        listed once, as the one every action uses (pick_game)."""
        from .sessions import summary as last_session  # sessions reads deployment.json through this module
        games = []
        try:
            running_containers = InstalledManager._get_running_lepton_containers()
        except Exception:
            running_containers = []
        try:
            anchors = InstalledManager.get_all_anchor_dirs()
        except Exception:
            anchors = [{
                "device_id": "internal",
                "device_name": "Internal Storage",
                "path": ANCHOR_DIR,
                "is_external": False,
                "mount_path": os.path.expanduser("~"),
            }]

        for anchor_info in anchors:
            anchor_dir = anchor_info.get("path")
            if not anchor_dir or not os.path.isdir(anchor_dir):
                continue
            pattern = os.path.join(glob.escape(anchor_dir), "*/deployment.json")

            for dep_path in sorted(glob.glob(pattern)):
                try:
                    dep = read_record(dep_path, anchor_info)
                    if not dep or InstalledManager.is_copy(dep, anchors):
                        continue

                    pkg = dep["package"]
                    game_anchor = os.path.dirname(dep_path)
                    base = dep["base"]
                    appid = dep.get("appid", 0)

                    # Check files status
                    apk_path = os.path.join(base, "lepton-app/game.apk")
                    apk_present = os.path.isfile(apk_path)
                    apk_size = os.path.getsize(apk_path) if apk_present else 0

                    # Artwork
                    art_dir = os.path.join(game_anchor, "artwork")

                    # Running status
                    is_running = f"lepton-steamlaunch-{appid}" in running_containers if appid else False
                    gameid = (appid << 32) | 0x02000000 if appid > 0 else 0

                    games.append({
                        "package": pkg,
                        "title": dep.get("title", pkg),
                        "appid": appid,
                        "gameid": gameid,
                        "base": base,
                        "anchor": game_anchor,
                        "device_id": dep["device_id"],
                        "device_name": dep["device_name"],
                        "is_external": bool(dep["is_external"]),
                        "kind": dep.get("kind", "quest"),
                        "is_vr": bool(dep.get("is_vr", True)),
                        "engine": dep.get("engine", "Unknown"),
                        "version_name": dep.get("version_name", "1.0"),
                        "version_code": dep.get("version_code", "1"),
                        "apk_present": apk_present,
                        "apk_size": apk_size,
                        "installed_time": dep.get("time", 0),
                        "settings": dep.get("settings", {}) if isinstance(dep.get("settings"), dict) else {},
                        "xr_runtime": dep.get("xr_runtime", ""),
                        "framebridge": bool(dep.get("framebridge", False)),
                        "hand_tracking": dep.get("hand_tracking", "none"),
                        # The headset a ported game is told it runs on, and the display rate it asked for.
                        "headset": dep.get("headset", ""),
                        "game_refresh_rate": int(dep.get("game_refresh_rate") or 0),
                        "compat": dep.get("compat", {}) if isinstance(dep.get("compat"), dict) else {},
                        "port_failed": bool(dep.get("port_failed", False)),
                        "port_error": dep.get("port_error", ""),
                        # Which app source it came from ({"source": "file"} for a file); None for installs
                        # made before FrameLoad recorded it.
                        "origin": dep.get("origin") if isinstance(dep.get("origin"), dict) else None,
                        "is_running": is_running,
                        **play_stats(base, is_running),
                        "last_session": last_session(pkg),  # how its last session ended (What Happened)
                        "artwork": artwork_info(art_dir, pkg, dep.get("title", pkg)) if os.path.isdir(art_dir) else None,
                        "thumbnail_url": f"/api/installed/artwork/{pkg}" if os.path.isdir(art_dir) else f"/api/thumbnail/{pkg}",
                    })
                except Exception as e:
                    print(f"[FrameLoad] Error parsing installed game {dep_path}: {e}")
                    continue
        return games

    @staticmethod
    def get_game(package_name: str) -> Optional[Dict[str, Any]]:
        """What deployment.json says about an installed game, and where the game is (read_record). The one that is
        played when several drives have a folder of it (pick_game)."""
        if not is_valid_package(package_name):
            return None
        found = []
        for anchor_info in InstalledManager.get_all_anchor_dirs():
            dep_path = os.path.join(anchor_info["path"], package_name, "deployment.json")
            dep = read_record(dep_path, anchor_info) if os.path.isfile(dep_path) else None
            if dep:
                found.append(dep)
        return pick_game(found)

    @staticmethod
    def is_copy(dep: Dict[str, Any], places: List[Dict[str, Any]]) -> bool:
        """Whether another of these library folders has the game itself, and dep's folder is one that no action uses
        (pick_game)."""
        records = [os.path.join(place["path"], dep["package"], "deployment.json") for place in places]
        if sum(map(os.path.isfile, records)) < 2:
            return False
        game = InstalledManager.get_game(dep["package"])
        return bool(game) and os.path.realpath(game["anchor"]) != os.path.realpath(dep["anchor"])

    @staticmethod
    def _get_running_lepton_containers() -> List[str]:
        try:
            res = subprocess.run(["podman", "ps", "--format", "{{.Names}}"], capture_output=True, text=True)
            if res.returncode == 0:
                return res.stdout.split()
        except OSError:
            pass
        return []
