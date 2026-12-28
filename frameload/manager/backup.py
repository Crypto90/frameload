"""Save game backup and restore manager.

A Lepton app keeps data in two places under <game>/lepton-data: `internal/<package>` (the app's
private storage, where most games save) and `external` (shared storage: Android/data, mods, songs).
Both are archived. Downloaded game data in external/Android/obb is left out: it is not a save.

Backups FrameLoad takes by itself (before an update and before a restore) also leave out the app's caches, and are
limited in number and in the room they take (_note_automatic). The ones the player asked for are only ever deleted by the player.
"""
from __future__ import annotations

import contextlib
import glob
import json
import os
import re
import shutil
import sys
import tarfile
import threading
import time
import uuid
from typing import Any, Dict, Iterator, List, Optional, Tuple

from .. import config
from ..config import ANCHOR_DIR, BACKUP_DIR
from ..system import fsutil, power
from . import restore_tree
from .installed import InstalledManager, require_drive
from .restore_tree import SAVE_FOLDERS, DamagedBackup

EXCLUDE = "external/Android/obb"
BACKUP_NAME = re.compile(r"([A-Za-z0-9_.\-]+)_save_(\d{8}_\d{6})\.tar\.gz")
RESTORING = "FrameLoad was restoring this game's saves at that moment. Start it again when that is done."


AUTO_KEEP = 3  # backups FrameLoad took by itself before a change, per game
# Seconds in which none of them is counted out: who tries one backup after the other, or installs a broken update again
# and again, can go back to the state before all of that.
KEEP_ALL = 7 * 86400
AUTO_INDEX = os.path.join(BACKUP_DIR, "automatic.json")
AUTO_ROOM = 10 * 1024 ** 3  # bytes the ones of all games may take together; the newest of each game stays anyway
# In AUTO_INDEX, beside the backups before a change of each package; no package has such a name:
INCOMPLETE = "(incomplete)"  # the ones that lack files, made by hand too
BEFORE_RESTORE = "(before a restore)"  # the ones that hold the state a restore replaced
SKIPPED = "(skipped)"  # package -> [time, bytes]: no room for the one before its last change
NOT_ITS_BACKUP = "That is not a backup of this game"
ODD_LINK = "a link that leads out of the game's data: {0}"
ODD = ODD_LINK.split("{", 1)[0]
NEARLY_FULL = 32 * 1024 * 1024
LEAVE_FREE = 1024 ** 3  # bytes a backup before a change leaves on the internal storage; a small one is made with less, too
_index_lock = threading.Lock()


def _read_auto() -> Dict[str, Any]:
    try:
        with open(AUTO_INDEX, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


@contextlib.contextmanager
def _auto() -> Iterator[Dict[str, Any]]:
    """AUTO_INDEX to change: written when the block ends. It is about every game, so a game's own lock is not enough."""
    with _index_lock, fsutil.file_lock(os.path.join(config.DATA_DIR, "locks", "(backups)")):
        data = _read_auto()
        yield data
        with contextlib.suppress(OSError):
            fsutil.write_json(AUTO_INDEX, {k: v for k, v in data.items() if v})


def _there(names: Any) -> List[str]:
    return [n for n in names or [] if isinstance(n, str) and os.path.isfile(os.path.join(BACKUP_DIR, n))]


def _caches(package: str) -> List[str]:
    """What an app keeps only to be faster, by Android's rules: it is there again when it is missing."""
    return [f"{folder}/{name}" for folder in (f"internal/{package}", f"external/Android/data/{package}")
            for name in ("cache", "code_cache")]


class NoRoom(OSError):
    """An automatic backup that was not begun."""

    def __init__(self, size: int, free: int) -> None:
        super().__init__(f"the save data takes {size >> 20} MB, and the internal storage has {free >> 20} MB free")
        self.size = size


class NoSaveData(FileNotFoundError):
    """The game's data folder is there and it has not written any data yet, so there is nothing to back up."""


def read_archive(path: str) -> Iterator[tarfile.TarInfo]:
    """The entries of a backup, reading all of it. Raises DamagedBackup for one that is not whole."""
    return (member for _, member in restore_tree.open_archive(path))


def _in_namespace(step: str, *args: str) -> Any:
    """Runs a step of restore_tree.py where a game's private files can be read and keep their owners. Raises what the
    step raised; a step that fails has changed nothing."""
    if not fsutil.podman():
        return restore_tree.main(step, *args)
    code, out = fsutil.unshare([sys.executable or "python3", "-I", restore_tree.__file__, step, *args], tick=lambda: None)
    try:
        answer = json.loads(out.splitlines()[0])
    except (IndexError, ValueError):
        raise OSError(f"Restore failed: {out[-300:] or f'exit code {code}'}") from None
    if "error" in answer:
        kinds = {"DamagedBackup": DamagedBackup, "ValueError": ValueError}
        raise kinds.get(answer["kind"], OSError)(answer["error"])
    return answer["result"]


def _tar_complaint(out: str) -> str:
    """The first thing tar said was wrong, without its name in front."""
    lines = [line.strip() for line in out.splitlines() if line.strip()]
    said = [line for line in lines if line.startswith("tar:")]
    return (said or lines or ["no reason given"])[0].removeprefix("tar:").strip()[:200]


class SaveBackupManager:
    @staticmethod
    def _data_dir(package_name: str) -> str:
        dep = InstalledManager.get_game(package_name)
        if not dep:
            raise FileNotFoundError(f"Game {package_name} not found")
        require_drive(dep)
        return os.path.join(dep.get("base", os.path.join(ANCHOR_DIR, package_name)), "lepton-data")

    @staticmethod
    def backup_saves(package_name: str, anchor: str = "", automatic: bool = False, leave_free: int = 0,
                     restoring: bool = False) -> Dict[str, Any]:
        """Creates a tar.gz backup of the game's private and shared data. automatic: one nobody asked for, without the
        app's caches. leave_free: raises NoRoom at once when the backup could leave less than that. restoring: made by
        a restore for itself, which has begun.

        The archive gets its name only after it was read back to its end; one that was cut off (a full drive)
        is deleted and raises OSError. One that is whole but lacks files is kept: `complete` is False then and
        `warning` tells the player."""
        with fsutil.game_change(package_name, "backed up"), power.busy("Backing up saves"):
            data_dir = os.path.join(anchor, "lepton-data") if anchor else SaveBackupManager._data_dir(package_name)
            if not os.path.isdir(data_dir):
                # Not the same as "nothing saved": the drive can be out, or the data somewhere else.
                raise FileNotFoundError(f"There is no save data folder at {data_dir}. If the game is on a drive "
                                        "that is not connected, connect it first.")
            if not restoring:
                SaveBackupManager._finish_restore(data_dir)
            folders = [f for f in SAVE_FOLDERS if os.path.isdir(os.path.join(data_dir, f))]
            if not folders:
                raise NoSaveData(f"No save data found in {data_dir}")

            os.makedirs(BACKUP_DIR, exist_ok=True)
            SaveBackupManager._remove_parts(package_name)
            leave_out = [EXCLUDE] + (_caches(package_name) if automatic else [])
            if leave_free:
                size = sum(size for name, size in SaveBackupManager._file_sizes(data_dir).items()
                           if name.startswith(tuple(f"{f}/" for f in folders))
                           and not name.startswith(tuple(f"{folder}/" for folder in leave_out)))
                free = shutil.disk_usage(BACKUP_DIR).free
                if size > max(free - leave_free, free // 10):
                    raise NoRoom(size, free)
            now = time.time()
            while True:
                backup_filename = f"{package_name}_save_{time.strftime('%Y%m%d_%H%M%S', time.localtime(now))}.tar.gz"
                backup_path = os.path.join(BACKUP_DIR, backup_filename)
                if not os.path.lexists(backup_path):
                    break
                now += 1  # two within a second: never over an earlier one
            part = backup_path + ".part"
            try:
                missing = SaveBackupManager._write_archive(part, data_dir, folders, leave_out)
                missing = SaveBackupManager._prove(part, missing)
                os.replace(part, backup_path)
                if missing and not automatic:
                    with _auto() as auto:
                        auto[INCOMPLETE] = [*auto.get(INCOMPLETE, []), backup_filename]
            except BaseException:
                with contextlib.suppress(OSError):
                    os.remove(part)
                raise

            return {
                "success": True,
                "package": package_name,
                "filename": backup_filename,
                "path": backup_path,
                "size_bytes": os.path.getsize(backup_path),
                "includes": folders,
                "complete": not missing,
                "warning": "" if not missing else f"The backup was saved, but some files are missing from it ({missing})."
                           if missing.startswith(ODD) else f"The backup was saved, but some files are missing from it ({missing}). "
                                                           "Close the game and make another one.",
            }

    @staticmethod
    def _remove_parts(package_name: str) -> None:
        """Unfinished archives a crash left behind."""
        part = re.compile(re.escape(package_name) + r"_save_\d{8}_\d{6}\.tar\.gz\.part")
        for name in os.listdir(BACKUP_DIR):
            if part.fullmatch(name):
                with contextlib.suppress(OSError):
                    os.remove(os.path.join(BACKUP_DIR, name))

    @staticmethod
    def _write_archive(path: str, data_dir: str, folders: List[str], leave_out: List[str]) -> str:
        """Packs the folders without the paths in leave_out. Returns what went wrong, "" when nothing did; whether the
        archive is of any use then, only reading it tells (tar's exit status is 2 for a full drive and for one
        unreadable file)."""
        if fsutil.podman():
            # Inside the container namespace every file is readable, whoever owns it.
            code, out = fsutil.unshare(["tar", "-czf", path, "--anchored", "--no-wildcards",
                                        *(f"--exclude={name}" for name in leave_out), "-C", data_dir] + folders,
                                       tick=lambda: None)
            return _tar_complaint(out) if code else ""
        problems: List[str] = []
        try:
            with tarfile.open(path, "w:gz") as tar:
                for folder in folders:
                    for root, dirs, files in os.walk(os.path.join(data_dir, folder),
                                                     onerror=lambda e: problems.append(str(e))):
                        inside = os.path.relpath(root, data_dir).replace(os.sep, "/")
                        if inside in leave_out:
                            dirs.clear()
                            continue
                        links = [d for d in dirs if os.path.islink(os.path.join(root, d))]
                        for name in ["", *links, *files]:
                            try:  # each on its own: one unreadable file must not cost the others
                                tar.add(os.path.join(root, name) if name else root,
                                        arcname=f"{inside}/{name}".rstrip("/"), recursive=False)
                            except OSError as e:
                                problems.append(str(e))
        except OSError as e:
            problems.append(str(e))
        return problems[0][:200] if problems else ""

    @staticmethod
    def _prove(path: str, problem: str) -> str:
        """Raises OSError unless the archive is on the drive and reads back to its end. Returns what is missing from it:
        problem, or the first link that a restore would leave out."""
        try:
            fd = os.open(path, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
            odd = restore_tree.odd_links(read_archive(path))
            return problem or (ODD_LINK.format(odd[0][:200]) if odd else "")
        except (OSError, DamagedBackup) as e:
            if shutil.disk_usage(BACKUP_DIR).free < NEARLY_FULL or "No space left" in problem:
                raise OSError("The internal storage does not have enough room for the save backup. Free some space, "
                              "then try again.") from e
            raise OSError(f"The save archive could not be finished: {str(problem or e).rstrip('.')}.") from e

    @staticmethod
    def backup_before_change(package_name: str, anchor: str = "") -> Optional[Dict[str, Any]]:
        """A backup taken by itself before an update, port or reinstall replaces the game's APK. AUTO_KEEP of
        these stay per game and all of the last days (KEEP_ALL; backups made by hand are never removed), and a complete
        one goes only once a new complete one is there; of the ones that lack files the newest AUTO_KEEP stay beside
        them. A failure is logged and never stops the install. None when there is no backup: the game has no data yet,
        or it failed."""
        try:
            result = SaveBackupManager.backup_saves(package_name, anchor, automatic=True, leave_free=LEAVE_FREE)
        except NoSaveData:
            return None
        except fsutil.GameBusy:
            raise  # being moved or uninstalled right now: nothing may be installed over it either
        except Exception as e:
            print(f"[FrameLoad] Could not back up the saves of {package_name} before changing it: {e}")
            if isinstance(e, NoRoom):
                with _auto() as auto:
                    auto[SKIPPED] = {**(auto.get(SKIPPED) or {}), package_name: [int(time.time()), e.size]}
            return None
        if result.get("complete", True):
            print(f"[FrameLoad] Saves of {package_name} backed up before the change: {result['filename']}")
        else:
            print(f"[FrameLoad] {package_name}, before the change: {result.get('warning')} ({result['filename']})")
        SaveBackupManager._note_automatic(package_name, result, package_name)
        return result

    @staticmethod
    def _note_automatic(package_name: str, result: Dict[str, Any], group: str, keep: str = "") -> None:
        """Writes a new automatic backup down in AUTO_INDEX and deletes the ones it replaces. group: its package, or
        BEFORE_RESTORE. keep: one that must stay, because it is being restored."""
        with _auto() as auto:
            partial = _there(auto.get(INCOMPLETE))
            names = _there(auto.get(group)) + [result["filename"]]
            mine = [n for n in names if SaveBackupManager._is_of(n, package_name)]  # BEFORE_RESTORE has all games'
            old = [n for n in mine if n != keep and time.time() - os.path.getmtime(os.path.join(BACKUP_DIR, n)) >= KEEP_ALL]
            if result.get("complete", True):
                gone = sorted(old, key=lambda n: n not in partial)[:max(0, len(mine) - AUTO_KEEP)]
            else:
                partial.append(result["filename"])
                # With a file that can never be read no complete one comes to push them out.
                gone = [n for n in [n for n in mine if n in partial and n != keep][:-AUTO_KEEP] if n in old]
            auto[group], auto[INCOMPLETE] = [n for n in names if n not in gone], partial
            if isinstance(auto.get(SKIPPED), dict):
                auto[SKIPPED].pop(package_name, None)
            gone += SaveBackupManager._over_the_limit(auto, partial, {result["filename"], keep, *gone})
            for name in gone:
                with contextlib.suppress(OSError):
                    os.remove(os.path.join(BACKUP_DIR, name))
            for key, value in auto.items():
                if isinstance(value, list):
                    auto[key] = [n for n in value if n not in gone]

    @staticmethod
    def _over_the_limit(auto: Dict[str, Any], partial: List[str], stay: Any) -> List[str]:
        """The oldest automatic backups that have to go until the rest takes AUTO_ROOM at most. Of every game the
        newest one from before a change stays, and the newest from before a restore: one that lacks nothing if there is
        any, for a game with a file that cannot be read has no such one."""
        by_age: Dict[str, str] = {}  # file -> when it was made
        for group, names in auto.items():
            if group in (INCOMPLETE, SKIPPED) or not isinstance(names, list):
                continue
            newest: Dict[str, Any] = {}
            for name in _there(names):
                match = BACKUP_NAME.fullmatch(name)
                if match:
                    by_age[name] = match[2]
                    newest[match[1]] = max(newest.get(match[1], ()), (name not in partial, match[2], name))
            stay = stay | {name for *_, name in newest.values()}
        sizes = {name: os.path.getsize(os.path.join(BACKUP_DIR, name)) for name in by_age}
        total, gone = sum(sizes.values()), []
        for name in sorted(by_age, key=lambda n: by_age[n]):
            if total <= AUTO_ROOM:
                break
            if name not in stay:
                gone.append(name)
                total -= sizes[name]
        return gone

    @staticmethod
    def _is_of(filename: str, package_name: str) -> bool:
        match = BACKUP_NAME.fullmatch(filename or "")
        return bool(match) and match[1] == package_name

    @staticmethod
    def list_backups(package_name: str = "") -> List[Dict[str, Any]]:
        """Lists available backup archives, newest first. kind: who made it ("manual", or by FrameLoad itself before an
        "update" or a "restore")."""
        if package_name and not fsutil.is_valid_package(package_name):
            return []
        auto = _read_auto()
        kinds = {n: "restore" if group == BEFORE_RESTORE else "update" for group, names in auto.items()
                 if group not in (INCOMPLETE, SKIPPED) and isinstance(names, list) for n in names}
        titles: Dict[str, Any] = {}
        results = []
        for path in glob.glob(os.path.join(glob.escape(BACKUP_DIR), "*.tar.gz")):
            name = os.path.basename(path)
            match = BACKUP_NAME.fullmatch(name)
            if not match or (package_name and match[1] != package_name):
                continue
            package = match[1]
            if package not in titles:
                titles[package] = InstalledManager.get_game(package)
            with contextlib.suppress(OSError):
                results.append({
                    "filename": name,
                    "package": package,
                    "title": (titles[package] or {}).get("title") or package,
                    "installed": bool(titles[package]),
                    "kind": kinds.get(name, "manual"),
                    "complete": name not in (auto.get(INCOMPLETE) or []),
                    "size_bytes": os.path.getsize(path),
                    "modified": os.path.getmtime(path),
                })
        return sorted(results, key=lambda b: (b["modified"], b["filename"]), reverse=True)

    @staticmethod
    def name_old_backups() -> None:
        """Up to v1.3.1 a game could have the name of its APK file ("Beat Saber v1.29"), and its backups too. The game has
        its package's name since (StorageManager._name_old_installs): so do they, or nobody would find them."""
        for path in glob.glob(os.path.join(glob.escape(BACKUP_DIR), "*.tar.gz")):
            match = re.fullmatch(r".+(_save_\d{8}_\d{6}\.tar\.gz)", os.path.basename(path), re.S)
            if not match or BACKUP_NAME.fullmatch(os.path.basename(path)):
                continue
            with contextlib.suppress(OSError, DamagedBackup):
                folders = {m.name.split("/")[3] for m in read_archive(path) if re.match("external/Android/data/.", m.name)}
                packages = [f for f in folders if fsutil.is_valid_package(f)]
                new = os.path.join(BACKUP_DIR, packages[0] + match[1]) if len(packages) == 1 else path
                if not os.path.lexists(new):
                    os.rename(path, new)
                    print(f"[FrameLoad] The backup {os.path.basename(path)!r} is {os.path.basename(new)} now.")

    @staticmethod
    def skipped() -> List[Dict[str, Any]]:
        """The games whose last change went without a backup, because there was no room for it."""
        entries = _read_auto().get(SKIPPED)
        games = [(InstalledManager.get_game(package), entry)
                 for package, entry in (entries.items() if isinstance(entries, dict) else ())]
        return [{"package": game["package"], "title": game.get("title") or game["package"], "time": entry[0],
                 "size_bytes": entry[1]} for game, entry in games if game and len(entry) == 2]

    @staticmethod
    def _path_of(package_name: str, backup_filename: str) -> str:
        if not SaveBackupManager._is_of(backup_filename, package_name):
            raise ValueError(NOT_ITS_BACKUP)
        path = os.path.join(BACKUP_DIR, backup_filename)
        if not os.path.isfile(path):
            raise FileNotFoundError(f"Backup file {backup_filename} not found")
        return path

    @staticmethod
    def delete_backup(package_name: str, backup_filename: str) -> None:
        """Deletes a backup because the player said so."""
        path = SaveBackupManager._path_of(package_name, backup_filename)
        with fsutil.game_change(package_name, "backed up"):  # not while it is being restored
            os.remove(path)
            with _auto() as auto:
                for key, value in auto.items():
                    if isinstance(value, list):
                        auto[key] = [n for n in value if n != backup_filename]

    @staticmethod
    def _file_sizes(data_dir: str) -> Dict[str, int]:
        """How big each file in a data folder is, by its name in a backup. Inside the container namespace, where
        the app's private folders can be looked into too."""
        out = ""
        with contextlib.suppress(UnicodeError):
            if fsutil.podman():
                out = fsutil.unshare(["find", data_dir, "-type", "f", "-printf", "%s %P\\0"])[1]
        sizes: Dict[str, int] = {}
        for size, _, name in (entry.partition(" ") for entry in out.split("\0")):
            if size.isdigit():
                sizes[name] = int(size)
        for root, _, files in os.walk(data_dir) if not sizes else ():
            for name in files:
                with contextlib.suppress(OSError):
                    path = os.path.join(root, name)
                    sizes[os.path.relpath(path, data_dir)] = os.lstat(path).st_size
        return sizes

    @staticmethod
    def restore_backup(package_name: str, backup_filename: str) -> Dict[str, Any]:
        """Puts a game's saves back to exactly the state of a backup (see restore_tree.py), after a backup of the
        present state. Raises an error, and nothing has changed, when any of that is not possible; only what cannot be
        read does not stop it: then the old files stay in a folder, and `warning` says where."""
        if not SaveBackupManager._is_of(backup_filename, package_name):
            raise ValueError(NOT_ITS_BACKUP)
        with fsutil.game_change(package_name, "restored"), power.busy("Restoring saves"):
            data_dir = SaveBackupManager._data_dir(package_name)
            backup_path = SaveBackupManager._path_of(package_name, backup_filename)
            base = os.path.dirname(data_dir)
            if not os.path.isdir(base):
                raise FileNotFoundError(f"The game's folder {base} is not there. If it is on a drive that is not "
                                        "connected, connect it first.")
            with SaveBackupManager._held_still(package_name):
                os.makedirs(data_dir, exist_ok=True)
                SaveBackupManager._finish_restore(data_dir)
                try:
                    return SaveBackupManager._restore(package_name, base, data_dir, backup_path)
                except (OSError, ValueError) as e:
                    kind = next(k for k in (DamagedBackup, FileNotFoundError, OSError, ValueError) if isinstance(e, k))
                    raise kind(" ".join([f"{str(e).rstrip('.')}.",
                                         "Nothing was restored: the present saves are as they were."])) from e

    @staticmethod
    def _held_still(package_name: str) -> Any:
        """Keeps a game from being started. Raises placing.GameRunning when it runs."""
        from ..installer import placing
        dep = InstalledManager.get_game(package_name) or {}
        base = dep.get("base") or os.path.join(ANCHOR_DIR, package_name)
        place = placing.Target(dep.get("title", package_name), dep.get("anchor", base), base, dep.get("device_id", ""), dep)
        return placing.launch_lock(place, package_name, RESTORING)

    @staticmethod
    def _restore(package_name: str, base: str, data_dir: str, backup_path: str) -> Dict[str, Any]:
        work = os.path.join(data_dir, f"{restore_tree.WORK}{uuid.uuid4().hex[:8]}")
        name = os.path.basename(backup_path)
        try:
            what = _in_namespace("plan", backup_path, data_dir, package_name, work)
            free = shutil.disk_usage(data_dir).free
            if what["needs"] > free:
                raise OSError(f"Restoring this backup needs {what['needs'] >> 20} MB more, and the game's drive has "
                              f"{free >> 20} MB free.")
            safety, whole = SaveBackupManager._backup_present(package_name, base, name)
            lacks_files = name in (_read_auto().get(INCOMPLETE) or []) and not what["left_out"]
            with fsutil.drive_writes(data_dir) as flush:
                _in_namespace("build", backup_path, data_dir, work,
                              "lacks files" if lacks_files else "whole", *_caches(package_name))
                flush()
                old = _in_namespace("swap", backup_path, data_dir, work)
        except BaseException:
            with contextlib.suppress(OSError, ValueError):  # else finish_restores() does it
                SaveBackupManager._finish_restore(data_dir)
            raise
        warnings = [] if what["private"] else ["This backup only has the game's shared files: FrameLoad up to v1.3.1 did not "
                                               "back up private saves. Those stayed as they are."]
        if whole:
            fsutil.remove_tree(old)
        else:  # a broken save on a worn card, say: that is why somebody restores one
            kept = os.path.join(data_dir, f"old-saves~{old[-8:]}")
            try:
                os.rename(old, kept)
            except OSError:
                kept = old
            warnings.append("Some of the present files could not be read, so the backup made of them lacks those. All of them "
                            f"are in {kept} now: delete that folder once the game has its saves.")
        dep = InstalledManager.get_game(package_name) or {}
        if dep.get("installed_by") == "frameload":  # the game's settings lie among its files, too: today's count
            from .tuning import TuningManager
            try:
                TuningManager.apply_tuning_to_game(package_name)
            except Exception as e:  # the next start writes them too
                print(f"[FrameLoad] Could not write the settings of {package_name} after restoring its saves: {e}")
        return {"success": True, "safety_backup": safety, "left_out": what["left_out"],
                "warning": " ".join(warnings)}

    @staticmethod
    def _backup_present(package_name: str, base: str, restoring: str) -> Tuple[str, bool]:
        """The backup a restore can be taken back with, "" when the game has nothing yet, and whether it lacks nothing
        that would be put back."""
        try:
            result = SaveBackupManager.backup_saves(package_name, base, automatic=True, restoring=True)
        except NoSaveData:
            return "", True
        except OSError as e:
            raise OSError(f"The present saves could not be backed up first ({str(e).rstrip('.')}).") from e
        SaveBackupManager._note_automatic(package_name, result, BEFORE_RESTORE, restoring)
        return result["filename"], result.get("complete", True) or ODD in result["warning"]

    @staticmethod
    def _finish_restore(data_dir: str) -> bool:
        """Undoes what a crash cut off in one game's data. False when there is nothing like that."""
        if not glob.glob(os.path.join(glob.escape(data_dir), ".restore*~*")):
            return False
        _in_namespace("finish", data_dir)
        return True

    @staticmethod
    def finish_restores() -> List[str]:
        """Undoes restores that a crash or an empty battery cut off half-way, and deletes what a finished one replaced.
        For the server's start and for cards that come back. Returns the packages."""
        done = []
        for game in InstalledManager.list_installed():
            data_dir, package = os.path.join(game["base"], "lepton-data"), game["package"]
            if not glob.glob(os.path.join(glob.escape(data_dir), ".restore*~*")):
                continue
            try:
                with fsutil.game_change(package, "restored"), SaveBackupManager._held_still(package):
                    SaveBackupManager._finish_restore(data_dir)
                done.append(package)
                print(f"[FrameLoad] Tidied up a restore of {package}'s saves that was cut off.")
            except (OSError, ValueError, fsutil.GameBusy) as e:
                print(f"[FrameLoad] Could not tidy up the restore in {data_dir} yet: {e}")
        return done
