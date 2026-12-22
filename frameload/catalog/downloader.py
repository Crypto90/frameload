"""Download queue manager with resumption and speed tracking."""
from __future__ import annotations

import contextlib
import errno
import hashlib
import http.client
import itertools
import os
import re
import shutil
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..config import CACHE_DIR, Config, DATA_DIR, has_own_mirror, mirror_enabled
from ..installer import placing
from ..system.fsutil import GameBusy, is_valid_package
from .extractor import extract_archive, is_7z_name
from .models import CatalogGame, DownloadTask

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"


def _sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


# A task in one of these states still writes, or will write, the package's install.
ACTIVE_STATES = ("queued", "downloading", "waiting", "decompressing", "waiting_for_game", "installing", "paused")

RELEASES_DIR = "releases"  # below DATA_DIR: unpacked mirror releases, each in its own task_folder()

NETWORK_TIMEOUT = 20  # seconds without an answer or a byte
QUICK_TRIES = 3  # attempts within a few seconds; after them only a download that is not from the mirror goes on:
RETRY_LATER = (5, 15, 30, 60)  # seconds until it is tried again; the last one repeats
GAME_CHECK = 5  # seconds between two looks whether a running game was closed, so that its update can be installed
DISK_ERRORS = (errno.ENOSPC, errno.EDQUOT, errno.EFBIG, errno.EIO, errno.EROFS, errno.EACCES, errno.ENOENT)


class DownloadConflict(RuntimeError):
    """Another download of the same package is already queued or running."""


class TryLater(RuntimeError):
    """No connection right now. The worker takes the download up again by itself; the message says so."""


def folder_name(task_id: Any) -> str:
    """What a task's folders are called. FrameLoad's own ids are MD5 sums. Any other id was written by a
    catalog, so it is hashed: it can neither lead out of a folder nor name a neighbour (cache/framebridge)."""
    task_id = str(task_id)
    if re.fullmatch(r"[0-9a-f]{32}", task_id):
        return task_id
    return hashlib.md5(task_id.encode("utf-8", "replace")).hexdigest()


def task_folder(root: str, task_id: str) -> str:
    """The folder below root that belongs to this task alone. Refuses one that is a link to another place."""
    path = os.path.join(root, folder_name(task_id))
    if os.path.realpath(path) != os.path.join(os.path.realpath(root), folder_name(task_id)):
        raise RuntimeError(f"{path} is a link to another place. Delete it and try again.")
    return path


def _content_range(headers: Any) -> Tuple[Optional[int], Optional[int]]:
    """(first byte, size of the whole file) of a Content-Range header; None for what it does not say."""
    match = re.match(r"bytes (?:(\d+)-\d+|\*)/(\d+|\*)", headers.get("Content-Range") or "")
    start, total = match.groups() if match else (None, None)
    return int(start) if start else None, int(total) if total and total != "*" else None


def _why_it_failed(error: Exception, url: str) -> RuntimeError:
    """What to tell the player about a failed download: TryLater when it goes on by itself."""
    host = urllib.parse.urlsplit(url).hostname or "the server"
    if isinstance(error, urllib.error.HTTPError):
        if error.code >= 500 or error.code in (408, 425, 429):
            return TryLater(f"{host} is busy or has a problem (error {error.code}). The download goes on by itself.")
        gone = " The file is not there any more." if error.code in (404, 410) else ""
        return RuntimeError(f"{host} refused the download (error {error.code}).{gone}")
    cause = error.reason if isinstance(error, urllib.error.URLError) else error
    if isinstance(cause, OSError) and not isinstance(cause, ssl.SSLError) and cause.errno in DISK_ERRORS:
        return RuntimeError(f"The download could not be saved: {cause.strerror}. Check the free space and try again.")
    if (isinstance(cause, (OSError, http.client.IncompleteRead, http.client.BadStatusLine))
            and not isinstance(cause, ssl.SSLCertVerificationError)):
        return TryLater(f"No connection to {host}. The download goes on by itself when the connection is back.")
    return RuntimeError(f"Download failed: {cause}")


class Downloader:
    _instance: Downloader | None = None

    def __init__(self) -> None:
        self.config = Config.get()
        self.tasks: Dict[str, DownloadTask] = {}
        # A task's status alone says whether it is queued, so nothing can be in the queue twice.
        self._lock = threading.RLock()
        self._queued = threading.Condition(self._lock)
        self._turns = itertools.count(1)
        self._active: Optional[DownloadTask] = None  # the one the worker is busy with
        self._worker_thread: Optional[threading.Thread] = None
        self._installer: Optional[threading.Thread] = None  # there while an install waits for its game
        self._one_install = threading.Lock()  # the worker's and the installer's: both write Steam's shortcut list
        self._stop_event = threading.Event()
        self._on_complete_hook: Optional[Callable[[DownloadTask], None]] = None
        self._start_worker()

    @classmethod
    def get(cls) -> Downloader:
        if cls._instance is None:
            cls._instance = Downloader()
        return cls._instance

    def set_complete_hook(self, hook: Callable[[DownloadTask], None]) -> None:
        self._on_complete_hook = hook

    def _start_worker(self) -> None:
        if self._worker_thread is None or not self._worker_thread.is_alive():
            self._stop_event.clear()
            self._worker_thread = threading.Thread(target=self._worker_loop, daemon=True)
            self._worker_thread.start()

    def _other_download(self, game: CatalogGame) -> Optional[DownloadTask]:
        """An active download of the same app from a second source (or of a second release), which would
        install over this one mid-way. Link downloads all carry a placeholder package until their APK is read."""
        if game.source == "link":
            return None
        return next((t for t in self.tasks.values() if t.id != game.id and t.status in ACTIVE_STATES
                     and t.game.package_name == game.package_name), None)

    def add_to_queue(self, game: CatalogGame, device_id: Optional[str] = None) -> DownloadTask:
        """device_id is the drive the player chose. Without one an app that is installed stays on its drive and a
        new one goes to the default drive. Raises placing.InstalledElsewhere when it is on another than the chosen."""
        if device_id:
            _, drive = placing.choose_library(game.package_name, game.name, device_id)
        else:
            drive = placing.drive_for(game.package_name)
        with self._lock:
            task = self.tasks.get(game.id)
            if task and task.status in ACTIVE_STATES:
                if task.status in ("paused", "waiting"):  # Install was pressed again: go on with it
                    if task is not self._active:
                        task.game = game  # the catalog may list a newer version by now
                        task.total_bytes = game.size_bytes or task.total_bytes
                    if device_id:
                        task.device_id, task.device_chosen = drive, True
                    self._go_on(task)
                return task
            other = self._other_download(game)
            if other:
                raise DownloadConflict(f"{other.game.name} is already being downloaded"
                                       f"{f' from {other.game.source_name}' if other.game.source_name else ''}. "
                                       "Wait until it has finished, or cancel it first.")

            task = DownloadTask(
                id=game.id,
                game=game,
                total_bytes=game.size_bytes,
                device_id=drive,
                device_chosen=bool(device_id),
            )
            self.tasks[game.id] = task
            self._go_on(task)
            return task

    def _go_on(self, task: DownloadTask) -> None:
        """Queues a task. One the worker is still busy with, because it has not noticed the pause yet, just
        runs on. Called with the lock held."""
        task.retries = task.reached = 0
        task.error_message = ""
        if task.status == "paused" and task is self._active and not task.stopped:
            task.status = "downloading"
            task.status_detail = "Downloading..."
            return
        task.status = "queued"
        task.status_detail = "Queued..."
        task.turn = next(self._turns)
        self._queued.notify()
        self._start_worker()

    def enqueue(self, game: CatalogGame, device_id: Optional[str] = None) -> DownloadTask:
        """Alias for add_to_queue."""
        return self.add_to_queue(game, device_id=device_id)

    def cancel_task(self, task_id: str) -> bool:
        """False when there is nothing to cancel any more: an install that has begun is always finished."""
        with self._lock:
            task = self.tasks.get(task_id)
            if not task or task.status in ("installing", "completed"):
                return False
            self._drop_release(task)
            task.status = "canceled"
            task.speed_bps = 0.0
            task.eta_seconds = 0
            task.status_detail = "Canceled"
            return True

    def _drop_release(self, task: DownloadTask) -> None:
        """An unpacked release that waits for its game takes gigabytes nobody sees: it goes with its task."""
        if task.status == "waiting_for_game":
            with contextlib.suppress(RuntimeError):
                shutil.rmtree(task_folder(os.path.join(DATA_DIR, RELEASES_DIR), task.id), ignore_errors=True)

    def cancel_mirror_tasks(self) -> int:
        """The player turned the VR game mirror off: ends what is still coming from it. Apps from an app
        source and link downloads have an address of their own and go on."""
        with self._lock:
            ids = [t.id for t in self.tasks.values()
                   if not t.game.download_url and t.status in ("queued", "downloading", "paused")]
        return sum(self.cancel_task(task_id) for task_id in ids)

    def cancel_updates(self, package_name: str) -> int:
        """The app was uninstalled: an update still on its way would install it again."""
        with self._lock:
            ids = [t.id for t in self.tasks.values() if t.status in ACTIVE_STATES
                   and package_name in (t.game.package_name, t.waits_for)]  # a link names its app only in the APK
        return sum(self.cancel_task(task_id) for task_id in ids)

    def pause_task(self, task_id: str) -> bool:
        with self._lock:
            task = self.tasks.get(task_id)
            if not task or task.status not in ("queued", "downloading", "waiting"):
                return False
            task.status = "paused"
            task.speed_bps = 0.0
            task.eta_seconds = 0
            task.status_detail = f"Paused ({task.progress_percent}%)"
            return True

    def resume_task(self, task_id: str) -> bool:
        """Resume, Retry and Try Now. False when the task is already on its way (a double tap)."""
        with self._lock:
            task = self.tasks.get(task_id)
            if not task or task.status not in ("paused", "waiting", "error") or self._other_download(task.game):
                return False
            self._go_on(task)
            return True

    def clear_completed(self) -> int:
        with self._lock:
            to_remove = [k for k, t in self.tasks.items() if t.status in ("completed", "canceled")]
            for k in to_remove:
                del self.tasks[k]
            return len(to_remove)

    def remove_task(self, task_id: str) -> bool:
        with self._lock:
            task = self.tasks.get(task_id)
            if not task or task.status == "installing":
                return False
            self._drop_release(task)
            if task is self._active or task.status == "waiting_for_game":
                task.status = "canceled"
            del self.tasks[task_id]
            return True

    def get_all_tasks(self) -> List[Dict]:
        with self._lock:
            return [t.to_dict() for t in self.tasks.values()]

    def get_task(self, task_id: str) -> Optional[DownloadTask]:
        with self._lock:
            return self.tasks.get(task_id)

    def _worker_loop(self) -> None:
        while not self._stop_event.is_set():
            task = self._next_task()
            if task:
                self._run(task)

    def _next_task(self) -> Optional[DownloadTask]:
        """The task whose turn it is, or None after a second without one. A waiting task keeps its turn, and
        others go ahead of it only while it waits."""
        with self._lock:
            now = time.monotonic()
            ready = [t for t in self.tasks.values()
                     if t.status == "queued" or (t.status == "waiting" and now >= t.retry_at)]
            if not ready:
                self._queued.wait(timeout=1.0)
                return None
            task = self._active = min(ready, key=lambda t: t.turn)
            task.stopped = False
            task.status = "downloading"
            task.status_detail = "Connecting again..." if task.retries else "Downloading..."
            return task

    def _run(self, task: DownloadTask) -> None:
        error: Optional[Exception] = None
        try:
            self._execute_download(task)
        except Exception as e:
            error = e
        with self._lock:
            self._active = None
            if error is None or self._stopped(task):
                return
            if isinstance(error, TryLater):
                task.status = "waiting"
                task.status_detail = str(error)
                task.retry_at = time.monotonic() + RETRY_LATER[min(max(task.retries - QUICK_TRIES, 0), len(RETRY_LATER) - 1)]
                return
        self._failed(task, error)

    def _failed(self, task: DownloadTask, error: Exception) -> None:
        with self._lock:
            task.status = "error"
            task.error_message = str(error)
        print(f"[FrameLoad] Download error for {task.game.name}: {error}")

    def _stopped(self, task: DownloadTask) -> bool:
        """Whether the player paused or canceled this run. It stays true for the run once the worker has seen
        it: a Resume that comes later queues the task again."""
        with self._lock:
            task.stopped = task.stopped or task.status in ("canceled", "paused")
            return task.stopped

    def _advance(self, task: DownloadTask, status: str, detail: str) -> bool:
        """The run's next step. False when the player paused or canceled the task before it."""
        with self._lock:
            if self._stopped(task):
                return False
            task.status = status
            task.status_detail = detail
            return True

    def _sleep(self, task: DownloadTask, seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end and not self._stopped(task):
            time.sleep(0.1)

    def _execute_direct_download(self, task: DownloadTask) -> None:
        """Single-file download (an app source or a link): fetch the APK, check it against the catalog's
        SHA-256, install."""
        from .app_sources import download_opener

        # Apps from a repository come over https only; one the player added is reached on public
        # addresses only (its host could otherwise point at this headset).
        opener = download_opener(task.game.source)
        if opener and not task.game.download_url.startswith("https://"):
            raise RuntimeError("The catalog lists this app at an address that is not https; it was not downloaded.")
        game_dir = task_folder(CACHE_DIR, task.id)
        os.makedirs(game_dir, exist_ok=True)
        dest_file = os.path.join(game_dir, f"{folder_name(task.id)}.apk")
        expected = (task.game.sha256 or "").lower()

        if not (expected and os.path.isfile(dest_file) and _sha256_file(dest_file) == expected):
            # A finished file that failed the check cannot be resumed (the server answers 416).
            if expected and os.path.isfile(dest_file) and task.total_bytes and os.path.getsize(dest_file) >= task.total_bytes:
                os.remove(dest_file)
            if not self._download_file(task.game.download_url, dest_file, task, opener=opener):
                return  # paused or canceled
            if expected:
                task.status_detail = "Verifying download..."
                if _sha256_file(dest_file) != expected:
                    os.remove(dest_file)
                    raise RuntimeError("The downloaded file does not match the catalog's checksum and was discarded.")

        task.progress = 1.0
        task.retries = 0
        task.downloaded_bytes = os.path.getsize(dest_file)
        task.speed_bps = 0.0
        task.eta_seconds = 0
        task.target_apk = dest_file
        task.extracted_path = game_dir

        if not self._on_complete_hook:
            self._advance(task, "ready_to_install", "Downloaded")
            return
        self._install(task)

    def _install(self, task: DownloadTask) -> None:
        """Hands a complete download to the installer. While its game runs (or is being moved, backed up ...) the
        files stay as they are and the task waits for that; other downloads go on meanwhile."""
        if not self._advance(task, "installing", "Installing..."):
            return
        try:
            with self._one_install:
                self._on_complete_hook(task)  # sets the final status and detail
        except GameBusy as e:
            running = isinstance(e, placing.GameRunning)
            with self._lock:
                task.status = "waiting_for_game"
                task.waits_for = e.package if running else ""
                task.status_detail = (f"Installs when you close {e.title}" if running else
                                      "Installs as soon as this game's move, backup or other change is done")
                if self._installer is None:
                    self._installer = threading.Thread(target=self._install_waiting, daemon=True)
                    self._installer.start()
            return
        # The install copied the files: what was downloaded and unpacked is a second copy of them.
        if task.status == "completed" and self.config["download"].get("delete_cache_after_install", True):
            for root in (CACHE_DIR, os.path.join(DATA_DIR, RELEASES_DIR)):
                shutil.rmtree(task_folder(root, task.id), ignore_errors=True)

    def _install_waiting(self) -> None:
        """Installs what waits for its game, soon after the game was closed. A thread of its own: the worker can be
        hours into another download by then."""
        while not self._stop_event.wait(GAME_CHECK):
            with self._lock:
                waiting = [t for t in self.tasks.values() if t.status == "waiting_for_game"]
                if not waiting:
                    self._installer = None
                    return
            for task in waiting:
                try:
                    if not (task.waits_for and placing.is_running(task.waits_for)):
                        self._install(task)
                except Exception as e:
                    self._failed(task, e)

    def _execute_download(self, task: DownloadTask) -> None:
        if task.game.download_url:
            self._execute_direct_download(task)
            return

        if not mirror_enabled():
            raise RuntimeError("The VR game mirror is off. Turn it on under System > Mirror Manager, or install the "
                               "game's APK from the Install File tab.")

        if not is_valid_package(task.game.package_name):
            raise RuntimeError("The mirror's list gives this game a wrong package name. It was not downloaded.")

        from .vrp_mirror import VrpMirror

        mirror = VrpMirror()
        mirror.update_mirror_config()

        if not has_own_mirror() and (not mirror.base_url or mirror.base_url == "https://vrpirates.wiki"):
            # If default wiki, try vrsrc direct URL
            mirror.base_url = "https://go.srcdl1.xyz"

        if not mirror.base_url:
            raise RuntimeError("No download mirror is set up. Set one under System > Mirror Manager, or install the APK from the Install File tab.")

        # Names from the mirror's list (release, title, file names) never become part of a path here.
        game_dir = task_folder(CACHE_DIR, task.id)
        os.makedirs(game_dir, exist_ok=True)

        from . import vrsrc as _vrsrc
        downloaded_parts: List[str] = []
        base_uri = mirror.base_url.rstrip("/")

        # If vrsrc rclone mirror is available, use rclone copy with Cloudflare bypass & live progress
        if _vrsrc.rclone_available():
            def _on_progress(st: dict):
                bytes_done = st.get("bytes", 0)
                total = st.get("totalBytes", task.total_bytes or 0)
                speed = st.get("speed", 0.0)
                eta = st.get("eta")
                task.downloaded_bytes = bytes_done
                if total > 0:
                    task.total_bytes = total
                    task.progress = min(1.0, max(0.0, bytes_done / total))
                task.speed_bps = float(speed)
                if eta is not None:
                    try:
                        task.eta_seconds = int(eta)
                    except (ValueError, TypeError):
                        pass

            def _cancel_check():
                return self._stopped(task) or self._stop_event.is_set()

            success = _vrsrc.download_game_directory(
                game_id=task.id,
                base_url=mirror.base_url,
                dest_dir=game_dir,
                progress_cb=_on_progress,
                cancel_check=_cancel_check,
                game_name=task.game.release_name or task.game.name
            )

            if self._stopped(task):
                return

            if success:
                for f in sorted(os.listdir(game_dir)):
                    if is_7z_name(f):
                        downloaded_parts.append(os.path.join(game_dir, f))

        # Fallback to direct HTTP probe if rclone is unavailable or returned no parts
        if not downloaded_parts:
            candidate_keys = []
            for k in (task.game.release_name, task.game.name, task.id):
                if k and k not in candidate_keys:
                    candidate_keys.append(k)

            for number, key in enumerate(candidate_keys):
                if self._stopped(task):
                    return
                local_name = os.path.join(game_dir, f"http{number}.7z")
                part_idx = 1
                first_url = f"{base_uri}/{key}/{key}.7z.{part_idx:03d}"
                is_multipart = True

                try:
                    req = urllib.request.Request(first_url, method="HEAD", headers={"User-Agent": USER_AGENT})
                    with urllib.request.urlopen(req, timeout=8) as r:
                        if r.status != 200:
                            is_multipart = False
                except Exception:
                    is_multipart = False

                if not is_multipart:
                    # Try single file format
                    single_url = f"{base_uri}/{key}.7z"
                    if self._download_file(single_url, local_name, task):
                        downloaded_parts.append(local_name)
                        break
                    elif self._download_file(first_url, f"{local_name}.001", task):
                        downloaded_parts.append(f"{local_name}.001")
                        break
                else:
                    # Download all parts
                    while True:
                        if self._stopped(task):
                            return
                        part_name = f"{key}.7z.{part_idx:03d}"
                        part_url = f"{base_uri}/{key}/{part_name}"
                        dest_file = f"{local_name}.{part_idx:03d}"

                        try:
                            head_req = urllib.request.Request(part_url, method="HEAD", headers={"User-Agent": USER_AGENT})
                            with urllib.request.urlopen(head_req, timeout=6) as hr:
                                if hr.status != 200:
                                    break
                        except Exception:
                            break

                        if not self._download_file(part_url, dest_file, task):
                            if self._stopped(task):
                                return
                            raise RuntimeError(f"Failed to download archive part {part_name}")

                        downloaded_parts.append(dest_file)
                        part_idx += 1

                    if downloaded_parts:
                        break

        if not downloaded_parts:
            if self._stopped(task):
                return
            raise RuntimeError("No files were downloaded.")

        # Decompression stage
        if not self._advance(task, "decompressing", "Preparing extraction..."):
            return
        task.progress = 0.05
        releases = os.path.join(DATA_DIR, RELEASES_DIR)
        extract_dest = task_folder(releases, task.id)
        shutil.rmtree(extract_dest, ignore_errors=True)  # what an earlier attempt left
        os.makedirs(extract_dest, exist_ok=True)

        def _on_extract_progress(pct: float, msg: str):
            if self._advance(task, "decompressing", msg or f"Extracting {int(pct*100)}%"):
                task.progress = pct

        primary_archive = downloaded_parts[0]
        success = extract_archive(
            archive_path=primary_archive,
            output_dir=extract_dest,
            password=mirror.password,
            progress_callback=_on_extract_progress,
            cancel_check=lambda: self._stopped(task)
        )

        if not success:
            if self._stopped(task):
                return
            raise RuntimeError("Decompression failed. The download may be corrupted.")

        task.extracted_path = extract_dest

        # Check for APK in extracted files
        for root, _, files in os.walk(extract_dest):
            for f in files:
                if f.endswith(".apk"):
                    task.target_apk = os.path.join(root, f)
                    break
            if task.target_apk:
                break

        # Delete cache archives if configured
        if self.config["download"].get("delete_cache_after_install", True):
            shutil.rmtree(task_folder(CACHE_DIR, task.id), ignore_errors=True)

        # Trigger auto-install hook if present
        if self._on_complete_hook:
            self._install(task)
        else:
            self._advance(task, "completed", "Ready to Play")

    def _download_file(self, url: str, dest_path: str, task: DownloadTask, max_retries: int = QUICK_TRIES,
                       opener: Optional[urllib.request.OpenerDirector] = None) -> bool:
        """Downloads a single file with resume support, auto-retry, and speed calculation. False when the
        player stopped it.

        The VR game mirror gets max_retries attempts per file, then False. Everything else counts only
        attempts in a row that brought nothing new, and then raises: TryLater when the network or the
        server is to blame (the worker goes on with it later, others are not held up), else what is wrong."""
        open_url = opener.open if opener else urllib.request.urlopen
        from_mirror = not task.game.download_url
        attempt = 0
        while not self._stopped(task):
            task.starts_over = False
            reached = task.reached
            try:
                return self._fetch(open_url, url, dest_path, task)
            except Exception as e:
                if from_mirror:
                    attempt += 1
                else:
                    task.retries += 1  # back to 0 with every new byte
                    attempt = task.retries
                print(f"[FrameLoad] Download attempt {attempt} error for {url}: {e}")
                if self._stopped(task):
                    return False
                task.speed_bps = 0.0
                task.eta_seconds = 0
                # A server that does not even answer costs a full timeout each time, while others wait in the queue.
                no_answer = isinstance(getattr(e, "reason", e), TimeoutError) and task.reached == reached
                if attempt < max_retries and (from_mirror or not no_answer):
                    self._advance(task, "downloading", "Connection lost. Trying again...")
                    self._sleep(task, 2 ** (attempt - 1))
                    continue
                if from_mirror:
                    return False
                if task.starts_over:
                    raise RuntimeError("The connection keeps breaking, and this server only sends the file from the "
                                       "start again. Try it on a better connection.") from e
                raise _why_it_failed(e, url) from e
        return False

    def _fetch(self, open_url: Callable, url: str, dest_path: str, task: DownloadTask) -> bool:
        """One request for what is still missing of a file. True when the file is complete, False when the
        player stopped it; raises when the connection ended before that."""
        size = os.path.getsize(dest_path) if os.path.isfile(dest_path) else 0
        headers = {"User-Agent": USER_AGENT}
        if size > 0:
            headers["Range"] = f"bytes={size}-"
        try:
            resp = open_url(urllib.request.Request(url, headers=headers), timeout=NETWORK_TIMEOUT)
        except urllib.error.HTTPError as e:
            e.close()
            if e.code != 416 or not size or not task.game.download_url:
                raise
            # Nothing comes after the bytes on disk: it was complete, or the server has another file by now.
            if _content_range(e.headers)[1] == size:
                return True
            os.remove(dest_path)
            return self._fetch(open_url, url, dest_path, task)

        with resp:
            start, total = _content_range(resp.headers)
            if resp.status == 206:  # Partial Content
                another_file = (task.game.source == "link" and task.total_bytes and total not in (None, task.total_bytes))
                if start not in (None, size) or another_file:
                    os.remove(dest_path)
                    raise ConnectionError("the server went on with another part or another file")
                mode = "ab"
            else:
                mode = "wb"
                task.starts_over = size > 0
                size = 0
            left = getattr(resp, "length", None)  # Content-Length; None when the server does not say
            if total is None and left is not None:
                total = size + left
            if total and not task.total_bytes and task.game.download_url:
                task.total_bytes = total  # a link's size is known only now

            last_time = time.time()
            bytes_in_interval = 0
            chunk_size = self.config["download"].get("chunk_size_kb", 1024) * 1024

            with open(dest_path, mode) as out_f:
                while total is None or size < total:
                    if self._stopped(task):
                        return False

                    chunk = resp.read1(chunk_size)
                    if not chunk:
                        break
                    out_f.write(chunk)
                    size += len(chunk)
                    bytes_in_interval += len(chunk)
                    task.downloaded_bytes = size
                    if task.total_bytes > 0:
                        task.progress = min(1.0, size / task.total_bytes)
                    if size > task.reached:
                        task.reached = size
                        if task.retries:
                            task.retries = 0
                            self._advance(task, "downloading", "Downloading...")

                    now = time.time()
                    dt = now - last_time
                    if dt >= 0.5:
                        speed = bytes_in_interval / dt
                        # Exponential Moving Average for smooth speed display
                        task.speed_bps = task.speed_bps * 0.7 + speed * 0.3 if task.speed_bps else speed
                        bytes_in_interval = 0
                        last_time = now

                        if task.total_bytes > 0:
                            remaining_bytes = max(0, task.total_bytes - task.downloaded_bytes)
                            task.eta_seconds = int(remaining_bytes / max(task.speed_bps, 1.0))

            if total is not None and size < total:
                raise ConnectionError(f"the connection ended after {size} of {total} bytes")
        return True
