import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import tests  # noqa: F401 - first: a throwaway home folder and no network

from frameload.manager import quality  # noqa: E402
from frameload.manager.tuning import DEFAULTS, TuningManager  # noqa: E402


def windows(*runs):
    """Pacing values: (fps, count) runs after two loading windows."""
    out = [20.0, 40.0]
    for fps, count in runs:
        out += [fps] * count
    return out


class TestAutomaticQuality(unittest.TestCase):
    def test_steady_with_headroom_goes_one_step_sharper_up_to_the_cap(self):
        new, why = quality.decide({}, windows((90.2, 30)), 0.31, "stopped_player", [], 90)
        self.assertEqual(new["scale"], 1.1)
        self.assertIn("90 Hz", why)
        new, _ = quality.decide({"scale": 1.3}, windows((90.2, 30)), 0.2, "quit", [], 90)
        self.assertEqual(new["scale"], 1.3)  # MAX_SCALE
        # A busy GPU, no GPU reading, too short a session or a crash: nothing goes up.
        for args in ((windows((90.2, 30)), 0.7, "quit"), (windows((90.2, 30)), None, "quit"),
                     (windows((90.2, 5)), 0.2, "quit"), (windows((90.2, 30)), 0.2, "crashed")):
            self.assertEqual(quality.decide({}, *args, [], 90)[1], "")

    def test_too_slow_steps_back_in_order(self):
        slow = windows((90.0, 10), (70.0, 20))  # two thirds of the time under 81 fps at 90 Hz
        new, why = quality.decide({"scale": 1.2}, slow, 0.9, "quit", [], 90)
        self.assertEqual(new["scale"], 1.1)  # first FrameLoad's own extra resolution
        new, why = quality.decide({"scale": 1.0}, slow, 0.9, "quit", [], 90)
        self.assertEqual((new.get("rate_cap"), new["scale"], why), (None, 1.0, ""))  # one bad evening changes nothing
        new, why = quality.decide(new, slow, 0.9, "quit", [], 90)
        self.assertEqual(new["rate_cap"], 72)  # the second in a row: then the refresh rate
        self.assertIn("72 Hz", why)
        slow = windows((72.0, 5), (55.0, 20))
        new, _ = quality.decide(new, slow, 0.9, "quit", [], 90)
        self.assertEqual(new["scale"], 0.9)  # then below 1.0x, down to MIN_SCALE
        self.assertEqual(quality.decide({"scale": 0.8, "rate_cap": 72, "slow": 5}, slow, 0.9, "quit", [], 90)[1], "")

    def play(self, auto, *sessions, own=(), asked=90):
        """Several sessions one after the other, each (windows, GPU share, how it ended)."""
        for fps, gpu, outcome in sessions:
            auto, _ = quality.decide(auto, fps, gpu, outcome, own, asked)
        return auto

    STEADY, SLOW = (windows((90.2, 30)), 0.3, "quit"), (windows((90.0, 10), (70.0, 20)), 0.9, "quit")
    STEADY72 = (windows((72.1, 30)), 0.3, "quit")

    def test_a_step_that_went_wrong_is_not_taken_again(self):
        auto = self.play({}, self.STEADY, self.STEADY)
        self.assertEqual(auto["scale"], 1.2)
        auto = self.play(auto, (windows((90.2, 30)), 0.3, "gpu_hang"))
        self.assertEqual(auto["scale"], 1.0)
        self.assertEqual(self.play(auto, *[self.STEADY] * 6)["scale"], 1.1)  # what ran, and never 1.2x again
        auto = self.play(auto, self.STEADY, (windows((90.2, 30)), 0.3, "crashed"), *[self.STEADY] * 6)
        self.assertEqual(auto["scale"], 1.0)
        auto = self.play({}, self.STEADY, self.STEADY, self.SLOW, *[self.STEADY] * 6)  # too slow at 1.2x is the same
        self.assertEqual(auto["scale"], 1.1)

    def test_two_bad_evenings_must_follow_each_other(self):
        self.assertFalse(self.play({"scale": 1.0, "ceiling": 1.0}, *[self.SLOW, self.STEADY] * 5).get("rate_cap"))

    def test_the_games_own_rate_comes_back(self):
        capped = self.play({"ceiling": 1.0}, self.SLOW, self.SLOW)
        self.assertEqual(capped["rate_cap"], 72)
        self.assertEqual(self.play(capped, *[self.STEADY72] * 2)["rate_cap"], 72)
        auto = self.play(capped, *[self.STEADY72] * 3)
        self.assertEqual((auto["rate_cap"], auto.get("scale", 1.0)), (0, 1.0))  # before any more resolution
        again = self.play(auto, self.SLOW, self.SLOW)
        self.assertEqual(again["rate_cap"], 72)
        self.assertEqual(self.play(again, *[self.STEADY72] * 5)["rate_cap"], 72)  # it takes longer now
        self.assertEqual(self.play(again, *[self.STEADY72] * 6)["rate_cap"], 0)
        self.assertEqual(self.play({"scale": 1.0, "rate_cap": 72, "note": "from v1.6.1"}, *[self.STEADY72] * 3)["rate_cap"], 0)
        # Not while the GPU has work enough at 72 Hz.
        self.assertEqual(self.play(capped, *[(windows((72.1, 30)), 0.7, "quit")] * 9)["rate_cap"], 72)

    def test_less_resolution_only_when_the_gpu_is_what_is_slow(self):
        capped = {"rate_cap": 72}
        for gpu in (0.3, None):  # the processor holds it up: blurry would not make it faster
            self.assertEqual(self.play(capped, *[(windows((72.0, 5), (55.0, 20)), gpu, "quit")] * 4).get("scale", 1.0), 1.0)
        self.assertEqual(self.play(capped, *[(windows((72.0, 5), (55.0, 20)), 0.6, "quit")] * 2)["scale"], 0.9)
        # FrameLoad's own extra resolution always goes back.
        self.assertEqual(self.play({"scale": 1.1}, (windows((72.0, 5), (55.0, 20)), 0.3, "quit"))["scale"], 1.0)

    def test_a_resolution_below_1x_does_not_flip_for_ever(self):
        """Held up by the processor as much as by the GPU: slow at 1.0x, steady at 0.9x with the GPU half idle."""
        slow, good = (windows((72.0, 5), (55.0, 20)), 0.6, "quit"), (windows((72.1, 30)), 0.45, "quit")
        auto, changes = {"rate_cap": 72}, []
        for number in range(120):
            auto, why = quality.decide(auto, *(good if auto.get("scale", 1.0) < 1.0 else slow), [], 90)
            if why:
                changes.append(number)
        self.assertLessEqual(len([n for n in changes if n >= 40]), 6)
        self.assertGreaterEqual(auto["scale"], 0.8)
        # Once was one bad week: three good sessions bring the resolution back.
        auto = self.play({"rate_cap": 72}, slow, slow)
        self.assertEqual(auto["scale"], 0.9)
        self.assertEqual([self.play(auto, *[good] * n)["scale"] for n in (2, 3)], [0.9, 1.0])
        self.assertEqual(self.play({"scale": 0.9, "note": "from v1.6.1"}, good)["scale"], 1.0)

    def test_a_game_that_draws_every_second_frame(self):
        half = windows((36.1, 30))  # space warp: 36 of 72 Hz by design
        for gpu in (0.3, 0.45, None):
            self.assertEqual({k: v for k, v in self.play({}, *[(half, gpu, "quit")] * 5, asked=72).items() if k not in ("slow", "steady")}, {})
        # The same picture, but its frames take 13 ms of the 11 it has: the GPU is what holds it up.
        self.assertEqual(self.play({}, *[(windows((45.0, 30)), 0.58, "quit")] * 2)["rate_cap"], 72)

    def test_a_resolution_for_all_games_is_the_players_choice(self):
        dep = {"package": "p", "is_vr": True, "framebridge": True, "installed_by": "frameload", "settings": {},
               "auto_quality": {"scale": 1.1, "rate_cap": 72, "note": "steady: resolution up to 1.1x"}, "game_refresh_rate": 90}
        lines = [f"FrameBridge: pacing: {fps} fps" for fps in windows((90.2, 30))]

        def update_dep(pkg, change):
            change(dep)
        for chosen in (1.3, 0.85):
            with patch.object(TuningManager, "recommended_settings", return_value={}), patch.object(quality, "enabled", return_value=True), \
                    patch.object(TuningManager, "get_global_tuning", side_effect=lambda: {**DEFAULTS, "scale": chosen}), \
                    patch.object(TuningManager, "update_dep", side_effect=update_dep), patch.object(TuningManager, "apply_tuning_to_game"):
                self.assertEqual(TuningManager.effective_settings(dep)["scale"], chosen)
                self.assertEqual(TuningManager.display_rate({"refresh_rate": 0}, dep), 72)  # the rate is still automatic
                self.assertEqual(quality.adjust("p", dep, lines, 0.2, "quit", 90), "")
                self.assertEqual(quality.adjust("p", dep, lines, 0.2, "crashed", 90), "")
                self.assertEqual(dep["auto_quality"]["scale"], 1.1)
                shown = quality.shown(dep)
                self.assertIsNone(shown["scale"])
                self.assertIn("you chose for all games", shown["note"])
        with patch.object(quality, "enabled", return_value=False):
            self.assertIsNone(quality.shown(dep))

    def test_the_players_own_settings_are_never_touched(self):
        slow = windows((90.0, 10), (70.0, 20))
        self.assertEqual(quality.decide({"scale": 1.0}, slow, 0.9, "quit", ["scale", "refresh_rate"], 90)[1], "")
        self.assertEqual(quality.decide({}, windows((90.2, 30)), 0.2, "quit", ["scale"], 90)[1], "")

    def test_a_hang_after_a_raise_goes_back_to_1x(self):
        new, why = quality.decide({"scale": 1.2}, [], None, "gpu_hang", [], 90)
        self.assertEqual(new["scale"], 1.0)
        self.assertIn("gpu_hang", why)

    def test_it_sits_under_the_games_own_settings_and_can_be_switched_off(self):
        dep = {"package": "p", "auto_quality": {"scale": 1.2, "rate_cap": 72}, "game_refresh_rate": 90,
               "settings": {}}
        with patch.object(TuningManager, "recommended_settings", return_value={}), \
                patch.object(quality, "enabled", return_value=True):
            self.assertEqual(TuningManager.effective_settings(dep)["scale"], 1.2)
            self.assertEqual(TuningManager.display_rate({"refresh_rate": 0}, dep), 72)
            # A default under System (90 Hz for every game) is capped like a rate the game asked for...
            self.assertEqual(TuningManager.display_rate({"refresh_rate": 90}, dep), 72)
            # ...the game's own Refresh rate is not.
            self.assertEqual(TuningManager.display_rate({"refresh_rate": 120}, dict(dep, settings={"refresh_rate": 120})), 120)
            dep["settings"] = {"scale": 1.0}
            self.assertEqual(TuningManager.effective_settings(dep)["scale"], 1.0)
        with patch.object(TuningManager, "recommended_settings", return_value={}), \
                patch.object(quality, "enabled", return_value=False):
            dep["settings"] = {}
            self.assertEqual(TuningManager.effective_settings(dep)["scale"], 1.0)
            self.assertEqual(TuningManager.display_rate({"refresh_rate": 0}, dep), 90)



class TestBackupBeforeChange(unittest.TestCase):
    def test_keeps_the_newest_three_automatic_backups_and_never_stops_an_install(self):
        import shutil
        import tempfile
        from frameload.manager import backup

        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        made = []

        def fake_backup(pkg, anchor="", **_):
            name = f"{pkg}_save_2026102{len(made)}_120000.tar.gz"
            open(os.path.join(tmp, name), "w").close()
            os.utime(os.path.join(tmp, name), (1e9 + 86400 * len(made),) * 2)  # long ago: the ones of the last days all stay
            made.append(name)
            return {"filename": name}

        manual = os.path.join(tmp, "p.game_save_20260101_000000.tar.gz")
        open(manual, "w").close()
        with patch.object(backup, "BACKUP_DIR", tmp), patch.object(backup, "AUTO_INDEX", os.path.join(tmp, "a.json")), \
                patch.object(backup.SaveBackupManager, "backup_saves", side_effect=fake_backup):
            for _ in range(5):
                backup.SaveBackupManager.backup_before_change("p.game")
        left = sorted(n for n in os.listdir(tmp) if n.endswith(".tar.gz"))
        self.assertEqual(left, sorted(made[-3:] + [os.path.basename(manual)]))  # a backup made by hand stays
        with patch.object(backup.SaveBackupManager, "backup_saves", side_effect=OSError("disk full")):
            self.assertIsNone(backup.SaveBackupManager.backup_before_change("p.game"))
        with patch.object(backup.SaveBackupManager, "backup_saves", side_effect=backup.NoSaveData("none")):
            self.assertIsNone(backup.SaveBackupManager.backup_before_change("p.game"))


if __name__ == "__main__":
    unittest.main()
