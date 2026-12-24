"""Reads save backups, and puts a game's data folder back to the state of one: exactly, or not at all.

SaveBackupManager runs this file on its own inside the container namespace (`podman unshare python3 -I
restore_tree.py <step> ...`), where a game's private files can be read and keep their owners. So it uses nothing but
the standard library. The steps:

plan   reads the whole archive, refuses what is damaged or would land elsewhere, and notes which files of the game are
       the same as in the backup.
build  puts the new state together beside the present one, in <lepton-data>/.restore~<id>/new. Files that are the same
       are linked instead of copied, so a restore only needs room for what differs.
swap   changes places, one rename per folder. A step that fails, or that a crash cut off (undo), goes back.

What a backup says about a game's own two folders (internal/<package>, external/Android/data/<package>) is exact: files
made since are gone, a newer SQLite "-wal" beside an older database above all. Elsewhere in the shared storage, which
other things use too, files are put back and new ones stay.
"""
from __future__ import annotations

import contextlib
import errno
import gzip
import json
import os
import posixpath
import shutil
import sys
import tarfile
import uuid
import zlib
from typing import Any, Dict, Iterator, List, Set, Tuple

SAVE_FOLDERS = ("internal", "external")
WORK, DONE = ".restore~", ".restored~"  # a restore on its way; one that is through, where only the old files are left
SIDE_FILES = ("-wal", "-shm", "-journal")  # SQLite's, which belong to exactly one state of their database
# Where a link in a game's data may lead: to other places of its data, or to Android's folders in the container.
ANDROID = ("/data/", "/storage/", "/sdcard/", "/mnt/sdcard/", "/mnt/user/", "/mnt/runtime/", "/system/", "/system_ext/",
           "/vendor/", "/product/", "/apex/")
CHUNK = 1 << 20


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


@contextlib.contextmanager
def _whole(*more: Any) -> Iterator[None]:
    """What reading a damaged archive raises, in words for the player."""
    try:
        yield
    except (EOFError, zlib.error, gzip.BadGzipFile, tarfile.TarError, *more) as e:
        raise DamagedBackup(f"The backup is damaged or incomplete ({str(e).rstrip('.')}).") from e


def open_archive(path: str) -> Iterator[Tuple[tarfile.TarFile, tarfile.TarInfo]]:
    """The entries of a backup with the archive to read them from, reading all of it. tarfile alone takes an archive
    that was cut off between two files for a whole one; here it raises DamagedBackup, like every other damage."""
    with _whole(OSError), gzip.open(path, "rb") as stream:
        source = _LastBlock(stream)
        with tarfile.open(fileobj=source, mode="r:") as tar:
            for member in tar:
                yield tar, member
        if source.last != b"\0" * tarfile.BLOCKSIZE:
            raise EOFError("it ends in the middle")
        while stream.read(CHUNK):  # to the checksum at the very end
            pass


def _ids_here(which: str) -> List[List[int]]:
    """How the ids of this namespace are numbered outside of it: [here, outside, how many] each. which: uid or gid."""
    with open(f"/proc/self/{which}_map", encoding="ascii") as f:
        return [[int(n) for n in line.split()] for line in f]


def entries(path: str) -> Iterator[Tuple[tarfile.TarFile, tarfile.TarInfo]]:
    """open_archive() with owners as this namespace numbers them. FrameLoad up to v1.3.1 packed outside of it, and only
    the shared storage: such an archive begins with "external", which belongs to the user FrameLoad runs as."""
    maps: List[List[List[int]]] = []
    for number, (tar, member) in enumerate(open_archive(path)):
        if not number and os.geteuid() == 0 and member.name == "external" and member.uid:
            maps = [_ids_here("uid"), _ids_here("gid")]
            if maps[0][0][:2] != [0, member.uid]:
                maps = []
        if maps:
            member.uid, member.gid = (next((here + number - out for here, out, count in ids if 0 <= number - out < count), number)
                                      for number, ids in zip((member.uid, member.gid), maps))
        yield tar, member


def leads_out(name: str, target: str) -> bool:
    """Whether a link leads out of a game's data and Android's folders. FrameLoad writes into some folders of a game, so
    such a link is neither trusted in a backup nor put back."""
    if target.startswith("/"):
        return target != "/dev/null" and not (posixpath.normpath(target) + "/").startswith(ANDROID)
    return posixpath.normpath(posixpath.join(posixpath.dirname(name), target)).split("/")[0] not in SAVE_FOLDERS


def odd_links(members: Any) -> List[str]:
    """The links among a backup's entries that cannot be restored, as text for the player."""
    return [f"{m.name} -> {m.linkname}" for m in members if m.issym() and leads_out(m.name, m.linkname)]


def _unit(name: str) -> str:
    """The folder (or file) that changes places as a whole for this entry, "" for the folders around them."""
    parts = name.split("/")
    depth = 4 if parts[:3] == ["external", "Android", "data"] else 3 if parts[:2] == ["external", "Android"] else 2
    return "/".join(parts[:depth]) if len(parts) >= depth else ""


def _same(tar: tarfile.TarFile, member: tarfile.TarInfo, present: str) -> bool:
    """Whether the game's file is the one in the backup, with its time, mode and owner."""
    try:
        now = os.lstat(present)
        if (now.st_size, int(now.st_mtime), now.st_mode) != (member.size, int(member.mtime), 0o100000 | member.mode & 0o7777) \
                or (os.geteuid() == 0 and (now.st_uid, now.st_gid) != (member.uid, member.gid)):
            return False
        with open(present, "rb") as f:
            stream: Any = tar.extractfile(member)
            for one in iter(lambda: f.read(CHUNK), b""):
                with _whole():
                    if one != stream.read(CHUNK):
                        return False
        return True
    except OSError:
        return False


def plan(archive: str, data_dir: str, package: str) -> Dict[str, Any]:
    """What a restore will do. Raises DamagedBackup, or ValueError for an archive that is not a game's data."""
    names: Dict[str, str] = {}  # name -> where it leads, "" for what is no link
    same: List[str] = []
    needs = 0
    left_out: List[Tuple[str, str]] = []
    for tar, member in entries(archive):
        name = member.name.rstrip("/")
        parts = name.split("/")
        if name.startswith("/") or ".." in parts or "." in parts or "" in parts or parts[0] not in SAVE_FOLDERS:
            raise ValueError(f"Backup contains an unexpected entry: {member.name}")
        if member.islnk() and member.linkname.rstrip("/") not in names:
            raise ValueError(f"Backup contains a link that points outside: {member.name}")
        # A second name of a link is a link too, and leads somewhere else from its own folder.
        target = names[member.linkname.rstrip("/")] if member.islnk() else member.linkname if member.issym() else ""
        names[name] = names.get(name) or target
        if target and leads_out(name, target):
            left_out.append((name, target))
        elif member.isreg():
            if _same(tar, member, os.path.join(data_dir, name)):
                same.append(name)
            else:
                needs += (member.size + 4095) // 4096 * 4096
    for name in names:
        parts = name.split("/")
        if any(names.get("/".join(parts[:i])) for i in range(1, len(parts))):
            raise ValueError(f"Backup contains an entry inside a link: {name}")
    # Up to v1.3.1 a backup had the shared storage alone: it says nothing about the private saves, so those stay.
    held = {name.split("/")[0] for name in names}
    own = [unit for unit in (f"internal/{package}", f"external/Android/data/{package}") if unit.split("/")[0] in held]
    units = sorted({unit for unit in map(_unit, names) if unit} | set(own))
    return {"same": same, "needs": needs, "left_out": left_out, "units": units, "own": own, "private": "internal" in held}


def _clone(src: str, dst: str) -> None:
    """The same file under a second name, or a copy where that does not work."""
    try:
        os.link(src, dst, follow_symlinks=False)
    except OSError:
        shutil.copy2(src, dst, follow_symlinks=False)
        _own(dst, os.lstat(src).st_uid, os.lstat(src).st_gid)


def _own(path: str, uid: int, gid: int) -> None:
    if os.geteuid() == 0:  # in the container namespace; anybody else's files are their own anyway
        try:
            os.chown(path, uid, gid, follow_symlinks=False)
        except OSError as e:
            if e.errno != errno.EINVAL:  # an owner this headset does not have: the file itself matters more
                raise


def _copy_folder(src: str, dst: str) -> None:
    os.mkdir(dst)
    shutil.copystat(src, dst)
    _own(dst, os.stat(src).st_uid, os.stat(src).st_gid)


def _add_present(present: str, new: str, side: Set[str]) -> None:
    """Adds what the game has and the new state has not. side: paths in new whose SQLite side files are not wanted."""
    if not os.path.lexists(present):
        return
    if not os.path.isdir(present) or os.path.islink(present):
        if not os.path.lexists(new) and not any(new.endswith(end) and new[:-len(end)] in side for end in SIDE_FILES):
            _clone(present, new)
        return
    if not os.path.lexists(new):
        _copy_folder(present, new)
    elif not os.path.isdir(new) or os.path.islink(new):
        return
    for name in os.listdir(present):
        _add_present(os.path.join(present, name), os.path.join(new, name), side)


def build(archive: str, data_dir: str, work: str, what: Dict[str, Any], lacks_files: bool, caches: List[str]) -> None:
    """Puts the new state together in <work>/new. lacks_files: some could not be read when the backup was made, so what
    the game has beside it stays in its own folders too. caches: folders that automatic backups leave out."""
    new = os.path.join(work, "new")
    os.makedirs(new)
    same, skip = set(what["same"]), {name for name, _ in what["left_out"]}
    folders: List[tarfile.TarInfo] = []
    files: Set[str] = set()
    for tar, member in entries(archive):
        name = member.name.rstrip("/")
        path = os.path.join(new, name)
        if name in skip or member.ischr() or member.isblk():
            continue
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if member.isdir():
            os.makedirs(path, exist_ok=True)
            folders.append(member)
            continue
        if os.path.lexists(path):
            os.remove(path)  # twice in the archive: the last one counts
        if name in same:
            _clone(os.path.join(data_dir, name), path)
            files.add(path)
            continue
        if member.islnk():
            with contextlib.suppress(FileNotFoundError):  # one of what is left out
                _clone(os.path.join(new, member.linkname.rstrip("/")), path)
            continue
        if member.issym():
            os.symlink(member.linkname, path)
        elif member.isfifo():
            os.mkfifo(path)
        else:
            with _whole(), open(path, "wb") as f:
                shutil.copyfileobj(tar.extractfile(member), f, CHUNK)  # type: ignore[arg-type]
            files.add(path)
        _own(path, member.uid, member.gid)
        if not member.issym():
            os.chmod(path, member.mode & 0o7777)
        os.utime(path, (member.mtime, member.mtime), follow_symlinks=False)
    for unit in what["units"]:
        if lacks_files or unit not in what["own"]:
            os.makedirs(os.path.dirname(os.path.join(new, unit)), exist_ok=True)
            _add_present(os.path.join(data_dir, unit), os.path.join(new, unit), files)
    for name in caches:
        if os.path.isdir(os.path.dirname(os.path.join(new, name))) and not os.path.lexists(os.path.join(new, name)):
            _add_present(os.path.join(data_dir, name), os.path.join(new, name), set())
    for member in reversed(folders):  # last: files put into a folder change its time
        path = os.path.join(new, member.name.rstrip("/"))
        _own(path, member.uid, member.gid)
        os.chmod(path, member.mode & 0o7777)
        os.utime(path, (member.mtime, member.mtime))


def _around(data_dir: str, new: str, unit: str) -> None:
    """The folders a unit lies in, where the game does not have them (yet)."""
    parts = unit.split("/")[:-1]
    for i in range(1, len(parts) + 1):
        folder = os.path.join(*parts[:i])
        if not os.path.isdir(os.path.join(data_dir, folder)):
            _copy_folder(os.path.join(new, folder), os.path.join(data_dir, folder))


def swap(data_dir: str, work: str, units: List[str]) -> str:
    """The new state takes the place of the present one. Returns the folder where the old files are now."""
    new, old = os.path.join(work, "new"), os.path.join(work, "old")
    states = {unit: {"had": os.path.lexists(os.path.join(data_dir, unit)), "new": os.path.lexists(os.path.join(new, unit))}
              for unit in units}
    with open(os.path.join(work, "swap.json"), "w", encoding="utf-8") as f:  # what undo() needs after a crash
        json.dump(states, f)
        f.flush()
        os.fsync(f.fileno())
    try:
        for unit, state in states.items():
            os.makedirs(os.path.dirname(os.path.join(old, unit)), exist_ok=True)
            if state["had"]:
                os.rename(os.path.join(data_dir, unit), os.path.join(old, unit))
            if state["new"]:
                _around(data_dir, new, unit)
                os.rename(os.path.join(new, unit), os.path.join(data_dir, unit))
        done = os.path.join(data_dir, DONE + os.path.basename(work)[len(WORK):])
        os.rename(work, done)  # from here on the restore counts
    except BaseException:
        undo(data_dir, work)
        raise
    return done


def undo(data_dir: str, work: str) -> None:
    """Goes back to the state before a swap that did not get to its end."""
    new, old = os.path.join(work, "new"), os.path.join(work, "old")
    try:
        with open(os.path.join(work, "swap.json"), encoding="utf-8") as f:
            states = json.load(f)
    except FileNotFoundError:
        states = {}  # it had not begun
    except ValueError:
        states = {}  # cut off while it was written, so before it began
    for unit, state in states.items():
        present, fresh, former = (os.path.join(folder, unit) for folder in (data_dir, new, old))
        if state["had"] and not os.path.lexists(former):
            continue  # its turn had not come
        if os.path.lexists(present):
            if state["new"] and not os.path.lexists(fresh):
                os.makedirs(os.path.dirname(fresh), exist_ok=True)
                os.rename(present, fresh)
            elif state["had"]:  # not from the backup: the game was started in between and made a new one
                os.rename(present, f"{present}.kept~{uuid.uuid4().hex[:8]}")
        if state["had"]:
            os.rename(former, present)


def finish(data_dir: str) -> List[str]:
    """Puts right what a crash left of a restore: one that was not through is undone. Returns what it dealt with."""
    found = []
    for name in sorted(os.listdir(data_dir)):
        path = os.path.join(data_dir, name)
        if name.startswith(WORK):
            undo(data_dir, path)
        elif not name.startswith(DONE):
            continue
        shutil.rmtree(path)
        found.append(name)
    return found


def main(step: str, *args: str) -> Any:
    if step == "plan":  # archive, data folder, package, work folder
        archive, data_dir, package, work = args
        what = plan(archive, data_dir, package)
        os.makedirs(work)
        with open(os.path.join(work, "plan.json"), "w", encoding="utf-8") as f:
            json.dump(what, f)
        return {"needs": what["needs"], "left_out": [f"{name} -> {target}" for name, target in what["left_out"]],
                "private": what["private"]}
    if step == "finish":
        return finish(*args)
    archive, data_dir, work = args[:3]
    with open(os.path.join(work, "plan.json"), encoding="utf-8") as f:
        what = json.load(f)
    if step == "build":
        return build(archive, data_dir, work, what, args[3] == "lacks files", list(args[4:]))
    return swap(data_dir, work, what["units"])


if __name__ == "__main__":
    try:
        print(json.dumps({"result": main(*sys.argv[1:])}))
    except (OSError, ValueError) as error:
        print(json.dumps({"error": str(error), "kind": type(error).__name__}))
        sys.exit(3)
