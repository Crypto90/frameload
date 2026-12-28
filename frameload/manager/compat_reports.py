"""The compatibility list at frameload.crypto90.de (website/ in this repository).

Two separate switches under System:
* show: the library shows each game's community status. FrameLoad fetches the whole public list (it never
  says which games are installed) at most every few hours and keeps a copy.
* recommended: the settings the list recommends for a game (foveation, graphics driver workaround and the like)
  apply to it under the player's own, from its install on, so a game known to hang starts with its fix.
* share: after each finished session that says something about the game the headset sends one anonymous report: the game, when it ended and how
  long it ran, whether it showed its picture, how it ended, the settings it used and the versions around it
  (payload() has every field), with a random id made once on this headset, plus the game's launcher icon while
  the list has the game but no icon for it. No name, account or log. Off until the player turns it on. A new
  field also belongs into the texts that name them all (tests/test_website.py knows where).
"""
from __future__ import annotations

import base64
import json
import os
import threading
import time
import urllib.error
import urllib.request
import uuid
from typing import Any, Dict, List, Optional

from .. import __version__
from ..config import Config, DATA_DIR, SettingsNotSaved
from ..system.fsutil import is_recent, write_json

SERVER = "https://frameload.crypto90.de"
CACHE_FILE = os.path.join(DATA_DIR, "compat_list.json")
REFRESH_SECONDS = 6 * 3600
RETRY_SECONDS = 15 * 60
TIMEOUT = 8
LIST_MAX_BYTES = 4 * 1024 * 1024  # the site keeps its list shorter (website/app/list.php)
ICON_MAX_BYTES = 256 * 1024  # what the site takes (website/app/icons.php)
NORMAL_ENDS = ("quit", "stopped_player", "stopped_frameload", "closed_by_steam")
FAILED_STARTS = ("start_failed", "closed_early")
MIN_PLAY_SECONDS = 120
LOADING_SECONDS = 60  # a VR game that was stopped before that without a picture was still loading
# Why a game could not start on this headset only (launchlog.RULES): no other player learns anything from it.
LOCAL_CAUSES = ("podman ran out of kernel keyrings", "The game's files were not found", "Lepton was not found",
                "The game's data files are missing")
# The settings the list may recommend: ones that make a game run, never taste (resolution, refresh rate).
RECOMMENDABLE = ("foveation", "gpu_driver", "hide_space_warp", "stable_local")
# Reports that did not get through (no network, the site was down): sent after the next one that does.
UNSENT_FILE = os.path.join(DATA_DIR, "compat_unsent.json")
UNSENT_MAX = 20
UNSENT_DAYS = 14

_lock = threading.Lock()
_sending = threading.Lock()  # one report at a time: the ones that did not get through are in one file
_state: Dict[str, Any] = {"list": None, "etag": "", "fetched": 0.0, "tried": 0.0, "fetching": False, "last_report": None}


def _urlopen(request: urllib.request.Request, timeout: float):
    return urllib.request.urlopen(request, timeout=timeout)  # tests replace this


def settings() -> Dict[str, Any]:
    cfg = Config.get().raw.get("compat", {})
    return {"show": bool(cfg.get("show", True)), "share": bool(cfg.get("share", False)),
            "recommended": bool(cfg.get("recommended", True)),
            "server": SERVER, "last_report": _state["last_report"],
            "list_updated": int(_state["fetched"]) or None}


def save_settings(body: Dict[str, Any]) -> Dict[str, Any]:
    with Config.lock:
        cfg = Config.get()
        compat = dict(cfg.raw.get("compat", {}))
        for key in ("show", "share", "recommended"):
            if key in body:
                compat[key] = bool(body[key])
        try:
            cfg["compat"] = compat
        except SettingsNotSaved as e:
            if not settings()["share"] or compat.get("share"):
                raise
            cfg.hold("compat", share=False)  # switched off counts at once, also on a full drive
            _write_unsent([])
            raise SettingsNotSaved("Reports are no longer shared, but that could not be saved: after a restart of FrameLoad "
                                   "sharing is on again. If the drive is full, free some space under Storage, and FrameLoad "
                                   "saves it by itself.") from e
    if not compat.get("share"):
        _write_unsent([])
    return settings()


def _install_id() -> str:
    """A random id made once on this headset, so each headset's latest session counts once."""
    with Config.lock:
        cfg = Config.get()
        compat = dict(cfg.raw.get("compat", {}))
        if not compat.get("install_id"):
            compat["install_id"] = str(uuid.uuid4())
            cfg["compat"] = compat
        return compat["install_id"]


def showed_picture(record: Dict[str, Any]) -> bool:
    """Whether a session showed its picture. A 2D app reports no frames, but one that started has its window."""
    if record.get("kind") == "2d":
        return record.get("outcome") not in FAILED_STARTS
    return bool((record.get("frames") or {}).get("drew"))


def says_something(record: Dict[str, Any]) -> bool:
    """Whether a session tells other players anything about the game. Not when the reason was this headset (a card that
    was out, no Lepton), when the player stopped it while it loaded or closed a 2D app within two minutes, when
    nobody watched whether a VR game drew (FrameLoad did not run), or when the clock was put right meanwhile and nobody
    knows how long it ran: that must not count against the game."""
    outcome, duration = record.get("outcome"), int(record.get("duration") or 0)
    if record.get("end_source") == ".launch_error" or (outcome == "start_failed" and record.get("cause") in LOCAL_CAUSES):
        return False
    if not duration and outcome not in FAILED_STARTS:
        return False
    if outcome not in NORMAL_ENDS:
        return outcome != "unknown"
    if record.get("kind") == "2d":
        return duration >= MIN_PLAY_SECONDS
    drew = (record.get("frames") or {}).get("drew")
    return bool(drew) or (drew is not None and duration >= LOADING_SECONDS)


def rating(record: Dict[str, Any]) -> str:
    """working, partial or broken: the same rule as the website (website/app/status.php)."""
    outcome = record.get("outcome", "")
    duration = int(record.get("duration") or 0)
    drew = showed_picture(record)
    fixed = bool(record.get("auto_fix"))
    if outcome in FAILED_STARTS or not drew:
        return "partial" if duration >= 300 and outcome not in FAILED_STARTS else "broken"
    if outcome in NORMAL_ENDS:
        return "working" if duration >= MIN_PLAY_SECONDS and not fixed else "partial"
    return "partial" if duration >= 60 or fixed else "broken"


def _os_build() -> str:
    try:
        with open("/etc/os-release", encoding="utf-8") as f:
            for line in f:
                if line.startswith("BUILD_ID="):
                    return line.split("=", 1)[1].strip().strip('"')[:40]
    except OSError:
        pass
    return ""


def game_icon(dep: Dict[str, Any]) -> Optional[str]:
    """The game's icon as base64, for a list that has none: only the launcher icon out of its own APK, never a
    downloaded cover or a picture FrameLoad drew."""
    from ..installer.artwork import apk_icon_kind, slot_file

    art_dir = os.path.join(dep.get("anchor") or dep.get("base") or "", "artwork")
    path = slot_file(art_dir, "apk_icon") if apk_icon_kind(art_dir) in ("full", "foreground") else None
    try:
        if not path or os.path.getsize(path) > ICON_MAX_BYTES:
            return None
        with open(path, "rb") as f:
            return base64.b64encode(f.read()).decode("ascii")
    except OSError:
        return None


def _list_wants_icon(package: str) -> bool:
    """Only a listed game gets an icon, and `icon` is null only while the site would take one: a game whose icon
    waits for approval or was removed carries a neutral picture's address."""
    entry = (_state["list"] or {}).get(package)
    return isinstance(entry, dict) and not entry.get("icon")


def payload(record: Dict[str, Any], dep: Dict[str, Any]) -> Dict[str, Any]:
    from .tuning import TuningManager

    effective = record.get("settings")
    if not isinstance(effective, dict):  # a record made before reports carried the session's own settings
        try:
            effective = TuningManager.effective_settings(dep)
        except Exception:
            effective = {}
    frames = record.get("frames") or {}
    body = {
        "install_id": _install_id(),
        "package": record.get("package") or dep.get("package"),
        "title": dep.get("title") or record.get("title") or "",
        "version_code": str(dep.get("version_code") or ""),
        "version_name": str(dep.get("version_name") or "")[:40],
        "engine": dep.get("engine") or "",
        "outcome": record.get("outcome", ""),
        "session_end": int(record.get("end") or 0),
        "duration": int(record.get("duration") or 0),
        "drew": showed_picture(record),
        "fps": frames.get("fps"),
        "auto_fix": record.get("auto_fix") or "",
        "settings": {k: effective[k] for k in ("scale", "refresh_rate", "foveation", "gpu_driver") if k in effective},
        "framebridge": bool(dep.get("framebridge")),
        "frameload_version": __version__,
        "os_build": _os_build(),
        "lepton": (record.get("lepton") or "")[:60],
    }
    with _lock:
        _load_cache()
    if _list_wants_icon(body["package"]):
        icon = game_icon(dep)
        if icon:
            body["icon"] = icon
    return body


def send(record: Dict[str, Any], dep: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Sends one session report now; None when sharing is off, the session says nothing or it could not be sent."""
    if not settings()["share"] or record.get("kind") not in (None, "vr", "2d") or not says_something(record):
        return None
    with _sending:
        return _send(record, dep)


def _send(record: Dict[str, Any], dep: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    try:
        sent = payload(record, dep)
    except SettingsNotSaved as e:  # without a lasting id this headset would count as a new one each time
        _state["last_report"] = {"time": int(time.time()), "package": record.get("package"), "error": str(e)}
        return None
    try:
        answer = _post(sent)
    except Exception as e:
        error = str(e)[:200]
        if isinstance(e, urllib.error.HTTPError) and e.code == 403:  # its owner blocked the game
            error = "The compatibility list takes no reports for this game. You do not need to do anything."
        elif _may_work_later(e) and settings()["share"]:
            _write_unsent([*_unsent(), {k: v for k, v in sent.items() if k != "icon"}])
            error = f"{error}. It is sent after the next session."
        _state["last_report"] = {"time": int(time.time()), "package": record.get("package"), "error": error}
        return None
    _state["last_report"] = {"time": int(time.time()), "package": record.get("package"),
                             "rating": answer.get("rating"), "status": answer.get("status")}
    # A report changes nothing on the list for a day, so there is no need to fetch it again. Only the icon is not
    # sent a second time, whether the site took it or not, until the list says something new.
    entry = (_state["list"] or {}).get(sent["package"])
    if "icon" in sent and isinstance(entry, dict) and not str(answer.get("icon")).startswith("too many"):
        entry["icon"] = "sent"
    _send_unsent()
    return answer


def _post(sent: Dict[str, Any]) -> Dict[str, Any]:
    request = urllib.request.Request(f"{SERVER}/api/v1/report.php", data=json.dumps(sent).encode("utf-8"), method="POST",
                                     headers={"Content-Type": "application/json", "User-Agent": f"FrameLoad/{__version__}"})
    with _urlopen(request, TIMEOUT) as response:
        answer = json.loads(response.read(65536).decode("utf-8"))
    if not isinstance(answer, dict):  # the login page of a hotel's network, or anything else in between
        raise ValueError("The answer did not come from the compatibility list")
    return answer


def _may_work_later(e: Exception) -> bool:
    """Not when the site read the report and refused it: it would again."""
    return not isinstance(e, urllib.error.HTTPError) or e.code == 429 or e.code >= 500


def _unsent() -> List[Dict[str, Any]]:
    try:
        with open(UNSENT_FILE, "r", encoding="utf-8") as f:
            kept = json.load(f)
        since = time.time() - UNSENT_DAYS * 86400
        return [r for r in kept if isinstance(r, dict) and int(r.get("session_end") or 0) > since]
    except (OSError, TypeError, ValueError):
        return []


def _write_unsent(reports: List[Dict[str, Any]]) -> None:
    """Keeps these reports for later: none once the player has switched sharing off, also when that was just now."""
    try:
        with Config.lock:
            if reports and settings()["share"]:
                write_json(UNSENT_FILE, reports[-UNSENT_MAX:])
            elif os.path.exists(UNSENT_FILE):
                os.remove(UNSENT_FILE)
    except OSError as e:
        print(f"[FrameLoad] Could not keep a compatibility report for later: {e}")


def _send_unsent() -> None:
    """Sends the kept reports, now that the site answers. The site knows a session it has already."""
    left = _unsent()
    while left and settings()["share"]:
        try:
            _post(left[0])
        except Exception as e:
            if _may_work_later(e):
                break
        left.pop(0)
    _write_unsent(left)


def report(record: Dict[str, Any], dep: Dict[str, Any]) -> None:
    """After a session: sends its report in the background when the player shares them."""
    if settings()["share"]:
        threading.Thread(target=send, args=(record, dep), daemon=True, name="compat-report").start()


def _load_cache() -> None:
    if _state["list"] is not None:
        return
    try:
        with open(CACHE_FILE, "r", encoding="utf-8") as f:
            cached = json.load(f)
        _state["list"] = cached.get("games") or {}
        _state["fetched"] = float(cached.get("fetched") or 0)
        _state["etag"] = str(cached.get("etag") or "")
    except (OSError, ValueError):
        _state["list"] = {}


def _fetch() -> None:
    try:
        request = urllib.request.Request(f"{SERVER}/api/v1/compat.php",
                                         headers={"User-Agent": f"FrameLoad/{__version__}"})
        if _state["list"] and _state["etag"]:
            request.add_header("If-None-Match", _state["etag"])
        try:
            with _urlopen(request, TIMEOUT) as response:
                raw = response.read(LIST_MAX_BYTES + 1)
                etag = response.headers.get("ETag") or ""
            if len(raw) > LIST_MAX_BYTES:
                raise ValueError(f"it is larger than FrameLoad reads ({LIST_MAX_BYTES >> 20} MB)")
            games = json.loads(raw.decode("utf-8")).get("games") or {}
        except urllib.error.HTTPError as e:
            if e.code != 304:
                raise
            games, etag = _state["list"], _state["etag"]  # nothing has changed
        if not isinstance(games, dict):
            raise ValueError("unexpected answer")
        now = time.time()
        with _lock:
            _state.update(list=games, fetched=now, etag=etag)
        write_json(CACHE_FILE, {"fetched": now, "etag": etag, "games": games}, indent=None)
    except Exception as e:
        print(f"[FrameLoad] Could not fetch the compatibility list: {e}")
        return
    finally:
        _state["fetching"] = False
    _sync_installed()


def _sync_installed() -> None:
    """Writes changed recommendations into the launchers of installed games, so a start from Steam has them too."""
    from .installed import InstalledManager
    from .tuning import TuningManager

    try:
        games = InstalledManager.list_installed()
    except Exception as e:
        print(f"[FrameLoad] Could not list games for recommended settings: {e}")
        return
    for game in games:
        try:
            TuningManager.sync_recommended(game.get("package", ""))
        except Exception as e:
            print(f"[FrameLoad] Could not apply recommended settings to {game.get('package')}: {e}")


def _refresh_if_stale() -> None:
    with _lock:
        _load_cache()
        now = time.time()
        stale = not is_recent(_state["fetched"], REFRESH_SECONDS, now) and not is_recent(_state["tried"], RETRY_SECONDS, now)
        if stale and not _state["fetching"]:
            _state["fetching"], _state["tried"] = True, now
            threading.Thread(target=_fetch, daemon=True, name="compat-list").start()


def recommended(package: str, version_code: Any = None) -> Dict[str, Any]:
    """The settings the list recommends for a game (only RECOMMENDABLE keys with valid values), {} when none
    or when the player turned recommendations off. The site learns them from reports per version code: the
    installed version's own come first, else the game's (its newest version with evidence, or the team's test)."""
    if not package or not settings()["recommended"]:
        return {}
    with _lock:
        _load_cache()  # only the copy: fetching is the library's (community), never a launcher's
    entry = (_state["list"] or {}).get(package)
    if not isinstance(entry, dict):
        return {}
    by_version = entry.get("settings_by_version")
    raw = by_version.get(str(version_code)) if isinstance(by_version, dict) and version_code not in (None, "") else None
    if not isinstance(raw, dict):
        raw = entry.get("settings")
    if not isinstance(raw, dict):
        return {}
    from .tuning import coerce_setting

    out: Dict[str, Any] = {}
    for key in RECOMMENDABLE:
        if key in raw:
            try:
                out[key] = coerce_setting(key, raw[key])
            except (KeyError, TypeError, ValueError):
                pass  # a value this version does not know
    return out


def community() -> Dict[str, Any]:
    """The cached list; a stale one is refreshed in the background, never while a page waits."""
    current = settings()
    if current["show"] or current["recommended"]:
        _refresh_if_stale()
    if not current["show"]:
        return {}
    return _state["list"] or {}


STATUS_LABELS = {"working": "Working", "partial": "Partial", "broken": "Not working", "untested": "Untested"}
VERSION_MIN_HEADSETS = 3  # the site's STATUS_MIN_HEADSETS: from then on a version's own reports decide


def annotate(games: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Adds `community` (status, label, note, best settings, link) to the games the list knows. When enough
    headsets reported the installed version, its own status replaces the game's (an update can break a game)."""
    listed = community()
    for game in games:
        entry = listed.get(game.get("package"))
        if isinstance(entry, dict) and entry.get("status"):
            info = {k: entry.get(k) for k in ("status", "label", "note", "settings_text", "reports", "url")}
            versions = entry.get("status_by_version")
            own = versions.get(str(game.get("version_code") or "")) if isinstance(versions, dict) else None
            if isinstance(own, dict) and own.get("status") in STATUS_LABELS \
                    and int(own.get("reports") or 0) >= VERSION_MIN_HEADSETS:
                info.update(status=own["status"], label=STATUS_LABELS[own["status"]], reports=int(own["reports"]),
                            version=str(game.get("version_code")))
            game["community"] = info
    return games
