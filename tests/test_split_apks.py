"""Apps that come in parts (split APKs): never installed half, put together by FramePort where its tools are ready."""
from __future__ import annotations
import tests  # noqa: F401 - first: a throwaway home folder and no network

import errno
import json
import os
import shutil
import sys
import threading
import time
import unittest
import zipfile
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from axml_builder import manifest, write_apk  # noqa: E402
from test_placing import CARD, INTERNAL, LibraryCase, read, write  # noqa: E402
from test_porting import FAKE_CLI, INFO, VR  # noqa: E402

from frameload.installer import placing, porting  # noqa: E402
from frameload.installer.apk_analysis import inspect_apk  # noqa: E402
from frameload.installer.package_loader import PackageLoader  # noqa: E402
from frameload.manager.installed import InstalledManager  # noqa: E402
from frameload.system.fsutil import GameBusy  # noqa: E402

PKG = "com.studio.parts"


class SplitCase(LibraryCase):
    def setUp(self):
        super().setUp()
        for name in ("FRAMEPORT_HOME", "STAGING_DIR", "OUTPUT_DIR"):
            self.patch(porting, name, os.path.join(self.tmp, name.lower()))
        self.patch(porting, "find_cli", lambda: FAKE_CLI)
        cache = os.path.join(self.tmp, "cache")
        os.makedirs(cache)
        self.patch("frameload.installer.package_loader.CACHE_DIR", cache)
        self.lines = []

    def tools(self):
        porting.setup(self.lines.append)

    def base(self, path, version=7, libs=(), required=False, **kwargs):
        node = manifest(PKG, version_code=version, **kwargs)
        if required:
            node[1]["isSplitRequired"] = True
        os.makedirs(os.path.dirname(path), exist_ok=True)
        return write_apk(path, node, libs=libs)

    def part(self, path, split, version=7, files=()):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with zipfile.ZipFile(path, "w") as apk:
            from axml_builder import build_axml
            apk.writestr("AndroidManifest.xml", build_axml(
                ("manifest", {"package": PKG, "split": split, "versionCode": version}, [("application", {}, [])])))
            for name in files:
                apk.writestr(name, split.encode())
        return path

    def app(self, version=7, folder="parts", **kwargs):
        """A folder as `adb pull` makes it: base, libraries, translations."""
        folder = os.path.join(self.tmp, folder)
        self.base(os.path.join(folder, "base.apk"), version, **kwargs)
        self.part(os.path.join(folder, "split_config.arm64_v8a.apk"), "config.arm64_v8a", version, ["lib/arm64-v8a/libmain.so"])
        self.part(os.path.join(folder, "split_config.x86_64.apk"), "config.x86_64", version, ["lib/x86_64/libmain.so"])
        self.part(os.path.join(folder, "split_config.de.apk"), "config.de", version, ["resources.arsc"])
        return folder

    def bundle(self, name, folder, prefix="", **more):
        path = os.path.join(self.tmp, name)
        with zipfile.ZipFile(path, "w") as archive:
            for file in sorted(os.listdir(folder)):
                archive.write(os.path.join(folder, file), prefix + file)
            for file, data in more.items():
                archive.writestr(file.replace("__", "/"), data)
        return path

    def install(self, path, **kwargs):
        return PackageLoader.install_source(path, log=self.lines.append, **kwargs)


class TestChoice(SplitCase):
    def test_half_an_app_is_never_installed_or_called_ready(self):
        folder = self.app()
        for source in (folder, self.bundle("app.apks", folder), self.bundle("app.zip", folder, "app/")):
            seen = PackageLoader.inspect_source(source)
            self.assertEqual((seen["package_name"], len(seen["parts"])), (PKG, 4), source)
            self.assertEqual(seen["compat"]["level"], "blocked")
            with self.assertRaisesRegex(ValueError, "comes in 4 parts .* porting tools, which are not set up yet: .*Nothing was installed"):
                self.install(source)
        for alone in ("split_config.arm64_v8a.apk", "split_config.de.apk"):
            with self.assertRaisesRegex(ValueError, "one part of an app that comes in several"):
                self.install(os.path.join(folder, alone))
            self.assertEqual(inspect_apk(os.path.join(folder, alone)).compat["level"], "blocked")
        os.remove(os.path.join(folder, "base.apk"))
        with self.assertRaisesRegex(ValueError, "without its main part"):
            self.install(folder)
        self.assertEqual(os.listdir(self.libraries[INTERNAL]), [])
        self.assertEqual(os.listdir(os.path.join(self.tmp, "cache")), [])

    def test_parts_that_are_not_missed(self):
        folder = os.path.join(self.tmp, "whole")
        self.base(os.path.join(folder, "base.apk"), libs=["libmain.so"])
        self.part(os.path.join(folder, "config.de.apk"), "config.de", files=["resources.arsc"])
        self.part(os.path.join(folder, "config.xhdpi.apk"), "config.xhdpi", files=["res/a.png", "resources.arsc"])
        self.part(os.path.join(folder, "config.armeabi_v7a.apk"), "config.armeabi_v7a", files=["lib/armeabi-v7a/libmain.so"])
        seen = PackageLoader.inspect_source(folder)
        self.assertEqual((seen["compat"]["level"], seen["left_out_count"], seen["parts"]), ("ready", 3, []))
        self.assertEqual(read(self.install(folder)["anchor"] + "/lepton-app/game.apk"), read(os.path.join(folder, "base.apk")))
        self.base(os.path.join(folder, "base.apk"), libs=["libmain.so"], required=True)  # unless Android asks for them
        self.assertEqual(len(PackageLoader.inspect_source(folder)["parts"]), 4)

    def test_code_and_content_are_missed(self):
        for number, file in enumerate(("assets/bin/data.unity3d", "classes.dex", "classes2.dex")):
            folder = os.path.join(self.tmp, f"feature{number}")
            self.base(os.path.join(folder, "base.apk"), libs=["libmain.so"])
            self.part(os.path.join(folder, "pack.apk"), "asset_pack", files=[file])
            self.assertEqual(len(PackageLoader.inspect_source(folder)["parts"]), 2, file)

    def test_a_whole_apk_in_the_bundle_is_taken(self):
        folder = self.app()
        for name in ("universal.apk", "standalones__standalone-arm64_v8a_xxhdpi.apk"):
            whole = read(self.base(os.path.join(self.tmp, "u", "u.apk"), libs=["libmain.so"]))
            path = self.bundle("built.apks", folder, "splits/", **{name: whole, "standalones__standalone-x86.apk": whole + b""})
            seen = PackageLoader.inspect_source(path)
            self.assertEqual((seen["primary_entry"], seen["parts"]), (name.replace("__", "/"), []))
            self.assertEqual(read(self.install(path)["anchor"] + "/lepton-app/game.apk"), whole)

    def test_an_app_for_other_processors_is_refused_for_that(self):
        self.tools()
        folder = self.app()
        os.remove(os.path.join(folder, "split_config.arm64_v8a.apk"))
        with self.assertRaisesRegex(ValueError, "Only built for x86_64"):
            self.install(folder)


class TestMerging(SplitCase):
    def setUp(self):
        super().setUp()
        self.tools()

    def nothing_left(self):
        for name in ("staging_dir", "cache"):
            folder = os.path.join(self.tmp, name)
            self.assertEqual(os.listdir(folder) if os.path.isdir(folder) else [], [], name)
        for name in ("bundles", "output"):
            self.assertFalse(os.path.exists(os.path.join(self.tmp, "frameport_home", name, PKG)), name)

    def test_a_2d_app_is_put_together_and_installed(self):
        path = self.bundle("app.xapk", self.app(required=True), manifest__json="[]",
                           **{f"Android__obb__{PKG}__main.7.{PKG}.obb": b"obb"})
        seen = PackageLoader.inspect_source(path)
        self.assertEqual(seen["compat"]["level"], "needs_port")
        self.assertNotIn("Ready", seen["compat"]["label"])
        res = self.install(path, title="App")
        self.assertEqual((res["package"], res["compat"]["level"], res["obb_files"]), (PKG, "ready", 1))
        with zipfile.ZipFile(os.path.join(res["anchor"], "lepton-app", "game.apk")) as apk:
            self.assertIn("lib/arm64-v8a/libmain.so", apk.namelist())
        self.assertFalse(os.path.exists(os.path.join(res["anchor"], "unported.apk")))
        self.nothing_left()
        # A new version, although FramePort knows the app. It keeps to a copy that is still there, as after a power cut.
        state = os.path.join(self.tmp, "frameport_home", "fake-state.json")
        left = os.path.join(self.tmp, "frameport_home", "bundles", PKG, "old", f"{PKG}.apk")
        write(left, read(os.path.join(res["anchor"], "lepton-app", "game.apk")))
        write(state, json.dumps({**json.loads(read(state)), "games": {PKG: left}}))
        write(os.path.join(self.tmp, "staging_dir", f"{PKG}-0123abcd", PKG, "00-base.apk"))
        self.assertEqual(self.install(self.app(8, "new"))["package"], PKG)
        self.assertEqual(InstalledManager.get_game(PKG)["version_code"], "8")
        self.nothing_left()

    def test_a_quest_game_is_ported_and_keeps_its_original(self):
        folder = self.app(categories=(INFO, VR), required=True)
        self.part(os.path.join(folder, "split_config.arm64_v8a.apk"), "config.arm64_v8a", 7,
                  ["lib/arm64-v8a/libOVRPlugin.so", "lib/arm64-v8a/libunity.so"])
        res = self.install(folder)
        self.assertTrue(res["framebridge"])
        original = inspect_apk(os.path.join(res["anchor"], "unported.apk"))
        self.assertEqual((original.framebridge, original.xr_runtime, original.version_code), (False, "meta", "7"))
        self.nothing_left()

    def test_no_room_for_the_original_does_not_make_the_install_fail(self):
        folder = self.app(categories=(INFO, VR), required=True)
        self.part(os.path.join(folder, "split_config.arm64_v8a.apk"), "config.arm64_v8a", 7, ["lib/arm64-v8a/libOVRPlugin.so"])

        def another_drive_that_fills_up(source, target):
            write(target, "the first part")
            raise OSError(errno.ENOSPC, "No space left on device")
        copy = porting._link_or_copy
        self.patch(porting, "_link_or_copy", lambda source, target: (
            another_drive_that_fills_up if "unported.apk" in target else copy)(source, target))
        res = self.install(folder)
        self.assertTrue(res["success"] and res["framebridge"])
        self.assertEqual([name for name in os.listdir(res["anchor"]) if name.startswith("unported")], [])
        self.assertIn("could not be kept", "\n".join(self.lines))
        self.nothing_left()

    def test_what_framePort_cannot_do_changes_nothing(self):
        self.install(self.app())
        before = read(self.folder("lepton-app", "game.apk", package=PKG))
        with patch.dict(os.environ, FAKE_FRAMEPORT_FAIL="1"), self.assertRaisesRegex(porting.PortingError, "could not patch"):
            self.install(self.app(8, "new"))
        with patch.object(porting, "_build", lambda stage, package, log: self.base(os.path.join(self.tmp, "o", "x.apk"), 6)), \
                self.assertRaisesRegex(porting.PortingError, "could not make one APK"):
            self.install(self.app(8, "new"))  # another version than the bundle's
        self.assertEqual(read(self.folder("lepton-app", "game.apk", package=PKG)), before)
        self.nothing_left()

    def test_the_dashboard_starts_it_as_a_job(self):
        done = []

        def start(path, **options):
            return PackageLoader.install_parts_in_background(path, lambda: done.append(path), title="", device_id=None, **options)

        self.assertIsNone(start(self.apk(1)))
        self.assertIsNone(start(write(os.path.join(self.tmp, "broken.zip"), "x")))
        path = self.bundle("app.apks", self.app())
        res = start(path)
        self.assertEqual((res["success"], res["package"], res["porting"]["reason"]), (True, PKG, "merging"))
        job = res["porting"]["job"]
        end = time.monotonic() + 30
        while porting.PortingJobs.get(job["id"])["status"] in ("queued", "running") and time.monotonic() < end:
            time.sleep(0.05)
        job = porting.PortingJobs.get(job["id"])
        self.assertEqual((job["status"], job["error"], job["result"]["package"], done), ("done", "", PKG, [path]))
        json.dumps(job)
        self.assertEqual(job["steps"], porting.JOB_STEPS["port"])

        self.libraries[INTERNAL], self.libraries[CARD] = self.libraries[CARD], self.libraries[INTERNAL]
        with self.assertRaises(placing.InstalledElsewhere):  # before the work, not after it
            PackageLoader.install_parts_in_background(path, lambda: None, title="", device_id=INTERNAL)


class TestUpdateOfAPortedGame(SplitCase):
    def test_the_new_version_is_ported_and_not_the_kept_old_one(self):
        self.tools()
        for version in (1, 2):
            apk = write_apk(os.path.join(self.tmp, f"{version}.apk"),
                            manifest(PKG, version_code=version, categories=("android.intent.category.LAUNCHER", VR)),
                            libs=["libOVRPlugin.so", "libunity.so"])
            self.install(apk)
            for _ in range(2):  # and again, as after an update of FramePort
                porting.port_installed_game(PKG, self.lines.append)
                self.assertEqual(InstalledManager.get_game(PKG)["version_code"], str(version))
                self.assertEqual(read(self.folder("unported.apk", package=PKG)), read(apk))

    def test_an_update_that_ends_while_the_port_gets_ready_stays(self):
        self.tools()
        apks = [write_apk(os.path.join(self.tmp, f"{version}.apk"),
                          manifest(PKG, version_code=version, categories=("android.intent.category.LAUNCHER", VR)),
                          libs=["libOVRPlugin.so", "libunity.so"]) for version in (1, 2)]
        self.install(apks[0])
        put, port_apk, copying = placing.Target.put, porting.port_apk, threading.Event()

        def slow_put(place, files):
            if threading.current_thread() is update:
                copying.set()
                time.sleep(0.2)
            put(place, files)

        def ready_during_the_update(*args):
            result = port_apk(*args)
            update.start()
            copying.wait(5)
            return result
        update = threading.Thread(target=self.install, args=(apks[1],))
        self.patch(placing, "WAIT", 5.0)
        self.patch(placing.Target, "put", slow_put)
        self.patch(porting, "port_apk", ready_during_the_update)
        with self.assertRaisesRegex(GameBusy, "Port it again"):
            porting.port_installed_game(PKG, self.lines.append)
        update.join()
        self.assertEqual(InstalledManager.get_game(PKG)["version_code"], "2")
        self.assertEqual(read(self.folder("lepton-app", "game.apk", package=PKG)), read(apks[1]))
        self.assertFalse(os.path.exists(self.folder("unported.apk", package=PKG)))
        self.assertEqual(os.listdir(os.path.join(self.tmp, "output_dir")), [])


class TestObb(SplitCase):
    def seen(self, folder):
        return PackageLoader.inspect_source(os.path.join(self.tmp, folder))

    def apk_in(self, folder, package="org.x.game"):
        os.makedirs(os.path.join(self.tmp, folder), exist_ok=True)
        write_apk(os.path.join(self.tmp, folder, "a.apk"), manifest(package))

    def test_all_the_data_of_any_package_is_found(self):
        self.apk_in("r")
        for name in ("files/deep/a.bin", "main.1.org.x.game.obb"):
            write(os.path.join(self.tmp, "r", "org.x.game", name))
        self.assertEqual(self.seen("r")["matched_obb"], os.path.join(self.tmp, "r", "org.x.game"))
        self.assertEqual(self.seen("r")["left_out_count"], 0)

    def test_another_app_s_data_is_left_out(self):
        self.apk_in("d")
        other = write(os.path.join(self.tmp, "d", "main.4.com.other.obb"))
        self.assertEqual((self.seen("d")["matched_obb"], [f["path"] for f in self.seen("d")["left_out"]]),
                         (None, ["main.4.com.other.obb"]))
        os.makedirs(os.path.join(self.tmp, "d", "obb"))
        shutil.move(other, os.path.join(self.tmp, "d", "obb"))
        self.assertIsNone(self.seen("d")["matched_obb"])
        own = write(os.path.join(self.tmp, "d", "obb", "main.2.org.x.game.obb"))
        self.assertEqual(self.seen("d")["matched_obb"], own)
        res = self.install(os.path.join(self.tmp, "d"))
        self.assertEqual(os.listdir(os.path.join(res["anchor"], "lepton-app", "obb")), ["main.2.org.x.game.obb"])

    def test_a_file_with_a_name_of_its_own(self):
        self.apk_in("n")
        one = write(os.path.join(self.tmp, "n", "data.obb"))
        self.assertEqual(self.seen("n")["matched_obb"], one)
        self.assertEqual(self.seen("n")["left_out_count"], 0)
        write(os.path.join(self.tmp, "n", "more.obb"))
        self.assertIsNone(self.seen("n")["matched_obb"])
        named = write(os.path.join(self.tmp, "n", "org.x.game.loose.obb"))
        self.assertEqual(self.seen("n")["matched_obb"], named)


if __name__ == "__main__":
    unittest.main()
