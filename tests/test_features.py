"""Unit tests for newly merged features:
- Windows PCVR & Flat EXEs via Proton
- Linux Native ARM64 Binaries & AppImages
- Mod & Custom Content Injector (Beat Saber custom songs & mod packs)
- Flat Android Window Presets
- One-Click Deep Linking (frameload:// protocol handler)
"""
from __future__ import annotations
import tests  # noqa: F401 - first: a throwaway home folder and no network

import json
import os
import shutil
import sys
import tempfile
import urllib.parse
import unittest
import zipfile
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from axml_builder import manifest, write_apk  # noqa: E402

from frameload.installer.linux_native import LinuxNativeInstaller
from frameload.installer.windows_proton import WindowsProtonInstaller
from frameload.manager.mods import ModManager
from frameload.system.protocol import ProtocolHandler
from frameload.installer.package_loader import PackageLoader
from frameload.installer.lepton_quest import LeptonInstaller


class TestNewMergedFeatures(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(self.tmp_dir, ignore_errors=True))

    def test_windows_proton_inspection_and_install(self):
        # 1. Create a mock Windows PCVR game directory
        win_game_dir = os.path.join(self.tmp_dir, "HalfLife_VR")
        os.makedirs(win_game_dir)
        exe_file = os.path.join(win_game_dir, "hlvr.exe")
        with open(exe_file, "wb") as f:
            f.write(b"MZ\x90\x00" + b"\x00" * 100)
        # Add openvr_api.dll to trigger VR detection
        with open(os.path.join(win_game_dir, "openvr_api.dll"), "wb") as f:
            f.write(b"MZ\x90\x00")

        # Inspect
        insp = WindowsProtonInstaller.inspect_windows_source(win_game_dir)
        self.assertEqual(insp["source_type"], "windows_proton")
        self.assertTrue(insp["is_vr"])
        self.assertTrue(insp["primary_exe"].endswith("hlvr.exe"))
        self.assertEqual(insp["title"], "HalfLife VR")

        # Install
        target_anchor = os.path.join(self.tmp_dir, "target_anchor")
        with patch("frameload.system.shortcuts.register_game_in_steam", return_value={"success": True}):
            res = WindowsProtonInstaller.install_windows_app(
                source_path=win_game_dir,
                target_anchor=target_anchor,
                title="HalfLife VR"
            )
            self.assertTrue(res["success"])
            self.assertEqual(res["install_type"], "windows_proton")
            self.assertTrue(os.path.isfile(os.path.join(res["anchor"], "launch.sh")))
            self.assertTrue(os.path.isfile(os.path.join(res["anchor"], "deployment.json")))
            self.assertTrue(os.path.isfile(os.path.join(res["anchor"], "app/hlvr.exe")))

            # Check launch script contains Proton environment configuration
            with open(os.path.join(res["anchor"], "launch.sh"), "r") as f:
                script_content = f.read()
                self.assertIn("STEAM_COMPAT_DATA_PATH", script_content)
                self.assertIn("XR_RUNTIME_JSON", script_content)
                self.assertIn("hlvr.exe", script_content)

    def test_linux_native_inspection_and_install(self):
        # 1. Create a mock Linux AppImage
        appimage_path = os.path.join(self.tmp_dir, "RetroGame-arm64.AppImage")
        with open(appimage_path, "wb") as f:
            f.write(b"\x7fELF" + b"\x00" * 100)

        insp = LinuxNativeInstaller.inspect_linux_source(appimage_path)
        self.assertEqual(insp["source_type"], "linux_native")
        self.assertEqual(insp["format"], "appimage")
        self.assertEqual(insp["title"], "RetroGame arm64")

        # Install
        target_anchor = os.path.join(self.tmp_dir, "linux_anchor")
        with patch("frameload.system.shortcuts.register_game_in_steam", return_value={"success": True}):
            res = LinuxNativeInstaller.install_linux_app(
                source_path=appimage_path,
                target_anchor=target_anchor,
                title="RetroGame"
            )
            self.assertTrue(res["success"])
            self.assertEqual(res["install_type"], "linux_native")
            launch_script = os.path.join(res["anchor"], "launch.sh")
            self.assertTrue(os.path.isfile(launch_script))
            # Verify executable permissions
            self.assertTrue(os.access(launch_script, os.X_OK))

    def test_mod_manager_beat_saber_song_injection(self):
        pkg = "com.beatgames.beatsaber"
        anchor = os.path.join(self.tmp_dir, "beatsaber_anchor")
        os.makedirs(anchor)

        # Mock installed deployment
        dep_data = {
            "package_name": pkg,
            "title": "Beat Saber",
            "anchor": anchor
        }
        with open(os.path.join(anchor, "deployment.json"), "w") as f:
            json.dump(dep_data, f)

        with patch("frameload.manager.installed.InstalledManager.get_game", return_value=dep_data):
            # Create a mock custom song zip
            song_zip = os.path.join(self.tmp_dir, "100bills.zip")
            with zipfile.ZipFile(song_zip, "w") as zf:
                zf.writestr("info.dat", json.dumps({"_songName": "100 Bills"}))
                zf.writestr("song.egg", b"OGG_SOUND_DATA")

            res = ModManager.inject_mod(pkg, song_zip, mod_name="100bills")
            self.assertTrue(res["success"])
            self.assertTrue(res["is_custom_song"])
            self.assertEqual(res["files_injected"], 2)

            # Check list_mods
            mods = ModManager.list_mods(pkg)
            self.assertEqual(len(mods), 1)
            self.assertEqual(mods[0]["name"], "100bills")
            self.assertEqual(mods[0]["type"], "custom_song")

            # Check delete_mod
            deleted = ModManager.delete_mod(pkg, mods[0]["id"])
            self.assertTrue(deleted)
            self.assertEqual(len(ModManager.list_mods(pkg)), 0)

    def test_protocol_handler(self):
        from frameload.system.protocol import PendingLinks
        PendingLinks._items.clear()

        # 1. An install link is only queued for confirmation; nothing is downloaded yet.
        with patch("frameload.catalog.downloader.Downloader.get") as mock_dl_get:
            res = ProtocolHandler.handle_url("frameload://install?url=https://example.com/Beat%20Game.apk&title=Beat%20Game")
            self.assertTrue(res["success"] and res["needs_confirmation"])
            mock_dl_get.assert_not_called()
            pending = PendingLinks.all()
            self.assertEqual([(p["kind"], p["title"], p["host"]) for p in pending], [("download", "Beat Game", "example.com")])

            # Confirming it queues a direct download of exactly that address.
            mock_dl_get.return_value.add_to_queue.return_value.id = "task_1"
            done = ProtocolHandler.confirm(res["pending_id"])
            game = mock_dl_get.return_value.add_to_queue.call_args[0][0]
            self.assertEqual((done["task_id"], game.download_url), ("task_1", "https://example.com/Beat%20Game.apk"))
            with self.assertRaises(KeyError):
                ProtocolHandler.confirm(res["pending_id"])  # a request can be confirmed once

        # Links that are not a plain https .apk are refused outright.
        for bad in ("frameload://install?url=http://example.com/a.apk",
                    "frameload://install?url=https://example.com/a.zip",
                    "frameload://install?url=file:///etc/passwd",
                    "frameload://install"):
            self.assertFalse(ProtocolHandler.handle_url(bad)["success"], bad)

        # 2. frameload://sideload waits for confirmation too.
        dummy_file = os.path.join(self.tmp_dir, "mock_game.xapk")
        with open(dummy_file, "w") as f:
            f.write("mock")
        with patch("frameload.installer.package_loader.PackageLoader.install_source", return_value={"success": True}) as install:
            res = ProtocolHandler.handle_url(f"frameload://sideload?path={dummy_file}&title=MockApp")
            self.assertTrue(res["success"] and res["needs_confirmation"])
            install.assert_not_called()
            self.assertEqual(ProtocolHandler.confirm(res["pending_id"])["action"], "sideload")
            install.assert_called_once()

        # 3. frameload://launch
        with patch("frameload.manager.launcher.GameLauncher.launch", return_value={"success": True}):
            res = ProtocolHandler.handle_url("frameload://launch?pkg=com.beatgames.beatsaber")
            self.assertTrue(res["success"])
            self.assertEqual(res["action"], "launch")

    def test_an_install_link_names_the_host_that_is_contacted(self):
        from frameload.system.protocol import PendingLinks
        PendingLinks._items.clear()

        def ask(address):
            result = ProtocolHandler.handle_url("frameload://install?url=" + urllib.parse.quote(address, safe=""))
            return next((p for p in PendingLinks.all() if p["id"] == result.get("pending_id")), None)

        for address, host in (("https://F-Droid.org/repo/a.apk", "f-droid.org"), ("https://example.com:443/a.apk", "example.com"),
                              ("https://example.com:8443/a.apk", "example.com:8443"), ("https://[2001:db8::1]:8443/a.apk", "[2001:db8::1]:8443"),
                              ("https://f-dro\u0456d.org/a.apk", "xn--f-drod-tvf.org")):  # a Cyrillic letter
            pending = ask(address)
            self.assertEqual(pending["host"], host)
            self.assertTrue(pending["url"].startswith(f"https://{host}/"), pending["url"])
        for address in ("https://f-droid.org@evil.example/a.apk", "https://f-droid.org:x@evil.example/a.apk", "https://@evil.example/a.apk",
                        "https://example.com:port/a.apk", "https://example.com:99999/a.apk", "https://a..b/a.apk", "https:///a.apk",
                        "https://[::1/a.apk", "https://example.com/a%2Eapk"):
            self.assertIsNone(ask(address), address)

    def test_flat_app_gets_lepton_window_marker(self):
        target_anchor = os.path.join(self.tmp_dir, "flat_anchor")
        apk_path = os.path.join(self.tmp_dir, "flat_app.apk")
        write_apk(apk_path, manifest("com.test.flatapp"))

        with patch("frameload.installer.lepton_quest.register_game_in_steam", return_value={"success": True}):
            res = LeptonInstaller.install_quest_game(
                package_name="com.test.flatapp",
                title="Flat App",
                apk_path=apk_path,
                target_anchor=target_anchor,
                force_flat=True,
            )
        self.assertTrue(res["success"])
        self.assertEqual(res["kind"], "flat")
        # The marker file is the one thing that makes Lepton show a 2D window.
        self.assertTrue(os.path.isfile(os.path.join(res["anchor"], "lepton-app", "lepton-show-flatscreen")))
        with open(os.path.join(res["anchor"], "launch.sh"), "r", encoding="utf-8") as f:
            launch_sh = f.read()
        self.assertIn("STEAM_COMPAT_INSTALL_PATH", launch_sh)
        self.assertNotIn("LEPTON_WINDOW_WIDTH", launch_sh)

    def test_download_pause_resume_clear_remove(self):
        from frameload.catalog.downloader import Downloader
        from frameload.catalog.models import CatalogGame, DownloadTask

        no_worker = patch.object(Downloader, "_start_worker")  # it would take the game while this looks at it
        no_worker.start()
        self.addCleanup(no_worker.stop)
        downloader = Downloader()
        game = CatalogGame(
            name="Test Game",
            release_name="Test.Game.v1.0",
            package_name="com.test.game",
            version_code="100",
            last_updated="2026-10-08",
            size_bytes=1048576,
            id="test_game_123"
        )
        task = downloader.add_to_queue(game)
        self.assertEqual(task.id, "test_game_123")

        # Test pause
        paused = downloader.pause_task(task.id)
        self.assertTrue(paused)
        self.assertEqual(task.status, "paused")

        # Test resume
        resumed = downloader.resume_task(task.id)
        self.assertTrue(resumed)
        self.assertEqual(task.status, "queued")

        # Test remove
        removed = downloader.remove_task(task.id)
        self.assertTrue(removed)
        self.assertIsNone(downloader.get_task(task.id))

        # Test clear completed
        task2 = downloader.add_to_queue(game)
        task2.status = "completed"
        cleared = downloader.clear_completed()
        self.assertGreaterEqual(cleared, 1)
        self.assertIsNone(downloader.get_task(task2.id))

    def test_extraction_progress_callback(self):
        from frameload.catalog.extractor import extract_archive

        # Create small test zip
        zip_path = os.path.join(self.tmp_dir, "test_archive.zip")
        extract_out = os.path.join(self.tmp_dir, "extract_out")
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("test1.txt", "hello world")
            zf.writestr("test2.txt", "second file")

        progress_calls = []
        def _cb(pct, msg):
            progress_calls.append((pct, msg))

        success = extract_archive(zip_path, extract_out, progress_callback=_cb)
        self.assertTrue(success)
        self.assertTrue(os.path.isfile(os.path.join(extract_out, "test1.txt")))
        self.assertGreater(len(progress_calls), 0)
        self.assertGreaterEqual(progress_calls[-1][0], 1.0)

    def test_installed_manager_corrupted_deployment_protection(self):
        from frameload.manager.installed import InstalledManager

        # Test parsing when anchor has valid and corrupted files
        game_dir = os.path.join(self.tmp_dir, "com.valid.game")
        os.makedirs(game_dir, exist_ok=True)
        with open(os.path.join(game_dir, "deployment.json"), "w") as f:
            json.dump({
                "package": "com.valid.game",
                "title": "Valid Game",
                "appid": 999999,
                "base": game_dir,
                "kind": "quest",
                "is_vr": True
            }, f)

        corrupt_dir = os.path.join(self.tmp_dir, "corrupt_game")
        os.makedirs(corrupt_dir, exist_ok=True)
        with open(os.path.join(corrupt_dir, "deployment.json"), "w") as f:
            f.write("not valid json at all {[[")

        with patch("frameload.manager.installed.InstalledManager.get_all_anchor_dirs", return_value=[{
            "device_id": "internal",
            "device_name": "Internal Storage",
            "path": self.tmp_dir,
            "is_external": False,
            "mount_path": self.tmp_dir
        }]):
            installed = InstalledManager.list_installed()
            self.assertEqual(len(installed), 1)
            self.assertEqual(installed[0]["package"], "com.valid.game")

    def test_downloader_enqueue_alias(self):
        from frameload.catalog.downloader import Downloader
        from frameload.catalog.models import CatalogGame
        downloader = Downloader.get()
        game = CatalogGame(
            name="Enqueue Test",
            release_name="Enqueue Test",
            package_name="com.test.enqueue",
            version_code="1.0",
            last_updated="2026-10-08",
            size_bytes=1000,
        )
        task = downloader.enqueue(game)
        self.assertEqual(task.id, game.id)
        downloader.cancel_task(task.id)

    def test_steam_keyboard_trigger(self):
        from frameload.system.steamos import trigger_steam_keyboard
        with patch("subprocess.run") as mock_run:
            mock_run.return_value.returncode = 0
            res = trigger_steam_keyboard("show")
            self.assertTrue(res["success"])
            self.assertEqual(res["method"], "steam_uri")
            self.assertEqual(res["action"], "show")

            res_hide = trigger_steam_keyboard("hide")
            self.assertTrue(res_hide["success"])
            self.assertEqual(res_hide["action"], "hide")


if __name__ == "__main__":
    unittest.main()

