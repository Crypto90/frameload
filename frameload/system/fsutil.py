"""File operations on Lepton data.

Lepton's containers run under rootless podman, so files an app writes belong to subordinate user ids.
The owner of the home folder cannot always read, copy or delete them directly; inside
`podman unshare` (the same user namespace) every one of them is accessible.
"""
from __future__ import annotations

import contextlib
import fcntl
import filecmp
import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from typing import Any, Dict, Iterator, List, Optional, Tuple

PACKAGE_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.\-]{0,254}")

# Filesystems that cannot hold Lepton data or Wine prefixes: no Unix owners, permissions or symlinks.
UNSUPPORTED_FILESYSTEMS = ("vfat", "exfat", "ntfs", "ntfs3", "fuseblk", "msdos")


def is_valid_package(value: Any) -> bool:
    """Package ids become folder names, so they must not be able to leave the library folder."""
    return isinstance(value, str) and bool(PACKAGE_RE.fullmatch(value)) and ".." not in value


def write_json(path: str, data: Any, indent: Optional[int] = 2) -> None:
    """Replaces a JSON file in one step: a full drive or a power cut leaves the old file as it was.
    Raises OSError when it could not be written."""
    write_text(path, json.dumps(data, indent=indent))


def write_text(path: str, text: str) -> None:
    """write_json for a file that is not JSON."""
    path = os.path.realpath(path)
    tmp = f"{path}.{os.getpid()}-{threading.get_ident()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        with contextlib.suppress(OSError):
            shutil.copymode(path, tmp)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        raise


def is_recent(noted: Any, seconds: float, now: Optional[float] = None) -> bool:
    """Whether less than `seconds` passed since a time noted in a file. One in the future was noted while the clock was
    wrong (a headset without a network after a long time off): it says nothing, or what it holds back would wait for it."""
    return isinstance(noted, (int, float)) and 0 <= (time.time() if now is None else now) - noted < seconds


class GameBusy(RuntimeError):
    """Another change to the same game is still running. The message is written for the player."""


_changes: Dict[str, List[Any]] = {}  # package -> [thread, depth, lock file, what is being done]
_changes_lock = threading.Lock()


@contextlib.contextmanager
def game_change(package: str, action: str, wait: float = 0.0) -> Iterator[None]:
    """Lets one change at a time work on a game's files, `frameload` commands in a terminal included.

    action completes "This game is being ...": moved, uninstalled, updated, backed up. The same thread may
    nest it (a move that backs up first). Anyone else waits up to `wait` seconds, then gets GameBusy."""
    if not is_valid_package(package):
        raise ValueError(f"Not a package name: {package!r}")
    me, deadline = threading.get_ident(), time.monotonic() + wait
    while True:
        busy = _start_change(package, action, me)
        if busy is None:
            break
        if time.monotonic() >= deadline:
            raise GameBusy(f"This game is being {busy} right now. Try again when that is done.")
        time.sleep(0.2)
    try:
        yield
    finally:
        with _changes_lock:
            entry = _changes[package]
            entry[1] -= 1
            if not entry[1]:
                del _changes[package]
                if entry[2]:
                    with contextlib.suppress(OSError):  # never in place of what the change itself had to say
                        entry[2].close()  # also releases the lock


def _start_change(package: str, action: str, me: int) -> Optional[str]:
    """Takes the game's lock. Returns None, or what its holder is doing."""
    from .. import config
    with _changes_lock:
        entry = _changes.get(package)
        if entry:
            if entry[0] != me:
                return entry[3]
            entry[1] += 1
            return None
        lock = None
        try:
            folder = os.path.join(config.DATA_DIR, "locks")
            os.makedirs(folder, exist_ok=True)
            # Unbuffered: close() would write text again that found no room on a full drive, and fail.
            lock = open(os.path.join(folder, package), "ab+", buffering=0)
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            lock.truncate(0)
            lock.write(action.encode())
        except BlockingIOError:
            other = b""
            with contextlib.suppress(OSError):
                lock.seek(0)
                other = lock.read(40)
            lock.close()
            return other.decode("utf-8", "replace").strip() or "changed"
        except OSError:
            pass  # e.g. a full drive, where uninstalling has to work: this process alone is guarded then
        _changes[package] = [me, 1, lock, action]
        return None


def podman() -> Optional[str]:
    return shutil.which("podman")


def unshare(args: List[str], timeout: int = 3600) -> Tuple[int, str]:
    """Runs a command inside the user's podman namespace. Returns (exit code, output)."""
    exe = podman()
    if not exe:
        return 127, "podman is not available"
    try:
        proc = subprocess.run([exe, "unshare"] + args, capture_output=True, text=True, timeout=timeout)
        return proc.returncode, (proc.stdout + proc.stderr).strip()
    except (OSError, subprocess.SubprocessError) as e:
        return 1, str(e)


def remove_tree(path: str) -> bool:
    """Deletes a folder, including files owned by Lepton's containers. True when it is gone."""
    if not os.path.lexists(path):
        return True
    shutil.rmtree(path, ignore_errors=True)
    if os.path.lexists(path) and podman():
        unshare(["rm", "-rf", "--", path])
    return not os.path.lexists(path)


@contextlib.contextmanager
def folder_in_use(folder: str) -> Iterator[None]:
    """Marks a temporary folder as in use, for other processes too, until the block or the process ends."""
    fd = os.open(folder, os.O_RDONLY)
    try:
        with contextlib.suppress(OSError):  # a filesystem without locks
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def is_in_use(folder: str) -> bool:
    try:
        fd = os.open(folder, os.O_RDONLY)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return False
    except BlockingIOError:
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


def tree_stats(path: str) -> Tuple[int, int]:
    """(number of files, total bytes) of what this user can see under path."""
    count = total = 0
    for root, _, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
                count += 1
            except OSError:
                continue
    return count, total


def _aside(path: str, mark: str) -> str:
    """A new name beside path. The dot hides it from the library, which lists quest-frame/*/deployment.json;
    no package name holds a "~", so remove_left_copies() never takes one game's copy for another's."""
    folder, name = os.path.split(path)
    return os.path.join(folder, f".{mark}-{name}~{uuid.uuid4().hex[:8]}")


def remove_left_copies(folder: str, package: str) -> None:
    """Deletes what a move of this game that was cut off (a crash, an empty battery) left in a library folder:
    a copy that never became the game, or the rest of the old folder after the copy had. move_tree() makes
    neither while the other place is incomplete. Call it inside the game's game_change() only."""
    ours = re.compile(r"\.(moving|moved)-" + re.escape(package) + r"~[0-9a-f]{8}")
    try:
        names = [n for n in os.listdir(folder) if ours.fullmatch(n)]
    except OSError:
        return
    for name in names:
        remove_tree(os.path.join(folder, name))


def kept_folders(library: str, package: str = "") -> List[str]:
    """What set_aside(..., "kept") left in a library folder, of one game or of all."""
    ours = re.compile(r"\.kept-" + (re.escape(package) if package else r"[^~]+") + r"~[0-9a-f]{8}")
    try:
        return sorted(os.path.join(library, n) for n in os.listdir(library) if ours.fullmatch(n))
    except OSError:
        return []


def _copy_changed(src: str, copy: str, folders: Tuple[str, ...]) -> None:
    """Brings the files directly in these folders of a copy up to date: src was written to while it was copied."""
    for folder in folders:
        here, there = os.path.join(src, folder), os.path.join(copy, folder)
        names = set()
        for path in (here, there):
            with contextlib.suppress(OSError), os.scandir(path) as entries:
                names |= {e.name for e in entries if e.is_file(follow_symlinks=False)}
        for name in names:
            old, new = os.path.join(here, name), os.path.join(there, name)
            with contextlib.suppress(OSError):  # not ours to write: the comparison afterwards tells
                if not os.path.lexists(old):
                    os.remove(new)
                elif not os.path.lexists(new) or not _same_file(old, new):
                    shutil.copy2(old, new)


def _same_file(one: str, two: str) -> bool:
    a, b = os.stat(one), os.stat(two)
    if a.st_size != b.st_size or int(a.st_mtime) != int(b.st_mtime):
        return False
    return a.st_size > 1 << 16 or filecmp.cmp(one, two, shallow=False)  # saved twice within a second


def move_tree(src: str, dst: str, live: Tuple[str, ...] = (), hold: Any = contextlib.nullcontext()) -> str:
    """Moves a folder, across drives if needed. A copy gets the name dst only after it checked out, and only
    then is the source deleted; when anything fails before that, just this call's own copy goes.
    Returns the path of what is left of the source ("" when all of it is gone).

    live: the folders in src (relative; "" is src) whose files may be written while the rest is copied, a setting
    that is saved for one. Those files are compared once more before dst takes over; hold is a lock their writers
    use, taken for that moment."""
    if os.path.lexists(dst):
        raise FileExistsError(f"{dst} already exists")
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    try:
        with hold:
            os.rename(src, dst)  # same drive: instant, ownership untouched
        return ""
    except OSError:
        pass

    copy = _aside(dst, "moving")
    try:
        if podman():
            code, out = unshare(["cp", "-a", "--", src, copy])
            if code:
                raise OSError(f"Copy failed: {out[-300:]}")
        else:
            shutil.copytree(src, copy, symlinks=True)
        with hold:
            _copy_changed(src, copy, live)
            if tree_stats(src) != tree_stats(copy):
                raise OSError("The copy does not match the original; nothing was moved.")
            os.replace(copy, dst)  # fails when another folder with files took the name meanwhile
            left = set_aside(src)
    except BaseException:
        remove_tree(copy)
        raise
    return "" if remove_tree(left) else left


def set_aside(folder: str, mark: str = "moved") -> str:
    """Takes the rest of a moved game out of the library, where a half-deleted one must not be found as the game.
    Returns where it is now. remove_left_copies() deletes a "moved" one with the game's next move: only for a folder
    whose copy move_tree() has just checked. What merely looks like a rest is "kept", and nothing deletes it."""
    aside = _aside(folder, mark)
    try:
        os.replace(folder, aside)
    except OSError:
        return folder
    return aside


def mount_filesystems() -> Dict[str, str]:
    """Mount point -> filesystem type, from /proc/mounts."""
    mounts: Dict[str, str] = {}
    try:
        with open("/proc/mounts", "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 3:
                    mounts[parts[1].replace("\\040", " ")] = parts[2]
    except OSError:
        pass
    return mounts


def filesystem_of(path: str, mounts: Optional[Dict[str, str]] = None) -> str:
    """Filesystem type of the mount that holds path ('' when unknown)."""
    mounts = mount_filesystems() if mounts is None else mounts
    path = os.path.realpath(path)
    best = ""
    for mount_point in mounts:
        if (path == mount_point or path.startswith(mount_point.rstrip("/") + "/")) and len(mount_point) > len(best):
            best = mount_point
    return mounts.get(best, "")


def supports_lepton(filesystem: str) -> bool:
    return filesystem.lower() not in UNSUPPORTED_FILESYSTEMS
