"""Save game backup and restore manager.

A Lepton app keeps data in two places under <game>/lepton-data: `internal/<package>` (the app's
private storage, where most games save) and `external` (shared storage: Android/data, mods, songs).
Both are archived. Downloaded game data in external/Android/obb is left out: it is not a save.
"""
from __future__ import annotations

import contextlib
import glob
import gzip
import json
import os
import re
import shutil
import tarfile
import time
import zlib
from typing import Any, Dict, Iterator, List, Optional

from ..config import ANCHOR_DIR, BACKUP_DIR
from ..system import fsutil
from .installed import InstalledManager, require_drive

SAVE_FOLDERS = ("internal", "external")
EXCLUDE = "external/Android/obb"
BACKUP_NAME = re.compile(r"[A-Za-z0-9_.\-]+_save_\d{8}_\d{6}\.tar\.gz")


AUTO_KEEP = 3  # backups FrameLoad took by itself before a change, per game
AUTO_INDEX = os.path.join(BACKUP_DIR, "automatic.json")
INCOMPLETE = "(incomplete)"  # AUTO_INDEX: the ones of all games that lack files; no package has such a name
NEARLY_FULL = 32 * 1024 * 1024


def _read_auto() -> Dict[str, List[str]]:
    try:
        with open(AUTO_INDEX, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_auto(data: Dict[str, List[str]]) -> None:
    with contextlib.suppress(OSError):
        fsutil.write_json(AUTO_INDEX, data)


class NoSaveData(FileNotFoundError):
    """The game's data folder is there and it has not written any data yet, so there is nothing to back up."""


class DamagedBackup(ValueError):
    """An archive that ends too early or cannot be read to its end."""


class _LastBlock:
    """Hands reads of a tar file through and remembers the last one: a whole archive ends with an empty block."""

    def __init__(self, stream: Any) -> None:
        self.stream, self.last = stream, b""
        self.seek, self.tell = stream.seek, stream.tell

    def read(self, size: int = -1) -> bytes:
        self.last = self.stream.read(size)
        return self.last


def read_archive(path: str) -> Iterator[tarfile.TarInfo]:
    """The entries of a backup, reading all of it. tarfile alone takes an archive that was cut off between two
    files for a whole one; here it raises DamagedBackup, like every other damage."""
    try:
        with gzip.open(path, "rb") as stream:
            source = _LastBlock(stream)
            with tarfile.open(fileobj=source, mode="r:") as tar:
                yield from tar
            if source.last != b"\0" * tarfile.BLOCKSIZE:
                raise EOFError("it ends in the middle")
            while stream.read(1 << 20):  # to the checksum at the very end
                pass
    except (OSError, EOFError, zlib.error, tarfile.TarError) as e:
        raise DamagedBackup(f"The backup is damaged or incomplete ({str(e).rstrip('.')}).") from e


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
    def backup_saves(package_name: str, anchor: str = "") -> Dict[str, Any]:
        """Creates a tar.gz backup of the game's private and shared data.

        The archive gets its name only after it was read back to its end; one that was cut off (a full drive)
        is deleted and raises OSError. One that is whole but lacks files is kept: `complete` is False then and
        `warning` tells the player."""
        with fsutil.game_change(package_name, "backed up"):
            data_dir = os.path.join(anchor, "lepton-data") if anchor else SaveBackupManager._data_dir(package_name)
            if not os.path.isdir(data_dir):
                # Not the same as "nothing saved": the drive can be out, or the data somewhere else.
                raise FileNotFoundError(f"There is no save data folder at {data_dir}. If the game is on a drive "
                                        "that is not connected, connect it first.")
            folders = [f for f in SAVE_FOLDERS if os.path.isdir(os.path.join(data_dir, f))]
            if not folders:
                raise NoSaveData(f"No save data found in {data_dir}")

            os.makedirs(BACKUP_DIR, exist_ok=True)
            SaveBackupManager._remove_parts(package_name)
            now = time.time()
            while True:
                backup_filename = f"{package_name}_save_{time.strftime('%Y%m%d_%H%M%S', time.localtime(now))}.tar.gz"
                backup_path = os.path.join(BACKUP_DIR, backup_filename)
                if not os.path.lexists(backup_path):
                    break
                now += 1  # two within a second: never over an earlier one
            part = backup_path + ".part"
            try:
                missing = SaveBackupManager._write_archive(part, data_dir, folders)
                SaveBackupManager._prove(part, missing)
                os.replace(part, backup_path)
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
                "warning": f"The backup was saved, but some files are missing from it ({missing}). Close the game "
                           "and make another one." if missing else "",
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
    def _write_archive(path: str, data_dir: str, folders: List[str]) -> str:
        """Packs the folders. Returns what went wrong, "" when nothing did; whether the archive is of any use
        then, only reading it tells (tar's exit status is 2 for a full drive and for one unreadable file)."""
        if fsutil.podman():
            # Inside the container namespace every file is readable, whoever owns it.
            code, out = fsutil.unshare(["tar", "-czf", path, f"--exclude={EXCLUDE}", "-C", data_dir] + folders)
            return _tar_complaint(out) if code else ""
        problems: List[str] = []
        try:
            with tarfile.open(path, "w:gz") as tar:
                for folder in folders:
                    for root, dirs, files in os.walk(os.path.join(data_dir, folder),
                                                     onerror=lambda e: problems.append(str(e))):
                        inside = os.path.relpath(root, data_dir).replace(os.sep, "/")
                        if inside == EXCLUDE:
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
    def _prove(path: str, problem: str) -> None:
        """Raises OSError unless the archive is on the drive and reads back to its end."""
        try:
            fd = os.open(path, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
            for _ in read_archive(path):
                pass
        except (OSError, DamagedBackup) as e:
            if shutil.disk_usage(BACKUP_DIR).free < NEARLY_FULL or "No space left" in problem:
                raise OSError("The internal storage does not have enough room for the save backup. Free some space, "
                              "then try again.") from e
            raise OSError(f"The save archive could not be finished: {str(problem or e).rstrip('.')}.") from e

    @staticmethod
    def backup_before_change(package_name: str, anchor: str = "") -> Optional[Dict[str, Any]]:
        """A backup taken by itself before an update, port or reinstall replaces the game's APK. AUTO_KEEP of
        these stay per game (backups made by hand are never removed), and a complete one goes only once a new
        complete one is there; of the ones that lack files the newest AUTO_KEEP stay beside them. A failure is
        logged and never stops the install. None when there is no backup: the game has no data yet, or it failed."""
        try:
            result = SaveBackupManager.backup_saves(package_name, anchor)
        except NoSaveData:
            return None
        except fsutil.GameBusy:
            raise  # being moved or uninstalled right now: nothing may be installed over it either
        except Exception as e:
            print(f"[FrameLoad] Could not back up the saves of {package_name} before changing it: {e}")
            return None
        auto = _read_auto()
        names = [n for n in auto.get(package_name, []) if os.path.isfile(os.path.join(BACKUP_DIR, n))]
        partial = [n for n in auto.get(INCOMPLETE, []) if os.path.isfile(os.path.join(BACKUP_DIR, n))]
        names.append(result["filename"])
        if result.get("complete", True):
            while len(names) > AUTO_KEEP:
                old = next((n for n in names if n in partial), names[0])
                names.remove(old)
                with contextlib.suppress(OSError):
                    os.remove(os.path.join(BACKUP_DIR, old))
            print(f"[FrameLoad] Saves of {package_name} backed up before the change: {result['filename']}")
        else:
            partial.append(result["filename"])
            # With a file that can never be read no complete one comes to push them out.
            for old in [n for n in names if n in partial][:-AUTO_KEEP]:
                names.remove(old)
                partial.remove(old)
                with contextlib.suppress(OSError):
                    os.remove(os.path.join(BACKUP_DIR, old))
            print(f"[FrameLoad] {package_name}, before the change: {result.get('warning')} ({result['filename']})")
        auto[package_name] = names
        if partial or INCOMPLETE in auto:
            auto[INCOMPLETE] = partial
        _write_auto(auto)
        return result

    @staticmethod
    def list_backups(package_name: str = "") -> List[Dict[str, Any]]:
        """Lists available backup archives, newest first."""
        if package_name and not fsutil.is_valid_package(package_name):
            return []
        pattern = f"{glob.escape(package_name)}_save_*.tar.gz" if package_name else "*.tar.gz"
        results = []
        for f in sorted(glob.glob(os.path.join(BACKUP_DIR, pattern)), reverse=True):
            name = os.path.basename(f)
            results.append({
                "filename": name,
                "package": name.split("_save_")[0] if "_save_" in name else name,
                "size_bytes": os.path.getsize(f),
                "modified": os.path.getmtime(f),
            })
        return results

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
    def _check_archive(backup_path: str, present: Dict[str, int]) -> int:
        """Refuses archives with entries that would land outside the game's data folder, and damaged or cut
        ones. Returns how many bytes more than now its files take: each replaces the present one (_file_sizes)."""
        size = most = 0
        for member in read_archive(backup_path):
            name = member.name.replace("\\", "/")
            top = name.split("/", 1)[0]
            if name.startswith("/") or ".." in name.split("/") or top not in SAVE_FOLDERS:
                raise ValueError(f"Backup contains an unexpected entry: {member.name}")
            if member.islnk() or member.issym():
                target = member.linkname.replace("\\", "/")
                if target.startswith("/") or ".." in target.split("/"):
                    raise ValueError(f"Backup contains a link that points outside: {member.name}")
            size += member.size - (present.get(name.rstrip("/"), 0) if member.isfile() else 0)
            most = max(most, size)
        return most

    @staticmethod
    def restore_backup(package_name: str, backup_filename: str) -> bool:
        """Restores save data from a backup archive, which is checked to its end before the present saves change."""
        if not BACKUP_NAME.fullmatch(backup_filename or "") or not backup_filename.startswith(f"{package_name}_save_"):
            raise ValueError("That is not a backup of this game")
        with fsutil.game_change(package_name, "restored"):
            data_dir = SaveBackupManager._data_dir(package_name)
            backup_path = os.path.join(BACKUP_DIR, backup_filename)
            if not os.path.isfile(backup_path):
                raise FileNotFoundError(f"Backup file {backup_filename} not found")
            if not os.path.isdir(os.path.dirname(data_dir)):
                raise FileNotFoundError(f"The game's folder {os.path.dirname(data_dir)} is not there. If it is on a "
                                        "drive that is not connected, connect it first.")
            try:
                size = SaveBackupManager._check_archive(backup_path, SaveBackupManager._file_sizes(data_dir))
            except DamagedBackup as e:
                raise DamagedBackup(f"{e} Nothing was restored: the present saves are as they were.") from e
            os.makedirs(data_dir, exist_ok=True)
            free = shutil.disk_usage(data_dir).free
            if size > free:
                raise OSError(f"Restoring this backup needs {size >> 20} MB more, and the game's drive has {free >> 20} MB "
                              "free. Nothing was restored: the present saves are as they were.")

            if fsutil.podman():
                # Restores owners and permissions as the app left them.
                code, out = fsutil.unshare(["tar", "-xzf", backup_path, "-C", data_dir])
                if code:
                    raise OSError(f"Restore failed: {out[-300:]}")
            else:
                with tarfile.open(backup_path, "r:gz") as tar:
                    try:
                        tar.extractall(data_dir, filter="data")
                    except TypeError:  # Python without extraction filters; entries were checked above
                        tar.extractall(data_dir)
            from .tuning import TuningManager
            try:  # the backup has the game's FrameBridge settings as they were then: put the present ones back
                TuningManager.apply_tuning_to_game(package_name)
            except OSError as e:
                print(f"[FrameLoad] Could not write the settings of {package_name} after restoring its saves: {e}")
            return True
