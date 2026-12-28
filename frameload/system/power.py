"""Keeps the headset awake while FrameLoad downloads, installs or ports, or when the player asks.

An inhibitor taken with systemd-inhibit blocks automatic sleep (and idle) for as long as its child
process runs. The child is `cat` reading a pipe from this process, so the inhibitor also ends if
FrameLoad's server dies. Whether Steam's own sleep timer on the Frame respects logind inhibitors
has not been confirmed on the headset. So FrameLoad looks for itself: the kernel's boot clock runs on
while the system sleeps and its monotonic clock does not, and what they drift apart while an inhibitor is
held is time the headset slept anyway. The self-test says so (history()). status() says whether one is
held; taking the headset off (displays off) is not affected either way.
"""
from __future__ import annotations

import contextlib
import itertools
import json
import os
import shutil
import subprocess
import threading
import time
from typing import Any, Dict, Iterator, Optional

from ..config import DATA_DIR
from .fsutil import write_json

HISTORY_FILE = os.path.join(DATA_DIR, "keep_awake.json")  # {"held": seconds, "slept": seconds, "last_slept": time}
SLEPT_LEAST = 5.0  # seconds the clocks must have drifted apart to count as sleep
INSTALLING, DOWNLOADING = "Installing {0}", "Downloading {0}"  # why the headset stays awake; {0}: a name

# Work that runs inside a request (installing a file picked in the Install File tab or sent from
# another device), by ticket. The downloader and porting jobs report their own state.
_work: Dict[int, str] = {}
_work_lock = threading.Lock()
_tickets = itertools.count(1)


def asleep_seconds() -> Optional[float]:
    """How long the system has slept since it booted; None where the kernel does not tell."""
    try:
        return time.clock_gettime(time.CLOCK_BOOTTIME) - time.clock_gettime(time.CLOCK_MONOTONIC)
    except (AttributeError, OSError):
        return None


def history() -> Dict[str, float]:
    """How long FrameLoad has kept the headset awake so far, and how much of that it slept all the same."""
    try:
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return {key: float(data.get(key) or 0) for key in ("held", "slept", "last_slept")}
    except (OSError, ValueError, AttributeError, TypeError):
        return {"held": 0.0, "slept": 0.0, "last_slept": 0.0}


class KeepAwake:
    _lock = threading.Lock()
    _since: Optional[float] = None  # time.monotonic() when the present inhibitor was taken
    _asleep = 0.0                   # asleep_seconds() then
    _proc: Optional[subprocess.Popen] = None
    _reason = ""
    manual_until = 0.0  # epoch seconds; float("inf") = until switched off

    @classmethod
    def available(cls) -> bool:
        return shutil.which("systemd-inhibit") is not None

    @classmethod
    def held(cls) -> bool:
        return cls._proc is not None and cls._proc.poll() is None

    @classmethod
    def _hold(cls, reason: str) -> None:
        if cls.held():
            cls._reason = reason
            return
        if not cls.available():
            return
        try:
            cls._proc = subprocess.Popen(
                ["systemd-inhibit", "--what=sleep:idle", "--who=FrameLoad", f"--why={reason}", "--mode=block", "cat"],
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            cls._reason = reason
            cls._since, cls._asleep = time.monotonic(), asleep_seconds() or 0.0
        except OSError:
            cls._proc = None

    @classmethod
    def _note(cls, done: bool) -> None:
        """Keeps what happened while the inhibitor was held: when it goes, and at once when the headset slept."""
        if cls._since is None or not cls.held():  # systemd-inhibit ended by itself: nothing was promised since
            cls._since = None
            return
        slept = (asleep_seconds() or 0.0) - cls._asleep
        if slept < SLEPT_LEAST:
            slept = 0.0
            if not done:
                return
        kept, held = history(), time.monotonic() - cls._since
        if slept:
            print(f"[FrameLoad] The headset slept for {slept:.0f} s although FrameLoad kept it awake ({cls._reason}).")
        try:
            write_json(HISTORY_FILE, {"held": round(kept["held"] + held), "slept": round(kept["slept"] + slept),
                                      "last_slept": round(time.time()) if slept else kept["last_slept"]})
        except OSError:
            pass
        cls._since, cls._asleep = (None, 0.0) if done else (time.monotonic(), cls._asleep + slept)

    @classmethod
    def _release(cls) -> None:
        cls._note(done=True)
        proc, cls._proc, cls._reason = cls._proc, None, ""
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()  # cat ends at end of input, and the inhibitor with it
            proc.wait(timeout=3)
        except (OSError, subprocess.SubprocessError):
            try:
                proc.kill()
            except OSError:
                pass

    @classmethod
    def update(cls, busy_reason: str = "") -> None:
        """Holds the inhibitor while there is work (busy_reason) or the manual switch is on."""
        with cls._lock:
            cls._note(done=False)
            manual = cls.manual_until > time.time()
            if not manual:
                cls.manual_until = 0.0
            reason = busy_reason or ("Kept awake from FrameLoad" if manual else "")
            if reason:
                cls._hold(reason)
            else:
                cls._release()

    @classmethod
    def set_manual(cls, hours: float) -> None:
        """hours > 0: stay awake that long; hours < 0: until switched off; 0: switch off."""
        cls.manual_until = float("inf") if hours < 0 else (time.time() + hours * 3600 if hours > 0 else 0.0)

    @classmethod
    def status(cls) -> Dict[str, Any]:
        manual = cls.manual_until > time.time()
        return {
            "available": cls.available(),
            "held": cls.held(),
            "reason": cls._reason if cls.held() else "",
            "manual": manual,
            "manual_until": None if cls.manual_until == float("inf") or not manual else int(cls.manual_until),
        }


@contextlib.contextmanager
def busy(reason: str) -> Iterator[None]:
    """Counts as work that sleep would interrupt (see busy_reason) until the block ends, failed or not."""
    with _work_lock:
        ticket = next(_tickets)
        _work[ticket] = reason
    try:
        yield
    finally:
        with _work_lock:
            _work.pop(ticket, None)


def busy_reason(downloader: Any = None) -> str:
    """What FrameLoad is doing that sleep would interrupt, '' when nothing."""
    from ..installer import porting
    job = porting.PortingJobs.active_id()
    if job:
        current = porting.PortingJobs.get(job) or {}
        return "Porting a game" if current.get("kind") == "port" else "Downloading the porting tools"
    with _work_lock:
        if _work:
            return next(iter(_work.values()))
    if downloader is not None:
        try:
            for task in downloader.get_all_tasks():
                # A lost connection is often back within minutes. After about five (ten attempts) the headset
                # may sleep; the download goes on when it wakes up.
                if (task.get("status") in ("downloading", "waiting", "decompressing", "installing", "queued")
                        and task.get("retries", 0) < 10):
                    name = (task.get("game") or {}).get("name") or "a game"
                    return (INSTALLING if task.get("status") == "installing" else DOWNLOADING).format(name)
        except Exception:
            pass
    return ""
