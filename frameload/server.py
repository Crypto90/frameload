"""High-performance multi-threaded HTTP server and REST API for FrameLoad."""
from __future__ import annotations

import base64
import errno
import hashlib
import html
import ipaddress
import json
import mimetypes
import os
import queue
import re
import shutil
import socket
import sys
import threading
import time
import traceback
import urllib.parse
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, List, Optional, Tuple

# Ensure repository root is in sys.path and package context is established
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

if __name__ == "__main__" and (__package__ is None or __package__ == ""):
    __package__ = "frameload"

RED = "\033[1;31m"
GREEN = "\033[1;32m"
YELLOW = "\033[1;33m"
CYAN = "\033[1;36m"
RESET = "\033[0m"


def color_excepthook(exc_type, exc_value, exc_traceback):
    import traceback
    tb = "".join(traceback.format_exception(exc_type, exc_value, exc_traceback))
    sys.stderr.write(f"{RED}{tb}{RESET}\n")

sys.excepthook = color_excepthook


from . import __version__
from .catalog.app_sources import BUILTIN as BUILTIN_SOURCE_IDS
from .catalog.app_sources import AppSources, RepoCatalog, RepoUnavailable, app_origin, switch_refusal
from .catalog.downloader import DownloadConflict, Downloader
from .catalog.vrp_mirror import VrpMirror
from .config import ANCHOR_DIR, Config, DATA_DIR, MIRROR_OFF, SettingsNotSaved, mirror_enabled
from .installer.artwork import image_extension
from .installer import hand_tracking, placing, porting, release_script
from .system import perf, power
from .installer.lepton_quest import LeptonInstaller, find_release_obb
from .installer.package_loader import PackageLoader, clean_stale_staging
from .installer.programs import SameName
from .manager import files as file_manager
from .manager import compat_reports, first_steps, github_reports, launchlog
from .manager import sessions
from .manager.backup import SaveBackupManager
from .manager.guard import FreezeGuard
from .manager.installed import InstalledManager
from .manager.launcher import GameLauncher
from .manager.mods import ModManager
from .manager.settings import SettingsManager
from .manager.storage import MoveJobs, StorageManager
from .manager.tuning import TuningManager
from .manager.uninstaller import Uninstaller
from .manager.updates import UpdateManager
from .system import access, steam_session
from .system.fsutil import GameBusy, is_valid_package
from .system.protocol import PendingLinks, ProtocolHandler
from .system.steamos import (
    ensure_host_podman_fixes,
    get_system_summary,
    install_lepton_request,
)

WEB_DIR = os.path.join(os.path.dirname(__file__), "web")
MAX_BODY_BYTES = 4 * 1024 * 1024
SEND_BYTES = 64 * 1024
REQUEST_TIMEOUT = 30  # seconds in which nothing arrives, or a piece of SEND_BYTES does not get out: the client has gone
UPLOAD_TIMEOUT = 300  # the same for an upload from a paired device: a phone's Wi-Fi may pause for a while
MAX_CONNECTIONS = 128  # open at once from all other devices together, and from one of them; the headset has no limit
MAX_CONNECTIONS_PER_DEVICE = 32
LIVE_RECHECK = 5  # seconds after which Live View looks again whether its viewer is still paired

# POSTs that act on one game and need its package, besides everything under /api/installed/ (see require_package).
ONE_GAME_ROUTES = frozenset({
    "/api/updates/game", "/api/storage/move", "/api/porting/port", "/api/sessions/seen", "/api/sessions/save",
    "/api/reports/github/prepare",
})

# What a POST may only give as text. A number would be taken for one of this program's open files and closed after use:
# the next connection then gets its place, and with it what the program writes there.
TEXT_FIELDS = ("source_path", "apk_path", "obb_path", "device_id", "target_device_id", "task_id", "url", "title", "preset",
               "mod_name", "mod_id", "target_subpath")

_mirror_lock = threading.Lock()
_mirror_instance: Optional[VrpMirror] = None
_local_names: Optional[frozenset] = None


def _host_name(value: str) -> str:
    """'frame.local:5050' -> 'frame.local', '[::1]:5050' -> '::1'."""
    value = (value or "").strip().lower()
    if value.startswith("["):
        return value[1:value.find("]")] if "]" in value else ""
    return value.rsplit(":", 1)[0] if value.count(":") == 1 else value


def is_trusted_host(host_header: str) -> bool:
    """True for an IP address or one of this machine's own names.

    A web page elsewhere can point a hostname it controls at this server (DNS rebinding) and would
    then be same-origin with the dashboard; such a request carries that foreign name as its Host."""
    global _local_names
    host = _host_name(host_header)
    if not host:
        return False
    try:
        address = ipaddress.ip_address(host)
        # 0.0.0.0 leads here too, but it is nobody's address: browsers do not say about it where a request comes from.
        if not (getattr(address, "ipv4_mapped", None) or address).is_unspecified:
            return True
    except ValueError:
        pass
    if _local_names is None:
        node = socket.gethostname().lower()
        _local_names = frozenset({"localhost", node, f"{node}.local", socket.getfqdn().lower()})
    if host in _local_names or host == access.local_name():
        return True
    # Names the owner added with `frameload allow-host`. That command writes the file itself when it cannot reach this
    # server, so the file is read again here (only for names that are not this machine's own).
    cfg = Config.get()
    cfg.load()
    return host in {str(h).lower() for h in cfg["server"].get("allowed_hosts", [])}


class FrameLoadApiHandler(SimpleHTTPRequestHandler):
    # Chromium checks its copy of the page (ETag) only when that came with HTTP/1.1. Every answer still ends its
    # connection (end_headers).
    protocol_version = "HTTP/1.1"
    timeout = REQUEST_TIMEOUT
    answered = False  # whether the headers of this request's answer are out

    def __init__(self, *args, **kwargs):
        self.app_sources = AppSources.get()
        self.downloader = Downloader.get()
        super().__init__(*args, directory=WEB_DIR, **kwargs)

    @property
    def fdroid(self) -> RepoCatalog:
        """F-Droid's catalog, the default app source."""
        return self.app_sources.source("fdroid")  # type: ignore[return-value]

    def app_source_param(self, value: Any) -> str:
        """A source id from a request: 'all', a configured source, or '' when it is neither."""
        value = str(value or "fdroid")
        return value if value == "all" or self.app_sources.find(value) else ""

    @property
    def mirror(self) -> VrpMirror:
        global _mirror_instance
        with _mirror_lock:
            if _mirror_instance is None:
                _mirror_instance = VrpMirror()
            return _mirror_instance

    def request_allowed(self) -> bool:
        """The dashboard is unauthenticated, so only its own pages may call the API: any other site
        open in a browser on the headset or the LAN could otherwise install or uninstall things."""
        host = self.headers.get("Host", "")
        if not is_trusted_host(host):
            return False
        origin = self.headers.get("Origin")
        if origin is not None:
            if urllib.parse.urlparse(origin).netloc.lower() != host.strip().lower():
                return False
        # What a browser says about where a request comes from; other programs and older browsers do not send it.
        return self.headers.get("Sec-Fetch-Site", "same-origin") in ("same-origin", "none")

    def client_is_local(self) -> bool:
        return access.is_loopback(self.client_address[0])

    def session_token(self) -> str:
        for part in self.headers.get("Cookie", "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == access.COOKIE_NAME:
                return value
        return ""

    def authorized(self) -> bool:
        """The headset itself, or a device that was paired with a code shown on the headset."""
        return self.client_is_local() or access.is_valid(self.session_token(), self.client_address[0])

    def do_HEAD(self) -> None:
        self.answer(self.handle_head)

    def do_GET(self) -> None:
        self.answer(self.handle_get)

    def do_POST(self) -> None:
        self.answer(self.handle_post)

    def answer(self, route: Callable[[], None]) -> None:
        """Carries out a request. Whatever goes wrong in its route, the client gets an answer."""
        self.answered = False
        try:
            route()
        except SettingsNotSaved as e:  # from any route that changes a setting
            self.send_json({"success": False, "error": str(e)}, status=HTTPStatus.INSUFFICIENT_STORAGE)
        except Exception as e:
            if self.answered and isinstance(e, (ConnectionError, TimeoutError)):
                return  # the client has gone
            traceback.print_exc()
            if not self.answered:
                self._headers_buffer = []  # of an answer the route had begun
                self.send_json({"success": False, "error": "Something went wrong inside FrameLoad, so this was not "
                                                           "finished. System > FrameLoad Log says what."},
                               status=HTTPStatus.INTERNAL_SERVER_ERROR)

    def handle_expect_100(self) -> bool:
        self.wfile.write(b"HTTP/1.1 100 Continue\r\n\r\n")  # without end_headers: this is not the answer yet
        return True

    def end_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        # The dashboard is never shown inside another page.
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")  # nor are its pictures
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
        self.send_header("Connection", "close")
        self.answered = True
        super().end_headers()

    def handle_head(self) -> None:
        """The headers of a page or a file. The API has none to give: many of its GETs do some work."""
        if not urllib.parse.urlparse(self.path).path.startswith("/api/"):
            self.handle_get()
            return
        self.send_response(HTTPStatus.METHOD_NOT_ALLOWED)
        self.send_header("Allow", "GET, POST")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_OPTIONS(self) -> None:
        # No CORS headers: cross-origin preflights fail, same-origin requests never send one.
        self.send_response(HTTPStatus.NO_CONTENT)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def handle_get(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        params = urllib.parse.parse_qs(parsed.query)

        if path.startswith("/api/"):
            if not self.request_allowed():
                self.send_json({"error": "Request refused: open the dashboard by its IP address or hostname."},
                               status=HTTPStatus.FORBIDDEN)
                return
            if not self.authorized():
                self.send_json({"error": "pairing_required"}, status=HTTPStatus.UNAUTHORIZED)
                return
            for key in ("package", "pkg"):
                if key in params and not is_valid_package(params[key][0]):
                    self.send_json({"error": "Invalid package name"}, status=HTTPStatus.BAD_REQUEST)
                    return
        elif path in ("/", "/index.html", "/live") and not self.authorized():
            with open(os.path.join(WEB_DIR, "templates", "pair.html"), "r", encoding="utf-8") as f:
                self.send_page(self.in_language(f.read()))
            return

        # Route API calls
        if path == "/api/system":
            summary = get_system_summary()
            summary["guard_event"] = FreezeGuard.events[-1] if FreezeGuard.events else None
            summary["keep_awake"] = power.KeepAwake.status()
            # Games whose last session ended abnormally: the dashboard opens "What happened" for them.
            summary["session_dialog"] = FreezeGuard.settings()["report_crashes"]
            summary["session_alerts"] = sessions.pending() if summary["session_dialog"] else []
            self.send_json(summary)
        elif path == "/api/system/perf":
            self.send_json(perf.snapshot())
        elif path == "/api/system/screenshot":
            # What the headset shows (SteamVR's headset view): ?take=1 takes a new one (&width=960), else the newest.
            from .system import screenshot
            try:
                if params.get("take", [""])[0] in ("1", "true"):
                    shot = screenshot.take(int(params.get("width", ["1920"])[0] or 1920))["path"]
                else:
                    shot = screenshot.latest()
            except (OSError, ValueError) as e:
                self.send_json({"error": str(e)}, status=HTTPStatus.SERVICE_UNAVAILABLE)
                return
            if not shot:
                self.send_json({"error": "No screenshot yet: add ?take=1"}, status=HTTPStatus.NOT_FOUND)
                return
            if params.get("info", [""])[0] in ("1", "true"):
                # For a reader that cannot look at the picture: a black one usually means the headset sleeps.
                from .manager.guard import hmd_state
                state = hmd_state() or ""
                from .manager.sessions import redact
                source = screenshot.producer()
                source["log"] = [redact(line) for line in source["log"]]
                self.send_json({"name": os.path.basename(shot), "size": os.path.getsize(shot),
                                "time": os.path.getmtime(shot), "headset_state": state,
                                "asleep": "standby" in state.lower(), "url": "/api/system/screenshot",
                                "producer": source})
                return
            self.serve_file(shot, "image/jpeg" if shot.endswith(".jpg") else "image/png")
        elif path == "/api/live/status":
            from .system.livestream import LiveStream
            self.send_json(LiveStream.status())
        elif path == "/api/live/stream":
            self.stream_live(params.get("quality", [""])[0], params.get("switch", [""])[0] == "1")
            return
        elif path == "/api/system/log":
            # System > FrameLoad Log: the server's own output and why it last stopped (redacted like a report).
            from .system import applog
            self.send_json(applog.read())
        elif path == "/api/power":
            info = power.KeepAwake.status()
            info["while_busy"] = keep_awake_while_busy()
            self.send_json(info)
        elif path == "/api/guard":
            self.send_json(FreezeGuard.status())
        elif path == "/api/catalog":
            q = params.get("q", [""])[0]
            sort_by = params.get("sort_by", ["date"])[0]
            sort_order = params.get("sort_order", ["desc"])[0]
            try:
                page = max(1, int(params.get("page", ["1"])[0]))
            except (ValueError, TypeError):
                page = 1
            try:
                per_page = max(1, min(100, int(params.get("per_page", ["36"])[0])))
            except (ValueError, TypeError):
                per_page = 36
            kind = params.get("kind", ["vr"])[0]

            if kind == "flat":
                source = self.app_source_param(params.get("source", ["fdroid"])[0])
                if not source:
                    self.send_json({"error": "Unknown app source"}, status=HTTPStatus.BAD_REQUEST)
                    return
                res = self.app_sources.search(
                    source=source,
                    query=q,
                    sort_by=sort_by,
                    sort_order=sort_order,
                    page=page,
                    per_page=per_page,
                    category=params.get("category", [""])[0],
                )
                res["source"] = source
            else:
                res = self.mirror.search(
                    query=q, 
                    sort_by=sort_by, 
                    sort_order=sort_order, 
                    page=page, 
                    per_page=per_page
                )
                res["mirror_enabled"] = mirror_enabled()
            self.send_json(res)
        elif path == "/api/catalog/categories":
            source = self.app_source_param(params.get("source", ["fdroid"])[0])
            if not source:
                self.send_json({"error": "Unknown app source"}, status=HTTPStatus.BAD_REQUEST)
                return
            self.send_json(self.app_sources.categories(source))
        elif path == "/api/app-sources":
            # Anyone paired may look; only the headset itself changes them (POST /api/app-sources/...).
            self.send_json({"sources": self.app_sources.summaries(), "local": self.client_is_local(),
                            "syncing": self.app_sources.syncing()})
        elif path.startswith("/api/catalog/notes/"):
            identifier = urllib.parse.unquote(path.replace("/api/catalog/notes/", "")).strip()
            identifier = os.path.basename(identifier)
            notes = self.mirror.get_game_notes(identifier)
            self.send_json({"id": identifier, "notes": notes})
        elif path.startswith("/api/catalog/game/"):
            identifier = path.replace("/api/catalog/game/", "").strip()
            identifier = os.path.basename(identifier)
            app = self.app_sources.get_game(identifier)
            if app:
                self.send_json({"success": True, "game": self.app_sources.describe(app)})
                return
            game = self.mirror.get_game(identifier) or self.mirror.games_by_pkg.get(identifier)
            if game:
                g_dict = game.to_dict()
                g_dict["notes"] = self.mirror.get_game_notes(identifier)
                self.send_json({"success": True, "game": g_dict})
            else:
                self.send_json({"error": "Game not found"}, status=HTTPStatus.NOT_FOUND)
        elif path.startswith("/api/thumbnail/"):
            raw_pkg = path.replace("/api/thumbnail/", "").strip()
            if "?" in raw_pkg:
                raw_pkg = raw_pkg.split("?")[0]
            pkg = os.path.basename(raw_pkg)

            # 1. Exact match in local cache
            thumb_path = os.path.join(DATA_DIR, ".meta/thumbnails", f"{pkg}.jpg")
            if os.path.isfile(thumb_path):
                self.serve_file(thumb_path, "image/jpeg")
                return

            # 2. Case-insensitive match in .meta/thumbnails
            meta_thumb_dir = os.path.join(DATA_DIR, ".meta/thumbnails")
            found_thumb = None
            if os.path.isdir(meta_thumb_dir):
                target_lower = f"{pkg.lower()}.jpg"
                try:
                    for entry in os.listdir(meta_thumb_dir):
                        if entry.lower() == target_lower:
                            found_thumb = os.path.join(meta_thumb_dir, entry)
                            break
                except OSError:
                    pass

            if found_thumb and os.path.isfile(found_thumb):
                self.serve_file(found_thumb, "image/jpeg")
                return

            # 3. Try online cover fetching & cache to disk (misses are remembered for a week)
            from .installer.artwork import ArtworkManager
            fetched = ArtworkManager._fetch_cover_art(pkg, pkg, meta_thumb_dir) if is_valid_package(pkg) else None
            if fetched and os.path.isfile(fetched):
                cached = os.path.join(meta_thumb_dir, f"{pkg}.jpg")
                os.replace(fetched, cached)  # found by step 1 next time
                self.serve_file(cached, "image/jpeg")
                return

            # 4. Fallback vector SVG placeholder
            game = self.app_sources.loaded_entry(pkg) or self.mirror.games_by_pkg.get(pkg)
            title = game.name if game else pkg
            safe_title = html.escape((title[:24] + "...") if len(title) > 24 else title)
            svg_content = f"""<svg xmlns="http://www.w3.org/2000/svg" width="600" height="900" viewBox="0 0 600 900">
  <defs>
    <linearGradient id="bg" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#0f1424" />
      <stop offset="50%" stop-color="#171e38" />
      <stop offset="100%" stop-color="#0b0f1a" />
    </linearGradient>
    <linearGradient id="accent" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="#00f2fe" />
      <stop offset="100%" stop-color="#4facfe" />
    </linearGradient>
  </defs>
  <rect width="600" height="900" fill="url(#bg)" rx="16"/>
  <rect x="20" y="20" width="560" height="860" fill="none" stroke="rgba(255,255,255,0.08)" stroke-width="2" rx="12"/>
  <circle cx="300" cy="380" r="80" fill="rgba(0, 242, 254, 0.08)" stroke="url(#accent)" stroke-width="4"/>
  <path d="M260,380 L340,380 M300,340 L300,420" stroke="url(#accent)" stroke-width="6" stroke-linecap="round"/>
  <text x="300" y="540" font-family="-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif" font-size="34" font-weight="bold" fill="#ffffff" text-anchor="middle">{safe_title}</text>
  <text x="300" y="585" font-family="-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif" font-size="18" fill="#00f2fe" text-anchor="middle" letter-spacing="3">STEAM FRAME VR</text>
  <rect x="220" y="820" width="160" height="32" rx="16" fill="rgba(255,255,255,0.05)"/>
  <text x="300" y="842" font-family="-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif" font-size="14" fill="rgba(255,255,255,0.6)" text-anchor="middle">FrameLoad</text>
</svg>"""
            # Not kept by the browser: the cover may arrive with the next sync.
            self.send_body(svg_content.encode("utf-8"), "image/svg+xml", cache="no-cache")
        elif path == "/api/downloads":
            self.send_json({"tasks": self.downloader.get_all_tasks(), "pending_links": PendingLinks.all(),
                            "porting_job": porting.PortingJobs.active_id()})
        elif path == "/api/steam/status":
            self.send_json(steam_session.status())
        elif path == "/api/access/code":
            # Asked while the headset shows a code: whether it still works. Never the code itself.
            if not self.client_is_local():
                self.send_json({"error": "This can only be done on the headset."}, status=HTTPStatus.FORBIDDEN)
                return
            self.send_json(access.code_state())
        elif path == "/api/access/devices":
            port, name = self.server.server_address[1], access.easy_name()
            self.send_json({"devices": access.devices(), "local": self.client_is_local(), "port": port,
                            "name_url": f"http://{name}:{port}" if name else "",
                            "addresses": [dict(a, url=f"http://{a['ip']}:{port}") for a in access.lan_addresses()]})
        elif path == "/api/files":
            try:
                self.send_json(file_manager.browse(params.get("path", [""])[0]))
            except PermissionError as e:
                self.send_json({"error": str(e)}, status=HTTPStatus.FORBIDDEN)
        elif path == "/api/compat":
            # The compatibility list's switches (System > Compatibility List).
            self.send_json(compat_reports.settings())
        elif path == "/api/reports/github":
            # Send to GitHub: the repository and whether a token is set; never the token itself.
            self.send_json(github_reports.settings())
        elif path == "/api/catalog/updates":
            self.send_json({"updates": self.app_sources.available_updates()})
        elif path.startswith("/api/sessions/"):
            # "What happened": a game's last session (?source=live: its current launch log) and the report.
            rest = urllib.parse.unquote(path[len("/api/sessions/"):].strip())
            download = rest.endswith("/report.txt")
            pkg = rest[:-len("/report.txt")] if download else rest
            source = "live" if params.get("source", [""])[0] == "live" else "session"
            if not is_valid_package(pkg):
                self.send_json({"error": "Invalid package name"}, status=HTTPStatus.BAD_REQUEST)
                return
            if not InstalledManager.get_game(pkg):
                self.send_json({"error": f"Game {pkg} is not installed."}, status=HTTPStatus.NOT_FOUND)
                return
            if download:
                self.send_text(sessions.report_text(pkg, full=True, source=source), sessions.report_name(pkg))
                return
            try:
                info = sessions.detail(pkg, source)
            except (FileNotFoundError, OSError) as e:
                self.send_json({"error": str(e)}, status=HTTPStatus.NOT_FOUND)
                return
            info["client_local"] = self.client_is_local()
            self.send_json(info)
        elif path.startswith("/api/installed/log/"):
            pkg = urllib.parse.unquote(path.replace("/api/installed/log/", "").strip())
            if not is_valid_package(pkg):
                self.send_json({"error": "Invalid package name"}, status=HTTPStatus.BAD_REQUEST)
                return
            try:
                self.send_json(launchlog.read_log(pkg))
            except (FileNotFoundError, OSError) as e:
                self.send_json({"error": str(e)}, status=HTTPStatus.NOT_FOUND)
        elif path == "/api/installed":
            try:
                installed = compat_reports.annotate(InstalledManager.list_installed())
                self.send_json({"games": installed})
            except Exception as e:
                print(f"[FrameLoad] Error listing installed games: {e}")
                self.send_json({"games": [], "error": str(e)})
        elif path == "/api/first-steps":
            self.send_json(first_steps.look())
        elif path.startswith("/api/installed/artwork/"):
            raw_pkg = path.replace("/api/installed/artwork/", "").strip()
            if "?" in raw_pkg:
                raw_pkg = raw_pkg.split("?")[0]
            pkg = os.path.basename(raw_pkg)
            dep = InstalledManager.get_game(pkg)
            anchor = dep.get("anchor", os.path.join(ANCHOR_DIR, pkg)) if dep else os.path.join(ANCHOR_DIR, pkg)
            art_dir = os.path.join(anchor, "artwork")
            wanted = params.get("slot", [""])[0]
            if wanted:  # one picture, for the dashboard's artwork drawing
                if wanted not in ("apk_icon", "poster", "icon", "banner", "hero", "logo") or not is_valid_package(pkg):
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return
                from .installer.artwork import slot_file
                f = slot_file(art_dir, wanted)
                kind = ""
                if f:
                    with open(f, "rb") as probe:
                        kind = image_extension(probe.read(16))
                if not kind:
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return
                self.serve_file(f, {".png": "image/png", ".jpg": "image/jpeg", ".webp": "image/webp"}[kind])
                return
            # 2D apps are recognised by their icon, games by their cover.
            order = ("icon", "poster") if dep and dep.get("kind") == "flat" else ("poster", "icon")
            for name in [f"{slot}{ext}" for slot in order for ext in (".png", ".jpg", ".webp")] + ["poster.svg"]:
                f = os.path.join(art_dir, name)
                if os.path.isfile(f):
                    mime, _ = mimetypes.guess_type(f)
                    if not name.endswith(".svg"):
                        # Older versions saved SVG placeholders as poster.png; a browser cannot show
                        # those as PNG, so the type comes from the file's content and fakes are skipped.
                        try:
                            with open(f, "rb") as probe:
                                real = image_extension(probe.read(16))
                        except OSError:
                            real = ""
                        if not real:
                            continue
                        mime = {".png": "image/png", ".jpg": "image/jpeg", ".webp": "image/webp"}[real]
                    self.serve_file(f, mime or "image/png")
                    return
            # Fallback to thumbnail
            thumb_path = os.path.join(DATA_DIR, ".meta/thumbnails", f"{pkg}.jpg")
            if os.path.isfile(thumb_path):
                self.serve_file(thumb_path, "image/jpeg")
                return
            self.send_error(HTTPStatus.NOT_FOUND)
        elif path == "/api/installed/backups":
            pkg = params.get("package", params.get("pkg", [""]))[0]
            found = SaveBackupManager.list_backups(pkg)
            self.send_json({"backups": found, "total_bytes": sum(b["size_bytes"] for b in found),
                            "skipped": SaveBackupManager.skipped()})
        elif path == "/api/installed/mods":
            pkg = params.get("package", params.get("pkg", [""]))[0]
            if not pkg:
                self.send_json({"error": "Missing package parameter"}, status=HTTPStatus.BAD_REQUEST)
            else:
                self.send_json({"mods": ModManager.list_mods(pkg)})
        elif path == "/api/tuning/presets":
            self.send_json({
                "presets": TuningManager.get_presets(),
                "schema": TuningManager.get_schema(),
            })
        elif path == "/api/tuning/global":
            from .manager import quality
            self.send_json({**TuningManager.get_global_tuning(), "auto_quality": quality.enabled()})
        elif path.startswith("/api/installed/tuning/"):
            pkg = urllib.parse.unquote(path.replace("/api/installed/tuning/", "").strip())
            if not is_valid_package(pkg):
                self.send_json({"error": "Invalid package name"}, status=HTTPStatus.BAD_REQUEST)
                return
            try:
                self.send_json(TuningManager.get_game_tuning(pkg))
            except Exception as e:
                self.send_json({"error": str(e)}, status=HTTPStatus.NOT_FOUND)
        elif path == "/api/tuning/hand-tracking":
            try:
                games = InstalledManager.list_installed()
            except Exception:
                games = []
            self.send_json(hand_tracking.status_report(games, TuningManager.get_global_tuning()["hand_input"]))
        elif path == "/api/system/doctor":
            from .system.doctor import run_checks
            self.send_json(run_checks())
        elif path == "/api/porting/status":
            info = porting.status()
            info["job"] = porting.PortingJobs.active()
            info["auto"] = porting.is_auto()
            info["auto_setup"] = porting.auto_setup_enabled()
            info["setup_error"] = porting.PortingJobs.last_error("setup")
            info["pending"] = porting.pending_games()
            info["ignored_command"] = ignored_frameport_command()
            self.send_json(info)
        elif path.startswith("/api/porting/jobs/"):
            job = porting.PortingJobs.get(os.path.basename(path))
            if job:
                self.send_json(job)
            else:
                self.send_json({"error": "Job not found"}, status=HTTPStatus.NOT_FOUND)
        elif path == "/api/mirrors":
            config = Config.get()
            custom_mirrors = config["mirrors"].get("custom_mirrors", [])
            active_mirror = custom_mirrors[0] if custom_mirrors else {}
            self.send_json({
                "enabled": mirror_enabled(),
                "active_base_url": self.mirror.base_url,
                "active_catalog_url": config["mirrors"].get("catalog_url", ""),
                "catalog_game_count": len(self.mirror.games),
                "has_custom_mirror": bool(custom_mirrors),
                "custom_mirror": active_mirror,
                "vrp_config_urls": config["mirrors"].get("vrp_config_urls", []),
                "known_sources": [
                    {
                        "id": "vrsrc",
                        "name": "vrSrc (Community Mirror)",
                        "description": "Active community VR game mirror. Get your public config JSON from t.me/the_vrSrc",
                        "config_source": "https://t.me/the_vrSrc",
                        "website": "https://vrsrc.fyi/",
                        "type": "vrp_compatible",
                        "status": "active",
                        "note": "Paste your vrp-public.json from the Telegram channel. The config contains baseUri and password (base64)."
                    },
                    {
                        "id": "custom",
                        "name": "Custom Self-Hosted Mirror",
                        "description": "Configure your own VRP-compatible mirror with a custom baseUri and password.",
                        "config_source": None,
                        "website": None,
                        "type": "custom",
                        "status": "manual",
                        "note": "Advanced: host your own rclone/WebDAV VRP-compatible game archive."
                    }
                ]
            })
        elif path == "/api/config":
            # The version this server runs, which install.sh compares with the installed one. Not a setting.
            self.send_json({**Config.get().raw, "version": __version__})
        elif path == "/api/storage":
            device_id = params.get("device", [None])[0]
            self.send_json(StorageManager.get_storage_overview(device_id))
        elif path == "/api/storage/moves":
            self.send_json({"moves": MoveJobs.all()})
        elif path == "/api/storage/devices":
            self.send_json({"devices": StorageManager.get_devices()})
        elif path == "/api/storage/move-targets":
            try:
                self.send_json(StorageManager.move_targets(params.get("package", [""])[0]))
            except FileNotFoundError as e:
                self.send_json({"error": str(e)}, status=HTTPStatus.NOT_FOUND)
        elif path == "/api/updates":
            try:
                app_status = UpdateManager.check_app_update(force=params.get("force", [""])[0] == "1")
            except Exception as e:
                app_status = {"has_update": False, "error": str(e)}
            try:
                game_status = UpdateManager.check_game_updates(self.mirror)
            except Exception as e:
                game_status = {"updates_count": 0, "games": [], "error": str(e)}
            self.send_json({
                "app": app_status,
                "games": game_status
            })
        elif path == "/api/system/keyboard":
            cfg = Config.get()
            kb_cfg = cfg.get("keyboard", {})
            from .system.steamos import is_steam_running, is_steamos
            self.send_json({
                "supported": is_steam_running() or is_steamos(),
                "is_steam_running": is_steam_running(),
                "is_steamos": is_steamos(),
                "auto_trigger": kb_cfg.get("auto_trigger", True),
                "mode": kb_cfg.get("mode", "auto"),
            })
        elif path == "/" or path == "/index.html":
            self.serve_index()
        elif path == "/live":
            # Live view: what the headset shows, with its sound, for a paired device (system/livestream.py)
            self.serve_index("live.html")
        elif path.startswith("/static/"):
            rel = path.replace("/static/", "")
            clean_rel = os.path.normpath(rel).lstrip("/")
            static_dir = os.path.abspath(os.path.join(WEB_DIR, "static"))
            static_file = os.path.abspath(os.path.join(static_dir, clean_rel))
            if not static_file.startswith(static_dir + os.sep) or not os.path.isfile(static_file):
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            mime, _ = mimetypes.guess_type(static_file)
            self.serve_file(static_file, mime or "application/octet-stream")
        else:
            self.send_error(HTTPStatus.NOT_FOUND)

    def require_package(self, path: str, body: Dict[str, Any]) -> bool:
        """A request that acts on one game has to name it. Without a package nothing is done and the answer is 400."""
        if path.startswith("/api/installed/artwork/"):
            package = path.rsplit("/", 1)[-1]
        elif path in ONE_GAME_ROUTES or (path.startswith("/api/installed/") and path != "/api/installed/stop-all"):
            package = body.get("package")
        else:
            return True
        if is_valid_package(package):
            return True
        self.send_json({"error": "Missing or invalid package name"}, status=HTTPStatus.BAD_REQUEST)
        return False

    def handle_post(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if not self.request_allowed():
            self.discard_body()
            self.send_json({"error": "Request refused: it did not come from the FrameLoad dashboard."},
                           status=HTTPStatus.FORBIDDEN)
            return
        if path == "/api/upload":
            self.handle_upload(urllib.parse.parse_qs(parsed.query))
            return
        if path != "/api/pair" and not self.authorized():
            self.discard_body()
            self.send_json({"error": "pairing_required"}, status=HTTPStatus.UNAUTHORIZED)
            return
        body = self.read_json_body(1024 if path == "/api/pair" else MAX_BODY_BYTES)
        if body is None:
            return
        if path == "/api/pair":
            try:
                token = access.redeem(str(body.get("code", "")), str(body.get("label", "")), self.client_address[0])
            except OSError:
                self.send_json({"error": "The headset could not save this. Free some space on its drive, then try again."},
                               status=HTTPStatus.INSUFFICIENT_STORAGE)
                return
            if not token:
                time.sleep(0.6)  # slows guessing; after a few wrong tries this device has to wait for the next code anyway
                self.send_json({"error": "That code is wrong or has expired. Get a new one on the headset."},
                               status=HTTPStatus.FORBIDDEN)
                return
            self.send_json({"success": True}, headers=session_cookie(token))
            return
        if "package" in body and not is_valid_package(body["package"]):
            self.send_json({"error": "Invalid package name"}, status=HTTPStatus.BAD_REQUEST)
            return
        if body.get("packages") is not None:
            if not isinstance(body["packages"], list) or not all(is_valid_package(p) for p in body["packages"]):
                self.send_json({"error": "Invalid package list"}, status=HTTPStatus.BAD_REQUEST)
                return
        elif path in ("/api/storage/batch-uninstall", "/api/storage/batch-move"):
            self.send_json({"error": "Missing package list"}, status=HTTPStatus.BAD_REQUEST)
            return
        if not self.require_package(path, body):
            return
        wrong = [key for key in TEXT_FIELDS if not isinstance(body.get(key), (str, type(None)))]
        if wrong:
            self.send_json({"error": f"{wrong[0]} has to be text"}, status=HTTPStatus.BAD_REQUEST)
            return

        if path in ("/api/access/code", "/api/access/revoke", "/api/access/hosts"):
            # Only someone at the headset can let another device in or remove one, or trust another host name.
            if not self.client_is_local():
                self.send_json({"error": "This can only be done on the headset."}, status=HTTPStatus.FORBIDDEN)
            elif path == "/api/access/hosts":  # `frameload allow-host`
                name = body.get("name")
                try:
                    hosts = access.allow_host(name if isinstance(name, str) else "", body.get("remove") is True)
                    self.send_json({"success": True, "hosts": hosts})
                except ValueError as e:
                    self.send_json({"success": False, "error": str(e)}, status=HTTPStatus.BAD_REQUEST)
            elif path == "/api/access/code":
                self.send_json(access.new_code())
            elif body.get("id") and isinstance(body["id"], str):
                self.send_json({"success": True, "removed": access.revoke(body["id"])})
            elif body.get("all") is True:  # every device: only when it is asked for by name
                self.send_json({"success": True, "removed": access.revoke()})
            else:
                self.send_json({"error": "Missing device id"}, status=HTTPStatus.BAD_REQUEST)
        elif path == "/api/steam/restart":
            self.send_json(steam_session.restart_steam())
        elif path == "/api/links/confirm":
            try:
                self.send_json(ProtocolHandler.confirm(str(body.get("id", ""))))
            except KeyError as e:
                self.send_json({"error": str(e.args[0])}, status=HTTPStatus.NOT_FOUND)
            except Exception as e:
                self.send_json({"error": str(e)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
        elif path == "/api/links/dismiss":
            try:
                PendingLinks.take(str(body.get("id", "")))
            except KeyError:
                pass
            self.send_json({"success": True})
        elif path.startswith("/api/app-sources/"):
            self.handle_app_sources(path, body)
        elif path == "/api/catalog/update-all":
            queued = []
            for update in self.app_sources.available_updates():
                app = self.app_sources.get_game(update["id"])
                if app:
                    try:
                        queued.append(self.downloader.add_to_queue(app).id)
                    except DownloadConflict:
                        pass  # already on its way
            self.send_json({"success": True, "queued": len(queued)})
        elif path == "/api/catalog/sync":
            kind = body.get("kind", "")
            if kind == "flat":
                source = self.app_source_param(body.get("source"))
                if not source:
                    self.send_json({"error": "Unknown app source"}, status=HTTPStatus.BAD_REQUEST)
                    return
                self.send_json(self.app_sources.sync(source))
                return
            if kind and not mirror_enabled():
                self.send_json({"success": False, "message": MIRROR_OFF, "total_games": 0})
                return
            success = self.mirror.sync_catalog()
            if not kind:
                apps = self.fdroid.sync()
                success = success or (not mirror_enabled() and bool(apps))  # the mirror being off is no failure
            answer = {"success": success, "total_games": len(self.mirror.games) + len(self.fdroid.games)}
            if not success and not mirror_enabled():  # turned off while the sync was running
                answer["message"] = MIRROR_OFF
            self.send_json(answer)
        elif path == "/api/mirrors/enabled":
            # The VR game mirror is off until the player turns it on (System > Mirror Manager). Like an app source, only
            # someone at the headset can add it; anyone may turn it off.
            if not isinstance(body.get("enabled"), bool):
                self.send_json({"error": "enabled must be true or false"}, status=HTTPStatus.BAD_REQUEST)
                return
            if body["enabled"] and not self.client_is_local():
                self.send_json({"error": "The VR game mirror can only be turned on at the headset itself."},
                               status=HTTPStatus.FORBIDDEN)
                return
            warning = self.mirror.set_enabled(body["enabled"])
            canceled = 0 if body["enabled"] else self.downloader.cancel_mirror_tasks()
            self.send_json({"success": True, "enabled": mirror_enabled(), "canceled_downloads": canceled,
                            "saved": not warning, "message": warning})
        elif path == "/api/mirrors/apply":
            # Accept a vrp-public.json dict with baseUri + password, at the headset only: this turns the mirror on
            if not self.client_is_local():
                self.send_json({"error": "A mirror config can only be applied at the headset itself."},
                               status=HTTPStatus.FORBIDDEN)
                return
            config_json = body.get("config", body)  # supports {config:{...}} or direct
            if isinstance(config_json, str):
                try:
                    config_json = json.loads(config_json)
                except Exception:
                    config_json = {}
            result = self.mirror.apply_mirror_config(config_json)
            self.send_json(result)
        elif path == "/api/mirrors/test":
            result = self.mirror.test_mirror_connection()
            self.send_json(result)
        elif path == "/api/mirrors/clear":
            warning = self.mirror.clear_mirror_config()
            canceled = self.downloader.cancel_mirror_tasks()
            message = (f"Your mirror config was removed and the VR game mirror is off. {warning}" if warning else
                       "Your mirror config was removed and the VR game mirror is off.")
            self.send_json({"success": True, "canceled_downloads": canceled, "saved": not warning, "message": message})
        elif path == "/api/mirrors/install-rclone":
            messages = []
            ok = self.mirror.install_rclone(lambda m: messages.append(m))
            self.send_json({"success": ok, "messages": messages})
        elif path == "/api/downloads/queue":
            game_id = str(body.get("game_id", ""))
            device_id = body.get("device_id")
            game = self.app_sources.get_game(game_id) or self.mirror.get_game(game_id)
            if not game:
                self.send_json({"error": "Game not found in catalog"}, status=HTTPStatus.NOT_FOUND)
                return
            if game.source and game.kind == "flat":
                # An APK signed by another key cannot replace the installed app (Android would refuse it).
                refusal = switch_refusal(game, InstalledManager.get_game(game.package_name))
                if refusal:
                    self.send_json({"error": refusal, "code": "different_signer"}, status=HTTPStatus.CONFLICT)
                    return
            try:
                task = self.downloader.add_to_queue(game, device_id=device_id)
                self.send_json({"success": True, "task": task.to_dict()})
            except DownloadConflict as e:
                self.send_json({"error": str(e), "code": "already_downloading"}, status=HTTPStatus.CONFLICT)
            except placing.InstalledElsewhere as e:
                self.send_json({"error": str(e), "code": "installed_elsewhere", "device_id": e.device_id},
                               status=HTTPStatus.CONFLICT)
            except Exception as e:
                import traceback
                traceback.print_exc()
                self.send_json({"error": f"Failed to queue download: {str(e)}"}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
        elif path == "/api/downloads/cancel":
            task_id = body.get("task_id", "")
            success = self.downloader.cancel_task(task_id)
            self.send_json({"success": success})
        elif path == "/api/downloads/pause":
            task_id = body.get("task_id", "")
            success = self.downloader.pause_task(task_id)
            self.send_json({"success": success})
        elif path == "/api/downloads/resume":
            task_id = body.get("task_id", "")
            success = self.downloader.resume_task(task_id)
            self.send_json({"success": success})
        elif path == "/api/downloads/clear":
            count = self.downloader.clear_completed()
            self.send_json({"success": True, "cleared": count})
        elif path == "/api/downloads/remove":
            task_id = body.get("task_id", "")
            success = self.downloader.remove_task(task_id)
            self.send_json({"success": success})
        elif path == "/api/installed/launch":
            pkg = body.get("package", "")
            try:
                # Refuses apps that cannot run, and ports a game built for Meta's runtime before it starts.
                self.send_json(GameLauncher.play(pkg))
            except Exception as e:
                self.send_json({"error": str(e)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
        elif path == "/api/installed/stop-all":
            self.send_json(GameLauncher.stop_all())
        elif path == "/api/installed/stop":
            pkg = body.get("package", "")
            res = GameLauncher.stop(pkg)
            self.send_json(res)
        elif path == "/api/installed/show-game":
            # Closes SteamVR's dashboard (FrameLoad's window lives in it) so the running game is in front.
            self.send_json(GameLauncher.show(body.get("package", "")))
        elif path == "/api/live/stop":
            from .system.livestream import LiveStream
            LiveStream.stop()
            self.send_json({"success": True})
        elif path == "/api/window/close":
            # What Show offers when Steam's menu stays: FrameLoad's window goes, games keep running.
            self.send_json(GameLauncher.close_window())
        elif path == "/api/installed/settings" or path == "/api/installed/tuning":
            pkg = body.get("package", "")
            settings = body.get("settings", body)
            try:
                updated = TuningManager.save_game_tuning(pkg, settings)
                self.send_json({"success": True, "package": pkg, "settings": updated})
            except Exception as e:
                self.send_json({"error": str(e)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
        elif path == "/api/installed/tuning/restore":
            # Restore recommended settings: the game drops its own, keeping System's defaults and the list's advice.
            try:
                self.send_json({"success": True, "settings": TuningManager.restore_recommended(body.get("package", ""))})
            except Exception as e:
                self.send_json({"error": str(e)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
        elif path == "/api/installed/tuning/preset":
            pkg = body.get("package", "")
            preset = body.get("preset", "default")
            try:
                updated = TuningManager.apply_preset(pkg, preset)
                self.send_json({"success": True, "package": pkg, "preset": preset, "settings": updated})
            except Exception as e:
                self.send_json({"error": str(e)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
        elif path == "/api/tuning/global":
            settings = body.get("settings", body)
            if not isinstance(settings, dict):
                self.send_json({"error": "settings has to be an object"}, status=HTTPStatus.BAD_REQUEST)
                return
            try:
                from .manager import quality
                if "auto_quality" in body:  # System > default settings > Automatic quality
                    quality.set_enabled(bool(body["auto_quality"]))
                updated = TuningManager.save_global_tuning(settings)
                self.send_json({"success": True, "settings": updated, "auto_quality": quality.enabled()})
            except Exception as e:
                self.send_json({"error": str(e)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
        elif path == "/api/tuning/batch-apply":
            preset = body.get("preset", "default")
            packages = body.get("packages")
            try:
                res = TuningManager.batch_apply(preset, packages)
                self.send_json({"success": True, "result": res})
            except Exception as e:
                self.send_json({"error": str(e)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
        elif path == "/api/installed/backup":
            pkg = body.get("package", "")
            try:
                res = SaveBackupManager.backup_saves(pkg)
                self.send_json(res)
            except Exception as e:
                self.send_json({"error": str(e)}, status=change_error(e))
        elif path == "/api/installed/restore":
            pkg = body.get("package", "")
            filename = os.path.basename(str(body.get("filename", "")))
            try:
                self.send_json(SaveBackupManager.restore_backup(pkg, filename))
            except Exception as e:
                self.send_json({"error": str(e)}, status=change_error(e))
        elif path == "/api/installed/backups/delete":
            try:
                SaveBackupManager.delete_backup(body.get("package", ""), str(body.get("filename", "")))
                self.send_json({"success": True})
            except Exception as e:
                self.send_json({"error": str(e)}, status=change_error(e))
        elif path == "/api/installed/uninstall":
            pkg = body.get("package", "")
            keep_saves = body.get("keep_saves", False)
            try:
                res = Uninstaller.uninstall(pkg, keep_saves=keep_saves)
                self.cancel_updates_of([pkg])
                self.send_json(res)
            except Exception as e:
                self.send_json({"error": str(e)}, status=change_error(e))
        elif path.startswith("/api/installed/artwork/"):
            # Pictures the dashboard drew for a game's Steam library entry.
            pkg = path.rsplit("/", 1)[-1]
            dep = InstalledManager.get_game(pkg) if is_valid_package(pkg) else None
            slots = body.get("slots")
            if not dep or not isinstance(slots, dict):
                self.send_json({"error": "Game not found"}, status=HTTPStatus.NOT_FOUND)
                return
            from .installer.artwork import save_composed
            from .system.shortcuts import refresh_grid_artwork
            art_dir = os.path.join(dep["anchor"], "artwork")
            saved, errors = [], {}
            for slot, url in slots.items():
                try:
                    if not isinstance(url, str) or "," not in url:
                        raise ValueError("not an image")
                    save_composed(art_dir, str(slot), base64.b64decode(url.split(",", 1)[1], validate=True))
                    saved.append(slot)
                except (ValueError, OSError) as e:
                    errors[str(slot)] = str(e)
            steam = refresh_grid_artwork(os.path.join(dep["anchor"], "launch.sh"), art_dir) if saved else {}
            self.send_json({"success": bool(saved), "saved": saved, "errors": errors, "steam_users": list(steam)})
        elif path == "/api/ui/appearance":
            skin, daylight = str(body.get("skin", "")), str(body.get("daylight", "light"))
            if skin not in SKINS or daylight not in ("light", "dark"):
                self.send_json({"error": "Unknown look"}, status=HTTPStatus.BAD_REQUEST)
                return
            with Config.lock:
                cfg = Config.get()
                cfg.raw.setdefault("ui", {}).update(skin=skin, daylight=daylight)
                cfg.save()
            self.send_json({"success": True, "skin": skin, "daylight": daylight})
        elif path == "/api/ui/language":
            language = body.get("language")
            if language not in ("auto", *languages()):
                self.send_json({"error": "Unknown language"}, status=HTTPStatus.BAD_REQUEST)
                return
            with Config.lock:
                cfg = Config.get()
                cfg.raw["ui"]["language"] = language
                cfg.save()
            self.send_json({"success": True, "language": language})
        elif path == "/api/ui/starting":
            # Read by the game's launcher (system/steam_ui.py) when the game shows its first picture.
            with Config.lock:
                cfg = Config.get()
                cfg.raw.setdefault("ui", {})["close_on_vr_start"] = body.get("close_on_vr_start") is True
                cfg.save()
            self.send_json({"success": True, "close_on_vr_start": cfg.raw["ui"]["close_on_vr_start"]})
        elif path == "/api/first-steps":
            # Hide on the card, or Show First Steps under System.
            if not isinstance(body.get("show"), bool):
                self.send_json({"error": "show must be true or false"}, status=HTTPStatus.BAD_REQUEST)
                return
            first_steps.show(body["show"])
            self.send_json(first_steps.look())
        elif path == "/api/artwork/settings":
            with Config.lock:
                cfg = Config.get()
                cfg.raw["artwork"]["look_online"] = body.get("look_online") is True
                cfg.save()
            self.send_json({"success": True, "look_online": cfg.raw["artwork"]["look_online"]})
        elif path == "/api/power/keep-awake":
            try:
                power.KeepAwake.set_manual(float(body.get("hours", 0)))
            except (TypeError, ValueError):
                self.send_json({"error": "hours must be a number"}, status=HTTPStatus.BAD_REQUEST)
                return
            refresh_keep_awake(self.downloader)
            self.send_json(power.KeepAwake.status())
        elif path == "/api/power/settings":
            with Config.lock:
                cfg = Config.get()
                cfg.raw.setdefault("power", {})["keep_awake_busy"] = bool(body.get("while_busy", True))
                cfg.save()
            refresh_keep_awake(self.downloader)
            self.send_json({"success": True, "while_busy": keep_awake_while_busy(), **power.KeepAwake.status()})
        elif path == "/api/compat/settings":
            with Config.lock:
                saved = compat_reports.save_settings(body)
            self.send_json({"success": True, **saved})
        elif path == "/api/reports/github/settings":
            # A paired PC may set the token too: pasting it there is easier than typing it in VR.
            try:
                with Config.lock:
                    saved = github_reports.save_settings(body)
                self.send_json({"success": True, **saved})
            except SettingsNotSaved:
                raise
            except (ValueError, OSError) as e:
                self.send_json({"success": False, "error": str(e)}, status=HTTPStatus.BAD_REQUEST)
        elif path == "/api/reports/github/check":
            self.send_json(github_reports.check())
        elif path == "/api/reports/github/prepare":
            self.send_json(github_reports.prepare(body["package"], "live" if body.get("source") == "live" else "session",
                                                  str(body.get("note") or "")))
        elif path == "/api/reports/github/send":
            # Only a text the player was shown. A page of an older FrameLoad still names a game instead.
            report_id = body.get("id")
            if isinstance(report_id, str) and report_id:
                self.send_json(github_reports.send(report_id))
            else:
                self.send_json({"success": False, "error": github_reports.NOT_SHOWN}, status=HTTPStatus.BAD_REQUEST)
        elif path == "/api/guard/settings":
            with Config.lock:
                saved = FreezeGuard.save_settings(body)
            self.send_json({"success": True, "settings": saved})
        elif path == "/api/sessions/seen":
            pkg = body.get("package", "")
            mute = body.get("mute")
            self.send_json({"success": sessions.acknowledge(pkg, body.get("end"),
                                                            None if mute is None else bool(mute))})
        elif path == "/api/sessions/save":
            # On the headset the server saves the report to ~/Downloads: no browser file dialog in VR.
            # Another device downloads report.txt instead.
            pkg = body.get("package", "")
            if not self.client_is_local():
                self.send_json({"error": "This can only be done on the headset."}, status=HTTPStatus.FORBIDDEN)
            elif not InstalledManager.get_game(pkg):
                self.send_json({"error": "Game not found"}, status=HTTPStatus.NOT_FOUND)
            else:
                try:
                    saved = sessions.save_report(pkg, "live" if body.get("source") == "live" else "session")
                    self.send_json({"success": True, "path": saved, "name": os.path.basename(saved)})
                except OSError as e:
                    self.send_json({"error": f"Could not save the report: {e}"}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
        elif path == "/api/storage/default":
            with Config.lock:
                res = StorageManager.set_default_device(str(body.get("device_id", "")))
            self.send_json(res)
        elif path == "/api/storage/batch-uninstall":
            packages = body.get("packages", [])
            keep_saves = body.get("keep_saves", False)
            try:
                res = StorageManager.batch_uninstall(packages, keep_saves=keep_saves,
                                                     device_id=str(body.get("device_id") or ""))
                self.cancel_updates_of(packages)
                self.send_json(res)
            except Exception as e:
                self.send_json({"error": str(e)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
        elif path == "/api/storage/clean-cache":
            clear_downloads = body.get("clear_downloads", True)
            clear_shaders = body.get("clear_shaders", False)
            try:
                res = StorageManager.clean_cache(clear_downloads, clear_shaders)
                self.send_json(res)
            except Exception as e:
                self.send_json({"error": str(e)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
        elif path == "/api/updates/app":
            from .manager.guard import open_apps
            playing = [g["title"] for g in open_apps()]
            if MoveJobs.running() and not body.get("force"):
                self.send_json({"success": False, "error": f"{MoveJobs.running()[0]} is being moved to another drive. "
                                                           "Update FrameLoad when that is done: updating restarts it."})
                return
            if playing and not body.get("force"):
                # The update restarts FrameLoad's service; a game FrameLoad started itself runs inside it.
                self.send_json({"success": False, "running": playing,
                                "error": f"Close {', '.join(playing)} first: updating restarts FrameLoad, which "
                                         "can end a game it started. If it does not close, restart the headset."})
                return
            res = UpdateManager.perform_app_update()
            self.send_json(res)
        elif path == "/api/updates/game":
            pkg = body.get("package", "")
            try:
                res = UpdateManager.update_game(pkg, self.mirror)
                self.send_json(res)
            except Exception as e:
                self.send_json({"error": str(e)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
        elif path == "/api/updates/all-games":
            try:
                res = UpdateManager.update_all_games(self.mirror)
                self.send_json(res)
            except Exception as e:
                self.send_json({"error": str(e)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
        elif path == "/api/storage/move":
            pkg = body.get("package", "")
            target_device = body.get("target_device_id", "internal")
            try:
                if body.get("background") is True:  # the dashboard: it asks /api/storage/moves how far it is
                    self.start_move([pkg], target_device)
                    return
                res = StorageManager.move_game(pkg, target_device)
                self.send_json(res)
            except Exception as e:
                self.send_json({"error": str(e)}, status=change_error(e))
        elif path == "/api/storage/batch-move":
            packages = body.get("packages", [])
            target_device = body.get("target_device_id", "internal")
            try:
                if body.get("background") is True:
                    self.start_move(packages, target_device, str(body.get("device_id") or ""))
                    return
                res = StorageManager.batch_move(packages, target_device, str(body.get("device_id") or ""))
                self.send_json(res)
            except Exception as e:
                self.send_json({"error": str(e)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
        elif path == "/api/storage/moves/cancel":
            self.send_json({"success": MoveJobs.cancel(str(body.get("id", "")))})
        elif path == "/api/local/inspect":
            source_path = body.get("source_path") or body.get("apk_path") or ""
            try:
                res = PackageLoader.inspect_source(source_path, **program_choices(body))
                # Where the app is installed already: the form chooses that drive.
                places = placing.installed_places(res.get("package_name"))
                res["installed_on"] = {k: places[0][k] for k in ("device_id", "device_name")} if places else None
                self.send_json({"success": True, "inspection": res})
            except Exception as e:
                self.send_json({"error": str(e)}, status=HTTPStatus.BAD_REQUEST)
        elif path == "/api/local/install":
            source_path = body.get("source_path") or body.get("apk_path") or ""
            title = body.get("title", "")
            obb_path = body.get("obb_path")
            # Unticked means "decide from the APK", not "force VR".
            force_flat = True if body.get("force_flat") else None
            device_id = body.get("device_id")
            if not os.path.exists(source_path):
                self.send_json({"error": f"Path not found: {source_path}"}, status=HTTPStatus.BAD_REQUEST)
                return
            res: Dict[str, Any] = {}
            refusal: Dict[str, Any] = {}
            status = HTTPStatus.INTERNAL_SERVER_ERROR
            try:
                # An app that is installed on another drive is refused, unless the request wants a second copy of it.
                second_copy = body.get("second_copy") is True
                # Copying a large game takes a while: the headset must not fall asleep in the middle.
                with power.busy(power.INSTALLING.format(title or os.path.basename(source_path.rstrip("/")))):
                    refresh_keep_awake(self.downloader)
                    options = dict(
                        title=title,
                        obb_path=obb_path,
                        device_id=device_id,
                        force_flat=force_flat,
                        target_anchor=StorageManager.resolve_anchor(device_id) if second_copy else None,
                        **program_choices(body),
                    )

                    def discard() -> None:
                        file_manager.discard_upload(source_path)  # a received upload has served its purpose

                    res = PackageLoader.install_parts_in_background(source_path, discard, **options) or {}
                    if not res:
                        res = PackageLoader.install_source(source_path=source_path, **options)
                        try:
                            res["porting"] = porting.auto_port(res)
                        except Exception as e:  # the install itself succeeded
                            res["porting"] = {"needed": True, "started": False, "reason": "error", "error": str(e)}
                        discard()
                res["steam"] = steam_session.status()
            except placing.InstalledElsewhere as e:
                refusal = {"error": str(e), "code": "installed_elsewhere", "device_id": e.device_id}
                status = HTTPStatus.CONFLICT
            except SameName as e:
                refusal, status = {"error": str(e), "code": "same_name", "same_name": e.choices}, HTTPStatus.CONFLICT
            except GameBusy as e:
                refusal, status = {"error": str(e), "code": "game_busy"}, HTTPStatus.CONFLICT
            except Exception as e:
                refusal = {"error": str(e) or type(e).__name__}
            refresh_keep_awake(self.downloader)  # held on only for a porting job the install started
            if refusal:
                self.send_json(refusal, status=status)
            else:
                self.send_json(res)
        elif path == "/api/installed/mods/inject":
            pkg = body.get("package", "")
            source_path = body.get("source_path", "")
            mod_name = body.get("mod_name", "")
            target_subpath = body.get("target_subpath", "")
            if not pkg or not source_path:
                self.send_json({"error": "Missing package or source_path"}, status=HTTPStatus.BAD_REQUEST)
                return
            try:
                res = ModManager.inject_mod(pkg, source_path, mod_name=mod_name, target_subpath=target_subpath)
                self.send_json(res)
            except Exception as e:
                self.send_json({"error": str(e)}, status=change_error(e))
        elif path == "/api/installed/mods/delete":
            pkg = body.get("package", "")
            mod_id = body.get("mod_id", "")
            if not pkg or not mod_id:
                self.send_json({"error": "Missing package or mod_id"}, status=HTTPStatus.BAD_REQUEST)
                return
            try:
                ok = ModManager.delete_mod(pkg, mod_id)
                self.send_json({"success": ok})
            except Exception as e:
                self.send_json({"error": str(e)}, status=change_error(e))
        elif path == "/api/porting/setup":
            if body.get("package") and InstalledManager.get_game(body["package"]):
                porting._set_pending(body["package"], True, requested=True)  # ported as soon as the tools are there
            try:
                job = porting.PortingJobs.start("setup", porting.setup_and_port_pending)
                self.send_json({"success": True, "job": job})
            except porting.PortingError as e:
                self.send_json({"error": str(e)}, status=HTTPStatus.CONFLICT)
        elif path == "/api/porting/settings":
            with Config.lock:
                cfg = Config.get()
                porting_cfg = dict(cfg.get("porting", {}) or {})
                for key in ("auto", "auto_setup"):
                    if key in body:
                        porting_cfg[key] = bool(body[key])
                cfg["porting"] = porting_cfg
            if porting_cfg.get("auto_setup", True):
                try:
                    porting.ensure_ready()  # switched on: fetch the tools now rather than at the next start
                except porting.PortingError:
                    pass
            self.send_json({"success": True, "auto": porting_cfg.get("auto", True),
                            "auto_setup": porting_cfg.get("auto_setup", True)})
        elif path == "/api/porting/port":
            pkg = body.get("package", "")
            if not InstalledManager.get_game(pkg):
                self.send_json({"error": "Game is not installed"}, status=HTTPStatus.NOT_FOUND)
                return
            try:
                porting._set_flags(pkg, port_failed=False, port_error="")  # asked for by hand: try again
                job = porting.PortingJobs.start("port", lambda log: porting.port_and_record(pkg, log), package=pkg)
                self.send_json({"success": True, "job": job})
            except porting.PortingError as e:
                self.send_json({"error": str(e)}, status=HTTPStatus.CONFLICT)
        elif path == "/api/system/protocol":
            url = body.get("url") or ""
            res = ProtocolHandler.handle_url(url)
            self.send_json(res)
        elif path == "/api/system/install_lepton":
            success = install_lepton_request()
            self.send_json({"success": success})
        elif path == "/api/system/keyboard":
            action = body.get("action")
            auto_trigger = body.get("auto_trigger")
            mode = body.get("mode")

            if auto_trigger is not None or mode is not None:
                with Config.lock:
                    cfg = Config.get()
                    kb_cfg = cfg.get("keyboard", {})
                    if auto_trigger is not None:
                        kb_cfg["auto_trigger"] = bool(auto_trigger)
                    if mode is not None:
                        kb_cfg["mode"] = str(mode)
                    cfg["keyboard"] = kb_cfg

            if action in ("show", "hide"):
                from .system.steamos import trigger_steam_keyboard
                self.send_json(trigger_steam_keyboard(action=action))
            else:  # only the settings: the keyboard stays as it is
                kb_cfg = Config.get().get("keyboard", {})
                self.send_json({"success": True, "auto_trigger": kb_cfg.get("auto_trigger", True),
                                "mode": kb_cfg.get("mode", "auto")})
        elif path == "/api/system/fix_keyring":
            try:
                self.send_json({"success": True, "fixes": ensure_host_podman_fixes(strict=True)})
            except ValueError as e:
                self.send_json({"success": False, "error": str(e)})
        elif path == "/api/system/uninstall-app":
            confirm = body.get("confirm", "")
            if confirm != "UNINSTALL":
                self.send_json({"error": "Confirmation required. Send confirm='UNINSTALL'."}, status=HTTPStatus.BAD_REQUEST)
                return
            purge_games = bool(body.get("purge_games", False))
            keep_backups = bool(body.get("keep_backups", False))

            # This server runs inside frameload.service, so the service is stopped only when the answer is out.
            try:
                summary = Uninstaller.uninstall_frameload_app(purge_games=purge_games, keep_backups=keep_backups,
                                                              stop_service_last=True)
            except Exception as e:
                traceback.print_exc()
                self.send_json({"success": False, "error": f"FrameLoad could not be removed completely: {e}"},
                               status=HTTPStatus.INTERNAL_SERVER_ERROR)
                return
            print("[FrameLoad] Uninstalled: " + json.dumps(summary), flush=True)
            self.send_json({"success": True, "summary": summary})
            threading.Thread(target=end_after_uninstall, daemon=True).start()
        else:  # /api/config too: it is only read here, and each setting that can be changed has its own route
            self.send_error(HTTPStatus.NOT_FOUND)

    def start_move(self, packages: Any, target_device: Any, device_id: str = "") -> None:
        job = MoveJobs.start(packages, str(target_device), device_id)
        refresh_keep_awake(self.downloader)
        self.send_json({"success": True, "job": job})

    def cancel_updates_of(self, packages: Any) -> None:
        for pkg in packages:
            if not InstalledManager.get_game(pkg):  # one that could not be uninstalled keeps its update
                self.downloader.cancel_updates(pkg)

    def handle_app_sources(self, path: str, body: Dict[str, Any]) -> None:
        """Browse > Sources: check, add, remove, show or hide a source of 2D apps. Like pairing codes,
        only someone at the headset can change where apps come from; paired devices see the list."""
        if not self.client_is_local():
            self.send_json({"error": "Sources can only be changed on the headset itself."}, status=HTTPStatus.FORBIDDEN)
            return
        action = path.rsplit("/", 1)[-1]
        try:
            if action == "probe":
                self.send_json(self.app_sources.probe(str(body.get("url", "")), str(body.get("fingerprint", ""))))
            elif action == "add":
                source = self.app_sources.add_custom(str(body.get("url", "")), str(body.get("fingerprint", "")),
                                                     str(body.get("name", "")))
                self.send_json({"success": True, "source": {"id": source.id, "name": source.name, "url": source.url}})
            elif action == "remove":
                lost = self.app_sources.remove_custom(str(body.get("id", "")))
                self.send_json({"success": True, "lost_updates": lost})
            elif action == "enable":
                self.app_sources.set_enabled(str(body.get("id", "")), bool(body.get("enabled")))
                self.send_json({"success": True})
            else:
                self.send_error(HTTPStatus.NOT_FOUND)
        except SettingsNotSaved:
            raise
        except KeyError:
            self.send_json({"error": "Unknown app source"}, status=HTTPStatus.NOT_FOUND)
        except RepoUnavailable as e:
            self.send_json({"error": str(e)}, status=HTTPStatus.BAD_GATEWAY)
        except ValueError as e:  # includes a refused address and an index that is not signed as expected
            self.send_json({"error": str(e)}, status=HTTPStatus.BAD_REQUEST)
        except Exception as e:  # a connection that broke off mid-way, and the like
            self.send_json({"error": f"The repository could not be read: {e}"}, status=HTTPStatus.BAD_GATEWAY)

    def read_json_body(self, limit: int = MAX_BODY_BYTES) -> Optional[Dict[str, Any]]:
        """The request's JSON object; {} for a request without a body. A body that is too large, was cut off or
        is not a JSON object is answered here and gives None: taken as {}, it would ask for something else."""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if self.headers.get("Transfer-Encoding"):  # http.server does not read a chunked body
            length = -1
        if length == 0:
            return {}
        if length > limit:
            self.discard_body()
            self.send_json({"error": "This request is too large."}, status=HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            return None
        try:
            raw = self.rfile.read(length) if length > 0 else b""
            data = json.loads(raw.decode("utf-8")) if len(raw) == length else None
        except (OSError, ValueError, RecursionError):
            data = None
        if isinstance(data, dict):
            return data
        self.close_connection = True
        self.send_json({"error": "This request could not be read, so nothing was done. Try again."},
                       status=HTTPStatus.BAD_REQUEST)
        return None

    def handle_upload(self, params: Dict[str, Any]) -> None:
        """Receives one file from a paired phone or PC (raw request body) into the uploads folder."""
        if not self.authorized():
            self.discard_body()
            self.send_json({"error": "pairing_required"}, status=HTTPStatus.UNAUTHORIZED)
            return
        self.connection.settimeout(UPLOAD_TIMEOUT)
        try:
            length = int(self.headers.get("Content-Length", 0))
            result = file_manager.receive_upload(
                params.get("session", [""])[0], params.get("name", [""])[0], length, self.rfile, self.authorized)
            self.send_json(result)
        except PermissionError as e:  # the device was removed meanwhile, or the drive cannot be written
            self.send_json({"error": str(e)}, status=HTTPStatus.FORBIDDEN)
        except ValueError as e:
            self.discard_body()  # refused before any of it was read
            self.send_json({"error": str(e)}, status=HTTPStatus.BAD_REQUEST)
        except OSError as e:
            if isinstance(e, (ConnectionError, TimeoutError)):
                self.send_json({"error": "The upload was interrupted. Send the file again."}, status=HTTPStatus.BAD_REQUEST)
            else:
                self.send_json({"error": str(e)}, status=HTTPStatus.INSUFFICIENT_STORAGE)

    def page_language(self) -> str:
        """The language of a page: the one chosen under System > Appearance, else what the browser asks for, as far as
        FrameLoad has it. ?lang=xx looks at another one; zz marks every text that is translated (tests)."""
        there = languages()
        wanted = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("lang", [""])[0]
        if wanted in (*there, "zz"):
            return wanted
        chosen = chosen_language()
        if chosen != "auto":
            return chosen
        asked = []
        for place, part in enumerate(self.headers.get("Accept-Language", "").replace(" ", "").split(",")):
            name, _, weight = part.partition(";q=")
            try:
                asked.append((-float(weight or 1), place, name.split("-")[0].lower()))
            except ValueError:
                pass
        return next((name for weight, _, name in sorted(asked) if weight and name in there), "en")

    def in_language(self, page: str) -> str:
        """A page's file with the list of its language. It is shown once its texts are translated (i18n.js)."""
        lang = self.page_language()
        if lang == "en":
            return page
        page = page.replace('<html lang="en"', f'<html lang="{lang}" data-translating="1"', 1)
        texts = "" if lang == "zz" else f'<script src="/static/i18n/{lang}.js"></script>\n  '
        return page.replace('<script src="/static/js/i18n.js">', f'{texts}<script src="/static/js/i18n.js">', 1)

    def serve_index(self, template: str = "index.html") -> None:
        """The dashboard (or the Live View), already in the saved look, so it does not flash the default one first."""
        skin, daylight = appearance()
        with open(os.path.join(WEB_DIR, "templates", template), "r", encoding="utf-8") as f:
            page = f.read()
        page = page.replace('data-skin="a" data-mode="light"', f'data-skin="{skin}" data-mode="{daylight}"', 1)
        page = page.replace('href="/static/css/skins/a.css"', f'href="/static/css/skins/{skin}.css"', 1)
        if template == "index.html":  # System > Appearance shows what is chosen
            page = page.replace('id="language-choice"', f'id="language-choice" data-chosen="{chosen_language()}" '
                                f'data-languages="{" ".join(languages())}"', 1)
        if template == "index.html" and not first_steps.is_done():  # else the page does not ask for them at all
            page = page.replace('id="first-steps"', 'id="first-steps" data-ask="1"', 1)
        headers = {}
        if not self.client_is_local():  # a paired PC or phone: it gets what only makes sense away from the headset
            page = page.replace('<html lang="en"', '<html lang="en" data-remote="1"', 1)
            headers = session_cookie(self.session_token())  # its year starts again: a device in use stays paired
        self.send_page(self.in_language(page), headers)

    def send_page(self, page: str, headers: Optional[Dict[str, str]] = None) -> None:
        body = page.encode("utf-8")
        self.send_checked(f'"{hashlib.sha256(body).hexdigest()[:32]}"', lambda: body, "text/html; charset=utf-8", headers)

    def discard_body(self, limit: int = 4 * 1024 * 1024) -> None:
        """Reads a refused request's body, so the client gets the answer rather than a reset
        connection (Windows resets one with unread data). Larger bodies stay unread and the
        connection is closed after the answer."""
        try:
            length = int(self.headers.get("Content-Length", 0))
        except ValueError:
            length = 0
        if 0 < length <= limit:
            try:
                while length > 0 and (piece := self.rfile.read(min(length, SEND_BYTES))):
                    length -= len(piece)
            except OSError:
                pass
        elif length > limit:
            self.close_connection = True

    def send_body(self, body: bytes, content_type: str, status: HTTPStatus = HTTPStatus.OK, cache: str = "no-store",
                  headers: Optional[Dict[str, str]] = None) -> None:
        """A whole answer; a HEAD request gets it without the body."""
        try:
            self.send_response(status)
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            self.end_headers()
            if self.command != "HEAD":
                for start in range(0, len(body), SEND_BYTES):  # in pieces: the timeout counts for each of them
                    self.wfile.write(body[start:start + SEND_BYTES])
        except (ConnectionError, TimeoutError):
            pass  # the client has gone

    def send_checked(self, tag: str, read: Callable[[], bytes], content_type: str,
                     headers: Optional[Dict[str, str]] = None) -> None:
        """A page or a file. The browser keeps it, but asks with every use whether tag is still the current one."""
        known = [t.strip().removeprefix("W/") for t in self.headers.get("If-None-Match", "").split(",")]
        if tag not in known:
            self.send_body(read(), content_type, cache="no-cache", headers={"ETag": tag, **(headers or {})})
            return
        self.send_response(HTTPStatus.NOT_MODIFIED)
        for name, value in {"ETag": tag, **(headers or {})}.items():
            self.send_header(name, value)
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()

    def send_json(self, data: Any, status: HTTPStatus = HTTPStatus.OK, headers: Optional[Dict[str, str]] = None) -> None:
        self.send_body(json.dumps(data).encode("utf-8"), "application/json; charset=utf-8", status, headers=headers)

    def send_text(self, text: str, filename: str) -> None:
        """A plain-text download (a session report)."""
        self.send_body(text.encode("utf-8"), "text/plain; charset=utf-8",
                       headers={"Content-Disposition": f'attachment; filename="{filename}"'})

    def stream_live(self, quality: str, switch: bool = False) -> None:
        """Fragmented MP4 of the headset view for as long as the viewer stays (system/livestream.py). switch: the viewer
        chose this quality in the menu just now; else a stream that is running stays as it is (X-Quality says which)."""
        from .system.livestream import VIEWER_TIMEOUT, LiveStream

        try:
            init, gop, feed = LiveStream.subscribe(quality, switch)
        except OSError as e:
            self.send_json({"error": str(e)}, status=HTTPStatus.SERVICE_UNAVAILABLE)
            return
        self.close_connection = True
        try:
            self.connection.settimeout(VIEWER_TIMEOUT)  # a viewer that stops reading must not keep this thread for ever
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "video/mp4")
            status = LiveStream.status()
            self.send_header("X-Codecs", status.get("codecs") or "")
            self.send_header("X-Quality", status.get("quality") or "")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            for chunk in [init] + gop:
                self.wfile.write(chunk)
            checked = time.monotonic()
            while True:
                chunk = feed.get(timeout=30)
                if chunk is None:
                    break
                if time.monotonic() - checked > LIVE_RECHECK:
                    if not self.authorized():  # the device was removed on the headset
                        break
                    checked = time.monotonic()
                self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError, OSError, queue.Empty):
            pass
        finally:
            LiveStream.unsubscribe(feed)

    def serve_file(self, file_path: str, content_type: str) -> None:
        with open(file_path, "rb") as f:
            info = os.fstat(f.fileno())
            tag = f'"{info.st_mtime_ns:x}-{info.st_ctime_ns:x}-{info.st_size:x}"'
            self.send_checked(tag, f.read, content_type)

    def log_error(self, format: str, *args: Any) -> None:
        if format.startswith("Request timed out"):
            return  # browsers open connections ahead and may never use them
        msg = format % args if args else format
        sys.stderr.write(f"{RED}✖ [HTTP Error] {msg}{RESET}\n")

    def log_message(self, format: str, *args: Any) -> None:
        # Suppress noisy standard request logs unless in debug mode
        pass


# The looks' bundled fonts; Python's table does not know the type on every version.
mimetypes.add_type("font/woff2", ".woff2")


class FrameLoadHTTPServer(ThreadingHTTPServer):
    # A browser opens a page with a dozen parallel requests. The socketserver default of 5 waiting
    # connections let some of them be dropped or reset (seen on Windows as stalled or reset loads).
    request_queue_size = 64
    daemon_threads = True

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self._remote: Dict[Any, str] = {}  # open connections of other devices -> their address
        self._remote_lock = threading.Lock()
        super().__init__(*args, **kwargs)

    def process_request(self, request: Any, client_address: Any) -> None:
        """Every connection takes a thread and a file, and the system gives FrameLoad about 1,000 files: other devices
        get only so many at once, so the headset can always reach it."""
        address = client_address[0]
        if not access.is_loopback(address):
            with self._remote_lock:
                open_now = list(self._remote.values())
                full = len(open_now) >= MAX_CONNECTIONS or open_now.count(address) >= MAX_CONNECTIONS_PER_DEVICE
                if not full:
                    self._remote[request] = address
            if full:
                self.shutdown_request(request)
                return
        super().process_request(request, client_address)

    def shutdown_request(self, request: Any) -> None:
        with self._remote_lock:
            self._remote.pop(request, None)
        super().shutdown_request(request)


def session_cookie(token: str) -> Dict[str, str]:
    return {"Set-Cookie": f"{access.COOKIE_NAME}={token}; Path=/; Max-Age=31536000; HttpOnly; SameSite=Strict"}


SKINS = ("a", "b", "c", "d", "e", "f")  # static/css/skins/<id>.css; "a" (Big Picture) is the default


def appearance() -> Tuple[str, str]:
    """The saved look and Daylight's version, falling back to the defaults for anything unknown."""
    ui = Config.get().get("ui", {}) or {}
    skin = ui.get("skin") if ui.get("skin") in SKINS else "a"
    return skin, ("dark" if ui.get("daylight") == "dark" else "light")


def languages() -> List[str]:
    """The languages of the dashboard: English, which the code speaks, and one for each list of texts."""
    folder = os.path.join(WEB_DIR, "static", "i18n")
    return ["en", *sorted(name[:-3] for name in os.listdir(folder) if re.fullmatch(r"[a-z]{2}\.js", name))]


def chosen_language() -> str:
    chosen = Config.get()["ui"].get("language")
    return chosen if chosen in languages() else "auto"


def ignored_frameport_command() -> str:
    """A FramePort command stored as porting.frameport_cli, its name up to v1.6.0 (see DEFAULT_CONFIG)."""
    old = Config.get().get("porting", {}).get("frameport_cli")
    return " ".join(str(part) for part in old) if isinstance(old, list) else str(old or "")


def keep_awake_while_busy() -> bool:
    return bool(Config.get().get("power", {}).get("keep_awake_busy", True))


def refresh_keep_awake(downloader: Any) -> None:
    """Takes or drops the sleep inhibitor now rather than at the keep-awake loop's next check."""
    try:
        power.KeepAwake.update(power.busy_reason(downloader) if keep_awake_while_busy() else "")
    except Exception as e:
        print(f"[FrameLoad] Keep-awake check failed: {e}")


def end_after_uninstall() -> None:
    time.sleep(1)  # the answer has to get out first
    Uninstaller.stop_own_service()
    os._exit(0)


def change_error(e: Exception) -> HTTPStatus:
    """The answer when a game could not be moved, uninstalled, backed up or restored."""
    if isinstance(e, GameBusy):
        return HTTPStatus.CONFLICT  # something else is being done to it: the message says what
    return HTTPStatus.BAD_REQUEST if isinstance(e, ValueError) else HTTPStatus.INTERNAL_SERVER_ERROR


def program_choices(body: Dict[str, Any]) -> Dict[str, Any]:
    """What the Install File form asks about a Windows or Linux program (PackageLoader.install_source)."""
    whole_folder, replaces = body.get("whole_folder"), body.get("replaces")
    return {"program": str(body.get("program") or ""),
            "whole_folder": whole_folder if isinstance(whole_folder, bool) else None,
            "replaces": replaces if isinstance(replaces, str) else None}


def on_download_complete(task) -> None:
    """The downloader's hook: installs what a finished download fetched into Lepton."""
    config = Config.get()
    if not config["download"].get("auto_install_on_download", True):
        task.status = "ready_to_install"
        return

    if not task.target_apk:
        task.status = "error"
        task.error_message = "No APK found in extracted game folder."
        sys.stderr.write(f"{RED}✖ [Auto-Install Error]: {task.error_message}{RESET}\n")
        return

    task.status = "installing"
    task.status_detail = "Installing into Lepton container..."
    # The release's OBB folder: mirror archives keep it beside the APK as <release>/<package>/.
    obb_dir = find_release_obb(task.extracted_path, task.target_apk, task.game.package_name)

    # An app from an app source records where it came from, and must be the package the catalog listed.
    game = task.game
    from_source = game.kind == "flat" and bool(game.source) and game.source != "link"
    origin = app_origin(game) if from_source else ({"source": "link"} if game.source == "link" else None)
    try:
        installed = LeptonInstaller.install_quest_game(
            package_name=game.package_name,
            title=game.name,
            apk_path=task.target_apk,
            obb_path=obb_dir,
            force_flat=True if game.kind == "flat" else None,
            # The server fetches this picture itself: only from the built-in sources (an added repository's
            # host is checked on FrameLoad's own connections only). The APK's own icon is used first anyway.
            icon_url=game.thumbnail_url if from_source and game.source in BUILTIN_SOURCE_IDS else "",
            device_id=task.device_id if task.device_chosen else None,
            origin=origin,
            expected_package=game.package_name if from_source else None,
        )
        task.status = "completed"
        task.status_detail = "Installed & Ready to Play"
        try:
            # The release's install.txt (PortalVR: its game files in /sdcard/source).
            package = installed.get("package") or game.package_name
            script = None
            if release_script.find_script(task.extracted_path):
                # Still not to be started: this puts game files in place too.
                with placing.target(package, game.name, os.path.dirname(installed["anchor"])) as place:
                    script = release_script.run(task.extracted_path, package, place.base)
            if script and script["failed"]:
                task.status_detail = f"Installed, but {len(script['failed'])} step(s) of its install.txt failed"
        except Exception as script_exc:
            task.status_detail = f"Installed, but its install.txt could not be carried out: {script_exc}"
        try:
            if porting.auto_port(installed).get("started"):
                task.status_detail = "Installed. Porting for the Steam Frame..."
        except Exception as port_exc:  # the install itself succeeded
            print(f"[FrameLoad] Could not start porting {game.name}: {port_exc}")
        print(f"{GREEN}✔ [Auto-Install Success]: {game.name} installed successfully!{RESET}")
    except GameBusy:
        raise  # it runs, or something else is being done to it: the downloader installs it later
    except Exception as exc:
        task.status = "error"
        task.error_message = str(exc)
        task.status_detail = f"Install failed: {exc}"
        sys.stderr.write(f"{RED}✖ [Auto-Install Failed]: {exc}{RESET}\n")


# How the server ends when its port is taken. The service is not started again then (RestartPreventExitStatus, install.sh).
PORT_IN_USE = 69


def run_server(host: str = "0.0.0.0", port: int = 5050) -> None:
    # A log line with a character the console cannot encode must not take the server down, and the last lines before
    # an end have to be in the log.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace", line_buffering=True)
        except (AttributeError, ValueError):
            pass

    # The port comes first: a second server beside a running one must end before it touches the installed games.
    # Browsers that connect from now on wait until serve_forever() below.
    try:
        server = FrameLoadHTTPServer((host, port), FrameLoadApiHandler)
    except OSError as e:
        if e.errno != errno.EADDRINUSE:
            raise
        print(f"{RED}Port {port} is in use: FrameLoad's server (or another program) runs already.{RESET}")
        sys.exit(PORT_IN_USE)

    # Hook auto-installer into downloader
    downloader = Downloader.get()
    downloader.set_complete_hook(on_download_complete)
    downloader.restore()

    def look_after_installs() -> None:
        """Puts games right whose card came back under another path: at the start (then old installs are updated),
        when the drives change, and again while one of them has to wait for its session to end. Goes on with what a
        restart or a card that was pulled out had cut off, and once a minute with what Steam wrote back."""
        from .manager.migrate import migrate_installs
        from .system.shortcuts import know_own_pictures
        drives, waiting, rounds = None, [], 0
        while True:
            try:
                now = [place["path"] for place in InstalledManager.get_all_anchor_dirs()]
                first, changed = drives is None, now != drives
                drives = now
                if changed:
                    SaveBackupManager.finish_restores()
                if changed or waiting:
                    waiting = StorageManager.repair_returned_games()
                if changed:  # a card that was out at the first start can have games from v1.6.1, too
                    know_own_pictures(InstalledManager.list_installed())
                if rounds % 6 == 0:
                    steam_session.settle()
                rounds += 1
                if first:
                    for package, changes in migrate_installs().items():
                        print(f"[FrameLoad] Updated {package}: {'; '.join(changes) or 'nothing to change'}")
                if changed:
                    Uninstaller.finish_uninstalls()
                if first:
                    SaveBackupManager.name_old_backups()
            except Exception as e:
                print(f"[FrameLoad] Could not look after the installed games: {e}")
            time.sleep(10)

    threading.Thread(target=look_after_installs, daemon=True, name="look-after-installs").start()
    if ignored_frameport_command():
        print(f"{YELLOW}[FrameLoad] config.json: porting.frameport_cli ({ignored_frameport_command()}) is not used any more. "
              f"If you set it yourself, rename it to porting.frameport_command.{RESET}")
    file_manager.clean_stale_uploads()
    if shutil.which("podman"):  # Lepton's containers run under rootless podman
        ensure_host_podman_fixes()
    clean_stale_staging()

    def record_missed_sessions() -> None:
        """Sessions that ended while FrameLoad was not running, and ones the headset's restart cut off."""
        from .manager.guard import installed_games, running_games
        try:
            games = installed_games()
            live = {g["package"] for g in running_games(games)}
            sessions.catch_up(games, live, boot=perf.boot_time())
        except Exception as e:
            print(f"[FrameLoad] Could not look at earlier game sessions: {e}")

    threading.Thread(target=record_missed_sessions, daemon=True, name="session-catch-up").start()

    def porting_maintenance() -> None:
        try:
            job = porting.background_maintenance()
            if job:
                print(f"[FrameLoad] Porting tools: {job['kind']} started in the background")
        except Exception as e:
            print(f"[FrameLoad] Porting maintenance skipped: {e}")
        # Again later: games are not ported while one runs, and FramePort updates are checked on their own clock.
        again = threading.Timer(1800.0, porting_maintenance)
        again.daemon = True
        again.start()

    # Give the dashboard and the network a moment after boot before downloading anything.
    timer = threading.Timer(30.0, porting_maintenance)
    timer.daemon = True
    timer.start()

    def keep_awake_loop() -> None:
        while True:
            try:
                power.KeepAwake.update(power.busy_reason(downloader) if keep_awake_while_busy() else "")
            except Exception as e:
                print(f"[FrameLoad] Keep-awake check failed: {e}")
            Config.get().save_held()  # the mirror that was turned off while the drive was full
            time.sleep(10)

    threading.Thread(target=keep_awake_loop, daemon=True, name="keep-awake").start()
    if os.path.exists("/proc/locks"):  # Linux: games run here
        FreezeGuard.start()

    print(f"{CYAN}============================================================{RESET}")
    print(f"🚀 {GREEN}FrameLoad Server running at http://{'127.0.0.1' if host == '0.0.0.0' else host}:{port}{RESET}")
    print(f"📱 Access directly on Steam Frame or over Wi-Fi from any browser")
    print(f"{CYAN}============================================================{RESET}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print(f"\n{YELLOW}Stopping FrameLoad server...{RESET}")
        server.server_close()


if __name__ == "__main__":
    run_server()
