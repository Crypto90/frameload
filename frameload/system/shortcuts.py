"""Steam non-Steam game shortcuts and grid artwork coordinator."""
from __future__ import annotations

import contextlib
import glob
import hashlib
import json
import os
import re
import shutil
import threading
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from ..config import HOME, STEAM_DIR
from .fsutil import file_lock, write_file, write_json
from .steam_vdf import VdfError, shortcut_appid, vdf_decode, vdf_encode

MAX_VDF_BACKUPS = 5
MAX_VDF_DAYS = 7
GAME_TAGS = ("FrameLoad VR", "FrameLoad 2D")


def get_steam_users() -> List[str]:
    userdata = os.path.join(STEAM_DIR, "userdata")
    if not os.path.isdir(userdata):
        for alt in [
            os.path.join(HOME, ".steam/steam/userdata"),
            os.path.join(HOME, ".local/share/Steam/userdata"),
            os.path.join(HOME, ".steam/root/userdata"),
            os.path.join(HOME, ".var/app/com.valvesoftware.Steam/.local/share/Steam/userdata"),
            os.path.join(HOME, ".var/app/com.valvesoftware.Steam/.steam/steam/userdata"),
        ]:
            if os.path.isdir(alt):
                userdata = alt
                break
    if not os.path.isdir(userdata):
        return []
    return sorted(d for d in os.listdir(userdata) if d.isdigit() and d != "0")


def get_active_steam_user() -> Optional[str]:
    loginusers = os.path.join(STEAM_DIR, "config/loginusers.vdf")
    users = get_steam_users()
    if not users:
        return None
    if os.path.isfile(loginusers):
        try:
            with open(loginusers, "r", encoding="utf-8", errors="replace") as f:
                text = f.read()
            for sid, body in re.findall(r'"(\d{17})"\s*\{([^}]*)\}', text):
                if re.search(r'"MostRecent"\s+"1"', body):
                    # SteamID64 base offset
                    account_id = str(int(sid) - 76561197960265728)
                    if account_id in users:
                        return account_id
        except OSError:
            pass
    return users[0] if users else None


def list_of(user: str) -> str:
    """A Steam account's list of non-Steam games."""
    return os.path.join(STEAM_DIR, "userdata", user, "config/shortcuts.vdf")


_lists = threading.RLock()  # one change to a list at a time in this process; file_lock() for the others
_left_as: Dict[str, bytes] = {}  # what this process wrote last, by list
_damaged: Dict[str, bytes] = {}  # what was damaged when it was read last: nobody is still writing that


def backup_vdf(vdf_path: str) -> None:
    """Keeps the list as it is before FrameLoad changes it: the last MAX_VDF_BACKUPS states somebody else wrote (one
    for a whole batch of changes, however many games it is about) and the first state of each of the last days."""
    if not os.path.isfile(vdf_path):
        return
    with open(vdf_path, "rb") as f:
        data = f.read()
    kept = [(f"{vdf_path}.daily-", "%Y%m%d", MAX_VDF_DAYS)]
    if _left_as.get(vdf_path) != data:
        kept.append((f"{vdf_path}.backup-", "%Y%m%d-%H%M%S", MAX_VDF_BACKUPS))
    for start, when, most in kept if data else ():
        name = start + time.strftime(when)
        if os.path.exists(name):
            continue
        write_file(name, data)
        for old in sorted(glob.glob(f"{glob.escape(start)}*"))[:-most]:
            with contextlib.suppress(OSError):
                os.remove(old)


def _parse(data: bytes) -> Dict[str, Any]:
    """The root of a list. Raises VdfError for one that FrameLoad could not write again exactly as it is."""
    try:
        root = vdf_decode(data)
    except RecursionError:
        raise VdfError("Malformed VDF: too deep") from None
    if vdf_encode(root) not in (data, data + b"\x08"):
        raise VdfError("Malformed VDF: it ends too early or holds something unknown")
    return root


def _read_list(vdf_path: str, tries: int = 5) -> Tuple[bytes, Dict[str, Any]]:
    """(what the file holds, its root). A file that is empty or makes no sense is read again for a moment: Steam may
    be writing it. Then a damaged one raises VdfError, and of an empty one the newest backup counts: every tile in it
    is gone from the file, and a list with only the new game would replace them for good."""
    data = b""
    for left in range(tries - 1, -1, -1):
        try:
            with open(vdf_path, "rb") as f:
                data = f.read()
        except FileNotFoundError:
            return b"", {"shortcuts": {}}
        try:
            if data:
                return data, _parse(data)
        except VdfError:
            if not left or _damaged.get(vdf_path) == data:
                _damaged[vdf_path] = data
                raise
        if left:
            time.sleep(0.2)
    for backup in sorted(glob.glob(f"{glob.escape(vdf_path)}.backup-*"), reverse=True):
        with contextlib.suppress(OSError, VdfError), open(backup, "rb") as f:
            root = _parse(f.read())
            if root:
                print(f"[FrameLoad] {vdf_path} is empty; going on with {backup}")
                return b"", root
    return b"", {"shortcuts": {}}


def _field(entry: Dict[str, Any], name: str) -> str:
    """What an entry calls a field: Steam writes "AppName" where it once wrote "appname", and reads either."""
    if name in entry:
        return name
    return next((key for key in entry if key.lower() == name.lower()), name)


def _get(entry: Dict[str, Any], name: str, default: Any = "") -> Any:
    return entry.get(_field(entry, name), default)


def _tiles(root: Dict[str, Any]) -> Dict[str, Any]:
    """The entries of a list, by their number."""
    tiles = root.setdefault(_field(root, "shortcuts"), {})
    if not isinstance(tiles, dict):
        raise VdfError("Malformed VDF: no list of shortcuts")
    return tiles


def _with_exe(tiles: Dict[str, Any], exe: str) -> List[Dict[str, Any]]:
    return [v for v in tiles.values() if isinstance(v, dict) and _get(v, "Exe") == exe]


def _keep_only(tiles: Dict[str, Any], stays: Callable[[Any], bool]) -> None:
    entries = [v for v in tiles.values() if stays(v)]
    tiles.clear()
    tiles.update({str(i): v for i, v in enumerate(entries)})


def change_list(vdf_path: str, change: Callable[[Dict[str, Any]], Any]) -> Any:
    """The only way FrameLoad writes shortcuts.vdf. change(tiles) gets the entries as they are now, by their number,
    changes the ones it is about and returns something true when it did; that is returned. It can be called again when
    Steam writes the file at the same moment. Everything it does not touch stays as it is, byte for byte.

    Raises VdfError for a damaged list, which stays untouched, and OSError when it cannot be written."""
    with _lists, file_lock(vdf_path + ".lock"):
        for _ in range(5):
            before, root = _read_list(vdf_path)
            result = change(_tiles(root))
            after = vdf_encode(root)
            if not result or after == before:
                return result
            with contextlib.suppress(FileNotFoundError), open(vdf_path, "rb") as f:
                if f.read() != before:
                    continue
            backup_vdf(vdf_path)
            write_file(vdf_path, after)
            _left_as[vdf_path] = after
            return result
    raise OSError("Steam is writing its list of games at the moment. Try again.")


def _why(e: Exception) -> str:
    """Why a list was left as it is, for the player."""
    return "Steam's list of games is damaged" if isinstance(e, VdfError) else str(getattr(e, "strerror", "") or e)


def _own_icon(icon: str, start_dir: str) -> bool:
    """Whether a tile's icon is the one from the game's own artwork folder, on whichever drive that was."""
    folder, name = os.path.split(os.path.dirname(icon))
    return not icon or (name == "artwork" and os.path.basename(folder) == os.path.basename(start_dir.rstrip("/")))


def upsert_shortcut(
    vdf_path: str,
    exe: str,
    title: str,
    start_dir: str,
    icon: str = "",
    tag: str = "FrameLoad VR",
    tags: Optional[List[str]] = None,
    openvr: bool = True,
    launch_options: str = "",
    written: Iterable[str] = (),
    appid: Optional[int] = None
) -> int:
    """Adds or updates a non-Steam shortcut in shortcuts.vdf. appid: the id a new one gets, else it comes from the title.

    Of a tile that is there only what starts the game changes, and whether it is a VR game. What the player can set in
    Steam (name, icon, launch options, hidden, categories, overlay) stays; its name and icon change only while they
    are still FrameLoad's: written are the names FrameLoad gave it."""
    new = {
        "appid": appid or shortcut_appid(exe, title), "appname": title, "Exe": exe, "StartDir": start_dir, "icon": icon,
        "ShortcutPath": "", "LaunchOptions": launch_options, "IsHidden": 0, "AllowDesktopConfig": 1, "AllowOverlay": 1,
        "OpenVR": 1 if openvr else 0, "Devkit": 0, "DevkitGameID": "", "DevkitOverrideAppID": 0, "LastPlayTime": 0,
        "FlatpakAppID": "", "tags": {str(i): t for i, t in enumerate(dict.fromkeys([tag, *(tags or [])]))},
    }

    def change(tiles: Dict[str, Any]) -> int:
        entry = next(iter(_with_exe(tiles, exe)), None)
        if entry is None:
            numbers = [int(k) for k in tiles if k.isdigit()]
            entry = tiles[str(max(numbers + [-1]) + 1)] = {}
        else:
            name = str(_get(entry, "appname"))
            # A tile's id comes from the name it was made with: with the same name still, nobody changed it.
            ident = entry.setdefault(_field(entry, "appid"), shortcut_appid(exe, name))
            own_name = name in written or ident == shortcut_appid(exe, name)
            for key, is_own in (("appname", own_name), ("icon", bool(icon) and _own_icon(_get(entry, "icon"), start_dir)),
                                ("OpenVR", True), ("StartDir", True), ("LaunchOptions", bool(launch_options))):
                if is_own:
                    entry[_field(entry, key)] = new[key]
            marks = _get(entry, "tags", None)
            if isinstance(marks, dict) and tag in GAME_TAGS:  # installed again as 2D or as VR
                for key, mark in marks.items():
                    marks[key] = tag if mark in GAME_TAGS else mark
        for key, value in new.items():
            entry.setdefault(_field(entry, key), value)
        return int(_get(entry, "appid", 0) or 0) or new["appid"]

    return change_list(vdf_path, change)


def tiles_there() -> Set[str]:
    """What the tiles in every list start. One that cannot be read counts as empty."""
    found: Set[str] = set()
    for user in get_steam_users():
        with contextlib.suppress(OSError, VdfError):
            found |= {str(_get(v, "Exe")).strip('"') for v in _tiles(_read_list(list_of(user))[1]).values() if isinstance(v, dict)}
    return found


def steam_shortcut_appid(launch_script_path: str, user: Optional[str] = None) -> Optional[int]:
    """The appid of the game's shortcut in the active Steam user's shortcuts.vdf: what steam://rungameid
    must name. 0 when the list has no shortcut for it (a Steam that was running at install wrote its
    older list back on exit), None when that cannot be told."""
    user = user or get_active_steam_user()
    if not user or not os.path.isfile(list_of(user)):
        return None
    try:
        found = _with_exe(_tiles(_read_list(list_of(user))[1]), f'"{launch_script_path}"')
        return (int(_get(found[0], "appid", 0) or 0) & 0xFFFFFFFF or None) if found else 0
    except (OSError, VdfError, TypeError, ValueError):
        return None


def game_appid(launch_script_path: str, title: str, recorded: Any = None) -> int:
    """The appid an install gives a game: the one its Steam shortcut has. Steam keeps the id a shortcut was made with,
    also when the game has another title since. A game without a shortcut keeps the id in its record (recorded), and a new
    one gets the id its shortcut will have."""
    kept = recorded if isinstance(recorded, int) and not isinstance(recorded, bool) else 0
    return steam_shortcut_appid(launch_script_path) or kept or shortcut_appid(f'"{launch_script_path}"', title)


def _remove_where(vdf_path: str, matches: Callable[[Dict[str, Any]], bool]) -> List[Dict[str, Any]]:
    """Removes every shortcut for which matches(entry) is true and returns them."""
    if not os.path.isfile(vdf_path):
        return []

    def change(tiles: Dict[str, Any]) -> List[Dict[str, Any]]:
        gone = [v for v in tiles.values() if isinstance(v, dict) and matches(v)]
        if gone:
            _keep_only(tiles, lambda v: not any(v is g for g in gone))
        return gone

    return change_list(vdf_path, change)


def _ids(entries: List[Dict[str, Any]]) -> List[int]:
    return [_get(v, "appid") for v in entries if isinstance(_get(v, "appid"), int)]


def remove_shortcut_by_exe(vdf_path: str, exe: str) -> bool:
    """Removes a shortcut matching exe."""
    return bool(_remove_where(vdf_path, lambda entry: _get(entry, "Exe") == exe))


def remove_shortcuts_where(vdf_path: str, matches: Callable[[Dict[str, Any]], bool]) -> List[int]:
    """Removes every shortcut for which matches(entry) is true, returning the removed appids."""
    return _ids(_remove_where(vdf_path, matches))


def remove_shortcut_by_title_or_exe(vdf_path: str, title: str = "", exe_substring: str = "") -> List[int]:
    """Removes shortcuts matching title or containing exe_substring, returning removed appids."""
    def matches(v: Dict[str, Any]) -> bool:
        appname = str(_get(v, "appname"))
        exe = str(_get(v, "Exe"))
        match_title = bool(title and appname and appname.strip().lower() == title.strip().lower())
        match_exe = bool(exe_substring and exe and exe_substring.lower() in exe.lower())
        return match_title or match_exe
    return remove_shortcuts_where(vdf_path, matches)


def is_frameload_itself(entry: Dict[str, Any], title: str = "FrameLoad") -> bool:
    """True for FrameLoad's own shortcut (its run.sh), never for a game it installed.

    Games live in a quest-frame folder, which may sit on a drive whose name contains "FrameLoad".
    """
    exe = str(_get(entry, "Exe")).strip().strip('"').replace("\\", "/")
    if "/quest-frame/" in exe:
        return False
    if title and str(_get(entry, "appname")).strip().lower() == title.strip().lower():
        return True
    return exe.endswith("/run.sh") and os.path.isfile(os.path.join(os.path.dirname(exe), "frameload", "cli.py"))


ARTWORK_SLOTS = {
    "p": ("poster", "cover", "portrait"),  # Vertical 600x900
    "": ("banner", "landscape", "header"), # Horizontal 460x215
    "_hero": ("hero", "background"),       # Wide 1920x620
    "_logo": ("logo", "clearlogo"),        # Transparent logo
    "_icon": ("icon", "thumb"),            # Square icon
}
PICTURES = (".png", ".jpg", ".jpeg", ".webp")


def _slot_source(artwork_dir: str, suffix: str) -> str:
    """The picture a game's artwork folder has for one of Steam's slots, "" for none."""
    for name in ARTWORK_SLOTS[suffix]:
        for ext in PICTURES:
            if os.path.isfile(os.path.join(artwork_dir, f"{name}{ext}")):
                return os.path.join(artwork_dir, f"{name}{ext}")
    return ""


def _slot_files(grid_dir: str, appid: int, suffix: str) -> List[str]:
    """What Steam shows in a slot. Its <appid>.json is where the player put the logo, not a picture."""
    return [f for f in glob.glob(os.path.join(glob.escape(grid_dir), f"{appid}{suffix}.*")) if not f.endswith((".json", ".tmp"))]


def _sum(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def _picture_record() -> str:
    """Which of Steam's grid files are FrameLoad's: {"<account>/<file>": checksum}. Any other is the player's own."""
    from . import steam_session
    return os.path.join(os.path.dirname(steam_session.STATE_FILE), "steam_pictures.json")


def _change_pictures(change: Callable[[Dict[str, str]], None]) -> None:
    path = _picture_record()
    with _lists, file_lock(path + ".lock"):
        known = _own_pictures()
        before = dict(known)
        change(known)
        if known != before:
            with contextlib.suppress(OSError):
                write_json(path, known)


def _own_pictures() -> Dict[str, str]:
    try:
        with open(_picture_record(), "r", encoding="utf-8") as f:
            known = json.load(f)
        return known if isinstance(known, dict) else {}
    except (OSError, ValueError):
        return {}


def install_grid_artwork(user_id: str, appid: int, artwork_dir: str) -> Dict[str, str]:
    """Copies poster, banner, hero, logo, icon to Steam's grid folder. A slot with a picture the player chose in Steam
    keeps it. Returns the files that are FrameLoad's now, by slot."""
    grid_dir = os.path.join(STEAM_DIR, "userdata", user_id, "config/grid")
    os.makedirs(grid_dir, exist_ok=True)
    installed: Dict[str, str] = {}
    known = _own_pictures()
    for suffix in ARTWORK_SLOTS:
        src = _slot_source(artwork_dir, suffix)
        if not src:
            continue
        there = _slot_files(grid_dir, appid, suffix)
        new = _sum(src)
        if any(_sum(old) not in (new, known.get(f"{user_id}/{os.path.basename(old)}")) for old in there):
            continue
        dest = os.path.join(grid_dir, f"{appid}{suffix}{os.path.splitext(src)[1]}")
        if dest not in there or _sum(dest) != new:
            shutil.copy2(src, dest + ".tmp")
            os.replace(dest + ".tmp", dest)
        for old in there:
            if old != dest:
                with contextlib.suppress(OSError):
                    os.remove(old)
        installed[suffix or "banner"] = dest
    _change_pictures(lambda now: now.update({f"{user_id}/{os.path.basename(f)}": _sum(f) for f in installed.values()}))
    return installed


def know_own_pictures(games: List[Dict[str, Any]]) -> None:
    """FrameLoad up to v1.6.1 kept no record of the pictures it gave Steam: they are the ones that are the same as in
    the game's artwork folder. Called before any of those is replaced. games: package and anchor of each."""
    known, found = _own_pictures(), {}
    for user in get_steam_users():
        grid_dir = os.path.join(STEAM_DIR, "userdata", user, "config/grid")
        with contextlib.suppress(OSError, VdfError):
            tiles = _tiles(_read_list(list_of(user))[1])
            for game in games:
                art_dir = os.path.join(game["anchor"], "artwork")
                for entry in _with_exe(tiles, f'"{game["anchor"]}/launch.sh"'):
                    for suffix in ARTWORK_SLOTS:
                        src = _slot_source(art_dir, suffix)
                        for old in _slot_files(grid_dir, int(_get(entry, "appid", 0) or 0) & 0xFFFFFFFF, suffix) if src else ():
                            name = f"{user}/{os.path.basename(old)}"
                            if name not in known and os.path.getsize(old) == os.path.getsize(src) and _sum(old) == _sum(src):
                                found[name] = _sum(old)
    if found:
        _change_pictures(lambda now: now.update({**found, **now}))


def _remove_pictures(user: str, appids: Iterable[int]) -> None:
    """Deletes the pictures of tiles that are gone, unless another tile has the same id."""
    with contextlib.suppress(OSError, VdfError):
        used = {int(_get(v, "appid", 0) or 0) & 0xFFFFFFFF for v in _tiles(_read_list(list_of(user))[1]).values()
                if isinstance(v, dict)}
        for appid in {int(a) & 0xFFFFFFFF for a in appids if a} - used:
            for art in glob.glob(os.path.join(glob.escape(os.path.join(STEAM_DIR, "userdata", user, "config/grid")), f"{appid}*")):
                with contextlib.suppress(OSError):
                    os.remove(art)
            _change_pictures(lambda now, mine=f"{user}/{appid}": [now.pop(n) for n in list(now) if n.startswith(mine)])


def refresh_grid_artwork(launch_script_path: str, artwork_dir: str) -> Dict[str, Dict[str, str]]:
    """Copies a game's current artwork into every Steam user's grid folder, under the id its
    shortcut has. Steam shows changed grid files after a restart at the latest."""
    exe = f'"{launch_script_path}"'
    done: Dict[str, Dict[str, str]] = {}
    for user in get_steam_users():
        try:
            found = _with_exe(_tiles(_read_list(list_of(user))[1]), exe)
        except (OSError, VdfError):
            continue
        if found and _get(found[0], "appid", 0):
            done[user] = install_grid_artwork(user, int(_get(found[0], "appid")) & 0xFFFFFFFF, artwork_dir)
    return done


def move_shortcut(old_launch_script: str, new_launch_script: str, start_dir: str) -> bool:
    """Points a game's existing shortcut at its new folder, in every Steam user's list. Its id, and so
    its pictures, play time and launch options, stay. False when no list had the old path."""
    old, new = f'"{old_launch_script}"', f'"{new_launch_script}"'
    moved = False

    def change(tiles: Dict[str, Any]) -> bool:
        olds, news = _with_exe(tiles, old), _with_exe(tiles, new)
        if not olds:
            return False
        if news:  # one of each: Steam wrote the old one back after FrameLoad had made a new one. The one used stays.
            stays = max(olds + news, key=lambda v: int(_get(v, "LastPlayTime", 0) or 0))
            _keep_only(tiles, lambda v: v is stays or not any(v is o for o in olds + news))
            olds = [stays]
        for entry in olds:
            icon = _get(entry, "icon")
            if icon and _own_icon(icon, start_dir):
                entry[_field(entry, "icon")] = os.path.join(start_dir, "artwork", os.path.basename(icon))
            entry[_field(entry, "Exe")], entry[_field(entry, "StartDir")] = new, start_dir
        return True

    for user in get_steam_users():
        if os.path.isfile(list_of(user)):
            with contextlib.suppress(VdfError):  # damaged: it stays as it is, and the others get theirs
                moved = change_list(list_of(user), change) or moved
    return moved


def register_frameload(app_dir: str) -> Dict[str, Any]:
    """Writes FrameLoad's own shortcut (its run.sh, with the artwork it ships) for every Steam user whose
    list lacks a working one; install.sh, its updates and Restart Steam Now call this. A tile that is
    there stays as the player set it (name, pictures, launch options); one whose run.sh is gone (an
    install in another folder) is replaced."""
    assets = os.path.join(app_dir, "frameload", "web", "static", "assets")
    users = []
    for user in get_steam_users():
        vdf_path = list_of(user)
        try:
            entries = [v for v in _tiles(_read_list(vdf_path)[1]).values() if isinstance(v, dict)]
        except (OSError, VdfError):
            continue  # a list FrameLoad cannot read is not written over
        own = [e for e in entries if is_frameload_itself(e)]
        if any(os.path.isfile(str(_get(e, "Exe")).strip().strip('"')) for e in own):
            continue
        for stale in own:
            remove_shortcut_by_exe(vdf_path, str(_get(stale, "Exe")))
        users.append(user)
    if not users:
        return {"success": True, "users": {}, "unchanged": True}
    return register_game_in_steam(
        title="FrameLoad",
        launch_script_path=os.path.join(app_dir, "run.sh"),
        anchor_dir=app_dir,
        icon_path=os.path.join(assets, "icon.png"),
        artwork_dir=assets,
        is_vr=False,
        users=users,
    )


def register_game_in_steam(
    title: str,
    launch_script_path: str,
    anchor_dir: str,
    icon_path: str = "",
    artwork_dir: str = "",
    is_vr: bool = True,
    launch_options: str = "",
    users: Optional[List[str]] = None,
    appid: Optional[int] = None
) -> Dict[str, Any]:
    """Registers a game shortcut in all Steam users' libraries (or the given users') with full artwork. An account whose
    list is damaged or cannot be written is left out: skipped says why, by account. appid: the game's own (game_appid),
    for lists that have no shortcut of it yet."""
    from . import steam_session
    users = get_steam_users() if users is None else users
    if not users:
        return {"success": False, "error": "No Steam users found on system"}

    exe = f'"{launch_script_path}"'
    appid = int(appid or shortcut_appid(exe, title))
    results: Dict[str, Any] = {}
    skipped: Dict[str, str] = {}
    # A Steam that was running when the game moved has written its old tile back since: it moves again.
    existed = not steam_session.apply_changes(launch_script_path)
    written = steam_session.titles_of(launch_script_path)

    for user in users:
        # Steam names grid files after the id stored in the shortcut, which keeps the value it got
        # when the shortcut was first made (an older title gave another id).
        try:
            # Rewriting a shortcut (after a port, update or reinstall) does not make it new to a running Steam.
            there = bool(_with_exe(_tiles(_read_list(list_of(user))[1]), exe))
            user_appid = upsert_shortcut(
                vdf_path=list_of(user),
                exe=exe,
                title=title,
                start_dir=anchor_dir,
                icon=icon_path,
                tag="FrameLoad VR" if is_vr else "FrameLoad 2D",
                openvr=is_vr,
                launch_options=launch_options,
                written=written,
                appid=appid
            )
        except (OSError, VdfError) as e:
            skipped[user] = _why(e)
            print(f"[FrameLoad] The Steam list of account {user} was left as it is, without {title}: {e}")
            continue
        existed = existed and there
        user_appid = int(user_appid or appid) & 0xFFFFFFFF
        art = {}
        if artwork_dir and os.path.isdir(artwork_dir):
            art = install_grid_artwork(user, user_appid, artwork_dir)
        results[user] = {"appid": user_appid, "artwork": art}

    if not results:
        return {"success": False, "error": f"Steam's list of games could not be changed ({next(iter(skipped.values()))})",
                "skipped": skipped, "users": {}}
    steam_session.note_written(launch_script_path, title, existed=existed)

    return {
        "success": True,
        "appid": appid,
        "gameid": (int(appid) << 32) | 0x02000000,
        "users": results,
        "skipped": skipped,
    }


def unregister_game_from_steam(launch_script_path: str, appid: Optional[int] = None,
                               problems: Optional[List[str]] = None) -> bool:
    """Removes a shortcut and its grid artwork from all Steam users. Why an account still has it goes to problems."""
    from . import steam_session
    exes = {f'"{path}"' for path in (launch_script_path, *steam_session.former_scripts(launch_script_path))}
    any_removed, title = False, None

    for user in get_steam_users():
        try:
            gone = _remove_where(list_of(user), lambda entry: _get(entry, "Exe") in exes)
        except (OSError, VdfError) as e:
            if problems is not None:
                problems.append(_why(e))
            continue
        any_removed = any_removed or bool(gone)
        title = title or (str(_get(gone[0], "appname")) if gone else None)
        _remove_pictures(user, [appid or 0, *_ids(gone)])
    steam_session.note_removed(launch_script_path, title)
    return any_removed


def unregister_app_from_steam(title: str = "FrameLoad") -> bool:
    """Removes FrameLoad's own shortcut and its grid artwork (poster, banner, hero, logo, icon) from all Steam users."""
    any_removed = False
    for user in get_steam_users():
        try:
            gone = _remove_where(list_of(user), lambda entry: is_frameload_itself(entry, title))
        except (OSError, VdfError) as e:
            print(f"[FrameLoad] The Steam list of account {user} was left as it is: {e}")
            continue
        any_removed = any_removed or bool(gone)
        _remove_pictures(user, _ids(gone))
    return any_removed


def damaged_lists() -> List[str]:
    """The Steam accounts whose list FrameLoad cannot read, so it leaves it alone."""
    damaged = []
    for user in get_steam_users():
        try:
            _read_list(list_of(user))
        except VdfError:
            damaged.append(user)
        except OSError:
            pass
    return damaged
