"""File operations on Lepton data.

Lepton's containers run under rootless podman, so files an app writes belong to subordinate user ids.
The owner of the home folder cannot always read, copy or delete them directly; inside
`podman unshare` (the same user namespace) every one of them is accessible.
"""
from __future__ import annotations

import contextlib
import ctypes
import errno
import fcntl
import filecmp
import json
import os
import re
import shutil
import signal
import subprocess
import threading
import time
import uuid
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

PACKAGE_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.\-]{0,254}")

# Filesystems that cannot hold Lepton data or Wine prefixes: no Unix owners, permissions or symlinks.
UNSUPPORTED_FILESYSTEMS = ("vfat", "exfat", "ntfs", "ntfs3", "fuseblk", "msdos")


def is_valid_package(value: Any) -> bool:
    """Package ids become folder names, so they must not be able to leave the library folder."""
    return isinstance(value, str) and bool(PACKAGE_RE.fullmatch(value)) and ".." not in value


def write_json(path: str, data: Any, indent: Optional[int] = 2) -> None:
    """Replaces a JSON file in one step (write_file)."""
    write_file(path, json.dumps(data, indent=indent).encode("utf-8"))


def write_file(path: str, data: bytes) -> None:
    """Replaces a file in one step: a full drive or a power cut leaves the old file as it was.
    Raises OSError when it could not be written."""
    path = os.path.realpath(path)
    tmp = f"{path}.{os.getpid()}-{threading.get_ident()}.tmp"
    try:
        with open(tmp, "wb") as f:
            f.write(data)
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


# What game_change() is told, and what whoever comes in between is told.
BEING = {
    "moved": "This game is being moved right now. Try again when that is done.",
    "uninstalled": "This game is being uninstalled right now. Try again when that is done.",
    "updated": "This game is being updated right now. Try again when that is done.",
    "started": "This game is being started right now. Try again when that is done.",
    "backed up": "This game is being backed up right now. Try again when that is done.",
    "restored": "This game is being restored right now. Try again when that is done.",
    "looked at": "This game is being looked at right now. Try again when that is done.",
    "given new files": "This game is being given new files right now. Try again when that is done.",
    "set up in its new folder": "This game is being set up in its new folder right now. Try again when that is done.",
    "changed": "This game is being changed right now. Try again when that is done.",
}


@contextlib.contextmanager
def game_change(package: str, action: str, wait: float = 0.0) -> Iterator[None]:
    """Lets one change at a time work on a game's files, `frameload` commands in a terminal included.

    action is one of BEING. The same thread may nest it (a move that backs up first). Anyone else waits up to `wait`
    seconds, then gets GameBusy."""
    if not is_valid_package(package):
        raise ValueError(f"Not a package name: {package!r}")
    me, deadline = threading.get_ident(), time.monotonic() + wait
    while True:
        busy = _start_change(package, action, me)
        if busy is None:
            break
        if time.monotonic() >= deadline:
            raise GameBusy(BEING.get(busy, BEING["changed"]))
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


@contextlib.contextmanager
def file_lock(path: str, wait: float = 20.0) -> Iterator[None]:
    """For a file more than one FrameLoad process reads, changes and writes: the dashboard, commands in a terminal and
    the ones that Restart Steam runs. path is a file made only for this. Raises OSError when somebody keeps it for
    longer than `wait` seconds; where nothing can be locked (a full drive, a filesystem without locks) it goes on."""
    lock = None
    try:
        with contextlib.suppress(OSError):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            lock = open(path, "ab", buffering=0)
        end = time.monotonic() + wait
        while lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= end:
                    raise OSError(errno.EBUSY, "another FrameLoad is changing it right now") from None
                time.sleep(0.05)
            except OSError:
                break
        yield
    finally:
        if lock:
            with contextlib.suppress(OSError):
                lock.close()


def podman() -> Optional[str]:
    return shutil.which("podman")


PODMAN_ANSWERS = 60  # seconds: podman that takes longer to do nothing hangs, which holds for as long again
_podman_looked: Tuple[float, bool] = (-1e9, True)


def _podman_hangs(exe: str) -> bool:
    """Whether podman does nothing at all (its storage is locked). A backup or a copy has hours, or no time limit: the
    game could not be played, updated or uninstalled until FrameLoad is restarted."""
    global _podman_looked
    if time.monotonic() - _podman_looked[0] >= PODMAN_ANSWERS:
        hangs = False
        try:
            subprocess.run([exe, "unshare", "true"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=PODMAN_ANSWERS)
        except subprocess.TimeoutExpired:
            hangs = True
        except OSError:
            pass  # the command itself will say it
        _podman_looked = (time.monotonic(), hangs)
    return _podman_looked[1]


def unshare(args: List[str], timeout: float = 3600, tick: Optional[Callable[[], None]] = None) -> Tuple[int, str]:
    """Runs a command inside the user's podman namespace. Returns (exit code, output). File names in the output
    that are not UTF-8 come the way os.fsdecode() writes them.

    tick is for work without a time limit: it is called about every second instead, and what it raises ends the
    command and is raised here."""
    exe = podman()
    if not exe:
        return 127, "podman is not available"
    if (tick or timeout > PODMAN_ANSWERS) and _podman_hangs(exe):
        return 1, "podman does not answer. Restart the headset, then try again"
    try:
        proc = subprocess.Popen([exe, "unshare"] + args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                encoding="utf-8", errors="surrogateescape", start_new_session=True)
        try:
            while True:
                try:
                    out, err = proc.communicate(timeout=1 if tick else timeout)
                    return proc.returncode, (out + err).strip()
                except subprocess.TimeoutExpired:
                    if not tick:
                        raise
                    tick()
        except BaseException:
            _end_group(proc)
            raise
    except (OSError, subprocess.SubprocessError) as e:
        if tick and isinstance(e, OSError):
            raise
        return 1, str(e)


def _end_group(proc: Any) -> None:
    """Ends a command that has a session of its own, with everything it started: podman's child does the work."""
    for sign in (signal.SIGTERM, signal.SIGKILL):
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, sign)
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.communicate(timeout=10)
            return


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


# What Lepton gives a game's container to write in. The game cannot replace these folders themselves: one that is a link
# (to a card, for the room there) is the player's.
GAME_ROOTS = ("lepton-data", "lepton-data/external", "lepton-data/internal", "lepton-app", "lepton-app/obb")


def leads_out(path: str, game_folder: str) -> bool:
    """Whether something in a game's data really lies outside of it. A game can make links in its data: they lead
    somewhere in its container, and somewhere else on the headset, where FrameLoad may write and the game may not.
    game_folder: the one with lepton-data and lepton-app."""
    real = os.path.realpath(path) + os.sep
    return not any(real.startswith(os.path.realpath(os.path.join(game_folder, part)) + os.sep) for part in GAME_ROOTS)


def copy_leads_out(source: str, dest: str, game_folder: str) -> str:
    """The first place outside a game's data that copying source (a file or a folder) to dest would write to, else ""."""
    if leads_out(dest, game_folder):
        return dest
    for root, dirs, files in os.walk(source):
        for name in dirs + files:
            target = os.path.normpath(os.path.join(dest, os.path.relpath(root, source), name))
            if os.path.islink(target) and leads_out(target, game_folder):
                return target
    return ""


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


def tree_files(folder: str) -> Optional[Dict[str, Tuple[int, int]]]:
    """Size and time of every file in a folder, looked at inside the container namespace: an app's private saves
    belong to it, and this user may not even list them. None when some of them could not be looked at."""
    if podman():
        code, out = unshare(["find", folder, "!", "-type", "d", "-printf", "%s %T@ %P\\0"])
        if code == 0:
            entries = (entry.split(" ", 2) for entry in out.split("\0")[:-1])  # after the last one: what podman says
            return {name: (int(size), int(float(when))) for size, when, name in entries}
    found, hidden = {}, []
    for root, _, files in os.walk(folder, onerror=hidden.append):
        for name in files:
            path = os.path.join(root, name)
            with contextlib.suppress(FileNotFoundError):
                found[os.path.relpath(path, folder)] = (os.lstat(path).st_size, int(os.lstat(path).st_mtime))
    return None if hidden else found


def folder_sizes(folders: List[str], timeout: float = 20) -> Dict[str, Dict[str, int]]:
    """Bytes in each of these folders ("" is all of it) and in each folder directly in it, by name. Measured inside the
    container namespace, where an app's private saves count too; without it or when that takes too long, a folder is
    missing from the answer."""
    sizes: Dict[str, Dict[str, int]] = {}
    if not folders or not podman():
        return sizes
    out = unshare(["du", "-b", "-0", "--max-depth=1", "--", *folders], timeout)[1]
    for size, _, path in (entry.partition("\t") for entry in out.split("\0")[:-1]):
        if size.isdigit():
            top = path if path in folders else os.path.dirname(path)
            sizes.setdefault(top, {})["" if path == top else os.path.basename(path)] = int(size)
    return {folder: found for folder, found in sizes.items() if "" in found}


@contextlib.contextmanager
def drive_writes(folder: str) -> Iterator[Callable[[], None]]:
    """For what must not be only in memory when something else is deleted for it. Open it before writing to folder's
    drive; the function it gives waits until all of that is on the drive, and raises OSError when the drive reported an
    error since."""
    fd = os.open(folder, os.O_RDONLY)

    def flush() -> None:
        syncfs = None
        with contextlib.suppress(OSError):
            syncfs = getattr(ctypes.CDLL(None, use_errno=True), "syncfs", None)
        if not syncfs:
            os.sync()
        elif syncfs(fd):
            code = ctypes.get_errno()
            if code in (errno.ENOSYS, errno.EINVAL):
                os.sync()
            else:
                raise OSError(code, f"The drive could not store everything ({os.strerror(code)})")
    try:
        yield flush
    finally:
        os.close(fd)


def _aside(path: str, mark: str) -> str:
    """A new name beside path. The dot hides it from the library, which lists quest-frame/*/deployment.json;
    no package name holds a "~", so remove_left_copies() never takes one game's copy for another's."""
    folder, name = os.path.split(path)
    return os.path.join(folder, f".{mark}-{name}~{uuid.uuid4().hex[:8]}")


def left_removals(library: str, mark: str = "removing") -> List[Tuple[str, str]]:
    """(folder, package) of every game an uninstall had taken out of a library folder when it was cut off. Its saves were
    backed up before that, or the player did not want them. mark: "moving" for copies that never became the game."""
    ours = re.compile(rf"\.{mark}-([^~]+)~[0-9a-f]{{8}}")
    try:
        found = [(name, ours.fullmatch(name)) for name in sorted(os.listdir(library))]
    except OSError:
        return []
    return [(os.path.join(library, name), match[1]) for name, match in found if match and is_valid_package(match[1])]


def remove_left_copies(folder: str, package: str, marks: str = "moving|moved") -> None:
    """Deletes what a move of this game that was cut off (a crash, an empty battery) left in a library folder:
    a copy that never became the game, or the rest of the old folder after the copy had. move_tree() makes
    neither while the other place is incomplete. Call it inside the game's game_change() only."""
    ours = re.compile(rf"\.({marks})-" + re.escape(package) + r"~[0-9a-f]{8}")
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


STALLED = 900  # seconds without a single byte or file on the target drive after which a copy is given up


def _watch_copy(folder: str, report: Callable[[str, int], None]) -> Callable[[], None]:
    """For unshare(tick=): reports how much was written to folder's drive since now, and gives up when nothing is."""
    start = os.statvfs(folder)
    last, since = (start.f_bfree, start.f_ffree), time.monotonic()

    def tick() -> None:
        nonlocal last, since
        now = os.statvfs(folder)
        if (now.f_bfree, now.f_ffree) != last:
            last, since = (now.f_bfree, now.f_ffree), time.monotonic()
        elif time.monotonic() - since > STALLED:
            raise OSError(f"Nothing could be written to the drive for {STALLED // 60} minutes; nothing was moved.")
        report("copying", max(0, start.f_bfree - now.f_bfree) * now.f_frsize)
    return tick


def move_tree(src: str, dst: str, live: Tuple[str, ...] = (), hold: Any = contextlib.nullcontext(),
              report: Callable[[str, int], None] = lambda step, written: None,
              ready: Callable[[], None] = lambda: None) -> str:
    """Moves a folder, across drives if needed. A copy gets the name dst only after it checked out and is on the drive,
    and only then is the source deleted; when anything fails before that, just this call's own copy goes.
    Returns the path of what is left of the source ("" when all of it is gone).

    live: the folders in src (relative; "" is src) whose files may be written while the rest is copied, a setting
    that is saved for one. Those files are compared once more before dst takes over; hold is a lock their writers
    use, taken for that moment. report(step, bytes written) is called about every second while it copies, then with
    "saving", "checking" and "deleting"; ready() right before dst takes over. What either raises before that ends the move."""
    if os.path.lexists(dst):
        raise FileExistsError(f"{dst} already exists")
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    try:
        with hold:
            ready()
            os.rename(src, dst)  # same drive: instant, ownership untouched
        return ""
    except OSError:
        pass

    copy = _aside(dst, "moving")
    try:
        with drive_writes(os.path.dirname(dst)) as flush:
            tick = _watch_copy(os.path.dirname(dst), report)
            if podman():
                code, out = unshare(["cp", "-a", "--", src, copy], tick=tick)
                if code:
                    raise OSError(f"Copy failed: {out[-300:]}")
            else:
                def copy_file(here: str, there: str) -> None:
                    shutil.copy2(here, there, follow_symlinks=False)
                    tick()
                shutil.copytree(src, copy, symlinks=True, copy_function=copy_file)
            report("saving", 0)
            flush()
            report("checking", 0)
            with hold:
                _copy_changed(src, copy, live)
                files = tree_files(src)
                if files is None or files != tree_files(copy):
                    raise OSError("The copy does not match the original; nothing was moved.")
                ready()
                os.replace(copy, dst)  # fails when another folder with files took the name meanwhile
                try:
                    flush()  # before the original goes, its copy is on the drive under its own name
                except BaseException:
                    os.replace(dst, copy)
                    raise
                left = set_aside(src)
    except BaseException:
        remove_tree(copy)
        raise
    report("deleting", 0)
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
