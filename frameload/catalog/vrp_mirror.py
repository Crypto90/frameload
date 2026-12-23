"""VRP mirror, local caching, and catalog manager for FrameLoad."""
from __future__ import annotations

import base64
import glob
import json
import os
import shutil
import stat
import tempfile
import threading
import time
import urllib.request
from typing import Any, Callable, Dict, List, Optional

from ..config import Config, DATA_DIR, MIRROR_OFF, SettingsNotSaved, has_own_mirror, mirror_enabled
from ..system.fsutil import is_valid_package
from .app_sources import UnsafeAddressError, check_public_host, parse_repo_url
from .extractor import extract_archive, is_inside
from .models import CatalogGame
from . import vrsrc as _vrsrc

CATALOG_CACHE_FILE = os.path.join(DATA_DIR, "catalog_cache.json")
GAMELIST_FILE = os.path.join(DATA_DIR, "VRP-GameList.txt")
COVER_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp")
OFF_NOT_SAVED = ("This could not be saved: after a restart of FrameLoad the mirror is on again. If the drive is full, "
                 "free some space under Storage, and FrameLoad saves it by itself.")


def _is_plain_file(path: str) -> bool:
    """A regular file that is nothing else at the same time: no link, no second name of another file."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode) and st.st_nlink == 1


def _is_cover(name: str) -> bool:
    package, ext = os.path.splitext(name)
    return ext.lower() in COVER_EXTENSIONS and is_valid_package(package)


def _is_note(name: str) -> bool:
    return name.endswith(".txt") and not name.startswith(".") and name.isprintable()


def _decode_password(raw: str) -> str:
    """Mirror configs carry the password base64-encoded (VRP/vrSrc format) or as plain text."""
    if raw:
        try:
            candidate = base64.b64decode(raw + "==").decode("utf-8")
            if candidate.isprintable() and 4 <= len(candidate) <= len(raw):
                return candidate
        except Exception:
            pass
    return raw


class VrpMirror:
    def __init__(self) -> None:
        self.config = Config.get()
        self._lock = threading.RLock()  # the switch, the config and the list change together; before Config.lock
        # Empty while the mirror is off: no address to contact and no games to list.
        self.base_url: str = ""
        self.password: str = ""
        self.games: List[CatalogGame] = []
        self.games_by_id: Dict[str, CatalogGame] = {}
        self.games_by_pkg: Dict[str, CatalogGame] = {}
        if mirror_enabled():
            self.update_mirror_config()
            self.load_cache()

    def set_enabled(self, on: bool) -> str:
        """The player's switch (System > Mirror Manager). A mirror config they applied is kept while it is off.
        On raises SettingsNotSaved when it cannot be saved. Off always works; the answer is '', or what to tell the
        player when it holds only until FrameLoad restarts."""
        with self._lock:
            if not on:
                return self._turn_off()
            with Config.lock:
                if not has_own_mirror():
                    self._adopt_saved_config()
                self.config["mirrors"]["enabled"] = True
                self.config.save()
            self.update_mirror_config()
            self.load_cache()
            return ""

    def _turn_off(self, **settings: Any) -> str:
        """The mirror off, with these settings, and nothing of it left in memory. See set_enabled."""
        settings["enabled"] = False
        warning = ""
        with Config.lock:
            self.config["mirrors"].update(settings)
            try:
                self.config.save()
            except SettingsNotSaved:
                self.config.hold("mirrors", **settings)
                warning = OFF_NOT_SAVED
        self._forget()
        return warning

    def _forget(self) -> None:
        self.base_url = ""
        self.password = ""
        self.games = []
        self.games_by_id = {}
        self.games_by_pkg = {}

    def _adopt_saved_config(self) -> None:
        """A config the player applied earlier outlives a lost or reset config.json: it stays their own mirror,
        with its Remove button, instead of passing for FrameLoad's default."""
        try:
            with open(os.path.join(DATA_DIR, "vrp-public.json"), "r", encoding="utf-8") as f:
                saved = json.load(f)
            base_uri = saved["baseUri"].strip().rstrip("/")
            if base_uri:
                self.config["mirrors"]["custom_mirrors"] = [
                    {"base_uri": base_uri, "password": str(saved.get("password") or "")}]
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass

    def _show(self, games: List[CatalogGame], save: bool = False) -> bool:
        """Lists these games. Not while the mirror is off: a sync can still be running when it is turned off."""
        with self._lock:
            if not mirror_enabled():
                return False
            self.games = games
            self.games_by_id = {g.id: g for g in games}
            self.games_by_pkg = {g.package_name: g for g in games}
            if save:
                self.save_cache()
            return True

    def update_mirror_config(self) -> bool:
        """Fetches vrp-public.json or custom mirror config to get active baseUri and password."""
        if has_own_mirror():
            # The address the player chose or none: never FrameLoad's default mirror in its place.
            own = self.config["mirrors"]["custom_mirrors"]
            own = own[0] if isinstance(own, list) and isinstance(own[0], dict) else {}
            self.base_url = str(own.get("base_uri") or "").rstrip("/")
            self.password = _decode_password(str(own.get("password") or ""))
            return bool(self.base_url)

        urls = self.config["mirrors"].get("vrp_config_urls", [])

        # Check local vrp-public.json in FRAMELOAD_DIR first
        local_candidates = [
            os.path.join(os.path.dirname(DATA_DIR), "vrp-public.json"),
            os.path.join(os.path.dirname(__file__), "vrp-public.json"),
        ]
        for lpath in local_candidates:
            if os.path.isfile(lpath):
                try:
                    with open(lpath, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    base_uri = data.get("baseUri", "").rstrip("/")
                    b64_pw = data.get("password", "")
                    if base_uri:
                        self.base_url = base_uri
                        self.password = base64.b64decode(b64_pw).decode("utf-8", errors="replace") if b64_pw else ""
                        return True
                except Exception as e:
                    print(f"[FrameLoad] Error loading local mirror config from {lpath}: {e}")

        # Try remote config URLs
        for url in urls:
            if not url or not url.startswith("http"):
                continue
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "FrameLoad/1.0"})
                with urllib.request.urlopen(req, timeout=8) as resp:
                    if resp.status == 200:
                        content = resp.read().decode("utf-8").strip()
                        if content:
                            data = json.loads(content)
                            base_uri = data.get("baseUri", "").rstrip("/")
                            b64_pw = data.get("password", "")
                            if base_uri:
                                self.base_url = base_uri
                                self.password = base64.b64decode(b64_pw).decode("utf-8", errors="replace") if b64_pw else ""
                                return True
            except Exception as e:
                print(f"[FrameLoad] Mirror config check notice for {url}: {e}")

        return False

    def apply_mirror_config(self, config_data: dict) -> dict:
        """Apply a vrp-public.json config dict (baseUri + password). Applying one turns the mirror on.
        Accepts base64-encoded passwords (VRP/vrSrc format) or plain text. The address follows the same rule as the
        one of an added app source; a config that was applied before that rule stays as it is."""
        base_uri = config_data.get("baseUri") if isinstance(config_data, dict) else None
        if not isinstance(base_uri, str) or not base_uri.strip():
            return {"success": False, "error": "Missing baseUri in config"}
        raw_pw = str(config_data.get("password") or "").strip()
        try:
            base_uri = parse_repo_url(base_uri)[0]
            check_public_host(base_uri)
        except UnsafeAddressError:
            return {"success": False, "error": "The address in this config (baseUri) belongs to this headset or the local "
                                               "network. Only a mirror on the internet can be used."}
        except ValueError:
            return {"success": False, "error": "The address in this config (baseUri) has to start with https:// and belong "
                                               "to a server on the internet that can be found."}

        with self._lock:
            with Config.lock:
                self.config["mirrors"]["custom_mirrors"] = [{"base_uri": base_uri, "password": raw_pw}]
                self.config["mirrors"]["enabled"] = True
                self.config.save()  # raises on a full drive: then nothing has changed
            self.base_url = base_uri
            self.password = _decode_password(raw_pw)
            self.save_mirror_config(base_uri, raw_pw)
            if not self.games:  # it was off: the catalog synced earlier shows again
                self.load_cache()

        return {"success": True, "base_url": base_uri, "message": f"Mirror configured: {base_uri}"}

    def save_mirror_config(self, base_uri: str, password_b64: str) -> None:
        """Persist vrp-public.json to DATA_DIR for future sessions."""
        try:
            os.makedirs(DATA_DIR, exist_ok=True)
            config_path = os.path.join(DATA_DIR, "vrp-public.json")
            with open(config_path, "w", encoding="utf-8") as f:
                json.dump({"baseUri": base_uri, "password": password_b64}, f, indent=2)
        except OSError as e:
            print(f"[FrameLoad] Could not save mirror config: {e}")

    def clear_mirror_config(self) -> str:
        """Remove the player's mirror config and turn the mirror off. FrameLoad's default mirror does not
        take over: that needs the switch. Always works, and answers like set_enabled(False)."""
        with self._lock:
            # The config, the mirror's game list in every form a sync leaves it, and rclone's copy of the address.
            # Before the save: on a full drive this makes the room for it.
            self._remove_files(os.path.join(DATA_DIR, "vrp-public.json"), CATALOG_CACHE_FILE,
                               os.path.join(DATA_DIR, ".rclone", "vrsrc.conf"), *self._synced_files())
            return self._turn_off(custom_mirrors=[])

    @staticmethod
    def _synced_files() -> List[str]:
        """What a sync leaves on disk, a partly downloaded archive or an unpacked one (crash) included."""
        return [os.path.join(DATA_DIR, "GameList.txt"), GAMELIST_FILE,
                *glob.glob(os.path.join(glob.escape(DATA_DIR), "meta.7z*"))]

    @staticmethod
    def _remove_files(*paths: str) -> None:
        for path in paths:
            if os.path.isdir(path) and not os.path.islink(path):
                shutil.rmtree(path, ignore_errors=True)
                continue
            try:
                os.remove(path)
            except OSError:
                pass

    @classmethod
    def _drop_unfinished_syncs(cls) -> None:
        """What a sync that was cut off (a crash, an empty battery) left. A running one is only minutes old."""
        for path in glob.glob(os.path.join(glob.escape(DATA_DIR), "meta.7z*")):
            try:
                if time.time() - os.path.getmtime(path) > 3600:
                    cls._remove_files(path)
            except OSError:
                pass

    @staticmethod
    def _take_meta(folder: str) -> bool:
        """Takes the game list, the covers and the notes out of a sync's unpacked archive. The archive may hold
        anything, so only plain files with the names FrameLoad looks for go into DATA_DIR. False without a list."""
        game_list = next((path for path in (os.path.join(folder, "GameList.txt"), os.path.join(folder, "VRP-GameList.txt"))
                          if _is_plain_file(path)), None)
        found = [(game_list, os.path.join(DATA_DIR, "GameList.txt")), (game_list, GAMELIST_FILE)] if game_list else []
        for sub, wanted in ((".meta/thumbnails", _is_cover), (".meta/notes", _is_note)):
            source, target = os.path.join(folder, sub), os.path.join(DATA_DIR, sub)
            if not os.path.isdir(source) or not is_inside(source, folder):
                continue
            os.makedirs(target, exist_ok=True)
            if is_inside(target, DATA_DIR):
                found += [(os.path.join(source, name), os.path.join(target, name)) for name in os.listdir(source)
                          if wanted(name) and _is_plain_file(os.path.join(source, name))]
        try:
            for source, target in found:
                fresh = f"{source}.new"  # still in the sync's folder: a link in the target's place is replaced, not followed
                shutil.copyfile(source, fresh)
                os.replace(fresh, target)
        except OSError as e:  # e.g. a full drive
            print(f"[FrameLoad] Could not keep everything the mirror's list came with: {e}")
        return bool(game_list)

    def test_mirror_connection(self) -> dict:
        """Test connectivity to the configured mirror using rclone."""
        if not mirror_enabled():
            return {"success": False, "error": MIRROR_OFF}
        if not self.base_url:
            return {"success": False, "error": "No mirror configured"}
        return _vrsrc.test_connection(self.base_url, self.password)

    def install_rclone(self, status_cb: Optional[Callable[[str], None]] = None) -> bool:
        """Install rclone to the FrameLoad bin directory."""
        return _vrsrc.install_rclone(status_cb)

    def load_bundled_catalog(self, merge: bool = False) -> bool:
        """Removed: Bundled catalog is no longer supported."""
        return False

    def load_cache(self) -> None:
        """Loads catalog cache from disk, local VRP-GameList.txt, or bundled catalog."""
        # 1. Try saved catalog cache
        if os.path.isfile(CATALOG_CACHE_FILE):
            try:
                with open(CATALOG_CACHE_FILE, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if raw and isinstance(raw, list) and len(raw) > 0:
                    games = []
                    for item in raw:
                        g = CatalogGame(
                            name=item["name"],
                            release_name=item["release_name"],
                            package_name=item["package_name"],
                            version_code=str(item.get("version_code", "")),
                            last_updated=item.get("last_updated", ""),
                            size_bytes=int(item.get("size_bytes", 0)),
                            id=item.get("id", ""),
                            thumbnail_url=item.get("thumbnail_url", ""),
                            kind=item.get("kind", "quest"),
                            downloads=int(item.get("downloads", 0)),
                            rating=float(item.get("rating", 0.0)),
                            rating_count=int(item.get("rating_count", 0)),
                            notes=item.get("notes", ""),
                        )
                        games.append(g)
                    self._show(games)
                    if len(games) >= 50:
                        return
            except Exception as e:
                print(f"[FrameLoad] Error loading catalog cache: {e}")

        # 2. Try VRP-GameList.txt / GameList.txt if present
        if self.parse_gamelist_file():
            if len(self.games) >= 50:
                return

    def sync_catalog(self, status_callback: Optional[Callable[[str], None]] = None) -> bool:
        """Synchronizes catalog from online endpoints or GitHub raw updates with graceful fallback."""
        if not mirror_enabled():
            if status_callback:
                status_callback(MIRROR_OFF)
            return False
        if status_callback:
            status_callback("Connecting to catalog service...")
        base_url, password = self.base_url, self.password

        def ended() -> bool:  # turned off, or another mirror applied, while this was running
            return not mirror_enabled() or self.base_url != base_url

        # 0. Try vrSrc mirror via rclone if configured (meta.7z with game list)
        if self.base_url:
            if not _vrsrc.rclone_available():
                if status_callback:
                    status_callback("Installing rclone for mirror access...")
                _vrsrc.install_rclone(status_callback)

            if _vrsrc.rclone_available():
                self._drop_unfinished_syncs()
                with tempfile.TemporaryDirectory(prefix="meta.7z-", dir=DATA_DIR, ignore_cleanup_errors=True) as folder:
                    meta_archive, unpacked = os.path.join(folder, "meta.7z"), os.path.join(folder, "files")
                    os.mkdir(unpacked)
                    if (_vrsrc.fetch_meta_archive(base_url, password, meta_archive, status_callback, cancel_check=ended)
                            and not ended()):
                        try:
                            extract_archive(meta_archive, unpacked, password=password)
                        except Exception as e:
                            print(f"[FrameLoad] meta.7z extract notice: {e}")

                        with self._lock:  # the switch waits until this list is either shown or dropped
                            if not ended() and self._take_meta(unpacked) and self.parse_gamelist_file():
                                if status_callback:
                                    status_callback(f"Catalog synced from vrSrc mirror! {len(self.games)} titles.")
                                return True

        if ended():
            if status_callback:
                status_callback("The mirror was changed during the sync. Sync the catalog again."
                                if mirror_enabled() else MIRROR_OFF)
            return False

        # 1. Check online raw JSON catalog endpoints (GitHub updates or custom catalog URL)
        remote_json_urls: List[str] = []
        custom_catalog = self.config["mirrors"].get("catalog_url")
        if custom_catalog:
            remote_json_urls.append(custom_catalog)

        for json_url in remote_json_urls:
            try:
                if status_callback:
                    status_callback(f"Checking updates from {json_url}...")
                req = urllib.request.Request(json_url, headers={"User-Agent": "FrameLoad/1.0"})
                with urllib.request.urlopen(req, timeout=10) as resp:
                    if resp.status == 200:
                        raw = json.loads(resp.read().decode("utf-8"))
                        if isinstance(raw, list) and len(raw) > 0:
                            new_games = []
                            for item in raw:
                                g = CatalogGame(
                                    name=item["name"],
                                    release_name=item["release_name"],
                                    package_name=item["package_name"],
                                    version_code=str(item.get("version_code", "1")),
                                    last_updated=item.get("last_updated", ""),
                                    size_bytes=int(item.get("size_bytes", 0)),
                                    id=item.get("id", ""),
                                    thumbnail_url=item.get("thumbnail_url", ""),
                                    kind=item.get("kind", "quest"),
                                    downloads=int(item.get("downloads", 0)),
                                    rating=float(item.get("rating", 0.0)),
                                    rating_count=int(item.get("rating_count", 0)),
                                    notes=item.get("notes", ""),
                                )
                                new_games.append(g)
                            if new_games and self._show(new_games, save=True):
                                if status_callback:
                                    status_callback(f"Catalog updated from remote! {len(self.games)} titles available.")
                                return True
            except Exception as e:
                print(f"[FrameLoad] Catalog remote JSON fetch notice for {json_url}: {e}")

        # 2. Check local VRP-GameList.txt / GameList.txt
        if self.parse_gamelist_file():
            self.load_bundled_catalog(merge=True)
            if status_callback:
                status_callback(f"Catalog refreshed from local GameList ({len(self.games)} titles).")
            return True

        if len(self.games) > 0:
            if status_callback:
                status_callback(f"Active catalog refreshed ({len(self.games)} titles available).")
            return True

        return False

    def parse_gamelist_file(self, filepath: Optional[str] = None) -> bool:
        target_path = filepath
        if not target_path or not os.path.isfile(target_path):
            candidates = [
                os.path.join(DATA_DIR, "GameList.txt"),
                os.path.join(DATA_DIR, "VRP-GameList.txt"),
                GAMELIST_FILE,
                os.path.join(os.path.dirname(DATA_DIR), "GameList.txt"),
                os.path.join(os.path.dirname(DATA_DIR), "VRP-GameList.txt"),
            ]
            for c in candidates:
                if os.path.isfile(c):
                    target_path = c
                    break

        if not target_path or not os.path.isfile(target_path):
            return False

        new_games = []
        try:
            with open(target_path, "r", encoding="utf-8-sig", errors="replace") as f:
                lines = f.readlines()

            # Skip header if present
            if lines and ";" in lines[0] and "Name" in lines[0]:
                lines = lines[1:]

            for line in lines:
                parts = line.strip().split(";")
                if len(parts) >= 6:
                    name = parts[0].strip()
                    release_name = parts[1].strip()
                    pkg_name = parts[2].strip()
                    version_code = parts[3].strip()
                    last_updated = parts[4].strip()
                    try:
                        size_mb = float(parts[5].strip())
                        size_bytes = int(size_mb * 1024 * 1024)
                    except ValueError:
                        size_bytes = 0

                    downloads = 0
                    if len(parts) > 6 and parts[6].strip():
                        try:
                            downloads = int(float(parts[6].strip()))
                        except ValueError:
                            downloads = 0

                    rating = 0.0
                    if len(parts) > 7 and parts[7].strip():
                        try:
                            rating = float(parts[7].strip())
                        except ValueError:
                            rating = 0.0

                    rating_count = 0
                    if len(parts) > 8 and parts[8].strip():
                        try:
                            rating_count = int(parts[8].strip())
                        except ValueError:
                            rating_count = 0

                    thumb_url = f"/api/thumbnail/{pkg_name}"

                    game = CatalogGame(
                        name=name,
                        release_name=release_name,
                        package_name=pkg_name,
                        version_code=version_code,
                        last_updated=last_updated,
                        size_bytes=size_bytes,
                        thumbnail_url=thumb_url,
                        kind="quest",
                        downloads=downloads,
                        rating=rating,
                        rating_count=rating_count,
                    )
                    new_games.append(game)

            if new_games:
                return self._show(new_games, save=True)
        except Exception as e:
            print(f"[FrameLoad] Error parsing {target_path}: {e}")

        return False

    def get_game_notes(self, identifier: str) -> str:
        """Returns release notes / instructions from .meta/notes if available."""
        if not identifier:
            return ""
        game = self.games_by_id.get(identifier) or self.games_by_pkg.get(identifier)
        rel_name = game.release_name if game else identifier
        safe_rel = os.path.basename(rel_name.strip())
        notes_candidates = [
            os.path.join(DATA_DIR, ".meta/notes", f"{safe_rel}.txt"),
            os.path.join(DATA_DIR, ".meta/notes", safe_rel),
        ]
        for nc in notes_candidates:
            if os.path.isfile(nc):
                try:
                    with open(nc, "r", encoding="utf-8", errors="replace") as f:
                        return f.read().strip()
                except OSError:
                    pass
        return ""

    def save_cache(self) -> None:
        try:
            os.makedirs(DATA_DIR, exist_ok=True)
            data = [g.to_dict() for g in self.games]
            with open(CATALOG_CACHE_FILE, "w", encoding="utf-8") as f:
                json.dump(data, f)
        except OSError as e:
            print(f"[FrameLoad] Error saving catalog cache: {e}")

    def search(
        self,
        query: str = "",
        sort_by: str = "date",
        sort_order: str = "desc",
        page: int = 1,
        per_page: int = 36
    ) -> Dict[str, Any]:
        """Search, filter, and paginate the game catalog."""
        results = list(self.games)

        if query:
            tokens = [t.strip().lower() for t in query.split() if t.strip()]
            if tokens:
                results = [
                    g for g in results
                    if all(t in g.name.lower() or t in g.package_name.lower() or t in g.release_name.lower() for t in tokens)
                ]

        # Sorting
        if sort_by in ("downloads", "popularity"):
            results.sort(key=lambda g: getattr(g, "downloads", 0) or 0, reverse=(sort_order == "desc"))
        elif sort_by in ("rating", "score"):
            results.sort(key=lambda g: getattr(g, "rating", 0.0) or 0.0, reverse=(sort_order == "desc"))
        elif sort_by == "name":
            results.sort(key=lambda g: g.name.lower(), reverse=(sort_order == "desc"))
        elif sort_by == "size":
            results.sort(key=lambda g: g.size_bytes, reverse=(sort_order == "desc"))
        elif sort_by == "date":
            results.sort(key=lambda g: g.last_updated, reverse=(sort_order == "desc"))

        total_count = len(results)
        total_pages = max(1, (total_count + per_page - 1) // per_page)
        page = max(1, min(page, total_pages))
        start_idx = (page - 1) * per_page
        end_idx = start_idx + per_page
        page_items = results[start_idx:end_idx]

        return {
            "items": [g.to_dict() for g in page_items],
            "total_count": total_count,
            "page": page,
            "total_pages": total_pages,
            "per_page": per_page
        }

    def get_game(self, game_id: str) -> Optional[CatalogGame]:
        return self.games_by_id.get(game_id)
