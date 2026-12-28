"""Freeze guard: ends a game before it takes the whole headset down with it.

Two kinds of freezes are seen on the Frame. A game that leaks memory (FramePort's notes record games
growing by gigabytes until the headset swaps, then nothing responds, not even the Steam button) runs the
system out of memory. A game that hangs, often the graphics processor with it, leaves a picture that
moves with the head; one such freeze ended in a restart of the headset. Three independent switches,
for games started through FrameLoad's launcher:

1. A memory limit on the game's container (`podman update`), a little below the headset's RAM, so the
   kernel ends the game when it reaches the limit instead of stalling everything.
2. A memory watchdog that samples memory pressure (PSI) and free memory every 2 s while a game runs
   and stops the game when the headset is about to stall.
3. Stopping a game whose picture froze (on by default, after 30 s). FrameBridge writes a `pacing:` line
   about every 5 s while the game draws. FrameLoad waits while the headset is asleep, the Steam menu is
   open or the game is in the background, and while the game still keeps the graphics processor busy
   (a loading screen, a logcat mirror that ended). VR games without FrameBridge are judged by their GPU
   time alone and only stopped when the headset is known to be in use; 2D apps are never judged.
   With the switch off, a frozen picture is still reported.

Ages use time.monotonic(): a clock change or a suspended headset does not age a game.

Every game session that ends is handed to sessions.finalize(), whatever the switches say, for the
"What happened" dialog.
"""
from __future__ import annotations

import glob
import math
import os
import re
import subprocess
import threading
import time
from collections import deque
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

from .. import config
from ..config import HOME, STEAM_DIR
from ..system import perf
from . import sessions as records

# FrameBridge's pacing line (every 5 s while xrEndFrame runs) and its focus log (session_fixes.c), and
# the 2 s pacing line of games bridged from VrApi.
# launch.log has logcat's threadtime format ("I FrameBridge: pacing: ..."); the container is asked with
# `logcat -v brief` ("I/FrameBridge( 1234): pacing: ...").
FRAME_RE = re.compile(rb"FrameBridge(?:\(\s*\d+\))?: (?:pacing: ([0-9.]+) fps|focus: (lost|back after|session ending))"
                      rb"|OVRPortVrApi: pacing 2s: waits=([1-9]\d*)")
HMD_STATE_RE = re.compile(rb"\[CCVTrackedHmdDriver\] in State(\w+)")
CONTAINER_PREFIX = "lepton-steamlaunch-"
PSI_FULL_LIMIT = 20.0     # % of the last 10 s in which every task waited for memory
PSI_SAMPLES = 3           # consecutive samples (2 s apart) above the limit
KILL_WAIT = 1.0           # s the kernel gets to end a container
OOM_BEFORE_END = 60       # s a session may go on after the kernel killed a process of it for memory
LOW_MEMORY_SHARE = 0.03   # available memory below 3 % of RAM ...
SWAP_FULL_SHARE = 0.85    # ... with swap (if any) this full
RESERVE_BYTES = int(2.5 * 1024 ** 3)  # left to SteamVR, Steam and the system when a game is limited
DEFAULT_SETTINGS = {"enabled": True, "memory_limit": True, "stop_frozen": True, "frozen_seconds": 30,
                    "report_crashes": True}
FROZEN_CHOICES = (15, 30, 60, 120)
SETTINGS_VERSION = 2
# v1.3.5-1.3.7 saved these two with every change (off, 90 s); version 2 gives them the new defaults once.
RESET_BEFORE_V2 = ("stop_frozen", "frozen_seconds")
MAX_LOG_READ = 1 << 20    # bytes of launch.log read per tick; a larger backlog is skipped to its end
GAP_GRACE = 10.0          # s between two ticks after which every game gets a fresh start
FOCUS_WAIT_MAX = 120      # s a game in the background is waited for (a frozen one never logs "back")
GPU_ALIVE = 0.05          # share of the GPU's time a drawing game keeps it busy, at least
GPU_IDLE = 0.01           # below this a game draws nothing
GPU_DRAW_TICKS = 3        # ticks in a row above GPU_ALIVE before a game without FrameBridge counts as drawing
LOADING_WAIT_MAX = 120    # s a game without a new picture is waited for while it loads (reads files, computes)
LOADING_WINDOW = 10       # s before the limit from which on that is looked at
LOADING_READ = 512 * 1024  # bytes a second a loading game reads from the drive, at least (music and video read less)
LOADING_CPU = 0.25        # or the share of a core its main thread uses
HMD_LOG_MAX = 8 << 20     # bytes of vrserver.txt searched backwards for the headset's state
HMD_LOG_BLOCK = 256 << 10
SWEEP_SECONDS = 30        # how often ends the guard did not see are looked for
ASLEEP = "the headset is asleep"
STEAM_MENU = "the Steam menu is open"
LOADING = "it is still loading"


def snap_frozen_seconds(value: Any) -> int:
    """One of FROZEN_CHOICES: the nearest, a tie going to the longer wait; 30 for anything unusable."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 30
    if not math.isfinite(number) or number <= 0:
        return 30
    return min(FROZEN_CHOICES, key=lambda c: (abs(c - number), -c))


def held_flocks(proc: str = "/proc") -> Dict[int, str]:
    """The files someone holds an flock on (inode) and the process that took it. Reading /proc/locks takes no
    lock itself, so it can never make a launch.sh think its game is already starting."""
    held = {}
    try:
        with open(os.path.join(proc, "locks"), "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                parts = line.replace("->", " ").split()
                if len(parts) >= 6 and parts[1] == "FLOCK":
                    try:
                        held.setdefault(int(parts[5].rsplit(":", 1)[-1]), parts[4])
                    except ValueError:
                        continue
    except OSError:
        pass
    return held


def held_flock_inodes(proc: str = "/proc") -> set:
    return set(held_flocks(proc))


def installed_games() -> List[Dict[str, Any]]:
    """package, title, appid, folder, VR or not and FrameBridge or not of every installed game, without
    asking podman."""
    from .installed import InstalledManager, read_record
    games = []
    try:
        anchors = InstalledManager.get_all_anchor_dirs()
    except Exception:
        anchors = []
    for anchor in anchors:
        for dep_path in glob.glob(os.path.join(glob.escape(anchor.get("path") or ""), "*", "deployment.json")):
            dep = read_record(dep_path, anchor)
            if dep:
                games.append({"package": dep["package"],
                              "title": dep.get("title") or "", "appid": dep.get("appid"), "base": dep["base"],
                              "vr": bool(dep.get("is_vr", dep.get("kind", "quest") == "quest")),
                              "framebridge": bool(dep.get("framebridge"))})
    return games


MIRROR_DEAD_RE = re.compile(rb"logcat: Unexpected EOF!|Logcat read failure")


def launch_start(game: Dict[str, Any]) -> int:
    """When launch.sh last started the game (its .last_played), 0 if unknown: tells two sessions apart."""
    try:
        with open(os.path.join(game["base"], ".last_played"), "r", encoding="utf-8") as f:
            return int(float(f.read().strip() or 0))
    except (OSError, ValueError, KeyError):
        return 0


def container_pacing(appid: Any) -> Optional[bytes]:
    """FrameBridge's newest pacing line read from the game's container (None when it cannot be asked)."""
    if not appid:
        return None
    from ..system.steam_ui import container_logcat
    lines = [line for line in container_logcat(appid).splitlines() if b"pacing:" in line]
    return lines[-1] if lines else None


def running_games(games: List[Dict[str, Any]], proc: str = "/proc") -> List[Dict[str, Any]]:
    """The games whose launch.sh holds its launch lock right now. FrameLoad takes that lock too while it replaces
    a game's files, together with the game's change lock (fsutil.game_change): such a game does not run."""
    held = held_flocks(proc)
    if not held:
        return []
    out = []
    for game in games:
        try:
            holder = held.get(os.stat(os.path.join(game["base"], ".launch.lock")).st_ino)
        except OSError:
            continue
        if holder and holder not in (str(os.getpid()), _changed_by(game.get("package"), held)):
            out.append(game)
    return out


def open_apps() -> List[Dict[str, Any]]:
    """Every installed game and app that runs right now, also what holds no launch lock: Windows and Linux apps, and games
    with a launcher of FramePort's. For whoever restarts FrameLoad's server: what it started itself ends with it."""
    from ..installer import placing
    from .launcher import CONTAINER_PREFIX, GameLauncher
    games = installed_games()
    found = running_games(games)
    others = [game for game in games if game not in found]
    android = {game["base"] for game in others if os.path.isdir(os.path.join(game["base"], "lepton-app"))}
    containers = GameLauncher.running_containers() if android else []
    return found + [game for game in others if (f"{CONTAINER_PREFIX}{game['appid']}" in containers if game["base"] in android
                                                else placing.program_runs(game["base"]))]


def _changed_by(package: Any, held: Dict[int, str]) -> Optional[str]:
    """The process that is changing a game right now: this one, or `frameload` in a terminal."""
    try:
        return held.get(os.stat(os.path.join(config.DATA_DIR, "locks", str(package))).st_ino)
    except OSError:
        return None


GPU_HISTORY = 720  # GPU shares kept per session (one per tick)


def share_percentile(values: List[float], q: float) -> Optional[float]:
    """The q-th share of a session (0.8: 80 % of the samples were at or below it); None with too few samples."""
    if len(values) < 6:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(q * len(ordered)))], 3)


def memory_limit_bytes(total: int) -> int:
    return max(4 * 1024 ** 3, total - RESERVE_BYTES)


def container_cgroup(container: str, cgroup_root: str = "/sys/fs/cgroup", proc: str = "/proc") -> Optional[str]:
    """The cgroup v2 folder of a running container, from its main process; None when unknown."""
    try:
        out = subprocess.run(["podman", "inspect", "--format", "{{.State.Pid}}", container],
                             capture_output=True, text=True, timeout=10)
        pid = int(out.stdout.strip() or 0) if out.returncode == 0 else 0
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if pid <= 0:
        return None
    try:
        with open(os.path.join(proc, str(pid), "cgroup"), encoding="utf-8") as f:
            for line in f:
                if line.startswith("0::"):
                    path = os.path.join(cgroup_root, line[3:].strip().lstrip("/"))
                    return path if os.path.isfile(os.path.join(path, "memory.max")) else None
    except OSError:
        return None
    return None


def kill_cgroup(cgroup: Optional[str], wait: float = KILL_WAIT) -> bool:
    """Has the kernel end every process of a container, without podman, which can take half a minute when the headset
    is short of memory. True once they are gone. Only for a container's own cgroup: where podman makes none, a game's
    processes are in the one of whoever started it, which is Steam's."""
    if not cgroup or "/libpod-" not in cgroup:
        return False
    try:
        with open(os.path.join(cgroup, "cgroup.kill"), "w", encoding="utf-8") as f:
            f.write("1")
    except OSError:
        return False
    end = time.monotonic() + wait
    while _cgroup_value(cgroup, "cgroup.events", "populated") not in (0, None):  # None: podman has removed it
        if time.monotonic() > end:
            return False
        time.sleep(0.05)
    return True


def _cgroup_value(cgroup: str, name: str, key: str) -> Optional[int]:
    """One number of a cgroup file with lines "<key> <number>", None when it is not there."""
    try:
        with open(os.path.join(cgroup, name), encoding="utf-8") as f:
            return next((int(line.split()[1]) for line in f if line.startswith(key + " ")), None)
    except (OSError, ValueError, IndexError):
        return None


def write_memory_limit(cgroup: str, limit: int) -> str:
    """Writes memory.max (and 1 GiB of swap) into a cgroup v2 folder; '' on success."""
    try:
        with open(os.path.join(cgroup, "memory.max"), "w", encoding="utf-8") as f:
            f.write(str(limit))
    except OSError as e:
        return f"cannot write memory.max: {e.strerror or e}"
    try:
        with open(os.path.join(cgroup, "memory.swap.max"), "w", encoding="utf-8") as f:
            f.write(str(1024 ** 3))
    except OSError:
        pass  # no swap controller: the memory limit alone still holds
    return ""


def apply_memory_limit(container: str, total: int) -> str:
    """Limits a game container's memory; '' on success, else why it could not be done.

    Podman 5.0 refuses `podman update` for a container without a health check ("healthcheck-timeout must
    be at least 1 second"), so a failed update falls back to the container's own cgroup files."""
    limit = memory_limit_bytes(total)
    try:
        out = subprocess.run(["podman", "update", "--memory", str(limit), "--memory-swap", str(limit + 1024 ** 3),
                              container], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError) as e:
        return str(e)
    if out.returncode == 0:
        return ""
    reason = (out.stderr or out.stdout).strip().splitlines()[-1] if (out.stderr or out.stdout).strip() else "podman update failed"
    cgroup = container_cgroup(container)
    if cgroup and not write_memory_limit(cgroup, limit):
        return ""
    return reason


def memory_critical(mem: Optional[Dict[str, int]], psi: Optional[Dict[str, float]], history: Deque[float]) -> str:
    """Why the headset is about to stall, '' when it is not. history keeps recent PSI 'full' values."""
    if psi and "full" in psi:
        history.append(psi["full"])
        if len(history) >= PSI_SAMPLES and all(v >= PSI_FULL_LIMIT for v in list(history)[-PSI_SAMPLES:]):
            return "the headset spent {0}% of its time waiting for memory".format(round(psi["full"]))
    if mem and mem.get("total"):
        low = mem["available"] < mem["total"] * LOW_MEMORY_SHARE
        swap_full = not mem.get("swap_total") or mem["swap_used"] > mem["swap_total"] * SWAP_FULL_SHARE
        if low and swap_full:
            return "the headset ran out of memory"
    return ""


class HmdLog:
    """The headset's state from SteamVR's vrserver.txt, which has a line only when it changes. Read on from where the
    last look ended, so the state stays known however much SteamVR logs after it."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.head = b""  # its first bytes, with the time SteamVR started: it begins a new file every time
        self.pos = 0
        self.state: Optional[str] = None

    def read(self, path: str) -> Optional[str]:
        with self.lock, open(path, "rb") as f:
            head, size = f.read(200), f.seek(0, 2)
            if not self.head or not head.startswith(self.head) or size < self.pos:
                self.pos, self.state = 0, None
            self.head = head
            # Backwards from the end to the last look: the newest line decides, and a first look can be at many MB.
            first, end, rest = max(self.pos, size - HMD_LOG_MAX), size, b""
            if first > self.pos:
                self.state = None  # what is skipped may have changed it
            while end > first:
                start = max(first, end - HMD_LOG_BLOCK)
                f.seek(start)
                data = f.read(end - start) + rest
                if end == size:
                    self.pos = start + data.rfind(b"\n") + 1 if b"\n" in data else first  # a line not yet whole: again
                states = HMD_STATE_RE.findall(data)
                if states:
                    self.state = states[-1].decode("ascii", "replace")
                    break
                rest, end = data[:200], start  # a line cut by the block
            return self.state


_hmd_log = HmdLog()


def hmd_state() -> Optional[str]:
    """The headset's state from SteamVR's vrserver.txt ("Active", "Standby", ...); None when unknown.
    The pattern is FramePort's (agent _hmd_state)."""
    for logs in (os.path.join(STEAM_DIR, "logs"), os.path.join(HOME, ".local/share/Steam/logs"),
                 os.path.join(HOME, ".steam/steam/logs")):
        try:
            return _hmd_log.read(os.path.join(logs, "vrserver.txt"))
        except OSError:
            continue
    return None


def dashboard_visible() -> Optional[bool]:
    """Whether the Steam menu is open in the headset (read-only); None when Steam cannot be asked."""
    from ..system import steam_ui
    return steam_ui.dashboard_visible(timeout=3)


def kernel_gpu_lines(since_wall: float, package: str = "") -> List[str]:
    """Kernel lines about GPU hangs since a session started that may be the game's (at most 20)."""
    return records.gpu_hang_lines(records.kernel_lines(since_wall), package)[-20:]


def gpu_share(samples: Deque[Tuple[float, Optional[int]]], now: float, window: float) -> Optional[float]:
    """Share of the GPU's time a game used over the last `window` seconds; None when it cannot be told."""
    usable = [(t, ns) for t, ns in samples if ns is not None and t >= now - window - 1]
    if len(usable) < 2:
        return None
    (t0, ns0), (t1, ns1) = usable[0], usable[-1]
    if t1 - t0 < min(window, 10) / 2 or ns1 < ns0:
        return None
    return (ns1 - ns0) / ((t1 - t0) * 1e9)


class FreezeGuard:
    _lock = threading.Lock()
    _thread: Optional[threading.Thread] = None
    events: Deque[Dict[str, Any]] = deque(maxlen=20)
    _event_id = 0
    sessions: Dict[str, Dict[str, Any]] = {}  # package -> state of its running session
    _games: List[Dict[str, Any]] = []
    _games_at = 0.0
    _psi: Deque[float] = deque(maxlen=10)
    _last_stop = 0.0
    _last_tick = 0.0
    _swept_at = 0.0
    _asleep = False  # the headset, at the last look

    @staticmethod
    def run_async(target: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
        """Session records copy logs and ask the kernel's journal: never inside the 2 s tick."""
        threading.Thread(target=target, args=args, kwargs=kwargs, daemon=True, name="session-record").start()

    @staticmethod
    def settings() -> Dict[str, Any]:
        try:
            from ..config import Config
            saved = Config.get().get("guard", {}) or {}
        except Exception:
            saved = {}
        keys = [k for k in DEFAULT_SETTINGS if k in saved]
        if saved.get("version", 1) < SETTINGS_VERSION:
            keys = [k for k in keys if k not in RESET_BEFORE_V2]
        merged = dict(DEFAULT_SETTINGS)
        merged.update({k: saved[k] for k in keys})
        for key in DEFAULT_SETTINGS:
            merged[key] = snap_frozen_seconds(merged[key]) if key == "frozen_seconds" else bool(merged[key])
        return merged

    @staticmethod
    def save_settings(changes: Dict[str, Any]) -> Dict[str, Any]:
        from ..config import Config
        cfg = Config.get()
        current = cfg.raw.setdefault("guard", {})
        if current.get("version", 1) < SETTINGS_VERSION:
            for key in RESET_BEFORE_V2:
                current.pop(key, None)
        for key in DEFAULT_SETTINGS:
            if key in changes:
                value = changes[key]
                current[key] = snap_frozen_seconds(value) if key == "frozen_seconds" else bool(value)
        current["version"] = SETTINGS_VERSION
        cfg.save()
        return FreezeGuard.settings()

    @classmethod
    def record(cls, package: str, title: str, kind: str, message: str, **extra: Any) -> Dict[str, Any]:
        with cls._lock:
            cls._event_id += 1
            event = {"id": cls._event_id, "time": time.time(), "package": package, "title": title,
                     "kind": kind, "message": message, **extra}
            cls.events.append(event)
        print(f"[FrameLoad] Freeze guard: {title or package}: {message}")
        return event

    @classmethod
    def _frames(cls, game: Dict[str, Any], session: Dict[str, Any], now: float) -> None:
        """Follows the game's launch.log for FrameBridge's pacing and focus lines."""
        path = os.path.join(game["base"], "launch.log")
        try:
            size = os.path.getsize(path)
        except OSError:
            return
        pos = session.get("log_pos", 0)
        if size < pos:
            pos = 0  # a new launch truncated it
        if size <= pos:
            return
        skip_partial = size - pos > MAX_LOG_READ
        if skip_partial:
            pos = size - MAX_LOG_READ  # only the newest lines count; a backlog would make the game look stale
        try:
            with open(path, "rb") as f:
                f.seek(pos)
                data = f.read(size - pos)
        except OSError:
            return
        session["log_pos"] = pos + len(data)
        if skip_partial:
            data = data[data.find(b"\n") + 1:] if b"\n" in data else b""
        if MIRROR_DEAD_RE.search(data):
            session["mirror_dead"] = True  # its frames can only be seen in the container from now on
        for m in FRAME_RE.finditer(data):
            if m.group(1) or m.group(3):
                if m.group(1):
                    session["fps"] = float(m.group(1))
                session["last_frame"] = now
                session["frozen_reported"] = False
                session["paused"] = ""
            elif m.group(2) == b"back after":
                session["focus"] = "focused"
                session["last_frame"] = now  # the full wait starts again
            else:
                session["focus"] = "lost" if m.group(2) == b"lost" else "ended"
                session["focus_since"] = now

    @classmethod
    def _gpu(cls, game: Dict[str, Any], session: Dict[str, Any], now: float, proc: str) -> None:
        """Samples the GPU time of a VR game's processes. Process and device lists are kept for a while:
        finding them reads every process's name."""
        pids = session.get("pids") or []
        # Not found yet (Lepton still booting): look again every 10 s, not every tick.
        if now - session.get("pids_at", -1e9) >= (30 if pids else 10) or \
                (pids and not all(os.path.isdir(os.path.join(proc, str(p))) for p in pids)):
            new = perf.app_pids(game["package"], proc)
            if new != pids:
                session["gpu_samples"].clear()  # a new process starts its counter from zero
                session["fds"], session["fds_at"] = {}, -1e9
            session["pids"], session["pids_at"] = new, now
            session.setdefault("all_pids", set()).update(new)  # the kernel names a process it killed by its number
            pids = new
        fds = session.setdefault("fds", {})
        # Soon again when nothing is drawn: a game that made its device new would seem to stand still.
        if now - session.get("fds_at", -1e9) >= (60 if any(fds.values()) and (session.get("gpu") or 0) >= GPU_IDLE else 10):
            new_fds = {pid: perf.render_fds(pid, proc) for pid in pids}
            if new_fds != fds:
                # A render device found later brings all its earlier GPU time: no share against the old sum.
                session["gpu_samples"].clear()
            fds = new_fds
            session["fds"], session["fds_at"] = fds, now
        # Memory of the game's own processes, at most every 10 s: a growing number names a leak (Gargantua).
        if pids and now - session.get("mem_at", -1e9) >= 10:
            session["mem_at"] = now
            mem = perf.game_memory({pid: fds.get(pid, []) for pid in pids}, proc)
            session["mem_render_maps"] = mem.get("render_maps")
            for key in ("rss", "gpu"):
                value = mem.get(key)
                session[f"mem_{key}"] = value
                if value is not None:
                    session.setdefault(f"mem_{key}_first", (now, value))
                    session[f"mem_{key}_peak"] = max(value, session.get(f"mem_{key}_peak") or 0)
        ns = perf.gpu_time_ns(fds, proc) if pids else None
        samples = session["gpu_samples"]
        if ns is not None and samples and samples[-1][1] is not None and ns >= samples[-1][1] and now > samples[-1][0]:
            session["gpu"] = (ns - samples[-1][1]) / ((now - samples[-1][0]) * 1e9)
            # The whole session's shares, for its quality judgement (quality.py): the last one alone says little.
            history = session.setdefault("gpu_history", [])
            history.append(session["gpu"])
            del history[:-GPU_HISTORY]
        elif ns is None:
            session["gpu"] = None
        samples.append((now, ns))

    @staticmethod
    def _limit(name: str, session: Dict[str, Any], total: int) -> None:
        """Limits a game's memory (not with total 0) and looks up its cgroup. Beside the tick: podman can take half a minute
        when memory is short, and that is when the guard has to look."""
        try:
            if total:
                session["limit"] = apply_memory_limit(name, total) or "applied"
            session["cgroup"] = container_cgroup(name)
        finally:
            session["limiting"] = False

    @staticmethod
    def _wait_again(session: Dict[str, Any], now: float) -> None:
        """Nothing could be drawn until now: the wait for a new picture starts again."""
        for clock in ("last_frame", "gpu_active_at"):
            if session.get(clock):
                session[clock] = now
        session["gpu_samples"].clear()

    @classmethod
    def paused_reason(cls, session: Dict[str, Any], now: float) -> Tuple[str, Optional[str], Optional[bool]]:
        """Why a game that shows nothing new is not judged now: (reason, headset state, Steam menu open).
        Asked only when a game reaches the limit; an unknown state counts as awake."""
        state = hmd_state()
        if state and "standby" in state.lower():
            return ASLEEP, state, None
        if session.get("focus") in ("lost", "ended") and now - session.get("focus_since", now) < FOCUS_WAIT_MAX:
            return "it is in the background", state, None
        visible = dashboard_visible()
        if visible:
            return STEAM_MENU, state, visible
        return "", state, visible

    @classmethod
    def _waits(cls, session: Dict[str, Any], clock: str, now: float) -> Tuple[bool, Optional[str], Optional[bool]]:
        """At the limit: (still waiting, headset state, Steam menu open). `clock` is the session key the wait
        is counted from. The headset waking or the Steam menu closing is only seen at the next look, so
        the full wait starts again from there; a background game's 2 minutes are not extended."""
        reason, state, visible = cls.paused_reason(session, now)
        if reason or session.get("paused") in (ASLEEP, STEAM_MENU):
            session[clock], session["paused"] = now, reason
            return True, state, visible
        session["paused"] = ""
        return False, state, visible

    @classmethod
    def _stop(cls, game: Dict[str, Any], stop: Callable[[str], Any], kind: str, marker: str) -> bool:
        """Stops a game for the guard, leaving the marker the session's record is told by."""
        records.mark_stop(game["package"], "guard", kind, marker)
        try:
            result = stop(game["package"])
        except Exception as e:
            print(f"[FrameLoad] Freeze guard could not stop {game['package']}: {e}")
            result = {"success": False}
        # "It is not running." (podman did not list it) is no stop: the game may still run.
        ok = bool(result.get("success", True) and result.get("stopped", True)) if isinstance(result, dict) else True
        if not ok:
            records.clear_stop(game["package"])
        return ok

    @classmethod
    def cgroup_of(cls, package: Any) -> Optional[str]:
        """The cgroup of a running game's container, noted when its session began; None when unknown."""
        return (cls.sessions.get(package) or {}).get("cgroup")

    @classmethod
    def _end_now(cls, game: Dict[str, Any], stop: Callable[[str], Any], reason: str) -> bool:
        """Ends a game because the headset is about to stall. The game goes first: nothing is asked, copied or
        written before that. Through podman only when the kernel cannot do it."""
        message = f"The headset was about to freeze: {reason}."
        if kill_cgroup(cls.cgroup_of(game["package"])):
            records.mark_stop(game["package"], "guard", "memory", message)
            return True
        return cls._stop(game, stop, "memory", message)

    @staticmethod
    def _loads(session: Dict[str, Any], now: float, proc: str) -> bool:
        """Whether a game that shows no new picture has been working over the last LOADING_WINDOW seconds: a big level
        takes longer than the limit from a microSD card. A hung game reads nothing and its main thread stands still."""
        if not session.get("pids"):
            return False
        work = session.setdefault("work", deque(maxlen=32))
        work.append((now, *perf.work_done(session["pids"], proc)))
        while work[0][0] < now - LOADING_WINDOW - 1:
            work.popleft()
        (then, read, cpu), (_, read_now, cpu_now) = work[0], work[-1]
        passed = now - then
        return passed >= LOADING_WINDOW / 2 and \
            (read_now - read >= LOADING_READ * passed or cpu_now - cpu >= LOADING_CPU * passed)

    @classmethod
    def _judge(cls, game: Dict[str, Any], session: Dict[str, Any], now: float, cfg: Dict[str, Any],
               stop: Callable[[str], Any], proc: str = "/proc") -> List[Dict[str, Any]]:
        """Decides about one running VR game whose picture may have frozen."""
        pkg, title, limit = game["package"], game["title"], cfg["frozen_seconds"]
        if session.get("frozen_reported"):
            return []
        samples = session["gpu_samples"]
        loads = False
        since = session.get("last_frame") or (session.get("gpu_drawing") and session.get("gpu_active_at"))
        if since and now - since >= limit - LOADING_WINDOW:
            loads = cls._loads(session, now, proc)
        else:
            session.pop("work", None)
        if session.get("last_frame"):  # FrameBridge reports its frames
            last = session["last_frame"]
            if now - last < limit:
                return []
            waiting, state, visible = cls._waits(session, "last_frame", now)
            if waiting:
                return []
            share = gpu_share(samples, now, limit)
            if share is not None and share >= GPU_ALIVE:
                session["last_frame"] = now
                if session.get("gpu_noted"):
                    return []
                session["gpu_noted"] = True
                return [cls.record(pkg, title, "info", "FrameLoad no longer receives its frame reports, but it is "
                                                       "still drawing, so it keeps running.")]
            # Its own frame reports say it froze, unless Lepton stopped copying them and its GPU time is unknown.
            certain = not (session.get("mirror_dead") and share is None)
            silent = int(now - last)
        elif session.get("gpu_drawing"):  # judged by its GPU time alone (no FrameBridge, or no frame line seen)
            idle = session.get("gpu_active_at", now)
            if now - idle < limit:
                return []
            waiting, state, visible = cls._waits(session, "gpu_active_at", now)
            if waiting:
                return []
            share = gpu_share(samples, now, limit)
            certain = state is not None and visible is False and share is not None
            silent = int(now - idle)
        else:
            return []  # still loading: no frame yet

        if loads and silent < LOADING_WAIT_MAX:
            session["paused"] = LOADING
            if session.get("loading_noted"):
                return []
            session["loading_noted"] = True
            message = "has shown no new picture for {0} s, but it is still loading, so it keeps running."
            return [cls.record(pkg, title, "info", message.format(silent))]
        session["frozen_reported"] = True
        evidence = {"frame_age": silent, "gpu_share": None if share is None else round(share, 3),
                    "hmd": state, "focus": session.get("focus", ""), "framebridge": bool(session.get("last_frame"))}
        stopped = False
        if cfg["stop_frozen"] and certain:
            stopped = cls._stop(game, stop, "frozen", f"Its picture had not changed for {silent} s.")
        # The kernel's log is still there once the game is gone; the session's record names a hang by itself.
        kernel = kernel_gpu_lines(session.get("started_wall", time.time() - silent), pkg)
        # Whole sentences, which the page translates one by one. The first one goes on after the game's name.
        if cfg["stop_frozen"] and certain and not stopped:
            said = ["could not be stopped after its picture had not changed for {0} s.".format(silent), "Press Stop."]
        else:
            if stopped:
                said = ["was stopped: its picture had not changed for {0} s.".format(silent)]
            elif session.get("last_frame"):
                said = ["has shown no new picture for {0} s.".format(silent), "If it is stuck, press Stop."]
            else:
                said = ["has not drawn anything for {0} s.".format(silent), "If it is stuck, press Stop."]
                if cfg["stop_frozen"]:
                    said.append("FrameLoad cannot see this game's frames and could not confirm that the headset is in use, "
                                "so it did not stop it.")
            if kernel:
                said.append("The headset's graphics processor hung while it ran.")
        return [cls.record(pkg, title, "frozen", " ".join(said), stopped=stopped, evidence=evidence, kernel=kernel)]

    @classmethod
    def _session_ended(cls, pkg: str, state: Dict[str, Any], now: float, ended: float = 0) -> None:
        """ended: when its launcher was seen to be gone (unix time), 0 when the game was started again meanwhile."""
        last = state.get("last_frame")
        # A game without FrameBridge whose GPU time could not be read: nobody knows whether it drew.
        seen = last or state.get("gpu_history") or any(g["package"] == pkg and g.get("framebridge") for g in cls._games)
        guard_state = {"start": state.get("start_id"), "ended": ended, "pids": sorted(state.get("all_pids") or ()),
                       "oom_killed": now - state.get("oom_at", -1e9) <= OOM_BEFORE_END,
                       "fps": state.get("fps"), "last_frame_age": int(now - last) if last else None,
                       "drew": bool(last or state.get("gpu_drawing")) if seen else None, "limit": state.get("limit", ""),
                       "gpu": state.get("gpu"), "gpu_p80": share_percentile(state.get("gpu_history") or [], 0.8),
                       "memory": cls.memory_info(state, now)}
        cls.run_async(records.finalize, pkg, guard_state)

    @classmethod
    def check(cls, now: Optional[float] = None, stop: Optional[Callable[[str], Any]] = None,
              proc: str = "/proc", wall: Optional[float] = None) -> List[Dict[str, Any]]:
        """One round of the watchdog. Returns the events it recorded. now is monotonic."""
        now = time.monotonic() if now is None else now
        wall = time.time() if wall is None else wall
        cfg = cls.settings()
        recorded: List[Dict[str, Any]] = []
        if now - cls._games_at > 60 or not cls._games:
            cls._games, cls._games_at = installed_games(), now
        running = running_games(cls._games, proc)
        live = {g["package"] for g in running}
        # Ended sessions are recorded whatever the switches say: the crash dialog needs them.
        ended = set()
        for pkg in list(cls.sessions):
            if pkg not in live:
                ended.add(pkg)
                cls._session_ended(pkg, cls.sessions.pop(pkg), now, wall)
        if now - cls._swept_at >= SWEEP_SECONDS:
            cls._swept_at = now
            cls.run_async(records.sweep, list(cls._games), set(live) | ended)
        gap = bool(cls._last_tick) and now - cls._last_tick > GAP_GRACE
        cls._last_tick = now
        if not running:
            cls._psi.clear()
            return recorded

        end_now = stop
        if stop is None:
            from .launcher import GameLauncher

            def stop(pkg: str) -> Dict[str, Any]:  # the guard's own marker is already written
                return GameLauncher.stop(pkg, by="")

            def end_now(pkg: str) -> Dict[str, Any]:
                game = next(g for g in running if g["package"] == pkg)
                return {"stopped": GameLauncher._stop_container(f"{CONTAINER_PREFIX}{game['appid']}", game)}
        mem = perf.memory(proc)
        for game in running:
            start_id = launch_start(game)
            old = cls.sessions.get(game["package"])
            if old is not None and start_id and old.get("start_id") and old["start_id"] != start_id:
                # Ended and started again between two looks: the old session ends, the new one starts fresh
                # (its container has no memory limit yet and it has drawn nothing yet).
                cls._session_ended(game["package"], cls.sessions.pop(game["package"]), now)
            session = cls.sessions.setdefault(game["package"], {
                "started": now, "started_wall": wall, "limit": "", "limit_at": 0.0,
                "gpu_samples": deque(maxlen=80), "gpu_hot": 0, "start_id": start_id})
            if gap:  # the headset slept or the guard stalled: nobody could have drawn
                cls._wait_again(session, now)

        # Before anything that asks podman: that can take until its time limit when memory is short.
        if cfg["enabled"]:
            reason = memory_critical(mem, perf.memory_pressure(proc), cls._psi)
            if reason and now - cls._last_stop > 30:
                cls._last_stop = now
                cls._psi.clear()
                for game in running:
                    ok = cls._end_now(game, end_now, reason)
                    message = ("stopped because {0}; it would have frozen the headset" if ok else
                               "could not be stopped although {0}. Press Stop.").format(reason)
                    recorded.append(cls.record(game["package"], game["title"], "memory", message, stopped=ok))
                return recorded
        else:
            cls._psi.clear()

        if any(game.get("vr", True) for game in running):
            asleep = "standby" in (hmd_state() or "").lower()  # read along, so that it is known when a picture stops
            if cls._asleep and not asleep:  # put on again, maybe before the limit: the game needs a moment to draw
                for game in running:
                    session = cls.sessions[game["package"]]
                    cls._wait_again(session, now)
                    if session.get("paused") == ASLEEP:
                        session["paused"] = ""
            cls._asleep = asleep
        for game in running:
            session = cls.sessions[game["package"]]
            # Lepton creates the container a few seconds into the launch: keep trying for a minute.
            limit = cfg["memory_limit"] and session["limit"] != "applied"
            if mem and (limit or not session.get("cgroup")) and 4 < now - session["started"] < 75 \
                    and now - session["limit_at"] >= 5 and not session.get("limiting"):
                session["limit_at"], session["limiting"] = now, True
                cls.run_async(cls._limit, f"{CONTAINER_PREFIX}{game['appid']}", session, mem["total"] if limit else 0)
            if session.get("cgroup"):
                kills = _cgroup_value(session["cgroup"], "memory.events", "oom_kill")
                if kills is not None:
                    if kills > session.setdefault("oom_kills", kills):
                        session["oom_kills"], session["oom_at"] = kills, now
            cls._frames(game, session, now)
            # Lepton's copy of the log can die loudly ("Unexpected EOF") or silently: it ends after "Waiting for app"
            # and no FrameBridge line ever reaches it (SWORDS of GARGANTUA drew at 72 fps unseen). A FrameBridge game
            # with no frames in its log 20 s into the session is asked in its container too.
            silent = not session.get("last_frame") and now - session["started"] > 20
            if (session.get("mirror_dead") or silent) and game.get("framebridge") \
                    and now - session.get("container_at", -1e9) >= 10:
                session["container_at"] = now
                last = container_pacing(game.get("appid"))
                if last is not None:
                    m = FRAME_RE.search(last)
                    if m and m.group(1):
                        session["fps"] = float(m.group(1))
                    if silent and not session.get("mirror_dead"):
                        session["mirror_dead"] = True  # its frames reach only the container from now on
                        session["last_frame"] = now
                    elif session.get("container_pacing") is not None and last != session["container_pacing"]:
                        session["last_frame"] = now  # a new pacing line in the container: it still draws
                        session["frozen_reported"] = False
                    session["container_pacing"] = last
            if game.get("vr", True):
                cls._gpu(game, session, now, proc)
                share = session.get("gpu")
                if share is not None and share >= GPU_ALIVE:
                    session["gpu_hot"] += 1
                    if session["gpu_hot"] >= GPU_DRAW_TICKS:
                        session["gpu_drawing"] = True
                        if not session.get("last_frame"):
                            session["frozen_reported"] = False  # drawing again: a new freeze is reported again
                else:
                    session["gpu_hot"] = 0
                if share is not None and share >= GPU_IDLE:
                    session["gpu_active_at"] = now
                session.setdefault("gpu_active_at", now)

        for game in running:
            if game.get("vr", True):  # 2D apps have no frames to judge
                recorded += cls._judge(game, cls.sessions[game["package"]], now, cfg, stop, proc)
        return recorded

    @classmethod
    def start(cls, interval: float = 2.0) -> None:
        if cls._thread and cls._thread.is_alive():
            return

        def loop() -> None:
            while True:
                try:
                    cls.check()
                except Exception as e:  # the guard must never take the server down
                    print(f"[FrameLoad] Freeze guard error: {e}")
                time.sleep(interval)

        cls._thread = threading.Thread(target=loop, name="freeze-guard", daemon=True)
        cls._thread.start()

    @staticmethod
    def memory_info(session: Dict[str, Any], now: float) -> Dict[str, Any]:
        """The game's memory now, at its peak and how fast it grows (MB per minute since it was first read)."""
        out: Dict[str, Any] = {"render_maps": session.get("mem_render_maps")}
        for key in ("rss", "gpu"):
            value, first = session.get(f"mem_{key}"), session.get(f"mem_{key}_first")
            out[key] = value
            out[f"{key}_peak"] = session.get(f"mem_{key}_peak")
            if value is not None and first and now - first[0] >= 30:
                out[f"{key}_growth_mb_min"] = round((value - first[1]) / 1048576 / ((now - first[0]) / 60), 1)
        return out

    @classmethod
    def status(cls, now: Optional[float] = None) -> Dict[str, Any]:
        now = time.monotonic() if now is None else now
        mem = perf.memory()
        games = []
        for pkg, session in list(cls.sessions.items()):
            game = next((g for g in cls._games if g["package"] == pkg), {})
            last = session.get("last_frame")
            age = int(now - last) if last else None
            gpu = session.get("gpu")
            if session.get("paused"):
                state = "paused"
            elif last:
                state = "silent" if age is not None and age > 8 else "drawing"
            elif session.get("gpu_drawing"):
                state = "silent" if now - session.get("gpu_active_at", now) > 8 else "drawing"
            else:
                state = "loading"
            games.append({"package": pkg, "title": game.get("title") or pkg, "fps": session.get("fps"),
                          "frame_age": age, "memory_limit": session.get("limit", ""), "state": state,
                          "paused": session.get("paused", ""), "gpu": None if gpu is None else round(gpu * 100),
                          "framebridge": bool(game.get("framebridge") or last), "vr": bool(game.get("vr", True)),
                          "memory": cls.memory_info(session, now)})
        return {
            "settings": cls.settings(),
            "running": cls._thread is not None and cls._thread.is_alive(),
            "limit_bytes": memory_limit_bytes(mem["total"]) if mem else None,
            "games": games,
            "events": list(cls.events)[-10:],
            "last_event_id": cls._event_id,
        }
