"""Where an app is installed, and how the files of an installed one are replaced. Shared by the installers for
Lepton, Windows and Linux apps.

An install holds the app still from its first step to its last (target): nothing else may change it, it must not be
running, and it cannot be started, because launch.sh takes the same lock. New files are copied beside the present ones
and take their place only once all of them are there (Target.put), so an install that fails leaves the app as it was.
"""
from __future__ import annotations

import contextlib
import errno
import fcntl
import glob
import json
import os
import shutil
import time
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, Optional, Tuple

from ..system import fsutil
from ..system.fsutil import GameBusy

INCOMING = ".incoming"  # the end of a new file's name until all of them are there
ROOM = 32 * 1024 * 1024  # what an install writes besides the app's files: pictures, launcher, records
WAIT = 3.0  # seconds an install waits for a game that is just being closed or started
LAUNCH_LOCK = ".launch.lock"
UPDATING = "FrameLoad was updating this game at that moment. Start it again when the update is done."

TITLE_LENGTH = 200

Files = List[Tuple[str, str]]  # (from, to) of files, and of folders that have to be there


class GameRunning(GameBusy):
    """The app is running, so its files stay as they are. kind: FrameLoad has no Stop for a Windows or Linux app, and one
    that hangs can have no window either."""

    def __init__(self, title: str, package: str, kind: str = "quest") -> None:
        super().__init__(f"{title} is running. Close it, then try again. Nothing was changed." if kind in ("quest", "flat") else
                         f"{title} is running. Close it, then try again. If you see nothing of it, restart the headset. "
                         "Nothing was changed.")
        self.title, self.package = title, package


class InstalledElsewhere(RuntimeError):
    """The player chose a drive, and the app is on another one. A second copy would start without its saves."""

    def __init__(self, title: str, place: Dict[str, Any]) -> None:
        super().__init__(f"{title} is already installed on {place['device_name']}. Install the new version there. "
                         "To have it on another drive, move it in the Storage tab first.")
        self.device_id, self.device_name = place["device_id"], place["device_name"]


def clean_title(title: Any, fallback: str) -> str:
    """An app's name comes out of its APK or a file name and goes into Steam's shortcut list, launch.sh and the library:
    one line of ordinary characters."""
    text = "".join(" " if unicodedata.category(c) in ("Cc", "Cs") else c for c in str(title or ""))
    return " ".join(text.split())[:TITLE_LENGTH].rstrip() or fallback


def installed_places(package: str) -> List[Dict[str, Any]]:
    """The library folders (InstalledManager.get_all_anchor_dirs) that hold this app: none or one, and more when an
    older version installed it twice or there is a copy. The first is the one Play and every other action use."""
    from ..manager.installed import InstalledManager
    if not fsutil.is_valid_package(package):
        return []
    places = [place for place in InstalledManager.get_all_anchor_dirs()
              if os.path.isfile(os.path.join(place["path"], package, "deployment.json"))]
    game = InstalledManager.get_game(package) if len(places) > 1 else None
    if game:
        here = os.path.realpath(game["anchor"])
        places.sort(key=lambda place: os.path.realpath(os.path.join(place["path"], package)) != here)
    return places


def installed_version(package: str) -> str:
    """The version code of an installed app, "" when it is not installed."""
    from ..manager.installed import InstalledManager
    return str((InstalledManager.get_game(package) or {}).get("version_code") or "")


def _is_own_install(place: Dict[str, Any], package: str) -> bool:
    """Whether what a library folder holds of an app was installed there, and is no copy or unfinished move."""
    from ..manager.installed import read_record
    dep = read_record(os.path.join(place["path"], package, "deployment.json"), place)
    return not (dep and dep.get("moved_from"))


def drive_for(package: str) -> str:
    """The drive an app goes to when the player chose none: where it is installed, else the default drive."""
    from ..manager.storage import default_device_id
    places = installed_places(package)
    return places[0]["device_id"] if places else default_device_id()


def choose_library(package: str, title: str, device_id: Optional[str] = None) -> Tuple[str, str]:
    """(library folder, drive) for an install. device_id is the drive the player chose, None when they chose none.
    Raises InstalledElsewhere when the app is on another drive than the chosen one, a copy of it there or not."""
    from ..manager.storage import StorageManager, default_device_id
    places = installed_places(package)
    if places and not device_id:
        return places[0]["path"], places[0]["device_id"]
    device_id = device_id or default_device_id()
    library = StorageManager.resolve_anchor(device_id)
    for place in places:
        if os.path.realpath(place["path"]) == os.path.realpath(library) \
                and (place is places[0] or _is_own_install(place, package)):
            return place["path"], place["device_id"]
    if places:
        raise InstalledElsewhere(title, places[0])
    return library, device_id


def is_running(package: str) -> bool:
    """Whether an installed app runs right now. Looks at its launch lock without taking it."""
    from ..manager.installed import InstalledManager
    dep = InstalledManager.get_game(package)
    return bool(dep) and runs(dep)


def runs(dep: Dict[str, Any]) -> bool:
    """is_running for an app whose record is known."""
    from ..manager.guard import running_games
    base = dep.get("base") or dep.get("anchor") or ""
    return bool(running_games([{"package": dep.get("package"), "base": base}])) or _runs(base, dep.get("appid"), dep.get("package"))


def require_closed(dep: Dict[str, Any]) -> None:
    """Raises GameRunning while an installed Windows or Linux app runs. FrameLoad cannot end one as it ends a container
    (the program would lose what it has not saved), and its files must not go or move away under it."""
    base = dep.get("base") or dep.get("anchor") or ""
    if dep.get("kind", "quest") not in ("quest", "flat") and _runs(base, dep.get("appid"), dep.get("package")):
        raise GameRunning(dep.get("title") or dep["package"], dep["package"], dep["kind"])


def _runs(base: str, appid: Any, package: Any) -> bool:
    """Whether an app runs that holds no launch lock: its launcher is FramePort's or an old one (then its container
    tells), or it is a Windows or Linux app (then its processes have the folder that launch.sh gave them)."""
    if os.path.isdir(os.path.join(base, "lepton-app")):
        from ..manager.launcher import CONTAINER_PREFIX, GameLauncher
        try:
            return bool(appid) and f"{CONTAINER_PREFIX}{appid}" in GameLauncher.running_containers(strict=True)
        except OSError:  # podman does not answer
            return bool(GameLauncher.launcher_runs({"base": base, "package": package}))
    return program_runs(base)


def program_runs(base: str) -> bool:
    """Whether a Windows or Linux app runs."""
    marks = {os.fsencode(f"STEAM_COMPAT_DATA_PATH={base}/pfx"), os.fsencode(f"XDG_DATA_HOME={base}/data")}
    for path in glob.glob("/proc/[0-9]*/environ"):
        with contextlib.suppress(OSError), open(path, "rb") as f:
            if marks & set(f.read().split(b"\0")):
                return True
    return False


def below(source: str, dest: str) -> Files:
    """A folder with everything in it, for Target.put."""
    files: Files = []
    for root, _, names in os.walk(source, followlinks=True):
        to = os.path.normpath(os.path.join(dest, os.path.relpath(root, source)))
        files.append((root, to))
        files += [(os.path.join(root, name), os.path.join(to, name)) for name in names]
    return files


def _to_copy(files: Files) -> Files:
    """Without what is in its place already (an app installed again from its own folder)."""
    return [(src, dst) for src, dst in files if os.path.realpath(src) != os.path.realpath(dst)]


@dataclass
class Target:
    """The folder an app is being installed into (see target)."""
    title: str
    anchor: str     # its folder in the library: launch.sh, deployment.json, artwork
    base: str       # where its files are: the same folder, except for games FramePort put on a card
    device_id: str
    record: Dict[str, Any] = field(default_factory=dict)  # deployment.json of the installed version, {} for a new app

    def read_record(self) -> Dict[str, Any]:
        try:
            with open(os.path.join(self.anchor, "deployment.json"), "r", encoding="utf-8") as f:
                record = json.load(f)
        except (OSError, ValueError):
            return {}
        return record if isinstance(record, dict) else {}

    def check_room(self, files: Files) -> None:
        """Raises OSError with the missing amount when the new files do not fit beside the present ones."""
        from ..manager.storage import StorageManager, format_size
        sizes = {self.base: ROOM}
        for src, dst in _to_copy(files):
            if not os.path.isdir(src):
                folder = os.path.dirname(dst)
                sizes[folder] = sizes.get(folder, 0) + os.path.getsize(src)
        # Not every folder is on the game's drive: a player can keep the OBB files on another one through a link.
        devices = [(os.path.realpath(d["path"]) + "/", d["name"]) for d in StorageManager.get_devices()]
        needs: Dict[Tuple[int, str], List[Any]] = {}
        for folder, size in sizes.items():
            folder = os.path.realpath(folder)
            while not os.path.isdir(folder):
                folder = os.path.dirname(folder)
            name = max((d for d in devices if (folder + "/").startswith(d[0])), key=lambda d: len(d[0]), default=("", ""))[1]
            need = needs.setdefault((os.stat(folder).st_dev, name), [folder, 0])
            need[1] += size
        for (_, name), (folder, need) in needs.items():
            free = shutil.disk_usage(folder).free
            if need > free:
                raise OSError(f"Not enough free space on {name or folder}. Installing {self.title} needs "
                              f"{format_size(need)}, and {format_size(free)} are free. Free {format_size(need - free)} "
                              "more, then try again. Nothing was changed.")

    def put(self, files: Files) -> None:
        """Copies the new files into the app. Until all of them are there, the installed version stays complete."""
        copied: List[str] = []
        try:
            for src, dst in _to_copy(files):
                if os.path.isdir(src):
                    os.makedirs(dst, exist_ok=True)
                    continue
                if os.path.isdir(dst):
                    raise IsADirectoryError(f"The new version has a file where the installed one has a folder: {dst}")
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                copied.append(dst)
                shutil.copy2(src, dst + INCOMING)
            for dst in copied:
                os.replace(dst + INCOMING, dst)
        except OSError as e:
            if e.errno in (errno.ENOSPC, errno.EDQUOT):
                raise OSError(f"The drive filled up while {self.title} was being copied. Free some space, then try "
                              "again. Nothing was changed.") from e
            raise
        finally:
            for dst in copied:
                with contextlib.suppress(OSError):
                    os.remove(dst + INCOMING)


@contextlib.contextmanager
def target(package: str, title: str, target_anchor: Optional[str] = None,
           device_id: Optional[str] = None) -> Iterator[Target]:
    """The folder for an install of this app, held still until the block ends.

    target_anchor is a library folder the caller has settled on; otherwise see choose_library. Raises GameRunning
    when the app runs, GameBusy when something else is being done to it. A folder made for a new app goes again when
    its install fails."""
    from ..manager.storage import StorageManager
    with fsutil.game_change(package, "updated", wait=WAIT):
        StorageManager.ready_game(package)
        if target_anchor:
            library, device_id = target_anchor, device_id or "internal"
        else:
            library, device_id = choose_library(package, title, device_id)
        anchor = os.path.join(library, package)
        place = Target(title, anchor, anchor, device_id)
        place.record = place.read_record()
        place.title = str(place.record.get("title") or title)
        place.base = _files_folder(place)
        is_new = not os.path.lexists(anchor)
        with launch_lock(place, package):
            _remove_incoming(place.base)
            try:
                yield place
            except BaseException:
                if is_new and not os.path.exists(os.path.join(anchor, "deployment.json")):
                    fsutil.remove_tree(anchor)
                raise


def _files_folder(place: Target) -> str:
    """FramePort can keep a game's files and saves on a card and only its launcher and record in the library. They
    stay there: installed into the library folder, the game would start without its saves."""
    base, anchor = place.record.get("base"), place.record.get("anchor") or place.anchor
    if not base or os.path.realpath(base) in (os.path.realpath(anchor), os.path.realpath(place.anchor)):
        return place.anchor
    if os.path.isdir(os.path.join(base, "lepton-app")):
        return base
    raise FileNotFoundError(f"The files of {place.title} are in {base}, which is not there now. If that is on a drive "
                            "that is not connected, connect it and try again. Otherwise uninstall the game first.")


@contextlib.contextmanager
def launch_lock(place: Target, package: str, text: str = UPDATING, wait: float = WAIT) -> Iterator[None]:
    """Keeps the app from being started. launch.sh finds its lock taken and leaves what is written in it as the
    reason (text); one that got the lock itself keeps the file empty. Call it inside the app's game_change() only: that
    is how the freeze guard knows that the app does not run. GameRunning when it still runs after `wait` seconds."""
    lock = None
    if os.path.isdir(os.path.join(place.base, "lepton-app")):
        with contextlib.suppress(OSError):
            # Unbuffered: close() would write text again that found no room on a full drive, and fail.
            lock = open(os.path.join(place.base, LAUNCH_LOCK), "ab", buffering=0)
    try:
        end = time.monotonic() + wait
        while _is_held(lock) or (place.record and _runs(place.base, place.record.get("appid"), package)):
            if time.monotonic() >= end:
                raise GameRunning(place.title, package, place.record.get("kind", "quest"))
            time.sleep(0.2)
        try:
            _write_lock(lock, text)
            yield
        finally:
            _write_lock(lock, "")
    finally:
        if lock:
            with contextlib.suppress(OSError):  # never in place of what the install itself had to say
                lock.close()


def _is_held(lock: Any) -> bool:
    """Takes the lock. True when somebody else has it: the app runs."""
    try:
        if lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    except OSError:
        pass  # a filesystem without locks: the container still tells
    return False


def _write_lock(lock: Any, text: str) -> None:
    if lock:
        with contextlib.suppress(OSError):
            lock.truncate(0)
            lock.write(text.encode())


def _remove_incoming(base: str) -> None:
    """What an install that was cut off (a crash, an empty battery) had copied so far."""
    for folder in ("lepton-app", "app", "bin"):
        for root, _, names in os.walk(os.path.join(base, folder)):
            for name in names:
                if name.endswith(INCOMING):
                    with contextlib.suppress(OSError):
                        os.remove(os.path.join(root, name))
