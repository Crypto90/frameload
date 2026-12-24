"""What keeps a player's saves: moving, backing up, restoring and uninstalling games, and cards that come back
under another path. `podman` is a stand-in script here that runs the commands it is given."""
from __future__ import annotations
import tests  # noqa: F401 - first: a throwaway home folder and no network

import contextlib
import http.client
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from axml_builder import manifest, write_apk  # noqa: E402

from frameload import cli, config  # noqa: E402
from frameload.installer import placing  # noqa: E402
from frameload.installer.lepton_quest import LeptonInstaller  # noqa: E402
from frameload.manager import backup, guard, installed, sessions, storage  # noqa: E402
from frameload.manager.backup import DamagedBackup, SaveBackupManager  # noqa: E402
from frameload.manager.installed import InstalledManager  # noqa: E402
from frameload.manager.launcher import GameLauncher  # noqa: E402
from frameload.manager.mods import ModManager  # noqa: E402
from frameload.manager.storage import StorageManager  # noqa: E402
from frameload.manager.tuning import TuningManager  # noqa: E402
from frameload.manager.uninstaller import Uninstaller  # noqa: E402
from frameload.system import fsutil, power, shortcuts, steam_session  # noqa: E402
from frameload.system.steam_vdf import vdf_decode, vdf_encode  # noqa: E402

PKG = "com.studio.game"

# `podman unshare cmd...` runs cmd. FAKE_TAR: cut = the drive is full half-way, one = a file cannot be read.
FAKE_PODMAN = r"""#!/usr/bin/env bash
[[ "$1" == unshare ]] || exit 0
shift
"$@"; code=$?
if [[ "$1" == tar && "$2" == -czf ]]; then
    case "${FAKE_TAR:-}" in
        cut) size=$(stat -c %s "$3"); truncate -s $((size / 2)) "$3"
             echo "tar: $3: Wrote only 4096 of 10240 bytes" >&2; echo "tar: Error is not recoverable: exiting now" >&2; exit 2;;
        one) echo "tar: internal/x/save.lock: Cannot open: Permission denied" >&2
             echo "tar: Exiting with failure status due to previous errors" >&2; exit 2;;
    esac
fi
exit $code
"""


def write(path, data="x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(data)
    return path


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


class SavesCase(unittest.TestCase):
    """A headset in a temp folder: internal storage, a card called SD, one Steam user."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="fl-saves-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.internal = os.path.join(self.tmp, "home", "Applications", "quest-frame")
        os.makedirs(self.internal)
        self.media = os.path.join(self.tmp, "media")
        os.makedirs(os.path.join(self.media, "SD", "quest-frame"))
        self.backups = os.path.join(self.tmp, "backups")
        self.steam = os.path.join(self.tmp, "steam")
        self.vdf = os.path.join(self.steam, "userdata", "123", "config", "shortcuts.vdf")
        os.makedirs(os.path.dirname(self.vdf))

        fake = write(os.path.join(self.tmp, "bin", "podman"), FAKE_PODMAN)
        os.chmod(fake, os.stat(fake).st_mode | stat.S_IEXEC)
        for p in (
            patch.dict(os.environ, {"PATH": os.path.dirname(fake) + os.pathsep + os.environ["PATH"], "FAKE_TAR": ""}),
            patch.object(config, "DATA_DIR", os.path.join(self.tmp, "data")),
            patch.object(sessions, "SESSION_DIR", os.path.join(self.tmp, "data", "sessions")),
            patch.object(installed, "ANCHOR_DIR", self.internal),
            patch.object(storage, "ANCHOR_DIR", self.internal),
            patch.object(StorageManager, "get_devices", side_effect=self.devices),
            patch.object(backup, "BACKUP_DIR", self.backups),
            patch.object(backup, "AUTO_INDEX", os.path.join(self.backups, "automatic.json")),
            patch.object(shortcuts, "STEAM_DIR", self.steam),
            patch.object(shortcuts, "get_steam_users", return_value=["123"]),
            patch.object(steam_session, "STATE_FILE", os.path.join(self.tmp, "steam_shortcuts.json")),
            patch.object(storage, "MOVE_HEADROOM", 0),
        ):
            p.start()
            self.addCleanup(p.stop)

    def devices(self):
        out = [{"id": "internal", "name": "Internal Storage", "path": os.path.join(self.tmp, "home"),
                "is_external": False, "total_bytes": 10**12, "free_bytes": 10**11, "used_bytes": 1}]
        for name in sorted(os.listdir(self.media)):
            out.append({"id": f"ext_{name}", "name": f"microSD Card ({name})", "path": os.path.join(self.media, name),
                        "is_external": True, "total_bytes": 10**12, "free_bytes": 10**11, "used_bytes": 1})
        return out

    def card(self, name="SD"):
        return os.path.join(self.media, name, "quest-frame")

    def game(self, library, pkg=PKG, save="level 9", **record):
        folder = os.path.join(library, pkg)
        for name in ("lepton-app", "lepton-shaders", "artwork"):
            os.makedirs(os.path.join(folder, name))
        write(os.path.join(folder, "lepton-app", "game.apk"), "apk " * 5000)
        os.makedirs(os.path.join(folder, "lepton-data", "external", "Android", "data", pkg, "files"))
        if save:
            write(self.save_of(library, pkg), save)
        dep = {"package": pkg, "title": "Game", "appid": 77, "base": folder, "anchor": folder, "device_id": "internal",
               "kind": "quest", "is_vr": True, "framebridge": False, "hand_tracking": "none",
               "installed_by": "frameload", "layout_version": 14, **record}
        write(os.path.join(folder, "deployment.json"), json.dumps({k: v for k, v in dep.items() if v is not None}))
        write(os.path.join(folder, "launch.sh"), f"#!/usr/bin/env bash\napp_dir={folder}\n")
        return folder

    def save_of(self, library, pkg=PKG):
        return os.path.join(library, pkg, "lepton-data", "internal", pkg, "files", "save.dat")

    def shortcut(self, *folders):
        entries = {str(i): {"appid": 77 + i, "appname": "Game", "Exe": f'"{f}/launch.sh"', "StartDir": f,
                            "LaunchOptions": "mine"} for i, f in enumerate(folders)}
        with open(self.vdf, "wb") as f:
            f.write(vdf_encode({"shortcuts": entries}))

    def tiles(self):
        with open(self.vdf, "rb") as f:
            return [(v["Exe"].strip('"'), v["appid"]) for v in vdf_decode(f.read())["shortcuts"].values()]

    def other_drive(self):
        """Makes the temp folders behave like two drives: a plain rename between them fails."""
        real = os.rename

        def rename(src, dst):
            if (src.startswith(self.media)) != (dst.startswith(self.media)):
                raise OSError(18, "Invalid cross-device link")
            return real(src, dst)
        p = patch("frameload.system.fsutil.os.rename", side_effect=rename)
        p.start()
        self.addCleanup(p.stop)

    def names(self, library):
        return sorted(os.listdir(library))


class TestMove(SavesCase):
    def setUp(self):
        super().setUp()
        self.other_drive()

    def test_two_moves_at_once_never_lose_the_game(self):
        for round_ in range(4):
            here, there = (self.internal, self.card()) if round_ % 2 == 0 else (self.card(), self.internal)
            if not round_:
                self.game(self.internal)
            start, results = threading.Barrier(3), []

            def move(target="ext_SD" if round_ % 2 == 0 else "internal"):
                start.wait(10)
                try:
                    results.append(StorageManager.move_game(PKG, target)["moved"])
                except fsutil.GameBusy as e:
                    results.append(str(e))
            threads = [threading.Thread(target=move) for _ in range(3)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(30)
            self.assertEqual(results.count(True), 1, results)
            for other in (r for r in results if r is not True):
                self.assertTrue(other is False or "being moved" in other, results)
            self.assertEqual(read(self.save_of(there)), "level 9")
            self.assertEqual((self.names(here), self.names(there)), ([], [PKG]))

    def test_the_record_is_read_again_once_the_move_has_the_game(self):
        self.game(self.internal)
        with fsutil.game_change(PKG, "moved"):
            out = []
            t = threading.Thread(target=lambda: out.append(self.outcome(StorageManager.move_game, PKG, "ext_SD")))
            t.start()
            t.join(10)
        self.assertIn("This game is being moved right now", out[0])
        self.assertTrue(StorageManager.move_game(PKG, "ext_SD")["moved"])
        self.assertFalse(StorageManager.move_game(PKG, "ext_SD")["moved"])  # it is there already
        res = StorageManager.batch_move([PKG, "not/a/package"], "internal")
        self.assertEqual((res["moved_count"], len(res["errors"])), (1, 1))
        self.assertEqual(read(self.save_of(self.internal)), "level 9")

    @staticmethod
    def outcome(call, *args):
        try:
            return call(*args)
        except Exception as e:
            return str(e)

    def test_a_move_that_fails_deletes_only_its_own_copy(self):
        folder = self.game(self.internal)
        # Without the lock (another FrameLoad version, say) someone else finishes first: that copy stays.
        taken = os.path.join(self.card(), PKG)
        real = fsutil.unshare

        def slow(args, *rest, **how):
            result = real(args, *rest, **how)
            if args[0] == "cp":
                write(os.path.join(taken, "other"), "the other copy")
            return result
        with patch("frameload.system.fsutil.unshare", side_effect=slow), self.assertRaises(OSError):
            fsutil.move_tree(folder, taken)
        self.assertEqual(self.names(self.card()), [PKG])
        self.assertEqual(self.names(taken), ["other"])
        self.assertEqual(read(self.save_of(self.internal)), "level 9")

        shutil.rmtree(taken)
        with patch("frameload.system.fsutil.tree_files", side_effect=[{"a": (3, 30)}, {}]), self.assertRaises(OSError):
            fsutil.move_tree(folder, taken)
        self.assertEqual(self.names(self.card()), [])
        self.assertTrue(os.path.isfile(self.save_of(self.internal)))

    def test_a_copy_on_its_way_is_not_in_the_library(self):
        self.game(self.internal)
        seen = []
        real = fsutil.tree_files

        def look(path):
            seen.append(([g["anchor"] for g in InstalledManager.list_installed()], self.names(self.card())))
            return real(path)
        with patch("frameload.system.fsutil.tree_files", side_effect=look):
            StorageManager.move_game(PKG, "ext_SD")
        for anchors, names in seen:
            self.assertEqual(anchors, [os.path.join(self.internal, PKG)])
            self.assertTrue(names[0].startswith(f".moving-{PKG}~"), names)

    def test_what_a_crash_left_goes_with_the_next_move_of_that_game(self):
        self.game(self.internal)
        for library, name in ((self.card(), f".moving-{PKG}~0123abcd"), (self.internal, f".moved-{PKG}~0123abcd"),
                              (self.card(), f".moving-{PKG}.two~0123abcd"), (self.card(), f".moving-{PKG}~mine")):
            write(os.path.join(library, name, "lepton-data", "x"))
        StorageManager.move_game(PKG, "ext_SD")
        self.assertEqual(self.names(self.internal), [])
        self.assertEqual(self.names(self.card()), [f".moving-{PKG}.two~0123abcd", f".moving-{PKG}~mine", PKG])

    def test_an_original_that_cannot_be_deleted_is_not_found_as_the_game(self):
        self.game(self.internal)
        with patch("frameload.system.fsutil.remove_tree", return_value=False):
            res = StorageManager.move_game(PKG, "ext_SD")
        self.assertTrue(res["success"])
        self.assertIn("could not be deleted", res["warning"])
        self.assertEqual([g["anchor"] for g in InstalledManager.list_installed()], [os.path.join(self.card(), PKG)])

    def test_the_shortcut_moves_along_and_a_frameport_launcher_stays_its_own(self):
        folder = self.game(self.internal, installed_by="frameport")
        write(os.path.join(folder, "launch.sh"), f"#!/bin/bash\n# FramePort\napp_dir={folder}\n")
        self.shortcut(folder)
        StorageManager.move_game(PKG, "ext_SD")
        new = os.path.join(self.card(), PKG)
        self.assertEqual(self.tiles(), [(f"{new}/launch.sh", 77)])
        self.assertEqual(read(os.path.join(new, "launch.sh")), f"#!/bin/bash\n# FramePort\napp_dir={new}\n")
        dep = json.loads(read(os.path.join(new, "deployment.json")))
        self.assertEqual((dep["anchor"], dep["base"], dep["device_id"]), (new, new, "ext_SD"))
        self.assertFalse({"moved_from", "device_name", "is_external"} & set(dep))

    def test_a_game_whose_files_are_elsewhere_is_not_torn_apart(self):
        files = os.path.join(self.media, "SD", "FramePort", PKG)
        write(os.path.join(files, "lepton-data", "internal", PKG, "save.dat"))
        folder = self.game(self.internal, base=files, anchor=None, device_id=None, installed_by="frameport")
        os.makedirs(os.path.join(self.media, "USB"))
        with self.assertRaisesRegex(RuntimeError, "FramePort"):
            StorageManager.move_game(PKG, "ext_USB")
        self.assertTrue(os.path.isdir(folder))
        self.assertTrue(all(d["unusable"] for d in StorageManager.move_targets(PKG)["devices"]))

    def test_a_setting_saved_at_any_moment_of_a_move_stays(self):
        moments = {
            "copied": ("frameload.system.fsutil.unshare", fsutil.unshare),
            "compared": ("frameload.system.fsutil._aside", fsutil._aside),  # its second call: the original goes
            "deleted": ("frameload.system.fsutil.remove_tree", fsutil.remove_tree),
            "launcher": ("frameload.system.shortcuts.move_shortcut", shortcuts.move_shortcut),
            "shortcut": ("frameload.system.shortcuts.register_game_in_steam", shortcuts.register_game_in_steam),
        }
        # The first is saved before. 80 and 72 take as many bytes; the others change what else is written.
        for change in ({"refresh_rate": 80}, {"refresh_rate": 120, "scale": 1.4}, {"foveation": "fixed", "text_input": True}):
            for moment, (name, real) in moments.items():
                with self.subTest(moment=moment, change=change):
                    folder = self.game(self.internal, framebridge=True, settings={"refresh_rate": 72, "scale": 1.3},
                                       layout_version=15)
                    write(os.path.join(folder, "settings.conf"), "scale=1.30\nrefresh_rate=72\nmine=1\n")
                    self.shortcut(folder)
                    saved, threads = [], []

                    def save(*args, **kwargs):
                        result = real(*args, **kwargs)
                        if moment == "copied" and args[0][0] != "cp":
                            return result  # the files are only looked at
                        threads.append(threading.Thread(
                            target=lambda: saved.append(TuningManager.save_game_tuning(PKG, change))))
                        threads[-1].start()
                        threads[-1].join(0.2 if moment == "compared" else 10)  # it waits while the folders change places
                        return result
                    with patch(name, side_effect=save):
                        res = StorageManager.move_game(PKG, "ext_SD")
                    for t in threads:
                        t.join(10)
                    self.assertTrue(res["moved"] and saved, res)
                    new = os.path.join(self.card(), PKG)
                    dep = json.loads(read(os.path.join(new, "deployment.json")))
                    self.assertEqual({k: dep["settings"].get(k) for k in change}, change)
                    self.assertEqual((dep["anchor"], dep["base"], dep["device_id"]), (new, new, "ext_SD"))
                    self.assertNotIn("moved_from", dep)
                    self.assertEqual((self.names(self.internal), self.names(self.card())), ([], [PKG]))
                    launcher, conf = read(os.path.join(new, "launch.sh")), read(os.path.join(new, "settings.conf"))
                    self.assertIn(f"app_dir={new}\n", launcher)
                    self.assertEqual("FDM_DEBUG" in launcher, "foveation" in change)
                    self.assertIn(f"refresh_rate={change.get('refresh_rate', 72)}\n", conf)
                    self.assertIn("mine=1\n", conf)
                    self.assertEqual(os.path.exists(os.path.join(new, "lepton-app", "lepton-show-flatscreen")),
                                     "text_input" in change)
                    shutil.rmtree(new)

    def test_a_setting_saved_while_a_returned_card_is_put_right_stays(self):
        old = self.game(self.card(), device_id="ext_SD")
        self.shortcut(old)
        os.rename(os.path.join(self.media, "SD"), os.path.join(self.media, "SD1"))
        real = shortcuts.move_shortcut

        def save(*args):
            TuningManager.save_game_tuning(PKG, {"refresh_rate": 120})
            return real(*args)
        with patch.object(shortcuts, "move_shortcut", save):
            StorageManager.repair_returned_games()
        dep = json.loads(read(os.path.join(self.card("SD1"), PKG, "deployment.json")))
        self.assertEqual((dep["settings"], dep["device_id"], "moved_from" in dep), ({"refresh_rate": 120}, "ext_SD1", False))

    def test_what_the_end_of_a_session_writes_does_not_stop_the_move(self):
        folder = self.game(self.internal)
        write(os.path.join(folder, ".launch_error"), "an earlier start")
        real = fsutil.unshare

        def copy(args, *rest, **how):
            result = real(args, *rest, **how)
            if args[0] == "cp":  # the launcher of the game the move has just stopped
                write(os.path.join(folder, ".session_end"), "1 2 137\n")
                os.remove(os.path.join(folder, ".launch_error"))
            return result
        with patch("frameload.system.fsutil.unshare", side_effect=copy):
            self.assertTrue(StorageManager.move_game(PKG, "ext_SD")["moved"])
        self.assertEqual(read(os.path.join(self.card(), PKG, ".session_end")), "1 2 137\n")
        self.assertFalse(os.path.exists(os.path.join(self.card(), PKG, ".launch_error")))

    def test_a_move_that_breaks_after_the_files_moved_is_finished_later(self):
        folder = self.game(self.internal)
        self.shortcut(folder)
        with patch.object(shortcuts, "move_shortcut", side_effect=OSError(28, "No space left on device")), \
                self.assertRaisesRegex(RuntimeError, "Restart FrameLoad"):
            StorageManager.move_game(PKG, "ext_SD")
        self.assertEqual(StorageManager.repair_returned_games(), [])
        new = os.path.join(self.card(), PKG)
        self.assertEqual(self.tiles(), [(f"{new}/launch.sh", 77)])
        self.assertNotIn("moved_from", json.loads(read(os.path.join(new, "deployment.json"))))


    def test_the_original_goes_only_once_the_drive_has_the_copy(self):
        folder = self.game(self.internal)
        seen = []

        @contextlib.contextmanager
        def drive(where):
            def flush():
                seen.append((where, self.names(self.internal), [n.split("~")[0] for n in self.names(self.card())]))
                if len(seen) in broken:
                    raise OSError(5, "Input/output error")
            yield flush
        for broken in ({1}, {2}, set()):
            seen.clear()
            with patch.object(fsutil, "drive_writes", drive):
                if broken:
                    with self.assertRaisesRegex(OSError, "Input/output"):
                        StorageManager.move_game(PKG, "ext_SD")
                    self.assertEqual((read(self.save_of(self.internal)), self.names(self.card())), ("level 9", []))
                else:
                    StorageManager.move_game(PKG, "ext_SD")
        # Once under the copy's own name, once more after it became the game; the original was there both times.
        self.assertEqual(seen, [(self.card(), [PKG], [f".moving-{PKG}"]), (self.card(), [PKG], [PKG])])
        self.assertFalse(os.path.exists(folder))

    def test_a_drive_that_reports_an_error_is_one(self):
        class Libc:
            def syncfs(self, fd):
                return -1
        with fsutil.drive_writes(self.tmp) as flush:
            flush()
            with patch("ctypes.CDLL", return_value=Libc()), patch("ctypes.get_errno", return_value=5), \
                    self.assertRaisesRegex(OSError, "could not store everything"):
                flush()

    def test_a_save_only_the_container_can_see_counts(self):
        self.game(self.internal)
        real = fsutil.unshare

        def look(args, *rest, **how):
            code, out = real(args, *rest, **how)
            if args[0] == "find" and ".moving-" in args[1]:
                entries = [e for e in out.split("\0") if "save.dat" not in e]
                self.assertEqual(len(entries), out.count("\0"))
                out = "\0".join(entries)
            return code, out
        with patch.object(fsutil, "unshare", look), patch.object(fsutil, "tree_stats", return_value=(1, 1)), \
                self.assertRaisesRegex(OSError, "does not match the original"):
            StorageManager.move_game(PKG, "ext_SD")
        self.assertEqual((read(self.save_of(self.internal)), self.names(self.card())), ("level 9", []))

    def test_the_game_cannot_be_started_while_it_is_moved(self):
        folder = self.game(self.internal)
        self.assertTrue(TuningManager.apply_tuning_to_game(PKG))  # its real launcher
        real, starts = fsutil.unshare, []

        def copy(args, *rest, **how):
            if args[0] == "cp":
                starts.append(subprocess.run(["bash", os.path.join(folder, "launch.sh")], capture_output=True, text=True))
                starts.append(guard.running_games(guard.installed_games()))
            return real(args, *rest, **how)
        with patch.object(fsutil, "unshare", copy):
            self.assertTrue(StorageManager.move_game(PKG, "ext_SD")["moved"])
        self.assertEqual(starts[0].returncode, 1)
        self.assertIn("moving this game to another drive", starts[0].stderr)
        self.assertEqual(starts[1], [])  # nor does the freeze guard take it for a running game
        self.assertEqual(read(os.path.join(self.card(), PKG, ".launch.lock")), "")

    def test_a_move_to_a_folder_goes_to_a_drive_or_nowhere(self):
        self.game(self.internal)
        with self.assertRaisesRegex(ValueError, "internal .*ext_SD"):
            StorageManager.move_game(PKG, self.tmp)
        self.assertEqual(self.names(self.internal), [PKG])
        res = StorageManager.move_game(PKG, os.path.join(self.media, "SD"))
        self.assertEqual((res["to_device"], self.names(self.card())), ("ext_SD", [PKG]))

    def test_private_saves_count_in_a_games_size(self):
        folder = self.game(self.internal)
        write(self.save_of(self.internal), "x" * 300_000)
        with patch.object(storage, "get_dir_size", return_value=1000):  # what this user can see
            game = StorageManager.get_storage_overview("internal")["games"][0]
            self.assertGreaterEqual(game["saves_bytes"], 300_000)
            self.assertGreater(game["total_bytes"], game["saves_bytes"] + game["app_bytes"])
            self.assertGreaterEqual(StorageManager.move_targets(PKG)["size_bytes"], 300_000)
            usage = shutil._ntuple_diskusage(10**9, 0, 200_000)
            with patch("frameload.manager.storage.shutil.disk_usage", return_value=usage), \
                    self.assertRaisesRegex(OSError, "Insufficient disk space"):
                StorageManager.move_game(PKG, "ext_SD")
        with patch.object(fsutil, "podman", return_value=None):
            game = StorageManager.get_storage_overview("internal")["games"][0]
        self.assertEqual(game["saves_bytes"], 300_000)
        self.assertEqual(game["app_bytes"], os.path.getsize(os.path.join(folder, "lepton-app", "game.apk")))

    def test_a_running_game_is_stopped_and_waited_for(self):
        folder = self.game(self.internal)
        lock = write(os.path.join(folder, ".launch.lock"), "")
        # The launcher of a stopped game writes its last lines before it ends.
        script = f"exec 9>>'{lock}'; flock 9; echo ready; read x; sleep 0.7; echo '1 2' >>'{folder}/.playtime'"
        with subprocess.Popen(["bash", "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as game:
            game.stdout.readline()
            with patch.object(GameLauncher, "stop", side_effect=lambda pkg, by: print("stop", file=game.stdin, flush=True)) as stop:
                self.assertTrue(StorageManager.move_game(PKG, "ext_SD")["moved"])
            stop.assert_called_once()
        self.assertEqual(read(os.path.join(self.card(), PKG, ".playtime")), "1 2\n")

        lock = os.path.join(self.card(), PKG, ".launch.lock")
        with subprocess.Popen(["bash", "-c", f"exec 9>>'{lock}'; flock 9; echo ready; exec sleep 30"],
                              stdout=subprocess.PIPE) as game, \
                patch.object(storage, "STOP_WAIT", 0.3), patch.object(GameLauncher, "stop"):
            game.stdout.readline()
            with self.assertRaisesRegex(placing.GameRunning, "Close it, then try again"):
                StorageManager.move_game(PKG, "internal")
            game.kill()
        self.assertEqual((self.names(self.internal), self.names(self.card())), ([], [PKG]))
        self.assertFalse(os.path.exists(sessions._marker_path(PKG)))  # its session was not ended by FrameLoad

    def test_a_copy_that_is_the_very_same_game_is_no_obstacle(self):
        folder = self.game(self.internal)
        twin = os.path.join(self.card(), PKG)
        subprocess.run(["cp", "-a", folder, twin], check=True)
        self.assertTrue(StorageManager.move_game(PKG, "ext_SD")["moved"])
        self.assertEqual((self.names(self.internal), self.names(self.card())), ([], [PKG]))
        # One with another save is somebody's, or a newer one.
        subprocess.run(["cp", "-a", twin, folder], check=True)
        write(self.save_of(self.internal), "level 10")
        dep = json.loads(read(os.path.join(folder, "deployment.json")))
        self.assertEqual(InstalledManager.get_game(PKG)["anchor"], twin, dep)
        with self.assertRaisesRegex(FileExistsError, "Rename that folder"):
            StorageManager.move_game(PKG, "internal")
        self.assertEqual(read(self.save_of(self.internal)), "level 10")


class TestMoveJobs(SavesCase):
    """Moves the dashboard starts: they run on by themselves and say how far they are."""

    def setUp(self):
        super().setUp()
        self.other_drive()
        p = patch.object(storage.MoveJobs, "_jobs", {})
        p.start()
        self.addCleanup(p.stop)

    def slowly(self, steps=3):
        """cp takes some seconds, in which the drive fills up."""
        real, free = fsutil.unshare, [10**9]

        def unshare(args, timeout=3600, tick=None):
            if args[0] == "cp":
                for _ in range(steps):
                    free[0] -= 5000
                    tick()
                    self.seen.append((storage.MoveJobs.all()[-1], power.busy_reason()))
                    self.gate.wait(5)
            return real(args, timeout, tick)
        def stat(path):
            return types.SimpleNamespace(f_bfree=free[0], f_bavail=free[0], f_blocks=10**12, f_ffree=1, f_frsize=1)
        self.seen, self.gate = [], threading.Event()
        for p in (patch.object(fsutil, "unshare", unshare), patch("frameload.system.fsutil.os.statvfs", stat)):
            p.start()
            self.addCleanup(p.stop)

    def wait(self, job):
        for _ in range(100):
            now = next(j for j in storage.MoveJobs.all() if j["id"] == job["id"])
            if not now["running"]:
                return now
            time.sleep(0.05)
        self.fail(f"still running: {now}")

    def test_progress_and_result(self):
        self.game(self.internal)
        self.slowly()
        self.gate.set()
        job = storage.MoveJobs.start([PKG], "ext_SD")
        self.assertEqual((job["target_name"], job["running"]), ("microSD Card (SD)", True))
        done = self.wait(job)
        self.assertEqual((done["percent"], done["result"]["success"], done["result"]["moved_count"]), (100, True, 1))
        percents = [j["percent"] for j, _ in self.seen]
        self.assertEqual(percents, sorted(percents))
        self.assertTrue(0 < percents[0] < percents[-1] <= 95, percents)
        self.assertEqual((self.seen[0][0]["title"], self.seen[0][0]["step"], self.seen[0][1]), ("Game", "copying", "Moving Game"))
        self.assertEqual(power.busy_reason(), "")  # the headset may sleep again
        self.assertEqual(storage.MoveJobs.running(), [])

    def test_canceling_leaves_the_game_where_it_was(self):
        self.game(self.internal)
        self.game(self.internal, "com.studio.two")
        self.slowly()
        job = storage.MoveJobs.start([PKG, "com.studio.two"], "ext_SD")
        for _ in range(100):
            if self.seen:
                break
            time.sleep(0.05)
        self.assertEqual(storage.MoveJobs.running(), ["Game"])
        self.assertTrue(storage.MoveJobs.cancel(job["id"]))
        self.gate.set()
        done = self.wait(job)
        self.assertEqual((done["result"]["canceled"], done["result"]["success"], done["result"]["moved_count"]), (True, False, 0))
        self.assertEqual((self.names(self.internal), self.names(self.card())), ([PKG, "com.studio.two"], []))
        self.assertFalse(storage.MoveJobs.cancel(job["id"]))

    def test_no_time_limit_but_one_for_standing_still(self):
        self.game(self.internal)
        self.assertIsNone(self.reached(0))
        self.assertIn("Nothing could be written to the drive for 15 minutes", self.reached(1000))
        self.assertEqual(read(self.save_of(self.internal)), "level 9")

    def reached(self, wait):
        """What a copy says that stands still for `wait` seconds after two hours of work."""
        clock, free = [0.0], [10**9]
        with patch("frameload.system.fsutil.os.statvfs",
                   lambda path: types.SimpleNamespace(f_bfree=free[0], f_ffree=1, f_frsize=1)), \
                patch("frameload.system.fsutil.time.monotonic", lambda: clock[0]):
            tick = fsutil._watch_copy(self.tmp, lambda step, written: None)
            for _ in range(8):
                clock[0] += 880
                free[0] -= 1
                tick()
            clock[0] += wait
            try:
                return tick()
            except OSError as e:
                return str(e)


class TestBackup(SavesCase):
    def setUp(self):
        super().setUp()
        self.game(self.internal)
        self.save = self.save_of(self.internal)
        with open(self.save, "wb") as f:
            f.write(os.urandom(200_000))

    def archives(self):
        return sorted(n for n in os.listdir(self.backups) if n != "automatic.json") if os.path.isdir(self.backups) else []

    def test_a_whole_backup(self):
        res = SaveBackupManager.backup_saves(PKG)
        self.assertEqual((res["complete"], res["warning"], self.archives()), (True, "", [res["filename"]]))
        self.assertIn(f"internal/{PKG}/files/save.dat", [m.name for m in backup.read_archive(res["path"])])
        again = SaveBackupManager.backup_saves(PKG)  # within the same second
        self.assertEqual(len(self.archives()), 2)
        self.assertTrue(backup.BACKUP_NAME.fullmatch(again["filename"]))

    def test_a_cut_backup_is_deleted_and_reported(self):
        os.environ["FAKE_TAR"] = "cut"
        with self.assertRaisesRegex(OSError, "could not be finished: .*Wrote only"):
            SaveBackupManager.backup_saves(PKG)
        with patch("frameload.manager.backup.shutil.disk_usage", return_value=shutil._ntuple_diskusage(10, 10, 0)), \
                self.assertRaisesRegex(OSError, "not have enough room"):
            SaveBackupManager.backup_saves(PKG)
        self.assertEqual(self.archives(), [])

    def test_a_backup_that_lacks_a_file_is_kept_and_says_so(self):
        os.environ["FAKE_TAR"] = "one"
        res = SaveBackupManager.backup_saves(PKG)
        self.assertTrue(res["success"])
        self.assertFalse(res["complete"])
        self.assertIn("files are missing from it (internal/x/save.lock: Cannot open: Permission denied)", res["warning"])
        self.assertEqual(self.archives(), [res["filename"]])

    def test_without_podman_one_unreadable_file_does_not_cost_the_others(self):
        write(os.path.join(os.path.dirname(self.save), "a.dat"), "a")
        real = tarfile.TarFile.add

        def add(tar, name, *args, **kwargs):
            if str(name).endswith("a.dat"):
                raise PermissionError(13, "Permission denied", name)
            return real(tar, name, *args, **kwargs)
        with patch("frameload.system.fsutil.podman", return_value=None):
            with patch.object(tarfile.TarFile, "add", add):
                res = SaveBackupManager.backup_saves(PKG)
            self.assertFalse(res["complete"])
            self.assertIn("a.dat", res["warning"])
            self.assertIn(f"internal/{PKG}/files/save.dat", [m.name for m in backup.read_archive(res["path"])])

            def full(tar, *args, **kwargs):
                raise OSError(28, "No space left on device")
            with patch.object(tarfile.TarFile, "addfile", full), patch.object(tarfile.TarFile, "close", full), \
                    self.assertRaisesRegex(OSError, "enough room"):
                SaveBackupManager.backup_saves(PKG)
        self.assertEqual(self.archives(), [res["filename"]])

    def test_what_a_crash_left_unfinished_goes(self):
        write(os.path.join(self.backups, f"{PKG}_save_20260101_000000.tar.gz.part"))
        write(os.path.join(self.backups, f"{PKG}_save_x_save_20260101_000000.tar.gz.part"))  # another package's
        res = SaveBackupManager.backup_saves(PKG)
        self.assertEqual(self.archives(), sorted([res["filename"], f"{PKG}_save_x_save_20260101_000000.tar.gz.part"]))

    @patch.object(backup, "KEEP_ALL", 0)  # the ones of the last days stay in any case
    def test_automatic_backups_never_push_out_the_good_ones(self):
        good = [SaveBackupManager.backup_before_change(PKG)["filename"] for _ in range(3)]
        os.environ["FAKE_TAR"] = "cut"
        for _ in range(4):
            self.assertIsNone(SaveBackupManager.backup_before_change(PKG))
        self.assertEqual(self.archives(), good)
        os.environ["FAKE_TAR"] = "one"
        for number in range(1, 7):
            last = SaveBackupManager.backup_before_change(PKG)["filename"]
            index = json.loads(read(os.path.join(self.backups, "automatic.json")))
            partial = index[backup.INCOMPLETE]
            self.assertEqual((len(partial), partial[-1]), (min(number, backup.AUTO_KEEP), last))  # nor add up without end
            self.assertEqual(index[PKG], good + partial)
            self.assertEqual(self.archives(), sorted(good + partial))
        os.environ["FAKE_TAR"] = ""
        newest = SaveBackupManager.backup_before_change(PKG)["filename"]  # the ones that lack files go first
        self.assertEqual(self.archives(), good[1:] + [newest])

    @patch.object(backup, "KEEP_ALL", 0)
    def test_an_index_of_an_older_version(self):
        old = [f"{PKG}_save_2026010{i}_000000.tar.gz" for i in range(1, 4)]
        for name in old:
            write(os.path.join(self.backups, name))
        write(os.path.join(self.backups, "automatic.json"), json.dumps({PKG: old}))
        new = SaveBackupManager.backup_before_change(PKG)["filename"]
        self.assertEqual(self.archives(), sorted(old[1:] + [new]))
        self.assertEqual(json.loads(read(os.path.join(self.backups, "automatic.json"))), {PKG: old[1:] + [new]})

    def test_a_missing_data_folder_is_not_an_empty_one(self):
        shutil.rmtree(os.path.join(self.internal, PKG, "lepton-data"))
        with self.assertRaises(FileNotFoundError) as missing:
            SaveBackupManager.backup_saves(PKG)
        self.assertNotIsInstance(missing.exception, backup.NoSaveData)
        os.makedirs(os.path.join(self.internal, PKG, "lepton-data"))
        with self.assertRaises(backup.NoSaveData):
            SaveBackupManager.backup_saves(PKG)

    def test_a_cut_archive_is_refused_before_the_present_saves_change(self):
        res = SaveBackupManager.backup_saves(PKG)
        with open(self.save, "w", encoding="utf-8") as f:
            f.write("newer")
        whole = os.path.join(self.backups, res["filename"])
        with open(whole, "rb") as f:
            data = f.read()
        self.assertGreater(len(data), 100_000)
        cut = os.path.join(self.backups, f"{PKG}_save_20260101_000000.tar.gz")

        # Cut in the packed data, a flipped byte, and a proper gzip file whose tar ends between two files.
        between = io.BytesIO()
        with tarfile.open(whole) as src, tarfile.open(fileobj=between, mode="w") as dst:
            for member in src.getmembers()[:-1]:
                dst.addfile(member, src.extractfile(member) if member.isfile() else None)
            end = dst.offset
        import gzip
        for broken in (data[:len(data) // 2], data[:-4], data[:5000] + bytes([data[5000] ^ 255]) + data[5001:],
                       gzip.compress(between.getvalue()[:end]), b""):
            with open(cut, "wb") as f:
                f.write(broken)
            with self.assertRaisesRegex(DamagedBackup, "present saves are as they were"):
                SaveBackupManager.restore_backup(PKG, os.path.basename(cut))
            self.assertEqual(read(self.save), "newer")
        with patch("frameload.manager.backup.shutil.disk_usage", return_value=shutil._ntuple_diskusage(10, 9, 1)), \
                self.assertRaisesRegex(OSError, "Nothing was restored"):
            SaveBackupManager.restore_backup(PKG, res["filename"])
        self.assertEqual(read(self.save), "newer")
        self.assertTrue(SaveBackupManager.restore_backup(PKG, res["filename"]))
        self.assertEqual(os.path.getsize(self.save), 200_000)

    def test_a_restore_needs_room_only_for_what_is_added(self):
        song = os.path.join(self.internal, PKG, "lepton-data", "external", "song.dat")
        with open(song, "wb") as f:
            f.write(os.urandom(3 << 20))
        name = SaveBackupManager.backup_saves(PKG)["filename"]
        for podman in (fsutil.podman, lambda: None):
            with patch("frameload.manager.backup.shutil.disk_usage", return_value=shutil._ntuple_diskusage(9, 8, 1 << 20)), \
                    patch("frameload.system.fsutil.podman", podman):
                write(self.save, "damaged")
                self.assertTrue(SaveBackupManager.restore_backup(PKG, name))
                self.assertEqual(os.path.getsize(self.save), 200_000)
                write(self.save, "damaged")
                os.remove(song)
                with self.assertRaisesRegex(OSError, "needs 3 MB more, and the game's drive has 1 MB free. Nothing was"):
                    SaveBackupManager.restore_backup(PKG, name)
                self.assertEqual(read(self.save), "damaged")
            SaveBackupManager.restore_backup(PKG, name)

    def test_a_game_being_moved_is_not_backed_up_or_updated(self):
        out = []

        def attempt():
            for call in (SaveBackupManager.backup_saves, SaveBackupManager.backup_before_change, Uninstaller.uninstall):
                try:
                    call(PKG)
                except fsutil.GameBusy as e:
                    out.append(str(e))
        with fsutil.game_change(PKG, "moved"):
            t = threading.Thread(target=attempt)
            t.start()
            t.join(10)
        self.assertEqual(len(out), 3)
        self.assertTrue(all("being moved" in text for text in out))


class TestUninstall(SavesCase):
    def test_only_a_package_name_uninstalls_anything(self):
        self.game(self.internal)
        write(os.path.join(self.tmp, "home", "Applications", "other", "x"))
        for bad in ("", None, ".", "..", "../other", f"{PKG}/", f"{PKG}/lepton-data", "*", " "):
            with self.assertRaises(ValueError):
                Uninstaller.uninstall(bad)
            res = StorageManager.batch_uninstall([bad])
            self.assertEqual((res["uninstalled_count"], res["reclaimed_bytes"]), (0, 0))
            for call in (SaveBackupManager.backup_saves, lambda p: StorageManager.move_game(p, "ext_SD")):
                with self.assertRaises((ValueError, FileNotFoundError)):
                    call(bad)
            self.assertIsNone(InstalledManager.get_game(bad))
        self.assertTrue(os.path.isfile(self.save_of(self.internal)))
        self.assertTrue(os.path.isdir(os.path.join(self.tmp, "home", "Applications", "other")))

    def test_the_command_line_says_what_is_wrong(self):
        self.game(self.internal)
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err), self.assertRaises(SystemExit) as stop, \
                patch.object(sys, "argv", ["frameload", "uninstall", "", "--keep-saves"]):
            cli.main()
        self.assertEqual(stop.exception.code, 1)
        self.assertIn("Nothing was uninstalled", err.getvalue())
        out = io.StringIO()
        with redirect_stdout(out), patch.object(sys, "argv", ["frameload", "uninstall", PKG, "--keep-saves"]):
            cli.main()
        self.assertIn(f"Save backup: {PKG}_save_", out.getvalue())
        self.assertEqual(self.names(self.internal), [])

    def test_of_a_linked_folder_only_the_link_goes(self):
        elsewhere = os.path.join(self.tmp, "elsewhere")
        folder = os.path.join(self.internal, PKG)
        real = self.game(elsewhere, anchor=folder, base=folder)
        for keep_saves in (True, False):
            os.symlink(real, folder)
            self.shortcut(folder)
            res = Uninstaller.uninstall(PKG, keep_saves=keep_saves)
            self.assertTrue(res["success"], res)
            self.assertIn(f"are still in {real}. Delete that folder", res["warning"])
            self.assertEqual((self.names(self.internal), self.tiles()), ([], []))
            self.assertEqual(read(self.save_of(elsewhere)), "level 9")
        self.assertEqual(len(SaveBackupManager.list_backups(PKG)), 1)
        write(folder, "a file")
        res = Uninstaller.uninstall(PKG)
        self.assertFalse(res["success"])
        self.assertIn("not a folder but a file", res["error"])

    def test_a_podman_that_hangs_does_not_hold_it_up_for_ever(self):
        folder, real = self.game(self.internal, appid=4242), subprocess.run

        def run(cmd, **kwargs):
            if cmd[:2] == ["podman", "kill"]:
                raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
            return real(cmd, **kwargs)
        with patch("subprocess.run", side_effect=run):
            self.assertTrue(Uninstaller.uninstall(PKG)["success"])
        self.assertFalse(os.path.exists(folder))

    def test_a_steam_list_that_cannot_be_written_does_not_hide_that_the_game_is_gone(self):
        folder = self.game(self.card())
        self.shortcut(folder)
        with patch.object(shortcuts, "backup_vdf", side_effect=OSError(28, "No space left on device", self.vdf)):
            res = Uninstaller.uninstall(PKG)
        self.assertEqual((res["success"], res["error"], res["steam_shortcut_removed"]), (True, "", False))
        self.assertEqual(res["warning"], "Game is still shown in your Steam library (No space left on device): remove it there.")
        self.assertFalse(os.path.exists(folder))

    def test_no_saves_counts_only_when_the_data_folder_is_there(self):
        folder = self.game(self.internal, save="")
        shutil.rmtree(os.path.join(folder, "lepton-data"))
        res = Uninstaller.uninstall(PKG, keep_saves=True)
        self.assertTrue(res["backup_failed"])
        self.assertIn("no save data folder", res["error"])
        self.assertTrue(os.path.isdir(folder))
        os.makedirs(os.path.join(folder, "lepton-data"))
        self.assertTrue(Uninstaller.uninstall(PKG, keep_saves=True)["success"])

    def test_a_game_with_a_broken_record_is_backed_up_too(self):
        folder = self.game(self.card())
        write(os.path.join(folder, "deployment.json"), "{broken")
        with patch.object(SaveBackupManager, "backup_saves", side_effect=OSError("disk full")):
            self.assertTrue(Uninstaller.uninstall(PKG, keep_saves=True)["backup_failed"])
        self.assertTrue(os.path.isdir(folder))
        res = Uninstaller.uninstall(PKG, keep_saves=True)
        self.assertTrue(res["success"], res)
        self.assertEqual(len(SaveBackupManager.list_backups(PKG)), 1)
        self.assertFalse(os.path.exists(folder))

    def test_an_incomplete_backup_leaves_the_game(self):
        self.game(self.internal)
        os.environ["FAKE_TAR"] = "one"
        res = Uninstaller.uninstall(PKG, keep_saves=True)
        self.assertFalse(res["success"])
        self.assertIn("files are missing", res["error"])
        self.assertTrue(os.path.isfile(self.save_of(self.internal)))
        self.assertEqual(len(SaveBackupManager.list_backups(PKG)), 1)

    def test_files_frameport_keeps_elsewhere_are_named(self):
        files = os.path.join(self.media, "SD", "FramePort", PKG)
        save = write(os.path.join(files, "lepton-data", "internal", PKG, "save.dat"))
        self.game(self.internal, base=files, anchor=None, device_id=None, installed_by="frameport")
        res = Uninstaller.uninstall(PKG, keep_saves=True)
        self.assertTrue(res["success"])
        self.assertIn(files, res["warning"])
        self.assertTrue(os.path.isfile(save))
        self.assertIn(f"internal/{PKG}/save.dat", [m.name for m in backup.read_archive(os.path.join(self.backups, res["backup"]))])


class TestRemoveFrameLoadWithGames(SavesCase):
    def test_what_only_looked_like_a_rest_stays_with_the_backups(self):
        kept = write(os.path.join(self.internal, f".kept-{PKG}~0123abcd", "save.dat"), "level 9")
        summary = self.purge(keep_backups=True)
        self.assertEqual(read(kept), "level 9")
        self.assertIn(os.path.dirname(kept), " ".join(summary["details"]))
        self.purge(keep_backups=False)
        self.assertFalse(os.path.exists(kept))

    def purge(self, keep_backups=True):
        home = os.path.join(self.tmp, "home")
        with patch("frameload.manager.uninstaller.HOME", home), \
                patch("frameload.manager.uninstaller.FRAMELOAD_DIR", os.path.join(home, "none")), \
                patch("frameload.manager.uninstaller.unregister_app_from_steam", return_value=True), \
                patch("frameload.installer.porting.backup_signing_keys", return_value=""):
            return Uninstaller.uninstall_frameload_app(purge_games=True, keep_backups=keep_backups, purge_all_data=False,
                                                       remove_install_dir=False, stop_service_last=True)

    def test_everything_whose_saves_cannot_be_kept_stays(self):
        self.game(self.internal, "com.fine")
        broken = self.game(self.card(), "com.broken")  # its record cannot be read, its saves can
        write(os.path.join(broken, "deployment.json"), "{")
        nodata = self.game(self.card(), "com.nodata")
        shutil.rmtree(os.path.join(nodata, "lepton-data"))
        odd = self.game(self.internal, "My Game v1.2")
        busy = self.game(self.internal, "com.busy")
        os.makedirs(os.path.join(self.internal, "empty"))
        ready, done = threading.Event(), threading.Event()

        def hold():
            with fsutil.game_change("com.busy", "moved"):
                ready.set()
                done.wait(20)
        t = threading.Thread(target=hold)
        t.start()
        ready.wait(10)
        res = self.purge()
        self.assertEqual(self.names(self.internal), sorted([os.path.basename(odd), os.path.basename(busy)]))
        self.assertEqual(self.names(self.card()), ["com.nodata"])
        self.assertEqual((res["games_removed_count"], res["games_kept_count"]), (2, 3))
        self.assertEqual({b["package"] for b in SaveBackupManager.list_backups()}, {"com.fine", "com.broken"})
        for name in ("My Game v1.2", "com.busy", "com.nodata"):
            self.assertTrue(any(name in line for line in res["details"]), res["details"])

        res = self.purge(keep_backups=False)  # the player wants no backups: only a game being moved stays
        self.assertEqual(self.names(self.internal), ["com.busy"])
        self.assertFalse(os.path.exists(self.card()))
        done.set()
        t.join(10)
        self.purge(keep_backups=False)
        self.assertFalse(os.path.exists(self.internal))

    def test_the_newest_backup_is_the_one_of_the_game_not_of_its_copy(self):
        for library, other in ((self.internal, self.card()), (self.card(), self.internal)):
            folder = self.game(library)
            shutil.copytree(folder, os.path.join(other, PKG))
            write(self.save_of(library), "level 12")
            res = self.purge()
            self.assertEqual((res["games_removed_count"], res["games_kept_count"]), (2, 0))
            saves = []
            for entry in SaveBackupManager.list_backups(PKG):
                with tarfile.open(os.path.join(self.backups, entry["filename"])) as tar:
                    saves.append(tar.extractfile(f"internal/{PKG}/files/save.dat").read())
            self.assertEqual(saves, [b"level 12", b"level 9"])
            shutil.rmtree(self.backups)
            os.makedirs(self.internal)
            os.makedirs(self.card())

    def test_a_card_under_another_path(self):
        self.game(self.card())
        os.rename(os.path.join(self.media, "SD"), os.path.join(self.media, "SD1"))
        res = self.purge()
        self.assertEqual((res["games_removed_count"], res["games_kept_count"]), (1, 0))
        self.assertEqual(len(SaveBackupManager.list_backups(PKG)), 1)


class TestTwoFolders(SavesCase):
    """Two drives have a folder of the same game: a copy made by hand, a move that was cut off, two installs. The one
    that is played is the game, whatever is done to it, and nothing happens to the other one unsaid."""

    def libraries(self):
        """Both directions: (library of the game, the other one, its drive)."""
        return ((self.internal, self.card(), "ext_SD"), (self.card(), self.internal, "internal"))

    def pair(self, library, other, save="level 12", played=1_700_000_100, **record):
        """A game that is played on after its folder was copied to the other library."""
        folder = self.game(library, device_id="internal" if library == self.internal else "ext_SD", **record)
        write(os.path.join(folder, ".last_played"), "1700000000\n")
        copy = os.path.join(other, PKG)
        shutil.copytree(folder, copy)
        write(self.save_of(library), save)
        if played:
            write(os.path.join(folder, ".last_played"), f"{played}\n")
        self.shortcut(folder)
        return folder, copy

    def clear(self):
        for library in (self.internal, self.card()):
            for name in os.listdir(library):
                shutil.rmtree(os.path.join(library, name), True)

    def assert_is_the_game(self, folder, save):
        """For every action: the folder its launcher and Steam tile start."""
        self.assertEqual(InstalledManager.get_game(PKG)["anchor"], folder)
        self.assertEqual([g["anchor"] for g in InstalledManager.list_installed()], [folder])
        self.assertEqual(os.path.join(placing.installed_places(PKG)[0]["path"], PKG), folder)
        self.assertEqual(read(os.path.join(folder, "launch.sh")).partition("app_dir=")[2].split("\n")[0], folder)
        self.assertEqual([exe for exe, _ in self.tiles()], [f"{folder}/launch.sh"])
        res = SaveBackupManager.backup_saves(PKG)
        with tarfile.open(res["path"]) as tar:
            self.assertEqual(tar.extractfile(f"internal/{PKG}/files/save.dat").read().decode(), save)

    def test_a_copy_made_by_hand(self):
        for library, other, drive in self.libraries():
            for played in (0, 5, 1_700_000_100):  # not since, with a clock that was wrong, later
                with self.subTest(library=library, played=played):
                    folder, copy = self.pair(library, other, played=played)
                    self.assert_is_the_game(folder, "level 12")
                    before = read(os.path.join(copy, "deployment.json"))
                    TuningManager.save_game_tuning(PKG, {"foveation": "fixed"})
                    self.assertEqual(StorageManager.repair_returned_games(), [])
                    self.assert_is_the_game(folder, "level 12")
                    self.assertEqual(json.loads(read(os.path.join(folder, "deployment.json")))["settings"], {"foveation": "fixed"})
                    self.assertEqual(read(os.path.join(copy, "deployment.json")), before)
                    with self.assertRaisesRegex(FileExistsError, "already holds files"):
                        StorageManager.move_game(PKG, drive)
                    self.clear()

    def test_a_move_of_an_older_version_that_was_cut_off_while_it_copied(self):
        for library, other, _ in self.libraries():
            for missing in ("lepton-data", "lepton-app/game.apk", "launch.sh", "deployment.json"):
                with self.subTest(library=library, missing=missing):
                    folder, copy = self.pair(library, other, played=0)
                    path = os.path.join(copy, missing)
                    shutil.rmtree(path) if os.path.isdir(path) else os.remove(path)
                    self.assert_is_the_game(folder, "level 12")
                    StorageManager.repair_returned_games()
                    self.assert_is_the_game(folder, "level 12")
                    self.clear()

    def test_a_move_of_an_older_version_that_was_cut_off_while_it_deleted_the_original(self):
        for library, other, _ in self.libraries():
            for gone in ("lepton-data", "lepton-app/game.apk", "launch.sh", f"lepton-data/internal/{PKG}/files/save.dat",
                         ".last_played", "lepton-app/obb/main.1.obb"):
                with self.subTest(library=library, gone=gone):
                    self.clear()
                    rest = self.game(library)
                    write(os.path.join(rest, "lepton-app", "obb", "main.1.obb"))
                    write(os.path.join(rest, ".last_played"), "1700000000\n")
                    copy = os.path.join(other, PKG)
                    shutil.copytree(rest, copy)
                    self.shortcut(rest)
                    path = os.path.join(rest, gone)
                    shutil.rmtree(path) if os.path.isdir(path) else os.remove(path)

                    self.assertEqual(InstalledManager.get_game(PKG)["anchor"], copy)
                    self.assertEqual(StorageManager.repair_returned_games(), [])
                    self.assert_is_the_game(copy, "level 9")
                    [left] = [n for n in self.names(library) if PKG in n]
                    self.assertTrue(left.startswith(f".kept-{PKG}~"))
                    StorageManager.move_game(PKG, "internal" if library == self.internal else "ext_SD")
                    self.assert_is_the_game(rest, "level 9")
                    self.assertEqual((self.names(library), self.names(other)), ([left, PKG], []))
                    self.assertIn(os.path.join(library, left), Uninstaller.uninstall(PKG)["warning"])
                    self.assertEqual(self.names(library), [left])  # it only looked like a rest: nothing deletes it

    def test_a_card_from_another_headset_does_not_replace_the_game(self):
        folder = self.game(self.internal, save="", time=1_790_000_000.5)  # never played, so it has less than the other
        self.shortcut(folder)
        theirs = self.game(self.card(), time=1_780_000_000.5, anchor=folder, base=folder)
        write(os.path.join(theirs, ".last_played"), "1700000000")
        for record in ({}, {"anchor": os.path.join(self.internal, "com.other.game"), "time": 1_790_000_000.5}):
            other = self.game(self.internal, "com.other.game", time=1_790_000_000.5)
            os.remove(os.path.join(other, "launch.sh"))
            dep = json.loads(read(os.path.join(theirs, "deployment.json")))
            write(os.path.join(theirs, "deployment.json"), json.dumps({**dep, **record}))
            StorageManager.repair_returned_games()
            self.assertEqual(InstalledManager.get_game(PKG)["anchor"], folder)
            self.assertEqual(self.tiles(), [(f"{folder}/launch.sh", 77)])
            self.assertEqual(self.names(self.internal), ["com.other.game", PKG])
            shutil.rmtree(other)

    def test_a_move_that_was_cut_off_when_both_folders_were_there(self):
        class Killed(BaseException):
            pass
        self.other_drive()
        for library, other, drive in self.libraries():
            with self.subTest(library=library):
                self.clear()
                folder = self.game(library)
                self.shortcut(folder)
                with patch.object(fsutil, "set_aside", side_effect=Killed), self.assertRaises(Killed):
                    StorageManager.move_game(PKG, drive)
                self.assertEqual((self.names(library), self.names(other)), ([PKG], [PKG]))
                self.assert_is_the_game(folder, "level 9")
                StorageManager.repair_returned_games()
                self.assert_is_the_game(folder, "level 9")

    def test_a_card_that_came_back_under_another_path_and_a_copy(self):
        folder, copy = self.pair(self.card(), self.internal)
        os.rename(os.path.join(self.media, "SD"), os.path.join(self.media, "SD1"))
        game = os.path.join(self.card("SD1"), PKG)
        self.assertEqual(InstalledManager.get_game(PKG)["anchor"], game)
        before = read(os.path.join(copy, "deployment.json"))
        StorageManager.repair_returned_games()
        self.assert_is_the_game(game, "level 12")
        self.assertEqual(read(os.path.join(copy, "deployment.json")), before)

    def test_a_copy_does_not_stand_in_for_the_game_while_its_card_is_out(self):
        folder, copy = self.pair(self.card(), self.internal)
        os.rename(os.path.join(self.media, "SD"), os.path.join(self.tmp, "SD"))
        before = {name: read(os.path.join(copy, name)) for name in ("deployment.json", "launch.sh")}
        self.assertEqual(StorageManager.repair_returned_games(), [])
        os.makedirs(os.path.join(self.media, "USB"))
        for action in (lambda: SaveBackupManager.backup_saves(PKG), lambda: StorageManager.move_game(PKG, "ext_USB"),
                       lambda: SaveBackupManager.restore_backup(PKG, f"{PKG}_save_20260101_000000.tar.gz"),
                       lambda: TuningManager.save_game_tuning(PKG, {"foveation": "off"}),
                       lambda: GameLauncher.launch(PKG), lambda: placing.target(PKG, "Game").__enter__(),
                       lambda: ModManager.inject_mod(PKG, self.vdf)):
            with self.assertRaisesRegex(FileNotFoundError, f"Game is in {folder}, on a drive that is not connected"):
                action()
        self.assertEqual({name: read(os.path.join(copy, name)) for name in before}, before)
        with patch.object(shortcuts, "register_frameload", return_value={}):
            steam_session.resync_shortcuts()
        self.assertEqual(self.tiles(), [(f"{folder}/launch.sh", 77)])

        with patch.object(sessions, "forget") as forget:
            res = Uninstaller.uninstall(PKG, keep_saves=True)
        self.assertTrue(res["success"], res)
        self.assertIn(f"Only the copy in {copy} was deleted. Game itself is in {folder}, on a drive that is not "
                      "connected.", res["warning"])
        forget.assert_not_called()
        os.rename(os.path.join(self.tmp, "SD"), os.path.join(self.media, "SD"))
        self.assert_is_the_game(folder, "level 12")

    def test_going_on_with_the_copy_when_the_card_is_gone_for_good(self):
        _, copy = self.pair(self.card(), self.internal)
        os.rename(os.path.join(self.media, "SD"), os.path.join(self.tmp, "SD"))
        with self.assertRaisesRegex(FileNotFoundError, f"`frameload move {PKG} internal` goes on with the copy"):
            GameLauncher.launch(PKG)
        self.assertTrue(StorageManager.move_game(PKG, "internal")["success"])
        self.assert_is_the_game(copy, "level 9")
        TuningManager.save_game_tuning(PKG, {"foveation": "off"})
        os.rename(os.path.join(self.tmp, "SD"), os.path.join(self.media, "SD"))  # it was only lost: it was played later
        self.assertEqual(InstalledManager.get_game(PKG)["anchor"], os.path.join(self.card(), PKG))

    def test_the_library_of_an_older_home_folder_is_not_a_drive_that_is_out(self):
        self.game(self.internal, anchor=f"/home/before/Applications/quest-frame/{PKG}",
                  base=f"/home/before/Applications/quest-frame/{PKG}")
        self.shortcut(f"/home/before/Applications/quest-frame/{PKG}")
        StorageManager.repair_returned_games()
        self.assert_is_the_game(os.path.join(self.internal, PKG), "level 9")

    def test_a_game_that_was_used_after_it_was_copied_is_not_a_rest(self):
        for library, other, _ in self.libraries():
            for change in ("obb", "save"):
                with self.subTest(library=library, change=change):
                    self.clear()
                    folder, copy = self.pair(library, other, played=0)
                    for place in (folder, copy):
                        write(os.path.join(place, "lepton-app", "obb", "main.1.obb"), "old")
                    write(os.path.join(folder, "lepton-data", "external", "mods", "song.zip"), "new")
                    os.remove(self.save_of(library) if change == "save" else os.path.join(folder, "lepton-app/obb/main.1.obb"))
                    StorageManager.repair_returned_games()
                    self.assertEqual(InstalledManager.get_game(PKG)["anchor"], folder)
                    self.assertEqual(self.names(library), [PKG])

    def test_saves_that_cannot_be_looked_at_or_were_put_back_are_not_given_up(self):
        real = installed.tree_files
        for library, other, _ in self.libraries():
            for case in ("private", "put back"):
                with self.subTest(library=library, case=case):
                    self.clear()
                    folder, copy = self.pair(library, other, save="level 9", played=0)
                    for place in (folder, copy):
                        write(os.path.join(place, "lepton-app", "obb", "main.1.obb"), "old")
                    os.remove(os.path.join(folder, "lepton-app/obb/main.1.obb"))
                    if case == "put back":
                        write(self.save_of(library), "level 7 (from a friend)")
                        os.utime(self.save_of(library), (1_600_000_000, 1_600_000_000))
                    hidden = patch.object(installed, "tree_files", lambda f: None if f == folder else real(f)) \
                        if case == "private" else contextlib.nullcontext()
                    with hidden:
                        StorageManager.repair_returned_games()
                        self.assertEqual(InstalledManager.get_game(PKG)["anchor"], folder)
                    self.assertEqual(self.names(library), [PKG])

    def test_a_rest_that_an_older_version_saved_a_setting_into(self):
        for library, other, _ in self.libraries():
            with self.subTest(library=library):
                self.clear()
                rest, copy = self.pair(library, other, save="level 9", played=0)
                os.remove(os.path.join(rest, "lepton-app", "game.apk"))
                shutil.rmtree(os.path.join(rest, "lepton-data"))
                later = time.time() + 60
                for name in ("launch.sh", "deployment.json"):
                    os.utime(os.path.join(rest, name), (later, later))
                self.assertEqual(InstalledManager.get_game(PKG)["anchor"], copy)
                StorageManager.repair_returned_games()
                self.assert_is_the_game(copy, "level 9")

    def test_games_on_a_drive_nothing_can_be_installed_on(self):
        self.game(self.card(), device_id="ext_SD")
        plain = self.devices
        with patch.object(StorageManager, "get_devices", side_effect=lambda: [
                {**d, "supports_lepton": not d["is_external"], "filesystem": "exfat"} for d in plain()]):
            self.assertEqual(StorageManager.batch_move([PKG], "internal", "ext_SD")["errors"], [])
            self.game(self.card(), "com.other.game", device_id="ext_SD")
            self.assertEqual(StorageManager.batch_uninstall(["com.other.game"], device_id="ext_SD")["uninstalled_count"], 1)
            with self.assertRaisesRegex(FileNotFoundError, "not connected"):
                StorageManager.library_of("ext_GONE")

    def test_games_moved_by_hand_while_their_card_is_connected(self):
        folder = self.game(self.card(), device_id="ext_SD")
        self.shortcut(folder)
        os.rmdir(self.internal)
        shutil.move(self.card(), self.internal)
        self.assertEqual(StorageManager.repair_returned_games(), [])
        self.assert_is_the_game(os.path.join(self.internal, PKG), "level 9")

    def test_the_copy_can_be_used_after_the_game_on_a_renamed_card_was_uninstalled(self):
        _, copy = self.pair(self.card(), self.internal)
        os.rename(os.path.join(self.media, "SD"), os.path.join(self.media, "SD1"))
        StorageManager.repair_returned_games()
        res = Uninstaller.uninstall(PKG)
        self.assertIn(f"Another copy of Game is in {copy}", res["warning"])
        self.assertTrue(SaveBackupManager.backup_saves(PKG)["complete"])
        self.assertIn(f"app_dir={copy}\n", read(os.path.join(copy, "launch.sh")))

    def test_a_library_that_is_a_link_to_the_card(self):
        os.rmdir(self.internal)
        os.symlink(self.card(), self.internal)
        self.game(self.card(), device_id="ext_SD")
        res = StorageManager.batch_move([PKG], "internal", "ext_SD")
        self.assertEqual(res["errors"], [])
        self.assertEqual(StorageManager.batch_uninstall([PKG], device_id="ext_SD")["uninstalled_count"], 1)
        self.assertEqual(self.names(self.card()), [])

    def test_a_copy_whose_card_is_out_is_not_ported(self):
        from frameload.installer import porting
        self.pair(self.card(), self.internal, compat={"level": "needs_port"})
        with patch.object(porting, "is_auto", return_value=True):
            self.assertEqual([g["package"] for g in porting.pending_games()], [PKG])
            os.rename(os.path.join(self.media, "SD"), os.path.join(self.tmp, "SD"))
            self.assertEqual(porting.pending_games(), [])

    def test_of_two_installs_the_one_played_last(self):
        first = self.game(self.internal, save="level 1")
        second = self.game(self.card(), save="level 20", device_id="ext_SD", appid=78)
        self.assertEqual(InstalledManager.get_game(PKG)["anchor"], first)
        write(os.path.join(second, ".last_played"), "1700000000")
        self.shortcut(second)
        self.assert_is_the_game(second, "level 20")

    def test_uninstalling_the_game_says_what_is_left(self):
        for library, other, _ in self.libraries():
            with self.subTest(library=library):
                self.clear()
                folder, copy = self.pair(library, other)
                res = Uninstaller.uninstall(PKG, keep_saves=True)
                self.assertTrue(res["success"], res)
                self.assertIn(f"Another copy of Game is in {copy} (", res["warning"])
                self.assertEqual((self.names(library), self.tiles()), ([], []))
                with tarfile.open(os.path.join(self.backups, res["backup"])) as tar:
                    self.assertEqual(tar.extractfile(f"internal/{PKG}/files/save.dat").read(), b"level 12")
                started, popen = [], subprocess.Popen
                with patch("frameload.system.steamos.is_steam_running", return_value=False), \
                        patch.object(subprocess, "Popen", lambda cmd, *args, **kwargs: started.append(cmd)
                                     if cmd[0] == "bash" else popen(cmd, *args, **kwargs)):
                    GameLauncher.launch(PKG)  # it is the game now, and its own launcher starts it
                self.assertEqual(started, [["bash", os.path.join(copy, "launch.sh")]])
                self.assertIn(f"app_dir={copy}\n", read(os.path.join(copy, "launch.sh")))
                self.assertEqual(Uninstaller.uninstall(PKG)["warning"], "")
                self.assertEqual(self.names(other), [])

        self.clear()
        self.pair(self.internal, self.card())
        os.remove(os.path.join(self.card(), PKG, "deployment.json"))  # nothing the library could show
        self.assertIn(f"More files of Game are in {self.card()}/{PKG}. Delete that folder", Uninstaller.uninstall(PKG)["warning"])

    def test_the_storage_tab_uninstalls_what_it_shows(self):
        for library, other, drive in self.libraries():
            with self.subTest(library=library):
                self.clear()
                folder, copy = self.pair(library, other)
                grid = write(os.path.join(self.steam, "userdata", "123", "config", "grid", "77p.png"))
                [shown] = StorageManager.get_storage_overview(drive)["games"]
                self.assertEqual((shown["title"], shown["anchor"]), ("Game (copy)", copy))
                here = "internal" if library == self.internal else "ext_SD"
                self.assertEqual([g["title"] for g in StorageManager.get_storage_overview(here)["games"]], ["Game"])
                res = StorageManager.batch_move([PKG], "ext_USB", drive)
                self.assertRegex(res["errors"][0]["error"], "This is only a copy of Game. The game itself is on ")
                res = StorageManager.batch_uninstall([PKG], keep_saves=True, device_id=drive)
                self.assertEqual(res["uninstalled_count"], 1)
                self.assertGreater(res["reclaimed_bytes"], 20_000)
                self.assertIn(f"Only the copy in {copy} was deleted. Game itself is in {folder}.", res["results"][0]["warning"])
                self.assertEqual(self.names(other), [])
                self.assertTrue(os.path.isfile(grid))
                self.assert_is_the_game(folder, "level 12")
                res = StorageManager.batch_uninstall([PKG], device_id=drive)  # an old page: the game is not on that drive
                self.assertEqual((res["uninstalled_count"], self.names(library)), (0, [PKG]))
                self.assertIn("is not on that drive", res["results"][0]["error"])


class TestReturnedCard(SavesCase):
    """A card is mounted as SD1 because SD was taken, or got a new label."""

    def remount(self, old="SD", new="SD1"):
        os.rename(os.path.join(self.media, old), os.path.join(self.media, new))
        return os.path.join(self.card(new), PKG)

    def test_every_action_finds_the_game_where_it_is(self):
        old = self.game(self.card(), device_id="ext_SD")
        self.shortcut(old)
        new = self.remount()
        dep = InstalledManager.get_game(PKG)
        self.assertEqual((dep["anchor"], dep["base"], dep["device_id"], dep["is_external"]), (new, new, "ext_SD1", True))
        [entry] = InstalledManager.list_installed()
        self.assertEqual((entry["anchor"], entry["base"], entry["device_id"]), (new, new, "ext_SD1"))
        self.assertTrue(entry["apk_present"])
        res = Uninstaller.uninstall(PKG, keep_saves=True)
        self.assertTrue(res["success"], res)
        with tarfile.open(os.path.join(self.backups, res["backup"])) as tar:
            self.assertIn(f"internal/{PKG}/files/save.dat", tar.getnames())
        self.assertFalse(os.path.exists(new))
        self.assertEqual(self.tiles(), [])

    def test_the_launcher_record_and_shortcut_are_put_right(self):
        old = self.game(self.card(), device_id="ext_SD", settings={"foveation": "fixed"})
        self.shortcut(old, "/opt/other")
        new = self.remount()
        write(os.path.join(self.card("SD1"), "win.app", "deployment.json"), json.dumps(
            {"package": "win.app", "kind": "pcvr", "anchor": os.path.join(self.card(), "win.app"), "installed_by": "frameload"}))
        write(os.path.join(self.card("SD1"), "win.app", "launch.sh"), f"app_dir={self.card()}/win.app\nexec proton\n")

        self.assertEqual(StorageManager.repair_returned_games(), [])
        dep = json.loads(read(os.path.join(new, "deployment.json")))
        self.assertEqual((dep["anchor"], dep["base"], dep["device_id"]), (new, new, "ext_SD1"))
        self.assertEqual(dep["settings"], {"foveation": "fixed"})
        self.assertNotIn("moved_from", dep)
        self.assertIn(f"app_dir={new}\n", read(os.path.join(new, "launch.sh")))
        self.assertIn("lepton", read(os.path.join(new, "launch.sh")))
        self.assertEqual(self.tiles(), [(f"{new}/launch.sh", 77), ("/opt/other/launch.sh", 78)])
        self.assertEqual(read(os.path.join(self.card("SD1"), "win.app", "launch.sh")),
                         f"app_dir={self.card('SD1')}/win.app\nexec proton\n")

        with patch.object(StorageManager, "_repair") as again:  # nothing left to do
            StorageManager.repair_returned_games()
        again.assert_not_called()
        back = self.remount("SD1", "SD")
        StorageManager.repair_returned_games()
        self.assertEqual(self.tiles()[0], (f"{back}/launch.sh", 77))

    def test_a_record_written_before_the_repair_keeps_the_old_place(self):
        old = self.game(self.card(), device_id="ext_SD")
        self.shortcut(old)
        new = self.remount()
        TuningManager.save_game_tuning(PKG, {"foveation": "off"})
        StorageManager.repair_returned_games()
        self.assertEqual(self.tiles(), [(f"{new}/launch.sh", 77)])

    def test_not_while_the_game_runs(self):
        old = self.game(self.card())
        self.shortcut(old)
        new = self.remount()
        launcher = read(os.path.join(new, "launch.sh"))
        with patch.object(StorageManager, "_is_running", return_value=True):
            self.assertEqual(StorageManager.repair_returned_games(), [PKG])
        self.assertEqual(read(os.path.join(new, "launch.sh")), launcher)
        self.assertEqual(self.tiles(), [(f"{old}/launch.sh", 77)])
        self.assertEqual(StorageManager.repair_returned_games(), [])
        self.assertEqual(self.tiles(), [(f"{new}/launch.sh", 77)])

    def test_a_copied_game_does_not_take_the_shortcut_of_the_original(self):
        folder = self.game(self.internal)
        self.shortcut(folder)
        copy = os.path.join(self.card(), PKG)
        shutil.copytree(folder, copy)
        before = read(os.path.join(copy, "launch.sh"))
        StorageManager.repair_returned_games()
        self.assertEqual(self.tiles(), [(f"{folder}/launch.sh", 77)])
        self.assertEqual(read(os.path.join(copy, "launch.sh")), before)
        self.assertEqual(InstalledManager.get_game(PKG)["anchor"], folder)

    def test_a_record_cannot_claim_another_games_shortcut(self):
        gone = os.path.join(self.internal, "com.other.game")
        self.shortcut(gone)
        self.game(self.card(), anchor=gone, base=gone)
        StorageManager.repair_returned_games()
        self.assertEqual(self.tiles(), [(f"{gone}/launch.sh", 77)])

    def test_the_way_to_frameport_files_on_a_card_that_is_out_is_kept(self):
        files = os.path.join(self.media, "SD", "FramePort", PKG)
        folder = self.game(self.internal, base=files, anchor=None, device_id=None, installed_by="frameport")
        before = read(os.path.join(folder, "deployment.json"))
        self.assertEqual(InstalledManager.get_game(PKG)["base"], files)
        StorageManager.repair_returned_games()
        self.assertEqual(read(os.path.join(folder, "deployment.json")), before)
        res = Uninstaller.uninstall(PKG, keep_saves=True)
        self.assertTrue(res["backup_failed"])
        self.assertIn("connect it first", res["error"])

    def test_an_update_before_that_leaves_one_tile_that_works(self):
        old = self.game(self.card(), device_id="ext_SD", settings={"foveation": "fixed"})
        self.shortcut(old)
        new = self.remount()
        apk = write_apk(os.path.join(self.tmp, "new.apk"), manifest(PKG, version_code=2), libs=["libmain.so"])
        with patch("frameload.installer.lepton_quest.ArtworkManager.ensure_artwork", return_value={}):
            res = LeptonInstaller.install_quest_game(PKG, "Game", apk)
        self.assertEqual((res["anchor"], res["device_id"]), (new, "ext_SD1"))
        self.assertEqual(self.tiles(), [(f"{new}/launch.sh", 77)])
        dep = json.loads(read(os.path.join(new, "deployment.json")))
        self.assertEqual((dep["version_code"], dep["settings"], dep["anchor"]), ("2", {"foveation": "fixed"}, new))
        self.assertIn(f"app_dir={new}\n", read(os.path.join(new, "launch.sh")))
        self.assertEqual(read(self.save_of(self.card("SD1"))), "level 9")

    def test_moving_a_game_that_was_not_put_right_yet(self):
        old = self.game(self.card())
        self.shortcut(old)
        self.remount()
        StorageManager.move_game(PKG, "internal")
        new = os.path.join(self.internal, PKG)
        self.assertEqual(self.tiles(), [(f"{new}/launch.sh", 77)])
        self.assertEqual(read(self.save_of(self.internal)), "level 9")


class TestRecords(SavesCase):
    def listed(self):
        overview = StorageManager.get_storage_overview("ext_SD")
        return sorted(g["package"] for g in InstalledManager.list_installed()), sorted(g["package"] for g in overview["games"])

    def test_a_record_that_does_not_name_its_folder_is_left_out(self):
        self.game(self.card())
        evil = "x');alert(1)//"
        self.game(self.card(), evil)
        self.game(self.card(), "com.second", package=evil)
        self.game(self.card(), "com.third", package=PKG)
        self.game(self.card(), "com.fourth", package=["com.fourth"])
        write(os.path.join(self.card(), "com.fifth", "deployment.json"), "[]")
        self.assertEqual(self.listed(), ([PKG], [PKG]))
        for name in (evil, "com.second", "com.third", "com.fourth", "com.fifth"):
            self.assertIsNone(InstalledManager.get_game(name))

    def test_installs_of_every_origin_stay_in_the_library(self):
        # v1.0: no device_id or versions. A record without a package. FramePort: no anchor, numbers of its own.
        self.game(self.card(), "com.old.game", device_id=None, layout_version=None)
        self.game(self.card(), "com.nameless", package=None)
        self.game(self.card(), "com.fp.game", anchor=None, device_id=None, installed_by="frameport", kind=None)
        self.game(self.card(), "rift.lone_echo", anchor=None, kind="pcvr", installed_by="frameport")
        self.game(self.card(), "win.halflife", base=None, kind="pcvr")
        self.game(self.card(), "linux.tool", base=None, kind="linux_native")
        names = ["com.fp.game", "com.nameless", "com.old.game", "linux.tool", "rift.lone_echo", "win.halflife"]
        self.assertEqual(self.listed(), (names, names))
        for name in names:
            self.assertEqual(InstalledManager.get_game(name)["package"], name)

    def test_texts_are_texts(self):
        self.game(self.card(), title={"a": 1}, engine=["x"], version_name=2.5, xr_runtime=None, headset=7, kind=3.0,
                  appid="*", time="<b>")
        [game] = InstalledManager.list_installed()
        self.assertEqual((game["title"], game["engine"], game["version_name"], game["headset"], game["appid"],
                          game["installed_time"]), (PKG, "Unknown", "2.5", "7", 0, 0))
        [entry] = StorageManager.get_storage_overview("ext_SD")["games"]
        self.assertEqual((entry["title"], entry["appid"]), (PKG, 0))
        self.assertNotIn("title", InstalledManager.get_game(PKG))

    def test_an_install_named_after_its_file_gets_its_packages_name(self):
        name = "Beat Saber v1.29"
        folder = self.game(self.internal, name)
        write_apk(os.path.join(folder, "lepton-app", "game.apk"), manifest_node=manifest(PKG), libs=["libmain.so"])
        write(os.path.join(folder, "lepton-data", "internal", PKG, "save.dat"), "level 9")
        self.shortcut(folder)
        self.assertEqual(InstalledManager.list_installed(), [])
        StorageManager.repair_returned_games()
        new = os.path.join(self.internal, PKG)
        self.assertEqual([g["package"] for g in InstalledManager.list_installed()], [PKG])
        self.assertEqual(self.tiles(), [(f"{new}/launch.sh", 77)])
        self.assertIn(f"app_dir={new}\n", read(os.path.join(new, "launch.sh")))
        self.assertEqual(read(os.path.join(new, "lepton-data", "internal", PKG, "save.dat")), "level 9")


class TestRoutes(SavesCase):
    def setUp(self):
        super().setUp()
        from http.server import ThreadingHTTPServer

        from frameload.server import FrameLoadApiHandler
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FrameLoadApiHandler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def post(self, path, body):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=20)
        try:
            conn.request("POST", path, body=json.dumps(body), headers={"Content-Type": "application/json"})
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read())
        finally:
            conn.close()

    def get(self, path):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=20)
        try:
            conn.request("GET", path)
            return json.loads(conn.getresponse().read())
        finally:
            conn.close()

    def test_a_busy_game_answers_409_with_a_message(self):
        self.game(self.internal)
        with fsutil.game_change(PKG, "moved"):
            for path in ("/api/storage/move", "/api/installed/uninstall", "/api/installed/backup"):
                status, body = self.post(path, {"package": PKG, "target_device_id": "ext_SD"})
                self.assertEqual((path, status), (path, 409))
                self.assertIn("This game is being moved right now", body["error"])
        self.assertTrue(os.path.isfile(self.save_of(self.internal)))
        status, body = self.post("/api/installed/uninstall", {"keep_saves": True})
        self.assertEqual(status, 400)
        self.assertTrue(os.path.isfile(self.save_of(self.internal)))
        status, body = self.post("/api/installed/backup", {"package": PKG})
        self.assertEqual((status, body["complete"]), (200, True))

    def test_the_dashboard_starts_a_move_and_asks_how_far_it_is(self):
        self.game(self.internal)
        real, go = fsutil.move_tree, threading.Event()

        def slow(src, dst, live, hold, report, ready):
            report("copying", 5000)
            go.wait(10)
            return real(src, dst, live, hold, report, ready)
        with patch.object(fsutil, "move_tree", slow), patch.object(storage.MoveJobs, "_jobs", {}):
            status, answer = self.post("/api/storage/move", {"package": PKG, "target_device_id": "ext_SD", "background": True})
            self.assertEqual((status, answer["job"]["packages"]), (200, [PKG]))
            for _ in range(100):
                move = self.get("/api/storage/moves")["moves"][0]
                if move["step"] == "copying":
                    break
                time.sleep(0.05)
            self.assertEqual((move["title"], move["written"], move["running"]), ("Game", 5000, True))
            self.assertTrue(0 < move["percent"] < 95)
            # Updating FrameLoad restarts it, which would end the move.
            self.assertIn("Game is being moved", self.post("/api/updates/app", {})[1]["error"])
            self.assertEqual(self.post("/api/storage/moves/cancel", {"id": "x"})[1], {"success": False})
            self.assertEqual(self.post("/api/storage/batch-move", {"packages": [PKG], "target_device_id": "nowhere", "background": True})[0], 500)
            go.set()
            for _ in range(100):
                move = self.get("/api/storage/moves")["moves"][0]
                if not move["running"]:
                    break
                time.sleep(0.05)
        self.assertEqual((move["result"]["success"], move["percent"], self.names(self.card())), (True, 100, [PKG]))

    def test_the_storage_tab_says_which_drive_it_shows(self):
        folder = self.game(self.internal)
        shutil.copytree(folder, os.path.join(self.card(), PKG))
        status, body = self.post("/api/storage/batch-move", {"packages": [PKG], "target_device_id": "internal",
                                                             "device_id": "ext_SD"})
        self.assertIn("only a copy", body["errors"][0]["error"])
        status, body = self.post("/api/storage/batch-uninstall", {"packages": [PKG], "keep_saves": False,
                                                                  "device_id": "ext_SD"})
        self.assertEqual((status, body["uninstalled_count"]), (200, 1))
        self.assertEqual((self.names(self.card()), self.names(self.internal)), ([], [PKG]))
        with open(os.path.join(os.path.dirname(HERE), "frameload", "web", "static", "js", "app.js"), encoding="utf-8") as f:
            self.assertEqual(f.read().count("device_id: shownDriveId() })"), 2)


if __name__ == "__main__":
    unittest.main()
