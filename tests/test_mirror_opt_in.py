"""The VR game mirror is off until the player turns it on, and nothing contacts a mirror while it is off."""
from __future__ import annotations
import tests  # noqa: F401 - first: a throwaway home folder and no network

import copy
import errno
import http.client
import io
import json
import os
import re
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from frameload import config as config_module
from frameload import server as server_module
from frameload import cli
from frameload.catalog import vrsrc
from frameload.catalog.downloader import Downloader
from frameload.catalog.models import CatalogGame, DownloadTask
from frameload.catalog.vrp_mirror import VrpMirror
from frameload.config import DEFAULT_CONFIG, Config, mirror_enabled
from frameload.installer import artwork
from frameload.system.protocol import ProtocolHandler

GAME = {"name": "Test Game", "release_name": "Test Game v1+1.0", "package_name": "com.test.game", "version_code": "1",
        "last_updated": "2026-10-01", "size_bytes": 1000}
CUSTOM = {"baseUri": "https://mirror.example.net/", "password": "c2VjcmV0"}
GAMELIST = "Name;Release;Package;Version;Updated;Size\nSynced Game;Synced Game v1;com.synced.game;1;2026-10-01;5\n"
WEB = os.path.join(os.path.dirname(config_module.__file__), "web")


real_getaddrinfo = socket.getaddrinfo


def getaddrinfo(host, port, *args, **kwargs):
    """No name server in these tests: a mirror's name is on the internet, one under home.arpa is in the local network."""
    if host.endswith("example.net"):
        host = "93.184.216.34"
    elif host.endswith("home.arpa"):
        host = "192.168.1.9"
    elif host.endswith("example.org"):
        raise socket.gaierror("Name or service not known")
    return real_getaddrinfo(host, port, *args, **kwargs)


class MirrorCase(unittest.TestCase):
    """A fresh config and catalog folder, and a network that fails the test when it is used."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.config = Config.get()
        saved = copy.deepcopy(self.config.raw)
        self.addCleanup(self.config.raw.update, saved)
        self.config.raw["mirrors"] = copy.deepcopy(DEFAULT_CONFIG["mirrors"])
        self.cache = os.path.join(self.tmp, "catalog_cache.json")
        with open(self.cache, "w", encoding="utf-8") as f:
            json.dump([dict(GAME, id=f"g{i}", package_name=f"com.test.game{i}") for i in range(60)], f)
        self.contacted = []

        def refuse(target, *args, **kwargs):
            self.contacted.append(getattr(target, "full_url", target))
            raise OSError("no network in this test")

        def refuse_rclone(name):
            return lambda *args, **kwargs: self.contacted.append(name) or False

        for target, value in (("frameload.config.CONFIG_FILE", os.path.join(self.tmp, "config.json")),
                              ("frameload.catalog.vrp_mirror.DATA_DIR", self.tmp),
                              ("frameload.catalog.vrp_mirror.CATALOG_CACHE_FILE", self.cache),
                              ("frameload.catalog.vrp_mirror.GAMELIST_FILE", os.path.join(self.tmp, "VRP-GameList.txt")),
                              ("socket.getaddrinfo", getaddrinfo), ("urllib.request.urlopen", refuse)):
            self.patch(target, value)
        for name in ("rclone_available", "install_rclone", "fetch_meta_archive", "download_game_directory",
                     "test_connection"):
            self.patch(f"frameload.catalog.vrsrc.{name}", refuse_rclone(name))

    def patch(self, target, value):
        patcher = patch(target, value)
        patcher.start()
        self.addCleanup(patcher.stop)

    def saved_config(self):
        with open(config_module.CONFIG_FILE, encoding="utf-8") as f:
            return json.load(f)["mirrors"]


class TestSwitch(MirrorCase):
    def test_a_new_install_has_it_off(self):
        self.assertIsNone(DEFAULT_CONFIG["mirrors"]["enabled"])
        self.assertFalse(mirror_enabled())
        mirror = VrpMirror()
        self.assertEqual((mirror.base_url, mirror.password, mirror.games), ("", "", []))
        self.assertEqual(mirror.search()["total_count"], 0)

    def test_an_update_leaves_it_off_unless_a_config_was_applied(self):
        # What v1.6.0 saved: no "enabled". The bundled mirror was only a default, a config of their own was a choice.
        self.config.raw["mirrors"].pop("enabled")
        self.assertFalse(mirror_enabled())
        self.config.raw["mirrors"]["custom_mirrors"] = [{"base_uri": "https://mirror.example.net", "password": "x"}]
        self.assertTrue(mirror_enabled())
        self.config.raw["mirrors"]["enabled"] = False  # their later choice wins
        self.assertFalse(mirror_enabled())

    def test_only_true_turns_it_on(self):
        for value in ("true", "false", 1, [], {}):
            self.config.raw["mirrors"]["enabled"] = value
            self.assertFalse(mirror_enabled(), repr(value))

    def test_turning_it_on_and_off_is_kept(self):
        mirror = VrpMirror()
        mirror.set_enabled(True)
        self.assertTrue(self.saved_config()["enabled"])
        self.assertTrue(mirror.base_url)
        self.assertEqual(len(mirror.games), 60)
        self.assertEqual(len(VrpMirror().games), 60)  # after a restart
        mirror.set_enabled(False)
        self.assertFalse(self.saved_config()["enabled"])
        self.assertEqual((mirror.base_url, mirror.games, mirror.games_by_pkg), ("", [], {}))
        self.assertEqual(VrpMirror().base_url, "")

    def test_applying_a_config_turns_it_on_and_off_keeps_the_config(self):
        mirror = VrpMirror()
        self.assertTrue(mirror.apply_mirror_config(CUSTOM)["success"])
        self.assertTrue(mirror_enabled())
        mirror.set_enabled(False)
        mirror.set_enabled(True)
        self.assertEqual(mirror.base_url, "https://mirror.example.net")

    def test_removing_the_config_does_not_bring_the_default_mirror_back(self):
        mirror = VrpMirror()
        mirror.apply_mirror_config(CUSTOM)
        left = ["GameList.txt", "VRP-GameList.txt", os.path.join(".rclone", "vrsrc.conf")]
        os.makedirs(os.path.join(self.tmp, ".rclone"))
        for name in left:
            with open(os.path.join(self.tmp, name), "w", encoding="utf-8") as f:
                f.write(GAMELIST)
        mirror.clear_mirror_config()
        self.assertFalse(mirror_enabled())
        self.assertEqual(VrpMirror().base_url, "")
        for name in left + ["catalog_cache.json", "vrp-public.json"]:  # the removed mirror's list and address
            self.assertFalse(os.path.exists(os.path.join(self.tmp, name)), name)

    def test_applying_a_config_after_it_was_turned_off_shows_the_catalog_again(self):
        mirror = VrpMirror()
        mirror.set_enabled(False)
        mirror.apply_mirror_config(CUSTOM)
        self.assertTrue(self.saved_config()["enabled"])
        self.assertEqual(len(mirror.games), 60)

    def test_an_own_config_is_the_only_mirror_used(self):
        # The default mirror used to take over when the password was plain text or the config file was gone.
        for password, expected in (("c2VjcmV0", "secret"), ("plain pass!", "plain pass!")):
            mirror = VrpMirror()
            mirror.apply_mirror_config({"baseUri": CUSTOM["baseUri"], "password": password})
            mirror.set_enabled(False)
            os.remove(os.path.join(self.tmp, "vrp-public.json"))
            mirror.set_enabled(True)
            for current in (mirror, VrpMirror()):
                self.assertEqual((current.base_url, current.password), ("https://mirror.example.net", expected))
        self.config.raw["mirrors"]["custom_mirrors"] = ["not a config"]
        self.assertEqual(VrpMirror().base_url, "")
        task = DownloadTask(id="g1", game=CatalogGame(**GAME, id="g1"), status="downloading")
        with self.assertRaisesRegex(RuntimeError, "No download mirror"):
            Downloader._execute_download(Downloader.get(), task)
        self.assertEqual(self.contacted, [])

    def test_an_own_config_survives_a_lost_config_json(self):
        VrpMirror().apply_mirror_config(CUSTOM)
        self.config.raw["mirrors"] = copy.deepcopy(DEFAULT_CONFIG["mirrors"])  # config.json was reset
        mirror = VrpMirror()
        self.assertEqual((mirror_enabled(), mirror.base_url), (False, ""))
        mirror.set_enabled(True)
        self.assertEqual((mirror.base_url, mirror.password), ("https://mirror.example.net", "secret"))
        self.assertTrue(config_module.has_own_mirror())  # it is shown as theirs and can be removed
        mirror.clear_mirror_config()
        mirror.set_enabled(True)
        self.assertFalse(config_module.has_own_mirror())

    def test_a_wrong_hand_edit_leaves_it_off_and_the_switch_working(self):
        for value in (None, [], "on"):
            with open(config_module.CONFIG_FILE, "w", encoding="utf-8") as f:
                json.dump({"mirrors": value}, f)
            self.config.load()
            self.assertFalse(mirror_enabled(), repr(value))
            mirror = VrpMirror()
            mirror.set_enabled(True)
            self.assertTrue(mirror_enabled(), repr(value))

    def test_two_devices_switching_at_once(self):
        mirror = VrpMirror()
        for _ in range(20):
            both = [threading.Thread(target=mirror.set_enabled, args=(on,)) for on in (True, False)]
            for thread in both:
                thread.start()
            for thread in both:
                thread.join()
            on = mirror_enabled()
            self.assertEqual((bool(mirror.base_url), bool(mirror.games)), (on, on))


    def test_a_choice_made_while_config_json_is_read_is_kept(self):
        # The dashboard under a name added with `frameload allow-host` reads the file with every request.
        real = config_module._read_settings
        for change, enabled, own in ((lambda: mirror.apply_mirror_config(CUSTOM), True, True),
                                     (lambda: mirror.set_enabled(False), False, True),
                                     (lambda: mirror.set_enabled(True), True, True),
                                     (lambda: mirror.clear_mirror_config(), False, False)):
            mirror = VrpMirror()
            self.config.save()
            threads = []

            def read(path):
                saved = real(path)
                if not threads:
                    threads.append(threading.Thread(target=change))
                    threads[0].start()
                    time.sleep(0.1)
                return saved

            with patch.object(config_module, "_read_settings", read):
                self.config.load()
                threads[0].join(10)
            self.assertEqual((self.saved_config()["enabled"], bool(self.saved_config()["custom_mirrors"])), (enabled, own))
            self.assertEqual(mirror_enabled(), enabled)


class TestNothingIsContactedWhileOff(MirrorCase):
    def test_sync_and_connection_test(self):
        mirror = VrpMirror()
        messages = []
        self.assertFalse(mirror.sync_catalog(messages.append))
        self.assertIn("off", messages[0])
        self.assertIn("off", mirror.test_mirror_connection()["error"])
        self.assertEqual(self.contacted, [])

    def test_turning_it_off_ends_a_running_sync(self):
        mirror = VrpMirror()
        mirror.set_enabled(True)
        self.config.raw["mirrors"]["catalog_url"] = "https://catalog.example.net/list.json"
        self.patch("frameload.catalog.vrsrc.rclone_available", lambda: True)
        for turn_off in (lambda: mirror.set_enabled(False), mirror.clear_mirror_config):
            mirror.set_enabled(True)
            checks = []

            def fetch(base_url, password, dest, status=None, cancel_check=None):
                with open(os.path.join(self.tmp, "GameList.txt"), "w", encoding="utf-8") as f:
                    f.write(GAMELIST)
                checks.append(cancel_check())
                turn_off()
                checks.append(cancel_check())
                return True

            with patch("frameload.catalog.vrsrc.fetch_meta_archive", fetch), \
                 patch("frameload.catalog.vrp_mirror.extract_archive") as extract:
                self.assertFalse(mirror.sync_catalog())
            extract.assert_not_called()
            self.assertEqual(checks, [False, True])  # rclone is told to stop
            self.assertEqual((mirror.games, mirror.search()["total_count"]), ([], 0))
            self.assertFalse(mirror.parse_gamelist_file())  # nor may a list on disk come back
        self.assertFalse(os.path.exists(self.cache))
        self.assertEqual(self.contacted, [])

    def test_turning_it_off_or_changing_it_while_the_list_is_unpacked(self):
        self.patch("frameload.catalog.vrsrc.rclone_available", lambda: True)
        self.patch("frameload.catalog.vrsrc.fetch_meta_archive", lambda *args, **kwargs: True)
        mirror = VrpMirror()
        for change, left in ((lambda: mirror.set_enabled(False), 0), (mirror.clear_mirror_config, 0),
                             (lambda: mirror.apply_mirror_config(CUSTOM), 60)):
            self.config.raw["mirrors"] = copy.deepcopy(DEFAULT_CONFIG["mirrors"])
            with open(self.cache, "w", encoding="utf-8") as f:
                json.dump([dict(GAME, id=f"g{i}", package_name=f"com.test.game{i}") for i in range(60)], f)
            mirror.set_enabled(True)

            def unpack(archive, folder, password=None):
                change()
                for name, text in (("GameList.txt", GAMELIST), ("meta.7z.1a2b.partial", "x")):
                    with open(os.path.join(folder, name), "w", encoding="utf-8") as f:
                        f.write(text)

            with patch("frameload.catalog.vrp_mirror.extract_archive", unpack):
                self.assertFalse(mirror.sync_catalog())
            self.assertNotIn("com.synced.game", mirror.games_by_pkg)
            self.assertEqual(len(mirror.games), left)
            for name in ("GameList.txt", "VRP-GameList.txt", "meta.7z.1a2b.partial"):
                self.assertFalse(os.path.exists(os.path.join(self.tmp, name)), name)

    def test_a_canceled_fetch_ends_its_program(self):
        asked = []
        started = time.monotonic()
        result = vrsrc._run_until_canceled([sys.executable, "-c", "import time; time.sleep(30)"], dict(os.environ), 30,
                                           lambda: asked.append(1) or len(asked) > 2)
        self.assertIsNone(result)
        self.assertLess(time.monotonic() - started, 10)
        done = vrsrc._run_until_canceled([sys.executable, "-c", "print('ok')"], dict(os.environ), 30, lambda: False)
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "ok"))

    def test_a_download_stops_asking_when_it_is_turned_off(self):
        self.config.raw["mirrors"]["enabled"] = True
        self.config.raw["mirrors"]["custom_mirrors"] = [{"base_uri": "https://mirror.example.net", "password": ""}]
        self.patch("frameload.catalog.downloader.CACHE_DIR", self.tmp)
        one_name = dict(GAME, name="g1", release_name="g1")  # no second name to try
        for status, game in (("canceled", GAME), ("paused", GAME), ("canceled", one_name), ("paused", one_name)):
            task = DownloadTask(id="g1", game=CatalogGame(**game, id="g1"), status="downloading")
            asked = []

            def answer(request, **kwargs):
                asked.append(request.full_url)
                task.status = status
                raise OSError("no such file")

            downloader = Downloader.get()
            with patch("urllib.request.urlopen", answer), patch.object(downloader, "_download_file", return_value=False):
                Downloader._execute_download(downloader, task)  # ends quietly, not as a failed download
            self.assertEqual((len(asked), task.status), (1, status))

    def test_the_command_line(self):
        for command in (["sync"], ["search", "game"]):
            said = io.StringIO()
            with patch("sys.argv", ["frameload", *command]), redirect_stdout(said), redirect_stderr(said), \
                    self.assertRaises(SystemExit) as end:
                cli.main()
            self.assertEqual(end.exception.code, 1)
            self.assertIn("mirror is off", said.getvalue(), command)
        self.assertEqual(self.contacted, [])

    def test_a_link_cannot_sync_or_enable_it(self):
        for on in (False, True):  # not even while it is on: a web page can open a link
            self.config.raw["mirrors"]["enabled"] = on
            result = ProtocolHandler.handle_url("frameload://sync")
            self.assertEqual((result["success"], result["error"]), (False, "Unknown action: sync"))
            self.assertEqual(mirror_enabled(), on)
        self.assertEqual(self.contacted, [])

    def test_a_queued_download_is_refused(self):
        task = DownloadTask(id="g1", game=CatalogGame(**GAME, id="g1"), status="downloading")
        with self.assertRaisesRegex(RuntimeError, "mirror is off"):
            Downloader._execute_download(Downloader.get(), task)
        self.assertEqual(self.contacted, [])

    def test_covers_are_asked_from_the_mirror_only_while_it_is_on(self):
        self.patch("frameload.installer.artwork.THUMB_DIR", self.tmp)
        asked = []
        self.patch("frameload.installer.artwork._download", lambda url: asked.append(url))
        for on in (False, True):
            asked.clear()
            artwork._misses.pop("com.my.game", None)
            if os.path.exists(os.path.join(self.tmp, "com.my.game.miss")):
                os.remove(os.path.join(self.tmp, "com.my.game.miss"))
            self.config.raw["mirrors"]["enabled"] = on
            artwork.ArtworkManager._fetch_cover_art("com.my.game", "My Game", self.tmp)
            self.assertEqual(any("vrpirates" in url for url in asked), on, asked)
            self.assertGreaterEqual(len(asked), 2)
        asked.clear()  # a mirror of their own: vrpirates.wiki is none of its business
        artwork._misses.pop("com.my.game", None)
        os.remove(os.path.join(self.tmp, "com.my.game.miss"))
        self.config.raw["mirrors"]["custom_mirrors"] = [{"base_uri": "https://mirror.example.net", "password": ""}]
        artwork.ArtworkManager._fetch_cover_art("com.my.game", "My Game", self.tmp)
        self.assertFalse(any("vrpirates" in url for url in asked), asked)
        artwork._misses.pop("com.my.game", None)


class TestApi(MirrorCase):
    def setUp(self):
        super().setUp()
        self.patch("frameload.server._mirror_instance", None)
        server = ThreadingHTTPServer(("127.0.0.1", 0), server_module.FrameLoadApiHandler)
        self.port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

    def call(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request(method, path, json.dumps(body) if body is not None else None, {"Content-Type": "application/json"})
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read())
        finally:
            conn.close()

    def test_the_switch(self):
        self.assertFalse(self.call("GET", "/api/mirrors")[1]["enabled"])
        self.assertEqual(self.call("GET", "/api/mirrors")[1]["active_base_url"], "")
        self.assertEqual([s["id"] for s in self.call("GET", "/api/mirrors")[1]["known_sources"]], ["vrsrc", "custom"])
        catalog = self.call("GET", "/api/catalog?kind=vr")[1]
        self.assertEqual((catalog["mirror_enabled"], catalog["total_count"]), (False, 0))
        self.assertEqual(self.call("POST", "/api/mirrors/enabled", {"enabled": True})[1]["enabled"], True)
        catalog = self.call("GET", "/api/catalog?kind=vr")[1]
        self.assertEqual((catalog["mirror_enabled"], catalog["total_count"]), (True, 60))
        self.assertEqual(self.call("POST", "/api/mirrors/enabled", {"enabled": False})[1]["enabled"], False)
        self.assertEqual(self.call("GET", "/api/catalog?kind=vr")[1]["total_count"], 0)

    def test_off_works_on_a_full_drive_too(self):
        """Off for the running program, whatever cannot be written; and the player is told."""
        full = patch("frameload.system.fsutil.os.fsync", side_effect=OSError(errno.ENOSPC, "No space left on device"))
        downloader = Downloader.get()
        for path, body in (("/api/mirrors/enabled", {"enabled": False}), ("/api/mirrors/clear", {})):
            self.call("POST", "/api/mirrors/apply", CUSTOM)
            mirror = server_module._mirror_instance
            task = DownloadTask(id="m1", game=CatalogGame(**GAME, id="m1"), status="paused")
            with full, patch.object(downloader, "tasks", {"m1": task}):
                status, answer = self.call("POST", path, body)
            self.assertEqual((status, answer["success"], answer["canceled_downloads"]), (200, True, 1), path)
            self.assertEqual(answer["saved"], False)
            self.assertRegex(answer["message"], "after a restart of FrameLoad .* on again.*Storage")
            self.assertEqual(task.status, "canceled")
            self.assertTrue(self.saved_config()["enabled"])  # a restart would bring it back
            own = self.call("GET", "/api/mirrors")[1]
            self.assertEqual((own["enabled"], own["active_base_url"], own["catalog_game_count"]), (False, "", 0))
            self.assertEqual(own["has_custom_mirror"], path.endswith("enabled"))

            # Nothing brings it back: another setting that cannot be saved, or config.json being read again.
            with full, self.assertRaises(config_module.SettingsNotSaved):
                self.config["ui"] = {"skin": "c", "daylight": "dark"}
            self.assertFalse(mirror_enabled())
            self.config.load()
            self.assertFalse(mirror_enabled())
            self.assertEqual(bool(self.config["mirrors"]["custom_mirrors"]), path.endswith("enabled"))
            self.assertFalse(mirror.parse_gamelist_file())

            with full:  # on is a promise: it has to be saved
                status, answer = self.call("POST", "/api/mirrors/enabled", {"enabled": True})
                self.assertEqual((status, "drive is full" in answer["error"]), (507, True))
                self.assertFalse(mirror_enabled())
                self.assertEqual(mirror.base_url, "")
                self.config.save_held()  # the server's loop
            self.assertTrue(self.saved_config()["enabled"])
            self.config.save_held()  # there is room again
            saved = self.saved_config()
            self.assertEqual((saved["enabled"], bool(saved["custom_mirrors"])), (False, path.endswith("enabled")))
            answer = self.call("POST", "/api/mirrors/enabled", {"enabled": True})[1]
            self.assertTrue(answer["enabled"] and self.saved_config()["enabled"])
            self.config.load()
            self.assertTrue(mirror_enabled())  # and nothing of the earlier choice is left
            self.config.raw["mirrors"] = copy.deepcopy(DEFAULT_CONFIG["mirrors"])

    def test_removing_the_config_makes_room_first(self):
        # What it deletes can be all the space that saving needs.
        self.call("POST", "/api/mirrors/apply", CUSTOM)
        real = config_module.write_json

        def write_json(path, data):
            if os.path.exists(self.cache):
                raise OSError(errno.ENOSPC, "No space left on device")
            real(path, data)

        with patch.object(config_module, "write_json", write_json):
            answer = self.call("POST", "/api/mirrors/clear", {})[1]
        self.assertEqual((answer["saved"], self.saved_config()["enabled"]), (True, False))

    def test_the_switch_takes_only_true_or_false(self):
        for body in ({}, {"enabled": "true"}, {"enabled": 1}, {"enabled": None}):
            self.assertEqual(self.call("POST", "/api/mirrors/enabled", body)[0], 400, body)
        self.assertFalse(mirror_enabled())

    def test_endpoints_that_reach_the_mirror_refuse_while_it_is_off(self):
        sync = self.call("POST", "/api/catalog/sync", {"kind": "vr"})[1]
        self.assertEqual((sync["success"], "off" in sync["message"]), (False, True))
        self.assertEqual(self.call("POST", "/api/downloads/queue", {"game_id": "g1"})[0], 404)
        self.assertEqual(self.contacted, [])

    def test_only_the_headset_turns_it_on(self):
        """Any paired device may turn it off, but only someone at the headset can turn it on or choose its address."""
        with patch.object(server_module.FrameLoadApiHandler, "client_is_local", return_value=False), \
                patch.object(server_module.FrameLoadApiHandler, "authorized", return_value=True):
            for path, body in (("/api/mirrors/enabled", {"enabled": True}), ("/api/mirrors/apply", CUSTOM),
                               ("/api/mirrors/apply", {"config": CUSTOM})):
                status, answer = self.call("POST", path, body)
                self.assertEqual((status, "headset itself" in answer["error"]), (403, True), path)
            self.assertFalse(mirror_enabled() or config_module.has_own_mirror())
            for path, body in (("/api/mirrors/enabled", {"enabled": False}), ("/api/mirrors/clear", {})):
                self.config.raw["mirrors"]["enabled"] = True
                self.assertEqual(self.call("POST", path, body)[0], 200)
                self.assertFalse(mirror_enabled())
        self.assertTrue(self.call("POST", "/api/mirrors/apply", {"config": CUSTOM})[1]["success"])
        self.assertTrue(mirror_enabled())

    def test_a_config_needs_an_https_address_on_the_internet(self):
        before = copy.deepcopy(self.config.raw["mirrors"])
        for address in ("http://mirror.example.net", "https://127.0.0.1:8080", "https://192.168.1.5/", "https://[::1]/",
                        "https://nas.home.arpa/", "https://me:pw@mirror.example.net/", "https://nowhere.example.org/",
                        "file:///etc", "mirror.example.net", "https://", "https://mirror.example.net:x/", "", "  ", None, 5):
            status, answer = self.call("POST", "/api/mirrors/apply", {"config": {"baseUri": address, "password": "x"}})
            self.assertEqual((status, answer["success"]), (200, False), address)
            self.assertTrue(answer["error"], address)
        for config in ([], "[]", "no JSON", 5, None):
            self.assertFalse(self.call("POST", "/api/mirrors/apply", {"config": config})[1]["success"], config)
        self.assertEqual(self.config.raw["mirrors"], before)
        self.assertEqual(self.call("POST", "/api/mirrors/apply", {"baseUri": " https://mirror.example.net:8443/vr/ "})[1]["base_url"],
                         "https://mirror.example.net:8443/vr")

    def test_a_config_from_before_that_rule_still_works(self):
        self.config.raw["mirrors"]["custom_mirrors"] = [{"base_uri": "http://nas.home.arpa/vr", "password": "x"}]
        self.assertTrue(mirror_enabled())
        self.assertEqual(VrpMirror().base_url, "http://nas.home.arpa/vr")

    def test_routes_that_nothing_used_are_gone(self):
        self.assertEqual(self.status("GET", "/api/diagnostics/mirror"), 404)
        self.assertEqual(self.status("POST", "/api/catalog/import", {"content": GAMELIST}), 404)
        self.assertEqual(self.status("POST", "/api/config/mirror", {"base_url": CUSTOM["baseUri"], "password": "x"}), 404)
        self.assertFalse(config_module.has_own_mirror())

    def status(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request(method, path, json.dumps(body) if body is not None else None, {"Content-Type": "application/json"})
            return conn.getresponse().status
        finally:
            conn.close()

    def test_turning_it_off_cancels_only_downloads_from_the_mirror(self):
        downloader = Downloader.get()
        self.config.raw["mirrors"]["enabled"] = True
        tasks = {
            "m1": DownloadTask(id="m1", game=CatalogGame(**GAME, id="m1"), status="queued"),
            "m2": DownloadTask(id="m2", game=CatalogGame(**GAME, id="m2"), status="installing"),
            "m3": DownloadTask(id="m3", game=CatalogGame(**GAME, id="m3"), status="downloading"),
            "m4": DownloadTask(id="m4", game=CatalogGame(**GAME, id="m4"), status="paused"),
            "a1": DownloadTask(id="a1", game=CatalogGame(**GAME, id="a1", download_url="https://f-droid.org/a.apk"),
                               status="queued"),
        }
        before = {key: task.status for key, task in tasks.items()}
        for path, body in (("/api/mirrors/enabled", {"enabled": False}), ("/api/mirrors/clear", {})):
            for key, task in tasks.items():
                task.status = before[key]
            # Without the worker of an earlier test, which would take the queued one.
            with patch.object(downloader, "_next_task", side_effect=lambda: time.sleep(0.05)), \
                    patch.object(downloader, "tasks", tasks):
                answer = self.call("POST", path, body)[1]
            self.assertEqual(answer["canceled_downloads"], 3)
            self.assertEqual([tasks[t].status for t in ("m1", "m2", "m3", "m4", "a1")],
                             ["canceled", "installing", "canceled", "canceled", "queued"], path)


class TestDashboard(unittest.TestCase):
    def test_the_page_uses_the_switch_and_no_browser_dialogs(self):
        with open(os.path.join(WEB, "static", "js", "app.js"), encoding="utf-8") as f:
            script = f.read()
        switch = re.search(r"async function setMirrorEnabled\(.*?\n}", script, re.S).group(0)
        self.assertIn('apiPost("/api/mirrors/enabled", { enabled })', switch)
        self.assertIn("data.saved === false", switch)
        self.assertIn("!state.mirrorEnabled", re.search(r"function catalogEmptyMessage\(.*?\n}", script, re.S).group(0))
        self.assertIn("confirmDialog", re.search(r"async function clearMirrorConfig\(.*?\n}", script, re.S).group(0))
        # no native dialogs: they are tiny in a headset
        native = [line.strip() for line in script.splitlines()
                  if re.search(r"(?<![\w.])(window\.)?(confirm|alert|prompt)\(", line) and not line.strip().startswith("//")]
        self.assertEqual(native, [])

    def test_a_paired_device_is_told_that_the_headset_turns_it_on(self):
        with open(os.path.join(WEB, "templates", "index.html"), encoding="utf-8") as f:
            page = f.read()
        for text in ("The mirror can only be turned on at the headset itself.", "A mirror config can only be applied at the headset itself."):
            self.assertRegex(page, r'<p class="[^"]*\bremote-only"[^>]*>' + re.escape(text))
        self.assertRegex(page, r'<button class="[^"]*\bheadset-only" onclick="applyMirrorConfig\(\)"')
        form = page.index('<div class="headset-only"')
        self.assertLess(form, page.index('id="mirror-config-input"'))
        self.assertNotIn("</div>", page[form:page.index('id="mirror-config-input"')])  # so the field is inside of it
        with open(os.path.join(WEB, "static", "css", "style.css"), encoding="utf-8") as f:
            self.assertIn('html[data-remote="1"] .headset-only { display: none !important; }', f.read())


if __name__ == "__main__":
    unittest.main()
