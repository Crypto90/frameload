import os
import shutil
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import tests  # noqa: F401 - first: a throwaway home folder and no network

from frameload.installer import release_script  # noqa: E402

PKG = "com.portalVR.source"
# PortalVR v1+1.12 -JF's install.txt, as the release on the headset has it.
PORTAL_SCRIPT = """# PortalVR - Quest standalone

adb shell pm uninstall com.portalVR.source
adb install -g -r "com.portalVR.source.apk"

adb shell mkdir -p /sdcard/source
adb shell mkdir -p /sdcard/source/hl2
adb shell mkdir -p /sdcard/source/platform
adb shell mkdir -p /sdcard/source/portal

adb install -r -g PortalVR.apk
adb shell appops set --uid com.portalVR.source MANAGE_EXTERNAL_STORAGE allow

adb push source/hl2 /sdcard/source/
adb push source/platform /sdcard/source/
adb push source/portal /sdcard/source/"""


class TestReleaseScript(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.release = os.path.join(self.tmp, "PortalVR v1+1.12 -JF")
        self.folder = os.path.join(self.release, "PortalVR v1+1.12 -JF")
        os.makedirs(self.folder)
        self.base = os.path.join(self.tmp, "quest-frame", PKG)
        os.makedirs(os.path.join(self.base, "lepton-data", "external", "Android"))
        os.makedirs(os.path.join(self.base, "lepton-app", "obb"))

    def write(self, rel, text, root=None):
        path = os.path.join(root or self.folder, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def external(self, *parts):
        return os.path.join(self.base, "lepton-data", "external", *parts)

    def test_portalvr_data_lands_in_sdcard_source(self):
        self.write("install.txt", PORTAL_SCRIPT)
        # The game files come packed in _bin (a zip here; the real one is a 7z).
        with zipfile.ZipFile(os.path.join(self.folder, "_bin.zip"), "w") as zf:
            zf.writestr("source/hl2/hl2_misc_dir.vpk", "hl2")
            zf.writestr("source/platform/platform_misc_dir.vpk", "platform")
            zf.writestr("source/portal/portal_pak_dir.vpk", "portal")
        record = release_script.run(self.release, PKG, self.base)
        for rel in (("hl2", "hl2_misc_dir.vpk"), ("platform", "platform_misc_dir.vpk"), ("portal", "portal_pak_dir.vpk")):
            path = self.external("source", *rel)
            self.assertTrue(os.path.isfile(path), path)
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o666)
        self.assertEqual(os.stat(self.external("source")).st_mode & 0o777, 0o777)
        self.assertFalse(os.path.exists(os.path.join(self.folder, "_bin.zip")))
        self.assertEqual(record["failed"], [])
        self.assertEqual(record["permissions"],
                         ["adb shell appops set --uid com.portalVR.source MANAGE_EXTERNAL_STORAGE allow"])
        self.assertIn("adb install -r -g PortalVR.apk", record["skipped"])
        self.assertTrue(os.path.isfile(os.path.join(self.base, release_script.RECORD_NAME)))
        with open(os.path.join(self.base, release_script.SETUP_NAME)) as f:
            self.assertEqual(f.read(), "appops set --uid com.portalVR.source MANAGE_EXTERNAL_STORAGE allow\n")

    def test_only_plain_permission_commands_for_the_game_reach_the_container(self):
        lines = [f"adb shell appops set --uid {PKG} MANAGE_EXTERNAL_STORAGE allow",
                 f"adb shell pm grant {PKG} android.permission.RECORD_AUDIO",
                 "adb shell appops set --uid com.other.app MANAGE_EXTERNAL_STORAGE allow",
                 f"adb shell pm grant {PKG} android.permission.X;reboot",
                 f"adb shell appops set --uid {PKG} MANAGE_EXTERNAL_STORAGE allow; rm -rf /data"]
        self.assertEqual(release_script.container_commands(lines, PKG), [
            ["appops", "set", "--uid", PKG, "MANAGE_EXTERNAL_STORAGE", "allow"],
            ["pm", "grant", PKG, "android.permission.RECORD_AUDIO"]])

    def test_obb_paths_and_escapes(self):
        self.write("install.txt", "\n".join([
            f"adb push {PKG} /sdcard/Android/obb/",
            "adb push data.bin /sdcard/../../../etc/passwd",
            "adb push ../outside.bin /sdcard/x/",
            "adb shell rm -rf /sdcard/",
        ]))
        self.write(os.path.join(PKG, "main.1.obb"), "obb")
        self.write("data.bin", "x")
        self.write("outside.bin", "x", root=self.release)
        record = release_script.run(self.release, PKG, self.base)
        self.assertTrue(os.path.isfile(os.path.join(self.base, "lepton-app", "obb", "main.1.obb")))
        self.assertEqual(len(record["failed"]), 2)
        self.assertEqual(record["skipped"], ["adb shell rm -rf /sdcard/"])
        self.assertTrue(os.path.isdir(self.external("Android")))

    def test_a_folder_pushed_to_the_obb_folder(self):
        """adb makes Android/obb/<package> out of the pushed folder when it is not there yet, else puts it inside."""
        root = f"/sdcard/Android/obb/{PKG}"
        for script, found in (
                ([f"adb push {PKG} {root}"], ["files/a", "main.1.obb"]),
                ([f"adb push {PKG} {root}/"], ["files/a", "main.1.obb"]),
                ([f"adb shell mkdir -p {root}", f"adb push {PKG} {root}"], ["files/a", "main.1.obb"]),
                (["adb push data " + root], ["b"]),
                ([f"adb shell mkdir -p {root}", "adb push data " + root], ["data/b"]),
                ([f"adb shell mkdir -p {root}/x", "adb push data " + root], ["data/b"]),
                ([f"adb push {PKG} /sdcard/Android/obb/", "adb push data " + root], ["data/b", "files/a", "main.1.obb"]),
                (["adb push data /sdcard/source"], [])):
            with self.subTest(script=script):
                obb = os.path.join(self.base, "lepton-app", "obb")
                shutil.rmtree(obb)
                os.makedirs(obb)  # the installer always makes it
                self.write("install.txt", "\n".join(script))
                for name in ("main.1.obb", "files/a"):
                    self.write(os.path.join(PKG, name), "obb")
                self.write("data/b", "b")
                self.assertEqual(release_script.run(self.release, PKG, self.base)["failed"], [])
                self.assertEqual(sorted(os.path.relpath(os.path.join(folder, name), obb)
                                        for folder, _, names in os.walk(obb) for name in names), found)

    def test_device_paths(self):
        self.assertEqual(release_script.device_path("/storage/emulated/0/source/hl2", self.base, PKG),
                         self.external("source", "hl2"))
        self.assertEqual(release_script.device_path(f"/sdcard/Android/obb/{PKG}/a.obb", self.base, PKG),
                         os.path.join(self.base, "lepton-app", "obb", "a.obb"))
        self.assertIsNone(release_script.device_path("/data/local/tmp/x", self.base, PKG))
        self.assertIsNone(release_script.device_path("/sdcard/../x", self.base, PKG))

    def test_a_link_the_game_made_is_not_followed(self):
        outside = os.path.join(self.tmp, "home")
        kept = self.write("kept/a", "mine", outside)
        os.chmod(kept, 0o600)
        os.symlink(outside, self.external("out"))
        self.write("deep/kept", "", self.external())
        os.remove(self.external("deep", "kept"))
        os.symlink(os.path.join(outside, "kept"), self.external("deep", "kept"))
        os.symlink(kept, self.external("deep", "file"))
        self.write("install.txt", "adb push kept /sdcard/out/\nadb shell mkdir /sdcard/out/new\nadb push kept /sdcard/deep\n"
                                  "adb push deep /sdcard\nadb push fine /sdcard/deep/")
        for name in ("kept/a", "deep/kept/a", "fine/b"):
            self.write(name, "new")
        done = release_script.run(self.release, PKG, self.base)
        self.assertEqual((done["done"], len(done["failed"])), (["adb push fine /sdcard/deep/"], 4))
        release_script._open_up(self.external("deep"))
        with open(kept, encoding="utf-8") as f:
            self.assertEqual((f.read(), os.stat(kept).st_mode & 0o777, sorted(os.listdir(outside))), ("mine", 0o600, ["kept"]))

    def test_what_the_player_keeps_on_a_card(self):
        """Lepton gives these folders to the game's container, so only the player can have made links of them."""
        for name in ("lepton-app/obb", "lepton-data/external", "lepton-data", ""):
            with self.subTest(name):
                self.setUp()
                here, card = os.path.join(self.base, name).rstrip("/"), os.path.join(self.tmp, "card")
                shutil.move(here, card)
                os.symlink(card, here)
                self.write(f"{PKG}/a.obb", "obb")
                self.write("data/b", "b")
                self.write("install.txt", f"adb shell mkdir /sdcard/source\nadb push data /sdcard/source/\nadb push {PKG} /sdcard/Android/obb/")
                self.assertEqual(release_script.run(self.release, PKG, self.base)["failed"], [])
                self.assertTrue(os.path.isfile(self.external("source", "data", "b")))
                self.assertTrue(os.path.isfile(os.path.join(self.base, "lepton-app", "obb", "a.obb")))
                self.assertTrue(os.path.islink(here))
    def test_obb_files_the_player_keeps_on_another_drive(self):
        """lepton-app/obb is then a link that the player made: the game cannot change what is in lepton-app."""
        card = os.path.join(self.tmp, "card", "obb")
        os.makedirs(card)
        os.rmdir(os.path.join(self.base, "lepton-app", "obb"))
        os.symlink(card, os.path.join(self.base, "lepton-app", "obb"))
        self.write("extra.bin", "levels")
        self.write(f"{PKG}/main.1.{PKG}.obb", "main")
        self.write("install.txt", f"adb push {PKG} /sdcard/Android/obb/\nadb push extra.bin /sdcard/Android/obb/{PKG}/extra.bin\n")
        record = release_script.run(self.release, PKG, self.base)
        self.assertEqual(record["failed"], [])
        self.assertEqual(sorted(os.listdir(card)), ["extra.bin", f"main.1.{PKG}.obb"])
        os.symlink(self.tmp, os.path.join(card, "out"))  # and a link the game made in there still leads nowhere
        self.write("install.txt", f"adb push extra.bin /sdcard/Android/obb/{PKG}/out/x\n")
        self.write("extra.bin", "levels")
        self.assertEqual(len(release_script.run(self.release, PKG, self.base)["failed"]), 1)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "x")))

    def test_release_without_script(self):
        self.assertIsNone(release_script.run(self.release, PKG, self.base))


if __name__ == "__main__":
    unittest.main()
