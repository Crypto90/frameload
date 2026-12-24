import json
import os
import shutil
import sys
import tempfile
import unittest
import zipfile
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import tests  # noqa: F401 - first: a throwaway home folder and no network

from frameload.installer import apk_analysis, porting  # noqa: E402
from frameload.installer.lepton_quest import LAUNCH_SCRIPT_TEMPLATE, REFRESH_RATE_LINE  # noqa: E402
from frameload.manager import sessions  # noqa: E402
from frameload.manager.tuning import TuningManager  # noqa: E402
from frameload.system import steamvr_settings  # noqa: E402

PKG = "games.b4t.epicrollercoasters.oculus"


def apk(path, loader=None, framebridge=True):
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("AndroidManifest.xml", b"")
        if loader is not None:
            zf.writestr("lib/arm64-v8a/libopenxr_loader.so", loader)
        if framebridge:
            zf.writestr("lib/arm64-v8a/libframe_settings.so", b"\0")
    return path


class FakeVR:
    def __init__(self):
        self.calls, self.closed = [], False

    def set_refresh_rate(self, appid, rate):
        self.calls.append((appid, rate))

    def close(self):
        self.closed = True


class TestHeadsetIdentity(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_reads_the_name_ovrports_dispatcher_answers(self):
        old = apk(os.path.join(self.tmp, "a.apk"), b"\x7fELF...Oculus Quest2\0...")
        new = apk(os.path.join(self.tmp, "b.apk"), b"\x7fELF...Meta Quest 3\0\0...")
        s = apk(os.path.join(self.tmp, "c.apk"), b"\x7fELF...Meta Quest 3S\0...")
        self.assertEqual(apk_analysis.headset_identity(old), "quest2")
        self.assertEqual(apk_analysis.headset_identity(new), "quest3")
        self.assertEqual(apk_analysis.headset_identity(s), "quest3s")
        self.assertEqual(apk_analysis.headset_identity(apk(os.path.join(self.tmp, "d.apk"), b"\x7fELF")), "unknown")
        # Not ported (no FrameBridge) or a native OpenXR app: SteamVR answers for itself.
        self.assertEqual(apk_analysis.headset_identity(apk(os.path.join(self.tmp, "e.apk"), b"Oculus Quest2\0",
                                                            framebridge=False)), "")
        self.assertEqual(apk_analysis.headset_identity(apk(os.path.join(self.tmp, "f.apk"))), "")

    def test_quest2_games_are_ported_again_once_per_frameport(self):
        games = [{"package": PKG, "is_running": False}, {"package": "com.other.game", "is_running": False}]
        deps = {
            PKG: {"package": PKG, "title": "Epic Roller Coasters", "kind": "quest", "installed_by": "frameload",
                  "framebridge": True, "headset": "quest2"},
            "com.other.game": {"package": "com.other.game", "kind": "quest", "installed_by": "frameload",
                               "framebridge": True, "headset": "quest3"},
        }
        with patch("frameload.manager.installed.InstalledManager.list_installed", return_value=games), \
                patch("frameload.manager.installed.InstalledManager.get_game", side_effect=lambda p: deps.get(p)):
            self.assertEqual([g["package"] for g in porting.quest2_games("1.4.0")], [PKG])
            self.assertEqual(porting.quest2_games("1.3.0"), [])  # no headset_model patch yet
            deps[PKG]["identity_ported_with"] = "1.4.0"
            self.assertEqual(porting.quest2_games("1.4.0"), [])
            self.assertEqual(len(porting.quest2_games("1.4.1.dev714")), 1)  # a newer FramePort tries once more
            deps[PKG]["installed_by"] = "frameport"
            self.assertEqual(porting.quest2_games("1.5.0"), [])  # FramePort's own installs are its business

    def test_no_port_starts_while_a_game_runs(self):
        games = [{"package": PKG, "is_running": True}]
        dep = {"package": PKG, "title": "Epic Roller Coasters", "kind": "quest", "installed_by": "frameload",
               "framebridge": True, "headset": "quest2"}
        logged = []
        with patch("frameload.manager.installed.InstalledManager.list_installed", return_value=games), \
                patch("frameload.manager.installed.InstalledManager.get_game", return_value=dep), \
                patch.object(porting, "port_installed_game") as port:
            self.assertEqual(porting.port_as_quest3(logged.append, "1.4.0"), [])
        port.assert_not_called()
        self.assertIn("running", logged[0])


class TestOldAdapter(unittest.TestCase):
    """Games ported with FrameLoad's own build of FramePort 1.4.0's adapter, now that FramePort's has the fix itself."""

    OURS = b"\x7fELF wait_balance: a waited frame was not begun within 500 ms; began and ended it empty"
    FRAMEPORTS = b"\x7fELF wait_balance: ended the frame the game never began"

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.deps, self.records, self.builds = {}, {}, {"1.4.0": {"tag": "framebridge-1.4.0-p2"}}
        installed = "frameload.manager.installed.InstalledManager."
        for p in (patch(installed + "list_installed", side_effect=lambda: [{"package": p, "is_running": False} for p in self.deps]),
                  patch(installed + "get_game", side_effect=lambda p: dict(self.deps[p])),
                  patch.object(porting, "_set_flags", side_effect=lambda p, **flags: self.deps[p].update(flags)),
                  patch.object(sessions, "last_record", side_effect=self.records.get),
                  patch("frameload.installer.framebridge_patch.find_build", side_effect=self.builds.get)):
            p.start()
            self.addCleanup(p.stop)

    def game(self, package, adapter, engine="Unreal", **record):
        base = os.path.join(self.tmp, package)
        os.makedirs(os.path.join(base, "lepton-app"))
        with zipfile.ZipFile(os.path.join(base, "lepton-app", "game.apk"), "w") as zf:
            zf.writestr("lib/arm64-v8a/libopenxr_loader_generic.so", adapter)
        self.deps[package] = {"package": package, "title": package, "kind": "quest", "installed_by": "frameload",
                              "framebridge": True, "base": base, "engine": engine}
        if record:
            self.records[package] = {"duration": 300, "frames": {"drew": True}, "outcome": "quit", **record}

    CRASH = {"outcome": "crashed", "signal": "SIGSEGV"}
    BLACK = {"frames": {"drew": False}}

    def test_only_games_the_old_adapter_may_harm_are_ported_again_by_themselves(self):
        self.game("a.crashes", self.OURS, **self.CRASH)
        self.game("b.runs", self.OURS, outcome="quit")
        self.game("c.unity.crash", self.OURS, engine="Unity", **self.CRASH)
        self.game("d.black", self.OURS, **self.BLACK)
        self.game("e.new.crash", self.FRAMEPORTS, **self.CRASH)
        self.game("f.new.black", self.FRAMEPORTS, **self.BLACK)
        self.game("g.unpatched.black", b"\x7fELF", **self.BLACK)
        self.game("h.stopped.while.loading", b"\x7fELF", duration=20, **self.BLACK)
        self.game("i.nobody.watched", b"\x7fELF", frames={"drew": None})
        self.game("co.yomune.gargantua", self.OURS, **self.CRASH)  # runs with it, never tried without
        self.game("j.never.played", self.OURS)

        # FramePort 1.4.0: as before, only what never drew and has no patch, once per build.
        self.assertEqual(porting.note_old_adapters("1.4.0"), [])
        self.assertEqual([g["package"] for g in porting.stuck_games("1.4.0")], ["g.unpatched.black"])
        self.assertEqual(porting.stuck_games("1.3.0"), [])

        marked = ["a.crashes", "b.runs", "c.unity.crash", "d.black", "co.yomune.gargantua", "j.never.played"]
        self.assertEqual(porting.note_old_adapters("1.4.2"), marked)  # their pages offer Port Again
        self.assertFalse(self.deps["e.new.crash"]["old_adapter"])
        with patch("frameload.installer.framebridge_patch.has_patch", side_effect=AssertionError("read again")):
            self.assertEqual(porting.note_old_adapters("1.4.2"), marked)
        found = porting.stuck_games("1.4.2")
        self.assertEqual([g["package"] for g in found], ["a.crashes", "d.black", "g.unpatched.black"])
        self.assertEqual({g["tag"] for g in found}, {"frameport-1.4.2"})
        with patch.object(porting, "port_installed_game", side_effect=porting.PortingError("no")) as port:
            porting.port_with_patch(lambda line: None, "1.4.2")
            self.assertEqual(port.call_count, 3)
        self.assertEqual(porting.stuck_games("1.4.2"), [])  # once, whatever came of it
        self.assertEqual(len(porting.stuck_games("1.4.3")), 3)

    def test_a_game_whose_files_are_on_a_card_that_is_out_is_judged_once_it_is_back(self):
        self.game("a.crashes", self.OURS, **self.CRASH)
        files = os.path.join(self.tmp, "a.crashes")
        os.rename(files, files + ".out")
        self.assertEqual(porting.note_old_adapters("1.4.2"), [])
        self.assertEqual(porting.quest2_games("1.4.2"), [])
        os.rename(files + ".out", files)
        apk(os.path.join(files, "lepton-app", "game.apk"), b"Oculus Quest2\0")
        with zipfile.ZipFile(os.path.join(files, "lepton-app", "game.apk"), "a") as zf:
            zf.writestr("lib/arm64-v8a/libopenxr_loader_generic.so", self.OURS)
        self.assertEqual(porting.note_old_adapters("1.4.2"), ["a.crashes"])
        self.assertEqual([g["package"] for g in porting.quest2_games("1.4.2")], ["a.crashes"])


class TestRefreshRate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_launch_sh_asks_steamvr_before_lepton_starts(self):
        text = LAUNCH_SCRIPT_TEMPLATE
        self.assertLess(text.index("{refresh_rate}"), text.index('setsid "$lepton" start'))
        self.assertGreater(text.index("{refresh_rate}"), text.index("export SteamAppId="))
        self.assertIn("timeout 10s", REFRESH_RATE_LINE)
        self.assertIn('"$SteamAppId"', REFRESH_RATE_LINE)

    def test_sets_and_clears_only_its_own_key(self):
        vr = FakeVR()
        self.assertIn("nothing", steamvr_settings.apply(self.tmp, 3677036329, opener=lambda: vr))
        steamvr_settings.write_rate(self.tmp, 0)
        self.assertIn("left alone", steamvr_settings.apply(self.tmp, 3677036329, opener=lambda: vr))
        self.assertEqual(vr.calls, [])  # a rate the player set in SteamVR themselves stays
        steamvr_settings.write_rate(self.tmp, 90)
        self.assertIn("90 Hz", steamvr_settings.apply(self.tmp, 3677036329, opener=lambda: vr))
        steamvr_settings.write_rate(self.tmp, 0)
        self.assertIn("removed", steamvr_settings.apply(self.tmp, 3677036329, opener=lambda: vr))
        self.assertEqual(vr.calls, [(3677036329, 90.0), (3677036329, 0.0)])
        self.assertTrue(vr.closed)
        steamvr_settings.write_rate(self.tmp, 120)
        self.assertIn("not running", steamvr_settings.apply(self.tmp, 1, opener=lambda: None))

    def test_players_rate_wins_over_the_games(self):
        self.assertEqual(TuningManager.display_rate({"refresh_rate": 120}, {"game_refresh_rate": 90}), 120)
        self.assertEqual(TuningManager.display_rate({"refresh_rate": 0}, {"game_refresh_rate": 90}), 90)
        self.assertEqual(TuningManager.display_rate({"refresh_rate": 0}, {}), 0)
        # The default under System is a floor: a game that asks for more gets more.
        self.assertEqual(TuningManager.display_rate({"refresh_rate": 90}, {"game_refresh_rate": 120}), 120)
        self.assertEqual(TuningManager.display_rate({"refresh_rate": 90}, {}), 90)

    def test_the_rate_a_game_asked_for_is_kept_for_its_next_start(self):
        lines = ["10-28 19:38:52.307  1212  1236 I FrameBridge: refresh rate: app asked for 90.0 Hz, "
                 "requested 90.0 Hz: result -1000101000",
                 "10-28 19:38:55.442  1212  1236 I FrameBridge: refresh rate: app asked for 72.0 Hz, "
                 "requested 72.0 Hz: result 0"]
        dep = {"package": PKG, "installed_by": "frameload", "anchor": self.tmp}
        with open(os.path.join(self.tmp, "deployment.json"), "w") as f:
            json.dump(dep, f)
        with patch.object(TuningManager, "apply_tuning_to_game") as apply_tuning, \
                patch("frameload.manager.installed.InstalledManager.get_game", return_value=dict(dep)):
            self.assertEqual(sessions.learn_refresh_rate(PKG, dep, lines), 90)
            apply_tuning.assert_called_once()
            with open(os.path.join(self.tmp, "deployment.json")) as f:
                self.assertEqual(json.load(f)["game_refresh_rate"], 90)
            self.assertEqual(sessions.learn_refresh_rate(PKG, dep, lines), 90)
            apply_tuning.assert_called_once()  # unchanged: nothing rewritten
        self.assertEqual(sessions.learn_refresh_rate(PKG, {"package": PKG}, ["no request"]), 0)
        self.assertEqual(steamvr_settings.snap_rate(89.9), 90)
        self.assertEqual(steamvr_settings.snap_rate(119.88), 120)


if __name__ == "__main__":
    unittest.main()
