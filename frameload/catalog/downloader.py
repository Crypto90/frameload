"""Download queue manager with resumption and speed tracking."""
from __future__ import annotations

import contextlib
import dataclasses
import errno
import hashlib
import http.client
import itertools
import json
import os
import re
import shutil
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from ..config import CACHE_DIR, Config, DATA_DIR, has_own_mirror, mirror_enabled
from ..installer import placing
from ..installer.apk_analysis import inspect_apk
from ..system.fsutil import GameBusy, game_change, is_valid_package, write_json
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

LIST_FILE = "downloads.json"  # in DATA_DIR: what is not finished, for the next start (Downloader.restore)
MAX_RESTARTS = 3  # a download during which FrameLoad was restarted this often goes on only when the player says so

RELEASES_DIR = "releases"  # below DATA_DIR: unpacked mirror releases, each in its own task_folder()

NETWORK_TIMEOUT = 20  # seconds without an answer or a byte
QUICK_TRIES = 3  # attempts within a few seconds; after them only a download that is not from the mirror goes on:
RETRY_LATER = (5, 15, 30, 60)  # seconds until it is tried again; the last one repeats
GAME_CHECK = 5  # seconds between two looks whether a running game was closed, so that its update can be installed
DISK_ERRORS = (errno.ENOSPC, errno.EDQUOT, errno.EFBIG, errno.EIO, errno.EROFS, errno.EACCES, errno.ENOENT)


class DownloadConflict(RuntimeError):
    """Another download of the same package is already queued or running."""


class CutShort(ConnectionError):
    """The answer ended before the file did, or was another part of it."""


class TryLater(RuntimeError):
    """No connection right now. The worker takes the download up again by itself; the message says so."""


def folder_name(name: Any) -> str:
    """What a task's folders are called, from its DownloadTask.folder. FrameLoad's own ids are MD5 sums. Any other
    name was written by a catalog, so it is hashed: it can neither lead out of a folder nor name a neighbour
    (cache/framebridge)."""
    name = str(name)
    if re.fullmatch(r"[0-9a-f]{32}", name):
        return name
    return hashlib.md5(name.encode("utf-8", "replace")).hexdigest()


def task_folder(root: str, name: str) -> str:
    """The folder below root that belongs to this task (DownloadTask.folder) alone. Refuses one that is a link to
    another place."""
    path = os.path.join(root, folder_name(name))
    if os.path.realpath(path) != os.path.join(os.path.realpath(root), folder_name(name)):
        raise RuntimeError(f"{path} is a link to another place. Delete it and try again.")
    return path


def _package_in(task: DownloadTask) -> str:
    """The app a finished download installs, as its APK says: a link names none, and a mirror's list can be wrong."""
    try:
        analysis = inspect_apk(task.target_apk)
    except Exception:  # no APK: the installer says what is wrong with it
        return task.game.package_name
    return analysis.package_name if analysis.manifest_parsed else task.game.package_name


def _installed(package: str) -> str:
    """The package when that app is in the library, else ''. For DownloadTask.updates."""
    return package if placing.installed_places(package) else ""


def _content_range(headers: Any) -> Tuple[Optional[int], Optional[int]]:
    """(first byte, size of the whole file) of a Content-Range header; None for what it does not say."""
    match = re.match(r"bytes (?:(\d+)-\d+|\*)/(\d+|\*)", headers.get("Content-Range") or "")
    start, total = match.groups() if match else (None, None)
    return int(start) if start else None, int(total) if total and total != "*" else None


def _checks_out(path: str, task: DownloadTask) -> bool:
    """Whether a file is the one the catalog means. False without a checksum."""
    return bool(task.game.sha256) and _sha256_file(path) == task.game.sha256.lower()


def _why_it_failed(error: Exception, url: str, link: bool = False) -> RuntimeError:
    """What to tell the player about a failed download: TryLater when it goes on by itself. link: it came from an
    install link, not from a list in Browse."""
    host = urllib.parse.urlsplit(url).hostname or "the server"
    if isinstance(error, urllib.error.HTTPError):
        if error.code >= 500 or error.code in (408, 425, 429):
            return TryLater(f"{host} is busy or has a problem (error {error.code}). The download goes on by itself.")
        if error.code in (404, 410):
            return RuntimeError(f"The file is not there any more ({host}, error {error.code}). Get a new link." if link else
                                f"The file is not there any more ({host}, error {error.code}). Press Sync Catalog in "
                                "Browse, then install the app again.")
        return RuntimeError(f"{host} refused the download (error {error.code}). Get a new link." if link else
                            f"{host} refused the download (error {error.code}). Try again later.")
    cause = error.reason if isinstance(error, urllib.error.URLError) else error
    if isinstance(cause, ssl.SSLCertVerificationError):
        return RuntimeError(f"The connection to {host} is not secure, so nothing was downloaded. If this Wi-Fi has a "
                            "sign-in page, sign in first. Also check the headset's date and time. Then press Retry.")
    if isinstance(cause, OSError) and not isinstance(cause, ssl.SSLError) and cause.errno in DISK_ERRORS:
        return RuntimeError(f"The download could not be saved: {cause.strerror}. Check the free space and try again.")
    if isinstance(cause, (OSError, http.client.IncompleteRead, http.client.BadStatusLine)):
        return TryLater(f"No connection to {host}. The download goes on by itself when the connection is back.")
    return RuntimeError(f"Download failed: {cause}")


class OtherInstall(RuntimeError):
    """Another download is being installed right now."""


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
        self._list_file = ""  # downloads.json; the server alone keeps one (restore)
        self._remembered: Any = None
        self._start_worker()

    @classmethod
    def get(cls) -> Downloader:
        if cls._instance is None:
            cls._instance = Downloader()
        return cls._instance

    def set_complete_hook(self, hook: Callable[[DownloadTask], None]) -> None:
        self._on_complete_hook = hook

    def restore(self) -> None:
        """Brings back what was not finished when FrameLoad ended, and keeps downloads.json up to date from now on.

        Apps from an app source and install links go on by themselves. Games from the VR game mirror are paused, and are
        gone while it is off. An install that was cut off goes on only when the player says so."""
        path = os.path.join(DATA_DIR, LIST_FILE)
        try:
            with open(path, "r", encoding="utf-8") as f:
                saved = json.load(f)
        except (OSError, ValueError):
            saved = []
        with self._lock:
            for entry in saved if isinstance(saved, list) else ():
                try:
                    task = self._restored(entry)
                except Exception as e:  # cut off, or changed by hand
                    print(f"[FrameLoad] A download could not be restored: {e!r}")
                    continue
                if task and task.id not in self.tasks:
                    self.tasks[task.id] = task
            self._list_file = path
            self._remember()
            self._queued.notify()

    def _restored(self, entry: Dict[str, Any]) -> Optional[DownloadTask]:
        """A task as downloads.json has it, or None when it is not to come back."""
        known = {f.name for f in dataclasses.fields(CatalogGame)}
        game = CatalogGame(**{k: v for k, v in entry["game"].items() if k in known})
        task = DownloadTask(id=str(entry["id"]), game=game, total_bytes=int(entry["total_bytes"]),
                            device_id=str(entry["device_id"]), device_chosen=bool(entry["device_chosen"]),
                            updates=str(entry["updates"]), restarts=int(entry["restarts"]), turn=next(self._turns))
        status, detail = entry["status"], str(entry["detail"])
        from_mirror = not game.download_url
        if status == "ready_to_install":  # with automatic installs off: the files are what the player wanted
            task.target_apk, task.extracted_path = str(entry["target_apk"]), str(entry["extracted_path"])
            if not os.path.exists(task.extracted_path):
                return None
        elif from_mirror:
            if not mirror_enabled():
                return None
            status, detail = "paused", ""
        elif status == "installing":
            if placing.installed_version(game.package_name) == game.version_code:
                return None  # only the note that it was finished is missing
            status, detail = "paused", "FrameLoad was restarted during the install. Press Resume to install it."
        elif status in ("queued", "downloading"):
            task.restarts += status == "downloading"  # it may be what ends FrameLoad each time
            status, detail = "queued", "Queued..."
            if task.restarts > MAX_RESTARTS:
                status, detail = "paused", "FrameLoad was restarted several times during this download. Press Resume to go on."
        elif status not in ("paused", "error"):
            return None
        task.status, task.status_detail = status, detail
        task.error_message = detail if status == "error" else ""
        with contextlib.suppress(OSError):
            task.downloaded_bytes = os.path.getsize(self._partial(task))
            task.progress = min(1.0, task.downloaded_bytes / task.total_bytes) if task.total_bytes else 0.0
        return task

    def _remember(self) -> None:
        """Writes downloads.json when something in it changed. Called with the lock held, after every change that the
        next start has to know: what is canceled or installed must not start again."""
        if not self._list_file:
            return
        tasks = []
        for task in sorted(self.tasks.values(), key=lambda t: t.turn):
            status = {"decompressing": "downloading", "waiting": "queued", "waiting_for_game": "queued",
                      "completed": "", "canceled": ""}.get(task.status, task.status)
            if status:
                tasks.append({"id": task.id, "status": status, "game": dataclasses.asdict(task.game),
                              "detail": task.error_message if status == "error" else task.status_detail
                              if status == "paused" else "", "total_bytes": task.total_bytes, "device_id": task.device_id,
                              "device_chosen": task.device_chosen, "updates": task.updates, "restarts": task.restarts,
                              "target_apk": task.target_apk, "extracted_path": task.extracted_path})
        if tasks == self._remembered:
            return
        try:
            write_json(self._list_file, tasks)
            self._remembered = tasks
        except OSError as e:
            print(f"[FrameLoad] The download list could not be saved: {e}")
            self._remembered = None
            with contextlib.suppress(OSError):  # no list is better than one that starts what was canceled
                os.remove(self._list_file)

    @staticmethod
    def _partial(task: DownloadTask) -> str:
        """The file an app is downloaded to. It is named after the checksum the catalog lists, so the bytes of one
        version are never continued with those of the next."""
        return os.path.join(task_folder(CACHE_DIR, task.folder), f"{folder_name((task.game.sha256 or '').lower() or task.folder)}.apk")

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
        updates = _installed(game.package_name)
        with self._lock:
            task = self.tasks.get(game.id)
            same = task and bool(task.game.download_url) == bool(game.download_url)  # see DownloadTask.folder
            if task and same and task.status in ACTIVE_STATES:
                if task.status in ("paused", "waiting"):  # Install was pressed again: go on with it
                    if task is not self._active:
                        task.game = game  # the catalog may list a newer version by now
                        task.total_bytes = game.size_bytes or task.total_bytes
                    if device_id:
                        task.device_id, task.device_chosen = drive, True
                    self._go_on(task, updates)
                # Asked for now: an app uninstalled meanwhile is wanted again. A link names its app only in the APK.
                task.updates = updates or _installed(task.updates)
                self._remember()
                return task
            other = task if task and task.status in ACTIVE_STATES else self._other_download(game)
            if other:
                name, source = other.game.name, other.game.source_name
                raise DownloadConflict(f"{name} is already being downloaded from {source}. Wait until it has finished, or "
                                       "cancel it first." if source else
                                       f"{name} is already being downloaded. Wait until it has finished, or cancel it first.")

            task = DownloadTask(
                id=game.id,
                game=game,
                total_bytes=game.size_bytes,
                device_id=drive,
                device_chosen=bool(device_id),
            )
            self.tasks[game.id] = task
            self._go_on(task, updates)
            return task

    def _go_on(self, task: DownloadTask, updates: str) -> None:
        """Queues a task. One the worker is still busy with, because it has not noticed the pause yet, just
        runs on. Called with the lock held."""
        task.updates = updates
        task.retries = task.reached = task.ends_at = task.restarts = 0
        task.error_message = ""
        if task.status == "paused" and task is self._active and not task.stopped:
            task.status = "downloading"
            task.status_detail = "Downloading..."
            self._remember()
            return
        task.status = "queued"
        task.status_detail = "Queued..."
        task.turn = next(self._turns)
        self._remember()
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
            if task.status == "waiting_for_game":
                self._drop_release(task)
            task.status = "canceled"
            task.speed_bps = 0.0
            task.eta_seconds = 0
            task.status_detail = "Canceled"
            self._remember()
            return True

    def _drop_release(self, task: DownloadTask) -> None:
        """An unpacked release that waits to be installed takes gigabytes nobody sees: it goes with its task."""
        with contextlib.suppress(RuntimeError):
            shutil.rmtree(task_folder(os.path.join(DATA_DIR, RELEASES_DIR), task.folder), ignore_errors=True)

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
            self._remember()
            return True

    def resume_task(self, task_id: str) -> bool:
        """Resume, Retry and Try Now. False when the task is already on its way (a double tap)."""
        task = self.get_task(task_id)
        updates = _installed(task.game.package_name) if task else ""
        with self._lock:
            task = self.tasks.get(task_id)
            if not task or task.status not in ("paused", "waiting", "error") or self._other_download(task.game):
                return False
            self._go_on(task, updates)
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
            if task.status == "waiting_for_game":
                self._drop_release(task)
            if task is self._active or task.status == "waiting_for_game":
                task.status = "canceled"
            del self.tasks[task_id]
            self._remember()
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
            self._remember()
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
                self._remember()  # a restart now is no restart during the download
                return
        self._failed(task, error)

    def _failed(self, task: DownloadTask, error: Exception) -> None:
        with self._lock:
            if self._stopped(task):
                return
            task.status = "error"
            task.error_message = str(error)
            self._remember()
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
            self._remember()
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
        game_dir = task_folder(CACHE_DIR, task.folder)
        os.makedirs(game_dir, exist_ok=True)
        dest_file = self._partial(task)
        for name in set(os.listdir(game_dir)) - {os.path.basename(dest_file)}:  # of another version, never finished
            with contextlib.suppress(OSError):
                os.remove(os.path.join(game_dir, name))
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
        """Hands a complete download to the installer, now or as soon as its game allows it."""
        if not self.config["download"].get("auto_install_on_download", True):
            self._advance(task, "ready_to_install", "Downloaded")
            return
        package = _package_in(task)
        updates = _installed(package)
        with self._lock:
            task.waits_for = package
            task.updates = updates or task.updates
        self._try_install(task)
        if task.status == "canceled":  # before its turn came
            self._drop_release(task)

    def _try_install(self, task: DownloadTask) -> None:
        """Installs a complete download. While its game runs (or is being moved, backed up ...) the files stay as
        they are and the task waits for that; other downloads go on meanwhile. The task is `installing`, which
        cannot be canceled, only once nothing else can change the game."""
        from ..manager.installed import InstalledManager

        package = task.waits_for
        try:
            with self._turn_to_install():
                if placing.is_running(package):
                    title = (InstalledManager.get_game(package) or {}).get("title") or task.game.name
                    raise placing.GameRunning(title, package)
                with game_change(package, "updated") if is_valid_package(package) else contextlib.nullcontext():
                    if self._was_uninstalled(task) or not self._advance(task, "installing", "Installing..."):
                        return
                    self._on_complete_hook(task)  # sets the final status and detail
                    with self._lock:
                        self._remember()  # before the game is let go
        except (GameBusy, OtherInstall) as e:
            with self._lock:
                if self._stopped(task):
                    return
                task.status = "waiting_for_game"
                task.status_detail = (f"Installs when you close {e.title}" if isinstance(e, placing.GameRunning) else
                                      "Installs as soon as the other install is done" if isinstance(e, OtherInstall) else
                                      "Installs as soon as this game's move, backup or other change is done")
                if self._installer is None:
                    self._installer = threading.Thread(target=self._install_waiting, daemon=True)
                    self._installer.start()
            return
        if task.status == "error":  # the drive may be full because of it, and a retry unpacks it anew
            self._drop_release(task)
        # The install copied the files: what was downloaded and unpacked is a second copy of them.
        if task.status == "completed" and self.config["download"].get("delete_cache_after_install", True):
            for root in (CACHE_DIR, os.path.join(DATA_DIR, RELEASES_DIR)):
                shutil.rmtree(task_folder(root, task.folder), ignore_errors=True)

    @contextlib.contextmanager
    def _turn_to_install(self) -> Iterator[None]:
        if not self._one_install.acquire(blocking=False):
            raise OtherInstall()
        try:
            yield
        finally:
            self._one_install.release()

    def _was_uninstalled(self, task: DownloadTask) -> bool:
        """Ends an update whose app is not there any more: it would bring the app back, without its saves. Asked
        while the install holds the game, so an uninstall is either over or has to wait, wherever it was started."""
        if not task.updates or _installed(task.updates):
            return False
        with self._lock:
            if not self._stopped(task):
                self._drop_release(task)
                task.status = "canceled"
                task.status_detail = "This app is not in the library any more, so its update was not installed."
                self._remember()
        return True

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
                    self._try_install(task)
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
        game_dir = task_folder(CACHE_DIR, task.folder)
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
        extract_dest = task_folder(releases, task.folder)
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
            self._drop_release(task)  # the next attempt unpacks it anew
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
            shutil.rmtree(task_folder(CACHE_DIR, task.folder), ignore_errors=True)

        # Trigger auto-install hook if present
        if self._on_complete_hook:
            self._install(task)
        else:
            self._advance(task, "completed", "Ready to Play")

    def _download_file(self, url: str, dest_path: str, task: DownloadTask, max_retries: int = QUICK_TRIES,
                       opener: Optional[urllib.request.OpenerDirector] = None) -> bool:
        """Downloads a single file with resume support, auto-retry, and speed calculation. False when the
        player stopped it.

        The VR game mirror gets max_retries attempts per file, then False; a file it ends early is not continued
        but a failed download (on purpose, see AGENTS.md). Everything else counts only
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
                if from_mirror and isinstance(e, CutShort):
                    raise RuntimeError("The mirror's download ended early. Press Retry to try it again.") from e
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
                raise _why_it_failed(e, url, link=task.game.source == "link") from e
        return False

    def _fetch_anew(self, open_url: Callable, url: str, dest_path: str, task: DownloadTask) -> bool:
        """What is on disk is of no use. Counts as starting over, so a server that does this each time gets no
        endless attempts."""
        task.starts_over = True
        os.remove(dest_path)
        return self._fetch(open_url, url, dest_path, task)

    def _fetch(self, open_url: Callable, url: str, dest_path: str, task: DownloadTask) -> bool:
        """One request for what is still missing of a file. True when the file is complete, False when the
        player stopped it; raises when the connection ended before that."""
        own_address = bool(task.game.download_url)  # it is not from the mirror
        size = os.path.getsize(dest_path) if os.path.isfile(dest_path) else 0
        headers = {"User-Agent": USER_AGENT}
        if size > 0:
            headers["Range"] = f"bytes={size}-"
        try:
            resp = open_url(urllib.request.Request(url, headers=headers), timeout=NETWORK_TIMEOUT)
        except urllib.error.HTTPError as e:
            e.close()
            if e.code != 416 or not size or not own_address:
                raise
            # Nothing comes after the bytes on disk: the file is complete, or the server has another one by now. When
            # it does not tell the size, the file is fetched again, and is complete if it ends at the same byte.
            whole = _content_range(e.headers)[1]
            if whole == size or (whole is None and (task.ends_at == size or _checks_out(dest_path, task))):
                return True
            task.ends_at = size
            return self._fetch_anew(open_url, url, dest_path, task)

        with resp:
            start, whole = _content_range(resp.headers)
            left = getattr(resp, "length", None)  # Content-Length; None when the server does not say
            chunked = getattr(resp, "chunked", False)
            if resp.status == 206:  # Partial Content
                if start not in (None, size):
                    with contextlib.suppress(FileNotFoundError):
                        os.remove(dest_path)
                    raise CutShort("the server went on with another part of the file")
                if size and task.game.source == "link" and whole and task.total_bytes and whole != task.total_bytes:
                    resp.close()  # another file by now
                    return self._fetch_anew(open_url, url, dest_path, task)
                mode = "ab"
            else:
                mode = "wb"
                task.starts_over = task.starts_over or size > 0
                size = 0
                whole = left if whole is None else whole
            end = None if left is None else size + left  # of this answer
            total = end if whole is None else whole
            if own_address and not task.game.size_bytes and (mode == "wb" or not task.total_bytes):
                task.total_bytes = total or (0 if chunked else task.total_bytes)  # a link's size is known only now
                with self._lock:
                    self._remember()
            if own_address and whole is None and (mode == "ab" or not chunked):
                # The size of the whole file is missing in this answer. (The last of the chunks would mark the end.)
                total = max(total or 0, task.total_bytes) or None

            last_time = time.time()
            bytes_in_interval = 0
            chunk_size = self.config["download"].get("chunk_size_kb", 1024) * 1024

            with open(dest_path, mode) as out_f:
                while whole is None or size < whole:
                    if self._stopped(task):
                        return False

                    try:
                        chunk = resp.read1(chunk_size)
                    except http.client.IncompleteRead:  # newer Pythons notice a short answer themselves
                        if left is None:
                            raise
                        break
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

            if total is not None and size < total and not (whole is None and _checks_out(dest_path, task)):
                raise CutShort(f"the connection ended after {size} of {total} bytes")
        return True
