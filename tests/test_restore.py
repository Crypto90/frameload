"""Save backups: restoring gives exactly the state of the backup or changes nothing, what FrameLoad keeps by itself and
for how long, and the dashboard's list."""
from __future__ import annotations
import tests  # noqa: F401 - first: a throwaway home folder and no network

import http.client
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_saves import PKG, SavesCase, read, write  # noqa: E402

from frameload.installer import placing  # noqa: E402
from frameload.manager import backup, guard, restore_tree  # noqa: E402
from frameload.manager.backup import SaveBackupManager  # noqa: E402
from frameload.manager.tuning import TuningManager  # noqa: E402
from frameload.system import fsutil, power  # noqa: E402


class RestoreCase(SavesCase):
    def setUp(self):
        super().setUp()
        self.folder = self.game(self.internal, save="")
        self.data = os.path.join(self.folder, "lepton-data")
        clock = [time.time()]  # every backup gets a second of its own
        p = patch("frameload.manager.backup.time.time", side_effect=lambda: clock.__setitem__(0, clock[0] + 1) or clock[0])
        p.start()
        self.addCleanup(p.stop)

    def put(self, files):
        for name, text in files.items():
            write(os.path.join(self.data, name), text)

    def state(self, data_dir=""):
        """Every file and link of the game's data."""
        found = {}
        for root, dirs, files in os.walk(data_dir or self.data):
            for name in files + [d for d in dirs if os.path.islink(os.path.join(root, d))]:
                path = os.path.join(root, name)
                found[os.path.relpath(path, data_dir or self.data)] = \
                    f"-> {os.readlink(path)}" if os.path.islink(path) else read(path)
        return found

    def archives(self):
        return sorted(n for n in os.listdir(self.backups) if n.endswith(".tar.gz"))

    def both(self):
        """With podman, where restore_tree.py runs on its own, and without."""
        for name in ("podman", "no podman"):
            with self.subTest(name), patch.object(fsutil, "podman", fsutil.podman if name == "podman" else lambda: None):
                yield name


SAVES = f"internal/{PKG}/databases"
SHARED = f"external/Android/data/{PKG}/files"


class TestRestore(RestoreCase):
    def test_exactly_the_state_of_the_backup(self):
        then = {f"{SAVES}/save.db": "level 5", f"{SAVES}/save.db-wal": "wal of level 5", f"{SHARED}/song.dat": "song"}
        others = {f"external/Android/obb/{PKG}/main.obb": "big", "external/MyGame/save.db": "outside 5"}
        for _ in self.both():
            for name in os.listdir(self.data):
                shutil.rmtree(os.path.join(self.data, name))
            self.put({**then, **others})
            name = SaveBackupManager.backup_saves(PKG)["filename"]
            # The game goes on: new files, a new database beside a leftover of SQLite, one file gone.
            now = {f"{SAVES}/save.db": "level 9", f"{SAVES}/save.db-wal": "wal of level 9", f"{SAVES}/save.db-shm": "shm",
                   f"{SAVES}/new.db": "new", f"{SHARED}/deep/er/new.txt": "new", "external/MyGame/save.db": "outside 9",
                   "external/MyGame/save.db-wal": "outside wal 9", "external/MyGame/shot.png": "a screenshot",
                   "external/Download/mine.txt": "mine", f"external/Android/obb/{PKG}/main.obb": "bigger",
                   "internal/com.android.x/settings": "Android's"}
            self.put(now)
            os.remove(os.path.join(self.data, SHARED, "song.dat"))
            before = self.state()
            res = SaveBackupManager.restore_backup(PKG, name)
            self.assertEqual(self.state(), {
                **then, "external/MyGame/save.db": "outside 5",
                # What is not the game's own data only gets back what the backup has.
                "external/MyGame/shot.png": "a screenshot", "external/Download/mine.txt": "mine",
                f"external/Android/obb/{PKG}/main.obb": "bigger", "internal/com.android.x/settings": "Android's"})
            # And back again: the present state was backed up first.
            SaveBackupManager.restore_backup(PKG, res["safety_backup"])
            self.assertEqual(self.state(), before)
            self.assertEqual([n for n in os.listdir(self.data) if n.startswith(".")], [])

    def test_what_a_restored_file_looks_like(self):
        path = os.path.join(self.data, SAVES, "save.db")
        self.put({f"{SAVES}/save.db": "level 5"})
        os.chmod(path, 0o640)
        os.utime(path, (1_600_000_000, 1_600_000_000))
        folder = os.path.dirname(path)
        os.chmod(folder, 0o771)
        if os.geteuid() == 0:
            for name in (path, folder):
                os.chown(name, 12345, 12346)
        os.utime(folder, (1_500_000_000, 1_500_000_000))
        want = [(s.st_mode, s.st_uid, s.st_gid, s.st_mtime) for s in map(os.stat, (path, folder))]
        for _ in self.both():
            name = SaveBackupManager.backup_saves(PKG)["filename"]
            shutil.rmtree(os.path.join(self.data, "internal", PKG))
            self.put({f"{SAVES}/save.db": "level 9"})
            SaveBackupManager.restore_backup(PKG, name)
            self.assertEqual([(s.st_mode, s.st_uid, s.st_gid, s.st_mtime) for s in map(os.stat, (path, folder))], want)

    def test_links_of_a_game_come_back(self):
        links = {f"internal/{PKG}/lib": "/data/app/~~x/lib/arm64", f"internal/{PKG}/files/up": "../databases",
                 f"internal/{PKG}/files/null": "/dev/null", f"{SHARED}/sd": "/storage/emulated/0/Music"}
        for _ in self.both():
            self.put({f"{SAVES}/save.db": "x", f"{SHARED}/a": "a", f"internal/{PKG}/files/f": "f"})
            for name, target in links.items():
                if not os.path.lexists(os.path.join(self.data, name)):
                    os.symlink(target, os.path.join(self.data, name))
            if not os.path.lexists(os.path.join(self.data, SHARED, "b")):
                os.link(os.path.join(self.data, SHARED, "a"), os.path.join(self.data, SHARED, "b"))
            made = SaveBackupManager.backup_saves(PKG)
            self.assertEqual((made["complete"], made["warning"]), (True, ""))
            before = self.state()
            shutil.rmtree(os.path.join(self.data, "internal"))
            SaveBackupManager.restore_backup(PKG, made["filename"])
            self.assertEqual(self.state(), before)

    def test_a_link_that_leads_out_is_named_and_left_out(self):
        self.put({f"{SAVES}/save.db": "level 5"})
        os.symlink("/etc/passwd", os.path.join(self.data, SAVES, "odd"))
        for _ in self.both():
            made = SaveBackupManager.backup_saves(PKG)
            self.assertFalse(made["complete"])  # so uninstalling asks before it deletes the original
            self.assertIn(f"leads out of the game's data: {SAVES}/odd -> /etc/passwd).", made["warning"])
            self.put({f"{SAVES}/save.db": "level 9", f"{SAVES}/new.db": "new"})
            res = SaveBackupManager.restore_backup(PKG, made["filename"])
            self.assertEqual(res["left_out"], [f"{SAVES}/odd -> /etc/passwd"])
            self.assertEqual(self.state(), {f"{SAVES}/save.db": "level 5"})
            os.symlink("/etc/passwd", os.path.join(self.data, SAVES, "odd"))

    def test_a_name_is_taken_as_it_is(self):
        # Games with Windows paths in them make files called "Saves\\slot1.dat" on Android.
        names = {f"{SAVES}/Saves\\slot1.dat": "level 5", f"{SAVES}/dir\\x/slot": "5", f"{SAVES}/a": "5", f"{SAVES}/new\nline": "5",
                 f"{SAVES}/\udcff.bin": "5"}
        for _ in self.both():
            self.put(names)
            os.symlink("/etc/passwd", os.path.join(self.data, SAVES, "a -> b"))  # a link with an arrow in its name
            name = SaveBackupManager.backup_saves(PKG)["filename"]
            self.put({n: "level 9" for n in names})
            self.assertEqual(SaveBackupManager.restore_backup(PKG, name)["left_out"], [f"{SAVES}/a -> b -> /etc/passwd"])
            self.assertEqual(self.state(), names)

    def test_a_backup_of_only_the_shared_files(self):
        """Up to v1.3.1 a backup had no private saves, and says nothing about them."""
        for _ in self.both():
            self.put({f"{SAVES}/save.db": "level 5", f"{SHARED}/song.dat": "song"})
            name = f"{PKG}_save_20260101_000000.tar.gz"
            os.makedirs(self.backups, exist_ok=True)
            with tarfile.open(os.path.join(self.backups, name), "w:gz") as tar:
                tar.add(os.path.join(self.data, "external"), arcname="external")
            self.put({f"{SAVES}/save.db": "level 9", f"{SHARED}/song.dat": "noise", f"{SHARED}/new.dat": "new"})
            res = SaveBackupManager.restore_backup(PKG, name)
            self.assertEqual(self.state(), {f"{SAVES}/save.db": "level 9", f"{SHARED}/song.dat": "song"})
            self.assertIn("did not back up private saves", res["warning"])
        self.assertEqual(SaveBackupManager.restore_backup(PKG, SaveBackupManager.backup_saves(PKG)["filename"])["warning"], "")

    def test_a_backup_with_the_name_of_an_apk_file(self):
        """Such a game got its package's name later; its backups from before are found under that one, too."""
        os.makedirs(self.backups)

        def old(name, *folders):
            with tarfile.open(os.path.join(self.backups, name), "w:gz") as tar:
                for folder in folders:
                    info = tarfile.TarInfo(f"external/Android/data/{folder}/files/save.dat")
                    info.size = 7
                    tar.addfile(info, io.BytesIO(b"level 5"))
        old("My Game v1.2_save_20250101_120000.tar.gz", "My Game v1.2", PKG)
        kept = {"Two v1_save_20250101_120000.tar.gz": ("com.a.b", "com.c.d"), "None v1_save_20250101_120000.tar.gz": ("None v1",),
                "My Game v1.2_save_20250101_120001.tar.gz": (PKG,), f"{PKG}_save_20250101_120001.tar.gz": (PKG,), "mine v1.tar.gz": (PKG,)}
        for name, folders in kept.items():
            old(name, *folders)
        write(os.path.join(self.backups, "Cut v1_save_20250101_120000.tar.gz"))
        SaveBackupManager.name_old_backups()
        name = f"{PKG}_save_20250101_120000.tar.gz"
        self.assertEqual(self.archives(), sorted([name, *kept, "Cut v1_save_20250101_120000.tar.gz"]))
        self.assertIn(name, [b["filename"] for b in SaveBackupManager.list_backups(PKG)])
        SaveBackupManager.restore_backup(PKG, name)
        self.assertEqual(self.state()[f"{SHARED}/save.dat"], "level 5")

    def test_whose_the_files_of_such_a_backup_are(self):
        """They were packed outside of the container namespace, where the owners have other numbers."""
        ids = [[0, 1000, 1], [1, 100000, 65536]]
        path = os.path.join(self.tmp, "old.tar.gz")

        def owners(*members):
            with tarfile.open(path, "w:gz") as tar:
                for name, uid in members:
                    info = tarfile.TarInfo(name)
                    info.uid = info.gid = uid
                    tar.addfile(info)
            with patch.object(restore_tree, "_ids_here", return_value=ids), patch.object(restore_tree.os, "geteuid", return_value=0):
                return [(m.uid, m.gid) for _, m in restore_tree.entries(path)]
        self.assertEqual(owners(("external", 1000), ("external/a", 110122), ("external/b", 1000), ("external/c", 4242)),
                         [(0, 0), (10123, 10123), (0, 0), (4242, 4242)])
        inside = [("internal", 0), ("internal/a", 1000), ("internal/b", 10123)]  # since v1.3.2: as they are
        self.assertEqual(owners(*inside), [(uid, uid) for _, uid in inside])
        self.assertEqual(owners(("external", 0), ("external/a", 1000)), [(0, 0), (1000, 1000)])
        # An owner this headset does not have costs nobody the file.
        with patch.object(restore_tree.os, "geteuid", return_value=0), \
                patch.object(restore_tree.os, "chown", side_effect=OSError(22, "Invalid argument")):
            restore_tree._own(path, 4242, 4242)

    def test_a_second_name_of_a_link_is_a_link(self):
        def entry(name, kind, target):
            info = tarfile.TarInfo(name)
            info.type, info.linkname = kind, target
            return info
        path = os.path.join(self.backups, f"{PKG}_save_20260101_000000.tar.gz")
        os.makedirs(self.backups)
        with tarfile.open(path, "w:gz") as tar:
            tar.addfile(entry(f"internal/{PKG}/files/up", tarfile.SYMTYPE, "../../x"))
            tar.addfile(entry("internal/up", tarfile.LNKTYPE, f"internal/{PKG}/files/up"))
        for _ in self.both():
            self.assertEqual(SaveBackupManager.restore_backup(PKG, os.path.basename(path))["left_out"], ["internal/up -> ../../x"])
            self.assertEqual(self.state(), {f"internal/{PKG}/files/up": "-> ../../x"})

    def test_archives_nobody_made_from_a_game_are_refused(self):
        outside = os.path.join(self.tmp, "outside")
        os.makedirs(outside)

        def link(name, target, kind=tarfile.SYMTYPE):
            info = tarfile.TarInfo(name)
            info.type, info.linkname = kind, target
            return info, None

        def plain(name):
            info = tarfile.TarInfo(name)
            info.size = 1
            return info, io.BytesIO(b"x")
        self.put({f"{SAVES}/save.db": "level 9"})
        before = self.state()
        path = os.path.join(self.backups, f"{PKG}_save_20260101_000000.tar.gz")
        os.makedirs(self.backups)
        for entries in ([link("internal/x", outside), plain("internal/x/evil")], [link("internal/x", "../../../"), plain("internal/x/evil")],
                        [plain("internal/x/evil"), link("internal/x", "/data/x")], [link("internal/x", "/etc/passwd", tarfile.LNKTYPE)],
                        [link("internal/x", "/data/x"), link("internal/y", "internal/x", tarfile.LNKTYPE), plain("internal/y/evil")],
                        [plain("internal/../../evil")], [plain("/etc/evil")], [plain("lepton-app/game.apk")]):
            with tarfile.open(path, "w:gz") as tar:
                for info, data in entries:
                    tar.addfile(info, data)
            for _ in self.both():
                with self.assertRaisesRegex(ValueError, "present saves are as they were"):
                    SaveBackupManager.restore_backup(PKG, os.path.basename(path))
                self.assertEqual((self.state(), os.listdir(outside)), (before, []))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "evil")))

    def test_a_step_that_fails_leaves_everything_as_it_was(self):
        self.put({f"{SAVES}/save.db": "level 5", f"{SHARED}/song.dat": "song"})
        name = SaveBackupManager.backup_saves(PKG)["filename"]
        self.put({f"{SAVES}/save.db": "level 9", f"{SAVES}/save.db-wal": "wal"})
        before = self.state()
        real = os.rename
        with patch.object(fsutil, "podman", return_value=None):
            for number in range(1, 6):  # two folders change places with two renames each, then it counts
                calls = []

                def rename(src, dst):
                    calls.append(src)
                    if len(calls) == number:
                        raise OSError(28, "No space left on device")
                    return real(src, dst)
                with patch("frameload.manager.restore_tree.os.rename", rename), \
                        self.assertRaisesRegex(OSError, "Nothing was restored"):
                    SaveBackupManager.restore_backup(PKG, name)
                self.assertEqual(self.state(), before, number)
            with patch.object(fsutil, "_aside", side_effect=AssertionError), \
                    patch.object(SaveBackupManager, "backup_saves", side_effect=OSError("no room")), \
                    self.assertRaisesRegex(OSError, "could not be backed up first .no room.. Nothing was restored"):
                SaveBackupManager.restore_backup(PKG, name)
        self.assertEqual(self.state(), before)

    def test_a_broken_save_does_not_stop_the_restore(self):
        self.put({f"{SAVES}/save.db": "level 5"})
        name = SaveBackupManager.backup_saves(PKG)["filename"]
        self.put({f"{SAVES}/save.db": "broken", f"{SAVES}/new": "9"})
        os.environ["FAKE_TAR"] = "one"  # a file that cannot be read: a worn card, say
        res = SaveBackupManager.restore_backup(PKG, name)
        kept = next(n for n in os.listdir(self.data) if n not in ("internal", "external"))
        self.assertIn(f"are in {os.path.join(self.data, kept)} now", res["warning"])
        SaveBackupManager.finish_restores()
        state = self.state()
        self.assertEqual({n: t for n, t in state.items() if "save" in t or "level" in t or n.endswith(("save.db", "new"))},
                         {f"{SAVES}/save.db": "level 5", f"{kept}/old/{SAVES}/save.db": "broken", f"{kept}/old/{SAVES}/new": "9"})
        os.environ["FAKE_TAR"] = ""  # it is no part of the saves
        whole = SaveBackupManager.backup_saves(PKG)["path"]
        self.assertFalse([m.name for m in backup.read_archive(whole) if kept in m.name])

    def test_a_restore_that_is_cut_off_is_undone_at_the_next_start(self):
        self.put({f"{SAVES}/save.db": "level 5", f"{SHARED}/song.dat": "song"})
        name = SaveBackupManager.backup_saves(PKG)["filename"]
        shutil.rmtree(os.path.join(self.data, "external"))  # so one folder comes back that is not there now
        self.put({f"{SAVES}/save.db": "level 9", f"{SAVES}/save.db-wal": "wal"})
        before, archive = self.state(), os.path.join(self.backups, name)
        script = """
import os, signal, sys
sys.path.insert(0, sys.argv[1])
from frameload.manager import restore_tree
archive, data, package, work, at = sys.argv[2:7]
restore_tree.main("plan", archive, data, package, work)
restore_tree.main("build", archive, data, work, "whole")
real, calls = os.rename, []
def rename(src, dst):
    if len(calls) == int(at):
        os.kill(os.getpid(), signal.SIGKILL)  # an empty battery
    calls.append(1)
    real(src, dst)
restore_tree.os.rename = rename
restore_tree.main("swap", archive, data, work)
"""
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for at in range(5):
            run = subprocess.run([sys.executable, "-c", script, root, archive, self.data, PKG,
                                  os.path.join(self.data, ".restore~0123abcd"), str(at)])
            finished = at == 4 and run.returncode == 0
            self.assertTrue(run.returncode == -9 or finished, (at, run))
            if at == 2:  # whoever comes first: an uninstall that keeps the saves must not back up half of them
                made = SaveBackupManager.backup_saves(PKG)["path"]
                self.assertIn(f"{SAVES}/save.db", [m.name for m in backup.read_archive(made)])
            else:
                self.assertEqual(SaveBackupManager.finish_restores(), [PKG])
            self.assertEqual(self.state(), {f"{SAVES}/save.db": "level 5", f"{SHARED}/song.dat": "song"} if finished else before, at)
            self.assertEqual([n for n in os.listdir(self.data) if n.startswith(".")], [])
        self.assertTrue(finished)
        self.assertEqual(SaveBackupManager.finish_restores(), [])

    def test_the_game_neither_runs_nor_starts(self):
        self.put({f"{SAVES}/save.db": "level 5"})
        self.assertTrue(TuningManager.apply_tuning_to_game(PKG))  # its real launcher
        name = SaveBackupManager.backup_saves(PKG)["filename"]
        real, starts = SaveBackupManager._restore, []

        def restore(*args):
            starts.append(subprocess.run(["bash", os.path.join(self.folder, "launch.sh")], capture_output=True, text=True))
            starts.append((guard.running_games(guard.installed_games()), power.busy_reason()))
            return real(*args)
        with patch.object(SaveBackupManager, "_restore", restore):
            SaveBackupManager.restore_backup(PKG, name)
        self.assertEqual((starts[0].returncode, starts[1]), (1, ([], "Restoring saves")))
        self.assertIn("restoring this game's saves", starts[0].stderr)

        self.put({f"{SAVES}/save.db": "level 9"})
        lock = os.path.join(self.folder, ".launch.lock")
        with subprocess.Popen(["bash", "-c", f"exec 9>>'{lock}'; flock 9; echo ready; exec sleep 30"], stdout=subprocess.PIPE) as game, \
                patch.object(placing, "WAIT", 0.1):
            game.stdout.readline()
            with patch("frameload.installer.placing.launch_lock.__wrapped__.__defaults__", (placing.UPDATING, 0.1)), \
                    self.assertRaisesRegex(placing.GameRunning, "Game is running. Close it"):
                SaveBackupManager.restore_backup(PKG, name)
            game.kill()
        self.assertEqual(self.state(), {f"{SAVES}/save.db": "level 9"})

    def test_the_settings_of_today_stay(self):
        dep = json.loads(read(os.path.join(self.folder, "deployment.json")))
        write(os.path.join(self.folder, "deployment.json"), json.dumps({**dep, "framebridge": True}))
        conf = os.path.join(self.data, SHARED, "framebridge.conf")  # FrameLoad's, among the game's files
        self.put({f"{SAVES}/save.db": "level 5"})
        TuningManager.save_game_tuning(PKG, {"refresh_rate": 80})
        name = SaveBackupManager.backup_saves(PKG)["filename"]
        TuningManager.save_game_tuning(PKG, {"refresh_rate": 120})
        self.assertIn("refresh_rate=120", read(conf))
        SaveBackupManager.restore_backup(PKG, name)
        self.assertIn("refresh_rate=120", read(conf))

    def test_a_file_that_did_not_change_is_not_copied(self):
        self.put({f"{SHARED}/song.dat": "s" * 100_000, f"{SAVES}/save.db": "level 5"})
        song = os.path.join(self.data, SHARED, "song.dat")
        name = SaveBackupManager.backup_saves(PKG)["filename"]
        for _ in self.both():
            self.put({f"{SAVES}/save.db": "level 9"})
            number = os.stat(song).st_ino
            SaveBackupManager.restore_backup(PKG, name)
            self.assertEqual((os.stat(song).st_ino, os.stat(song).st_nlink), (number, 1))
            stat = os.stat(song)  # the same size and time, and still something else
            with open(song, "r+") as f:
                f.write("t")
            os.utime(song, ns=(stat.st_atime_ns, stat.st_mtime_ns))
            SaveBackupManager.restore_backup(PKG, name)
            self.assertEqual(read(song)[0], "s")

    def test_a_backup_that_lacks_files_takes_none_away(self):
        self.put({f"{SAVES}/save.db": "level 5", f"{SAVES}/locked": "could not be read"})
        with patch.object(SaveBackupManager, "_write_archive", self.without_locked):
            made = SaveBackupManager.backup_saves(PKG)
        self.assertFalse(made["complete"])
        self.assertFalse(SaveBackupManager.list_backups(PKG)[0]["complete"])
        self.put({f"{SAVES}/save.db": "level 9", f"{SAVES}/save.db-wal": "wal"})
        SaveBackupManager.restore_backup(PKG, made["filename"])
        self.assertEqual(self.state(), {f"{SAVES}/save.db": "level 5", f"{SAVES}/locked": "could not be read"})

    @staticmethod
    def without_locked(path, data_dir, folders, leave_out):
        with tarfile.open(path, "w:gz") as tar:
            for folder in folders:
                tar.add(os.path.join(data_dir, folder), folder, filter=lambda m: None if m.name.endswith("locked") else m)
        return "locked: Cannot open: Permission denied"


class TestWhatFrameLoadKeeps(RestoreCase):
    def automatic(self, level):
        self.put({f"{SAVES}/save.db": f"level {level}"})
        return SaveBackupManager.backup_before_change(PKG)["filename"]

    def test_caches_are_left_out_and_stay(self):
        caches = {f"internal/{PKG}/cache/a": "1", f"internal/{PKG}/code_cache/b": "2", f"external/Android/data/{PKG}/cache/c": "3"}
        kept = {f"{SAVES}/cache/d": "a save", "external/cache/e": "e"}
        for _ in self.both():
            self.put({**caches, **kept})
            name = self.automatic(5)
            names = [m.name for m in backup.read_archive(os.path.join(self.backups, name)) if m.isfile()]
            self.assertEqual(sorted(names), sorted([*kept, f"{SAVES}/save.db"]))
            self.put({f"{SAVES}/save.db": "level 9"})
            SaveBackupManager.restore_backup(PKG, name)
            self.assertEqual(self.state(), {**caches, **kept, f"{SAVES}/save.db": "level 5"})
        whole = SaveBackupManager.backup_saves(PKG)["path"]  # asked for by the player: everything
        self.assertIn(f"internal/{PKG}/cache/a", [m.name for m in backup.read_archive(whole)])

    def a_week_later(self):
        for name in self.archives():
            path = os.path.join(self.backups, name)
            os.utime(path, (os.path.getmtime(path) - backup.KEEP_ALL - 9,) * 2)

    def test_trying_out_backups_costs_none(self):
        autos = [self.automatic(level) for level in (1, 2, 3)]
        self.put({f"{SAVES}/save.db": "level 8"})
        manual = SaveBackupManager.backup_saves(PKG)["filename"]
        self.put({f"{SAVES}/save.db": "level 9"})
        for name, level in zip(autos * 2, (1, 2, 3) * 2):
            SaveBackupManager.restore_backup(PKG, name)
            self.assertEqual(self.state()[f"{SAVES}/save.db"], f"level {level}")
        # The state before all of it is there, too: the player only found out now that it was the best one.
        self.assertIn("level 9", [self.level_in(b["filename"]) for b in SaveBackupManager.list_backups(PKG) if b["kind"] == "restore"])
        self.a_week_later()
        SaveBackupManager.restore_backup(PKG, manual)
        kinds = [b["kind"] for b in SaveBackupManager.list_backups(PKG)]
        self.assertEqual({k: kinds.count(k) for k in kinds}, {"restore": 3, "manual": 1, "update": 3})
        self.assertTrue({*autos, manual} <= set(self.archives()))
        # One from before a restore that is restored itself is not pushed out by its own safety backup.
        self.a_week_later()
        oldest = [b["filename"] for b in SaveBackupManager.list_backups(PKG) if b["kind"] == "restore"][-1]
        level = self.level_in(oldest)
        SaveBackupManager.restore_backup(PKG, oldest)
        self.assertEqual(self.state()[f"{SAVES}/save.db"], level)

    def test_installing_again_and_again_costs_none(self):
        good = self.automatic(9)
        made = [self.automatic(0) for _ in range(4)]  # the new version broke the save, and the player tries to repair it
        self.assertEqual(self.archives(), [good, *made])
        self.a_week_later()
        last = self.automatic(1)
        self.assertEqual(self.archives(), [*made[-2:], last])

    def level_in(self, name):
        with tarfile.open(os.path.join(self.backups, name)) as tar:
            return tar.extractfile(f"{SAVES}/save.db").read().decode()

    def test_the_room_they_take_is_limited(self):
        two = "com.studio.two"
        self.game(self.internal, two)
        SaveBackupManager.backup_before_change(two)
        first = [self.automatic(level) for level in (1, 2, 3)]
        manual = SaveBackupManager.backup_saves(PKG)["filename"]
        other = [n for n in self.archives() if n.startswith(two)]
        with patch.object(backup, "AUTO_ROOM", 1):  # the newest of each game and the player's own stay anyway
            last = self.automatic(4)
            self.assertEqual(self.archives(), sorted([*other, manual, last]))
        sizes = os.path.getsize(os.path.join(self.backups, last))
        with patch.object(backup, "AUTO_ROOM", int(sizes * 3.5)):
            more = [self.automatic(level) for level in (5, 6)]
        self.assertEqual(self.archives(), sorted([*other, manual, *more]))
        self.assertFalse(set(first) & set(self.archives()))

    def test_a_game_whose_backups_all_lack_something_keeps_one(self):
        two = "com.studio.two"
        self.game(self.internal, two)
        self.put({f"{SAVES}/save.db": "level 5", f"{SAVES}/locked": "never readable"})
        with patch.object(SaveBackupManager, "_write_archive", TestRestore.without_locked):
            made = [SaveBackupManager.backup_before_change(PKG)["filename"] for _ in range(2)]
        with patch.object(backup, "AUTO_ROOM", 1):
            other = SaveBackupManager.backup_before_change(two)["filename"]
        self.assertEqual(self.archives(), sorted([made[1], other]))

    def test_no_room_for_one_is_said(self):
        self.put({f"{SAVES}/save.db": "x" * 1000})
        def free(size):
            return patch("frameload.manager.backup.shutil.disk_usage", return_value=shutil._ntuple_diskusage(9, 1, size))
        with free(backup.LEAVE_FREE // 2):  # little room, and more than enough for this one
            self.assertTrue(SaveBackupManager.backup_before_change(PKG)["complete"])
        with free(5000):
            self.assertIsNone(SaveBackupManager.backup_before_change(PKG))
            self.assertEqual([(s["title"], s["size_bytes"]) for s in SaveBackupManager.skipped()], [("Game", 1000)])
            self.assertTrue(SaveBackupManager.backup_saves(PKG)["complete"])  # by hand it is the player's decision
        self.automatic(5)
        self.assertEqual(SaveBackupManager.skipped(), [])


class TestTheList(RestoreCase):
    def setUp(self):
        super().setUp()
        from frameload.server import FrameLoadApiHandler
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FrameLoadApiHandler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def ask(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=20)
        conn.request(method, path, body=json.dumps(body) if body else None, headers={"Content-Type": "application/json"})
        answer = conn.getresponse()
        return answer.status, json.loads(answer.read())

    def test_list_restore_and_delete(self):
        self.put({f"{SAVES}/save.db": "level 5"})
        name = SaveBackupManager.backup_saves(PKG)["filename"]
        gone = "com.gone.game_save_20260101_000000.tar.gz"
        shutil.copy(os.path.join(self.backups, name), os.path.join(self.backups, gone))
        write(os.path.join(self.backups, "notes.tar.gz"))
        self.put({f"{SAVES}/save.db": "level 9"})

        status, answer = self.ask("GET", "/api/installed/backups")
        self.assertEqual((status, {b["filename"]: (b["title"], b["installed"], b["kind"]) for b in answer["backups"]}),
                         (200, {name: ("Game", True, "manual"), gone: ("com.gone.game", False, "manual")}))
        self.assertEqual(answer["total_bytes"], sum(b["size_bytes"] for b in answer["backups"]))
        status, answer = self.ask("POST", "/api/installed/restore", {"package": PKG, "filename": name})
        self.assertEqual((status, answer["success"], self.state()), (200, True, {f"{SAVES}/save.db": "level 5"}))
        self.assertIn(answer["safety_backup"], self.archives())
        self.assertEqual(self.ask("POST", "/api/installed/restore", {"package": "com.gone.game", "filename": gone})[0], 500)

        for body, want in (({"package": PKG, "filename": gone}, 400), ({"package": PKG, "filename": "../x"}, 400),
                           ({"filename": gone}, 400), ({"package": "com.gone.game", "filename": gone}, 200),
                           ({"package": PKG, "filename": answer["safety_backup"]}, 200)):
            self.assertEqual(self.ask("POST", "/api/installed/backups/delete", body)[0], want, body)
        self.assertEqual(self.archives(), [name, "notes.tar.gz"])
        self.assertNotIn(answer["safety_backup"], read(os.path.join(self.backups, "automatic.json")))
        with fsutil.game_change(PKG, "restored"):
            self.assertEqual(self.ask("POST", "/api/installed/backups/delete", {"package": PKG, "filename": name})[0], 409)

    def test_the_storage_tab_counts_them(self):
        from frameload.manager.storage import StorageManager
        self.put({f"{SAVES}/save.db": "level 5"})
        size = SaveBackupManager.backup_saves(PKG)["size_bytes"]
        with patch("frameload.manager.storage.BACKUP_DIR", self.backups):
            self.assertEqual(StorageManager.get_storage_overview("internal")["breakdown"]["backups_bytes"], size)
            self.assertEqual(StorageManager.get_storage_overview("ext_SD")["breakdown"]["backups_bytes"], 0)


class TestLinks(unittest.TestCase):
    def test_where_a_link_may_lead(self):
        for target, out in (("/data/data/com.x/files", False), ("/data/user/0/com.x", False), ("/storage/emulated/0", False),
                            ("/sdcard/x", False), ("../y", False), ("y/z", False), ("../../../external/a", False), ("/dev/null", False),
                            ("/etc/passwd", True), ("/home/deck/.ssh", True), ("/data/../etc/passwd", True), ("/", True),
                            ("../../../../x", True), ("../../../lepton-app/x", True), ("/dev/shm/x", True), ("/database/x", True)):
            self.assertEqual(restore_tree.leads_out("internal/com.x/files/link", target), out, target)


if __name__ == "__main__":
    unittest.main()
