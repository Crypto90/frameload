"""The website (website/, PHP and SQLite) on a local PHP server, with FrameLoad's own client. Skipped without PHP."""
import base64
import json
import os
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)

from frameload.manager import compat_reports  # noqa: E402

TEAM = "com.VerticalRobot.RedMatter2"  # in website/app/seed.php: working, foveation off
TEAM_PLAIN = "com.parkline.wander"     # in seed.php without settings
DEFAULTS = {"foveation": "gaze", "gpu_driver": "default"}

# The tables as the site made them up to FrameLoad 1.6.0.
OLD_SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE games (package TEXT PRIMARY KEY, title TEXT NOT NULL, engine TEXT NOT NULL DEFAULT '', curated_status TEXT,
    curated_note TEXT NOT NULL DEFAULT '', curated_settings TEXT NOT NULL DEFAULT '{}',
    curated_version TEXT NOT NULL DEFAULT '', curated_frameload TEXT NOT NULL DEFAULT '', curated_at INTEGER,
    updated_at INTEGER NOT NULL);
CREATE TABLE reports (id INTEGER PRIMARY KEY AUTOINCREMENT, package TEXT NOT NULL REFERENCES games(package),
    version_code TEXT NOT NULL DEFAULT '', version_name TEXT NOT NULL DEFAULT '', install_hash TEXT NOT NULL,
    ip_hash TEXT NOT NULL, session_end INTEGER NOT NULL, outcome TEXT NOT NULL, rating TEXT NOT NULL,
    duration INTEGER NOT NULL DEFAULT 0, drew INTEGER NOT NULL DEFAULT 0, fps REAL, auto_fix TEXT NOT NULL DEFAULT '',
    scale REAL, refresh_rate INTEGER, foveation TEXT NOT NULL DEFAULT '', gpu_driver TEXT NOT NULL DEFAULT '',
    framebridge INTEGER NOT NULL DEFAULT 0, frameload_version TEXT NOT NULL DEFAULT '', os_build TEXT NOT NULL DEFAULT '',
    lepton TEXT NOT NULL DEFAULT '', created_at INTEGER NOT NULL, UNIQUE (install_hash, package, session_end));
CREATE INDEX reports_package ON reports (package, created_at);
CREATE INDEX reports_ip ON reports (ip_hash, created_at);
"""


def php_ready():
    try:
        out = subprocess.run(["php", "-m"], capture_output=True, text=True, timeout=20).stdout.split()
    except (OSError, subprocess.SubprocessError):
        return False
    return {"pdo_sqlite", "mbstring", "gd"} <= set(out)


def open_url(request, timeout=20):
    return urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=timeout)


def serve(folder, workers=1):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    process = subprocess.Popen(["php", "-S", f"127.0.0.1:{port}", "-t", folder], stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, start_new_session=True,
                               env={**os.environ, "PHP_CLI_SERVER_WORKERS": str(workers)} if workers > 1 else None)
    for _ in range(200):
        try:
            socket.create_connection(("127.0.0.1", port), 1).close()
            break
        except OSError:
            time.sleep(0.02)
    return process, f"http://127.0.0.1:{port}"


def stop(process):
    os.killpg(process.pid, signal.SIGTERM)  # its workers too
    process.wait(10)


def picture(red):
    """A 96 x 96 PNG that is not an engine's default icon."""
    code = (f"$i = imagecreatetruecolor(96, 96); imagefill($i, 0, 0, imagecolorallocate($i, {red}, 40, 40));"
            "imagefilledrectangle($i, 10, 40, 80, 70, imagecolorallocate($i, 20, 220, 90)); imagepng($i);")
    png = subprocess.run(["php", "-r", code], capture_output=True, check=True, timeout=20).stdout
    return base64.b64encode(png).decode("ascii")


@unittest.skipUnless(php_ready(), "needs PHP with pdo_sqlite, mbstring and gd")
class TestWebsite(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.site = os.path.join(self.tmp, "website")
        shutil.copytree(os.path.join(ROOT, "website"), self.site,
                        ignore=shutil.ignore_patterns("config.php", "*.sqlite*", "icons", "*.jpg"))
        with open(os.path.join(self.site, "config.php"), "w") as f:
            f.write("<?php return ['secret' => 'only-for-this-test', 'reports_per_hour_per_ip' => 100000];")
        self.data = os.path.join(self.site, "data")
        self.clock = int(time.time())

    def start(self, workers=1):
        process, self.base = serve(os.path.join(self.site, "public"), workers)
        self.addCleanup(stop, process)

    def call(self, path, body=None):
        request = urllib.request.Request(self.base + path, data=None if body is None else json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json"})
        try:
            with open_url(request) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as e:
            with e:
                return e.code, e.read()

    def listed(self, package):
        return json.loads(self.call("/api/v1/compat.php")[1])["games"].get(package)

    def report(self, package, headset, **kw):
        self.clock -= 1  # each a session of its own
        body = {"install_id": str(uuid.uuid5(uuid.NAMESPACE_DNS, headset)), "package": package, "title": "A Game",
                "version_code": "75", "outcome": "stopped_player", "session_end": self.clock, "duration": 600,
                "drew": True, "fps": 90.0, "settings": DEFAULTS, "frameload_version": "1.6.0"}
        body.update(kw)
        status, answer = self.call("/api/v1/report.php", body)
        return status, json.loads(answer)

    def database(self, sql, *args):
        db = sqlite3.connect(os.path.join(self.data, "frameload.sqlite"), timeout=10)
        try:
            with db:
                return db.execute(sql, args).fetchall()
        finally:
            db.close()

    def a_day_passes(self):
        self.database("UPDATE reports SET created_at = created_at - 86400")

    def admin(self, *args, code=0, by=()):
        run = subprocess.run([*by, "php", os.path.join(self.site, "app", "admin.php"), *args], capture_output=True,
                             text=True, timeout=20)
        self.assertEqual(run.returncode, code, run.stdout + run.stderr)
        self.assertEqual(run.stderr, "")
        return run.stdout

    def test_an_old_database_keeps_its_games_and_icons(self):
        db = sqlite3.connect(os.path.join(self.data, "frameload.sqlite"))
        db.executescript(OLD_SCHEMA)
        now = int(time.time())
        db.execute("INSERT INTO games (package, title, updated_at) VALUES ('org.old.game', 'Old\u202e Game', ?)", (now,))
        db.execute("INSERT INTO games (package, title, updated_at) VALUES ('org.rare.game', 'Rare Game', ?)", (now,))
        for package, headset in (("org.old.game", "a"), ("org.old.game", "b"), ("org.old.game", "c"), ("org.rare.game", "a")):
            db.execute("INSERT INTO reports (package, version_code, install_hash, ip_hash, session_end, outcome, rating, "
                       "drew, fps, created_at) VALUES (?, '3', ?, 'i', ?, 'quit', 'working', 1, 72, ?)",
                       (package, headset, now, now))
        db.commit()
        db.close()
        os.mkdir(os.path.join(self.data, "icons"))
        with open(os.path.join(self.data, "icons", "org.old.game.png"), "wb") as f:
            f.write(base64.b64decode(picture(200)))
        self.start()
        game = self.listed("org.old.game")
        self.assertEqual((game["status"], game["reports"], game["title"]), ("working", 3, "Old Game"))
        rare = self.listed("org.rare.game")  # stays listed, under its title; one headset's result is not shown
        self.assertEqual((rare["status"], rare["reports"], rare["title"]), ("untested", 0, "Rare Game"))
        for day in range(2):
            for i in range(3):
                self.report("org.old.game", f"h{i}", title="Another name")
            self.a_day_passes()
        self.assertEqual(self.listed("org.old.game")["title"], "Old Game")
        self.assertEqual(self.call(game["icon"][len(self.base):])[0], 200)
        self.assertEqual(self.listed(TEAM)["status"], "working")
        self.assertEqual(self.database("SELECT title, state FROM games WHERE package = 'org.old.game'"),
                         [("Old\u202e Game", "listed")])
        self.assertIn("org.old.game", self.admin())  # the owner sees what is listed without a decision

    def test_the_teams_settings_and_status_stand_against_reports(self):
        self.start()
        bad = {"outcome": "start_failed", "drew": False, "duration": 5}
        for i in range(4):
            self.report(TEAM, f"good{i}", version_code="80")
            self.report(TEAM_PLAIN, f"bad{i}", **bad)
        self.a_day_passes()
        self.report(TEAM, "good0", version_code="80")
        self.report(TEAM_PLAIN, "bad0", **bad)
        game = self.listed(TEAM_PLAIN)  # four headsets decide nothing
        self.assertEqual((game["status"], game["status_by_version"], game["reports"]), ("working", {}, 4))
        # What a released FrameLoad shows and applies for it, whichever version is installed.
        compat_reports._state.update(list={TEAM_PLAIN: game, TEAM: self.listed(TEAM)}, fetched=time.time())
        self.addCleanup(compat_reports._state.update, list=None, fetched=0.0)
        with patch.object(compat_reports.Config, "get", return_value=type("C", (), {"raw": {}})()):
            library = compat_reports.annotate([{"package": TEAM_PLAIN, "version_code": "75"}])
            self.assertEqual(library[0]["community"]["status"], "working")
            self.report(TEAM, "good5", version_code="80")
            game = self.listed(TEAM)
            compat_reports._state["list"] = {TEAM: game}
            self.assertEqual(compat_reports.recommended(TEAM, "80"), {"foveation": "off"})
        self.assertEqual((game["settings"], game["settings_by_version"], game["settings_source"]),
                         ({"foveation": "off", "min_frameload": "1.4.2"}, {}, "team"))
        self.assertIn("team foveation=off, reports unchanged settings", self.admin())  # only a proposal

        self.report(TEAM_PLAIN, "bad4", **bad)  # the fifth headset, on the second day
        game = self.listed(TEAM_PLAIN)
        self.assertEqual((game["status"], game["status_by_version"]["75"]["status"]), ("broken", "broken"))
        self.assertIn("6 reports deleted", self.admin("delete", TEAM_PLAIN))  # the owner's way back to the team's test
        self.assertEqual(self.listed(TEAM_PLAIN)["status"], "working")

    def test_many_reports_at_once_change_no_team_status_whatever_was_reported_before(self):
        self.start()
        bad = {"outcome": "start_failed", "drew": False, "duration": 5}
        self.report(TEAM, "honest")            # a good session some days ago
        self.report(TEAM_PLAIN, "honest", **bad)  # and one that did not start
        self.a_day_passes()
        self.report(TEAM, "honest", **bad)
        for i in range(9):
            self.report(TEAM, f"bad{i}", **bad)
            self.report(TEAM_PLAIN, f"bad{i}", version_code="80", **bad)
            if i in (3, 8):
                for package in (TEAM, TEAM_PLAIN):
                    game = self.listed(package)
                    self.assertEqual((game["status"], game["status_by_version"], game["status_version"]), ("working", {}, None))
        self.a_day_passes()
        self.report(TEAM, "bad0", **bad)  # still so a day later
        self.report(TEAM_PLAIN, "bad0", version_code="80", **bad)
        self.assertEqual((self.listed(TEAM)["status"], self.listed(TEAM_PLAIN)["status_version"]), ("broken", "80"))
        # A made-up newer version does not bring the team's result back at once either.
        for i in range(5):
            self.report(TEAM_PLAIN, f"good{i}", version_code="99999")
        self.assertEqual(self.listed(TEAM_PLAIN)["status"], "broken")

    def test_a_version_as_good_as_the_teams_is_named_too(self):
        self.start()
        for i in range(5):
            self.report(TEAM, f"h{i}")
        self.a_day_passes()
        self.report(TEAM, "h0")
        self.assertEqual(self.listed(TEAM)["status_by_version"]["75"]["status"], "working")

    def test_learnt_settings_need_five_headsets_on_two_days(self):
        self.start()
        package, off = "org.learnt.game", {"foveation": "off", "gpu_driver": "sysmem"}
        for i in range(6):
            self.report(package, f"h{i}", settings=off)
        self.admin("approve", package)
        # Two dates, but one evening: before and after midnight.
        midnight = int(time.time()) // 86400 * 86400
        self.database("UPDATE reports SET created_at = ? + 5 * (id % 2 * 2 - 1)", midnight)
        self.assertEqual(self.listed(package)["settings"], {})
        self.a_day_passes()
        self.report(package, "h0", settings=off)
        game = self.listed(package)
        self.assertEqual((game["settings"], game["settings_by_version"], game["settings_source"]),
                         (off, {"75": off}, "reports"))
        self.assertIn(f'{package}  "A Game": version 75 foveation=off gpu_driver=sysmem', self.admin())  # the owner sees it
        for i in range(4):
            self.report("org.four.game", f"h{i}", settings=off)
        self.a_day_passes()
        self.report("org.four.game", "h0", settings=off)
        self.assertEqual(self.listed("org.four.game")["settings"], {})  # four headsets
        # An older session that did not go well with them is no first day for them.
        self.report("org.late.game", "h0", settings=off, outcome="gpu_hang")
        self.a_day_passes()
        for i in range(5):
            self.report("org.late.game", f"h{i}", settings=off)
        self.assertEqual(self.listed("org.late.game")["settings"], {})
        # A game the team tested without such settings keeps what else the team noted.
        for day in range(2):
            for i in range(5):
                self.report("com.camouflaj.salmon", f"h{i}", settings=off)
            self.a_day_passes()
        self.assertEqual(self.listed("com.camouflaj.salmon")["settings"], {**off, "min_frameload": "1.4.1"})

    def test_a_new_game_needs_three_headsets_and_a_day_or_the_owner(self):
        self.start()
        package = "org.new.game"
        title = "  Zo\u00eb's\u202e \u2067Game\u0007\n \U0001F468\u200d\U0001F469\u200d\U0001F467 " + "x" * 200
        for i in range(2):
            for _ in range(2):  # the same headset counts once
                status, answer = self.report(package, f"h{i}", title=title)
                self.assertEqual((status, answer["ok"], answer["status"]), (200, True, "untested"))
        self.assertIsNone(self.listed(package))
        self.assertEqual(self.call(f"/game.php?package={package}")[0], 404)
        self.assertNotIn(package.encode(), self.call("/")[1])
        self.report(package, "h2", title=title)
        self.assertIsNone(self.listed(package))  # three headsets at once are not enough: the owner sees it first
        self.assertIn(package, self.admin())
        self.assertIn("Game \U0001F468", self.admin())
        self.a_day_passes()
        self.assertEqual(self.report(package, "h2", title=title)[1]["status"], "working")
        shown = self.listed(package)["title"]
        self.assertTrue(shown.startswith("Zo\u00eb's Game \U0001F468\u200d\U0001F469\u200d\U0001F467 xxx"), ascii(shown))
        self.assertLessEqual(len(shown), 120)
        self.assertIn(package.encode(), self.call("/")[1])

        self.report("org.other.game", "h0", title="\u202e\u200b\u200d")  # nothing visible
        self.admin("approve", "org.other.game")
        self.assertEqual(self.listed("org.other.game")["title"], "org.other.game")

    def test_no_single_headset_names_a_game(self):
        self.start()
        package = "org.real.game"
        self.report(package, "h0", title="Buy this at evil.example", engine="Buy at evil example")
        self.report(package, "h1", title="Real Game")
        self.a_day_passes()
        self.report(package, "h2", title="Real Game")
        self.assertEqual(self.listed(package)["title"], package)  # two headsets agree
        page = self.call(f"/game.php?package={package}")[1] + self.call("/")[1]
        self.assertIn(package.encode(), page)
        self.assertNotIn(b"evil", page)
        for i in range(3):  # nor three at once, now that the game is public
            self.report(package, f"bad{i}", title="Studio X are thieves")
        self.assertEqual(self.listed(package)["title"], package)
        self.assertIn('"Real Game" (2)', self.admin())
        self.report(package, "h3", title="Real Game")
        self.assertEqual(self.listed(package)["title"], "Real Game")
        for day in range(2):
            for i in range(5):
                self.report(package, f"bad{i}", title="Studio X are thieves")
            self.a_day_passes()
        self.assertEqual(self.listed(package)["title"], "Real Game")

        # The owner's word: approving takes the title most headsets sent, and says which.
        for i, title in enumerate(("Second Game", "Odd name", "Second Game")):
            self.report("org.second.game", f"h{i}", title=title)
        self.assertIn('"Second Game"', self.admin("approve", "org.second.game"))
        self.assertEqual(self.listed("org.second.game")["title"], "Second Game")
        # A title the owner takes away stays away.
        self.admin("rename", "org.second.game", "org.second.game")
        for day in range(2):
            for i in range(3):
                self.report("org.second.game", f"h{i}", title="Second Game")
            self.a_day_passes()
        self.assertEqual(self.listed("org.second.game")["title"], "org.second.game")
        self.report("org.third.game", "h0", title="Third Game")
        self.admin("rename", "org.third.game", "Its real name")
        for day in range(2):
            for i in range(3):
                self.report("org.third.game", f"h{i}", title="Third Game")
            self.a_day_passes()
        self.assertEqual(self.listed("org.third.game")["title"], "Its real name")
        # So does the team's.
        self.report("com.new.teamgame", "h0", title="Its title")
        with open(os.path.join(self.site, "app", "seed.php"), encoding="utf-8") as f:
            seed = f.read()
        with open(os.path.join(self.site, "app", "seed.php"), "w", encoding="utf-8") as f:
            f.write(seed.replace("const CURATED = [", "const CURATED = [\n    ['com.new.teamgame', 'Team Title', 'Unity', 'working', '1', '', []],", 1))
        self.start()  # PHP keeps the file it read for a moment
        for day in range(2):
            for i in range(3):
                self.report("com.new.teamgame", f"h{i}", title="Its title")
            self.a_day_passes()
        self.assertEqual(self.listed("com.new.teamgame")["title"], "Team Title")

    def test_the_owner_hides_blocks_renames_and_deletes(self):
        self.start()
        package = "org.some.game"
        for i in range(3):
            self.report(package, f"h{i}")
        self.a_day_passes()
        self.report(package, "h0")
        self.assertIsNotNone(self.listed(package))
        self.admin("hide", package)
        self.assertIsNone(self.listed(package))
        self.assertEqual(self.report(package, "h3")[0], 200)  # hidden: reports still count
        self.assertIsNone(self.listed(package))
        self.admin("show", package)
        self.admin("rename", package, "Its real name")
        self.report(package, "h4", title="Another name")
        self.assertEqual((self.listed(package)["title"], self.listed(package)["reports"]), ("Its real name", 5))
        self.admin("block", package, "org.unseen.game")
        for name in (package, "org.unseen.game"):
            self.assertEqual(self.report(name, "h5", icon=picture(200))[0], 403)
            self.assertIsNone(self.listed(name))
        self.assertEqual(self.database("SELECT COUNT(*) FROM reports"), [(6,)])
        self.admin("delete", package)
        self.assertEqual(self.database("SELECT COUNT(*) FROM reports"), [(0,)])
        self.admin("hide", TEAM)
        self.database("DELETE FROM meta WHERE key = 'curated_hash'")  # the team's list is applied again
        self.assertIsNone(self.listed(TEAM))
        self.admin("rename", TEAM, "Other", code=1)
        self.admin("hide", "org.not.there", code=1)

    def test_icons_wait_for_the_owner(self):
        self.start()
        self.assertIsNone(self.listed(TEAM)["icon"])  # FrameLoad may send one
        self.assertEqual(self.report(TEAM, "h0", icon=picture(200))[1]["icon"], "waiting")
        self.assertEqual(self.call(f"/icon.php?package={TEAM}")[0], 404)
        self.assertNotIn(b"no-icon", self.call("/")[1])
        waiting = self.listed(TEAM)
        self.assertEqual(self.call(waiting["icon"][len(self.base):])[0], 200)  # a neutral picture: no other is sent
        self.assertNotEqual(self.report(TEAM, "h1", icon=picture(90))[1]["icon"], "waiting")
        self.assertIn(TEAM, self.admin())
        self.admin("icon-approve", TEAM)
        self.assertIn("/icon.php?package=" + TEAM, self.listed(TEAM)["icon"])
        self.assertEqual(self.call(f"/icon.php?package={TEAM}")[0], 200)
        self.admin("hide", TEAM)
        self.assertEqual(self.call(f"/icon.php?package={TEAM}")[0], 404)
        self.admin("show", TEAM)
        self.admin("icon-remove", TEAM)
        self.assertEqual(self.listed(TEAM)["icon"], waiting["icon"])
        self.assertEqual(self.call(f"/icon.php?package={TEAM}")[0], 404)
        status, answer = self.call("/api/v1/icon.php", {"package": TEAM, "icon": picture(200)})
        self.assertEqual((status, json.loads(answer)["ok"]), (422, False))
        self.admin("icon-approve", TEAM, code=1)
        self.admin("icon-allow", TEAM)
        self.assertIsNone(self.listed(TEAM)["icon"])
        self.assertEqual(self.call("/api/v1/icon.php", {"package": TEAM, "icon": picture(200)})[0], 200)

    def test_reports_that_arrive_at_the_same_moment_are_all_kept(self):
        self.start(workers=6)
        self.call("/api/v1/compat.php")  # makes the database
        with ThreadPoolExecutor(8) as pool:
            answers = list(pool.map(lambda n: self.report("org.busy.game", f"h{n}", session_end=int(time.time()) - n)[0], range(60)))
        self.assertEqual(answers, [200] * 60)
        self.assertEqual(self.database("SELECT COUNT(*) FROM reports WHERE package = 'org.busy.game'"), [(60,)])

        icon, games = picture(120), [f"org.icon{n}.game" for n in range(30)]
        for package in games:
            self.report(package, "h0")
        self.admin("approve", *games)

        def one(n):  # every third report brings an icon
            kw = {"package": games[n // 3], "icon": icon} if n % 3 == 0 else {"package": "org.busy.game"}
            return self.report(headset=f"h{n}", session_end=int(time.time()) - n, **kw)
        with ThreadPoolExecutor(8) as pool:
            answers = list(pool.map(one, range(90)))
        self.assertEqual([status for status, _ in answers], [200] * 90)
        self.assertEqual([answer["icon"] for _, answer in answers[::3]], ["waiting"] * 30)
        self.assertEqual(self.database("SELECT COUNT(*) FROM icon_uploads"), [(30,)])  # each counts for the hourly limit

    def test_no_single_session_is_published(self):
        self.start()
        self.report(TEAM, "h0", duration=1234, fps=81.5)
        page = self.call(f"/game.php?package={TEAM}")[1].decode()
        self.assertNotIn("Recent sessions", page)
        self.assertNotIn("20 min", page)
        self.assertIn("Fewer than 3 headsets", page)
        nothing = {"working": 0, "partial": 0, "broken": 0}
        tested = self.database("SELECT curated_at / 86400 * 86400 FROM games WHERE package = ?", TEAM)[0][0]

        def shown(package):
            game = self.listed(package)
            return {k: game[k] for k in ("status", "votes", "reports", "fps", "updated", "status_by_version", "status_version")}
        hidden = {"votes": nothing, "reports": 0, "fps": None, "status_by_version": {}, "status_version": None}
        self.assertEqual(shown(TEAM), {**hidden, "status": "working", "updated": tested})
        # A game the owner approved, with one and with two headsets: not tested yet.
        for i in range(2):
            self.report("org.rare.game", f"h{i}", outcome="start_failed", drew=False, duration=3)
            self.admin("approve", "org.rare.game")
            self.assertEqual(shown("org.rare.game"), {**hidden, "status": "untested", "updated": None})
            page = self.call("/game.php?package=org.rare.game")[1].decode()
            self.assertIn("Untested", page)
            self.assertNotIn("Version 75", page)
            self.assertNotIn("1 headset", page)
            self.assertNotIn("Team test", page)
        # From the third headset on the game's results show, and of its versions those with three.
        self.report("org.rare.game", "h2", version_code="80")
        game = shown("org.rare.game")
        self.assertEqual((game["status"], game["votes"], game["reports"], game["status_by_version"], game["updated"] % 86400),
                         ("broken", {"working": 1, "partial": 0, "broken": 2}, 3, {}, 0))
        self.report("org.rare.game", "h3")
        self.assertEqual(shown("org.rare.game")["status_by_version"]["75"]["reports"], 3)
        self.assertNotIn("80", shown("org.rare.game")["status_by_version"])
        page = self.call("/game.php?package=org.rare.game")[1].decode()
        self.assertNotIn("Version 80", page)
        for path in ("/", "/api.php", "/datenschutz.php", "/impressum.php"):
            status, body = self.call(path)
            self.assertEqual(status, 200)
            self.assertNotIn(b"Warning", body)

    def test_every_text_names_what_a_report_contains(self):
        """The words for each field of a report, in the player's switch, on the home page and in the policy."""
        record = {"package": TEAM, "outcome": "quit", "end": 1, "duration": 2, "frames": {"drew": True}, "settings": DEFAULTS}
        with patch.object(compat_reports, "_install_id", return_value="x"), \
                patch.object(compat_reports, "_list_wants_icon", return_value=True), \
                patch.object(compat_reports, "game_icon", return_value="x"):
            fields = set(compat_reports.payload(record, {"package": TEAM}))
        english = {"install_id": "random id", "package": "the game (", "title": "name", "version_code": "version",
                   "version_name": "version", "engine": "engine", "outcome": "how it ended", "session_end": "when it ended",
                   "duration": "how long it ran", "drew": "whether it showed", "fps": "frame rate", "auto_fix": "fix",
                   "settings": "settings", "framebridge": "FrameBridge", "frameload_version": "FrameLoad",
                   "os_build": "SteamOS", "lepton": "Lepton", "icon": "icon"}
        german = {**english, "install_id": "zuf\u00e4llige Kennung", "package": "Paketname", "title": "Titel",
                  "version_code": "Version", "version_name": "Version", "engine": "Engine",
                  "outcome": "wie die Sitzung endete", "session_end": "Zeitpunkt", "duration": "Dauer",
                  "drew": "Bild gezeigt", "fps": "Bildrate", "auto_fix": "automatische Korrektur",
                  "settings": "Einstellungen", "icon": "Symbol"}
        policy = {**english, "package": "package name", "title": "title", "outcome": "how the session ended",
                  "session_end": "its end time", "duration": "length"}
        self.assertEqual(fields, set(english))  # a new field: name it everywhere, then here
        with open(os.path.join(ROOT, "frameload", "web", "templates", "index.html"), encoding="utf-8") as f:
            switch = f.read().split('id="compat-share-check"')[1].split("</label>")[0]
        self.start()
        home = self.call("/")[1].decode().split("Help the list grow")[1]
        de, en = self.call("/datenschutz.php")[1].decode().split('<hr id="english">')
        for text, words in ((switch, english), (home, english), (de.split("<h2>5.")[1].split("<h2>6.")[0], german),
                            (en.split("<h2>5.")[1].split("<h2>6.")[0], policy)):
            self.assertEqual([w for w in words.values() if w not in text], [])

    def test_old_reports_go_and_unlisted_games_with_them(self):
        self.start()
        self.report("org.brief.game", "h0")
        self.report(TEAM, "h0")
        self.database("UPDATE reports SET created_at = created_at - 200 * 86400")
        self.database("DELETE FROM meta WHERE key = 'last_purge'")
        self.listed(TEAM)  # reading the list is enough
        self.assertEqual(self.database("SELECT COUNT(*) FROM reports"), [(0,)])
        self.assertEqual(self.database("SELECT package FROM games WHERE package LIKE 'org.brief%'"), [])

    def test_the_owners_tool_says_what_is_wrong(self):
        self.start()
        self.report("org.some.game", "h0")
        self.assertIn("org.some.game", self.admin("list", "new"))
        self.assertIn("hiden: no such state", self.admin("list", "hiden", code=1))
        # Run by somebody who may read the site but not write it.
        by = ("setpriv", "--reuid=12345", "--regid=12345", "--clear-groups") if os.geteuid() == 0 else ()
        if by and not shutil.which("setpriv"):
            self.skipTest("needs setpriv to run as another user")
        os.chmod(self.tmp, 0o755)
        for name in os.listdir(self.data):
            os.chmod(os.path.join(self.data, name), 0o444)
        os.chmod(self.data, 0o555)
        self.addCleanup(os.chmod, self.data, 0o755)
        for command in ((), ("list",), ("approve", "org.some.game")):
            said = self.admin(*command, code=1, by=by)
            self.assertIn("sudo -u", said)
            self.assertNotIn("Stack trace", said)

    def test_the_owners_tool_answers_no_web_request(self):
        process, base = serve(os.path.join(self.site, "app"))
        self.addCleanup(stop, process)
        self.base = base
        self.assertEqual(self.call("/admin.php"), (404, b""))

    def test_rating_is_the_same_rule_as_frameloads(self):
        sessions = [(outcome, duration, drew, fix)
                    for outcome in ("quit", "stopped_player", "stopped_frameload", "closed_by_steam", "start_failed",
                                    "closed_early", "crashed", "gpu_hang", "out_of_memory", "guard_memory",
                                    "guard_frozen", "interrupted")
                    for duration in (0, 59, 60, 119, 120, 299, 300) for drew in (True, False)
                    for fix in ("", "foveation_off")]
        code = (f"require '{self.site}/app/status.php';"
                "echo json_encode(array_map(fn($s) => rate_report(...$s), json_decode($argv[1], true)));")
        run = subprocess.run(["php", "-r", code, json.dumps(sessions)], capture_output=True, text=True, timeout=20)
        self.assertEqual(json.loads(run.stdout), [compat_reports.rating(
            {"outcome": o, "duration": d, "frames": {"drew": w}, "auto_fix": f}) for o, d, w, f in sessions])


if __name__ == "__main__":
    unittest.main()
