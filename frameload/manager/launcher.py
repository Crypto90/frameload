"""Game launch and termination coordinator for Steam Frame."""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from typing import Any, Dict, List, Optional

from ..config import ANCHOR_DIR
from ..system import perf
from ..system.fsutil import GameBusy, game_change
from ..system.steam_vdf import steam_gameid
from .installed import InstalledManager


CONTAINER_PREFIX = "lepton-steamlaunch-"
START_WAIT = 2.0  # seconds Play waits for a change to the game that is about to end
STOP_WAIT = 5.0   # seconds a container gets to go away after podman was told to kill it
LAST_LAUNCH = ".last_launch"
SHOW_LOG = "show.log"          # <base>/show.log: every press of Show, for the game's report
SHOW_LOG_MAX = 32 * 1024
STOP_LOGCAT = ".stop_logcat.log"  # <base>/.stop_logcat.log: Android's log, taken just before a stop
STOP_LOGCAT_MAX = 4 * 1024 * 1024
STOP_THREADS = ".stop_threads.txt"  # <base>/.stop_threads.txt: every thread's backtrace, taken just before a stop
STOP_THREADS_MAX = 2 * 1024 * 1024
STOP_FAILED = ("The game could not be stopped. Press Stop again in a few seconds. If that does not help, hold the "
               "headset's power button and restart it.")


class GameLauncher:
    @staticmethod
    def play(package_name: str, requested: bool = True) -> Dict[str, Any]:
        """What Play in the dashboard and a frameload://launch link do: refuse an app that cannot run
        on the Frame, port a game built for Meta's runtime first, and start everything else.

        requested: a player pressed Play (Port & Play) in FrameLoad, which ports the game whatever the
        automatic switches say. A link from elsewhere passes False and follows the switches.

        A game that is being updated, moved or backed up is not started: the answer says so."""
        try:
            with game_change(package_name, "started", wait=START_WAIT):
                return GameLauncher._play(package_name, requested)
        except GameBusy as e:
            return {"success": False, "launched": False, "package": package_name, "error": str(e)}

    @staticmethod
    def _play(package_name: str, requested: bool) -> Dict[str, Any]:
        from ..installer import porting

        dep = InstalledManager.get_game(package_name)
        compat = (dep or {}).get("compat") or {}
        if compat.get("level") == "blocked":
            reasons = [i["message"] for i in compat.get("issues", []) if i.get("severity") == "error"]
            return {"success": False, "launched": False, "package": package_name,
                    "error": reasons[0] if reasons else "This app cannot run on the Steam Frame."}
        if dep and porting.needs_port(dep):
            outcome = porting.auto_port(dep, requested=requested)
            if outcome.get("started") or outcome.get("reason") in ("failed", "disabled", "not_set_up"):
                return {"success": True, "launched": False, "package": package_name,
                        "title": dep.get("title", package_name), "porting": outcome}
        return GameLauncher.launch(package_name)

    @staticmethod
    def launch(package_name: str) -> Dict[str, Any]:
        """Launches a game via Steam rungameid or direct launch script. GameBusy while it is being changed."""
        with game_change(package_name, "started", wait=START_WAIT):
            return GameLauncher._launch(package_name)

    @staticmethod
    def _launch(package_name: str) -> Dict[str, Any]:
        from .storage import StorageManager
        dep = StorageManager.ready_game(package_name)
        if not dep:
            raise FileNotFoundError(f"Game {package_name} is not installed.")
        try:
            # The compatibility list's recommended settings (a game's known fix) reach its launcher before it starts.
            from .tuning import TuningManager
            if TuningManager.sync_recommended(package_name):
                dep = InstalledManager.get_game(package_name) or dep
        except Exception as e:
            print(f"[FrameLoad] Could not apply recommended settings to {package_name}: {e}")

        appid = dep.get("appid")
        anchor = dep.get("anchor", os.path.join(ANCHOR_DIR, package_name))
        launch_script = os.path.join(anchor, "launch.sh")

        if not os.path.isfile(launch_script):
            raise FileNotFoundError(f"Launch script not found: {launch_script}")

        # Try Steam launch first if Steam is running
        launched_via_steam = False

        from ..system import steam_session
        from ..system.shortcuts import steam_shortcut_appid
        from ..system.steamos import is_steam_running
        steam_running = is_steam_running()
        # rungameid must name the shortcut Steam has: its stored appid can be older than deployment.json's
        # (an earlier title), and the shortcut can be gone (Steam wrote its older list back on exit).
        stored = steam_shortcut_appid(launch_script) if steam_running else None
        restored = False
        if stored == 0:
            restored = GameLauncher._restore_shortcut(dep, anchor, launch_script)
        gid = steam_gameid(stored or appid) if (stored or appid) else 0
        # Steam only knows shortcuts that existed when it started; a newer game is started directly.
        in_library = stored != 0 and not steam_session.is_pending(launch_script)
        if steam_running and gid and in_library:
            try:
                subprocess.Popen(
                    ["steam", "-ifrunning", f"steam://rungameid/{gid}"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True
                )
                launched_via_steam = True
            except OSError:
                pass

        if not launched_via_steam:
            # Direct execution fallback
            subprocess.Popen(
                ["bash", launch_script],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                cwd=anchor,
                env=dict(os.environ, FRAMELOAD_DETACHED="1"),
                start_new_session=True
            )
        GameLauncher._note_launch(dep.get("base") or anchor, launched_via_steam, not in_library)

        return {
            "success": True,
            "package": package_name,
            "title": dep.get("title", package_name),
            "launched_via_steam": launched_via_steam,
            "in_steam_library": in_library,
            "shortcut_restored": restored,
            "gameid": gid,
        }

    @staticmethod
    def _restore_shortcut(dep: Dict[str, Any], anchor: str, launch_script: str) -> bool:
        """Writes a game's lost shortcut again; Steam shows it after its next start (Restart Steam)."""
        from ..installer.artwork import steam_icon
        from ..system.shortcuts import register_game_in_steam
        art_dir = os.path.join(anchor, "artwork")
        try:
            return bool(register_game_in_steam(
                title=dep.get("title", dep.get("package", "")), launch_script_path=launch_script, anchor_dir=anchor,
                icon_path=steam_icon(art_dir), artwork_dir=art_dir, is_vr=bool(dep.get("is_vr", True)),
                appid=dep.get("appid")
            ).get("success"))
        except Exception as e:
            print(f"[FrameLoad] Could not write the Steam shortcut of {dep.get('package')} again: {e}")
            return False

    @staticmethod
    def _note_launch(base: str, via_steam: bool, pending: bool) -> None:
        """How FrameLoad started the game last (<base>/.last_launch), for its Launch Log: a game
        started directly is one Steam does not know, so Steam shows no Resume or Exit for it."""
        record = {"time": int(time.time()), "via": "steam" if via_steam else "direct", "pending": pending}
        try:
            with open(os.path.join(base, LAST_LAUNCH), "w", encoding="utf-8") as f:
                json.dump(record, f)
        except OSError:
            pass

    @staticmethod
    def show(package_name: str) -> Dict[str, Any]:
        """Show <game>: closes SteamVR's dashboard, where FrameLoad's window lives, so the running VR
        game is in front. For when the game plays its sound behind FrameLoad."""
        dep = InstalledManager.get_game(package_name)
        if not dep:
            return {"success": False, "package": package_name, "error": "Game not found"}
        title = dep.get("title", package_name)
        base = {"package": package_name, "title": title}
        if not dep.get("is_vr", True):
            return {**base, "success": False, "error": f"{title} is a 2D app: it has a window of its own."}
        if GameLauncher._runs(dep) is False:
            return {**base, "success": False, "running": False, "error": f"{title} is not running."}
        from ..system import steam_ui
        res = steam_ui.show_game()
        from . import sessions
        GameLauncher._note_show(dep.get("base") or dep.get("anchor") or "", res, sessions.current_start(dep))
        # When Steam's menu cannot be closed (or closing it did not help), closing FrameLoad's own
        # window is what is left: the dashboard offers it when run.sh owns an open window.
        return {**base, "running": True, **res, "window_open": steam_ui.window_pid() is not None}

    @staticmethod
    def _note_show(base: str, res: Dict[str, Any], started: Any = None) -> None:
        """Appends one press of Show to <base>/show.log (kept short), with how the game was started."""
        if not base:
            return
        via = "steam library"  # a start from Steam's library writes no .last_launch
        try:
            with open(os.path.join(base, LAST_LAUNCH), "r", encoding="utf-8") as f:
                launch = json.load(f) or {}
            if not started or 0 <= float(started) - float(launch.get("time") or 0) <= 120:  # this start's
                via = launch.get("via", "?")
        except (OSError, ValueError, AttributeError, TypeError):
            pass
        outcome = "ok" if res.get("success") else res.get("reason", "failed")
        line = (f"{time.strftime('%Y-%m-%d %H:%M:%S')} Show: {outcome}; started via {via}; "
                f"{'; '.join(res.get('steps') or [])}\n")
        path = os.path.join(base, SHOW_LOG)
        try:
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as f:
                    old = f.read()[-SHOW_LOG_MAX:]
            except OSError:
                old = ""
            with open(path, "w", encoding="utf-8", newline="\n") as f:
                f.write(old[old.find("\n") + 1:] if len(old) >= SHOW_LOG_MAX else old)
                f.write(line)
        except OSError:
            pass

    @staticmethod
    def close_window() -> Dict[str, Any]:
        """Closes FrameLoad's window (run.sh) so a game it covers is in front; games keep running."""
        from ..system import steam_ui
        if steam_ui.close_frameload_window():
            return {"success": True}
        return {"success": False, "error": "FrameLoad's window is not one FrameLoad can close (it was not opened from Steam)."}

    @staticmethod
    def running_containers(strict: bool = False) -> List[str]:
        """Names of the Lepton game containers that are running right now. When podman cannot be asked (it is stuck,
        its storage is locked) that is none, or with `strict` an OSError."""
        try:
            out = subprocess.run(["podman", "ps", "--format", "{{.Names}}"], capture_output=True, text=True, timeout=15)
            if out.returncode:
                raise OSError((out.stderr or "").strip() or f"podman ps ended with {out.returncode}")
        except (OSError, subprocess.SubprocessError) as e:
            if strict:
                raise OSError(f"podman does not answer: {e}") from e
            return []
        return [name for name in out.stdout.split() if name.startswith(CONTAINER_PREFIX)]

    @staticmethod
    def _runs(dep: Dict[str, Any]) -> Optional[bool]:
        """Whether a game runs: its container, or when podman does not answer its launcher, which holds the game's
        launch lock until the container is gone. None when neither tells."""
        name = f"{CONTAINER_PREFIX}{dep.get('appid')}"
        try:
            return bool(dep.get("appid")) and name in GameLauncher.running_containers(strict=True)
        except OSError:
            return GameLauncher.launcher_runs(dep)

    @staticmethod
    def launcher_runs(dep: Dict[str, Any]) -> Optional[bool]:
        from .guard import running_games
        base = dep.get("base") or dep.get("anchor") or ""
        if not base:
            return None
        if running_games([{"package": dep.get("package"), "base": base}]):
            return True
        try:
            with open(os.path.join(dep.get("anchor") or base, "launch.sh"), "r", encoding="utf-8", errors="replace") as f:
                return False if ".launch.lock" in f.read() else None  # FramePort's launchers and old ones take no lock
        except OSError:
            return None

    @staticmethod
    def _stop_container(name: str, dep: Dict[str, Any], podman: bool = True) -> bool:
        """Ends one game container, True only when it is certainly gone. A game FrameLoad started itself has no "exit"
        in Steam, and a hung one ignores a polite request, so this kills it and removes it if it lingers. podman:
        False when it did not answer a moment ago; then, and when it fails, the kernel ends the container."""
        from .guard import FreezeGuard, kill_cgroup
        cgroup = FreezeGuard.cgroup_of(dep.get("package"))
        if not podman and kill_cgroup(cgroup):
            return True
        dep = {"appid": name[len(CONTAINER_PREFIX):], **dep}
        try:
            subprocess.run(["podman", "kill", name], capture_output=True, timeout=20)
        except (OSError, subprocess.SubprocessError):
            podman = False  # it is not asked again: every question would take until its time limit
        still = GameLauncher._runs if podman else GameLauncher.launcher_runs
        runs, end = still(dep), time.monotonic() + STOP_WAIT
        for _ in range(10):
            if not runs or time.monotonic() > end:
                break
            time.sleep(0.5)
            runs = still(dep)
        if runs is False or kill_cgroup(cgroup):
            return True
        if not podman:
            return False
        try:
            subprocess.run(["podman", "rm", "-f", name], capture_output=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            return False
        return GameLauncher._runs(dep) is False

    @staticmethod
    def stop(package_name: str, by: str = "player") -> Dict[str, Any]:
        """Stops the running game and its container. `by` is noted first, so the session's record says
        who stopped it rather than calling it a crash (see sessions.mark_stop)."""
        dep = InstalledManager.get_game(package_name)
        if not dep:
            return {"success": False, "error": "Game not found"}
        from ..installer import placing
        try:
            placing.require_closed(dep)
        except GameBusy:
            return {"success": False, "package": package_name, "stopped": False,
                    "error": f"{dep.get('title', package_name)} is not an Android app, so FrameLoad cannot stop it. "
                             "Close it in its own window or with Exit in Steam's menu. If it hangs, restart the headset."}
        name = f"{CONTAINER_PREFIX}{dep.get('appid')}"
        has_container = bool(dep.get("appid")) and dep.get("kind", "quest") in ("quest", "flat")
        try:
            runs, podman = has_container and name in GameLauncher.running_containers(strict=True), True
        except OSError as e:
            print(f"[FrameLoad] Stopping {package_name}: {e}")
            runs, podman = GameLauncher.launcher_runs(dep), False
        if runs is False:
            return {"success": True, "package": package_name, "stopped": False, "message": "It is not running."}
        if by:
            from . import sessions
            sessions.mark_stop(package_name, by)
        if podman and not perf.memory_tight():  # short of memory the game goes first, without its log
            GameLauncher._keep_logcat(name, dep.get("base") or dep.get("anchor") or "")
            GameLauncher._keep_threads(name, dep.get("base") or dep.get("anchor") or "", package_name)
        stopped = GameLauncher._stop_container(name, dep, podman)
        if not stopped and by:
            from . import sessions
            sessions.clear_stop(package_name)
        return {"success": stopped, "package": package_name, "stopped": stopped, "error": "" if stopped else STOP_FAILED}

    @staticmethod
    def _keep_threads(container: str, base: str, package: str) -> bool:
        """Where every thread of the game waits, before it is stopped: a game that loads forever or freezes leaves
        no crash and often no error. Three sources, as far as each works in Lepton's Android: debuggerd -b (needs
        tombstoned, which Lepton may lack: its error is kept), the runtime's own trace after SIGQUIT (Java threads
        with their native frames, from logcat) and, always, each thread's name, state and wait channel (/proc)."""
        if not base or not os.path.isdir(base) or not re.fullmatch(r"[A-Za-z0-9_.]+", package or ""):
            return False
        script = (
            f'pids=$(pidof {package}); [ -n "$pids" ] || {{ echo "no process {package}"; exit 0; }}\n'
            'for p in $pids; do\n'
            '  echo "=== threads of $p (name state wchan) ==="\n'
            '  for t in /proc/$p/task/*; do\n'
            '    echo "$(basename $t) $(cat $t/comm 2>/dev/null) $(cut -d" " -f3 $t/stat 2>/dev/null) $(cat $t/wchan 2>/dev/null)"\n'
            '  done\n'
            '  echo "=== debuggerd -b $p ==="\n'
            '  debuggerd -b $p 2>&1 | head -c 1500000\n'
            '  echo "=== SIGQUIT trace of $p ==="\n'
            '  logcat -c 2>/dev/null; kill -3 $p; sleep 2\n'
            '  logcat -d -v brief 2>/dev/null | grep -v " D \\| V " | tail -n 3000\n'
            'done\n')
        try:
            out = subprocess.run(["podman", "exec", container, "sh", "-c", script], capture_output=True, timeout=20)
        except (OSError, subprocess.SubprocessError):
            return False
        text = (getattr(out, "stdout", b"") or b"") + (getattr(out, "stderr", b"") or b"")
        if not text.strip():
            return False
        try:
            with open(os.path.join(base, STOP_THREADS), "wb") as f:
                f.write(text[:STOP_THREADS_MAX].replace(b"\r\n", b"\n"))
            return True
        except OSError:
            return False

    @staticmethod
    def _keep_logcat(container: str, base: str) -> bool:
        """Copies Android's log out of a game's container before it is stopped. Lepton dumps it only after
        the container is gone, which fails, so a stopped or frozen game's session had no Android log."""
        if not base or not os.path.isdir(base):
            return False
        try:
            out = subprocess.run(["podman", "exec", container, "logcat", "-d", "-v", "threadtime"],
                                 capture_output=True, timeout=8)
        except (OSError, subprocess.SubprocessError):
            return False
        if out.returncode != 0 or not out.stdout:
            return False
        try:
            with open(os.path.join(base, STOP_LOGCAT), "wb") as f:
                f.write(out.stdout[-STOP_LOGCAT_MAX:].replace(b"\r\n", b"\n"))
            return True
        except OSError:
            return False

    @staticmethod
    def stop_all(by: str = "player") -> Dict[str, Any]:
        """Stops every running Lepton game, whoever started it."""
        from .guard import installed_games, running_games
        games = {f"{CONTAINER_PREFIX}{game.get('appid')}": game for game in installed_games()}
        try:
            names, podman = GameLauncher.running_containers(strict=True), True
        except OSError as e:
            print(f"[FrameLoad] Stopping all games: {e}")
            running = running_games(list(games.values()))
            names, podman = [name for name, game in games.items() if game in running], False
        from . import sessions
        if by:
            for name in names:
                if name in games:
                    sessions.mark_stop(games[name]["package"], by)
        if podman and names and not perf.memory_tight():
            for game in InstalledManager.list_installed():
                name = f"{CONTAINER_PREFIX}{game.get('appid')}"
                if name in names:
                    GameLauncher._keep_logcat(name, game.get("base") or game.get("anchor") or "")
                    GameLauncher._keep_threads(name, game.get("base") or game.get("anchor") or "", game.get("package", ""))
        stopped = [name for name in names if GameLauncher._stop_container(name, games.get(name) or {}, podman)]
        for name in set(names) & set(games) - set(stopped):  # it goes on: how it ends later is not this stop
            sessions.clear_stop(games[name]["package"])
        return {"success": len(stopped) == len(names), "stopped": len(stopped), "running": len(names)}
