"""Porting through FramePort's command line, migration of old installs, and the self-test."""
from __future__ import annotations
import tests  # noqa: F401 - first: a throwaway home folder and no network

import http.client
import errno
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from axml_builder import manifest, write_apk  # noqa: E402

from frameload.installer import porting  # noqa: E402
from frameload.installer.lepton_quest import LeptonInstaller  # noqa: E402
from frameload.manager import migrate  # noqa: E402
from frameload.manager.installed import InstalledManager  # noqa: E402
from frameload.manager.tuning import DEFAULTS, TuningManager  # noqa: E402
from frameload.system import doctor  # noqa: E402

VR = "com.oculus.intent.category.VR"
INFO = "android.intent.category.INFO"
FAKE_CLI = [sys.executable, os.path.join(HERE, "fake_frameport.py")]


def read_text(path):
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def write_text(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def edit_json(path, change):
    data = json.loads(read_text(path))
    change(data)
    write_text(path, json.dumps(data))


class LibraryTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.anchor_root = os.path.join(self.tmp, "quest-frame")

        def get_game(package_name):
            path = os.path.join(self.anchor_root, package_name, "deployment.json")
            if not os.path.isfile(path):
                return None
            with open(path, "r", encoding="utf-8") as f:
                dep = json.load(f)
            dep.setdefault("anchor", os.path.dirname(path))
            dep.setdefault("base", os.path.dirname(path))
            return dep

        def list_installed():
            games = []
            if os.path.isdir(self.anchor_root):
                for name in sorted(os.listdir(self.anchor_root)):
                    dep = get_game(name)
                    if dep:
                        dep["apk_present"] = os.path.isfile(os.path.join(dep["base"], "lepton-app", "game.apk"))
                        dep["is_running"] = name in self.running
                        games.append(dep)
            return games

        self.running = set()
        for p in (
            patch.object(InstalledManager, "get_game", side_effect=get_game),
            patch.object(InstalledManager, "list_installed", side_effect=list_installed),
            patch.object(TuningManager, "get_global_tuning", side_effect=lambda: DEFAULTS.copy()),
            patch("frameload.installer.lepton_quest.register_game_in_steam", return_value={"success": True}),
            patch.object(porting, "FRAMEPORT_HOME", os.path.join(self.tmp, "fp-home")),
            patch.object(porting, "STAGING_DIR", os.path.join(self.tmp, "stage")),
            patch.object(porting, "OUTPUT_DIR", os.path.join(self.tmp, "out")),
            patch.object(porting, "find_cli", return_value=FAKE_CLI),
        ):
            p.start()
            self.addCleanup(p.stop)

    def install_unported(self, package="com.studio.questgame"):
        apk = write_apk(os.path.join(self.tmp, f"{package}.apk"),
                        manifest_node=manifest(package, categories=("android.intent.category.LAUNCHER", VR)),
                        libs=["libOVRPlugin.so", "libunity.so"])
        return LeptonInstaller.install_quest_game(package_name=package, title="Quest Game", apk_path=apk,
                                                  target_anchor=self.anchor_root)

    def path(self, package, *parts):
        return os.path.join(self.anchor_root, package, *parts)


class TestPorting(LibraryTestCase):
    def test_status_and_setup(self):
        before = porting.status()
        self.assertTrue(before["installed"])
        self.assertEqual(before["version"], "9.9.9")
        self.assertFalse(before["tools_ready"])
        lines = []
        after = porting.setup(lines.append)
        self.assertTrue(after["tools_ready"])  # the optional Revive tool does not count
        self.assertTrue(any("tools install" in line for line in lines))

    def test_port_installed_game_replaces_apk_and_keeps_the_original(self):
        pkg = "com.studio.questgame"
        res = self.install_unported(pkg)
        self.assertEqual(res["compat"]["level"], "needs_port")
        TuningManager.save_game_tuning(pkg, {"scale": 1.2})
        obb = self.path(pkg, "lepton-app", "obb", "main.1.obb")
        with open(obb, "wb") as f:
            f.write(b"obb")

        lines = []
        result = porting.port_installed_game(pkg, lines.append)

        self.assertTrue(result["framebridge"])
        self.assertEqual(result["compat"]["level"], "ready")
        self.assertTrue(os.path.isfile(self.path(pkg, "unported.apk")))
        self.assertEqual([n for n in os.listdir(self.path(pkg, "lepton-app")) if n.endswith(".apk")], ["game.apk"])
        self.assertTrue(os.path.isfile(obb))
        # The setting made before porting now reaches the adapter.
        self.assertIn("scale=1.20", read_text(self.path(pkg, "settings.conf")))
        self.assertTrue(any(line.startswith(f"{pkg}: OK ->") for line in lines))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "stage", pkg)))

        # Porting again starts from the kept original, not from the already ported build.
        again = porting.port_installed_game(pkg, lines.append)
        self.assertTrue(again["framebridge"])

    def test_failed_build_leaves_the_game_untouched(self):
        pkg = "com.studio.failing"
        self.install_unported(pkg)
        before = os.path.getsize(self.path(pkg, "lepton-app", "game.apk"))
        with patch.dict(os.environ, {"FAKE_FRAMEPORT_FAIL": "1"}):
            with self.assertRaises(porting.PortingError):
                porting.port_installed_game(pkg, lambda line: None)
        self.assertEqual(os.path.getsize(self.path(pkg, "lepton-app", "game.apk")), before)
        self.assertFalse(os.path.exists(self.path(pkg, "unported.apk")))

    def test_build_without_adapter_is_rejected(self):
        pkg = "com.studio.noadapter"
        self.install_unported(pkg)
        with patch.dict(os.environ, {"FAKE_FRAMEPORT_NO_ADAPTER": "1"}):
            with self.assertRaises(porting.PortingError):
                porting.port_installed_game(pkg, lambda line: None)

    def test_refuses_games_that_are_not_installed_quest_games(self):
        with self.assertRaises(porting.PortingError):
            porting.port_installed_game("com.not.installed", lambda line: None)

    def test_job_progress_follows_the_real_steps(self):
        job = {"kind": "port", "step": 0, "progress": 0.0, "ceiling": 4.0}
        seen = []
        for line in ("$ frameport scan /tmp/stage/com.game", "com.game  Test Game  suggested  heuristics",
                     "$ frameport build com.game --outdir /tmp/out --verbose", "  step: overport", "  step: adapter",
                     "com.game: OK -> /tmp/out/com.game.apk", "Installing the ported build...", "Done: Ready for Steam Frame"):
            porting.track_progress(job, line)
            seen.append((job["step"], int(job["progress"])))
        self.assertEqual([s for s, _ in seen], [0, 0, 1, 1, 1, 2, 3, 3])
        self.assertEqual([p for _, p in seen][0], 6)
        self.assertEqual(seen[-1], (3, 100))
        self.assertTrue(all(a[1] <= b[1] for a, b in zip(seen, seen[1:])), seen)  # never moves backwards

        quiet = {"kind": "port", "step": 1, "progress": 20.0, "ceiling": 82.0}
        for _ in range(2000):  # a long conversion with lots of output stops short of the next step
            porting.track_progress(quiet, "  converting...")
        self.assertEqual(quiet["progress"], 82.0)

    def test_a_long_queue_forgets_no_job_that_is_not_done(self):
        porting.PortingJobs._jobs.clear()
        self.addCleanup(porting.PortingJobs._jobs.clear)
        go_on = threading.Event()
        self.addCleanup(go_on.set)
        ids = [porting.PortingJobs.start("port", lambda log: go_on.wait(20), package=f"x.y{n}", queue=True)["id"] for n in range(15)]
        self.assertEqual([i for i in ids if not porting.PortingJobs.get(i)], [])
        self.assertEqual(porting.PortingJobs.active_id(), next(i for i in ids if porting.PortingJobs.get(i)["status"] == "running"))
        go_on.set()
        deadline = time.time() + 10
        while porting.PortingJobs.active() and time.time() < deadline:
            time.sleep(0.02)
        porting.PortingJobs.start("port", lambda log: None, package="x.z", queue=True)
        self.assertLessEqual(len(porting.PortingJobs._jobs), 11)  # the ended ones do go

    def test_jobs_run_in_background_and_one_at_a_time(self):
        pkg = "com.studio.job"
        self.install_unported(pkg)
        porting.PortingJobs._jobs.clear()
        job = porting.PortingJobs.start("port", lambda log: porting.port_installed_game(pkg, log), package=pkg)
        with self.assertRaises(porting.PortingError):
            porting.PortingJobs.start("setup", porting.setup)
        for _ in range(200):
            current = porting.PortingJobs.get(job["id"])
            if current["status"] != "running":
                break
            time.sleep(0.05)
        self.assertEqual(current["status"], "done", current)
        self.assertEqual(current["result"]["package"], pkg)
        self.assertEqual((current["progress"], current["step"]), (100, 3))
        self.assertEqual(len(current["steps"]), 4)
        self.assertTrue(current["log"])
        self.assertIsNone(porting.PortingJobs.active())

        failing = porting.PortingJobs.start("port", lambda log: porting.port_installed_game("nope", log))
        for _ in range(200):
            current = porting.PortingJobs.get(failing["id"])
            if current["status"] != "running":
                break
            time.sleep(0.05)
        self.assertEqual(current["status"], "error")
        self.assertIn("not an installed Quest game", current["error"])


class TestTimeLimit(unittest.TestCase):
    @unittest.skipUnless(shutil.which("bash"), "needs bash")
    def test_what_the_command_started_ends_with_it(self):
        """FramePort starts Java. One that hangs kept every other game from being ported until FrameLoad was restarted."""
        lines, begin = [], time.monotonic()
        code, out = porting._run(["bash", "-c", "sleep 20 & echo $!; wait"], lines.append, 1)
        self.assertLess(time.monotonic() - begin, 10)
        self.assertNotEqual(code, 0)
        for _ in range(50):
            try:
                with open(f"/proc/{int(out)}/stat", encoding="utf-8") as f:
                    if ") Z " in f.read():
                        break
            except OSError:
                break
            time.sleep(0.1)
        else:
            self.fail("it still runs")


class TestInstallWithoutCompiler(unittest.TestCase):
    """SteamOS has no C compiler, and one FramePort dependency has no ready-made ARM64 package."""

    def test_second_attempt_skips_only_the_dependency_that_needs_a_compiler(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        calls = []

        def fake_run(cmd, log, timeout):
            calls.append(cmd)
            return 0, ""

        class Listing:
            stdout = "\n".join(["flet>=1.0", "UnityPy>=1.20", "PyYAML>=6.0", "typer>=0.12", 'pytest>=8; extra == "dev"'])
            stderr = ""

        lines = []
        marker = os.path.join(tmp, "limited.txt")
        with patch.object(porting, "_run", side_effect=fake_run), patch.object(porting, "LIMITED_MARKER", marker):
            with patch.object(porting.subprocess, "run", return_value=Listing()):
                code, _ = porting._install_without_optional(["pip", "install"], "python", "frameport.whl", lines.append)
        self.assertEqual(code, 0)
        self.assertEqual(calls[0], ["pip", "install", "--no-deps", "frameport.whl"])
        self.assertEqual(calls[1], ["pip", "install", "flet>=1.0", "PyYAML>=6.0", "typer>=0.12"])
        self.assertIn("UnityPy", read_text(marker))
        self.assertTrue(any("without" in line for line in lines))


class TestOldAdapterRepair(LibraryTestCase):
    """FrameLoad up to v1.6.0 could put FramePort 1.4.0's adapter back into a newer FramePort. The next port
    installs that FramePort again, once."""

    def setUp(self):
        super().setUp()
        self.runs, self.asked, self.code = [], [], 0
        real_run = porting._run
        self.old = patch("frameload.installer.framebridge_patch.has_old_adapter", return_value=True).start()
        self.addCleanup(patch.stopall)

        def run(cmd, log, timeout):
            if "pip" not in cmd:
                return real_run(cmd, log, timeout)
            self.runs.append(cmd)
            log("pip ran")
            return self.code, "pip says no" if self.code else ""

        def release_wheel(url):
            self.asked.append(url)
            if self.offline:
                raise self.offline
            return "v9.9.9", "https://example.org/frameport-9.9.9-py3-none-any.whl"

        self.offline = None
        for p in (patch.object(porting, "STATE_FILE", os.path.join(self.tmp, "porting_state.json")),
                  patch.object(porting, "_venv_cli", return_value=FAKE_CLI[0]),  # FrameLoad's own FramePort
                  patch.object(porting, "_run", side_effect=run),
                  patch.object(porting, "_release_wheel", side_effect=release_wheel),
                  patch("frameload.installer.framebridge_patch.ensure", return_value="")):
            p.start()
        self.install_unported("com.studio.game")

    def port(self):
        lines = []
        self.assertTrue(porting.port_installed_game("com.studio.game", lines.append)["framebridge"])
        return lines

    def test_installs_the_same_framePort_again_once(self):
        lines = self.port()
        self.assertEqual(self.asked, [porting.RELEASE_BY_VERSION.format(version="9.9.9")])
        self.assertEqual(self.runs[0][-3:], ["--force-reinstall", "--no-deps",
                                             "https://example.org/frameport-9.9.9-py3-none-any.whl"])
        self.assertLess(lines.index("pip ran"), next(i for i, line in enumerate(lines) if " scan " in line))
        self.port()  # still there (it should not be): never tried a second time for this FramePort
        self.assertEqual(len(self.runs), 1)
        self.assertEqual(len(self.asked), 1)

    def test_nothing_to_repair_asks_nobody(self):
        self.old.return_value = False
        self.port()
        self.assertEqual((self.runs, self.asked), ([], []))

    def test_without_network_or_when_pip_fails_the_game_is_ported_anyway_and_it_is_tried_again_later(self):
        self.offline = OSError("no network")
        self.assertTrue(any("no network" in line for line in self.port()))
        self.offline = None
        self.port()
        self.assertEqual((len(self.asked), len(self.runs)), (1, 0))  # not at every port
        state = json.loads(read_text(porting.STATE_FILE))
        state["adapter_repair"]["time"] -= porting.RETRY_SECONDS
        write_text(porting.STATE_FILE, json.dumps(state))
        self.code = 1
        self.assertTrue(any("pip says no" in line for line in self.port()))
        self.assertEqual((len(self.asked), len(self.runs)), (2, 1))

    def test_a_connection_cut_during_the_lookup_does_not_fail_the_port(self):
        self.offline = http.client.IncompleteRead(b'{"assets": [', 4988)  # no OSError, unlike a refused connection
        porting.port_and_record("com.studio.game", (lines := []).append)
        self.assertTrue(any("That did not work, so this game gets the old adapter" in line for line in lines), lines)
        game = InstalledManager.get_game("com.studio.game")
        self.assertEqual((game["framebridge"], bool(game.get("port_failed"))), (True, False))
        self.assertNotIn("done", json.loads(read_text(porting.STATE_FILE))["adapter_repair"])  # tried again later


class TestAutomaticPorting(LibraryTestCase):
    def wait(self, job):
        for _ in range(300):
            current = porting.PortingJobs.get(job["id"])
            if current["status"] in ("done", "error"):
                return current
            time.sleep(0.05)
        self.fail("job did not finish")

    def setUp(self):
        super().setUp()
        porting.PortingJobs._jobs.clear()
        for p in (patch.object(porting, "is_auto", return_value=True),
                  patch.object(porting, "auto_setup_enabled", return_value=True),
                  patch.object(porting, "STATE_FILE", os.path.join(self.tmp, "porting_state.json"))):
            p.start()
            self.addCleanup(p.stop)

    def test_ports_right_after_install_when_porting_is_set_up(self):
        porting.setup(lambda line: None)
        res = self.install_unported("com.studio.auto")
        outcome = porting.auto_port(res)
        self.assertTrue(outcome["needed"] and outcome["started"])
        self.assertEqual(self.wait(outcome["job"])["status"], "done")
        self.assertEqual(InstalledManager.get_game("com.studio.auto")["compat"]["level"], "ready")

    def test_two_installs_in_a_row_are_ported_one_after_the_other(self):
        porting.setup(lambda line: None)
        first = porting.auto_port(self.install_unported("com.studio.one"))
        second = porting.auto_port(self.install_unported("com.studio.two"))
        self.assertTrue(first["started"] and second["started"])
        self.assertEqual(self.wait(first["job"])["status"], "done")
        self.assertEqual(self.wait(second["job"])["status"], "done")
        for pkg in ("com.studio.one", "com.studio.two"):
            self.assertTrue(InstalledManager.get_game(pkg)["framebridge"])

    def test_first_quest_game_fetches_the_tools_by_itself_then_is_ported(self):
        res = self.install_unported("com.studio.first")
        outcome = porting.auto_port(res)
        self.assertEqual((outcome["needed"], outcome["started"], outcome["reason"]), (True, True, "setting_up"))
        self.assertEqual(outcome["job"]["kind"], "setup")
        done = self.wait(outcome["job"])
        self.assertEqual(done["status"], "done", done)
        self.assertEqual(done["result"]["ported"], ["com.studio.first"])
        self.assertEqual(InstalledManager.get_game("com.studio.first")["compat"]["level"], "ready")
        self.assertEqual(porting.pending_games(), [])
        self.assertIsNone(porting.ensure_ready())  # ready now: nothing left to do

    def test_with_automatic_download_off_the_game_waits_for_a_manual_setup(self):
        res = self.install_unported("com.studio.waiting")
        with patch.object(porting, "auto_setup_enabled", return_value=False):
            outcome = porting.auto_port(res)
        self.assertEqual((outcome["needed"], outcome["started"], outcome["reason"]), (True, False, "not_set_up"))
        self.assertEqual([g["package"] for g in porting.pending_games()], ["com.studio.waiting"])
        self.assertIsNone(porting.PortingJobs.active())

        # Finishing the setup by hand ports what was waiting.
        result = porting.setup_and_port_pending(lambda line: None)
        self.assertEqual(result["ported"], ["com.studio.waiting"])
        self.assertEqual(porting.pending_games(), [])

    def test_background_maintenance_sets_up_once_and_only_on_a_steam_frame(self):
        with patch("frameload.system.steamos.is_steam_frame", return_value=False):
            self.assertIsNone(porting.background_maintenance())  # never on a development PC
        with patch("frameload.system.steamos.is_steam_frame", return_value=True):
            with patch.object(porting, "auto_setup_enabled", return_value=False):
                self.assertIsNone(porting.background_maintenance())
            job = porting.background_maintenance()
            self.assertEqual(job["kind"], "setup")
            self.assertEqual(self.wait(job)["status"], "done")
            self.assertTrue(porting.status()["tools_ready"])
            self.assertIsNone(porting.background_maintenance())  # ready, and no update check due yet

    def test_failed_setup_is_not_retried_at_every_start(self):
        with patch("frameload.system.steamos.is_steam_frame", return_value=True), \
                patch.object(porting, "setup", side_effect=porting.PortingError("no network")):
            job = porting.background_maintenance()
            self.assertEqual(self.wait(job)["status"], "error")
            self.assertEqual(porting.PortingJobs.last_error("setup"), "no network")
            self.assertIsNone(porting.background_maintenance())  # waits before the next attempt
            for noted in (0, time.time() + 365 * 86400):  # long ago, or by a clock that was wrong
                porting._save_state(last_attempt=noted)
                job = porting.background_maintenance()
                self.assertIsNotNone(job, noted)
                self.wait(job)

    def test_newer_frameport_release_is_picked_up(self):
        porting.setup(lambda line: None)
        updated = []
        with patch("frameload.system.steamos.is_steam_frame", return_value=True), \
                patch.object(porting, "status", return_value={"installed": True, "tools_ready": True, "managed": True, "version": "9.9.9"}), \
                patch.object(porting, "update", side_effect=lambda log, wheel, version: updated.append((wheel, version)) or {}):
            with patch.object(porting, "latest_wheel", return_value=("v9.9.9", "https://example.org/same.whl")):
                self.assertIsNone(porting.background_maintenance())  # same version
            porting._save_state(last_update_check=0)
            with patch.object(porting, "latest_wheel", return_value=("v10.0.0", "https://example.org/new.whl")):
                job = porting.background_maintenance()
                self.assertEqual(job["kind"], "update")
                self.wait(job)
        self.assertEqual(updated, [("https://example.org/new.whl", "v10.0.0")])

    def test_a_frameport_without_the_loading_screen_fix_is_updated_soon(self):
        porting.setup(lambda line: None)
        porting._save_state(last_update_check=porting.time.time() - 7 * 3600)
        for version, checks in (("1.4.2", 0), ("1.4.0", 1)):
            with patch("frameload.system.steamos.is_steam_frame", return_value=True), \
                    patch.object(porting, "status", return_value={"installed": True, "tools_ready": True, "managed": True, "version": version}), \
                    patch.object(porting, "latest_wheel", side_effect=OSError("no network")) as latest:
                self.assertIsNone(porting.background_maintenance())
                self.assertEqual(latest.call_count, checks, version)

    def test_games_already_in_the_library_are_ported_in_the_background(self):
        porting.setup(lambda line: None)
        self.install_unported("com.studio.old")  # installed earlier, never flagged as waiting
        self.assertEqual([g["package"] for g in porting.pending_games()], ["com.studio.old"])
        with patch("frameload.system.steamos.is_steam_frame", return_value=True):
            job = porting.background_maintenance()
        self.assertEqual(job["kind"], "port")
        done = self.wait(job)
        self.assertEqual(done["result"], {"ported": ["com.studio.old"]})
        self.assertEqual(InstalledManager.get_game("com.studio.old")["compat"]["level"], "ready")

    def test_failed_port_is_remembered_and_not_repeated_until_asked_or_frameport_changes(self):
        porting.setup(lambda line: None)
        res = self.install_unported("com.studio.broken")
        with patch.dict(os.environ, {"FAKE_FRAMEPORT_FAIL": "1"}):
            job = porting.auto_port(res)["job"]
            self.assertEqual(self.wait(job)["status"], "error")
        dep = InstalledManager.get_game("com.studio.broken")
        self.assertTrue(dep["port_failed"])
        self.assertIn("could not patch", dep["port_error"])
        self.assertEqual(porting.pending_games(), [])  # not retried in the background
        outcome = porting.auto_port(dep)               # nor on every press of Launch
        self.assertEqual((outcome["started"], outcome["reason"]), (False, "failed"))

        self.assertEqual(porting.clear_failed_ports(), 1)  # what a FramePort update does
        self.assertEqual([g["package"] for g in porting.pending_games()], ["com.studio.broken"])

    def test_pressing_launch_twice_shows_the_same_port_job(self):
        porting.setup(lambda line: None)
        res = self.install_unported("com.studio.twice")
        first = porting.auto_port(res)
        second = porting.auto_port(InstalledManager.get_game("com.studio.twice") or res)
        if second.get("started"):  # still queued or running: the same job, not a second one
            self.assertEqual(second["job"]["id"], first["job"]["id"])
        self.wait(first["job"])

    def test_nothing_happens_for_games_that_do_not_need_it_or_when_switched_off(self):
        porting.setup(lambda line: None)
        apk = write_apk(os.path.join(self.tmp, "flat.apk"), manifest_node=manifest("org.example.flat"))
        flat = LeptonInstaller.install_quest_game(package_name="org.example.flat", title="Flat", apk_path=apk,
                                                  target_anchor=self.anchor_root)
        self.assertEqual(porting.auto_port(flat), {"needed": False, "started": False})

        res = self.install_unported("com.studio.manual")
        with patch.object(porting, "is_auto", return_value=False):
            outcome = porting.auto_port(res)
            self.assertEqual((outcome["started"], outcome["reason"]), (False, "disabled"))
            self.assertEqual(porting.setup_and_port_pending(lambda line: None).get("ported"), [])
        self.assertEqual(InstalledManager.get_game("com.studio.manual")["compat"]["level"], "needs_port")

    def test_switching_automatic_porting_off_stops_games_already_waiting(self):
        # Waiting for the tools while automatic porting was on, then the switch went off.
        with patch.object(porting, "auto_setup_enabled", return_value=False):
            waiting = porting.auto_port(self.install_unported("com.studio.waiting"))
        self.assertEqual(waiting["reason"], "not_set_up")
        with patch.object(porting, "is_auto", return_value=False), \
                patch.object(porting, "auto_setup_enabled", return_value=False):
            asked = porting.auto_port(self.install_unported("com.studio.asked"), requested=True)
            self.assertEqual(self.wait(asked["job"])["result"]["ported"], ["com.studio.asked"])
        self.assertEqual(InstalledManager.get_game("com.studio.waiting")["compat"]["level"], "needs_port")
        # Back on: it is ported with the next round.
        self.assertEqual(porting.setup_and_port_pending(lambda line: None)["ported"], ["com.studio.waiting"])

    def test_a_port_that_fails_inside_the_setup_is_reported_with_the_game(self):
        res = self.install_unported("com.studio.broken")
        with patch.object(porting, "port_installed_game", side_effect=porting.PortingError("FramePort failed")):
            done = self.wait(porting.auto_port(res, requested=True)["job"])
        self.assertEqual(done["status"], "done")  # the tools themselves were set up
        self.assertEqual(done["result"]["ported"], [])
        self.assertEqual([(f["package"], f["error"]) for f in done["result"]["failed"]], [("com.studio.broken", "FramePort failed")])

    def test_port_and_play_ports_with_the_automatic_switches_off(self):
        res = self.install_unported("com.studio.asked")
        with patch.object(porting, "is_auto", return_value=False),                 patch.object(porting, "auto_setup_enabled", return_value=False):
            # No tools yet: pressing Port & Play fetches them and then ports the game (the dashboard
            # starts it when the setup job reports it as ported).
            outcome = porting.auto_port(res, requested=True)
            self.assertEqual((outcome["started"], outcome["reason"]), (True, "setting_up"))
            done = self.wait(outcome["job"])
            self.assertEqual(done["status"], "done", done)
            self.assertEqual(done["result"]["ported"], ["com.studio.asked"])
        self.assertEqual(InstalledManager.get_game("com.studio.asked")["compat"]["level"], "ready")

        # Other games that need porting are still left alone while the switch is off.
        other = self.install_unported("com.studio.untouched")
        with patch.object(porting, "is_auto", return_value=False):
            self.assertEqual(porting.auto_port(other)["reason"], "disabled")
            self.assertEqual(porting.setup_and_port_pending(lambda line: None)["ported"], [])

    def test_launch_link_does_what_play_does(self):
        from frameload.manager.launcher import GameLauncher
        from frameload.system.protocol import ProtocolHandler
        porting.setup(lambda line: None)
        pkg = "com.studio.linked"
        self.install_unported(pkg)
        link = f"frameload://launch?package={pkg}"

        # Nobody pressed anything in FrameLoad: with automatic porting off, a link does not port.
        with patch.object(porting, "is_auto", return_value=False), patch.object(GameLauncher, "launch") as launch:
            res = ProtocolHandler.handle_url(link)
            self.assertEqual(res["result"]["porting"]["reason"], "disabled")
            self.assertIsNone(porting.PortingJobs.active())
            launch.assert_not_called()
        self.assertEqual(InstalledManager.get_game(pkg)["compat"]["level"], "needs_port")

        # With it on, the game is ported first, like Play does.
        with patch.object(GameLauncher, "launch") as launch:
            res = ProtocolHandler.handle_url(link)
            self.assertTrue(res["success"])
            self.assertFalse(res["result"]["launched"])
            self.assertTrue(res["result"]["porting"]["started"])
            launch.assert_not_called()
            self.assertEqual(self.wait(res["result"]["porting"]["job"])["status"], "done")
        self.assertEqual(InstalledManager.get_game(pkg)["compat"]["level"], "ready")

        # Ported: the next link starts it.
        with patch.object(GameLauncher, "launch", return_value={"success": True, "package": pkg}) as launch:
            self.assertTrue(ProtocolHandler.handle_url(link)["success"])
        launch.assert_called_once_with(pkg)

        # An app that cannot run on the Frame is refused with its reason.
        edit_json(self.path(pkg, "deployment.json"), lambda dep: dep.update(compat={"level": "blocked", "issues": [
            {"severity": "error", "code": "signature_check", "message": "It checks its own signature."}]}))
        with patch.object(GameLauncher, "launch") as launch:
            res = ProtocolHandler.handle_url(link)
        self.assertEqual((res["success"], res["error"]), (False, "It checks its own signature."))
        launch.assert_not_called()

        for bad in ("frameload://launch?package=com.not.installed", "frameload://launch?package=../../etc"):
            self.assertFalse(ProtocolHandler.handle_url(bad)["success"], bad)

    def test_confirmed_sideload_link_is_ported_like_a_dashboard_install(self):
        from frameload.installer.package_loader import PackageLoader
        from frameload.system.protocol import ProtocolHandler
        porting.setup(lambda line: None)
        source = os.path.join(self.tmp, "linked.apk")
        write_text(source, "apk")

        def confirm(pkg):
            link = ProtocolHandler.handle_url("frameload://sideload?path=" + urllib.parse.quote(source))
            with patch.object(PackageLoader, "install_source", side_effect=lambda **kw: self.install_unported(pkg)):
                return ProtocolHandler.confirm(link["pending_id"])["result"]["porting"]

        port = confirm("com.studio.sideloaded")
        self.assertTrue(port["started"])
        self.assertEqual(self.wait(port["job"])["status"], "done")
        self.assertEqual(InstalledManager.get_game("com.studio.sideloaded")["compat"]["level"], "ready")

        # With automatic porting off it waits for Port & Play, as after any other install.
        with patch.object(porting, "is_auto", return_value=False):
            self.assertEqual(confirm("com.studio.later")["reason"], "disabled")
        self.assertEqual(InstalledManager.get_game("com.studio.later")["compat"]["level"], "needs_port")


class TestPortAfterAnUpdate(LibraryTestCase):
    def test_an_updated_game_is_ported_from_its_new_version(self):
        """The untouched APK of the version before is still there then."""
        porting.setup(lambda line: None)
        pkg = "com.studio.updated"
        for version in (1, 2):
            apk = write_apk(os.path.join(self.tmp, f"{version}.apk"), manifest(pkg, version_code=version, categories=(VR,)),
                            libs=["libOVRPlugin.so", "libunity.so"])
            LeptonInstaller.install_quest_game(pkg, "Game", apk, target_anchor=self.anchor_root)
            for _ in range(2):  # the second time from the untouched APK that was kept
                porting.port_installed_game(pkg, lambda line: None)
                dep = InstalledManager.get_game(pkg)
                self.assertEqual((dep["version_code"], dep["framebridge"]), (str(version), True))
                with open(self.path(pkg, "unported.apk"), "rb") as kept, open(apk, "rb") as new:
                    self.assertEqual(kept.read(), new.read())


class TestMigration(LibraryTestCase):
    def make_legacy(self, pkg):
        self.install_unported(pkg)
        base = self.path(pkg)
        def legacy(dep):
            dep.pop("layout_version")
            dep["settings"] = {"spoof_profile": "quest3", "resolution_scale": 1.25}

        edit_json(os.path.join(base, "deployment.json"), legacy)
        nested = os.path.join(base, "lepton-app", "obb", pkg)
        os.makedirs(nested)
        write_text(os.path.join(nested, f"main.3.{pkg}.obb"), "obb")
        for rel in ("hand_tracking.json", "framebridge_hands.conf", "lepton-data/local.prop"):
            write_text(os.path.join(base, rel), "stale")
        write_text(os.path.join(base, "launch.sh"), "#!/bin/bash\nexport LEPTON_SPOOF_MODEL='Quest 3'\n")
        return base

    def test_old_install_is_brought_to_the_current_layout(self):
        pkg = "com.studio.legacy"
        base = self.make_legacy(pkg)
        report = migrate.migrate_installs()
        self.assertIn(pkg, report)
        self.assertTrue(os.path.isfile(os.path.join(base, "lepton-app", "obb", f"main.3.{pkg}.obb")))
        self.assertFalse(os.path.exists(os.path.join(base, "lepton-app", "obb", pkg)))
        for rel in ("hand_tracking.json", "framebridge_hands.conf", "lepton-data/local.prop"):
            self.assertFalse(os.path.exists(os.path.join(base, rel)), rel)
        launch = read_text(os.path.join(base, "launch.sh"))
        self.assertNotIn("LEPTON_SPOOF_MODEL", launch)
        self.assertIn("STEAM_COMPAT_INSTALL_PATH", launch)
        # Done once: a second start changes nothing.
        self.assertEqual(migrate.migrate_installs(), {})

    def test_running_games_and_other_tools_installs_are_skipped(self):
        running = "com.studio.running"
        base = self.make_legacy(running)
        self.running.add(running)

        foreign = "com.studio.frameport"
        other = self.make_legacy(foreign)
        edit_json(os.path.join(other, "deployment.json"), lambda dep: dep.update(installed_by="frameport"))

        self.assertEqual(migrate.migrate_installs(), {})
        self.assertTrue(os.path.isdir(os.path.join(base, "lepton-app", "obb", running)))
        self.assertIn("LEPTON_SPOOF_MODEL", read_text(os.path.join(other, "launch.sh")))

        self.running.clear()
        self.assertEqual(list(migrate.migrate_installs()), [running])


    def test_obb_left_in_the_extracted_release_is_moved_in(self):
        pkg = "com.studio.lostobb"
        base = self.make_legacy(pkg)
        shutil.rmtree(os.path.join(base, "lepton-app", "obb"))
        code = InstalledManager.get_game(pkg)["version_code"]
        data = os.path.join(self.tmp, "data")
        release = os.path.join(data, f"Lost OBB v{code}+1.0 -VRP", f"Lost OBB v{code}+1.0 -VRP")
        write_text(os.path.join(release, pkg, f"main.{code}.{pkg}.obb"), "obb")
        write_text(os.path.join(release, pkg, "Audio_en.obb"), "audio")
        write_text(os.path.join(release, f"{pkg}.apk"), "apk")
        other = os.path.join(data, "Lost OBB v1+0.1 -VRP", "Lost OBB v1+0.1 -VRP", pkg, "main.1.x.obb")
        write_text(other, "an older release")
        with patch.object(migrate, "DATA_DIR", data):
            report = migrate.migrate_installs()
        self.assertTrue(any("left behind" in c for c in report[pkg]), report)
        obb = os.path.join(base, "lepton-app", "obb")
        self.assertEqual(sorted(os.listdir(obb)), ["Audio_en.obb", f"main.{code}.{pkg}.obb"])
        self.assertFalse(os.path.exists(os.path.dirname(release)))
        self.assertTrue(os.path.isfile(other))

    def test_a_left_behind_install_txt_is_carried_out_once(self):
        pkg = "com.studio.script"
        base = self.make_legacy(pkg)
        code = InstalledManager.get_game(pkg)["version_code"]
        data = os.path.join(self.tmp, "data")
        release = os.path.join(data, f"Script v{code}+1 -JF", f"Script v{code}+1 -JF")
        write_text(os.path.join(release, f"{pkg}.apk"), "apk")
        write_text(os.path.join(release, "install.txt"), "adb install -g x.apk\nadb push source/game /sdcard/source/\n")
        write_text(os.path.join(release, "source", "game", "pak.vpk"), "data")
        with patch.object(migrate, "DATA_DIR", data):
            report = migrate.migrate_installs()
        self.assertTrue(any("install.txt" in c for c in report[pkg]), report)
        self.assertTrue(os.path.isfile(os.path.join(base, "lepton-data", "external", "source", "game", "pak.vpk")))
        self.assertFalse(os.path.exists(os.path.dirname(release)))  # nothing left the game needs

    def test_another_games_release_of_the_same_version_is_not_used(self):
        # Rick and Morty, PortalVR and Playroom are all version 1.
        mine, other = "com.studio.rick", "com.studio.portal"
        base = self.make_legacy(mine)
        code = InstalledManager.get_game(mine)["version_code"]
        data = os.path.join(self.tmp, "data")
        release = os.path.join(data, f"Portal v{code}+1 -JF", f"Portal v{code}+1 -JF")
        write_text(os.path.join(release, f"{other}.apk"), "apk")
        write_text(os.path.join(release, "install.txt"), "adb push source/portal /sdcard/source/\n")
        write_text(os.path.join(release, "source", "portal", "pak.vpk"), "data")
        with patch.object(migrate, "DATA_DIR", data):
            migrate.migrate_installs()
        self.assertFalse(os.path.exists(os.path.join(base, "lepton-data", "external", "source")))
        self.assertTrue(os.path.isfile(os.path.join(release, "source", "portal", "pak.vpk")))

    def test_data_placed_in_the_wrong_game_goes_to_the_one_its_script_names(self):
        wrong, owner = "com.studio.rick", "com.studio.portal"
        wrong_base, owner_base = self.make_legacy(wrong), self.make_legacy(owner)
        # What the first layout 9 left: the data and the record in the wrong game.
        write_text(os.path.join(wrong_base, "lepton-data", "external", "source", "portal", "pak.vpk"), "data")
        write_text(os.path.join(wrong_base, "install_txt.json"), json.dumps({
            "script": "x/install.txt", "failed": [], "permissions": [],
            "skipped": [f"adb shell pm uninstall {owner}", f'adb install -g -r "{owner}.apk"'],
            "done": ["extracted _bin.7z", "adb shell mkdir -p /sdcard/source", "adb push source/portal /sdcard/source/"]}))
        report = migrate.migrate_installs()
        self.assertTrue(any(owner in c for c in report[wrong]), report)
        self.assertTrue(os.path.isfile(os.path.join(owner_base, "lepton-data", "external", "source", "portal", "pak.vpk")))
        self.assertFalse(os.path.exists(os.path.join(wrong_base, "lepton-data", "external", "source")))
        self.assertFalse(os.path.exists(os.path.join(wrong_base, "install_txt.json")))
        self.assertEqual(json.loads(read_text(os.path.join(owner_base, "install_txt.json")))["package"], owner)

    def left_release(self, pkg, files, code):
        """A release an old version left in its data folder. Returns (data folder, the release's OBB folder)."""
        data = os.path.join(self.tmp, "data")
        folder = os.path.join(data, f"Left v{code}+1 -VRP", f"Left v{code}+1 -VRP", pkg)
        for name, text in files.items():
            write_text(os.path.join(folder, name), text)
        return data, folder

    def migrate(self, data):
        with patch.object(migrate, "DATA_DIR", data):
            return migrate.migrate_installs()

    def test_obb_already_in_place_is_left_alone(self):
        pkg = "com.studio.hasobb"
        base = self.make_legacy(pkg)
        code = InstalledManager.get_game(pkg)["version_code"]
        data, release = self.left_release(pkg, {f"main.3.{pkg}.obb": "another file than the player's"}, code)
        self.migrate(data)
        self.assertEqual(os.listdir(os.path.join(base, "lepton-app", "obb")), [f"main.3.{pkg}.obb"])
        self.assertEqual(read_text(os.path.join(base, "lepton-app", "obb", f"main.3.{pkg}.obb")), "obb")
        self.assertTrue(os.path.isfile(os.path.join(release, f"main.3.{pkg}.obb")))

    def test_restoring_obb_files_goes_on_after_it_was_cut_off(self):
        """As FrameLoad up to v1.6.1 left it on a card: marked as done, one file whole, one cut off, one missing."""
        pkg = "com.studio.cutoff"
        self.install_unported(pkg)
        edit_json(self.path(pkg, "deployment.json"), lambda dep: dep.update(layout_version=14))
        obb = self.path(pkg, "lepton-app", "obb")
        whole = {f"main.1.{pkg}.obb": "m" * 5000, f"patch.1.{pkg}.obb": "p" * 5000, os.path.join("files", "a.bin"): "a"}
        write_text(os.path.join(obb, f"main.1.{pkg}.obb"), whole[f"main.1.{pkg}.obb"])
        write_text(os.path.join(obb, f"patch.1.{pkg}.obb"), "p" * 1234)
        data, release = self.left_release(pkg, {n: d for n, d in whole.items() if not n.startswith("main")},
                                          InstalledManager.get_game(pkg)["version_code"])

        def found():
            return {os.path.relpath(os.path.join(root, n), obb): read_text(os.path.join(root, n))
                    for root, _, names in os.walk(obb) for n in names}

        # The card is another drive, and full now: nothing half-copied stays, and it is not marked as done.
        def across(src, dst):
            if os.path.dirname(src).startswith(release):
                raise OSError(errno.EXDEV, "Invalid cross-device link")
            return replace(src, dst)

        def full(src, dst):
            write_text(dst, "half")
            raise OSError(errno.ENOSPC, "No space left on device")
        replace, before = os.replace, found()
        with patch("os.replace", across), patch.object(migrate.shutil, "copy2", full):
            self.assertIn("No space left", self.migrate(data)[pkg][0])
        self.assertEqual(found(), before)
        self.assertEqual(InstalledManager.get_game(pkg)["layout_version"], 14)
        with patch("os.replace", across):
            self.assertIn("installed 2 OBB", self.migrate(data)[pkg][0])
        self.assertEqual(found(), whole)
        self.assertFalse(os.path.exists(os.path.dirname(release)))
        self.assertEqual(self.migrate(data), {})

    def test_a_second_copy_of_the_obb_files_goes(self):
        """What "adb push <package> /sdcard/Android/obb/<package>" of an install.txt left up to v1.6.1."""
        pkg = "com.studio.twice"
        base = self.make_legacy(pkg)
        obb = os.path.join(base, "lepton-app", "obb")
        for name, inside in ((f"main.3.{pkg}.obb", "obb"), ("mine.bin", "changed")):
            write_text(os.path.join(obb, name), "obb")
            write_text(os.path.join(obb, pkg, name), inside)
        self.migrate(self.tmp)
        self.assertEqual(sorted(os.listdir(obb)), [pkg, f"main.3.{pkg}.obb", "mine.bin"])
        self.assertEqual(os.listdir(os.path.join(obb, pkg)), ["mine.bin"])  # not the same: kept

    def test_the_version_comes_from_the_apk(self):
        """v1.2.x to v1.3.1 could not read a manifest and noted version 1 for every game."""
        pkg = "com.studio.wrongversion"
        self.install_unported(pkg)
        write_apk(self.path(pkg, "lepton-app", "game.apk"), manifest(pkg, version_code=57, categories=(VR,)))
        edit_json(self.path(pkg, "deployment.json"),
                  lambda dep: dep.update(layout_version=3, version_code="1", version_name="1.0", apk_size=1, engine="?"))
        shutil.rmtree(self.path(pkg, "lepton-app", "obb"))
        data, _ = self.left_release(pkg, {f"main.57.{pkg}.obb": "obb"}, "57")
        report = self.migrate(data)[pkg]
        dep = InstalledManager.get_game(pkg)
        self.assertEqual((dep["version_code"], dep["apk_size"]),
                         ("57", os.path.getsize(self.path(pkg, "lepton-app", "game.apk"))))
        self.assertNotEqual(dep["engine"], "?")
        self.assertTrue(any("(code 57)" in line for line in report), report)
        self.assertEqual(os.listdir(self.path(pkg, "lepton-app", "obb")), [f"main.57.{pkg}.obb"])  # its own release

    def test_obb_files_of_older_versions_go_only_where_it_is_certain(self):
        def migrated(code, names):
            pkg = f"com.studio.v{code}"
            write_apk(os.path.join(self.tmp, "v.apk"), manifest(pkg, version_code=code, categories=(VR,)))
            LeptonInstaller.install_quest_game(pkg, "Game", os.path.join(self.tmp, "v.apk"), target_anchor=self.anchor_root)
            edit_json(self.path(pkg, "deployment.json"), lambda dep: dep.update(layout_version=15))
            for name in names:
                write_text(self.path(pkg, "lepton-app", "obb", name.replace("PKG", pkg)), "obb")
            self.migrate(self.tmp)
            return sorted(n.replace(pkg, "PKG") for n in os.listdir(self.path(pkg, "lepton-app", "obb")))

        own = ["Audio_en.obb", "main.2.com.other.obb", "main.old.PKG.obb"]
        self.assertEqual(migrated(3, [*own, "main.1.PKG.obb", "main.2.PKG.obb", "main.3.PKG.obb", "patch.2.PKG.obb"]),
                         [*own[:2], "main.3.PKG.obb", own[2], "patch.2.PKG.obb"])
        # The version before was installed again, or the numbers are not the app's: which are used is not certain.
        for code, names in ((4, ["main.4.PKG.obb", "main.5.PKG.obb"]), (90, ["main.1.PKG.obb", "main.2.PKG.obb"])):
            self.assertEqual(migrated(code, names), names)

    def test_a_game_that_could_not_be_migrated_is_tried_again_and_named(self):
        pkg = "com.studio.full"
        base = self.make_legacy(pkg)
        with patch.object(LeptonInstaller, "write_launcher", side_effect=OSError(errno.ENOSPC, "No space left on device")):
            migrate.migrate_installs()
        self.assertIn("LEPTON_SPOOF_MODEL", read_text(os.path.join(base, "launch.sh")))
        games = {c["name"]: c for c in doctor.run_checks()["checks"]}["Installed games"]
        self.assertEqual(games["state"], "warn")
        self.assertIn("Quest Game ([Errno 28] No space left on device). Close them, check the free space", games["detail"])
        migrate.migrate_installs()  # the next start, with room again
        self.assertIn("STEAM_COMPAT_INSTALL_PATH", read_text(os.path.join(base, "launch.sh")))
        self.assertNotIn("up to date", {c["name"]: c for c in doctor.run_checks()["checks"]}["Installed games"]["detail"])


class TestDoctor(LibraryTestCase):
    def test_report_covers_every_assumption_and_flags_unported_games(self):
        self.install_unported("com.studio.questgame")
        report = doctor.run_checks()
        by_name = {c["name"]: c for c in report["checks"]}
        for name in ("Device", "Lepton", "podman", "Launcher tools", "Steam library", "Installed games",
                     "Quest porting (FramePort)", "Python", "Storage", "Cameras", "Hand tracking", "Dashboard address"):
            self.assertIn(name, by_name)
        self.assertEqual(by_name["Installed games"]["state"], "warn")
        self.assertIn("Quest Game", by_name["Installed games"]["detail"])
        self.assertIn("no camera hand tracking", by_name["Hand tracking"]["detail"])
        self.assertIn(report["state"], ("ok", "warn", "fail"))
        self.assertIn("on_frame", report)
        text = doctor.format_report(report)
        self.assertEqual(len(text.splitlines()), len(report["checks"]))

    def test_it_names_the_games_with_frameloads_own_older_adapter(self):
        def fixes(version, build, old=()):
            with patch.object(porting, "status", return_value={"installed": True, "tools_ready": True, "version": version, "limited": ""}), \
                    patch("frameload.installer.framebridge_patch.find_build", return_value=build), \
                    patch.object(porting, "note_old_adapters", return_value=list(old)):
                return next(c for c in doctor.run_checks()["checks"] if c["name"] == "FrameBridge fixes")
        self.assertIn("framebridge-1.4.0-p2", fixes("1.4.0", {"tag": "framebridge-1.4.0-p2"})["detail"])
        self.assertIn("updates it by itself", fixes("1.4.0", None)["detail"])
        check = fixes("1.4.2", None, ["Swords", "Moss"])
        self.assertEqual(check["state"], "ok")
        self.assertIn("Swords, Moss. If one crashes while it loads, press Port Again", check["detail"])


if __name__ == "__main__":
    unittest.main()
