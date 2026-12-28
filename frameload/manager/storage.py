"""Steam-style Storage Manager for FrameLoad.
Provides drive telemetry, per-game disk breakdown, segmented usage visualizer,
cache cleanup, and batch uninstallation.
"""
from __future__ import annotations

import contextlib
import glob
import json
import os
import re
import shlex
import shutil
import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional

from ..config import ANCHOR_DIR, BACKUP_DIR, CACHE_DIR, HOME, Config
from ..manager.installed import InstalledManager, away, former_places, is_a_rest, read_record, require_drive
from ..manager.uninstaller import Uninstaller
from ..system import fsutil

# Room a drive must have beyond a game's own size before the game is moved onto it.
MOVE_HEADROOM = 100 * 1024 * 1024
STOP_WAIT = 20.0  # seconds a move waits for the launcher of the game it has just stopped
MOVING = "FrameLoad was moving this game to another drive at that moment. Start it again when it is done."

# What move_game() tells about itself about every second: step ("copying", "saving", "checking", "deleting"), bytes written, of how many
Report = Callable[[str, int, int], None]


def format_size(size_bytes: int | float) -> str:
    """Formats bytes into human readable binary units matching Steam's UI."""
    size = float(size_bytes)
    if size < 1024:
        return f"{int(size)} B"
    elif size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    elif size < 1024 * 1024 * 1024:
        return f"{size / (1024 * 1024):.2f} MB"
    elif size < 1024 * 1024 * 1024 * 1024:
        return f"{size / (1024 * 1024 * 1024):.2f} GB"
    else:
        return f"{size / (1024 * 1024 * 1024 * 1024):.2f} TB"


def get_dir_size(path: str) -> int:
    """Recursively computes directory size in bytes without loading everything into memory."""
    total = 0
    if not os.path.exists(path):
        return 0
    if os.path.isfile(path):
        try:
            return os.path.getsize(path)
        except OSError:
            return 0

    try:
        with os.scandir(path) as it:
            for entry in it:
                try:
                    if entry.is_file(follow_symlinks=False):
                        total += entry.stat(follow_symlinks=False).st_size
                    elif entry.is_dir(follow_symlinks=False):
                        total += get_dir_size(entry.path)
                except OSError:
                    continue
    except OSError:
        pass
    return total


def real_size(folder: str) -> int:
    """get_dir_size() with the private saves in a game's folder, which only its container can read."""
    return fsutil.folder_sizes([folder]).get(folder, {}).get("") or get_dir_size(folder)


# Drives a person would pick: the internal storage the home folder is on, microSD cards and USB
# drives. The Frame's UFS storage appears as /dev/sd* with many system partitions, so the device
# name says nothing; which bus a disk hangs on (sysfs) does.
DRIVE_FILESYSTEMS = {"ext4", "ext3", "btrfs", "f2fs", "xfs", "vfat", "exfat", "ntfs", "ntfs3", "fuseblk"}


def _read_text(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except OSError:
        return ""


def classify_disk(dev_node: str, sys_root: str = "/sys") -> str:
    """'sd' for a microSD card, 'usb' for a USB drive, '' for internal storage or anything unknown."""
    if not dev_node.startswith("/dev/"):
        return ""
    name = os.path.basename(os.path.realpath(dev_node))
    block = os.path.join(sys_root, "class", "block", name)
    if not os.path.exists(block):
        return ""
    real = os.path.realpath(block)
    disk = os.path.dirname(real) if os.path.exists(os.path.join(real, "partition")) else real
    if "/usb" in disk.replace(os.sep, "/"):
        return "usb"
    if os.path.basename(disk).startswith("mmcblk"):
        # The SD slot's host reports SD; soldered eMMC storage reports MMC.
        return "sd" if _read_text(os.path.join(disk, "device", "type")) == "SD" else ""
    return "usb" if _read_text(os.path.join(disk, "removable")) == "1" else ""


def external_mounts(mounts_file: str = "/proc/mounts", sys_root: str = "/sys") -> List[Dict[str, str]]:
    """microSD cards and USB drives that are mounted, one entry per drive."""
    found: List[Dict[str, str]] = []
    seen = set()
    try:
        with open(mounts_file, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
    except OSError:
        return found
    for line in lines:
        parts = line.split()
        if len(parts) < 3:
            continue
        dev_node, mount_point, fs_type = parts[0], parts[1].replace("\\040", " "), parts[2]
        if fs_type not in DRIVE_FILESYSTEMS or dev_node in seen:
            continue  # a drive mounted twice (bind mounts, btrfs subvolumes) is listed once
        kind = classify_disk(dev_node, sys_root)
        if kind:
            seen.add(dev_node)
            found.append({"path": mount_point, "dev_node": dev_node, "fs_type": fs_type, "kind": kind})
    return found


def default_device_id() -> str:
    try:
        from ..config import Config
        return Config.get().get("storage", {}).get("default_device_id") or "internal"
    except Exception:
        return "internal"


class StorageManager:
    @staticmethod
    def get_devices() -> List[Dict[str, Any]]:
        """Detects internal storage and mounted external/MicroSD media."""
        devices = []
        seen_mounts = set()

        # 1. Primary Internal Storage (Home directory / SteamOS)
        try:
            home_usage = shutil.disk_usage(HOME)
            devices.append({
                "id": "internal",
                "name": "Internal Storage (Home)",
                "label": "SteamOS Internal SSD",
                "path": HOME,
                "is_default": True,
                "is_external": False,
                "is_sd_card": False,
                "device_type": "internal",
                "has_quest_anchor": os.path.isdir(ANCHOR_DIR),
                "total_bytes": home_usage.total,
                "free_bytes": home_usage.free,
                "used_bytes": home_usage.used,
                "free_formatted": format_size(home_usage.free),
                "total_formatted": format_size(home_usage.total),
                "used_formatted": format_size(home_usage.used),
                "percent_used": round((home_usage.used / home_usage.total) * 100, 1) if home_usage.total else 0,
            })
            seen_mounts.add(os.path.realpath(HOME))
        except OSError:
            pass

        candidate_mounts: List[Dict[str, Any]] = []

        # 2. microSD cards and USB drives
        if os.path.isdir("/sys/class/block"):
            for m in external_mounts():
                candidate_mounts.append({"path": m["path"], "dev_node": m["dev_node"], "fs_type": m["fs_type"],
                                         "is_sd": m["kind"] == "sd"})
        elif os.path.isdir("/run/media"):
            # No sysfs (a container): what SteamOS mounts for removable media lives here.
            for root in ("/run/media", f"/run/media/{os.getenv('USER', 'deck')}"):
                try:
                    for entry in os.scandir(root):
                        if entry.is_dir(follow_symlinks=False) and os.path.ismount(entry.path):
                            candidate_mounts.append({"path": entry.path, "dev_node": "", "fs_type": "",
                                                     "is_sd": "mmc" in entry.name.lower()})
                except OSError:
                    continue

        # 4. Custom paths from config
        try:
            from ..config import Config
            cfg = Config.get()
            for custom_path in cfg.get("storage", {}).get("custom_paths", []):
                if os.path.isdir(custom_path):
                    candidate_mounts.append({
                        "path": custom_path,
                        "dev_node": "",
                        "fs_type": "",
                        "is_sd": False
                    })
        except Exception:
            pass

        mounts = fsutil.mount_filesystems()

        # Deduplicate candidate mounts
        for c in candidate_mounts:
            p = c["path"]
            try:
                rp = os.path.realpath(p)
            except OSError:
                rp = p
            if rp in seen_mounts or p in seen_mounts or p.startswith("/Volumes/Macintosh"):
                continue
            try:
                usage = shutil.disk_usage(p)
                # Filter out virtual filesystems with tiny storage (< 100MB)
                if usage.total < 100 * 1024 * 1024:
                    continue

                name = os.path.basename(p.rstrip("/"))
                is_sd = bool(c.get("is_sd"))
                dev_type = "microsd" if is_sd else "usb"
                label = "microSD Card ({0})".format(name) if is_sd else f"USB Drive ({name})"
                dev_id = f"ext_{name.replace(' ', '_').replace('-', '_')}"

                # Check if Steam library or quest-frame folder exists
                has_steam_lib = any(os.path.isdir(os.path.join(p, d)) for d in ("steamapps", "SteamLibrary"))
                has_quest = os.path.isdir(os.path.join(p, "quest-frame"))

                devices.append({
                    "id": dev_id,
                    "name": label,
                    "label": name,
                    "path": p,
                    "is_default": False,
                    "is_external": True,
                    "is_sd_card": is_sd,
                    "device_type": dev_type,
                    "filesystem": c.get("fs_type") or fsutil.filesystem_of(p, mounts),
                    # FAT, exFAT and NTFS cannot hold Lepton data (no Unix owners, permissions, symlinks)
                    "supports_lepton": fsutil.supports_lepton(c.get("fs_type") or fsutil.filesystem_of(p, mounts)),
                    "is_steam_library": has_steam_lib,
                    "has_quest_anchor": has_quest,
                    "total_bytes": usage.total,
                    "free_bytes": usage.free,
                    "used_bytes": usage.used,
                    "free_formatted": format_size(usage.free),
                    "total_formatted": format_size(usage.total),
                    "used_formatted": format_size(usage.used),
                    "percent_used": round((usage.used / usage.total) * 100, 1) if usage.total else 0,
                })
                seen_mounts.add(rp)
                seen_mounts.add(p)
            except OSError:
                continue

        # The drive new games go to: the one chosen as default while it is connected, else internal.
        wanted = default_device_id()
        if not any(d["id"] == wanted for d in devices):
            wanted = "internal"
        for d in devices:
            d["is_default"] = d["id"] == wanted
        return devices

    @staticmethod
    def set_default_device(device_id: str) -> Dict[str, Any]:
        dev = next((d for d in StorageManager.get_devices() if d["id"] == device_id), None)
        if not dev:
            return {"success": False, "error": "That drive is not connected."}
        if not dev.get("supports_lepton", True):
            return {"success": False, "error": f"{dev['name']} cannot hold games ({dev.get('filesystem')})."}
        from ..config import Config
        cfg = Config.get()
        cfg.raw.setdefault("storage", {})["default_device_id"] = device_id
        cfg.save()
        return {"success": True, "device_id": device_id}

    @staticmethod
    def resolve_anchor(device_id: Optional[str] = None) -> str:
        """The quest-frame folder on a drive. A drive that is missing or unusable is an error,
        never a silent switch to internal storage."""
        if not device_id or device_id == "internal":
            os.makedirs(ANCHOR_DIR, exist_ok=True)
            return ANCHOR_DIR

        dev = next((d for d in StorageManager.get_devices() if d["id"] == device_id), None)
        if dev and dev.get("is_external"):
            if not dev.get("supports_lepton", True):
                filesystem = dev.get("filesystem") or "an unsupported type"
                raise OSError(f"{dev['name']} is formatted as {filesystem}. "
                              "Games need a Linux filesystem; format the card in SteamOS (ext4) to use it.")
            anchor = os.path.join(dev["path"], "quest-frame")
            os.makedirs(anchor, exist_ok=True)
            return anchor

        found = StorageManager.find_drive(device_id)
        if found == device_id:
            raise FileNotFoundError(f"Storage drive '{device_id}' is not connected.")
        return StorageManager.resolve_anchor(found)

    @staticmethod
    def find_drive(name: str) -> str:
        """The id of a drive given as its id or as its folder. A game in any other folder would never be found again,
        so that is an error, like a drive that is not connected; the message lists the ones there are."""
        devices = StorageManager.get_devices()
        if any(d["id"] == name for d in devices):
            return name
        if os.path.isabs(name):
            wanted = os.path.realpath(name)
            for d in devices:
                library = os.path.join(d["path"], "quest-frame") if d.get("is_external") else ANCHOR_DIR
                if wanted in (os.path.realpath(d["path"]), os.path.realpath(library)):
                    return d["id"]
        drives = ", ".join(f"{d['id']} ({d['name']})" for d in devices)
        if os.path.isdir(name):
            raise ValueError(f"{name} is not a drive FrameLoad looks for games on, so it would not find the game there. "
                             f"Choose one of these: {drives}.")
        raise FileNotFoundError(f"Storage drive '{name}' is not connected. Connected: {drives}.")

    @staticmethod
    def library_of(device_id: str) -> str:
        """Where the games on a connected drive are, on one that nothing can be installed on as well (resolve_anchor)."""
        dev = next((d for d in StorageManager.get_devices() if d["id"] == device_id), None)
        if not dev:
            raise FileNotFoundError(f"Storage drive '{device_id}' is not connected.")
        return os.path.join(dev["path"], "quest-frame") if dev.get("is_external") else ANCHOR_DIR

    @staticmethod
    def get_storage_overview(device_id: Optional[str] = None) -> Dict[str, Any]:
        """Calculates segmented storage telemetry matching Steam's storage manager."""
        devices = StorageManager.get_devices()
        active_dev = next((d for d in devices if d["id"] == device_id), None)
        if not active_dev and devices:
            active_dev = devices[0]

        total_bytes = active_dev["total_bytes"] if active_dev else 1
        free_bytes = active_dev["free_bytes"] if active_dev else 0
        used_bytes = active_dev["used_bytes"] if active_dev else 0

        # Scan installed games
        games_data = []
        games_total_bytes = 0
        saves_total_bytes = 0
        shaders_total_bytes = 0
        artwork_total_bytes = 0

        # Determine target anchor path for this drive
        # If internal: standard ANCHOR_DIR; If external: check if quest-frame exists on that drive
        target_anchor = ANCHOR_DIR
        if active_dev and active_dev.get("is_external"):
            ext_anchor = os.path.join(active_dev["path"], "quest-frame")
            if os.path.isdir(ext_anchor):
                target_anchor = ext_anchor
            else:
                target_anchor = ""

        if target_anchor and os.path.isdir(target_anchor):
            place = {"device_id": active_dev["id"] if active_dev else "internal",
                     "device_name": active_dev["name"] if active_dev else "Internal Storage",
                     "is_external": bool(active_dev and active_dev.get("is_external"))}
            libraries = InstalledManager.get_all_anchor_dirs()
            found = []
            for folder in sorted(glob.glob(os.path.join(glob.escape(target_anchor), "*/"))):
                dep_path = os.path.join(folder, "deployment.json")
                dep = (read_record(dep_path, place) if os.path.isfile(dep_path) else None) \
                    or StorageManager._without_record(os.path.dirname(dep_path))
                if dep:
                    found.append((os.path.dirname(dep_path), dep))
            measured = fsutil.folder_sizes([folder for folder, _ in found])  # all at once: it starts podman
            for anchor, dep in found:
                if away(dep) or InstalledManager.is_copy(dep, libraries):
                    dep.update(title="{0} (copy)".format(dep.get("title", dep["package"])), title_says_more=True)

                pkg = dep["package"]
                appid = dep.get("appid", 0)

                art_dir = os.path.join(anchor, "artwork")
                sizes = measured.get(anchor) or {"": get_dir_size(anchor)}

                def part(name: str) -> int:
                    return sizes.get(name, 0) if anchor in measured else get_dir_size(os.path.join(anchor, name))

                app_bytes, art_bytes = part("lepton-app"), part("artwork")
                data_bytes, shaders_bytes = part("lepton-data"), part("lepton-shaders")
                # Total size of the game installation directory, with the files directly in it (scripts, manifests)
                game_total = max(sizes[""], app_bytes + data_bytes + shaders_bytes + art_bytes)

                games_total_bytes += app_bytes
                saves_total_bytes += data_bytes
                shaders_total_bytes += shaders_bytes
                artwork_total_bytes += art_bytes

                # Format date
                install_time = dep.get("time", 0)
                time_str = "Installed recently"
                if install_time:
                    try:
                        time_str = time.strftime("%b %d, %Y", time.localtime(install_time))
                    except Exception:
                        pass

                games_data.append({
                    "package": pkg,
                    "title": dep.get("title", pkg),
                    "title_says_more": bool(dep.get("title_says_more")),  # not only a name: the page translates it
                    "appid": appid,
                    "anchor": anchor,
                    "kind": dep.get("kind", "quest"),
                    "is_vr": dep.get("is_vr", True),
                    "engine": dep.get("engine", "Unity"),
                    "total_bytes": game_total,
                    "total_formatted": format_size(game_total),
                    "app_bytes": app_bytes,
                    "app_formatted": format_size(app_bytes),
                    "saves_bytes": data_bytes,
                    "saves_formatted": format_size(data_bytes),
                    "shaders_bytes": shaders_bytes,
                    "shaders_formatted": format_size(shaders_bytes),
                    "artwork_bytes": art_bytes,
                    "artwork_formatted": format_size(art_bytes),
                    "installed_time": install_time,
                    "installed_formatted": time_str,
                    "thumbnail_url": f"/api/installed/artwork/{pkg}" if os.path.isdir(art_dir) else f"/api/thumbnail/{pkg}",
                })

        # Sort games by total_bytes descending by default (matching Steam's default)
        games_data.sort(key=lambda g: g["total_bytes"], reverse=True)

        # Cache calculation
        cache_bytes = backups_bytes = 0
        if active_dev and not active_dev.get("is_external"):
            backups_bytes = get_dir_size(BACKUP_DIR)
            cache_bytes = sum(get_dir_size(entry.path) for entry in StorageManager._download_entries())
        cache_file_count = 0
        if os.path.isdir(CACHE_DIR):
            try:
                cache_file_count = len([f for f in os.listdir(CACHE_DIR) if os.path.isfile(os.path.join(CACHE_DIR, f))])
            except OSError:
                pass

        # Calculate "Other" space (Steam, system, OS, non-VR files)
        tracked_used = games_total_bytes + saves_total_bytes + shaders_total_bytes + artwork_total_bytes + cache_bytes \
            + backups_bytes
        other_bytes = max(0, used_bytes - tracked_used)

        def pct(val: int) -> float:
            return round((val / total_bytes) * 100, 2) if total_bytes > 0 else 0.0

        return {
            "devices": devices,
            "active_device": active_dev,
            "anchor_dir": target_anchor,
            "breakdown": {
                "total_bytes": total_bytes,
                "total_formatted": format_size(total_bytes),
                "free_bytes": free_bytes,
                "free_formatted": format_size(free_bytes),
                "free_percent": pct(free_bytes),
                "used_bytes": used_bytes,
                "used_formatted": format_size(used_bytes),
                "used_percent": pct(used_bytes),
                "games_bytes": games_total_bytes,
                "games_formatted": format_size(games_total_bytes),
                "games_percent": pct(games_total_bytes),
                "saves_bytes": saves_total_bytes,
                "saves_formatted": format_size(saves_total_bytes),
                "saves_percent": pct(saves_total_bytes),
                "shaders_bytes": shaders_total_bytes,
                "shaders_formatted": format_size(shaders_total_bytes),
                "shaders_percent": pct(shaders_total_bytes),
                "cache_bytes": cache_bytes,
                "cache_formatted": format_size(cache_bytes),
                "cache_percent": pct(cache_bytes),
                "backups_bytes": backups_bytes,
                "backups_formatted": format_size(backups_bytes),
                "backups_percent": pct(backups_bytes),
                "other_bytes": other_bytes,
                "other_formatted": format_size(other_bytes),
                "other_percent": pct(other_bytes),
            },
            "games_count": len(games_data),
            "games": games_data,
            "cache": {
                "path": CACHE_DIR,
                "bytes": cache_bytes,
                "formatted": format_size(cache_bytes),
                "file_count": cache_file_count,
            }
        }

    @staticmethod
    def _without_record(folder: str) -> Optional[Dict[str, Any]]:
        """An app's folder that the library cannot show: an install that was cut off (an empty battery) left it, or its
        record is damaged. Its gigabytes are listed too, and can be uninstalled. None for any other folder, also one with
        another app's record, and for an app that is being installed right now."""
        package = os.path.basename(folder)
        if not fsutil.is_valid_package(package) or not (
                package.startswith(("win.", "linux.")) or os.path.isdir(os.path.join(folder, "lepton-app"))
                or os.path.isdir(os.path.join(folder, "lepton-data"))):
            return None
        with contextlib.suppress(OSError, ValueError, RecursionError):
            with open(os.path.join(folder, "deployment.json"), "r", encoding="utf-8") as f:
                if isinstance(json.load(f), dict):
                    return None
        try:
            with fsutil.game_change(package, "looked at"):
                pass
        except fsutil.GameBusy:
            return None
        saves = fsutil.tree_stats(os.path.join(folder, "lepton-data"))[0]
        return {"package": package, "anchor": folder, "time": os.path.getmtime(folder), "title_says_more": True,
                "title": f"{package} (not in the library, may hold saves)" if saves else f"{package} (unfinished install)"}

    @staticmethod
    def batch_uninstall(packages: List[str], keep_saves: bool = False, device_id: str = "") -> Dict[str, Any]:
        """Uninstalls multiple games sequentially and tracks total reclaimed storage. device_id: the drive whose
        games these are; a copy on it does not cost the game on another drive."""
        reclaimed_total = 0
        results = []
        libraries = {p["device_id"]: p["path"] for p in InstalledManager.get_all_anchor_dirs()} if device_id else {}

        for pkg in packages:
            # Measure folder size before deletion, on whichever drive the game is
            anchor = os.path.join(libraries[device_id], pkg) if device_id in libraries else \
                (InstalledManager.get_game(pkg) or {}).get("anchor", "")
            pkg_size = real_size(anchor) if anchor else 0

            try:
                res = Uninstaller.uninstall(pkg, keep_saves=keep_saves, device_id=device_id)
            except Exception as e:
                res = {"success": False, "error": str(e)}
            # A game whose save backup failed is still installed: it reclaimed nothing.
            ok = bool(res.get("success"))
            if ok:
                reclaimed_total += pkg_size
            results.append({
                "package": pkg,
                "title": res.get("title", pkg),
                "success": ok,
                "error": "" if ok else res.get("error") or "Not uninstalled",
                "backup_failed": bool(res.get("backup_failed")),
                "warning": res.get("warning", ""),
                "reclaimed_bytes": pkg_size if ok else 0,
                "reclaimed_formatted": format_size(pkg_size if ok else 0),
            })

        return {
            "success": True,
            "uninstalled_count": sum(1 for r in results if r["success"]),
            "total_requested": len(packages),
            "reclaimed_bytes": reclaimed_total,
            "reclaimed_formatted": format_size(reclaimed_total),
            "results": results,
        }

    @staticmethod
    def _download_entries() -> List["os.DirEntry[str]"]:
        """Downloads and unpacked releases, which are kept until they are installed."""
        from ..catalog import downloader
        entries: List["os.DirEntry[str]"] = []
        for folder in (CACHE_DIR, os.path.join(downloader.DATA_DIR, downloader.RELEASES_DIR)):
            with contextlib.suppress(OSError):
                entries += os.scandir(folder)
        return entries + StorageManager._old_releases(downloader.DATA_DIR)

    @staticmethod
    def _old_releases(folder: str) -> List["os.DirEntry[str]"]:
        """Releases that versions up to v1.6.0 unpacked right into the data folder and left there when the install
        failed. Not while a game may still get its missing files from one (migrate.py), and not when the player has
        releases unpacked only: then they are what was asked for."""
        from .migrate import is_old_release, needs_migration
        found: List["os.DirEntry[str]"] = []
        with contextlib.suppress(OSError):
            found = [e for e in os.scandir(folder) if is_old_release(e.name) and e.is_dir(follow_symlinks=False)]
        if not found or not Config.get()["download"].get("auto_install_on_download", True) \
                or any(needs_migration(game["package"]) for game in InstalledManager.list_installed()):
            return []
        return found

    @staticmethod
    def clean_cache(clear_downloads: bool = True, clear_shaders: bool = False) -> Dict[str, Any]:
        """Clears temporary downloaded archives and optionally resets shader caches."""
        reclaimed_bytes = 0
        cleaned_files = 0

        # 1. Clean downloads / cache directory, except what a running download or port is using
        busy = set()
        try:
            from ..catalog.downloader import ACTIVE_STATES, Downloader, folder_name
            # ready_to_install: with automatic installs off, the files are what the player wanted
            busy = {folder_name(t.folder) for t in list(Downloader.get().tasks.values())
                    if t.status in (*ACTIVE_STATES, "ready_to_install")}
            from ..installer import porting
            if porting.PortingJobs.active():
                busy |= {"port-source", "ported"}
        except Exception:
            pass
        for entry in StorageManager._download_entries() if clear_downloads else ():
            if entry.name in busy:
                continue
            try:
                if entry.is_file(follow_symlinks=False):
                    sz = entry.stat().st_size
                    os.remove(entry.path)
                elif entry.is_dir(follow_symlinks=False) and not fsutil.is_in_use(entry.path):
                    sz = get_dir_size(entry.path)
                    shutil.rmtree(entry.path, ignore_errors=True)
                else:
                    continue
                reclaimed_bytes += sz
                cleaned_files += 1
            except OSError:
                continue

        # 2. Clean the shader caches of installed games, on every drive (Lepton's containers own the files)
        if clear_shaders:
            seen = set()
            for game in InstalledManager.list_installed():
                if os.path.basename(os.path.normpath(game["base"])) != game["package"]:
                    continue  # every install keeps its files in a folder of its own name
                shader_dir = os.path.join(game["base"], "lepton-shaders")
                real = os.path.realpath(shader_dir)
                if real in seen or not os.path.isdir(shader_dir):
                    continue
                seen.add(real)
                sz = real_size(shader_dir)
                try:
                    if fsutil.remove_tree(shader_dir):
                        reclaimed_bytes += sz
                        cleaned_files += 1
                    os.makedirs(shader_dir, exist_ok=True)
                except OSError:
                    pass

        return {
            "success": True,
            "reclaimed_bytes": reclaimed_bytes,
            "reclaimed_formatted": format_size(reclaimed_bytes),
            "cleaned_files": cleaned_files,
        }

    @staticmethod
    def move_targets(package_name: str) -> Dict[str, Any]:
        """The drives a game can move to, for the dashboard's Move dialog: every connected drive except
        the one it is on, each with `unusable` saying why it cannot take the game (empty when it can).
        The space rule is move_game's: the game's folder plus MOVE_HEADROOM."""
        dep = InstalledManager.get_game(package_name)
        if not dep:
            raise FileNotFoundError(f"Game '{package_name}' is not installed.")
        current = dep.get("device_id", "internal")
        size = real_size(dep.get("anchor") or "")
        elsewhere = StorageManager._files_elsewhere(dep)
        targets = []
        for dev in StorageManager.get_devices():
            if dev["id"] == current:
                continue
            if elsewhere:
                reason = "Only FramePort can move this game"
            elif not dev.get("supports_lepton", True):
                reason = f"Cannot hold games ({dev['filesystem']})" if dev.get("filesystem") else "Cannot hold games (unsupported format)"
            elif dev.get("free_bytes", 0) < size + MOVE_HEADROOM:
                reason = "Not enough free space"
            else:
                reason = ""
            targets.append({**dev, "unusable": reason})
        return {
            "package": package_name,
            "title": dep.get("title", package_name),
            "device_id": current,
            "size_bytes": size,
            "size_formatted": format_size(size),
            "devices": targets,
        }

    @staticmethod
    def _files_elsewhere(dep: Dict[str, Any]) -> bool:
        """Whether a game's files are in another folder than its record and launcher: FramePort does that for
        games it puts on a card. Moving only the record's folder would lose the way to them."""
        base = dep.get("base") or dep.get("anchor") or ""
        return os.path.realpath(base) != os.path.realpath(dep.get("anchor") or base)

    @staticmethod
    def move_game(package_name: str, target_device_id: str,
                  report: Report = lambda step, written, total: None) -> Dict[str, Any]:
        """Moves an installed game between internal storage and MicroSD/external storage. One change to a game
        at a time: a second request gets fsutil.GameBusy. What report raises while the game is still being copied
        ends the move, with the game where it was."""
        with fsutil.game_change(package_name, "moved"):
            return StorageManager._move_game(package_name, target_device_id, report)

    @staticmethod
    def _move_game(package_name: str, target_device_id: str, report: Report) -> Dict[str, Any]:
        from ..installer import placing
        from ..system import power
        from . import sessions
        from .launcher import GameLauncher

        dep = InstalledManager.get_game(package_name)
        if not dep:
            raise FileNotFoundError(f"Game '{package_name}' is not installed.")
        title = dep.get("title", package_name)

        current_anchor = dep.get("anchor")
        if not current_anchor or not os.path.isdir(current_anchor):
            raise FileNotFoundError(f"Game directory not found at {current_anchor}")

        current_device_id = dep.get("device_id", "internal")
        if os.path.isabs(target_device_id):  # `frameload move` takes a drive's folder too
            target_device_id = StorageManager.find_drive(target_device_id)
        if away(dep) and current_device_id == target_device_id:
            StorageManager._repair(dep)  # the player's word that the other drive is gone (require_drive)
            return {"success": True, "message": f"{title} is in {current_anchor} from now on", "moved": False}
        require_drive(dep)
        if current_device_id == target_device_id:
            return {"success": True, "message": "Game is already on target device", "moved": False}
        if StorageManager._files_elsewhere(dep):
            raise RuntimeError(f"The files of {title} are in {dep['base']}, where FrameLoad did not put them, so it "
                               "cannot move them. Move the game with FramePort.")

        if os.path.islink(current_anchor):
            raise RuntimeError(f"The folder of {title} in the library is only a link to {os.path.realpath(current_anchor)}. "
                               "Move that folder yourself.")

        target_base = StorageManager.resolve_anchor(target_device_id)
        new_anchor = os.path.join(target_base, package_name)

        if os.path.abspath(current_anchor) == os.path.abspath(new_anchor):
            return {"success": True, "message": "Source and destination paths are identical", "moved": False}

        # What an earlier move that was cut off left behind
        for folder in {target_base, *(place["path"] for place in InstalledManager.get_all_anchor_dirs())}:
            fsutil.remove_left_copies(folder, package_name)

        # Never over something that is already there, unless it is this very game: a move that was cut off between its
        # last two steps leaves both folders whole.
        if os.path.exists(new_anchor):
            if os.listdir(new_anchor):
                files = fsutil.tree_files(current_anchor)
                if files is None or files != fsutil.tree_files(new_anchor) or not fsutil.remove_tree(
                        fsutil.set_aside(new_anchor)):
                    raise FileExistsError(f"{new_anchor} already holds files, which can be a copy of this game with "
                                          "newer saves. Rename that folder, then move the game again.")
            else:
                os.rmdir(new_anchor)

        # Check free disk space on target device
        game_size = real_size(current_anchor)
        target_mount = target_base
        for d in StorageManager.get_devices():
            if d["id"] == target_device_id:
                target_mount = d["path"]
                break
        try:
            free_space = shutil.disk_usage(target_mount).free
            if free_space < game_size + MOVE_HEADROOM:
                raise OSError(
                    f"Insufficient disk space on destination. Free: {format_size(free_space)}, Required: {format_size(game_size + MOVE_HEADROOM)}"
                )
        except OSError as e:
            if "Insufficient" in str(e):
                raise

        # 1. Stop the game (noted first, so its session is not taken for a crash) and keep it from being started while
        #    its files are copied: what it saved then would be missing on the new drive.
        placing.require_closed(dep)
        stopped = placing.is_running(package_name)
        if stopped:
            sessions.mark_stop(package_name, "frameload", "move", "FrameLoad stopped it to move it to another drive.")
            GameLauncher.stop(package_name, by="")
        place = placing.Target(title, current_anchor, current_anchor, current_device_id, dep)

        def ready() -> None:
            # Launchers without that lock (Windows and Linux apps, FramePort's own) can have started meanwhile.
            if placing.is_running(package_name):
                raise placing.GameRunning(title, package_name)

        # 2. Move files to new anchor
        from .tuning import record_lock
        live = ("", "artwork", "lepton-app", f"lepton-data/external/Android/data/{package_name}/files")
        try:
            with power.busy("Moving {0}".format(title)), \
                    placing.launch_lock(place, package_name, MOVING, STOP_WAIT if stopped else placing.WAIT):
                left = fsutil.move_tree(current_anchor, new_anchor, live, record_lock(package_name),
                                        lambda step, written: report(step, min(written, game_size), game_size), ready)
                with contextlib.suppress(OSError):  # the copy of the lock file still says that the game is being moved
                    os.truncate(os.path.join(new_anchor, placing.LAUNCH_LOCK), 0)
        except placing.GameRunning:
            if stopped:
                sessions.clear_stop(package_name)
            raise

        # 3. Everything that names the folder. Cut off or failing here, repair_returned_games() goes on with it.
        try:
            StorageManager._settle_move(dep, new_anchor, target_device_id)
        except Exception as e:
            raise RuntimeError(f"{title} is in {new_anchor} now, but it could not be set up there: {e}. "
                               "Restart FrameLoad to try that again.") from e

        return {
            "success": True,
            "package": package_name,
            "title": title,
            "from_device": current_device_id,
            "to_device": target_device_id,
            "new_anchor": new_anchor,
            "bytes_moved": game_size,
            "moved": True,
            "warning": f"The game was moved, but its old copy could not be deleted completely: {left}" if left else "",
        }

    @staticmethod
    def _settle_move(dep: Dict[str, Any], new_anchor: str, device_id: str) -> None:
        """The launcher, the Steam shortcut and, last, the record of a game whose folder was just moved."""
        from ..installer.artwork import steam_icon
        from ..system import steam_session
        from ..system.shortcuts import move_shortcut, register_game_in_steam
        from .tuning import TuningManager, record_lock

        places, named = former_places(dep), [dep["anchor"], dep.get("moved_from")]
        drive = {"device_id": device_id, "device_name": "", "is_external": device_id != "internal"}
        with record_lock(dep["package"]):  # as it is by now: settings can be saved during the whole move
            dep = read_record(os.path.join(new_anchor, "deployment.json"), drive) or dep
            dep.update(anchor=new_anchor, base=new_anchor, device_id=device_id)
            StorageManager._point_launcher(dep, named)
        title = dep.get("title", dep["package"])

        # The game's Steam shortcut moves with it: same id, pictures and launch options. The running
        # Steam still has the old path, so the game counts as new to it until Steam restarts.
        launch_script = os.path.join(new_anchor, "launch.sh")
        art_dir = os.path.join(new_anchor, "artwork")
        for place in places:  # written down first: what an earlier move the other way noted would undo this one
            steam_session.note_moved(os.path.join(place, "launch.sh"), launch_script, title)
            move_shortcut(os.path.join(place, "launch.sh"), launch_script, new_anchor)
        steam = register_game_in_steam(
            title=title,
            launch_script_path=launch_script,
            anchor_dir=new_anchor,
            icon_path=steam_icon(art_dir),
            artwork_dir=art_dir,
            is_vr=dep.get("is_vr", True),
            appid=dep.get("appid")
        )
        # A game whose shortcut was gone got a new one: its launcher has to use that id.
        ids = {u.get("appid") for u in (steam.get("users") or {}).values() if u.get("appid")}
        new_id = {"appid": next(iter(ids))} if len(ids) == 1 and dep.get("appid") not in ids else {}
        with record_lock(dep["package"]):
            was = dep.get("appid")
            dep = {**StorageManager._saved_since(dep, drive), **new_id}
            if new_id and dep.get("kind", "quest") in ("quest", "flat") and TuningManager.writes_launcher(dep):
                TuningManager.apply_tuning_to_game(dep["package"], dep=dep)
            elif new_id and os.path.isfile(launch_script):
                with open(launch_script, "r", encoding="utf-8", errors="surrogateescape") as f:
                    text = f.read()
                has = r"""\b(SteamAppId=["']?){}\b"""
                text = re.sub(has.format(was), rf"\g<1>{dep['appid']}", text)
                if was and not re.search(has.format(dep["appid"]), text):
                    new_id = {}  # it gets its id some other way, and names the container with it: the record stays right
                else:
                    StorageManager._write_launcher(launch_script, text)
            StorageManager._write_record(dep, drive, **new_id)

    @staticmethod
    def _saved_since(dep: Dict[str, Any], place: Dict[str, Any]) -> Dict[str, Any]:
        """The record on the drive now, with what dep says about where the game is."""
        now = read_record(os.path.join(dep["anchor"], "deployment.json"), place) or dep
        return {**now, **{k: dep[k] for k in ("anchor", "base", "device_id")}}

    @staticmethod
    def _write_record(dep: Dict[str, Any], place: Dict[str, Any], **changes: Any) -> None:
        """Writes where a game is into its record, once its launcher and Steam shortcut say so too. Everything else
        stays as it is on the drive: a setting may have been saved since dep was read."""
        from .tuning import record_lock
        with record_lock(dep["package"]):
            now = {**StorageManager._saved_since(dep, place), **changes}
            fsutil.write_json(os.path.join(dep["anchor"], "deployment.json"),
                              {k: v for k, v in now.items() if k not in ("device_name", "is_external", "moved_from")})

    @staticmethod
    def _point_launcher(dep: Dict[str, Any], places: List[Optional[str]]) -> None:
        """Makes launch.sh start the game in the folder it is in now. places: the folders it may still name.
        FrameLoad writes its own launchers for Lepton again; in every other one only the folder changes."""
        lepton = dep.get("kind", "quest") in ("quest", "flat")
        launch_script = os.path.join(dep["anchor"], "launch.sh")
        text = ""
        if os.path.isfile(launch_script) and not (lepton and dep.get("installed_by", "frameload") == "frameload"):
            with open(launch_script, "r", encoding="utf-8", errors="surrogateescape") as f:  # a file name in it can be any bytes
                text = f.read()
        old = next((q for q in map(shlex.quote, filter(None, places)) if q in text), "")
        if old:
            StorageManager._write_launcher(launch_script, text.replace(old, shlex.quote(dep["anchor"])))
        elif lepton:
            from .tuning import TuningManager
            TuningManager.apply_tuning_to_game(dep["package"], dep=dep)  # keeps the game's settings

    @staticmethod
    def _write_launcher(launch_script: str, text: str) -> None:
        with open(launch_script + ".tmp", "w", encoding="utf-8", errors="surrogateescape", newline="\n") as f:
            f.write(text)
        os.chmod(launch_script + ".tmp", 0o755)
        os.replace(launch_script + ".tmp", launch_script)  # one that is running keeps reading the old file

    @staticmethod
    def repair_returned_games() -> List[str]:
        """Puts right what still names the old folder of a game whose drive came back under another path (a card
        is SD1 while SD is taken, or got a new label): its record, its launcher and its Steam shortcut. The
        server runs it when it starts and when the drives change. Returns the games that have to wait, because
        they run or something else is being done to them."""
        waiting = []
        for place in InstalledManager.get_all_anchor_dirs():
            waiting += StorageManager._name_old_installs(place["path"])
            for dep_path in sorted(glob.glob(os.path.join(glob.escape(place["path"]), "*", "deployment.json"))):
                dep = read_record(dep_path, place)
                if not dep or not dep.get("moved_from") or away(dep):
                    continue
                try:
                    with fsutil.game_change(dep["package"], "set up in its new folder"):
                        dep = read_record(dep_path, place)
                        if not dep or not dep.get("moved_from"):
                            continue
                        if StorageManager._is_running(dep):
                            waiting.append(dep["package"])
                            continue
                        StorageManager._repair(dep)
                except fsutil.GameBusy:
                    waiting.append(os.path.basename(os.path.dirname(dep_path)))
                except Exception as e:
                    print(f"[FrameLoad] Could not set up {dep_path} after its drive changed: {e}")
        return waiting

    @staticmethod
    def ready_game(package_name: str) -> Optional[Dict[str, Any]]:
        """InstalledManager.get_game() for an action that needs the launcher and the Steam shortcut to be right: puts
        them right first where repair_returned_games() has not come by yet. Raises FileNotFoundError when the drive
        the game is on is not connected. Call it inside the game's game_change() only."""
        dep = InstalledManager.get_game(package_name)
        if not dep or not dep.get("moved_from"):
            return dep
        require_drive(dep)
        if not StorageManager._is_running(dep):
            try:
                StorageManager._repair(dep)
            except OSError as e:
                raise OSError(f"{dep.get('title', package_name)} is in {dep['anchor']} now, and could not be set up "
                              f"there: {e}.") from e
        return InstalledManager.get_game(package_name)

    @staticmethod
    def _repair(dep: Dict[str, Any]) -> None:
        from ..system import steam_session
        from ..system.shortcuts import move_shortcut

        old, anchor = dep["moved_from"], dep["anchor"]
        if old != anchor and os.path.exists(os.path.join(old, "deployment.json")):
            there = read_record(os.path.join(old, "deployment.json"), dep)
            if not there or not is_a_rest(there, dep):
                return  # the game is still there, with its shortcut: this one is a copy
            rest = fsutil.set_aside(old, "kept")
            if rest == old:
                return
            print(f"[FrameLoad] What an unfinished move left of {dep['package']} in {old} is in {rest} now. FrameLoad "
                  "does not use or delete it: delete that folder yourself once the game works and its saves are there.")
        launch_script = os.path.join(anchor, "launch.sh")
        places = former_places(dep)
        if away(dep) and os.path.basename(old) == dep["package"]:
            places.append(old)
        from .tuning import record_lock
        with record_lock(dep["package"]):
            dep = read_record(os.path.join(anchor, "deployment.json"), dep) or dep
            StorageManager._point_launcher(dep, [old, anchor])
        for place in places:
            old_script = os.path.join(place, "launch.sh")
            if place != anchor and move_shortcut(old_script, launch_script, anchor):
                steam_session.note_moved(old_script, launch_script, dep.get("title", dep["package"]))
        StorageManager._write_record(dep, dep)  # last: a repair that was cut off is done again
        print(f"[FrameLoad] {dep['package']} is in {anchor} now; its launcher and Steam shortcut say so too.")

    @staticmethod
    def _is_running(dep: Dict[str, Any]) -> bool:
        from ..installer.placing import runs
        return runs(dep)

    @staticmethod
    def _name_old_installs(library: str) -> List[str]:
        """FrameLoad up to v1.3.1 named a game after its APK file when it could not read the manifest
        ("Beat Saber v1.29"). No button takes such a name: the game gets the name of its package.
        Returns the games that have to wait."""
        from ..installer.apk_analysis import inspect_apk

        waiting = []
        for dep_path in sorted(glob.glob(os.path.join(glob.escape(library), "*", "deployment.json"))):
            folder = os.path.dirname(dep_path)
            name = os.path.basename(folder)
            if fsutil.is_valid_package(name) or os.path.islink(folder):
                continue
            try:
                with open(dep_path, "r", encoding="utf-8") as f:
                    dep = json.load(f)
                if not isinstance(dep, dict) or dep.get("installed_by") != "frameload":
                    continue
                apk = inspect_apk(os.path.join(folder, "lepton-app", "game.apk"))
                package = apk.package_name
                new = os.path.join(library, package)
                if not apk.manifest_parsed or not fsutil.is_valid_package(package) or os.path.lexists(new) \
                        or dep.get("package") not in (name, package) or InstalledManager.get_game(package):
                    continue
                with fsutil.game_change(package, "set up in its new folder"):
                    if StorageManager._is_running({"base": folder, "appid": dep.get("appid")}):
                        waiting.append(name)
                        continue
                    # In this order: cut off in between, the next start goes on here.
                    dep["package"] = package
                    fsutil.write_json(dep_path, dep)
                    os.rename(folder, new)
                    print(f"[FrameLoad] {name!r} is {package}: its folder is {new} now.")
            except Exception as e:
                print(f"[FrameLoad] Could not give {folder!r} the name of its package: {e}")
        return waiting

    @staticmethod
    def batch_move(packages: List[str], target_device_id: str, device_id: str = "",
                   report: Callable[[str, str, int, int], None] = lambda package, step, written, total: None) -> Dict[str, Any]:
        """Moves multiple games to target storage device sequentially. device_id: the drive they are to leave; a game
        that only has a copy there stays where it is. report is move_game's, with the package in front; the games after
        one that it canceled stay where they are too."""
        results = []
        errors = []
        total_moved, canceled = 0, False
        for pkg in packages:
            try:
                report(pkg, "starting", 0, 0)
                game = InstalledManager.get_game(pkg) if device_id else None
                shown = os.path.join(StorageManager.library_of(device_id), pkg) if game else ""
                if game and os.path.realpath(shown) != os.path.realpath(game["anchor"]):
                    raise RuntimeError(f"This is only a copy of {game.get('title', pkg)}. The game itself is on "
                                       f"{game['device_name']}.")
                res = StorageManager.move_game(pkg, target_device_id,
                                               lambda step, written, total, pkg=pkg: report(pkg, step, written, total))
                results.append(res)
                if res.get("moved"):
                    total_moved += res.get("bytes_moved", 0)
            except Canceled:
                canceled = True
                break
            except Exception as e:
                errors.append({"package": pkg, "error": str(e)})

        return {
            "success": len(errors) == 0 and not canceled,
            "canceled": canceled,
            "results": results,
            "errors": errors,
            "total_bytes_moved": total_moved,
            "total_formatted": format_size(total_moved),
            "moved_count": len([r for r in results if r.get("moved")]),
            "requested_count": len(packages)
        }


class Canceled(RuntimeError):
    """The player ended a move."""

    def __init__(self) -> None:
        super().__init__("The move was canceled. The game is where it was.")


class MoveJobs:
    """Moves that run on by themselves: with a large game and a slow card they take longer than a request can stay
    open. The dashboard asks for their progress (all) and shows what came of them."""
    KEEP = 600  # seconds a finished one is still listed
    _lock = threading.Lock()
    _jobs: Dict[str, Dict[str, Any]] = {}

    @classmethod
    def start(cls, packages: List[str], target_device_id: str, device_id: str = "") -> Dict[str, Any]:
        """Arguments as for StorageManager.batch_move, whose answer the finished job has as its result."""
        target_device_id = StorageManager.find_drive(target_device_id)
        target = next(d for d in StorageManager.get_devices() if d["id"] == target_device_id)
        job: Dict[str, Any] = {"id": uuid.uuid4().hex[:12], "packages": list(packages), "target_name": target["name"],
                               "package": "", "title": "", "number": 0, "step": "starting", "written": 0, "total": 0,
                               "running": True, "cancel": False, "result": None, "ended": 0.0}
        with cls._lock:
            cls._jobs = {i: j for i, j in cls._jobs.items() if j["running"] or time.time() - j["ended"] < cls.KEEP}
            cls._jobs[job["id"]] = job

        def report(package: str, step: str, written: int, total: int) -> None:
            if job["cancel"] and step != "deleting":
                raise Canceled()
            if package != job["package"]:
                title = (InstalledManager.get_game(package) or {}).get("title", package)
                job.update(package=package, title=title, number=job["number"] + 1)
            job.update(step=step, written=max(written, job["written"] if step != "starting" else 0),
                       total=total or job["total"])

        def run() -> None:
            try:
                job["result"] = StorageManager.batch_move(packages, target_device_id, device_id, report)
            except Exception as e:
                job["result"] = {"success": False, "error": str(e), "results": [], "errors": []}
            finally:
                job.update(running=False, ended=time.time())

        threading.Thread(target=run, daemon=True, name="move-games").start()
        return cls._public(job)

    @classmethod
    def all(cls) -> List[Dict[str, Any]]:
        with cls._lock:
            return [cls._public(job) for job in cls._jobs.values()]

    @classmethod
    def running(cls) -> List[str]:
        """The titles of the games that are being moved now."""
        return [job["title"] or "a game" for job in cls.all() if job["running"]]

    @classmethod
    def cancel(cls, job_id: str) -> bool:
        """Ends a move while its game is still being copied. False when there is nothing to end."""
        with cls._lock:
            job = cls._jobs.get(job_id)
            if not job or not job["running"]:
                return False
            job["cancel"] = True
            return True

    @staticmethod
    def _public(job: Dict[str, Any]) -> Dict[str, Any]:
        out = {k: v for k, v in job.items() if k != "ended"}
        share = {"starting": 0, "copying": 95 * min(1.0, job["written"] / (job["total"] or 1)), "saving": 95}
        out["percent"] = int(share.get(job["step"], 99)) if job["running"] else 100
        out["written_formatted"], out["total_formatted"] = format_size(job["written"]), format_size(job["total"])
        return out
