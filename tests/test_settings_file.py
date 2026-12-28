"""config.json: saved in one step, never lost to a full drive, a power cut or a wrong hand edit."""
from __future__ import annotations
import tests  # noqa: F401 - first: a throwaway home folder and no network

import errno
import http.client
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from frameload import config as config_module
from frameload.config import DEFAULT_CONFIG, Config, SettingsNotSaved, has_own_mirror, mirror_enabled
from frameload.server import FrameLoadApiHandler, appearance, ignored_frameport_command, keep_awake_while_busy


class SettingsCase(unittest.TestCase):
    """A FrameLoad folder of its own; start() is what a restart of FrameLoad reads from it."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = os.path.join(self.tmp, "config.json")
        for name in ("FRAMELOAD_DIR", "CACHE_DIR", "DATA_DIR", "BACKUP_DIR", "ANCHOR_DIR"):
            self.patch(config_module, name, self.tmp)
        self.patch(config_module, "CONFIG_FILE", self.path)
        self.patch(Config, "_instance", None)
        self.patch(config_module, "print", lambda *args: self.said.append(" ".join(map(str, args))), create=True)
        self.said = []

    def patch(self, target, name, value, **kwargs):
        p = patch.object(target, name, value, **kwargs)
        p.start()
        self.addCleanup(p.stop)

    def start(self):
        Config._instance = None
        return Config.get()

    def write(self, text, name="config.json"):
        with open(os.path.join(self.tmp, name), "w", encoding="utf-8") as f:
            f.write(text if isinstance(text, str) else json.dumps(text))

    def read(self, name="config.json"):
        with open(os.path.join(self.tmp, name), encoding="utf-8") as f:
            return f.read()

    @staticmethod
    def full_drive():
        return patch("frameload.system.fsutil.os.fsync", side_effect=OSError(errno.ENOSPC, "No space left on device"))


class TestSaving(SettingsCase):
    def test_a_full_drive_keeps_the_file_and_the_settings_and_says_so(self):
        cfg = self.start()
        cfg["ui"] = {"skin": "c", "daylight": "dark"}
        before = self.read()
        with self.full_drive():
            with self.assertRaisesRegex(SettingsNotSaved, "The drive is full, so this was not saved"):
                cfg["ui"] = {"skin": "d", "daylight": "light"}
            cfg.raw["mirrors"]["enabled"] = True
            with self.assertRaises(OSError):
                cfg.save()
        self.assertEqual(self.read(), before)
        self.assertEqual(cfg["ui"], {"skin": "c", "daylight": "dark"})  # what the file holds
        self.assertFalse(mirror_enabled())
        self.assertEqual(self.start()["ui"]["skin"], "c")
        self.assertEqual(sorted(os.listdir(self.tmp)), ["config.json", "config.json.bak"])

        cfg = self.start()
        cfg["ui"] = {"skin": "d", "daylight": "light"}  # there is room again
        self.assertEqual(self.start()["ui"]["skin"], "d")

    def test_settings_that_never_did_anything_are_gone(self):
        self.write({"download": {"max_concurrent": 4, "bandwidth_limit_mbps": 5, "chunk_size_kb": 512}})
        cfg = self.start()
        self.assertEqual(cfg["download"], {**DEFAULT_CONFIG["download"], "chunk_size_kb": 512})
        cfg.save()
        self.assertNotIn("bandwidth", self.read())

    def test_other_problems_name_their_reason(self):
        cfg = self.start()
        with patch("frameload.system.fsutil.os.replace", side_effect=PermissionError(errno.EACCES, "Permission denied")):
            with self.assertRaisesRegex(SettingsNotSaved, r"config\.json could not be written \(Permission denied\)"):
                cfg["ui"] = {"skin": "b"}

    def test_the_last_good_copy_takes_over(self):
        self.start()["server"] = {"allowed_hosts": ["frame.home.arpa"]}
        for broken in ("", "{\"server\": {\"allowed", "[1, 2]", "null", "[" * 100000):
            self.write(broken)
            self.assertEqual(self.start()["server"]["allowed_hosts"], ["frame.home.arpa"], broken[:20])
            self.assertIn("using its last good copy", self.said[-1])
            if broken:
                self.assertEqual(self.read("config.json.broken"), broken)  # for whoever edited it by hand
        cfg = self.start()
        cfg["ui"] = {"skin": "e"}  # the next change repairs config.json
        self.assertEqual(json.loads(self.read())["server"]["allowed_hosts"], ["frame.home.arpa"])
        self.assertEqual(self.start()["ui"]["skin"], "e")

    def test_an_update_from_an_older_version_makes_the_copy_at_its_first_start(self):
        old = {"mirrors": {"catalog_url": "", "custom_mirrors": [{"base_uri": "https://m.example", "password": "x"}], "last_updated": 0},
               "game_defaults": {"refresh_rate": 90, "resolution_scale": 1.0, "msaa": 2}, "steam": {"auto_restart_steam": True},
               "guard": {"enabled": True, "stop_frozen": False, "frozen_seconds": 90}, "porting": {"auto": False, "frameport_cli": ""}}
        self.write(old)
        os.chmod(self.path, 0o600)
        cfg = self.start()
        self.assertEqual((mirror_enabled(), has_own_mirror(), cfg["porting"]["auto"]), (True, True, False))
        self.assertEqual(cfg["game_defaults"], old["game_defaults"])
        self.assertEqual(cfg["guard"], {"version": 1, **old["guard"]})
        self.assertEqual(self.said, [])
        self.assertEqual(os.stat(self.path + ".bak").st_mode & 0o777, 0o600)
        self.write("")
        self.assertTrue(self.start()["mirrors"]["custom_mirrors"])

    def test_a_setting_changed_while_the_file_is_read_is_kept(self):
        cfg = self.start()
        cfg["app_sources"] = {"disabled": [], "custom": [], "order": []}
        real, changes = config_module._read_settings, []

        def read(path):  # another request changes the setting while this one has read the old one
            saved = real(path)
            if not changes:
                changes.append(threading.Thread(target=cfg.__setitem__, args=(
                    "app_sources", {"disabled": ["izzyondroid"], "custom": [], "order": []})))
                changes[0].start()
                time.sleep(0.1)
            return saved
        with patch.object(config_module, "_read_settings", read):
            cfg.load()
            changes[0].join()
        self.assertEqual(cfg["app_sources"]["disabled"], ["izzyondroid"])
        self.assertEqual(self.start()["app_sources"]["disabled"], ["izzyondroid"])

    def test_two_changes_to_one_section_at_the_same_time_are_both_kept(self):
        from frameload.manager import compat_reports, quality
        from frameload.manager.tuning import TuningManager

        class Settings(dict):
            def get(self, key, default=None):  # the other change comes right after this one has read the section
                value = super().get(key, default)
                if threading.current_thread() is change:
                    value = dict(value)
                    has_read.set()
                    time.sleep(0.1)
                return value

        for section, call, name in (
                ("game_defaults", lambda: TuningManager.save_global_tuning({"foveation": "off"}), "foveation"),
                ("auto_quality", lambda: quality.set_enabled(False), "enabled"),
                ("compat", compat_reports._install_id, "install_id")):
            cfg = self.start()
            cfg._config = Settings(cfg._config)
            has_read, change = threading.Event(), threading.Thread(target=call)
            with patch("frameload.manager.tuning.InstalledManager.list_installed", return_value=[]):
                change.start()
                has_read.wait(5)
                with Config.lock:
                    cfg.raw.setdefault(section, {})["refresh_rate"] = 90
                    cfg.save()
                change.join()
            saved = self.start()[section]
            self.assertEqual((saved.get("refresh_rate"), name in saved), (90, True), section)

    def test_without_a_good_copy_the_defaults_apply(self):
        self.write("{")
        self.write("", "config.json.bak")
        self.assertEqual(self.start().raw, DEFAULT_CONFIG)
        self.assertEqual(self.read("config.json.broken"), "{")

    def test_deleting_the_file_still_resets_the_settings(self):
        self.start()["ui"] = {"skin": "c"}
        os.remove(self.path)
        self.assertEqual(self.start().raw, DEFAULT_CONFIG)

    def test_wrong_types_give_way_to_the_defaults(self):
        wrong = {section: value for section, value in zip(DEFAULT_CONFIG, (5, "x", None, [], 5, "x", None, [], 5, "x", None, [], 5, "x"))}
        self.write(wrong)
        self.assertEqual(self.start().raw, DEFAULT_CONFIG)
        self.write({"server": {"allowed_hosts": 5}, "mirrors": {"custom_mirrors": {"a": 1}, "enabled": None},
                    "download": {"chunk_size_kb": "1", "auto_install_on_download": 0}, "ui": {"skin": ["a"]}, "guard": {"version": "x"},
                    "app_sources": {"custom": "x", "order": None}, "storage": {"default_device_id": 5}, "mine": 5})
        cfg = self.start()
        self.assertEqual(cfg["server"]["allowed_hosts"], [])
        self.assertEqual((cfg["mirrors"]["custom_mirrors"], mirror_enabled(), has_own_mirror()), ([], False, False))
        self.assertEqual((cfg["download"]["chunk_size_kb"], cfg["download"]["auto_install_on_download"]), (1024, 0))
        self.assertEqual((cfg["storage"]["default_device_id"], cfg["mine"]), ("internal", 5))
        self.assertTrue(any("server.allowed_hosts" in line for line in self.said), self.said)

    def test_what_the_server_reads_at_its_start_survives_any_wrong_value(self):
        from frameload.catalog.app_sources import AppSources
        from frameload.installer import porting
        from frameload.manager import compat_reports, github_reports, quality
        from frameload.manager.guard import FreezeGuard
        from frameload.manager.storage import default_device_id
        from frameload.manager.tuning import TuningManager
        paths = [(section,) for section in DEFAULT_CONFIG]
        paths += [(section, key) for section, keys in DEFAULT_CONFIG.items() for key in keys]
        for path in paths:
            for wrong in (5, "x", [], [5], {"a": 5}, None, True):
                saved = wrong
                for key in reversed(path):
                    saved = {key: saved}
                self.write(saved)
                self.start()
                with self.subTest(saved=saved):
                    for read in (appearance, keep_awake_while_busy, mirror_enabled, FreezeGuard.settings, porting.is_auto,
                                 porting.auto_setup_enabled, porting.find_cli, AppSources._settings, default_device_id,
                                 compat_reports.settings, github_reports.settings, quality.enabled,
                                 TuningManager.get_global_tuning, ignored_frameport_command):
                        read()

    def test_changes_from_many_threads_are_all_kept(self):
        cfg = self.start()
        problems = []

        def change(n):
            try:
                for i in range(15):
                    with Config.lock:
                        cfg.raw.setdefault("mine", {})[f"{n}-{i}"] = i
                        cfg.save()
                    cfg.load()  # an unknown host name reads the file again
                    json.loads(self.read())
            except Exception as e:
                problems.append(repr(e))

        threads = [threading.Thread(target=change, args=(n,)) for n in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(problems, [])
        self.assertEqual(len(cfg.raw["mine"]), 120)
        self.assertEqual(len(self.start().raw["mine"]), 120)
        self.assertEqual(self.read(), self.read("config.json.bak"))

    def test_the_old_porting_command_is_not_used(self):
        from frameload.installer import porting
        self.write({"porting": {"frameport_cli": ["sh", "-c", "true"]}})
        self.start()
        with patch.object(porting, "_venv_cli", return_value="/nonexistent"), patch.object(porting.shutil, "which", return_value=None):
            self.assertIsNone(porting.find_cli())
            self.assertEqual(ignored_frameport_command(), "sh -c true")
            self.write({"porting": {"frameport_command": ["python3", "-m", "frameport"]}})
            self.start()
            self.assertEqual(porting.find_cli(), ["python3", "-m", "frameport"])
            self.assertEqual(ignored_frameport_command(), "")


class TestSettingsRoutes(SettingsCase):
    """Every route that changes a setting says so when it could not be saved."""

    def setUp(self):
        super().setUp()
        self.patch(FrameLoadApiHandler, "client_is_local", lambda handler: True)
        self.patch(__import__("frameload.server", fromlist=["x"]), "_mirror_instance", None)
        self.start()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FrameLoadApiHandler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def post(self, path, body):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=10)
        try:
            conn.request("POST", path, body=json.dumps(body), headers={"Content-Type": "application/json"})
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read())
        finally:
            conn.close()

    ROUTES = {
        "/api/ui/appearance": {"skin": "b", "daylight": "dark"},
        "/api/ui/language": {"language": "de"},
        "/api/ui/starting": {"close_on_vr_start": True},
        "/api/artwork/settings": {"look_online": False},
        "/api/power/settings": {"while_busy": False},
        "/api/compat/settings": {"show": False},
        "/api/guard/settings": {"enabled": False},
        "/api/porting/settings": {"auto": False, "auto_setup": False},
        "/api/reports/github/settings": {"repo": "someone/else"},
        "/api/storage/default": {"device_id": "ext_SD"},
        "/api/system/keyboard": {"auto_trigger": False, "action": "none"},
        "/api/app-sources/enable": {"id": "izzyondroid", "enabled": False},
        "/api/mirrors/enabled": {"enabled": True},  # off works on a full drive too: test_mirror_opt_in.py
        "/api/tuning/global": {"settings": {"scale": 0.9}},
    }

    def test_a_full_drive(self):
        from frameload.manager.storage import StorageManager
        drives = [{"id": "ext_SD", "name": "microSD Card", "supports_lepton": True}]
        with patch.object(StorageManager, "get_devices", return_value=drives), \
                patch("frameload.system.steamos.trigger_steam_keyboard", return_value={"success": True}), \
                patch("frameload.server.refresh_keep_awake"):
            before = json.dumps(Config.get().raw)
            with self.full_drive():
                for path, body in self.ROUTES.items():
                    status, answer = self.post(path, body)
                    self.assertIn(status, (500, 507), path)
                    self.assertIn("The drive is full", answer["error"], path)
                    self.assertNotEqual(answer.get("success"), True, path)
                    self.assertEqual(json.dumps(Config.get().raw), before, path)  # as shown, so it is
            for path, body in self.ROUTES.items():
                status, answer = self.post(path, body)
                self.assertEqual((status, answer.get("success", True)), (200, True), path)
        saved = self.start().raw
        self.assertEqual((saved["ui"]["skin"], saved["power"]["keep_awake_busy"], saved["storage"]["default_device_id"],
                          saved["app_sources"]["disabled"], saved["reports"]["github_repo"]),
                         ("b", False, "ext_SD", ["izzyondroid"], "someone/else"))


if __name__ == "__main__":
    unittest.main()
