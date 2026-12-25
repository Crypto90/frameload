"""First steps, the checklist for somebody new: who gets to see it, what its steps say, and when it goes."""
from __future__ import annotations
import tests  # noqa: F401 - first: a throwaway home folder and no network

import errno
import http.client
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from frameload import config
from frameload.config import Config
from frameload.installer import porting
from frameload.manager import first_steps, installed, sessions
from frameload.manager.storage import StorageManager
from frameload.server import FrameLoadApiHandler
from frameload.system import access, steam_session

STEAM = {"pending": [], "removed": [], "damaged_accounts": [], "can_restart": False}


class FirstStepsCase(unittest.TestCase):
    """A headset on which everything is found and nothing was ever installed."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.games = os.path.join(self.tmp, "quest-frame")
        folders = {"FRAMELOAD_DIR": "fl", "CACHE_DIR": "fl/cache", "DATA_DIR": "fl/data", "BACKUP_DIR": "fl/backups", "ANCHOR_DIR": "quest-frame"}
        for name, folder in folders.items():
            self.patch(config, name, os.path.join(self.tmp, folder))
        self.patch(config, "CONFIG_FILE", os.path.join(self.tmp, "fl", "config.json"))
        self.patch(Config, "_instance", None)
        self.patch(installed, "ANCHOR_DIR", self.games)
        self.patch(sessions, "SESSION_DIR", os.path.join(self.tmp, "fl", "data", "sessions"))
        self.patch(steam_session, "STATE_FILE", os.path.join(self.tmp, "fl", "steam_shortcuts.json"))
        self.patch(access, "PAIRED_FILE", os.path.join(self.tmp, "fl", "paired_devices.json"))
        self.patch(StorageManager, "get_devices", staticmethod(lambda: []))
        self.tiles = set()
        self.patch(first_steps, "tiles_there", lambda: self.tiles)
        self.lepton, self.users, self.podman = {"installed": True}, ["1"], "/usr/bin/podman"
        self.patch(first_steps, "lepton_status", lambda: self.lepton)
        self.patch(first_steps, "get_steam_users", lambda: self.users)
        self.patch(first_steps.shutil, "which", lambda name: self.podman)
        self.steam = dict(STEAM)
        self.patch(steam_session, "status", lambda: self.steam)
        self.job, self.cli, self.setup_error = None, None, ""
        self.patch(porting.PortingJobs, "active", lambda: self.job)
        self.patch(porting.PortingJobs, "last_error", lambda kind: self.setup_error)
        self.patch(porting, "find_cli", lambda: self.cli)
        self.asked, self.tools = [], {"installed": True, "tools_ready": True}
        self.patch(porting, "status", lambda: self.asked.append(1) or self.tools)
        first_steps._tools.update(ready=None, asked=float("-inf"), asking=False)
        self.patch(first_steps, "print", lambda *args: None, create=True)

    def patch(self, target, name, value, **kwargs):
        p = patch.object(target, name, value, **kwargs)
        p.start()
        self.addCleanup(p.stop)

    def game(self, package="org.apps.notes", played=0, library=None):
        folder = os.path.join(library or self.games, package)
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "deployment.json"), "w", encoding="utf-8") as f:
            json.dump({"package": package, "title": "Notes", "anchor": folder, "base": folder}, f)
        if played:
            with open(os.path.join(folder, ".last_played"), "w", encoding="utf-8") as f:
                f.write(str(played))

    def write(self, path, text="x"):
        path = os.path.join(self.tmp, "fl", path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def restart(self):
        Config._instance = None

    def saved(self):
        try:
            with open(config.CONFIG_FILE, encoding="utf-8") as f:
                return json.load(f)["ui"].get("first_steps")
        except FileNotFoundError:
            return None

    def step(self, name, local=True):
        return next(s for s in first_steps.look(local)["steps"] if s["id"] == name)

    def tools_known(self):
        """Until FramePort has answered beside the request."""
        first_steps.look(True)
        for _ in range(200):
            if not first_steps._tools["asking"]:
                return
            time.sleep(0.01)
        self.fail("FramePort was not asked")

    @staticmethod
    def full_drive():
        return patch("frameload.system.fsutil.os.fsync", side_effect=OSError(errno.ENOSPC, "No space left on device"))


class TestWhoSeesThem(FirstStepsCase):
    def test_somebody_new_does_until_they_are_done(self):
        self.assertFalse(first_steps.is_done())
        self.assertTrue(first_steps.look(True)["shown"])
        self.assertEqual(self.saved(), "open")
        self.game()  # installing something does not make it go
        self.restart()
        self.assertTrue(first_steps.look(True)["shown"])

    def test_nobody_who_was_here_before(self):
        away = "/run/media/deck/card/quest-frame/com.studio.alpha/launch.sh"
        signs = {
            "a game, never played": lambda: self.game(),
            "a game whose record cannot be read": lambda: os.makedirs(os.path.join(self.games, "com.studio.alpha")),
            "a tile in Steam of a game on a card that is out": lambda: self.tiles.add(away),
            "a game FrameLoad gave a tile, its card is out": lambda: self.write("steam_shortcuts.json", json.dumps({away: {"title": "Alpha"}})),
            "a game that was uninstalled": lambda: self.write("steam_shortcuts.json", json.dumps({steam_session.GONE: {away: {"to": ""}}})),
            "a game without a tile, its card is out, or uninstalled long ago": lambda: self.write("data/locks/com.studio.alpha"),
            "a session of a game": lambda: self.write("data/sessions/com.studio.alpha.json"),
            "a backup of its saves": lambda: self.write("backups/com.studio.alpha_save_1.tar.gz"),
            "games go to a card": lambda: Config.get().raw["storage"].update(default_device_id="ext_card"),
            "a folder of the player's own": lambda: Config.get().raw["storage"].update(custom_paths=["/mnt/games"]),
        }
        for what, leave in signs.items():
            with self.subTest(what):
                self.setUp()
                leave()
                self.assertEqual(first_steps.look(True), {"shown": False})
                self.assertEqual(self.saved(), "done")
                self.assertTrue(first_steps.is_done())
                self.doCleanups()

    def test_what_a_new_frameload_makes_itself_is_no_sign(self):
        self.write("data/sessions/.created")
        self.write("data/locks/(backups)")
        self.write("steam_shortcuts.json", json.dumps({"/home/deck/frameload/run.sh": {"title": "FrameLoad"}}))
        self.tiles.add("/home/deck/frameload/run.sh")
        self.assertTrue(first_steps.look(True)["shown"])

    def test_a_library_that_cannot_be_read_decides_nothing(self):
        real = os.listdir

        def listdir(path="."):
            if path == self.games:
                raise PermissionError(errno.EACCES, "Permission denied", path)
            return real(path)
        with patch.object(first_steps.os, "listdir", listdir):
            self.assertEqual(first_steps.look(True), {"shown": False})
            self.assertIsNone(self.saved())
            self.assertFalse(first_steps.is_done())  # asked again at the next visit
        self.assertTrue(first_steps.look(True)["shown"])

    def test_a_library_moved_to_a_card_that_is_out_decides_nothing(self):
        Config.get()
        os.rmdir(self.games)
        os.symlink("/run/media/deck/not-there", self.games)
        self.assertEqual(first_steps.look(True), {"shown": False})
        self.assertIsNone(self.saved())

    def test_podman_is_never_waited_for(self):
        self.game()

        def run(cmd, **kwargs):
            raise AssertionError(f"{cmd} was started")
        with patch.object(subprocess, "run", run), patch.object(subprocess, "Popen", run):
            self.assertEqual(first_steps.look(True), {"shown": False})
            first_steps.show(True)
            self.assertTrue(first_steps.look(True)["shown"])

    def test_hidden_stays_hidden_and_can_be_brought_back(self):
        first_steps.look(True)
        first_steps.show(False)
        self.restart()
        self.assertEqual(first_steps.look(True), {"shown": False})
        first_steps.show(True)
        self.assertTrue(first_steps.look(True)["shown"])

    def test_on_a_full_drive_hide_holds_and_is_saved_later(self):
        first_steps.look(True)
        with self.full_drive():
            first_steps.show(False)
            self.assertEqual(first_steps.look(True), {"shown": False})
            Config.get().load()  # as the server does for a host name it does not know
            self.assertTrue(first_steps.is_done())
        self.assertEqual(self.saved(), "open")
        Config.get().save_held()
        self.assertEqual(self.saved(), "done")

    def test_a_full_drive_at_the_first_look_does_not_ask_twice(self):
        self.game()
        with self.full_drive():
            self.assertEqual(first_steps.look(True), {"shown": False})
            shutil.rmtree(os.path.join(self.games, "org.apps.notes"))
            self.assertEqual(first_steps.look(True), {"shown": False})

    def test_when_all_is_done_it_says_so_once(self):
        first_steps.look(True)
        self.game(played=5)
        self.cli = ["frameport"]
        self.tools_known()
        last = first_steps.look(True)
        self.assertTrue(last["finished"])
        self.assertEqual({s["id"]: s["state"] for s in last["steps"]},
                         {"headset": "done", "install": "done", "tools": "done", "steam": "done", "start": "done", "devices": "optional"})
        self.assertEqual(first_steps.look(True), {"shown": False})
        self.assertEqual(self.saved(), "done")


class TestTheSteps(FirstStepsCase):
    def test_the_headset(self):
        self.assertEqual(self.step("headset")["state"], "done")
        self.lepton = {"installed": False}
        self.assertEqual(self.step("headset")["state"], "problem")
        self.assertIn("Lepton was not found", self.step("headset")["text"])
        self.lepton, self.podman, self.users = {"installed": True}, None, []
        self.assertRegex(self.step("headset")["text"], "podman was not found.*No Steam account was found")

    def test_the_first_install_and_start(self):
        self.assertEqual([self.step(s)["state"] for s in ("install", "steam", "start")], ["todo", "todo", "todo"])
        self.game()
        self.assertEqual(self.step("install"), {"id": "install", "state": "done", "text": "1 game or app is in your library."})
        self.assertEqual([self.step(s)["state"] for s in ("steam", "start")], ["done", "todo"])
        self.game("com.studio.alpha", played=5)
        self.assertEqual(self.step("install")["text"], "2 games and apps are in your library.")
        self.assertEqual(self.step("start")["state"], "done")

    def test_the_porting_tools(self):
        self.assertEqual(self.step("tools")["state"], "todo")  # FrameLoad gets them by itself
        Config.get().raw["porting"]["auto_setup"] = False
        self.assertEqual(self.step("tools")["state"], "optional")  # the player's choice: it keeps nobody from being done
        self.job = {"kind": "setup", "progress": 43}
        step = self.step("tools")
        self.assertEqual(step["state"], "working")
        self.assertIn("43%", step["text"])
        self.job, self.setup_error = None, "pip could not install FramePort: x" * 20
        step = self.step("tools")
        self.assertEqual(step["state"], "problem")
        self.assertNotIn("pip", step["text"])
        self.job = {"kind": "port", "progress": 5}  # a game is being ported: they are there
        self.assertEqual(self.step("tools")["state"], "done")

    def test_frameport_is_not_waited_for_and_not_asked_all_the_time(self):
        self.cli, go = ["frameport"], threading.Event()
        self.addCleanup(go.set)
        self.patch(porting, "status", lambda: self.asked.append(1) or go.wait(5) and self.tools)
        self.assertEqual(self.step("tools")["state"], "working")
        self.assertEqual(self.step("tools")["state"], "working")
        go.set()
        self.tools_known()
        self.assertEqual(self.step("tools")["state"], "done")
        self.assertEqual(len(self.asked), 1)

    def test_tools_that_were_set_up_meanwhile_are_noticed(self):
        self.cli, self.tools = ["frameport"], {"installed": True, "tools_ready": False}
        self.tools_known()
        self.assertEqual(self.step("tools")["state"], "todo")
        self.assertEqual(len(self.asked), 1)  # a no is good for a while
        self.job, self.tools = {"kind": "setup", "progress": 99}, {"installed": True, "tools_ready": True}
        first_steps.look(True)
        self.job = None
        self.tools_known()
        self.assertEqual(self.step("tools")["state"], "done")

    def test_a_game_that_waits_for_steam(self):
        first_steps.look(True)
        self.game()
        self.steam = dict(STEAM, pending=["Notes"], can_restart=True)
        step = self.step("steam")
        self.assertEqual((step["state"], step["restart"], step["whole"]), ("todo", True, True))
        self.assertTrue(step["text"].startswith("Notes is not in your Steam library yet."))
        step = self.step("steam", local=False)  # Steam is restarted at the headset
        self.assertFalse(step["restart"])
        self.assertIn("at the headset", step["text"])
        self.steam = dict(STEAM, pending=["Notes", "Radio", "Alpha"], removed=["Beta"])
        step = self.step("steam")
        self.assertEqual((step["restart"], step["whole"]), (False, False))
        self.assertTrue(step["text"].startswith("Notes and 2 more are not"))

    def test_a_paired_device(self):
        self.assertEqual(self.step("devices")["state"], "optional")
        self.write("paired_devices.json", json.dumps([{"id": "a", "label": "A phone", "created": time.time()}]))
        self.assertEqual(self.step("devices"), {"id": "devices", "state": "done", "text": "1 device is paired."})


class TestTheServer(FirstStepsCase):
    MARK = 'id="first-steps" data-ask="1"'

    def setUp(self):
        super().setUp()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FrameLoadApiHandler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def ask(self, path, body=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=10)
        self.addCleanup(connection.close)
        if body is None:
            connection.request("GET", path)
        else:
            connection.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
        answer = connection.getresponse()
        text = answer.read().decode()
        return answer.status, json.loads(text) if path.startswith("/api/") else text

    def test_a_page_asks_only_while_there_may_be_something(self):
        self.assertIn(self.MARK, self.ask("/")[1])
        self.assertTrue(self.ask("/api/first-steps")[1]["shown"])
        self.assertIn(self.MARK, self.ask("/")[1])
        self.assertEqual(self.ask("/api/first-steps", {"show": False}), (200, {"shown": False}))
        self.assertNotIn(self.MARK, self.ask("/")[1])
        self.assertTrue(self.ask("/api/first-steps", {"show": True})[1]["shown"])

    def test_hide_works_on_a_full_drive(self):
        self.ask("/api/first-steps")
        with self.full_drive():
            self.assertEqual(self.ask("/api/first-steps", {"show": False}), (200, {"shown": False}))
            self.assertNotIn(self.MARK, self.ask("/")[1])

    def test_what_is_no_answer_changes_nothing(self):
        self.ask("/api/first-steps")
        for body in ({}, {"show": "no"}, {"show": 0}):
            self.assertEqual(self.ask("/api/first-steps", body)[0], 400)
        self.assertEqual(self.saved(), "open")

    def test_from_another_device(self):
        self.game()
        first_steps.show(True)
        self.steam = dict(STEAM, pending=["Notes"], can_restart=True)
        with patch.object(FrameLoadApiHandler, "client_is_local", lambda handler: False):
            self.assertEqual(self.ask("/api/first-steps")[0], 401)
            with patch.object(FrameLoadApiHandler, "authorized", lambda handler: True):
                steps = {s["id"]: s for s in self.ask("/api/first-steps")[1]["steps"]}
        self.assertFalse(steps["steam"]["restart"])


if __name__ == "__main__":
    unittest.main()
