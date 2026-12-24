"""Stop, when podman does not answer: never "stopped" or "not running" about a game that may still run."""
from __future__ import annotations
import tests  # noqa: F401 - first: a throwaway home folder and no network

import json
import os
import subprocess
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_sessions import PKG, SessionCase  # noqa: E402

from frameload.manager import guard, launcher  # noqa: E402
from frameload.manager.guard import FreezeGuard  # noqa: E402
from frameload.manager.installed import InstalledManager  # noqa: E402
from frameload.manager.launcher import GameLauncher  # noqa: E402

NAME = "lepton-steamlaunch-4242"


class TestStopping(SessionCase):
    def setUp(self):
        super().setUp()
        self.running = {NAME}   # the containers podman would list
        self.held = True        # launch.sh holds the game's launch lock until its container is gone
        self.answers = True     # podman
        self.cgroup = ""        # the kernel's way to the container, "" when it is not known
        self.calls = []
        self.write("launch.sh", 'exec 9>>"$app_dir/.launch.lock"\n')

        def run(cmd, **kwargs):
            self.calls.append(cmd[1])
            if self.answers is False:
                raise subprocess.TimeoutExpired(cmd, 15)
            if self.answers == "error":
                return MagicMock(returncode=125, stdout="", stderr="Error: database is locked\n")
            if cmd[1] == "kill":
                self.end()
            return MagicMock(returncode=0, stdout="\n".join(self.running) if cmd[1] == "ps" else "", stderr="")

        def kill_cgroup(cgroup, wait=1.0):
            if cgroup:
                self.calls.append("cgroup")
                self.end()
            return bool(cgroup)

        self.list_installed = patch.object(InstalledManager, "list_installed", return_value=[dict(self.dep)])
        for p in (patch("subprocess.run", side_effect=run), patch("time.sleep"),
                  patch.object(guard, "running_games", side_effect=lambda games, proc="/proc": list(games) if self.held else []),
                  patch.object(guard, "installed_games", return_value=[{"package": PKG, "appid": 4242, "base": self.base}]),
                  self.list_installed,
                  patch.object(guard, "kill_cgroup", side_effect=kill_cgroup),
                  patch.object(FreezeGuard, "cgroup_of", side_effect=lambda pkg: self.cgroup),
                  patch.object(launcher.perf, "memory_tight", return_value=False)):
            p.start()
            self.addCleanup(p.stop)

    def end(self):
        self.running.clear()
        self.held = False

    def marker(self):
        return os.path.exists(os.path.join(self.tmp, "sessions", f"{PKG}.stop.json"))

    def test_a_game_that_may_still_run_is_never_called_stopped(self):
        for self.answers in (False, "error"):
            with self.subTest(podman=self.answers):
                res = GameLauncher.stop(PKG)
                self.assertEqual((res["success"], res["stopped"]), (False, False))
                self.assertIn("Press Stop again", res["error"])
                self.assertFalse(self.marker())  # its real end, later, is not this stop
                res = GameLauncher.stop_all()
                self.assertEqual((res["success"], res["stopped"], res["running"]), (False, 0, 1))
                self.assertFalse(self.marker())

    def test_a_silent_podman_is_not_asked_again_and_again(self):
        self.answers = False  # every question takes until its time limit: 15 to 30 s
        self.assertFalse(GameLauncher.stop(PKG)["success"])
        self.assertEqual(self.calls, ["ps", "kill"])

    def test_the_library_shows_a_running_game_also_while_podman_does_not_answer(self):
        self.list_installed.stop()  # the real one
        place = {"path": os.path.dirname(self.base), "device_id": "internal", "device_name": "Internal", "is_external": False}
        self.write("deployment.json", json.dumps(self.dep))
        with patch.object(InstalledManager, "get_all_anchor_dirs", return_value=[place]):
            for self.answers, self.held, runs in ((True, True, True), (False, True, True), ("error", True, True),
                                                  (False, False, False)):
                with self.subTest(podman=self.answers, held=self.held):
                    self.assertEqual([g["is_running"] for g in InstalledManager.list_installed()], [runs])

    def test_the_kernel_ends_it_when_podman_does_not_answer(self):
        self.answers, self.cgroup = False, "/x/libpod-1.scope"
        res = GameLauncher.stop(PKG)
        self.assertEqual((res["success"], res["stopped"]), (True, True))
        self.assertEqual(self.calls, ["ps", "cgroup"])  # and nobody waits for podman again
        self.assertTrue(self.marker())

    def test_the_launch_lock_tells_when_podman_does_not(self):
        self.answers, self.held = False, False
        self.assertEqual(GameLauncher.stop(PKG)["message"], "It is not running.")
        self.assertEqual(GameLauncher.stop_all(), {"success": True, "stopped": 0, "running": 0})
        self.assertEqual(GameLauncher.show(PKG)["error"], "Test Game is not running.")
        # A launcher of FramePort's takes no lock: then the game's own processes tell.
        with patch.object(launcher.perf, "app_runs", return_value=True):
            self.assertFalse(GameLauncher.stop(PKG)["success"])
            self.assertEqual(GameLauncher.stop_all()["running"], 1)
        with patch.dict(self.dep, kind="windows_flat"):  # that has no container: its own processes have told already
            self.assertEqual(GameLauncher.stop(PKG)["message"], "It is not running.")

    def test_podman_fails_only_while_it_kills(self):
        def run(cmd, **kwargs):
            if cmd[1] == "kill":
                self.answers = False
                raise subprocess.TimeoutExpired(cmd, 20)
            return real(cmd, **kwargs)
        real = subprocess.run
        with patch("subprocess.run", side_effect=run):
            self.assertFalse(GameLauncher.stop(PKG)["stopped"])
            self.answers, self.cgroup = True, "/x/libpod-1.scope"
            self.assertTrue(GameLauncher.stop(PKG)["stopped"])

    def test_logs_are_kept_first_unless_memory_is_short(self):
        self.assertTrue(GameLauncher.stop(PKG)["stopped"])
        self.assertEqual(self.calls[:4], ["ps", "exec", "exec", "kill"])
        for stop in (lambda: GameLauncher.stop(PKG), GameLauncher.stop_all):
            self.running.add(NAME)
            self.held, self.calls[:] = True, []
            with patch.object(launcher.perf, "memory_tight", return_value=True):
                self.assertEqual(int(stop()["stopped"]), 1)
            self.assertEqual(self.calls[:2], ["ps", "kill"])


if __name__ == "__main__":
    unittest.main()
