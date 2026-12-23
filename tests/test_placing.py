"""Installing over an installed app: which drive it goes to, a game that is running, and an install that fails."""
from __future__ import annotations
import tests  # noqa: F401 - first: a throwaway home folder and no network

import errno
import json
import os
import resource
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from axml_builder import manifest, write_apk  # noqa: E402
from test_downloads import FileServer  # noqa: E402

from frameload import config, server  # noqa: E402
from frameload.catalog import downloader as downloader_module  # noqa: E402
from frameload.catalog.downloader import Downloader, task_folder  # noqa: E402
from frameload.catalog.models import CatalogGame, DownloadTask  # noqa: E402
from frameload.installer import lepton_quest, package_loader, placing, porting  # noqa: E402
from frameload.installer.lepton_quest import LeptonInstaller  # noqa: E402
from frameload.installer.linux_native import LinuxNativeInstaller  # noqa: E402
from frameload.installer.windows_proton import WindowsProtonInstaller  # noqa: E402
from frameload.manager import guard, migrate  # noqa: E402
from frameload.manager.installed import InstalledManager  # noqa: E402
from frameload.manager.launcher import GameLauncher  # noqa: E402
from frameload.manager.storage import StorageManager  # noqa: E402
from frameload.manager.tuning import TuningManager  # noqa: E402
from frameload.manager.uninstaller import Uninstaller  # noqa: E402
from frameload.system import fsutil, power, shortcuts, steam_session  # noqa: E402
from frameload.system.steam_vdf import vdf_decode  # noqa: E402

PKG = "com.studio.game"
VR = ("com.oculus.intent.category.VR",)
INTERNAL, CARD = "internal", "ext_SD"
NAMES = {INTERNAL: "Internal Storage", CARD: "microSD Card (SD)"}


def write(path, data="x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data if isinstance(data, bytes) else data.encode())
    return path


def read(path):
    with open(path, "rb") as f:
        return f.read()


def snapshot(folder):
    """Every file with its content, every folder."""
    found = {}
    for root, dirs, files in os.walk(folder):
        found.update({os.path.relpath(os.path.join(root, d), folder): None for d in dirs})
        found.update({os.path.relpath(os.path.join(root, f), folder): read(os.path.join(root, f)) for f in files})
    found.pop(os.path.join(PKG, ".launch.lock"), None)
    return found


def fills_up_at(number):
    """The drive is full after half of the number-th file an install copies."""
    copy, done = shutil.copy2, []

    def copy2(src, dst, **kwargs):
        done.append(dst)
        if len(done) == number:
            write(dst, read(src)[:len(read(src)) // 2])
            raise OSError(errno.ENOSPC, "No space left on device")
        return copy(src, dst, **kwargs)
    return patch("shutil.copy2", copy2)


class LibraryCase(unittest.TestCase):
    """A library on two drives. Nothing here asks podman, Steam or the network."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.libraries = {d: os.path.join(self.tmp, d, "quest-frame") for d in NAMES}
        for folder in self.libraries.values():
            os.makedirs(folder)
        self.default = INTERNAL
        self.containers = []
        self.free = 1 << 40
        self.patch(InstalledManager, "get_all_anchor_dirs", lambda: [
            {"device_id": d, "device_name": NAMES[d], "path": path, "is_external": d != INTERNAL}
            for d, path in self.libraries.items() if os.path.isdir(path)])
        self.patch(StorageManager, "resolve_anchor", self.resolve)
        self.patch(StorageManager, "get_devices", lambda: [
            {"id": d, "name": NAMES[d], "path": os.path.dirname(path)} for d, path in self.libraries.items()])
        self.patch("frameload.manager.storage.default_device_id", lambda: self.default)
        self.patch(GameLauncher, "running_containers", lambda strict=False: list(self.containers))
        self.patch(InstalledManager, "_get_running_lepton_containers", lambda: [])
        self.patch(config, "DATA_DIR", os.path.join(self.tmp, "data"))
        self.patch("frameload.manager.backup.BACKUP_DIR", os.path.join(self.tmp, "backups"))
        self.patch("frameload.manager.backup.AUTO_INDEX", os.path.join(self.tmp, "backups", "automatic.json"))
        self.patch(fsutil, "podman", lambda: None)
        self.patch(steam_session, "STATE_FILE", os.path.join(self.tmp, "steam_shortcuts.json"))
        self.patch(placing, "WAIT", 0.3)
        usage = shutil.disk_usage(self.tmp)
        self.patch(placing.shutil, "disk_usage", lambda path: usage._replace(free=self.free))
        for module in ("lepton_quest", "windows_proton", "linux_native"):
            self.patch(f"frameload.installer.{module}.register_game_in_steam", lambda **kwargs: {"success": True})
            self.patch(f"frameload.installer.{module}.ArtworkManager.ensure_artwork", lambda *a, **k: {})

    def patch(self, target, name, value=None):
        p = patch(target, name) if value is None else patch.object(target, name, value)
        p.start()
        self.addCleanup(p.stop)

    def resolve(self, device_id=None):
        if os.path.isabs(device_id or ""):
            return os.path.join(device_id, "quest-frame")
        path = self.libraries[device_id or INTERNAL]
        if not os.path.isdir(path):
            raise FileNotFoundError(f"Storage drive '{device_id}' is not connected.")
        return path

    def apk(self, version=1, package=PKG, **kwargs):
        return write_apk(os.path.join(self.tmp, f"{package}-{version}.apk"),
                         manifest(package, version_code=version, categories=VR, **kwargs))

    def obb(self, version, **more):
        folder = os.path.join(self.tmp, f"release-{version}", PKG)
        write(os.path.join(folder, f"main.{version}.{PKG}.obb"), f"obb{version}" * 100)
        for name, data in more.items():
            write(os.path.join(folder, name.replace("__", os.sep)), data)
        return folder

    def install(self, version=1, obb=None, title="Game", **kwargs):
        return LeptonInstaller.install_quest_game(PKG, title, self.apk(version), obb_path=obb, **kwargs)

    def folder(self, *parts, drive=INTERNAL, package=PKG):
        return os.path.join(self.libraries[drive], package, *parts)

    def dep(self, **kwargs):
        return json.loads(read(self.folder("deployment.json", **kwargs)))

    def start_game(self, base=None):
        """What launch.sh does: another process holds the launch lock."""
        lock = os.path.join(base or self.folder(), ".launch.lock")
        ready = os.path.join(self.tmp, "started")
        game = subprocess.Popen([sys.executable, "-c", "import fcntl,sys,time\nf=open(sys.argv[1],'a')\n"
                                 "fcntl.flock(f,fcntl.LOCK_EX)\nopen(sys.argv[2],'w').close()\ntime.sleep(60)", lock, ready])
        self.addCleanup(self.end, game)
        self.until(lambda: os.path.exists(ready))
        os.remove(ready)
        return game

    def end(self, process):
        if process.poll() is None:
            process.kill()
        process.wait()

    def until(self, condition, seconds=10):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if condition():
                return
            time.sleep(0.01)
        self.fail("it did not happen in time")


class TestFailedInstall(LibraryCase):
    """The installed version works until every new file is there."""

    def setUp(self):
        super().setUp()
        self.install(1, self.obb(1))
        write(self.folder("lepton-data", "internal", PKG, "save.dat"), "level 9")
        self.before = snapshot(self.libraries[INTERNAL])

    def assert_unchanged(self):
        self.assertEqual(snapshot(self.libraries[INTERNAL]), self.before)

    def test_a_drive_without_room_is_found_before_anything_changes(self):
        self.free = 10 * 1024 * 1024
        with self.assertRaisesRegex(OSError, r"Not enough free space on Internal Storage\. Installing Game needs 32\.\d\d MB, "
                                             r"and 10\.00 MB are free\. Free 22\.\d\d MB more"):
            self.install(2, self.obb(2))
        self.assert_unchanged()
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "backups")))  # a failed try costs no older backup

    def test_a_full_drive_does_not_replace_the_reason(self):
        write(self.folder(".launch.lock"), "")  # as launch.sh leaves it
        self.free = 0
        soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
        apk = self.apk(2)
        resource.setrlimit(resource.RLIMIT_FSIZE, (0, hard))  # every write to a file fails, as on a full drive
        self.addCleanup(resource.setrlimit, resource.RLIMIT_FSIZE, (soft, hard))
        with self.assertRaisesRegex(OSError, "Not enough free space on Internal Storage.* Nothing was changed"):
            LeptonInstaller.install_quest_game(PKG, "Game", apk)

    def test_a_copy_that_fails_leaves_the_game_as_it_was(self):
        with fills_up_at(3), self.assertRaisesRegex(OSError, "filled up .* Nothing was changed"):
            self.install(2, self.obb(2, extra__data="new"))  # both OBB files are copied, and half of the APK
        os.rmdir(self.folder("lepton-app", "obb", "extra"))  # an empty folder may stay
        self.assert_unchanged()

    def test_a_first_install_that_fails_leaves_nothing(self):
        with patch("shutil.copy2", side_effect=OSError(errno.EIO, "I/O error")), self.assertRaises(OSError):
            LeptonInstaller.install_quest_game("com.new.game", "New", self.apk(1, "com.new.game"))
        self.assertEqual(os.listdir(self.libraries[INTERNAL]), [PKG])
        # Data of an install that was damaged earlier is somebody's: that folder stays.
        save = write(self.folder("lepton-data", "save", package="com.new.game"), "mine")
        with patch("shutil.copy2", side_effect=OSError(errno.EIO, "I/O error")), self.assertRaises(OSError):
            LeptonInstaller.install_quest_game("com.new.game", "New", self.apk(1, "com.new.game"))
        self.assertEqual(read(save), b"mine")

    def test_a_file_where_the_installed_version_has_a_folder(self):
        self.install(2, self.obb(2, files__a="a"))
        self.before = snapshot(self.libraries[INTERNAL])
        with self.assertRaises(IsADirectoryError):
            self.install(3, self.obb(3, files="now a file"))
        self.assert_unchanged()

    def test_a_port_and_an_update_without_obb_keep_the_obb_files(self):
        self.install(2)
        self.assertEqual(os.listdir(self.folder("lepton-app", "obb")), [f"main.1.{PKG}.obb"])
        self.assertEqual(self.dep()["version_code"], "2")
        self.assertEqual(read(self.folder("lepton-app", "game.apk")), read(self.apk(2)))
        self.assertEqual(read(self.folder("lepton-data", "internal", PKG, "save.dat")), b"level 9")

    def test_the_obb_files_of_the_version_before_go_with_an_update(self):
        def present():
            return sorted(os.listdir(self.folder("lepton-app", "obb")))
        own = ["Audio_en.obb", "main.1.com.other.obb", "songs", f"patch.1.{PKG}.obb"]  # not an old main.*: they stay
        for name in own:
            write(self.folder("lepton-app", "obb", name, *(["mine"] if name == "songs" else [])))
        with fills_up_at(2), self.assertRaises(OSError):  # the APK does not fit any more
            self.install(2, self.obb(2))
        self.assertEqual(present(), sorted([*own, f"main.1.{PKG}.obb"]))
        self.install(2, self.obb(2))
        self.assertEqual(present(), sorted([*own, f"main.2.{PKG}.obb"]))
        self.install(3)  # the APK alone, or a port
        self.assertEqual(present(), sorted([*own, f"main.2.{PKG}.obb"]))
        self.install(1, self.obb(1))  # an older version again: the newer one's file is not an older one's
        self.assertEqual(present(), sorted([*own, f"main.1.{PKG}.obb", f"main.2.{PKG}.obb"]))
        self.install(4, self.obb(4, **{f"patch.4.{PKG}.obb": "p"}))
        self.assertEqual(present(), sorted([*own[:3], f"main.4.{PKG}.obb", f"patch.4.{PKG}.obb"]))

    def test_an_app_s_name_becomes_one_plain_line(self):
        self.assertEqual(self.install(2, title="Neon\0 Drift\n\x1b[31m\ud800")["title"], "Neon Drift [31m")
        self.assertEqual(len(self.install(2, title="x" * 5000)["title"]), 200)
        self.assertEqual(self.install(2, title="\0\n")["title"], PKG)
        exe = write(os.path.join(self.tmp, "tool.exe"), "MZ")
        self.assertEqual(WindowsProtonInstaller.install_windows_app(exe, title="A\0B")["title"], "A B")
        script = write(os.path.join(self.tmp, "runner.sh"), "#!/bin/sh\n")
        self.assertEqual(LinuxNativeInstaller.install_linux_app(script, title="A\0B")["title"], "A B")

    def test_what_a_crash_left_is_removed_and_never_counted(self):
        for name in ("game.apk", f"obb/main.2.{PKG}.obb", "obb/files/deep/a.bin"):
            write(self.folder("lepton-app", *f"{name}.incoming".split("/")), "half")
        res = self.install(2, self.obb(2))
        self.assertEqual(res["obb_files"], 1)
        found = [p for p in snapshot(self.folder("lepton-app")) if p.endswith(".incoming")]
        self.assertEqual(found, [])
        self.assertEqual(sorted(n for n in os.listdir(self.folder("lepton-app", "obb")) if n != "files"),
                         [f"main.2.{PKG}.obb"])

    def test_a_game_can_be_installed_again_from_its_own_folder(self):
        LeptonInstaller.install_quest_game(PKG, "Game", self.folder("lepton-app", "game.apk"),
                                           obb_path=self.folder("lepton-app", "obb"))
        after = snapshot(self.libraries[INTERNAL])
        for name in ("lepton-app/game.apk", f"lepton-app/obb/main.1.{PKG}.obb"):
            self.assertEqual(after[os.path.join(PKG, name)], self.before[os.path.join(PKG, name)])

    def test_a_damaged_record_does_not_cost_the_backup_or_the_saves(self):
        write(self.folder("deployment.json"), '{"package": "com.st')
        self.install(2)
        self.assertEqual(self.dep()["version_code"], "2")
        self.assertEqual(len([n for n in os.listdir(os.path.join(self.tmp, "backups")) if n.startswith(PKG)]), 1)
        self.assertEqual(read(self.folder("lepton-data", "internal", PKG, "save.dat")), b"level 9")

    def test_the_record_is_replaced_in_one_step(self):
        with patch.object(fsutil.os, "fsync", side_effect=OSError(errno.ENOSPC, "No space left on device")), \
                self.assertRaises(OSError):
            self.install(2)
        self.assertEqual(self.dep()["version_code"], "1")  # still a whole file

    def test_windows_and_linux_apps_too(self):
        source = os.path.join(self.tmp, "Tool")
        os.makedirs(os.path.join(source, "Saves"))  # a program may need its empty folders
        for version, fails in (("one", False), ("two", True), ("three", False)):
            write(os.path.join(source, "tool.exe"), version)
            write(os.path.join(source, "data", "level.pak"), version)
            if fails:
                with fills_up_at(2), self.assertRaises(OSError):
                    WindowsProtonInstaller.install_windows_app(source)
            else:
                WindowsProtonInstaller.install_windows_app(source)
            wanted = b"one" if fails else version.encode()
            app = self.folder("app", package="win.tool")
            self.assertEqual(snapshot(app), {"Saves": None, "data": None, "tool.exe": wanted, "data/level.pak": wanted})
        script = write(os.path.join(self.tmp, "runner.sh"), "#!/bin/sh\n")
        LinuxNativeInstaller.install_linux_app(script)
        self.assertTrue(os.access(self.folder("bin", "runner.sh", package="linux.runner"), os.X_OK))
        self.free = 0
        with self.assertRaisesRegex(OSError, "Not enough free space"):
            LinuxNativeInstaller.install_linux_app(script)


@unittest.skipUnless(sys.platform.startswith("linux"), "launch locks are Linux")
class TestRunningGame(LibraryCase):
    def setUp(self):
        super().setUp()
        self.install(1, self.obb(1))

    def test_the_files_of_a_running_game_stay(self):
        before = snapshot(self.libraries[INTERNAL])
        game = self.start_game()
        with self.assertRaisesRegex(placing.GameRunning, "Game is running. Close it, then try again. Nothing was changed"):
            self.install(2, self.obb(2), title="Another Title")
        self.assertEqual(snapshot(self.libraries[INTERNAL]), before)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "backups")))  # files in use make no backup
        self.assertTrue(placing.is_running(PKG))
        self.end(game)
        self.assertFalse(placing.is_running(PKG))
        self.install(2, self.obb(2))
        self.assertEqual(self.dep()["version_code"], "2")

    def test_a_game_whose_launcher_has_no_lock_is_found_by_its_container(self):
        self.containers = [f"lepton-steamlaunch-{self.dep()['appid']}"]
        self.assertTrue(placing.is_running(PKG))
        with self.assertRaises(placing.GameRunning):
            self.install(2)
        self.containers = ["lepton-steamlaunch-12345"]
        self.install(2)

    def test_a_silent_podman_does_not_make_a_running_game_a_closed_one(self):
        self.install()

        def silent(strict=False):
            if strict:
                raise OSError("podman does not answer")
            return []
        self.patch(GameLauncher, "running_containers", silent)
        self.assertFalse(placing.is_running(PKG))  # FrameLoad's launcher holds a lock while it runs: that tells
        write(self.folder("launch.sh"), "#!/bin/bash\nlepton start\n")  # FramePort's holds none, the game's process does
        game = subprocess.Popen(["bash", "-c", f"exec -a {PKG}:unity sleep 60"])
        self.addCleanup(game.wait)
        self.addCleanup(game.kill)
        time.sleep(0.2)
        self.assertTrue(placing.is_running(PKG))
        with self.assertRaises(placing.GameRunning):
            self.install(2)
        game.kill()
        game.wait()
        self.install(2)  # a podman that is broken for good must not keep every game of FramePort's as it is
        StorageManager.move_game(PKG, CARD)
        self.assertEqual(self.dep(drive=CARD)["version_code"], "2")

    def test_a_running_windows_or_linux_app_stays(self):
        script = write(os.path.join(self.tmp, "runner.sh"), "#!/bin/sh\n")
        exe = write(os.path.join(self.tmp, "tool.exe"), "MZ")
        for install, source, package, variable, sub in (
                (LinuxNativeInstaller.install_linux_app, script, "linux.runner", "XDG_DATA_HOME", "data"),
                (WindowsProtonInstaller.install_windows_app, exe, "win.tool", "STEAM_COMPAT_DATA_PATH", "pfx")):
            install(source)
            anchor = self.folder(package=package)
            with open(os.path.join(anchor, "launch.sh"), encoding="utf-8") as f:
                self.assertIn(f'export {variable}="$app_dir/{sub}"', f.read())
            app = subprocess.Popen(["sleep", "60"], env={variable: f"{anchor}/{sub}", "PATH": os.environ["PATH"]})
            self.addCleanup(self.end, app)
            self.until(lambda: placing.is_running(package))
            with self.assertRaises(placing.GameRunning):
                install(source)
            self.end(app)
            install(source)

    def test_play_during_an_update_says_so(self):
        started = []
        with patch.object(GameLauncher, "_launch", side_effect=lambda pkg: started.append(pkg) or {"success": True}), \
                patch.object(porting, "needs_port", return_value=False), \
                patch("frameload.manager.launcher.START_WAIT", 0):
            answers = []
            with placing.target(PKG, "Game"):
                t = threading.Thread(target=lambda: answers.append(GameLauncher.play(PKG)))
                t.start()
                t.join(10)
            self.assertEqual((answers[0]["success"], started), (False, []))
            self.assertIn("being updated right now", answers[0]["error"])
            GameLauncher.play(PKG)
        self.assertEqual(started, [PKG])

    def test_a_release_s_install_txt_is_carried_out_before_the_game_can_start(self):
        app = CatalogGame(name="Game", release_name="Game", package_name=PKG, version_code="2", last_updated="", size_bytes=1)
        release = os.path.join(self.tmp, "release")
        write(os.path.join(release, "install.txt"), "adb push data /sdcard/data\n")
        task = DownloadTask(id="x", game=app, target_apk=self.apk(2), extracted_path=release)
        seen = []

        def run(folder, package, base, password=None):
            lock = os.stat(os.path.join(base, ".launch.lock")).st_ino
            seen.append((folder, package, base, lock in guard.held_flock_inodes()))
            return {"failed": []}
        with patch.object(server.release_script, "run", run), patch.object(porting, "auto_port", return_value={}):
            server.on_download_complete(task)
        self.assertEqual(seen, [(release, PKG, self.folder(), True)])
        self.assertEqual((task.status, task.status_detail), ("completed", "Installed & Ready to Play"))

    def test_nothing_is_installed_over_a_game_that_is_being_moved(self):
        moving, done = threading.Event(), threading.Event()

        def move():
            with fsutil.game_change(PKG, "moved"):
                moving.set()
                done.wait(10)
        t = threading.Thread(target=move, daemon=True)
        self.addCleanup(done.set)
        t.start()
        moving.wait(10)
        with self.assertRaisesRegex(fsutil.GameBusy, "being moved right now"):
            self.install(2)
        done.set()
        t.join()

    def test_the_freeze_guard_does_not_take_an_install_for_a_session(self):
        games = [{"package": PKG, "base": self.folder()}]
        with placing.target(PKG, "Game"):
            self.assertEqual(guard.running_games(games), [])
            with patch.object(guard.os, "getpid", return_value=0):  # `frameload install` in a terminal
                self.assertEqual(guard.running_games(games), [])
        self.start_game()
        with fsutil.game_change(PKG, "backed up"):  # a backup made while it runs
            self.assertEqual(guard.running_games(games), games)

    @unittest.skipUnless(shutil.which("bash") and shutil.which("flock") and shutil.which("setsid"), "needs bash and flock")
    def test_steam_cannot_start_it_during_an_update_and_the_reason_is_kept(self):
        stubs = os.path.join(self.tmp, "stubs")
        lepton = write(os.path.join(stubs, "lepton"), "#!/bin/bash\necho started >> \"$0.log\"\n")
        write(os.path.join(stubs, "podman"), "#!/bin/sh\nexit 0\n")
        for name in os.listdir(stubs):
            os.chmod(os.path.join(stubs, name), 0o755)
        with patch.object(lepton_quest, "lepton_status", return_value={"path": lepton}):
            script = LeptonInstaller.write_launcher(self.folder(), self.folder(), PKG, "Game", 99)

        def launch():
            env = dict(os.environ, HOME=self.tmp, FRAMELOAD_DETACHED="1", PATH=stubs + os.pathsep + os.environ["PATH"])
            return subprocess.run(["bash", script], env=env, timeout=30, capture_output=True).returncode

        error = self.folder(".launch_error")
        with placing.target(PKG, "Game"):
            self.assertEqual(launch(), 1)
            self.assertIn("FrameLoad was updating this game", read(error).decode())
            self.assertFalse(os.path.exists(lepton + ".log"))
        self.assertEqual(launch(), 0)
        self.assertEqual(read(lepton + ".log"), b"started\n")
        self.assertFalse(os.path.exists(error))
        write(self.folder(".launch.lock"), "left by a crash")
        self.start_game()
        write(self.folder(".launch.lock"), "")  # launch.sh keeps its own lock empty
        self.assertEqual(launch(), 0)  # a second press while it runs is ignored, as before
        self.assertFalse(os.path.exists(error))

    def test_a_port_does_not_replace_a_version_installed_meanwhile(self):
        def convert(meanwhile):
            def port_apk(source, package, log):
                folder = tempfile.mkdtemp(dir=self.tmp)
                ported = shutil.copy(source, os.path.join(folder, "ported.apk"))
                meanwhile()
                return ported
            return patch.object(porting, "port_apk", port_apk)

        with convert(lambda: self.install(2)), self.assertRaisesRegex(fsutil.GameBusy, "updated or moved while"):
            porting.port_and_record(PKG, lambda line: None)
        self.assertEqual(self.dep()["version_code"], "2")
        self.assertFalse(self.dep().get("port_failed"))
        with convert(lambda: shutil.rmtree(self.folder())), self.assertRaisesRegex(porting.PortingError, "uninstalled while"):
            porting.port_and_record(PKG, lambda line: None)
        self.assertFalse(os.path.exists(self.folder()))

    def test_a_setting_saved_while_the_record_is_replaced_stays(self):
        saver = threading.Thread(target=lambda: TuningManager.save_game_tuning(PKG, {"scale": 1.2}))

        def identity(apk):  # the last step before the record is read and written
            saver.start()
            saver.join(5)
            return ""
        with patch("frameload.installer.lepton_quest.headset_identity", identity):
            self.install(2)
        self.assertEqual((self.dep()["version_code"], self.dep()["settings"].get("scale")), ("2", 1.2))

    def test_a_setting_saved_during_a_migration_stays(self):
        from frameload.installer import apk_analysis
        from frameload.manager import migrate
        inspect = apk_analysis.inspect_apk

        def slow(path):
            TuningManager.save_game_tuning(PKG, {"scale": 1.3})
            return inspect(path)
        record = self.dep()
        record["layout_version"] = 1
        write(self.folder("deployment.json"), json.dumps(record))
        game = {"package": PKG, "base": self.folder(), "anchor": self.folder(), "kind": "quest", "title": "Game"}
        with patch.object(apk_analysis, "inspect_apk", slow):
            migrate.migrate_game(game, {PKG: self.folder()})
        self.assertEqual((self.dep()["layout_version"], self.dep()["settings"].get("scale")), (migrate.LAYOUT_VERSION, 1.3))

    def test_a_port_of_a_running_game_is_refused_and_not_remembered_as_failed(self):
        self.start_game()
        with patch.object(porting, "port_apk") as port, self.assertRaises(placing.GameRunning):
            porting.port_and_record(PKG, lambda line: None)
        port.assert_not_called()
        self.assertFalse(self.dep().get("port_failed"))
        # Started while it was converted: the same for the ports FrameLoad makes by itself.
        with patch.object(porting, "quest2_games", return_value=[{"package": PKG, "title": "Game"}]), \
                patch.object(InstalledManager, "list_installed", return_value=[]):
            self.assertEqual(porting.port_as_quest3(lambda line: None, "1.4.0"), [])
        self.assertNotIn("identity_ported_with", self.dep())


@unittest.skipUnless(sys.platform.startswith("linux"), "launch locks are Linux")
class TestWaitingInstall(LibraryCase):
    """A download that finishes while its game runs."""

    def setUp(self):
        super().setUp()
        self.cache, self.data = os.path.join(self.tmp, "cache"), os.path.join(self.tmp, "data")
        os.makedirs(self.cache)
        for name, value in (("CACHE_DIR", self.cache), ("DATA_DIR", self.data), ("GAME_CHECK", 0.05)):
            self.patch(downloader_module, name, value)
        env = patch.dict(os.environ, {"no_proxy": "*"})
        env.start()
        self.addCleanup(env.stop)
        self.patch(porting, "auto_port", lambda *a, **k: {})
        self.install(1, self.obb(1))
        self.game = self.start_game()
        self.downloader = Downloader()
        self.downloader.set_complete_hook(server.on_download_complete)
        self.addCleanup(self.downloader._stop_event.set)

    def app(self, package=PKG, version=2, source="link", **kwargs):
        files = FileServer(read(self.apk(version, package)), **kwargs)
        self.addCleanup(files.close)
        return CatalogGame(name=package, release_name=files.url, package_name=package if source != "link" else "link.download",
                           version_code=str(version), last_updated="", size_bytes=0, download_url=files.url, source=source), files

    def test_it_waits_lets_others_pass_and_installs_when_the_game_is_closed(self):
        app, files = self.app()
        task = self.downloader.add_to_queue(app)
        self.until(lambda: task.status == "waiting_for_game")
        self.assertEqual(task.status_detail, "Installs when you close Game")
        self.assertIn("Installs when you close Game", json.dumps(self.downloader.get_all_tasks()))
        self.assertEqual(power.busy_reason(self.downloader), "")  # it may take all evening
        self.assertFalse(self.downloader.pause_task(task.id) or self.downloader.resume_task(task.id))
        self.assertIs(self.downloader.add_to_queue(app), task)

        other, _ = self.app("com.other.app")
        second = self.downloader.add_to_queue(other)
        self.until(lambda: second.status == "completed")
        slow, slow_files = self.app("com.slow.app")
        slow_files.gate.clear()
        third = self.downloader.add_to_queue(slow)
        slow_files.half_sent.wait(10)
        self.assertEqual((task.status, self.dep()["version_code"]), ("waiting_for_game", "1"))

        self.end(self.game)  # and another download still takes a while
        self.until(lambda: task.status == "completed")
        self.assertEqual(third.status, "downloading")
        self.assertEqual(self.dep()["version_code"], "2")
        self.assertEqual(len(files.requests), 1)
        self.until(lambda: not os.path.exists(os.path.join(self.cache, task.id)))
        self.until(lambda: self.downloader._installer is None)
        slow_files.gate.set()
        self.until(lambda: third.status == "completed")

    def test_cleaning_up_keeps_its_files_and_canceling_ends_it(self):
        task = self.downloader.add_to_queue(self.app()[0])
        self.until(lambda: task.status == "waiting_for_game")
        release = write(os.path.join(task_folder(os.path.join(self.data, "releases"), task.id), "big.obb"))
        with patch.object(Downloader, "get", return_value=self.downloader), \
                patch("frameload.manager.storage.CACHE_DIR", self.cache):
            StorageManager.clean_cache(True, False)
        self.assertTrue(os.path.isfile(task.target_apk))
        self.assertTrue(self.downloader.cancel_task(task.id))
        self.assertFalse(os.path.exists(release))
        self.end(self.game)
        self.until(lambda: self.downloader._installer is None)
        self.assertEqual((task.status, self.dep()["version_code"]), ("canceled", "1"))

    def test_uninstalling_the_app_ends_its_waiting_update(self):
        task = self.downloader.add_to_queue(self.app()[0])
        self.until(lambda: task.status == "waiting_for_game")
        self.assertEqual(self.downloader.cancel_updates("com.other"), 0)
        self.assertEqual(self.downloader.cancel_updates(PKG), 1)
        self.end(self.game)
        self.until(lambda: self.downloader._installer is None)
        self.assertEqual((task.status, self.dep()["version_code"]), ("canceled", "1"))

    def test_an_install_that_fails_afterwards_says_why(self):
        task = self.downloader.add_to_queue(self.app()[0])
        self.until(lambda: task.status == "waiting_for_game")
        self.free = 0
        self.end(self.game)
        self.until(lambda: task.status == "error")
        self.assertIn("Not enough free space", task.error_message)

    def test_a_move_is_waited_for_too(self):
        self.end(self.game)
        moving, moved = threading.Event(), threading.Event()
        self.addCleanup(moved.set)

        def move():
            with fsutil.game_change(PKG, "moved"):
                moving.set()
                moved.wait(10)
        threading.Thread(target=move, daemon=True).start()
        moving.wait(10)
        task = self.downloader.add_to_queue(self.app()[0])
        self.until(lambda: task.status == "waiting_for_game")
        self.assertIn("move", task.status_detail)
        moved.set()
        self.until(lambda: task.status == "completed")

    def hold(self, action="moved"):
        """Another change to the game that takes its time. Returns what ends it."""
        on, off = threading.Event(), threading.Event()
        self.addCleanup(off.set)

        def change():
            with fsutil.game_change(PKG, action):
                on.set()
                off.wait(20)
        thread = threading.Thread(target=change, daemon=True)
        thread.start()
        on.wait(10)
        return lambda: (off.set(), thread.join(10))

    def uninstall(self):
        """As `frameload uninstall` in a terminal does it: nobody tells the server's downloader."""
        with patch("frameload.manager.uninstaller.unregister_game_from_steam", return_value=True), patch("subprocess.run"):
            self.assertTrue(Uninstaller.uninstall(PKG)["success"])

    def assert_it_stays_away(self, task):
        self.until(lambda: self.downloader._active is None and self.downloader._installer is None)
        self.assertEqual(task.status, "canceled")
        self.assertIn("not in the library any more", task.status_detail)
        self.assertFalse(os.path.exists(self.folder()))

    def test_an_uninstalled_game_does_not_come_back_with_its_waiting_update(self):
        for source in ("link", ""):
            task = self.downloader.add_to_queue(self.app(source=source)[0])
            self.until(lambda: task.status == "waiting_for_game")
            release = write(os.path.join(task_folder(os.path.join(self.data, "releases"), task.id), "big.obb"))
            self.end(self.game)
            self.uninstall()
            self.assert_it_stays_away(task)
            self.assertFalse(os.path.exists(release))
            self.downloader.add_to_queue(task.game)  # the player wants it after all
            self.until(lambda: self.downloader.get_task(task.id).status == "completed")
            self.assertEqual(self.dep()["version_code"], "2")
            self.game = self.start_game()

    def test_nor_with_one_that_was_ready_while_it_was_being_uninstalled(self):
        self.end(self.game)
        finish = self.hold("uninstalled")
        task = self.downloader.add_to_queue(self.app()[0])
        self.until(lambda: task.status == "waiting_for_game")
        self.assertEqual(task.waits_for, PKG)  # the server's cancel_updates finds a link by it
        shutil.rmtree(self.folder())
        finish()
        self.assert_it_stays_away(task)

    def test_nor_with_one_that_was_still_being_downloaded(self):
        self.end(self.game)
        app, files = self.app(source="")
        files.gate.clear()
        task = self.downloader.add_to_queue(app)
        files.half_sent.wait(10)
        self.uninstall()
        files.gate.set()
        self.assert_it_stays_away(task)

    def test_install_pressed_again_after_the_uninstall_installs_it(self):
        self.end(self.game)
        app, files = self.app(source="")
        files.gate.clear()
        task = self.downloader.add_to_queue(app)
        files.half_sent.wait(10)
        self.uninstall()
        self.assertIs(self.downloader.add_to_queue(app), task)
        files.gate.set()
        self.until(lambda: task.status == "completed")
        self.assertEqual(self.dep()["version_code"], "2")

    def test_a_link_added_twice_does_not_bring_an_uninstalled_app_back(self):
        app, _ = self.app()
        task = self.downloader.add_to_queue(app)
        self.until(lambda: task.status == "waiting_for_game")
        self.assertIs(self.downloader.add_to_queue(app), task)
        with self.downloader._one_install:
            self.end(self.game)
            shutil.rmtree(self.folder())
        self.assert_it_stays_away(task)

    def test_a_download_that_waits_for_another_install_says_so(self):
        self.end(self.game)
        with self.downloader._one_install:
            task = self.downloader.add_to_queue(self.app()[0])
            self.until(lambda: task.status == "waiting_for_game")
            self.assertEqual(task.status_detail, "Installs as soon as the other install is done")
        self.until(lambda: task.status == "completed")

    def test_without_automatic_installs_it_is_only_downloaded(self):
        with patch.dict(self.downloader.config["download"], {"auto_install_on_download": False}):
            task = self.downloader.add_to_queue(self.app()[0])
            self.until(lambda: task.status not in ("queued", "downloading"))
        self.assertEqual((task.status, self.dep()["version_code"]), ("ready_to_install", "1"))

    def test_a_retry_after_the_uninstall_installs_it(self):
        self.end(self.game)
        app, files = self.app(source="")
        files.gate.clear()
        task = self.downloader.add_to_queue(app)
        files.half_sent.wait(10)
        self.downloader.pause_task(task.id)
        files.gate.set()
        self.until(lambda: self.downloader._active is None)
        self.uninstall()
        self.assertTrue(self.downloader.resume_task(task.id))
        self.until(lambda: task.status == "completed")
        self.assertEqual(self.dep()["version_code"], "2")

    def test_a_first_install_that_has_to_wait_is_no_update(self):
        self.end(self.game)
        self.uninstall()
        finish = self.hold("updated")  # another install of it, which fails
        for app in (self.app()[0], self.app(source="")[0]):
            task = self.downloader.add_to_queue(app)
            self.until(lambda: task.status == "waiting_for_game")
        finish()
        self.until(lambda: task.status == "completed")

    def test_an_apk_with_another_package_than_the_list_says(self):
        # The list's package is installed, the APK's is not: a first install.
        app, _ = self.app(source="link")
        app.source, app.package_name = "", PKG
        self.end(self.game)
        shutil.rmtree(self.folder())
        other = "com.studio.other"
        LeptonInstaller.install_quest_game(other, "Other", self.apk(1, other))
        app.package_name = other
        task = self.downloader.add_to_queue(app)
        self.until(lambda: task.status == "completed")
        self.assertEqual(self.dep()["version_code"], "2")

    def test_cancel_while_nothing_has_begun_always_works(self):
        # `installing` is shown, and Cancel refused, only once the install holds the game.
        self.end(self.game)
        self.patch(placing, "WAIT", 3.0)
        finish = self.hold()
        task = self.downloader.add_to_queue(self.app()[0])
        seen, end = set(), time.monotonic() + 1.5
        while time.monotonic() < end:
            seen.add(task.status)
            time.sleep(0.005)
        self.assertNotIn("installing", seen)
        started = time.monotonic()
        other = self.downloader.add_to_queue(self.app("com.other.app")[0])
        self.until(lambda: other.status == "completed")
        self.assertLess(time.monotonic() - started, 2.5)  # and it is not held up
        self.assertTrue(self.downloader.cancel_task(task.id))
        finish()
        self.until(lambda: self.downloader._installer is None)
        self.assertEqual((task.status, self.dep()["version_code"]), ("canceled", "1"))

    def test_a_running_game_is_not_waited_for_as_an_install(self):
        self.patch(placing, "WAIT", 3.0)
        seen = []
        real = Downloader._advance
        self.patch(Downloader, "_advance", lambda me, task, status, detail: seen.append(status) or real(me, task, status, detail))
        task = self.downloader.add_to_queue(self.app()[0])
        self.until(lambda: task.status == "waiting_for_game" and "Game" in task.status_detail)
        self.assertNotIn("installing", seen)
        self.assertEqual(task.status_detail, "Installs when you close Game")


class TestDrive(LibraryCase):
    def setUp(self):
        super().setUp()
        self.install(1, device_id=CARD)
        write(self.folder("lepton-data", "internal", PKG, "save.dat", drive=CARD), "level 9")

    def queue(self, device_id=None, package=PKG, source="fdroid"):
        app = CatalogGame(name="Game", release_name="Game", package_name=package, version_code="2", last_updated="",
                          size_bytes=1, download_url="https://example.org/x.apk", source=source)
        with patch.object(Downloader, "_start_worker"):
            downloader = Downloader()
            return downloader.add_to_queue(app, device_id=device_id)

    def finish(self, task, version=2, package=PKG):
        task.target_apk = self.apk(version, package)
        with patch.object(porting, "auto_port", return_value={}):
            server.on_download_complete(task)
        self.assertEqual((task.status, task.error_message), ("completed", ""))

    def test_an_update_goes_to_the_drive_the_app_is_on(self):
        task = self.queue()
        self.assertEqual(task.device_id, CARD)
        self.finish(task)
        self.assertEqual(self.dep(drive=CARD)["version_code"], "2")
        self.assertEqual(self.dep(drive=CARD)["device_id"], CARD)
        self.assertEqual(os.listdir(self.libraries[INTERNAL]), [])
        # A link names no package: where the app is shows only once its APK is here.
        self.finish(self.queue(package="link.download", source="link"), version=3)
        self.assertEqual(self.dep(drive=CARD)["version_code"], "3")
        self.assertEqual(os.listdir(self.libraries[INTERNAL]), [])

    def test_and_not_to_the_default_drive(self):
        LeptonInstaller.install_quest_game("com.in.app", "In", self.apk(1, "com.in.app"), device_id=INTERNAL)
        self.default = CARD
        self.finish(self.queue(package="com.in.app"), package="com.in.app")
        self.assertEqual(self.dep(package="com.in.app")["version_code"], "2")
        self.assertEqual(os.listdir(self.libraries[CARD]), [PKG])
        task = self.queue(package="com.new.app")  # a new one does
        self.assertEqual(task.device_id, CARD)
        self.finish(task, package="com.new.app")
        self.assertTrue(os.path.isfile(self.folder("deployment.json", drive=CARD, package="com.new.app")))
        exe = write(os.path.join(self.tmp, "tool.exe"), "MZ")
        self.assertEqual(WindowsProtonInstaller.install_windows_app(exe, device_id=INTERNAL)["device_id"], INTERNAL)

    def test_an_app_moved_while_it_was_downloaded(self):
        task = self.queue()
        shutil.move(self.folder(drive=CARD), self.folder())
        self.finish(task)
        self.assertEqual(self.dep()["version_code"], "2")
        self.assertEqual(os.listdir(self.libraries[CARD]), [])

    def test_a_second_copy_on_another_drive_is_refused(self):
        with self.assertRaisesRegex(placing.InstalledElsewhere, r"Game is already installed on microSD Card \(SD\)\. .*"
                                                                r"move it in the Storage tab first") as caught:
            self.install(2, device_id=INTERNAL)
        self.assertEqual(caught.exception.device_id, CARD)
        with self.assertRaises(placing.InstalledElsewhere):  # known before the download
            self.queue(device_id=INTERNAL)
        self.assertEqual(os.listdir(self.libraries[INTERNAL]), [])
        self.assertEqual(self.install(2, device_id=CARD)["device_id"], CARD)
        # `frameload install --device` takes a folder too.
        self.assertEqual(self.install(3, device_id=os.path.join(self.tmp, CARD))["device_id"], CARD)
        self.assertEqual(read(self.folder("lepton-data", "internal", PKG, "save.dat", drive=CARD)), b"level 9")

    def test_windows_and_linux_apps_too(self):
        exe = write(os.path.join(self.tmp, "tool.exe"), "MZ")
        script = write(os.path.join(self.tmp, "runner.sh"), "#!/bin/sh\n")
        for install, source in ((WindowsProtonInstaller.install_windows_app, exe),
                                (LinuxNativeInstaller.install_linux_app, script)):
            self.assertEqual(install(source, device_id=CARD)["device_id"], CARD)
            with self.assertRaises(placing.InstalledElsewhere):
                install(source, device_id=INTERNAL)
            self.assertEqual(install(source)["device_id"], CARD)
        self.assertEqual(os.listdir(self.libraries[INTERNAL]), [])

    def test_two_copies_an_older_version_made_are_both_updated_where_they_are(self):
        shutil.copytree(self.folder(drive=CARD), self.folder())
        write(self.folder("deployment.json"), json.dumps({**self.dep(), "anchor": self.folder(), "base": self.folder()}))
        self.assertEqual(self.install(2, device_id=CARD)["anchor"], self.folder(drive=CARD))
        self.assertEqual(self.install(3, device_id=INTERNAL)["anchor"], self.folder())
        self.assertEqual(self.install(4)["anchor"], self.folder())  # the one that Play starts
        write(self.folder(".last_played", drive=CARD), "1700000000\n")  # from its own tile in Steam
        self.assertEqual(self.install(5)["anchor"], self.folder(drive=CARD))

    def test_an_update_never_goes_into_a_copy_or_an_unfinished_move(self):
        shutil.copytree(self.folder(drive=CARD), self.folder(), ignore=shutil.ignore_patterns("lepton-data"))
        before = snapshot(self.libraries[INTERNAL])
        self.assertEqual(placing.drive_for(PKG), CARD)
        self.assertEqual(self.install(2)["anchor"], self.folder(drive=CARD))
        with self.assertRaises(placing.InstalledElsewhere):
            self.install(3, device_id=INTERNAL)
        self.assertEqual(snapshot(self.libraries[INTERNAL]), before)

    def test_each_drive_needs_room_for_what_goes_there(self):
        obb = os.path.join(self.tmp, INTERNAL, "obb-of-game")
        shutil.move(self.folder("lepton-app", "obb", drive=CARD), obb)
        os.symlink(obb, self.folder("lepton-app", "obb", drive=CARD))
        release = self.obb(2)
        write(os.path.join(release, "big.obb"), b"x" * (2 << 20))
        free = {}
        usage = shutil.disk_usage(self.tmp)
        self.patch(placing.shutil, "disk_usage", lambda path: usage._replace(
            free=free[INTERNAL if path.startswith(os.path.realpath(os.path.join(self.tmp, INTERNAL))) else CARD]))
        free.update({INTERNAL: 1 << 20, CARD: 1 << 30})
        with self.assertRaisesRegex(OSError, r"Not enough free space on Internal Storage\. Installing Game needs 2\.\d\d MB, "
                                             r"and 1\.00 MB are free"):
            self.install(2, release)
        free.update({INTERNAL: 3 << 20, CARD: 33 << 20})
        self.install(2, release)
        self.assertTrue(os.path.isfile(os.path.join(obb, "big.obb")))
        free.update({INTERNAL: 1 << 30, CARD: 1 << 20})
        with self.assertRaisesRegex(OSError, r"Not enough free space on microSD Card \(SD\)"):
            self.install(3, release)

    def test_a_game_whose_files_frameport_put_on_a_card(self):
        base = os.path.join(self.tmp, CARD, "FramePort", PKG)
        os.makedirs(os.path.dirname(base))
        shutil.move(self.folder(drive=CARD), base)
        os.makedirs(self.folder())
        os.replace(os.path.join(base, "deployment.json"), self.folder("deployment.json"))
        record = {**self.dep(), "anchor": self.folder(), "base": base}
        write(self.folder("deployment.json"), json.dumps(record))

        self.install(2)
        dep = self.dep()
        self.assertEqual((dep["base"], dep["anchor"], dep["version_code"]), (base, self.folder(), "2"))
        self.assertEqual(read(os.path.join(base, "lepton-app", "game.apk")), read(self.apk(2)))
        self.assertFalse(os.path.exists(self.folder("lepton-app")))
        self.assertEqual(read(os.path.join(base, "lepton-data", "internal", PKG, "save.dat")), b"level 9")
        self.assertIn(base, read(self.folder("launch.sh")).decode())

        os.rename(base, base + "-out")  # the card is not there: no empty game in its place
        with self.assertRaisesRegex(FileNotFoundError, "connect it and try again"):
            self.install(3)
        self.assertEqual(self.dep()["version_code"], "2")


class TestSteamId(LibraryCase):
    """Steam keeps the id a shortcut was made with, whatever the game is called later."""

    def setUp(self):
        super().setUp()
        self.config = os.path.join(self.tmp, "steam", "userdata", "42", "config")
        os.makedirs(self.config)
        self.patch(shortcuts, "STEAM_DIR", os.path.join(self.tmp, "steam"))
        self.patch("frameload.system.steam_session.STATE_FILE", os.path.join(self.tmp, "steam.json"))
        for module in ("lepton_quest", "windows_proton", "linux_native"):
            self.patch(f"frameload.installer.{module}.register_game_in_steam", shortcuts.register_game_in_steam)

    def entry(self):
        [entry] = vdf_decode(read(os.path.join(self.config, "shortcuts.vdf")))["shortcuts"].values()
        return entry

    def test_an_update_with_another_title_keeps_the_id(self):
        exe = write(os.path.join(self.tmp, "tool.exe"), "MZ")
        for package, install in ((PKG, lambda title: self.install(1, title=title)),
                                 ("win.tool", lambda title: WindowsProtonInstaller.install_windows_app(exe, title))):
            first = install("Neon Drift")["appid"]
            again = install("Neon Drift: Director's Cut")
            entry = self.entry()
            self.assertEqual((entry["appid"], entry["appname"]), (first, "Neon Drift: Director's Cut"))
            self.assertEqual((again["appid"], self.dep(package=package)["appid"]), (first, first))
            self.assertIn(f"SteamAppId={first}\n", read(self.folder("launch.sh", package=package)).decode())

            # Steam wrote its older list back: the new shortcut gets the id the game's launcher has.
            os.remove(os.path.join(self.config, "shortcuts.vdf"))
            GameLauncher._restore_shortcut(self.dep(package=package), self.folder(package=package),
                                           self.folder("launch.sh", package=package))
            self.assertEqual(self.entry()["appid"], first)
            os.remove(os.path.join(self.config, "shortcuts.vdf"))

    def test_uninstalling_takes_the_pictures_of_the_shortcut_s_own_id(self):
        self.install(1, title="Neon Drift")
        own = self.entry()["appid"]
        write(self.folder("deployment.json"), json.dumps({**self.dep(), "appid": 3000000001}))  # up to v1.6.1
        for name in (f"{own}p.jpg", f"{own}_hero.png", "3000000001_logo.png", "3000000009p.jpg"):
            write(os.path.join(self.config, "grid", name))
        Uninstaller.uninstall(PKG)
        self.assertEqual(os.listdir(os.path.join(self.config, "grid")), ["3000000009p.jpg"])


class TestWhatStorageShows(LibraryCase):
    """Files that no game in the library stands for: they take room, so Storage lists them too."""

    def setUp(self):
        super().setUp()
        devices = [{"id": d, "name": NAMES[d], "path": os.path.dirname(path), "is_external": d != INTERNAL,
                    "total_bytes": 1 << 40, "free_bytes": 1 << 39, "used_bytes": 1 << 39} for d, path in self.libraries.items()]
        self.patch(StorageManager, "get_devices", lambda: devices)
        self.patch(StorageManager, "library_of", lambda drive: self.libraries[drive])
        self.cache, self.data = os.path.join(self.tmp, "cache"), os.path.join(self.tmp, "data")
        os.makedirs(self.cache)
        for module in ("frameload.manager.storage", "frameload.installer.package_loader"):
            self.patch(module + ".CACHE_DIR", self.cache)
        self.patch("frameload.manager.storage.ANCHOR_DIR", self.libraries[INTERNAL])
        self.patch(downloader_module, "DATA_DIR", self.data)
        self.downloader = Downloader.__new__(Downloader)
        self.downloader.tasks = {}
        self.patch(Downloader, "get", lambda: self.downloader)
        self.patch("frameload.manager.uninstaller.unregister_game_from_steam", lambda *a: True)

    def shown(self, drive=INTERNAL):
        return {g["package"]: (g["title"], g["total_bytes"]) for g in StorageManager.get_storage_overview(drive)["games"]}

    def test_an_install_that_was_cut_off(self):
        for drive in NAMES:
            write(self.folder("lepton-app", "game.apk.incoming", drive=drive, package="com.cut.off"), "x" * 1000)
            self.assertEqual(self.shown(drive), {"com.cut.off": ("com.cut.off (unfinished install)", 1000)})
            self.assertNotIn("com.cut.off", [g["package"] for g in InstalledManager.list_installed()])
        with placing.target("com.cut.off", "Cut Off"):  # it is being installed right now
            seen = []
            thread = threading.Thread(target=lambda: seen.append(self.shown()))
            thread.start()
            thread.join(10)
        self.assertEqual(seen, [{}])
        res = StorageManager.batch_uninstall(["com.cut.off"], device_id=CARD)
        self.assertEqual((res["uninstalled_count"], res["reclaimed_bytes"]), (1, 1000))
        self.assertEqual((self.shown(CARD), len(self.shown())), ({}, 1))

    def test_a_game_without_its_record_says_that_it_may_hold_saves(self):
        self.install(1)
        write(self.folder("lepton-data", "internal", PKG, "save.dat"), "level 9")
        write(self.folder("deployment.json"), "")
        self.assertEqual(self.shown()[PKG][0], f"{PKG} (not in the library, may hold saves)")

    def test_other_folders_are_none_of_its_business(self):
        write(self.folder("holiday.mp4", package="videos"))
        write(self.folder("lepton-app", "x", package=".moving-com.a~12345678"))
        self.assertEqual(self.shown(), {})

    def test_clean_cache_keeps_a_bundle_that_is_being_installed(self):
        left = write(os.path.join(self.cache, "frameload_win_old", "app.exe"), "x" * 500)
        with package_loader.staging_folder() as folder:
            apk = write(os.path.join(folder, "base.apk"), "x" * 100)
            for wipe in (StorageManager.clean_cache, package_loader.clean_stale_staging):
                write(left, "x" * 500)
                wipe()
                self.assertEqual((os.path.exists(apk), os.path.exists(left)), (True, False))
            # `frameload clean` or an install in a terminal is another process.
            held = subprocess.run([sys.executable, "-c", "import sys; from frameload.system.fsutil import is_in_use\n"
                                   "print(is_in_use(sys.argv[1]))", folder], cwd=os.path.dirname(HERE), capture_output=True, text=True)
            self.assertEqual(held.stdout.strip(), "True", held.stderr)
        self.assertEqual(os.listdir(self.cache), [])
        write(os.path.join(self.cache, "frameload_pkg_x", "base.apk"))  # nobody's any more
        self.assertEqual(StorageManager.clean_cache()["cleaned_files"], 1)

    def test_releases_an_older_version_left_in_the_data_folder(self):
        release = os.path.dirname(write(os.path.join(self.data, "Neon Drift v7+1.0 -VRP", "main.obb"), "x" * 1000))
        kept = write(os.path.join(self.data, "sessions", "a v1.json"))
        self.install(1)
        write(self.folder("deployment.json"), json.dumps({**self.dep(), "layout_version": 15}))

        def cache():
            return StorageManager.get_storage_overview()["cache"]["bytes"]
        self.assertEqual((cache(), StorageManager.clean_cache()["reclaimed_bytes"]), (0, 0))  # a game may still need it
        write(self.folder("deployment.json"), json.dumps({**self.dep(), "layout_version": migrate.LAYOUT_VERSION}))
        with patch.dict(config.Config.get()["download"], auto_install_on_download=False):  # what the player asked for
            self.assertEqual((cache(), StorageManager.clean_cache()["reclaimed_bytes"]), (0, 0))
        self.assertEqual((cache(), StorageManager.clean_cache()["reclaimed_bytes"]), (1000, 1000))
        self.assertEqual((os.path.exists(release), os.path.exists(kept)), (False, True))

    def test_a_release_that_was_only_to_be_unpacked_is_kept(self):
        app = CatalogGame(name="G", release_name="G", package_name=PKG, version_code="1", last_updated="", size_bytes=1)
        task = DownloadTask(id=app.id, game=app, status="ready_to_install")
        self.downloader.tasks = {task.id: task}
        apk = write(os.path.join(task_folder(os.path.join(self.data, "releases"), task.folder), "a.apk"))
        StorageManager.clean_cache()
        self.assertTrue(os.path.exists(apk))
        task.status = "completed"
        StorageManager.clean_cache()
        self.assertFalse(os.path.exists(apk))


class TestInstallRoutes(LibraryCase):
    def setUp(self):
        super().setUp()
        self.patch(porting, "auto_port", lambda *a, **k: {})
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.FrameLoadApiHandler)
        threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def post(self, path, **body):
        conn = HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=20)
        try:
            conn.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
            answer = conn.getresponse()
            return answer.status, json.loads(answer.read())
        finally:
            conn.close()

    def test_the_form_learns_the_drive_and_another_one_is_refused(self):
        apk = self.apk(2)
        status, data = self.post("/api/local/inspect", source_path=apk)
        self.assertEqual((status, data["inspection"]["installed_on"]), (200, None))
        self.install(1, device_id=CARD)
        _, data = self.post("/api/local/inspect", source_path=apk)
        self.assertEqual(data["inspection"]["installed_on"], {"device_id": CARD, "device_name": NAMES[CARD]})

        status, data = self.post("/api/local/install", source_path=apk, device_id=INTERNAL)
        self.assertEqual((status, data["code"], data["device_id"]), (409, "installed_elsewhere", CARD))
        self.assertIn("already installed on microSD Card (SD)", data["error"])
        self.assertEqual(os.listdir(self.libraries[INTERNAL]), [])
        status, data = self.post("/api/local/install", source_path=apk, device_id=CARD)
        self.assertEqual((status, data["success"], data["device_id"]), (200, True, CARD))
        status, data = self.post("/api/local/install", source_path=apk, device_id=INTERNAL, second_copy=True)
        self.assertEqual((status, data["device_id"], data["anchor"]), (200, INTERNAL, self.folder()))

    @unittest.skipUnless(sys.platform.startswith("linux"), "launch locks are Linux")
    def test_install_file_answers_when_the_game_runs(self):
        self.install(1)
        self.start_game()
        status, data = self.post("/api/local/install", source_path=self.apk(2), device_id=INTERNAL)
        self.assertEqual((status, data["code"]), (409, "game_busy"))
        self.assertIn("Game is running. Close it", data["error"])

    def test_the_page_uses_what_the_server_says(self):
        with open(os.path.join(os.path.dirname(HERE), "frameload", "web", "static", "js", "app.js"), encoding="utf-8") as f:
            script = f.read()
        self.assertIn('data.code === "installed_elsewhere"', script)
        self.assertIn("insp.installed_on", script)
        self.assertIn('case "waiting_for_game":', script)


if __name__ == "__main__":
    unittest.main()
