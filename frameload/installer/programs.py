"""What the installers for Windows and Linux programs share: what a folder or ZIP holds, which app a program is (its
id), and the part of launch.sh that starts it and notes its log and play time."""
from __future__ import annotations

import contextlib
import filecmp
import hashlib
import os
import re
import shutil
import stat
import zipfile
import zlib
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterator, List, Optional

from ..config import HOME
from ..system.fsutil import is_valid_package
from . import placing

SAME_NAME_MAX = 20   # programs of one name that can be installed side by side
LISTED = 20          # programs of a folder the player can choose from
START_BYTES = 64     # of a file, to tell what it is
LINK_MAX = 4096      # length of a link's target in a ZIP

# Both launch.sh templates hold these two parts. They go through str.format, so their braces are doubled.
LAUNCH_SETUP = r"""# What the program writes goes into launch.log. On a full drive it starts without one.
if : 2>/dev/null >"$app_dir/launch.log"; then exec >"$app_dir/launch.log" 2>&1; fi
# Why a start failed, for FrameLoad's Launch Log.
fail() {{ echo "$1" >&2; {{ echo "$1" >"$app_dir/.launch_error"; }} 2>/dev/null || true; exit 1; }}
[[ -f "$program" ]] || fail "The program is missing: $program"
rm -f "$app_dir/.launch_error" 2>/dev/null || true

# Started by FrameLoad itself (Steam has not loaded this app yet), there is no display: take the running Steam's.
if [[ -z "${{DISPLAY:-}}${{WAYLAND_DISPLAY:-}}" ]]; then
    for pid in $(pgrep -u "$(id -u)" -x steam 2>/dev/null || true); do
        while IFS='=' read -r -d '' name value; do
            case "$name" in
                DISPLAY|WAYLAND_DISPLAY|GAMESCOPE_WAYLAND_DISPLAY|XAUTHORITY|XDG_RUNTIME_DIR|DBUS_SESSION_BUS_ADDRESS)
                    export "$name=$value" ;;
            esac
        done 2>/dev/null <"/proc/$pid/environ" || true
    done
fi
"""
LAUNCH_RUN = r"""# The program runs as a child, so that its end can be noted. Being stopped is passed on to it.
child=''
started=''
stop() {{
    local rc=$? ended; trap - EXIT INT TERM HUP; ended=$(date +%s)
    # One line per session (start end) for FrameLoad's "last played" and play time.
    [[ -z "$started" ]] || printf '%s %s\n' "$started" "$ended" >>"$app_dir/.playtime" 2>/dev/null || true
    echo "[FrameLoad] $(date '+%F %T') ended with exit status $rc" || true
}}
end_program() {{ kill -TERM "$child" 2>/dev/null || true; wait "$child" 2>/dev/null || true; exit "$1"; }}
trap stop EXIT
trap 'end_program 129' HUP
trap 'end_program 130' INT
trap 'end_program 143' TERM
run() {{
    started=$(date +%s)
    echo "$started" 2>/dev/null >"$app_dir/.last_played" || true
    echo "[FrameLoad] $(date '+%F %T') starting $*" || true
    "$@" &
    child=$!
    wait "$child"
}}
"""


class SameName(RuntimeError):
    """An app of this name is installed, and it may be another program. Only the player can tell."""

    def __init__(self, others: List[Dict[str, Any]]) -> None:
        names = ", ".join(f"{other['title']} ({other['package']})" for other in others)
        super().__init__(f"An app of this name is installed already: {names}. Choose in the Install File tab whether this "
                         "is a new version of it or another program. Nothing was changed.")
        self.choices = others


@dataclass
class Item:
    """A file of a folder or ZIP."""
    path: str                   # below the folder, with /
    size: int
    mode: int                   # its permission bits
    start: Callable[[], bytes]  # reads its first bytes
    is_tool: bool = False       # comes with a program (an uninstaller, a runtime): started only when there is no other

    @property
    def is_hidden(self) -> bool:
        """.git/hooks, macOS's ._Game.exe: never a program to start."""
        return any(part.startswith(".") or part == "__MACOSX" for part in self.path.split("/"))


@dataclass
class Choice:
    """What settle() found out about a program."""
    package: str
    main: str   # the file that is started, below the folder
    title: str = ""  # what it is called where it is installed
    others: List[Dict[str, Any]] = field(default_factory=list)  # apps it may be a new version of: the player has to say


# --------------------------------------------------------------------------- folders and ZIP files
@contextlib.contextmanager
def open_zip(path: str) -> Iterator[zipfile.ZipFile]:
    """A ZIP the player chose. ValueError with words for the player when it cannot be read."""
    name = os.path.basename(path)
    try:
        with zipfile.ZipFile(path) as archive:
            if any(info.flag_bits & 0x1 for info in archive.infolist()):
                raise ValueError(f"{name} has a password. Unpack it yourself, then choose the unpacked folder.")
            yield archive
    except NotImplementedError as e:
        raise ValueError(f"{name} is packed in a way FrameLoad cannot read. Unpack it yourself, then choose the "
                         "unpacked folder.") from e
    except (zipfile.BadZipFile, zlib.error, EOFError) as e:
        raise ValueError(f"{name} is damaged or incomplete. Get it again, then try once more.") from e


def member_path(info: zipfile.ZipInfo) -> str:
    """Where a file of a ZIP goes, below the folder it is unpacked into."""
    name = info.filename if info.create_system == 3 else info.filename.replace("\\", "/")  # 3: made on Linux or macOS
    parts = [part for part in name.split("/") if part not in ("", ".")]
    if name.startswith("/") or ".." in parts or re.match(r"[A-Za-z]:/", name):
        raise ValueError("This ZIP was not unpacked: it has a file that belongs outside its own folder "
                         f"({info.filename[:120]!r}).")
    return "/".join(parts)


def _is_folder(info: zipfile.ZipInfo) -> bool:
    return info.is_dir() or info.create_system != 3 and info.filename.endswith("\\")


def unpack(archive_path: str, dest: str) -> None:
    """Unpacks a ZIP the player chose into the empty folder dest, with the marks of what can be started. Nothing lands
    outside it, and no links are made: a link to a file of the ZIP (libraries have them) becomes that file."""
    from ..manager.storage import format_size
    with open_zip(archive_path) as archive:
        infos = archive.infolist()
        need, free = sum(info.file_size for info in infos) + placing.ROOM, shutil.disk_usage(dest).free
        if need > free:
            raise OSError(f"Not enough free space on the internal storage to unpack {os.path.basename(archive_path)}. It "
                          f"needs {format_size(need)}, and {format_size(free)} are free. Nothing was changed.")
        links: Dict[str, str] = {}
        for info in infos:
            path, mode = member_path(info), info.external_attr >> 16
            if stat.S_ISLNK(mode):
                if info.file_size <= LINK_MAX:
                    links[path] = os.fsdecode(archive.read(info))
                continue
            target = os.path.join(dest, path)
            if _is_folder(info) or not path:
                os.makedirs(target, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with archive.open(info) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out, 1024 * 1024)
            os.chmod(target, 0o644 | mode & 0o111)
    while links:  # one can name another
        made = []
        for path, to in links.items():
            real = os.path.normpath(os.path.join(os.path.dirname(path), to))
            if not to.startswith("/") and real.split("/")[0] != ".." and os.path.isfile(os.path.join(dest, real)):
                made.append(path)
                target = os.path.join(dest, path)
                if not os.path.lexists(target):
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    os.link(os.path.join(dest, real), target)
        if not made:
            break
        links = {path: to for path, to in links.items() if path not in made}


@contextlib.contextmanager
def contents(source: str) -> Iterator[List[Item]]:
    """The files of a folder, or of a ZIP without unpacking it."""
    if not os.path.isdir(source):
        with open_zip(source) as archive:
            yield [Item(member_path(info), info.file_size, info.external_attr >> 16, _reader(archive.open, info))
                   for info in archive.infolist() if not _is_folder(info) and not stat.S_ISLNK(info.external_attr >> 16)]
        return
    items = []
    for root, _, names in os.walk(source):
        for name in names:
            full = os.path.join(root, name)
            with contextlib.suppress(OSError):  # a link that leads nowhere
                info = os.stat(full)
                if not stat.S_ISREG(info.st_mode):  # reading a pipe waits for ever
                    continue
                items.append(Item(os.path.relpath(full, source), info.st_size, info.st_mode, _reader(open, full)))
    yield items


def _reader(opener: Callable[..., Any], what: Any) -> Callable[[], bytes]:
    def start() -> bytes:
        try:
            with opener(what, "r" if isinstance(what, zipfile.ZipInfo) else "rb") as f:
                return f.read(START_BYTES)
        except OSError:
            return b""
    return start


def listed(items: List[Item]) -> List[Dict[str, Any]]:
    """The programs of a folder for the player to choose from, the one that is started by default first."""
    return [{"path": item.path, "size": item.size} for item in items[:LISTED]]


# --------------------------------------------------------------------------- the .exe of a program with more files
BIN_FOLDERS = ("bin", "binaries", "win64", "win32", "x64", "x86", "x86_64")
SHARED_FOLDERS = ("downloads", "desktop", "documents", "uploads", "tmp")


def program_folder(exe: str) -> str:
    """The folder an .exe needs around it, '' when it is a program by itself. Only sure signs count (its own data
    folder, libraries beside it), and never a folder that holds other things too, such as Downloads."""
    exe = os.path.realpath(exe)
    folder, stem = os.path.dirname(exe), os.path.splitext(os.path.basename(exe))[0].lower()
    try:
        names = {name.lower() for name in os.listdir(folder)}
    except OSError:
        return ""
    if not (stem.endswith("-win64-shipping") or {f"{stem}_data", f"{stem}.pck", "engine"} & names
            or any(name.endswith(".dll") for name in names)):
        return ""
    top = folder
    while os.path.basename(top).lower() in BIN_FOLDERS:  # <game>/Binaries/Win64/<game>-Win64-Shipping.exe
        top = os.path.dirname(top)
    if top != folder and os.path.isdir(os.path.join(os.path.dirname(top), "Engine")):
        top = os.path.dirname(top)
    return next((place for place in (top, folder) if not _is_shared(place)), "")


def _is_shared(folder: str) -> bool:
    home = os.path.realpath(HOME)
    return (home + "/").startswith(folder.rstrip("/") + "/") or os.path.ismount(folder) \
        or os.path.basename(folder).lower() in SHARED_FOLDERS


# --------------------------------------------------------------------------- which app a program is
def settle(prefix: str, name: str, source: str, found: List[Item], program: str = "", replaces: Optional[str] = None,
           alone: bool = False) -> Choice:
    """Which app a program is, and which of its files is started.

    Its id comes from the name of its file or folder, so that a new version finds the installed one. Another program can
    have the same name (Game.exe). It must not land in that one's folder, among its files and saves: unless the two are
    known to be the same, the player says so. replaces: the id of the app it is a new version of, "" for another
    program, None when nobody was asked yet (Choice.others then has the apps in question).

    found: the files that can be started, the best first. program: the one the player chose. An app that is installed
    goes on with the one it has. alone: the source is a single file, so its content tells what it is."""
    from ..manager.installed import InstalledManager
    from ..system import steam_session
    mains = [item.path for item in found]
    kept = mains if found[0].is_tool else [item.path for item in found if not item.is_tool]
    if program and program not in mains:
        raise ValueError(f"{program!r} is not a program in {os.path.basename(source)}. Press Inspect and choose again.")
    clean = re.sub(r"[^a-zA-Z0-9_]", "", name.lower().replace(" ", "_"))[:240]
    first = f"{prefix}.{clean}"
    ids = [first]
    if not clean.strip("_"):  # not a letter FrameLoad can use, so all such names had one id up to v1.6.1
        first = f"{prefix}.app_{hashlib.sha256(os.fsencode(name)).hexdigest()[:8]}"
        ids.append(first)
    free, others, away = "", [], steam_session.out_of_reach()
    for package in ids + [f"{first}_{n}" for n in range(2, SAME_NAME_MAX + 1)]:
        dep = InstalledManager.get_game(package) if is_valid_package(package) else None
        if not dep and package in away:  # with one id, only one of the two is shown once its card is back
            if replaces == package:
                raise ValueError(f"{away[package]} is on a drive that is not connected. Connect it, then try again.")
            others.append({"package": package, "title": away[package], "device_name": ""})
            continue
        if not dep:
            free = free or (package if package != ids[0] or package == first else "")
            continue
        used = str(dep.get("primary_exe") or dep.get("primary_bin") or "")
        app = Choice(package, program or (used if used in kept else mains[0]), str(dep.get("title") or package))
        if replaces == package or (replaces is None and (program or used in mains)
                                   and _is_same(dep, prefix, used, source, alone)):
            return app
        others.append({"package": package, "title": app.title, "device_name": dep.get("device_name", "")})
    if replaces:
        raise ValueError(f"{replaces} is not an installed app of this name.")
    if not free:
        raise ValueError(f"{SAME_NAME_MAX} apps of this name are installed. Rename the file or folder, then try again.")
    return Choice(free, program or mains[0], "", others if replaces is None else [])


def _is_same(dep: Dict[str, Any], prefix: str, used: str, source: str, alone: bool) -> bool:
    if not alone:
        return dep.get("source") == os.path.realpath(source)
    if used != os.path.basename(source):
        return False
    installed = os.path.join(dep.get("base") or "", "app" if prefix == "win" else "bin", used)
    try:
        return filecmp.cmp(installed, source, shallow=False)
    except OSError:
        return False


# --------------------------------------------------------------------------- setting it up
def write_launcher(anchor: str, text: str) -> str:
    """Writes <anchor>/launch.sh. A new file, so a launcher that is running keeps reading the old one."""
    path = os.path.join(anchor, "launch.sh")
    with open(path + ".tmp", "w", encoding="utf-8", errors="surrogateescape", newline="\n") as f:
        f.write(text)
    os.chmod(path + ".tmp", 0o755)
    os.replace(path + ".tmp", path)
    return path


def steam_id(steam: Dict[str, Any], appid: int) -> int:
    """The id Steam's shortcut of the app has: one made under an earlier title keeps its own."""
    ids = {user.get("appid") for user in (steam.get("users") or {}).values() if user.get("appid")}
    return ids.pop() if len(ids) == 1 else appid
