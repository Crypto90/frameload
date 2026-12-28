"""Updates management system for FrameLoad.
Provides 1-click self-updating for the FrameLoad application from GitHub releases,
and automated update checks for installed VR titles via the VRP mirror.
"""
from __future__ import annotations

import contextlib
import fcntl
import glob
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import tarfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from typing import Any, Dict, List, Optional

from .. import __version__
from ..catalog.downloader import Downloader
from ..catalog.vrp_mirror import VrpMirror
from .installed import InstalledManager

GITHUB_API_BASE = "https://api.github.com"
REPO_OWNER = "Crypto90"
REPO_NAME = "frameload"
ROOT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


# GitHub allows 60 anonymous API requests an hour per address; the dashboard asks far more often.
CHECK_INTERVAL = 6 * 3600
RETRY_INTERVAL = 300  # after a check that did not work
_check_cache: Dict[str, Any] = {"time": 0.0, "data": None}
_updating = threading.Lock()


def _fetch(url: str, timeout: int = 60) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": f"FrameLoad-Updater/{__version__}"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _git(args: List[str], timeout: int = 60) -> subprocess.CompletedProcess:
    # Untranslated messages, whatever the system language: perform_app_update reads them.
    return subprocess.run(["git"] + args, cwd=ROOT_DIR, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout, env=dict(os.environ, LC_ALL="C"))


def local_changes() -> List[str]:
    """Files changed in the git install (git status --porcelain), [] when there are none."""
    try:
        res = _git(["status", "--porcelain"], timeout=30)
    except (OSError, subprocess.SubprocessError):
        return []
    if res.returncode != 0:
        return []
    files = []
    for line in res.stdout.splitlines():
        path = line[3:].split(" -> ")[-1].strip().strip('"')  # "XY path" or "R  old -> new"
        if path:
            files.append(path)
    return files


def _version_code(value: Any) -> Optional[int]:
    """An app's version code as a number, None when there is none."""
    text = str(value or "").strip()
    return int(text) if re.fullmatch(r"[0-9]+", text) else None


def expected_sha256(sums_text: str, filename: str) -> str:
    """The checksum SHA256SUMS lists for filename, '' if it is not listed."""
    for line in sums_text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[-1].lstrip("*").split("/")[-1] == filename:
            return parts[0].lower()
    return ""


def safe_extract(archive: str, dest: str) -> None:
    """Extracts a release tarball, refusing entries that would land outside dest."""
    dest_real = os.path.realpath(dest)
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar.getmembers():
            target = os.path.realpath(os.path.join(dest_real, member.name))
            if target != dest_real and not target.startswith(dest_real + os.sep):
                raise ValueError(f"Update archive contains an unsafe path: {member.name}")
            if member.issym() or member.islnk() or member.isdev():
                raise ValueError(f"Update archive contains an unexpected entry: {member.name}")
        try:
            tar.extractall(dest_real, filter="data")
        except TypeError:  # Python without extraction filters; entries were checked above
            tar.extractall(dest_real)


class NotPutBack(RuntimeError):
    """An update failed half-way, and not every old file could be moved back. The message is for the player."""


def _put_back() -> None:
    """Undoes what an update that was cut off (an empty battery) left half-way, as install.sh does: a file it had moved
    out without putting the new one in its place may be the only copy."""
    for work in glob.glob(os.path.join(glob.escape(ROOT_DIR), ".frameload-update.??????")):
        old = os.path.join(work, "old")
        for name in os.listdir(old) if os.path.isdir(old) else ():
            if not os.path.lexists(os.path.join(ROOT_DIR, name)):
                os.rename(os.path.join(old, name), os.path.join(ROOT_DIR, name))
        shutil.rmtree(work, ignore_errors=True)


def _install_release(tarball_url: str, sums_url: str) -> None:
    """Puts a release into ROOT_DIR the way install.sh does: it is downloaded, checked and unpacked beside the installed
    files, and only a complete one takes their place, so nothing of the old version stays in the program's folder. Other
    files in ROOT_DIR stay. Raises with the installed version as it was."""
    filename = tarball_url.rsplit("/", 1)[-1]
    wanted = expected_sha256(_fetch(sums_url, 30).decode("utf-8", errors="replace"), filename)
    if not wanted:
        raise RuntimeError(f"SHA256SUMS does not list {filename}")
    _put_back()
    work = os.path.join(ROOT_DIR, f".frameload-update.{uuid.uuid4().hex[:6]}")  # a name install.sh knows, too
    new, old, archive = (os.path.join(work, name) for name in ("new", "old", "release.tar.gz"))
    try:
        os.makedirs(new)
        os.mkdir(old)
        digest = hashlib.sha256()
        req = urllib.request.Request(tarball_url, headers={"User-Agent": f"FrameLoad-Updater/{__version__}"})
        with urllib.request.urlopen(req, timeout=60) as resp, open(archive, "wb") as f:
            for block in iter(lambda: resp.read(1024 * 1024), b""):
                digest.update(block)
                f.write(block)
        if digest.hexdigest() != wanted:
            raise RuntimeError("The downloaded update does not match its checksum")
        safe_extract(archive, new)
        for name in ("frameload/__init__.py", "frameload/cli.py", "install.sh", "run.sh"):
            if not os.path.isfile(os.path.join(new, name)) or not os.path.getsize(os.path.join(new, name)):
                raise RuntimeError(f"The download is not complete ({name} is missing)")
        with contextlib.suppress(OSError, subprocess.SubprocessError):  # on the drive before an old file goes
            subprocess.run(["sync", "-f", work], capture_output=True, timeout=60)
        _swap(new, old)
        shutil.rmtree(old, ignore_errors=True)
    finally:
        if not os.path.isdir(old) or not os.listdir(old):  # else it holds what could not be put back
            shutil.rmtree(work, ignore_errors=True)


def _swap(new: str, old: str) -> None:
    """Moves everything in new into ROOT_DIR, the program first, and what was there into old. When one step fails, all of
    it goes back."""
    placed: List[str] = []
    try:
        for name in ["frameload", *sorted(set(os.listdir(new)) - {"frameload"})]:
            here = os.path.join(ROOT_DIR, name)
            if os.path.lexists(here):
                os.rename(here, os.path.join(old, name))
            os.rename(os.path.join(new, name), here)
            placed.append(name)
    except OSError as e:
        try:
            for name in placed:
                os.rename(os.path.join(ROOT_DIR, name), os.path.join(new, name))
            for name in os.listdir(old):
                os.rename(os.path.join(old, name), os.path.join(ROOT_DIR, name))
        except OSError:
            raise NotPutBack(f"The new files could not be put into {ROOT_DIR} ({e}), and some old ones are still in {old}. "
                             "Run FrameLoad's install command from the README in Desktop Mode to repair it.") from e
        raise


def parse_version(v_str: str) -> tuple[int, ...]:
    """Extracts numeric tuple from version string e.g. 'v1.0.1' -> (1, 0, 1)."""
    clean = v_str.strip().lstrip("vV").split("-")[0].split("+")[0]
    parts = []
    for x in clean.split("."):
        try:
            parts.append(int(x))
        except ValueError:
            parts.append(0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


class UpdateManager:
    @staticmethod
    def check_app_update(force: bool = False) -> Dict[str, Any]:
        """Checks GitHub for a newer FrameLoad release. A git install gets releases too, not every commit on main.

        The answer is reused for six hours unless force is set (the user pressed Check). One with "error" says that
        GitHub could not be asked ("checked" is False then): it is asked again after five minutes."""
        known = _check_cache["data"]
        if not force and known and time.time() - _check_cache["time"] < (RETRY_INTERVAL if known.get("error") else CHECK_INTERVAL):
            return dict(known)
        result = UpdateManager._check_app_update_now()
        _check_cache.update(time=time.time(), data=result)
        return dict(result)

    @staticmethod
    def _check_app_update_now() -> Dict[str, Any]:
        current_version = __version__
        cur_tuple = parse_version(current_version)

        is_git = os.path.exists(os.path.join(ROOT_DIR, ".git"))  # a file in a second working tree (git worktree)
        has_update = False
        latest_tag = f"v{current_version}"
        release_name = f"FrameLoad {latest_tag}"
        release_notes = ""
        published_at = ""
        download_url = ""
        checksums_url = ""
        error = ""  # why GitHub did not say anything, for the player

        api_url = f"{GITHUB_API_BASE}/repos/{REPO_OWNER}/{REPO_NAME}/releases/latest"
        try:
            req = urllib.request.Request(
                api_url,
                headers={
                    "User-Agent": f"FrameLoad/{current_version}",
                    "Accept": "application/vnd.github.v3+json"
                }
            )
            with urllib.request.urlopen(req, timeout=6) as resp:
                if resp.status == 200:
                    data = json.loads(resp.read().decode("utf-8"))
                    latest_tag = data.get("tag_name", latest_tag)
                    release_name = data.get("name", release_name)
                    release_notes = data.get("body", "")
                    published_at = data.get("published_at", "")

                    latest_tuple = parse_version(latest_tag)
                    if latest_tuple > cur_tuple:
                        has_update = True

                    for asset in data.get("assets", []):
                        if asset.get("name", "").endswith(".tar.gz") and not download_url:
                            download_url = asset.get("browser_download_url", "")
                        elif asset.get("name", "") == "SHA256SUMS":
                            checksums_url = asset.get("browser_download_url", "")
        except urllib.error.HTTPError as e:
            if e.code != 404:  # 404: nothing has been released yet
                print(f"[FrameLoad] Could not check GitHub releases: {e}")
                error = f"GitHub answered with an error (HTTP {e.code})."
        except Exception as e:
            error = f"GitHub could not be reached: {getattr(e, 'reason', None) or e}"

        return {
            "has_update": has_update,
            "current_version": current_version,
            "latest_version": latest_tag.lstrip("vV"),
            "latest_tag": latest_tag,
            "release_name": release_name,
            "release_notes": release_notes,
            "published_at": published_at,
            "download_url": download_url,
            "checksums_url": checksums_url,
            "is_git": is_git,
            "checked": not error,
            "error": error,
        }

    @staticmethod
    def check_game_updates(mirror: Optional[VrpMirror] = None) -> Dict[str, Any]:
        """Checks installed games against latest available versions in the mirror catalog."""
        if mirror is None:
            mirror = VrpMirror()

        installed = InstalledManager.list_installed()
        updates_available: List[Dict[str, Any]] = []

        for inst in installed:
            pkg = inst.get("package", "")
            # Only the same app: another one with the same title would be installed beside it.
            catalog_game = mirror.games_by_pkg.get(pkg)
            if not catalog_game or catalog_game.package_name != pkg:
                continue

            inst_ver = inst.get("version_code") or inst.get("settings", {}).get("version_code", "")
            cat_ver = catalog_game.version_code
            catalog_updated = catalog_game.last_updated or ""
            installed_code, listed_code = _version_code(inst_ver), _version_code(cat_ver)
            if installed_code is not None and listed_code is not None:
                has_game_update = listed_code > installed_code
            else:  # only the dates can tell
                try:
                    listed = time.mktime(time.strptime(catalog_updated, "%Y-%m-%d"))
                    has_game_update = listed > inst.get("installed_time", 0) > 0
                except (ValueError, OverflowError):
                    has_game_update = False

            if has_game_update:
                updates_available.append({
                    "package": pkg,
                    "title": inst.get("title", pkg),
                    "current_version": inst_ver or "Installed",
                    "new_version": cat_ver or catalog_updated,
                    "new_version_code": cat_ver,
                    "release_name": catalog_game.release_name,
                    "size_formatted": catalog_game.size_formatted,
                    "catalog_id": catalog_game.id,
                    "thumbnail_url": inst.get("thumbnail_url") or catalog_game.thumbnail_url or f"/api/thumbnail/{pkg}",
                })

        return {
            "updates_count": len(updates_available),
            "games": updates_available,
        }

    @staticmethod
    def perform_app_update() -> Dict[str, Any]:
        """Performs a 1-click update of FrameLoad and reconfigures shortcuts & systemd."""
        busy = {"success": False, "error": "FrameLoad is being updated already."}
        if not _updating.acquire(blocking=False):
            return busy
        folder = -1
        try:
            with contextlib.suppress(OSError):  # install.sh in a terminal locks the folder, too
                folder = os.open(ROOT_DIR, os.O_RDONLY)
                try:
                    fcntl.flock(folder, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return busy
            return UpdateManager._perform_app_update()
        finally:
            if folder >= 0:
                os.close(folder)
            _updating.release()

    @staticmethod
    def _perform_app_update() -> Dict[str, Any]:
        is_git = os.path.exists(os.path.join(ROOT_DIR, ".git"))
        status = UpdateManager.check_app_update(force=True)
        tag = str(status.get("latest_tag", ""))

        if not status.get("checked"):
            return {"success": False, "error": "GitHub could not be asked for the latest release. Nothing was changed. "
                                               "Check the network, then try again."}
        if is_git:
            # 1. Update via git pull. Local edits belong to whoever made them: they are named, never stashed.
            update_log = f"FrameLoad {status['current_version']} is the newest release."
            if status["has_update"]:
                if shutil.disk_usage(ROOT_DIR).free < 50 * 1024 * 1024:
                    # git replaces the files one by one: it would stop half-way, and then refuse every other update.
                    return {"success": False, "error": "The drive is almost full. Nothing was changed. Free at least 50 MB "
                                                       "under Storage, then update again."}
                try:
                    res = _git(["pull", "--ff-only", "origin", f"refs/tags/{tag}"])
                except Exception as e:
                    return {"success": False, "error": f"Git update failed: {e}"}
                update_log = (res.stdout + res.stderr).strip()
                if res.returncode != 0:
                    # Nothing was pulled: install.sh and the restart are skipped too.
                    changed = local_changes()
                    # index.lock: an update that was cut off half-way (an empty battery) left it, and half of its files.
                    if changed and ("would be overwritten" in update_log or "index.lock" in update_log):
                        names = ", ".join(changed[:8])
                        if len(changed) > 8:
                            names = f"{names} and {len(changed) - 8} more"
                        error = (f"Local changes in {ROOT_DIR} block the update: {names}. "
                                 "Commit or undo them, then update again. If you have not changed them yourself, delete that "
                                 "folder and run FrameLoad's install command from the README in Desktop Mode: your games, "
                                 "saves and settings are not in it.")
                    else:
                        reason = "\n".join(line for line in update_log.splitlines()
                                           if line.startswith(("fatal:", "error:"))) or update_log
                        error = "git pull failed: {0}".format(reason[:500] or f"exit code {res.returncode}")
                    return {"success": False, "error": error, "details": update_log, "local_changes": changed}
        else:
            # 2. Standalone update via the release tarball, checked against the release's SHA256SUMS
            if not status.get("download_url") or not status.get("checksums_url"):
                return {"success": False, "error": "The latest release has no update package with checksums; nothing was changed."}
            try:
                _install_release(status["download_url"], status["checksums_url"])
            except NotPutBack as e:
                return {"success": False, "error": str(e)}
            except Exception as e:
                return {"success": False, "error": f"Update failed: {e}. Nothing was changed."}
            update_log = f"Installed {tag} (checksum verified)."
        _check_cache.update(time=0.0, data=None)

        # 3. Execute install.sh with --no-restart to refresh shortcuts, systemd services, and container settings
        install_script = os.path.join(ROOT_DIR, "install.sh")
        if os.path.isfile(install_script):
            try:
                os.chmod(install_script, 0o755)
                subprocess.run(["bash", install_script, "--no-restart"], cwd=ROOT_DIR, capture_output=True, timeout=30)
            except Exception as e:
                print(f"[FrameLoad Updater] Warning running install.sh: {e}")

        # 4. Trigger systemd service restart in background after response is sent (2s delay)
        try:
            run_sh = shlex.quote(os.path.join(ROOT_DIR, "run.sh"))
            # With the systemd service: restart it. Started by run.sh instead: stop and start that way.
            restart_cmd = (
                "export XDG_RUNTIME_DIR=\"/run/user/$(id -u)\"; "
                "export DBUS_SESSION_BUS_ADDRESS=\"unix:path=$XDG_RUNTIME_DIR/bus\"; "
                "sleep 2; "
                "if systemctl --user is-active --quiet frameload.service; then "
                "systemctl --user restart frameload.service; "
                f"else bash {run_sh} --kill; bash {run_sh} --daemon; fi"
            )
            subprocess.Popen(
                ["bash", "-c", restart_cmd],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True
            )
        except Exception:
            pass

        return {
            "success": True,
            "message": "FrameLoad updated successfully! Reloading services...",
            "details": update_log
        }

    @staticmethod
    def update_game(package_name: str, mirror: Optional[VrpMirror] = None) -> Dict[str, Any]:
        """1-Click game update: queues the latest version from mirror, preserving user saves."""
        if mirror is None:
            mirror = VrpMirror()

        catalog_game = mirror.games_by_pkg.get(package_name)
        if not catalog_game:
            # Fallback search
            for cg in mirror.games:
                if cg.package_name == package_name:
                    catalog_game = cg
                    break

        if not catalog_game:
            raise FileNotFoundError(f"Update for package {package_name} not found in catalog.")

        downloader = Downloader.get()
        task = downloader.add_to_queue(catalog_game)

        return {
            "success": True,
            "message": f"Update for {catalog_game.name} queued for download.",
            "task": task.to_dict()
        }

    @staticmethod
    def update_all_games(mirror: Optional[VrpMirror] = None) -> Dict[str, Any]:
        """Queues updates for all installed games that have newer versions available."""
        if mirror is None:
            mirror = VrpMirror()

        updates = UpdateManager.check_game_updates(mirror).get("games", [])
        downloader = Downloader.get()
        queued = []

        for up in updates:
            cat_id = up.get("catalog_id")
            cat_game = mirror.get_game(cat_id)
            if cat_game and cat_game.package_name == up["package"]:
                task = downloader.add_to_queue(cat_game)
                queued.append({
                    "package": up["package"],
                    "title": up["title"],
                    "task_id": task.id
                })

        return {
            "success": True,
            "queued_count": len(queued),
            "games": queued
        }
