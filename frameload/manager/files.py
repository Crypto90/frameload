"""Finding installable files on the headset, and receiving them from a phone or PC."""
from __future__ import annotations

import os
import re
import shutil
import threading
import time
import unicodedata
from typing import Any, BinaryIO, Callable, Dict, List, Optional

from ..config import FRAMELOAD_DIR, HOME

UPLOAD_DIR = os.path.join(FRAMELOAD_DIR, "uploads")
INSTALLABLE = (".apk", ".xapk", ".apks", ".zip", ".obb", ".exe", ".appimage")
SESSION_RE = re.compile(r"[a-f0-9]{8,32}")
MAX_ENTRIES = 500
FREE_SPACE_MARGIN = 512 * 1024 * 1024
STALE_UPLOAD_SECONDS = 24 * 3600
MAX_NAME_BYTES = 200
RECHECK = 5  # seconds after which an upload that still runs is asked again whether its device may send it

_lock = threading.Lock()
_sent_as: Dict[str, str] = {}  # where an upload is stored -> the name the other device gave it


def roots() -> List[Dict[str, str]]:
    """Where the file browser may look: the home folder, removable drives and received uploads."""
    found = [{"name": "Home", "path": HOME}]
    downloads = os.path.join(HOME, "Downloads")
    if os.path.isdir(downloads):
        found.append({"name": "Downloads", "path": downloads})
    if os.path.isdir("/run/media"):
        found.append({"name": "Drives and microSD", "path": "/run/media"})
    if os.path.isdir(UPLOAD_DIR) and os.listdir(UPLOAD_DIR):
        found.append({"name": "Received from other devices", "path": UPLOAD_DIR})
    return found


def _inside_root(path: str) -> bool:
    real = os.path.realpath(path)
    for root in (HOME, "/run/media", UPLOAD_DIR):
        root_real = os.path.realpath(root)
        if real == root_real or real.startswith(root_real.rstrip(os.sep) + os.sep):
            return True
    return False


def browse(path: str = "") -> Dict[str, Any]:
    """Folders and installable files in path; the list of roots when path is empty."""
    if not path:
        return {"path": "", "parent": None, "entries": [
            {"name": r["name"], "path": r["path"], "is_dir": True, "size": 0} for r in roots()]}
    if not _inside_root(path) or not os.path.isdir(path):
        raise PermissionError("That folder is not available to the file browser.")

    entries: List[Dict[str, Any]] = []
    try:
        with os.scandir(path) as it:
            for entry in it:
                if entry.name.startswith("."):
                    continue
                try:
                    if entry.is_dir():
                        entries.append({"name": entry.name, "path": entry.path, "is_dir": True, "size": 0})
                    elif entry.name.lower().endswith(INSTALLABLE):
                        entries.append({"name": entry.name, "path": entry.path, "is_dir": False,
                                        "size": entry.stat().st_size})
                except OSError:
                    continue
    except OSError as e:
        raise PermissionError(f"Cannot read that folder: {e}") from e
    entries.sort(key=lambda e: (not e["is_dir"], e["name"].lower()))
    parent = os.path.dirname(path.rstrip(os.sep))
    return {
        "path": path,
        "parent": parent if parent and _inside_root(parent) else "",
        "entries": entries[:MAX_ENTRIES],
        "truncated": len(entries) > MAX_ENTRIES,
    }


def safe_upload_name(name: str, mark: str = "") -> str:
    """The file name an upload is stored under, or '' if it is not an installable file. Letters of every script stay
    as they are; a name that is too long loses the end of its stem, never its extension. mark goes before that."""
    name = unicodedata.normalize("NFC", os.path.basename(str(name).replace("\\", "/")).strip())
    stem, ext = os.path.splitext("".join(ch if ch in "._ ()[]+-" or unicodedata.category(ch)[0] in "LMN" else "_"
                                         for ch in name))
    if not stem or stem.startswith(".") or ext.lower() not in INSTALLABLE:
        return ""
    room = MAX_NAME_BYTES - len((mark + ext).encode("utf-8"))
    return stem.encode("utf-8", "replace")[:room].decode("utf-8", "ignore") + mark + ext


def _place_for(folder: str, name: str) -> str:
    """Where an upload goes. A file that is sent again replaces its first copy; another file whose name comes out the
    same gets a number."""
    with _lock:
        for path in [path for path in _sent_as if not os.path.lexists(os.path.dirname(path))]:
            del _sent_as[path]  # its folder was installed and deleted
        number = 1
        while True:
            target = os.path.join(folder, safe_upload_name(name, f" ({number})" if number > 1 else ""))
            if _sent_as.setdefault(target, name) == name:
                return target
            number += 1


def receive_upload(session: str, name: str, length: int, stream: BinaryIO,
                   allowed: Callable[[], bool] = lambda: True) -> Dict[str, Any]:
    """Stores one uploaded file in the session's folder, reading the body straight to disk. allowed: asked every few
    seconds whether the device may still send; PermissionError when it may not."""
    if not SESSION_RE.fullmatch(session or ""):
        raise ValueError("Invalid upload session")
    if not safe_upload_name(name):
        raise ValueError("Only .apk, .obb, .xapk, .apks, .zip, .exe and .AppImage files can be uploaded")
    if length <= 0:
        raise ValueError("Empty upload")
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    if length + FREE_SPACE_MARGIN > shutil.disk_usage(UPLOAD_DIR).free:
        raise OSError("Not enough free space on the headset for this file")

    folder = os.path.join(UPLOAD_DIR, session)
    os.makedirs(folder, exist_ok=True)
    target = _place_for(folder, name)
    partial = target + ".part"
    remaining, checked = length, time.monotonic()
    try:
        with open(partial, "wb") as out:
            while remaining > 0:
                chunk = stream.read(min(1024 * 1024, remaining))
                if not chunk:
                    break
                out.write(chunk)
                remaining -= len(chunk)
                if time.monotonic() - checked > RECHECK:
                    if not allowed():
                        raise PermissionError("This device was removed on the headset.")
                    checked = time.monotonic()
        if remaining:
            raise ConnectionError("The upload was interrupted")
        os.replace(partial, target)
    finally:
        if os.path.exists(partial):
            os.remove(partial)
    return {"success": True, "path": target, "folder": folder, "name": os.path.basename(target), "size": length}


def upload_session_of(path: str) -> Optional[str]:
    """The upload folder a path lives in, if it is an upload."""
    real = os.path.realpath(path)
    base = os.path.realpath(UPLOAD_DIR)
    if not real.startswith(base + os.sep):
        return None
    session = os.path.relpath(real, base).split(os.sep)[0]
    return os.path.join(base, session) if SESSION_RE.fullmatch(session) else None


def discard_upload(path: str) -> None:
    folder = upload_session_of(path)
    if folder:
        shutil.rmtree(folder, ignore_errors=True)


def clean_stale_uploads() -> int:
    """Removes uploads that were never installed."""
    removed = 0
    if not os.path.isdir(UPLOAD_DIR):
        return 0
    for name in os.listdir(UPLOAD_DIR):
        folder = os.path.join(UPLOAD_DIR, name)
        try:
            if time.time() - os.path.getmtime(folder) > STALE_UPLOAD_SECONDS:
                shutil.rmtree(folder, ignore_errors=True)
                removed += 1
        except OSError:
            continue
    return removed
