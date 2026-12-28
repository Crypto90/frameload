"""Uninstallation coordinator for FrameLoad."""
from __future__ import annotations

import contextlib
import os
import shutil
import signal
import subprocess
from typing import Any, Dict, List, Optional, Set

from ..config import FRAMELOAD_DIR, HOME
from ..system import fsutil
from ..system.shortcuts import unregister_app_from_steam, unregister_game_from_steam
from .installed import InstalledManager, away, former_places, read_record


class Uninstaller:
    @staticmethod
    def uninstall(package_name: str, keep_saves: bool = False, device_id: str = "") -> Dict[str, Any]:
        """Completely uninstalls a game, container, and Steam shortcuts. Raises ValueError for anything that is
        not a package name and fsutil.GameBusy while something else is being done to the game.

        One folder is deleted per call: the game's, or with device_id the one on that drive (the Storage tab lists
        each drive, copies included). `warning` names what is left on other drives."""
        if not fsutil.is_valid_package(package_name):
            raise ValueError("Nothing was uninstalled: that is not the package name of a game. `frameload list` "
                             "shows the names, in [brackets].")
        with fsutil.game_change(package_name, "uninstalled"):
            from .storage import StorageManager
            shown = os.path.realpath(StorageManager.library_of(device_id)) if device_id else ""
            game = InstalledManager.get_game(package_name)
            home = os.path.realpath(game["anchor"]) if game else ""
            places = {os.path.join(place["path"], package_name): place for place in InstalledManager.get_all_anchor_dirs()}
            places = {folder: place for folder, place in places.items() if os.path.lexists(folder)}
            for folder, place in places.items():
                is_game = os.path.realpath(folder) == home
                # Without a record that can be read: what is left of a game, on whichever drive it is.
                if not (os.path.realpath(place["path"]) == shown if shown else is_game or not game):
                    continue
                dep = game if is_game else read_record(os.path.join(folder, "deployment.json"), place)
                stays = away(game) if is_game else home  # the game itself, when this is only a copy of it
                res = Uninstaller._uninstall(package_name, folder, dep, keep_saves, game if stays else None)
                if res["success"]:
                    copy = InstalledManager.get_game(package_name)
                    if copy and copy.get("moved_from") and not stays:  # it is the game now, whatever drive is out
                        try:
                            StorageManager._repair(copy)
                        except Exception as e:  # the uninstall is done all the same; Play tries it again
                            print(f"[FrameLoad] Could not set up {copy['anchor']} yet: {e}")
                    res["warning"] = " ".join(filter(None, [res["warning"], Uninstaller._what_is_left(
                        res["title"], package_name, folder, stays, list(places))]))
                return res
            raise FileNotFoundError(f"Game {package_name} is not on that drive." if game and device_id else
                                    f"Game {package_name} is not installed.")

    @staticmethod
    def _what_is_left(title: str, package_name: str, deleted: str, stays: str, folders: List[str]) -> str:
        """For the player: where the game still is after one of its folders was deleted. stays: the game itself, when
        that folder was only a copy of it. One sentence each, which the page translates one by one."""
        if stays:
            return " ".join([f"Only the copy in {deleted} was deleted.", f"{title} itself is in {stays}." if os.path.isdir(stays)
                             else f"{title} itself is in {stays}, on a drive that is not connected."])
        left = InstalledManager.get_game(package_name)
        texts = [f"Another copy of {title} is in {left['anchor']} ({left['device_name']}) and in your library now.",
                 "Uninstall it too if you do not need it."] if left else []
        for folder in folders:
            if os.path.lexists(folder) and not (left and os.path.realpath(folder) == os.path.realpath(left["anchor"])):
                texts += [f"More files of {title} are in {folder}.", "Delete that folder if you do not need them."]
        for folder in folders:
            for kept in fsutil.kept_folders(os.path.dirname(folder), package_name):
                texts += [f"What an unfinished move left of {title} is in {kept}.", "Delete that folder if you do not need it."]
        return " ".join(texts)

    @staticmethod
    def _uninstall(package_name: str, folder: str, dep: Optional[Dict[str, Any]], keep_saves: bool,
                   original: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """folder: <library folder>/<package>, the only thing this deletes. original: the game, when the folder is
        only a copy of it. Its container, session and Steam pictures stay then."""
        found, dep = bool(dep), dict(dep or {"package": package_name, "anchor": folder})
        if original and dep.get("appid") == original.get("appid"):
            dep["appid"] = 0
        appid = dep.get("appid")
        title = dep.get("title", package_name)
        result = {"success": False, "error": "", "package": package_name, "title": title, "warning": "",
                  "steam_shortcut_removed": False}
        # A player can keep a game's folder elsewhere and have a link to it here: then only the link is FrameLoad's.
        linked = os.path.realpath(folder) if os.path.islink(folder) else ""
        if not linked and not os.path.isdir(folder):
            return {**result, "error": f"{title} was not uninstalled: {folder} is not a folder but a file. "
                                       "Delete it by hand."}

        # 1. Stop container if running (noted, so its session is not taken for a crash)
        from ..installer import placing
        placing.require_closed(dep)
        if appid and dep.get("kind", "quest") in ("quest", "flat"):
            from . import sessions
            from .launcher import GameLauncher
            sessions.mark_stop(package_name, "frameload", "uninstall", "It was uninstalled.")
            try:
                subprocess.run(["podman", "kill", f"lepton-steamlaunch-{appid}"], capture_output=True, timeout=20)
            except subprocess.TimeoutExpired:  # podman is stuck: a game that runs, or may run, keeps its files
                if GameLauncher.launcher_runs(dep) is not False:
                    sessions.clear_stop(package_name)
                    return {**result, "error": f"{title} was not uninstalled: it may still run, and podman, which runs "
                                               "Android apps, does not answer. Restart the headset, then try again."}
            except OSError:
                pass

        # 2. Back up the saves first when asked. The player was told they are kept, so a backup that
        #    fails or misses files leaves the game installed. A game that never saved has nothing to keep.
        base = dep.get("base") or folder
        if keep_saves:
            from .backup import NoSaveData, SaveBackupManager
            problem = ""
            if dep.get("kind", "quest") not in ("quest", "flat"):
                # Windows and Linux apps keep their data in their own folder (a Wine prefix), which
                # save backups do not cover: say so instead of deleting it unasked.
                problem = "save backups only cover Android apps, and this app keeps its data in its own folder."
            else:
                try:
                    backup = SaveBackupManager.backup_saves(package_name, base)
                    result["backup"] = backup.get("filename", "")
                    if not backup.get("complete", True):
                        problem = backup.get("warning") or "some files could not be read."
                except NoSaveData:
                    pass  # its data folder is there, and empty
                except Exception as e:
                    problem = str(e) or type(e).__name__
            if problem:
                problem = f"{problem.rstrip('.')}."
                return {**result, "backup_failed": True,
                        "error": f"The save backup of {title} failed, so it was not uninstalled: {problem}"}

        # 3. Take the game out of the library in one step. Cut off from here on, finish_uninstalls() goes on with it.
        aside = fsutil.set_aside(folder, "removing")
        if aside == folder:
            return {**result, "error": f"{title} was not uninstalled: {folder} cannot be changed. If it is on a card, "
                                       "check whether the card is locked or full."}

        # 4. Unregister from Steam
        steam_removed, problems = [], []
        launchers = [os.path.join(place, "launch.sh") for place in former_places(dep)]
        for launch_script in launchers:
            steam_removed.append(unregister_game_from_steam(launch_script, appid, problems))

        # 5. Delete the files (Lepton's containers own some of them)
        warning: List[str] = []  # one sentence each, which the page translates one by one
        if not Uninstaller._delete(aside):
            warning = [f"Some files of {title} could not be deleted yet: they are in {aside}.",
                       "FrameLoad tries it again when it starts."]
        if problems:  # a full drive has room for Steam's list now
            problems.clear()
            for launch_script in launchers:
                steam_removed.append(unregister_game_from_steam(launch_script, appid, problems))
        for place in InstalledManager.get_all_anchor_dirs():
            fsutil.remove_left_copies(place["path"], package_name)
        if linked:
            warning = [f"The files and saves of {title} are still in {linked}.", "Delete that folder if you do not need them."]
        elif os.path.isdir(base) and os.path.realpath(base) != os.path.realpath(folder):
            warning = [f"The files and saves of {title} are still in {base}, where FramePort put them.",
                       "Delete that folder if you do not need them."]
        if problems:  # a full drive or a damaged list: the game is gone all the same
            warning.append(f"{title} is still shown in your Steam library ({problems[0]}): remove it there.")
        result["warning"] = " ".join(warning)
        if not original:
            from . import sessions
            sessions.forget(package_name)  # its last session's record and kept logs

        result.update(success=True, steam_shortcut_removed=any(steam_removed))
        if not found:
            result["message"] = "Cleaned up orphaned directory"
        return result

    @staticmethod
    def _delete(folder: str) -> bool:
        """Deletes a folder, or only the link when it is one."""
        if os.path.islink(folder):
            try:
                os.remove(folder)
            except OSError:
                return False
        return fsutil.remove_tree(folder)

    @staticmethod
    def finish_uninstalls() -> List[str]:
        """Goes on with uninstalls that were cut off by a restart, an empty battery or a card that was pulled out: the
        game was out of the library already. Returns the packages. What a move that was cut off had copied goes too, where
        the game itself is whole: the copy can fill a drive without being shown anywhere."""
        done = []
        for place in InstalledManager.get_all_anchor_dirs():
            for folder, package in fsutil.left_removals(place["path"]):
                try:
                    with fsutil.game_change(package, "uninstalled"):
                        if not os.path.lexists(os.path.join(place["path"], package)):
                            unregister_game_from_steam(os.path.join(place["path"], package, "launch.sh"))
                        if Uninstaller._delete(folder):
                            done.append(package)
                            print(f"[FrameLoad] Deleted what was left of {package}, which was being uninstalled.")
                except (OSError, fsutil.GameBusy) as e:
                    print(f"[FrameLoad] Could not delete {folder} yet: {e}")
            for folder, package in fsutil.left_removals(place["path"], "moving"):
                with contextlib.suppress(OSError, fsutil.GameBusy), fsutil.game_change(package, "moved"):
                    game = InstalledManager.get_game(package)
                    if game and not away(game):
                        fsutil.remove_left_copies(place["path"], package, "moving")
                    else:  # its drive is out, or lost with the saves: then this is all there is
                        print(f"[FrameLoad] {folder} is what a move of {package} had copied when it was cut off. It stays, "
                              "because the game itself is not here.")
        return done

    @staticmethod
    def uninstall_frameload_app(
        purge_games: bool = False,
        keep_backups: bool = False,
        purge_all_data: bool = True,
        remove_install_dir: bool = True,
        stop_service_last: bool = False
    ) -> Dict[str, Any]:
        """Completely and cleanly uninstalls the FrameLoad application and removes all traces.

        stop_service_last: set when this runs inside FrameLoad's own service (the dashboard). Stopping the
        service ends every process in it, this one included, so the service is only disabled here. The caller
        stops it with stop_own_service() when it has passed the summary on.
        """
        summary: Dict[str, Any] = {
            "success": True,
            "services_stopped": False,
            "service_file_removed": False,
            "desktop_launcher_removed": False,
            "steam_shortcut_removed": False,
            "games_removed_count": 0,
            "data_purged": False,
            "backups_kept": keep_backups,
            "details": []
        }

        # 1. Disable the systemd user service and stop the server (unless it is the one running this)
        runtime = f"/run/user/{os.getuid()}" if hasattr(os, "getuid") else ""
        if runtime and not os.environ.get("XDG_RUNTIME_DIR") and os.path.isdir(runtime):
            os.environ["XDG_RUNTIME_DIR"] = runtime
        bus = os.path.join(os.environ.get("XDG_RUNTIME_DIR", ""), "bus")
        if os.environ.get("XDG_RUNTIME_DIR") and not os.environ.get("DBUS_SESSION_BUS_ADDRESS") and os.path.exists(bus):
            os.environ["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={bus}"
        service_file = os.path.join(HOME, ".config/systemd/user/frameload.service")
        try:
            subprocess.run(["systemctl", "--user", "disable", "frameload.service"], capture_output=True, timeout=10)
            if not stop_service_last:
                subprocess.run(["systemctl", "--user", "stop", "frameload.service"], capture_output=True, timeout=10)
            summary["services_stopped"] = True
        except Exception as e:
            summary["details"].append("systemctl stop/disable: {0}".format(e))
        if not stop_service_last:
            Uninstaller._stop_server_started_without_systemd()

        if os.path.isfile(service_file):
            try:
                os.remove(service_file)
                subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True, timeout=5)
                subprocess.run(["systemctl", "--user", "reset-failed"], capture_output=True, timeout=5)
                summary["service_file_removed"] = True
            except (OSError, subprocess.SubprocessError) as e:
                summary["details"].append("remove service file: {0}".format(e))

        # 2. Remove desktop launcher
        desktop_file = os.path.join(HOME, ".local/share/applications/frameload.desktop")
        if os.path.isfile(desktop_file):
            try:
                os.remove(desktop_file)
                summary["desktop_launcher_removed"] = True
                try:
                    subprocess.run(["update-desktop-database", os.path.join(HOME, ".local/share/applications")], capture_output=True)
                except OSError:
                    pass
            except OSError as e:
                summary["details"].append("remove desktop file: {0}".format(e))

        # The command wrapper, and the autostart entry install.sh writes when systemd's user bus is unreachable
        for leftover in (os.path.join(HOME, ".local/bin/frameload"), os.path.join(HOME, ".config/autostart/frameload.desktop")):
            if os.path.isfile(leftover):
                try:
                    os.remove(leftover)
                except OSError as e:
                    summary["details"].append("remove {0}: {1}".format(leftover, e))

        # 3. Remove FrameLoad shortcut and grid artwork (poster, banner, hero, logo, icon) from Steam
        try:
            summary["steam_shortcut_removed"] = unregister_app_from_steam(title="FrameLoad")
        except Exception as e:
            summary["details"].append("steam unregister: {0}".format(e))

        # 4. Optionally purge all sideloaded VR games & containers
        if purge_games:
            # Stop any running Lepton game containers
            try:
                out = subprocess.run(["podman", "ps", "-a", "--format", "{{.Names}}"], capture_output=True, text=True,
                                     timeout=30)
                for line in out.stdout.splitlines():
                    name = line.strip()
                    if name.startswith("lepton-steamlaunch-"):
                        subprocess.run(["podman", "rm", "-f", name], capture_output=True, timeout=30)
            except (OSError, subprocess.SubprocessError):  # missing, or stuck
                pass

            # Uninstall every game, then delete the library folders of all drives except what has to stay
            kept: Set[str] = set()
            places = InstalledManager.get_all_anchor_dirs()
            # Copies of a game first: its own save backup is then the newer one.
            for only_copies in ((True, False) if keep_backups else (False,)):
                for place in places:
                    kept |= Uninstaller._uninstall_library(place, places, keep_backups, summary, kept, only_copies)
            summary["games_kept_count"] = sum(1 for path in kept if os.path.isdir(path))
            for place in places:
                Uninstaller._remove_games_folder(place["path"], kept)

        # Ported games must keep being signed with the same key, or updates cannot install over them.
        keep = {"backups"} if keep_backups else set()
        try:
            from ..installer import porting
            saved = porting.backup_signing_keys()
            if saved:
                summary["details"].append("signing keys of ported games saved to {0}".format(saved))
        except Exception as e:
            # Never delete keys that could not be copied: they live in frameport-home.
            keep.add("frameport-home")
            summary["success"] = False
            summary["details"].append(f"The signing keys of ported games could not be saved ({e}); "
                                      f"{os.path.join(FRAMELOAD_DIR, 'frameport-home')} was kept.")

        # 5. Clean up data, cache, and config in ~/.local/share/frameload
        if purge_all_data and os.path.isdir(FRAMELOAD_DIR):
            try:
                for item in os.listdir(FRAMELOAD_DIR):
                    if item in keep:
                        continue
                    p = os.path.join(FRAMELOAD_DIR, item)
                    if os.path.isdir(p) and not os.path.islink(p):
                        shutil.rmtree(p, ignore_errors=True)
                    else:
                        os.remove(p)
                if not keep:
                    shutil.rmtree(FRAMELOAD_DIR, ignore_errors=True)
                summary["data_purged"] = True
            except OSError as e:
                summary["details"].append("purge data: {0}".format(e))

        # The window's browser profiles that run.sh keeps inside the Flatpak browsers' folders
        for app_id in ("org.mozilla.firefox", "org.chromium.Chromium", "com.google.Chrome"):
            profile = os.path.join(HOME, ".var/app", app_id, "frameload-profile")
            if os.path.isdir(profile):
                shutil.rmtree(profile, ignore_errors=True)

        cfg_dir = os.path.join(HOME, ".config/frameload")
        if os.path.isdir(cfg_dir):
            shutil.rmtree(cfg_dir, ignore_errors=True)

        # 6. Remove standard application install directory (~/Applications/FrameLoad)
        if remove_install_dir:
            app_dir = os.path.join(HOME, "Applications/FrameLoad")
            if os.path.isdir(app_dir):
                try:
                    shutil.rmtree(app_dir, ignore_errors=True)
                    summary["install_dir_removed"] = True
                except OSError as e:
                    summary["details"].append("remove app_dir: {0}".format(e))

        return summary

    @staticmethod
    def stop_own_service() -> None:
        """Ends FrameLoad's service from inside of it, this process included."""
        try:
            subprocess.run(["systemctl", "--user", "stop", "--no-block", "frameload.service"], capture_output=True, timeout=10)
        except (OSError, subprocess.SubprocessError) as e:
            print(f"[FrameLoad] systemctl stop: {e}")

    @staticmethod
    def _uninstall_library(place: Dict[str, Any], places: List[Dict[str, Any]], keep_saves: bool,
                           summary: Dict[str, Any], stay: Set[str], only_copies: bool = False) -> Set[str]:
        """Uninstalls whatever is in one library folder, games whose record cannot be read included, except what is in
        stay already. Returns the real paths that have to stay: a game something else is being done to and, with
        keep_saves, everything whose saves could not be backed up. Why goes to the summary."""
        library, kept = place["path"], set()
        if os.path.realpath(library) in stay:
            return kept
        try:
            names = sorted(os.listdir(library))
        except FileNotFoundError:
            return kept
        except OSError as e:
            summary["details"].append(f"{library} could not be read, so it was left as it is: {e}")
            return {os.path.realpath(library)}
        for folder in fsutil.kept_folders(library) if keep_saves else ():
            kept.add(os.path.realpath(folder))
            summary["details"].append(f"What an unfinished move left of a game stays in {folder}. Delete that folder if "
                                      "you do not need it.")
        for name in names:
            folder = os.path.join(library, name)
            if name.startswith(".") or not os.path.isdir(folder) or os.path.realpath(folder) in stay:
                continue
            if only_copies and not InstalledManager.is_copy({"package": name, "anchor": folder}, places):
                continue
            res: Dict[str, Any] = {}
            stays = [folder]
            try:
                if not fsutil.is_valid_package(name):
                    raise ValueError(f"{name} does not have the name of a game, so its saves cannot be backed up.")
                with fsutil.game_change(name, "uninstalled"):
                    dep = read_record(os.path.join(folder, "deployment.json"), place)
                    if dep or os.listdir(folder):
                        res = Uninstaller._uninstall(name, folder, dep, keep_saves)
            except fsutil.GameBusy as e:
                stays = [os.path.join(p["path"], name) for p in places]  # a move has it on two drives
                res = {"error": f"{name}: {e}", "busy": True}
            except Exception as e:
                res = {"error": str(e) or type(e).__name__}
            if res.get("success"):
                summary["games_removed_count"] += 1
            if res.get("warning"):
                summary["details"].append(res["warning"])
            if res.get("error") and os.path.isdir(folder) and (keep_saves or res.get("busy")):
                kept.update(os.path.realpath(path) for path in stays)
                summary["details"].append(f"{res['error']} It stays in {folder}.")
            elif res.get("error"):
                summary["details"].append(res["error"])
        return kept

    @staticmethod
    def _remove_games_folder(folder: str, keep: Set[str]) -> None:
        """Deletes a quest-frame folder, except the game folders listed (by real path) in keep."""
        if not os.path.isdir(folder) or os.path.realpath(folder) in keep:
            return
        try:
            entries = [os.path.join(folder, name) for name in os.listdir(folder)] if keep else []
        except OSError:
            return  # cannot tell the kept games apart: delete nothing
        if not any(os.path.realpath(p) in keep for p in entries):
            fsutil.remove_tree(folder)
            return
        for p in entries:
            if os.path.realpath(p) in keep:
                continue
            if os.path.isdir(p) and not os.path.islink(p):
                fsutil.remove_tree(p)
            else:
                try:
                    os.remove(p)
                except OSError:
                    pass

    @staticmethod
    def _stop_server_started_without_systemd() -> None:
        """Ends FrameLoad servers that run.sh --daemon, the autostart entry or install.sh started directly.

        They are found by their command line: the pid file run.sh writes can be stale and name anything. One with
        another home folder has its own games and settings and stays."""
        try:
            pids = [int(n) for n in os.listdir("/proc") if n.isdigit()]
        except OSError:
            return
        for pid in pids:
            if pid == os.getpid():
                continue
            try:
                with open(f"/proc/{pid}/cmdline", "rb") as f:
                    args = f.read().split(b"\0")
                if b"frameload.cli" not in args or b"serve" not in args:
                    continue
                with open(f"/proc/{pid}/environ", "rb") as f:
                    homes = [os.fsdecode(v[5:]) for v in f.read().split(b"\0") if v.startswith(b"HOME=")]
            except OSError:
                continue
            if any(os.path.realpath(home) == os.path.realpath(HOME) for home in homes):
                try:
                    os.kill(pid, signal.SIGTERM)
                except OSError:
                    pass

