"""FrameLoad's patched FrameBridge adapter in FrameLoad's own FramePort install (source: native/framebridge).

FramePort copies its prebuilt adapter, artifacts/<abi>/libopenxr_loader_generic.so, into every game it ports.
Before a port FrameLoad puts its patched build of that adapter there, but only while the file is byte for byte the
one the FramePort release ships (the build's ORIGINAL_SHA256SUMS). The patched build comes from FrameLoad's
release framebridge-<version>-p<n> (find_build) and is checked against that release's SHA256SUMS before it is used; the original is
kept beside it (<name>.frameload-original), with a note of which file FrameLoad put there (<name>.frameload-patch).
The original goes back when there is no patch for the installed FramePort, but only over exactly that file: FramePort
updates itself, and an original kept from before belongs to the older version. Every other case (another FramePort, a
FramePort run from PATH, no network) ports exactly as before.

A ported game whose APK carries the patch, or FramePort's own fix for the same games (1.4.1 and later), logs it
("wait_balance:" is in the library), see has_patch(). That text never tells whose file an adapter is.
"""
from __future__ import annotations

import glob
import hashlib
import http.client
import json
import os
import re
import shutil
import time
import urllib.request
from typing import Any, Callable, Dict, Optional

from ..config import CACHE_DIR
from ..system.fsutil import is_recent, write_json

ADAPTER = "libopenxr_loader_generic.so"
ORIGINAL_SUFFIX = ".frameload-original"
NOTE_SUFFIX = ".frameload-patch"  # {"frameport": version, "sha256": the patched file FrameLoad put there}
MARKER = b"wait_balance:"  # a log text of adapters that can end a frame the game never began
OUR_MARKER = b"began and ended it empty"  # ... and of FrameLoad's builds of FramePort 1.4.0's adapter only
# FramePort's own adapter ends such frames from this version on, and only on a thread that has begun frames before:
# FrameLoad's does it on any, which can crash an Unreal game that stands still for longer than half a second.
OWN_FIX_SINCE = (1, 4, 1)
# FramePort 1.4.0's own adapters, the only ones FrameLoad ever patched. FrameLoad 1.5.4 to 1.6.0 could put them back
# over those of a newer FramePort, see has_old_adapter().
ORIGINAL_1_4_0 = {
    "arm64-v8a": "be863bb0001bc60e9bbd691753f5c5968664ae7917b29258dd15b7a9dd1c3ade",
    "armeabi-v7a": "2f978a24bc78a33a4162f5d35ec13d722a5a965a67772bd6128cbd6f8b0b4b17",
}
REPO = "Crypto90/frameload"
RELEASES_API = f"https://api.github.com/repos/{REPO}/releases?per_page=100"
DOWNLOAD = f"https://github.com/{REPO}/releases/download/{{tag}}/{{name}}"
ABIS = ("arm64-v8a", "armeabi-v7a")
BUILDS_CACHE = os.path.join(CACHE_DIR, "framebridge", "builds.json")
CACHE_SECONDS = 6 * 3600
Log = Callable[[str], None]


def _urlopen(url: str, timeout: float = 30):
    req = urllib.request.Request(url, headers={"User-Agent": "FrameLoad", "Accept": "application/vnd.github+json"})
    return urllib.request.urlopen(req, timeout=timeout)  # tests replace this


def _sums(text: str) -> Dict[str, str]:
    """{abi: sha256} from lines "<sha>  libopenxr_loader_generic-<abi>.so"."""
    out = {}
    for line in text.splitlines():
        m = re.match(r"([0-9a-f]{64})\s+\*?libopenxr_loader_generic-([\w-]+)\.so$", line.strip())
        if m:
            out[m.group(2)] = m.group(1)
    return out


def find_build(version: str, now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """The newest patched build for this FramePort version ({tag, patched, original}), from FrameLoad's releases
    framebridge-<version>-p<revision> (.github/workflows/framebridge.yml builds one for every FramePort release).
    None when there is none (yet). Answers are kept for CACHE_SECONDS, a missing build included."""
    now = time.time() if now is None else now
    try:
        with open(BUILDS_CACHE, encoding="utf-8") as f:
            cached = json.load(f)
    except (OSError, ValueError):
        cached = {}
    hit = cached.get(version)
    if isinstance(hit, dict) and is_recent(hit.get("time"), CACHE_SECONDS, now):
        return hit.get("build")
    build = None
    try:
        with _urlopen(RELEASES_API) as resp:
            releases = json.loads(resp.read(4 * 1024 * 1024).decode("utf-8"))
        pattern = re.compile(r"framebridge-" + re.escape(version) + r"-p(\d+)$")
        found = [(int(m.group(1)), r) for r in releases if isinstance(r, dict)
                 for m in [pattern.match(str(r.get("tag_name", "")))] if m]
        if found:
            release = max(found, key=lambda x: x[0])[1]
            tag = release["tag_name"]
            assets = {a.get("name"): a for a in release.get("assets", [])}
            if {"SHA256SUMS", "ORIGINAL_SHA256SUMS"} <= set(assets):
                with _urlopen(DOWNLOAD.format(tag=tag, name="SHA256SUMS")) as resp:
                    patched = _sums(resp.read(65536).decode("utf-8"))
                with _urlopen(DOWNLOAD.format(tag=tag, name="ORIGINAL_SHA256SUMS")) as resp:
                    original = _sums(resp.read(65536).decode("utf-8"))
                if patched and original:
                    build = {"tag": tag, "patched": patched, "original": original}
    except (OSError, http.client.HTTPException, ValueError, KeyError) as e:
        print(f"[FrameLoad] Could not look up the patched FrameBridge for FramePort {version}: {e}")
        return (hit or {}).get("build") if isinstance(hit, dict) else None
    cached[version] = {"time": now, "build": build}
    try:
        os.makedirs(os.path.dirname(BUILDS_CACHE), exist_ok=True)
        with open(BUILDS_CACHE + ".tmp", "w", encoding="utf-8") as f:
            json.dump(cached, f)
        os.replace(BUILDS_CACHE + ".tmp", BUILDS_CACHE)
    except OSError:
        pass
    return build


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def artifacts_dir(venv: str) -> Optional[str]:
    """FramePort's prebuilt artifacts inside FrameLoad's venv (the wheel keeps them in frameport/_data)."""
    found = sorted(glob.glob(os.path.join(venv, "lib", "python3*", "site-packages", "frameport", "_data", "artifacts")))
    return found[-1] if found else None


def _shipped(art: str) -> Dict[str, str]:
    """{abi: sha256} of the adapters the installed FramePort came with, from its own artifacts/SHA256SUMS
    ("<sha>  ./<abi>/libopenxr_loader_generic.so"); {} when it cannot be read."""
    try:
        with open(os.path.join(art, "SHA256SUMS"), encoding="utf-8") as f:
            found = re.findall(r"^([0-9a-f]{64})\s+\*?(?:\./)?([\w-]+)/" + re.escape(ADAPTER) + r"\s*$", f.read(), re.M)
    except (OSError, ValueError):
        return {}
    return {abi: sha for sha, abi in found}


def has_old_adapter(venv: str) -> bool:
    """Whether FrameLoad's FramePort has FramePort 1.4.0's adapter although it came with another one: what an older
    FrameLoad left behind after a FramePort update. Any other unknown file is not FrameLoad's to replace."""
    art = artifacts_dir(venv)
    shipped = _shipped(art) if art else {}
    for abi, sha in shipped.items():
        path = os.path.join(art, abi, ADAPTER)
        if sha != ORIGINAL_1_4_0.get(abi) and os.path.isfile(path) and _sha256(path) == ORIGINAL_1_4_0.get(abi):
            return True
    return False


def _is_ours(path: str, current: str, shipped: Optional[str]) -> bool:
    """Whether the adapter at path (sha256: current) is the one FrameLoad put there, with its original beside it."""
    saved, note = path + ORIGINAL_SUFFIX, path + NOTE_SUFFIX
    if not os.path.isfile(saved):
        return False
    try:
        with open(note, encoding="utf-8") as f:
            return json.load(f)["sha256"] == current
    except FileNotFoundError:
        # Patched by FrameLoad 1.6.0 or older, which left no note: the kept original must be the installed FramePort's.
        return bool(shipped) and current != shipped and _sha256(saved) == shipped
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _forget(path: str) -> None:
    """Removes the kept original and the note about it."""
    for suffix in (ORIGINAL_SUFFIX, NOTE_SUFFIX):
        if os.path.exists(path + suffix):
            os.remove(path + suffix)


def _download(url: str, dest: str, sha: str) -> bool:
    tmp = dest + ".part"
    try:
        with _urlopen(url, 60) as resp, open(tmp, "wb") as f:
            f.write(resp.read(32 * 1024 * 1024))
        if _sha256(tmp) != sha:
            os.remove(tmp)
            return False
        os.replace(tmp, dest)
        return True
    except (OSError, http.client.HTTPException):
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False


def ensure(version: str, venv: str, log: Log, cache: str = os.path.join(CACHE_DIR, "framebridge")) -> str:
    """Puts the patched adapter into FramePort's artifacts for this FramePort version, or the originals back.
    Returns one line for the port's log."""
    art = artifacts_dir(venv)
    if not art:
        return "FrameBridge patch: FramePort's artifacts were not found; porting with FramePort's own adapter"
    entry = find_build(version) if version else None
    shipped = _shipped(art)
    lines = []
    for abi in ABIS:
        path = os.path.join(art, abi, ADAPTER)
        saved = path + ORIGINAL_SUFFIX
        if not os.path.isfile(path):
            continue
        current = _sha256(path)
        ours = _is_ours(path, current, shipped.get(abi))
        if not ours:
            _forget(path)  # FramePort wrote this file itself (an update): the original kept here is an older one's
        if not entry or not entry["patched"].get(abi):
            if ours:  # no patched build to vouch for: back to FramePort's own adapter
                os.replace(saved, path)
                _forget(path)
            continue
        want, original = entry["patched"][abi], entry["original"][abi]
        if current == want:
            lines.append(f"{abi} patched")
            continue
        if current != original:
            lines.append(f"{abi} left alone (not FramePort {version}'s own adapter)")
            continue
        os.makedirs(cache, exist_ok=True)
        cached = os.path.join(cache, f"{entry['tag']}-{abi}.so")
        if not (os.path.isfile(cached) and _sha256(cached) == want) and \
                not _download(DOWNLOAD.format(tag=entry["tag"], name=f"libopenxr_loader_generic-{abi}.so"), cached, want):
            lines.append(f"{abi} unpatched (the patched build could not be downloaded)")
            continue
        shutil.copyfile(cached, path + ".tmp")
        shutil.copyfile(path, saved)
        write_json(path + NOTE_SUFFIX, {"frameport": version, "sha256": want})
        os.replace(path + ".tmp", path)  # last, so that a cut in between leaves FramePort's own adapter in use
        lines.append(f"{abi} patched ({entry['tag']})")
    text = "FrameBridge patch: " + (", ".join(lines) if lines else f"none for FramePort {version or '?'}")
    log(text)
    return text


def has_patch(apk_path: str, marker: bytes = MARKER) -> bool:
    """Whether a ported APK carries an adapter that ends such frames; with OUR_MARKER, FrameLoad's own."""
    import zipfile

    try:
        with zipfile.ZipFile(apk_path) as zf:
            name = f"lib/arm64-v8a/{ADAPTER}"
            return name in zf.namelist() and marker in zf.read(name)
    except (OSError, zipfile.BadZipFile, KeyError):
        return False
