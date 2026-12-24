import io
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
import urllib.error
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import tests  # noqa: F401 - first: a throwaway home folder and no network

from frameload.manager import compat_reports  # noqa: E402

PKG = "com.VerticalRobot.RedMatter2"


class FakeConfig:
    def __init__(self, data=None):
        self.raw = data or {}

    def __getitem__(self, key):
        return self.raw.get(key, {})

    def __setitem__(self, key, value):
        self.raw[key] = value


class FakeResponse(io.BytesIO):
    headers = {"ETag": '"abc"'}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def record(**kw):
    base = {"package": PKG, "title": "Red Matter 2", "outcome": "stopped_player", "end": int(time.time()),
            "duration": 153, "frames": {"drew": True, "fps": 72.2}, "auto_fix": "", "kind": "vr",
            "lepton": "3.0.5 (rootfs 3.0.3)"}
    base.update(kw)
    return base


class TestCompatReports(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.config = FakeConfig()
        self.sent = []
        compat_reports._state.update(list=None, etag="", fetched=0.0, tried=0.0, fetching=False, last_report=None)

        def urlopen(request, timeout):
            self.sent.append(request)
            if request.get_method() == "POST":
                return FakeResponse(json.dumps({"ok": True, "rating": "working", "status": "working"}).encode())
            return FakeResponse(json.dumps({"games": {PKG: {
                "status": "working", "label": "Working", "note": "Foveation off.",
                "settings_text": ["Foveated rendering: Off"], "reports": 4, "url": "https://x/game"}}}).encode())

        for p in (patch.object(compat_reports.Config, "get", return_value=self.config),
                  patch.object(compat_reports, "_urlopen", side_effect=urlopen),
                  patch.object(compat_reports, "CACHE_FILE", os.path.join(self.tmp, "compat_list.json")),
                  patch.object(compat_reports, "UNSENT_FILE", os.path.join(self.tmp, "unsent.json"))):
            p.start()
            self.addCleanup(p.stop)

    def test_a_game_the_list_takes_no_reports_for(self):
        compat_reports.save_settings({"share": True})
        for code, said, never in ((403, "takes no reports for this game", "HTTP Error"), (500, "HTTP Error 500", "no reports")):
            answer = urllib.error.HTTPError("https://x", code, "No", {}, None)
            with patch.object(compat_reports, "_urlopen", side_effect=answer):
                self.assertIsNone(compat_reports.send(record(), {"package": PKG}))
            last = compat_reports.settings()["last_report"]
            self.assertEqual(last["package"], PKG)
            self.assertIn(said, last["error"])
            self.assertNotIn(never, last["error"])

    def test_what_a_session_is_rated(self):  # test_website.py compares the rule with the website's
        self.assertEqual(compat_reports.rating(record()), "working")
        self.assertEqual(compat_reports.rating(record(duration=40)), "partial")
        self.assertEqual(compat_reports.rating(record(auto_fix="foveation_off")), "partial")
        self.assertEqual(compat_reports.rating(record(outcome="gpu_hang", duration=38)), "broken")
        self.assertEqual(compat_reports.rating(record(outcome="gpu_hang", duration=90)), "partial")
        self.assertEqual(compat_reports.rating(record(outcome="start_failed", frames={})), "broken")
        self.assertEqual(compat_reports.rating(record(frames={"drew": False}, duration=600)), "partial")
        # The clock was put right meanwhile: a crash after two hours must not count as one after a second.
        self.assertFalse(compat_reports.says_something(record(outcome="crashed", duration=0)))
        self.assertTrue(compat_reports.says_something(record(outcome="crashed", duration=5)))

    def test_a_2d_app_can_work(self):
        app = {"kind": "2d", "frames": {"drew": None}, "outcome": "quit"}  # it reports no frames
        self.assertEqual(compat_reports.rating(record(**app)), "working")
        self.assertTrue(compat_reports.payload(record(**app, settings={}), {"package": PKG})["drew"])
        self.assertEqual(compat_reports.rating(record(**{**app, "outcome": "crashed"}, duration=20)), "broken")
        early = record(**{**app, "outcome": "closed_early"}, duration=5, settings={})
        self.assertEqual((compat_reports.rating(early), compat_reports.payload(early, {"package": PKG})["drew"]), ("broken", False))

    def test_what_says_nothing_about_the_game_is_not_sent(self):
        compat_reports.save_settings({"share": True})
        no, unknown = {"drew": False}, {"drew": None}
        for sent, session in (
                (False, record(frames=no, duration=30)),  # Stop while it was loading
                (True, record(frames=no, duration=90)),   # it never came out of its loading screen
                (False, record(frames=unknown, duration=3600, outcome="quit")),  # FrameLoad did not run
                (True, record(frames=unknown, duration=40, outcome="crashed")),
                (True, record(duration=30)),
                (False, record(kind="2d", frames=unknown, duration=60, outcome="quit")),
                (True, record(kind="2d", frames=unknown, duration=130, outcome="quit")),
                (True, record(kind="2d", frames=unknown, duration=5, outcome="closed_early")),
                (False, record(outcome="start_failed", frames=no, duration=3, cause="The game's files were not found")),
                (False, record(outcome="start_failed", frames=no, duration=0, cause="Game files missing at /run/media/deck/SD",
                               end_source=".launch_error")),
                (True, record(outcome="start_failed", frames=no, duration=3, cause="Android refused to install the APK")),
                (False, record(outcome="unknown", frames={}))):
            with self.subTest(session):
                self.sent.clear()
                compat_reports.send(dict(session, settings={}), {"package": PKG})
                self.assertEqual(len(self.sent), int(sent))

    def test_nothing_is_sent_until_the_player_shares(self):
        dep = {"package": PKG, "title": "Red Matter 2", "version_code": "75", "engine": "Unreal", "framebridge": True}
        self.assertIsNone(compat_reports.send(record(), dep))
        self.assertEqual(self.sent, [])
        compat_reports.save_settings({"share": True})
        with patch("frameload.manager.tuning.TuningManager.effective_settings",
                   return_value={"scale": 1.0, "refresh_rate": 0, "foveation": "off", "hand_input": "auto"}):
            answer = compat_reports.send(record(), dep)
        self.assertEqual(answer["rating"], "working")
        body = json.loads(self.sent[0].data)
        self.assertEqual((body["package"], body["outcome"], body["drew"], body["version_code"]),
                         (PKG, "stopped_player", True, "75"))
        self.assertEqual(body["settings"], {"scale": 1.0, "refresh_rate": 0, "foveation": "off"})
        # One random id per headset, kept.
        self.assertEqual(body["install_id"], self.config.raw["compat"]["install_id"])
        self.assertEqual(len(body["install_id"]), 36)
        self.assertNotIn("home", json.dumps(body).lower())

        # A hang's report names the settings the session hung with, not the fix FrameLoad applied afterwards.
        with patch("frameload.manager.tuning.TuningManager.effective_settings", return_value={"foveation": "off"}):
            body = compat_reports.payload(record(outcome="gpu_hang", settings={"foveation": "gaze", "gpu_driver": "default"}), dep)
        self.assertEqual(body["settings"], {"foveation": "gaze", "gpu_driver": "default"})

    def write_art(self, kind):
        """An icon tile that is a downloaded cover, and the launcher icon out of the APK (artwork.apk_icon_kind)."""
        art = os.path.join(self.tmp, "game", "artwork")
        os.makedirs(art, exist_ok=True)
        for name in ("icon", "apk_icon"):
            with open(os.path.join(art, f"{name}.png"), "wb") as f:
                f.write(b"\x89PNG\r\n\x1a\n" + (b"icon" if name == "apk_icon" else b"cover"))
        with open(os.path.join(art, "artwork.json"), "w") as f:
            json.dump({"icon": "composed", "apk_icon": kind}, f)
        return {"package": PKG, "title": "Red Matter 2", "anchor": os.path.join(self.tmp, "game")}

    def test_the_icon_goes_along_only_while_the_list_wants_one(self):
        dep = self.write_art("full")
        with patch("frameload.manager.tuning.TuningManager.effective_settings", return_value={}):
            compat_reports._state["list"] = {PKG: {"status": "working", "icon": None}}
            body = compat_reports.payload(record(), dep)
            self.assertEqual(body["icon"], "iVBORw0KGgppY29u")
            # Waiting for approval or removed: the list names a neutral picture.
            compat_reports._state["list"] = {PKG: {"status": "working", "icon": "https://x/assets/img/no-icon.svg"}}
            self.assertNotIn("icon", compat_reports.payload(record(), dep))
            compat_reports._state["list"] = {PKG: {"status": "working", "icon": "https://x/icon.php?package=" + PKG}}
            self.assertNotIn("icon", compat_reports.payload(record(), dep))
            compat_reports._state["list"] = {}  # the site takes icons of listed games only
            self.assertNotIn("icon", compat_reports.payload(record(), dep))
            compat_reports._state["list"] = {PKG: {"status": "working", "icon": None}}
            # Its APK has no icon FrameLoad can read: a cover or a drawn placeholder is not the game's icon.
            self.assertNotIn("icon", compat_reports.payload(record(), self.write_art("unknown")))

    def test_a_report_that_did_not_get_through_goes_after_the_next_one(self):
        compat_reports.save_settings({"share": True})
        dep = self.write_art("full")
        compat_reports._state["list"] = {PKG: {"status": "working", "icon": None}}
        fail = [OSError("no network")]

        def urlopen(request, timeout):
            if fail[0]:
                raise fail[0]
            self.sent.append(json.loads(request.data))
            return FakeResponse(b'{"ok": true, "rating": "working"}')
        now = int(time.time())
        refused = compat_reports.urllib.error.HTTPError("u", 422, "no", {}, None)
        with patch.object(compat_reports, "_urlopen", side_effect=urlopen), \
                patch("frameload.manager.tuning.TuningManager.effective_settings", return_value={}):
            def play(ended):
                return compat_reports.send(record(end=ended), dep)
            self.assertIsNone(play(now - 20 * 86400))  # kept, and too old by the time the site answers
            self.assertIsNone(play(now - 300))
            self.assertIn("after the next session", compat_reports.settings()["last_report"]["error"])
            fail[0] = refused  # the site read it and does not want it
            self.assertIsNone(play(now - 200))
            fail[0] = None
            play(now - 100)
            self.assertEqual([r["session_end"] for r in self.sent], [now - 100, now - 300])
            self.assertNotIn("icon", self.sent[1])
            play(now)
            self.assertEqual(len(self.sent), 3)  # each once
            fail[0] = OSError("no network")
            for n in range(compat_reports.UNSENT_MAX + 5):
                play(now + n)
            self.assertEqual(len(compat_reports._unsent()), compat_reports.UNSENT_MAX)
            compat_reports.save_settings({"share": False})  # the player does not want them sent any more
            self.assertFalse(os.path.exists(compat_reports.UNSENT_FILE))

    def test_switching_sharing_off_counts_for_a_report_that_is_on_its_way(self):
        dep = self.write_art("full")

        def urlopen(request, timeout):  # the player switches it off while the site is slow, and then it fails
            self.sent.append(json.loads(request.data))
            compat_reports.save_settings({"share": False})
            raise OSError("timed out")
        with patch("frameload.manager.tuning.TuningManager.effective_settings", return_value={}):
            compat_reports.save_settings({"share": True})
            with patch.object(compat_reports, "_urlopen", side_effect=urlopen):
                self.assertIsNone(compat_reports.send(record(), dep))
            self.assertFalse(os.path.exists(compat_reports.UNSENT_FILE))
            self.assertNotIn("after the next session", compat_reports.settings()["last_report"]["error"])
            # The same while the kept ones are being sent: the rest stays here, and goes.
            compat_reports.save_settings({"share": True})
            with patch.object(compat_reports, "_urlopen", side_effect=OSError("no network")):
                for n in range(4):
                    compat_reports.send(record(end=int(time.time()) - n), dep)
            self.sent.clear()

            def answers(request, timeout):
                self.sent.append(json.loads(request.data))
                if len(self.sent) == 2:
                    compat_reports.save_settings({"share": False})
                return FakeResponse(b'{"ok": true, "rating": "working"}')
            with patch.object(compat_reports, "_urlopen", side_effect=answers):
                compat_reports.send(record(), dep)
            self.assertEqual(len(self.sent), 2)
            self.assertFalse(os.path.exists(compat_reports.UNSENT_FILE))

    def test_sharing_goes_off_on_a_full_drive_too(self):
        compat_reports.save_settings({"share": True})
        compat_reports._write_unsent([{"package": PKG, "session_end": int(time.time())}])
        held = {}
        self.config.hold = lambda section, **values: held.update({section: values}) or self.config.raw[section].update(values)
        full = compat_reports.SettingsNotSaved("The drive is full")
        with patch.object(type(self.config), "__setitem__", side_effect=full):
            with self.assertRaisesRegex(compat_reports.SettingsNotSaved, "no longer shared.*after a restart"):
                compat_reports.save_settings({"share": False})
            self.assertEqual(held, {"compat": {"share": False}})
            self.assertFalse(compat_reports.settings()["share"])
            self.assertFalse(os.path.exists(compat_reports.UNSENT_FILE))
            with self.assertRaisesRegex(compat_reports.SettingsNotSaved, "The drive is full"):
                compat_reports.save_settings({"share": True})  # switching it on needs the drive

    def test_an_answer_that_is_not_the_sites(self):
        compat_reports.save_settings({"share": True})
        with patch.object(compat_reports, "_urlopen", return_value=FakeResponse(b"[]")), \
                patch("frameload.manager.tuning.TuningManager.effective_settings", return_value={}):
            self.assertIsNone(compat_reports.send(record(), {"package": PKG}))
        self.assertEqual(len(compat_reports._unsent()), 1)

    def test_a_report_does_not_fetch_the_list_again(self):
        compat_reports.save_settings({"share": True})
        dep = self.write_art("full")
        compat_reports._state.update(list={PKG: {"status": "working", "icon": None}}, fetched=time.time())
        said = {"rating": "working", "status": "working", "icon": "too many icons, try later"}

        def urlopen(request, timeout):
            self.sent.append(request)
            return FakeResponse(json.dumps(said).encode())
        with patch.object(compat_reports, "_urlopen", side_effect=urlopen), \
                patch("frameload.manager.tuning.TuningManager.effective_settings", return_value={}):
            for icon in (True, True, False):  # its icon goes along until the site has looked at it
                compat_reports.send(record(), dep)
                self.assertEqual("icon" in json.loads(self.sent[-1].data), icon)
                said["icon"] = "this is an engine's default icon, not the game's"
        compat_reports.annotate([{"package": PKG}])
        time.sleep(0.05)
        self.assertEqual([request.get_method() for request in self.sent], ["POST"] * 3)

    def test_an_unchanged_list_is_not_sent_again(self):
        compat_reports._fetch()
        self.assertFalse(self.sent[0].has_header("If-none-match"))
        compat_reports._state.update(list=None, etag="", fetched=0.0)  # after a restart
        compat_reports._load_cache()
        first = compat_reports._state["fetched"]
        answer = urllib.error.HTTPError("https://x", 304, "Not Modified", {}, None)
        with patch.object(compat_reports, "_urlopen", side_effect=answer) as urlopen, \
                patch.object(compat_reports, "_sync_installed"):
            compat_reports._fetch()
        self.assertEqual(urlopen.call_args[0][0].get_header("If-none-match"), '"abc"')
        self.assertGreater(compat_reports._state["fetched"], first)
        with open(compat_reports.CACHE_FILE, encoding="utf-8") as f:
            kept = json.load(f)
        self.assertEqual((kept["etag"], kept["fetched"], list(kept["games"])), ('"abc"', compat_reports._state["fetched"], [PKG]))

    def test_a_list_too_long_to_read_keeps_the_old_one(self):
        # A copy of the list from 1.6.1 or older has no etag.
        with open(compat_reports.CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump({"fetched": 5, "games": {PKG: {"status": "partial"}}}, f)
        compat_reports._load_cache()
        out = io.StringIO()
        with patch.object(compat_reports, "LIST_MAX_BYTES", 20), patch("sys.stdout", out):
            compat_reports._fetch()
        self.assertIn("larger than FrameLoad reads", out.getvalue())
        self.assertEqual((compat_reports._state["list"], compat_reports._state["fetched"]), ({PKG: {"status": "partial"}}, 5.0))
        with patch.object(compat_reports, "_sync_installed"):
            compat_reports._fetch()
        self.assertEqual(compat_reports._state["list"][PKG]["status"], "working")

    def test_library_gets_the_community_status_from_a_cached_list(self):
        games = [{"package": PKG}, {"package": "com.not.listed"}]
        compat_reports.annotate(games)  # first look: fetches in the background
        for _ in range(50):
            if compat_reports._state["list"]:
                break
            time.sleep(0.02)
        self.assertNotIn("packages", self.sent[0].full_url)  # never says which games are installed
        compat_reports.annotate(games)
        self.assertEqual(games[0]["community"]["status"], "working")
        self.assertNotIn("community", games[1])
        self.assertEqual(len(self.sent), 1)  # cached: no second fetch
        compat_reports.save_settings({"show": False})
        self.assertEqual(compat_reports.annotate([{"package": PKG}]), [{"package": PKG}])

    def test_recommended_settings_come_from_the_cached_list_only(self):
        compat_reports._state["list"] = {PKG: {"status": "working", "settings": {
            "foveation": "off", "gpu_driver": "sysmem", "min_frameload": "1.4.2",
            "scale": 1.5, "hide_space_warp": "yes"}},
            "com.bad.values": {"settings": {"foveation": "sideways", "gpu_driver": "rm -rf"}}}
        # Only settings that make a game run, with valid values; never taste such as the resolution.
        self.assertEqual(compat_reports.recommended(PKG),
                         {"foveation": "off", "gpu_driver": "sysmem", "hide_space_warp": True})
        self.assertEqual(compat_reports.recommended("com.bad.values"), {})
        self.assertEqual(compat_reports.recommended("com.not.listed"), {})
        self.assertEqual(self.sent, [])  # reading a recommendation never fetches
        compat_reports.save_settings({"recommended": False})
        self.assertEqual(compat_reports.recommended(PKG), {})

    def test_the_installed_versions_own_recommendation_comes_first(self):
        compat_reports._state["list"] = {PKG: {"settings": {"foveation": "off"}, "settings_by_version": {
            "75": {"foveation": "off", "gpu_driver": "sysmem"}, "80": {}}}}
        self.assertEqual(compat_reports.recommended(PKG, 75), {"foveation": "off", "gpu_driver": "sysmem"})
        self.assertEqual(compat_reports.recommended(PKG, "80"), {})  # reports say this version needs nothing
        self.assertEqual(compat_reports.recommended(PKG, "90"), {"foveation": "off"})  # unknown version: the game's
        self.assertEqual(compat_reports.recommended(PKG), {"foveation": "off"})

    def test_recommended_settings_sit_under_the_games_own(self):
        from frameload.manager.tuning import TuningManager
        compat_reports._state["list"] = {PKG: {"settings": {"foveation": "off", "gpu_driver": "sysmem"}}}
        with patch.object(TuningManager, "get_global_tuning", return_value={"foveation": "gaze", "gpu_driver": "default",
                                                                             "scale": 1.0}):
            dep = {"package": PKG, "settings": {}}
            self.assertEqual(TuningManager.effective_settings(dep),
                             {"foveation": "off", "gpu_driver": "sysmem", "scale": 1.0})
            dep["settings"] = {"foveation": "gaze"}  # the player chose otherwise: that wins
            self.assertEqual(TuningManager.effective_settings(dep)["foveation"], "gaze")
            self.assertEqual(TuningManager.effective_settings(dep)["gpu_driver"], "sysmem")

    def test_a_changed_recommendation_rewrites_the_launcher_once(self):
        from frameload.manager.installed import InstalledManager
        from frameload.manager.tuning import TuningManager
        dep = {"package": PKG, "kind": "quest", "settings": {}}
        compat_reports._state["list"] = {PKG: {"settings": {"gpu_driver": "sysmem"}}}
        with patch.object(InstalledManager, "get_game", return_value=dep), \
                patch.object(TuningManager, "_write_dep"), \
                patch.object(TuningManager, "apply_tuning_to_game") as apply:
            self.assertTrue(TuningManager.sync_recommended(PKG))
            self.assertFalse(TuningManager.sync_recommended(PKG))  # unchanged: the launcher stays
            self.assertEqual(apply.call_count, 1)
            self.assertEqual(dep["recommended_applied"], {"gpu_driver": "sysmem"})
            dep["installed_by"] = "frameport"  # FramePort's launchers are left as they are
            compat_reports._state["list"] = {}
            self.assertFalse(TuningManager.sync_recommended(PKG))

    def test_the_installed_versions_own_status_wins_once_enough_headsets_played_it(self):
        compat_reports._state.update(list={PKG: {"status": "working", "label": "Working", "status_by_version": {
            "80": {"status": "broken", "reports": 3}, "79": {"status": "partial", "reports": 1}}}},
            fetched=time.time())
        games = [{"package": PKG, "version_code": "80"}, {"package": PKG, "version_code": 79},
                 {"package": PKG, "version_code": "75"}]
        compat_reports.annotate(games)
        self.assertEqual((games[0]["community"]["status"], games[0]["community"]["label"],
                          games[0]["community"]["version"]), ("broken", "Not working", "80"))
        self.assertEqual(games[1]["community"]["status"], "working")  # one headset decides nothing
        self.assertEqual(games[2]["community"]["status"], "working")  # an unreported version: the game's
        self.assertEqual(self.sent, [])


if __name__ == "__main__":
    unittest.main()
