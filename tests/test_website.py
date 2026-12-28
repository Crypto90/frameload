"""The website (website/, PHP and SQLite) on a local PHP server, with FrameLoad's own client. Skipped without PHP."""
import base64
import glob
import hashlib
import hmac
import json
import os
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import xml.etree.ElementTree
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import tests  # noqa: F401 - first: a throwaway home folder and no network

from frameload.manager import compat_reports  # noqa: E402
from tests.test_dashboard_ui import SPEAK  # noqa: E402

SITE = "https://frameload.crypto90.de"  # what the site calls itself, whatever address it is asked under
TEAM = "com.VerticalRobot.RedMatter2"  # in website/app/seed.php: working, foveation off
TEAM_PLAIN = "com.parkline.wander"     # in seed.php without settings
DEFAULTS = {"foveation": "gaze", "gpu_driver": "default"}
OFF = {"foveation": "off", "gpu_driver": "sysmem"}
BAD = {"outcome": "start_failed", "drew": False, "duration": 5}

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


def serve(folder, workers=1, options=()):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    process = subprocess.Popen(["php", *options, "-S", f"127.0.0.1:{port}", "-t", folder], stdout=subprocess.DEVNULL,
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


def picture(red, background=None, logo=(20, 220, 90), box=(10, 40, 80, 70)):
    """A 96 x 96 PNG, base64; as it is not an engine's default icon."""
    code = ("$i = imagecreatetruecolor(96, 96);"
            f"imagefill($i, 0, 0, imagecolorallocate($i, {','.join(map(str, background or (red, 40, 40)))}));"
            f"imagefilledrectangle($i, {','.join(map(str, box))}, imagecolorallocate($i, {','.join(map(str, logo))})); imagepng($i);")
    png = subprocess.run(["php", "-r", code], capture_output=True, check=True, timeout=20).stdout
    return base64.b64encode(png).decode("ascii")


@unittest.skipUnless(php_ready() or os.environ.get("CI"), "needs PHP with pdo_sqlite, mbstring and gd")
class TestWebsite(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.site = os.path.join(self.tmp, "website")
        shutil.copytree(os.path.join(ROOT, "website"), self.site,
                        ignore=shutil.ignore_patterns("config.php", "*.sqlite*", "icons", "cache", "secret.php", "*.jpg"))
        self.config("'reports_per_hour_per_ip' => 100000")
        self.data = os.path.join(self.site, "data")
        self.clock = int(time.time()) - 3000
        self.headers = {}
        self.errors = os.path.join(self.tmp, "php.log")
        self.addCleanup(self.no_php_errors)

    def config(self, options, secret="only-for-this-test"):
        with open(os.path.join(self.site, "config.php"), "w") as f:
            f.write(f"<?php return ['secret' => '{secret}', {options}];")

    def no_php_errors(self):
        if os.path.exists(self.errors):
            with open(self.errors, encoding="utf-8") as f:
                self.assertEqual([line for line in f if "PHP Deprecated" not in line], [])  # a newer PHP may announce changes

    def start(self, workers=1, options=()):
        process, self.base = serve(os.path.join(self.site, "public"), workers,
                                   ("-d", "log_errors=1", "-d", "error_log=" + self.errors, *options))
        self.addCleanup(stop, process)

    def ask(self, path, body=None, method=None, **headers):
        """Status, headers and body of the answer; self.headers go with every request."""
        data = body if body is None or isinstance(body, bytes) else json.dumps(body).encode()
        headers = {"Content-Type": "application/json", **self.headers, **{k.replace("_", "-"): v for k, v in headers.items()}}
        request = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with open_url(request) as response:
                return response.status, response.headers, response.read()
        except urllib.error.HTTPError as e:
            with e:
                return e.code, e.headers, e.read()

    def call(self, path, body=None):
        status, _, answer = self.ask(path, body)
        return status, answer

    def listed(self, package):
        return json.loads(self.call("/api/v1/compat.php")[1])["games"].get(package)

    def report(self, package, headset, **kw):
        self.clock += 1  # each a session of its own, after the one before
        body = {"install_id": str(uuid.uuid5(uuid.NAMESPACE_DNS, headset)), "package": package, "title": "A Game",
                "version_code": "75", "outcome": "stopped_player", "session_end": self.clock, "duration": 600,
                "drew": True, "fps": 90.0, "settings": DEFAULTS, "frameload_version": "1.6.0"}
        body.update(kw)
        status, answer = self.call("/api/v1/report.php", body)
        return status, json.loads(answer)

    def database(self, sql, *args, keep_list=False):
        db = sqlite3.connect(os.path.join(self.data, "frameload.sqlite"), timeout=10)
        try:
            with db:
                rows = db.execute(sql, args).fetchall()
                if not sql.startswith("SELECT") and not keep_list:  # else the site shows the list it worked out before
                    db.execute("UPDATE meta SET value = ? WHERE key = 'list_version'", (str(uuid.uuid4()),))
                return rows
        finally:
            db.close()

    def change_seed(self, *changes):
        path = os.path.join(self.site, "app", "seed.php")
        with open(path, encoding="utf-8") as f:
            seed = f.read()
        for old, new in changes:
            self.assertEqual(seed.count(old), 1, old)
            seed = seed.replace(old, new)
        with open(path, "w", encoding="utf-8") as f:
            f.write(seed)
        self.start()  # PHP keeps the file it read for a moment

    def reports(self, package, headsets, **kw):
        for i in headsets:
            self.assertEqual(self.report(package, f"h{i}", **kw)[0], 200)

    def a_day_passes(self):
        self.database("UPDATE reports SET created_at = created_at - 86400")
        self.database("UPDATE meta SET value = value - 86400 WHERE key = 'last_purge'")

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
                       (package, headset, now, now - 90000))
        db.commit()
        db.close()
        os.mkdir(os.path.join(self.data, "icons"))
        with open(os.path.join(self.data, "icons", "org.old.game.png"), "wb") as f:
            f.write(base64.b64decode(picture(200)))
        self.start(workers=6)
        with ThreadPoolExecutor(8) as pool:  # its first requests come all at once
            answers = list(pool.map(lambda n: self.call(("/", "/api/v1/compat.php")[n % 2])[0], range(32)))
        self.assertEqual(answers, [200] * 32)
        game = self.listed("org.old.game")
        self.assertEqual((game["status"], game["reports"], game["title"]), ("working", 3, "Old Game"))
        rare = self.listed("org.rare.game")  # stays listed, under its title; one headset's result is not shown
        self.assertEqual((rare["status"], rare["reports"], rare["title"]), ("untested", 0, "Rare Game"))
        self.reports("org.old.game", range(3), title="Another name")
        self.a_day_passes()
        self.assertEqual(self.listed("org.old.game")["title"], "Old Game")
        self.assertEqual(self.call(game["icon"][len(SITE):])[0], 200)
        self.assertEqual(self.listed(TEAM)["status"], "working")
        self.assertEqual(self.database("SELECT title, state FROM games WHERE package = 'org.old.game'"),
                         [("Old\u202e Game", "listed")])
        self.assertIn("org.old.game", self.admin())  # the owner sees what is listed without a decision

    def test_the_teams_settings_and_status_stand_against_reports(self):
        self.start()
        self.reports(TEAM, range(5), version_code="80")
        self.reports(TEAM_PLAIN, range(4), **BAD)
        self.a_day_passes()
        game = self.listed(TEAM_PLAIN)  # four headsets decide nothing
        self.assertEqual((game["status"], game["status_by_version"], game["reports"]), ("working", {}, 4))
        # What a released FrameLoad shows and applies for it, whichever version is installed.
        compat_reports._state.update(list={TEAM_PLAIN: game, TEAM: self.listed(TEAM)}, fetched=time.time())
        self.addCleanup(compat_reports._state.update, list=None, fetched=0.0)
        with patch.object(compat_reports.Config, "get", return_value=type("C", (), {"raw": {}})()):
            library = compat_reports.annotate([{"package": TEAM_PLAIN, "version_code": "75"}])
            self.assertEqual(library[0]["community"]["status"], "working")
            self.assertEqual(compat_reports.recommended(TEAM, "80"), {"foveation": "off"})
        game = self.listed(TEAM)
        self.assertEqual((game["settings"], game["settings_by_version"], game["settings_source"]),
                         ({"foveation": "off", "min_frameload": "1.4.2"}, {}, "team"))
        self.assertEqual(game["status_by_version"]["80"]["status"], "working")
        self.assertIn("team foveation=off, reports unchanged settings", self.admin())  # only a proposal

        self.report(TEAM_PLAIN, "h4", **BAD)  # the fifth headset
        self.a_day_passes()
        game = self.listed(TEAM_PLAIN)
        self.assertEqual((game["status"], game["status_by_version"]["75"]["status"]), ("broken", "broken"))
        self.assertIn("5 reports deleted", self.admin("delete", TEAM_PLAIN))  # the owner's way back to the team's test
        self.assertEqual(self.listed(TEAM_PLAIN)["status"], "working")

    def test_a_flood_changes_nothing_for_a_day_and_the_owner_sees_it(self):
        """Made-up reports, all at once, beside older honest ones."""
        self.start()
        broken, plain, learnt = "io.rc.gba", "com.qcxr.qcxr", "com.mechabit.quest.pierheadarcade2"  # all "working" for the team
        flushall = {"foveation": "gaze", "gpu_driver": "flushall"}
        self.reports(TEAM_PLAIN, range(1), settings={})
        self.reports(TEAM_PLAIN, range(1, 3), duration=60, settings={})
        self.reports(broken, range(5), version_code="80", **BAD)
        self.reports(plain, range(1), settings=flushall)
        self.reports(learnt, range(5), settings=OFF)
        self.reports("org.open.game", (0, 1, 2), title="")
        self.a_day_passes()
        before = json.loads(self.call("/api/v1/compat.php")[1])["games"]
        self.assertEqual([before[g]["status"] for g in (TEAM_PLAIN, broken, plain)], ["working", "broken", "working"])
        self.assertEqual((before[plain]["settings"], before[learnt]["settings"]), ({}, OFF))
        self.assertNotIn("Changes within", self.admin())

        self.reports(TEAM_PLAIN, range(10, 22), settings={}, **BAD)
        self.reports(broken, range(10, 22), version_code="99999", settings={})
        self.reports(plain, range(10, 14), settings=flushall)
        self.reports(learnt, range(10, 16), settings=OFF, outcome="gpu_hang")
        self.reports("org.open.game", range(10, 13), title="Studio X are thieves")
        self.reports("org.flood.game", range(10, 19), title="Buy at evil.example", settings=OFF)
        self.assertEqual(json.loads(self.call("/api/v1/compat.php")[1])["games"], before)
        self.assertEqual(self.call("/game.php?package=org.flood.game")[0], 404)
        page = self.call("/")[1] + self.call("/game.php?package=org.open.game")[1]
        self.assertNotIn(b"evil", page)
        self.assertNotIn(b"thieves", page)

        changes, new = self.admin().split("\n\n")[:2]
        self.assertIn("Changes within 24 hours", changes)
        for line in (f'{TEAM_PLAIN}  "Wander", 13 headsets: status, version 75 working -> broken',
                     f'{broken}  "JUST HOOPS", 17 headsets: status, version 99999 broken -> working',
                     f'{plain}  "QuestCraft", 5 headsets: learnt settings none -> version 75 gpu_driver=flushall',
                     "learnt settings version 75 foveation=off gpu_driver=sysmem -> none",
                     'org.flood.game  "org.flood.game", 9 headsets: learnt settings none -> version 75 foveation=off'):
            self.assertIn(line, changes)
        self.assertIn("on the list within 24 hours", new)
        self.assertIn('org.flood.game  no title yet, sent: "Buy at evil.example" (9), 9 headsets', new)
        self.assertIn('org.open.game  no title yet, sent: "Studio X are thieves" (3)', self.admin())

        self.admin("block", "org.flood.game")
        self.a_day_passes()  # what the owner let pass is as the tool said
        after = json.loads(self.call("/api/v1/compat.php")[1])["games"]
        self.assertEqual([after[g]["status"] for g in (TEAM_PLAIN, broken)], ["broken", "working"])
        self.assertEqual((after[plain]["settings"], after[learnt]["settings"]), ({"gpu_driver": "flushall"}, {}))
        self.assertNotIn("org.flood.game", after)
        self.assertNotIn("Changes within", self.admin())

    def test_a_headsets_older_report_counts_until_the_newer_one_does(self):
        self.start()
        package = "org.some.game"
        self.reports(package, range(3))
        self.a_day_passes()
        self.reports(package, range(3), **BAD)
        self.assertEqual(self.listed(package)["votes"], {"working": 3, "partial": 0, "broken": 0})
        self.assertIn("status, version 75 working -> broken", self.admin())
        self.database("UPDATE reports SET created_at = created_at - 86300")  # shortly before the day is over
        self.assertEqual(self.listed(package)["status"], "working")
        self.a_day_passes()
        game = self.listed(package)
        self.assertEqual((game["votes"], game["status"]), ({"working": 0, "partial": 0, "broken": 3}, "broken"))

    def test_an_older_session_that_arrives_later_does_not_replace_the_newer_one(self):
        """FrameLoad sends a report that did not get through after the next one that does."""
        self.start()
        package, now = "org.some.game", int(time.time())
        for i in range(5):
            self.report(package, f"h{i}", session_end=now - 60, settings=OFF)
            self.report(package, f"h{i}", session_end=now - 7200, settings=OFF, **BAD)
        self.a_day_passes()
        game = self.listed(package)
        self.assertEqual((game["status"], game["votes"]), ("working", {"working": 5, "partial": 0, "broken": 0}))
        self.assertEqual((game["status_by_version"]["75"]["status"], game["settings"]), ("working", OFF))

    def test_learnt_settings_need_five_headsets(self):
        self.start()
        package = "org.learnt.game"
        self.reports(package, range(5), settings=OFF)
        self.reports("org.four.game", range(4), settings=OFF)
        self.reports("com.camouflaj.salmon", range(5), settings=OFF)
        self.a_day_passes()
        game = self.listed(package)
        self.assertEqual((game["settings"], game["settings_by_version"], game["settings_source"]),
                         (OFF, {"75": OFF}, "reports"))
        self.assertIn(f'{package}  "A Game": version 75 foveation=off gpu_driver=sysmem', self.admin())  # the owner sees it
        self.assertEqual(self.listed("org.four.game")["settings"], {})
        # A game the team tested without such settings keeps what else the team noted.
        self.assertEqual(self.listed("com.camouflaj.salmon")["settings"], {**OFF, "min_frameload": "1.4.1"})

    def test_a_new_game_is_listed_by_itself_a_day_after_the_third_headset(self):
        self.start(workers=6)
        package = "org.new.game"
        title = "  Zo\u00eb's\u202e \u2067Game\u0007\n \U0001F468\u200d\U0001F469\u200d\U0001F467 " + "x" * 200
        for _ in range(2):  # the same headset counts once
            self.reports(package, range(2), title=title)
        self.a_day_passes()
        self.assertIsNone(self.listed(package))
        self.assertEqual(self.report(package, "h2", title=title)[1]["status"], "untested")
        self.assertIsNone(self.listed(package))  # the owner sees it first
        self.assertEqual(self.call(f"/game.php?package={package}")[0], 404)
        self.assertNotIn(package.encode(), self.call("/")[1])
        self.assertIn(package, self.admin())
        self.a_day_passes()

        def one(n):
            return self.report("org.busy.game", f"h{n}")[0] if n % 3 == 0 else self.call(("/", "/api/v1/compat.php")[n % 2])[0]
        with ThreadPoolExecutor(8) as pool:  # nobody reports it again, and many requests come at that moment
            answers = list(pool.map(one, range(60)))
        self.assertEqual(answers, [200] * 60)
        shown = self.listed(package)
        self.assertEqual((shown["status"], shown["reports"]), ("working", 3))
        shown = shown["title"]
        self.assertTrue(shown.startswith("Zo\u00eb's Game \U0001F468\u200d\U0001F469\u200d\U0001F467 xxx"), ascii(shown))
        self.assertLessEqual(len(shown), 120)
        self.assertIn(package.encode(), self.call("/")[1])
        self.assertIsNone(self.listed("org.busy.game"))

        self.report("org.other.game", "h0", title="\u202e\u200b\u200d")  # nothing visible
        self.admin("approve", "org.other.game")
        self.reports("org.other.game", range(3), title="Buy at evil.example")
        self.a_day_passes()
        self.assertEqual(self.listed("org.other.game")["title"], "org.other.game")

    def test_no_single_headset_names_a_game(self):
        self.start()
        package = "org.real.game"
        self.report(package, "h0", title="Buy this at evil.example", engine="Buy at evil example")
        self.reports(package, (1, 2), title="Real Game")
        self.a_day_passes()
        self.assertEqual(self.listed(package)["title"], package)  # two headsets agree
        page = self.call(f"/game.php?package={package}")[1] + self.call("/")[1]
        self.assertIn(package.encode(), page)
        self.assertNotIn(b"evil", page)
        self.assertIn('"Real Game" (2)', self.admin())
        self.report(package, "h3", title="Real Game")
        self.a_day_passes()
        self.assertEqual(self.listed(package)["title"], "Real Game")

        # The owner's word: approving takes the title most headsets sent, and says which.
        for i, title in enumerate(("Second Game", "Odd name", "Second Game")):
            self.report("org.second.game", f"h{i}", title=title)
        self.assertIn('"Second Game"', self.admin("approve", "org.second.game"))
        self.assertEqual(self.listed("org.second.game")["title"], "Second Game")
        # A title the owner takes away stays away.
        self.admin("rename", "org.second.game", "org.second.game")
        self.report("org.third.game", "h0", title="Third Game")
        self.admin("rename", "org.third.game", "Its real name")
        # So does the team's.
        self.report("com.new.teamgame", "h0", title="Its title")
        self.change_seed(("const CURATED = [", "const CURATED = [\n    ['com.new.teamgame', 'Team Title', 'Unity', 'working', '1', '', []],"))
        names = {package: "Real Game", "org.second.game": "org.second.game", "org.third.game": "Its real name",
                 "com.new.teamgame": "Team Title"}
        for name in names:
            self.reports(name, range(5), title="Studio X are thieves")
        self.a_day_passes()
        self.assertEqual({name: self.listed(name)["title"] for name in names}, names)

    def test_the_owner_hides_blocks_renames_and_deletes(self):
        self.start()
        package = "org.some.game"
        self.reports(package, range(3))
        self.a_day_passes()
        self.assertIsNotNone(self.listed(package))
        self.admin("hide", package)
        self.assertIsNone(self.listed(package))
        self.assertEqual(self.report(package, "h3")[0], 200)  # hidden: reports still count
        self.assertIsNone(self.listed(package))
        self.admin("show", package)
        self.admin("rename", package, "Its real name")
        self.report(package, "h4", title="Another name")
        self.a_day_passes()
        self.assertEqual((self.listed(package)["title"], self.listed(package)["reports"]), ("Its real name", 5))
        self.admin("block", package, "org.unseen.game")
        for name in (package, "org.unseen.game"):
            self.assertEqual(self.report(name, "h5", icon=picture(200))[0], 403)
            self.assertIsNone(self.listed(name))
        self.assertEqual(self.database("SELECT COUNT(*) FROM reports"), [(5,)])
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
        self.assertEqual(self.call(waiting["icon"][len(SITE):])[0], 200)  # a neutral picture: no other is sent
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
        self.a_day_passes()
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
            self.report("org.rare.game", f"h{i}", **BAD)
            self.a_day_passes()
            self.admin("approve", "org.rare.game")
            self.assertEqual(shown("org.rare.game"), {**hidden, "status": "untested", "updated": None})
            page = self.call("/game.php?package=org.rare.game")[1].decode()
            self.assertIn("Untested", page)
            self.assertNotIn("Version 75", page)
            self.assertNotIn("1 headset", page)
            self.assertNotIn("Team test", page)
        # From the third headset on the game's results show, and of its versions those with three.
        self.report("org.rare.game", "h2", version_code="80")
        self.a_day_passes()
        game = shown("org.rare.game")
        self.assertEqual((game["status"], game["votes"], game["reports"], game["status_by_version"], game["updated"] % 86400),
                         ("broken", {"working": 1, "partial": 0, "broken": 2}, 3, {}, 0))
        self.report("org.rare.game", "h3")
        self.a_day_passes()
        self.assertEqual(shown("org.rare.game")["status_by_version"]["75"]["reports"], 3)
        self.assertNotIn("80", shown("org.rare.game")["status_by_version"])
        page = self.call("/game.php?package=org.rare.game")[1].decode()
        self.assertNotIn("Version 80", page)
        for path in ("/", "/api.php", "/datenschutz.php", "/impressum.php"):
            status, body = self.call(path)
            self.assertEqual(status, 200)

    def test_every_text_names_what_a_report_contains(self):
        """The words for each field of a report, and when it counts: in the player's switch, on the home page and in the policy."""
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
            self.assertRegex(text, r"24 hours after it was sent|seit 24 Stunden bei uns|had it for 24 hours")

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_a_game_nobody_tested_is_no_team_test_in_the_dashboard(self):
        with open(os.path.join(ROOT, "frameload", "web", "static", "js", "app.js"), encoding="utf-8") as f:
            source = f.read()
        code = SPEAK + "".join(re.search(rf"^function {name}\(.*?^}}\n", source, re.M | re.S).group()
                       for name in ("escapeHtml", "renderCommunityNotice"))
        code += """const titles = JSON.parse(process.argv[1]).map(game => {
            const el = { style: {} }; renderCommunityNotice(el, game); return el.innerHTML.split(/<[^>]*>/)[1]; });
            process.stdout.write(JSON.stringify(titles));"""
        games = [{"status": "untested", "label": "Untested", "reports": 0}, {"status": "working", "label": "Working", "reports": 0},
                 {"status": "broken", "label": "Not working", "reports": 3, "version": "80"}]
        run = subprocess.run(["node", "-e", code, json.dumps(games)], capture_output=True, text=True, timeout=20)
        self.assertEqual(json.loads(run.stdout or "null"), ["Compatibility list: Untested", "Compatibility list: Working \u00b7 team test",
                         "Compatibility list: Not working for version 80 \u00b7 3 reports"], run.stderr)

    def test_old_reports_go_and_their_games_with_them(self):
        self.start()
        listed, mine, no_icon = "org.listed.game", "org.my.game", "org.noicon.game"
        for package in ("org.brief.game", TEAM):
            self.report(package, "h0")
        for package in (listed, mine, no_icon):
            self.reports(package, range(3))
        self.a_day_passes()
        self.assertIsNotNone(self.listed(listed))
        for package in (listed, mine):
            self.report(package, "h0", icon=picture(200))
        self.report(TEAM, "h1", icon=picture(200))
        self.admin("icon-approve", listed)
        self.admin("approve", mine)
        self.admin("icon-remove", no_icon)
        self.database("UPDATE reports SET created_at = created_at - 200 * 86400")
        self.a_day_passes()
        self.assertIsNone(self.listed(listed))  # reading the list is enough
        self.assertEqual(self.database("SELECT COUNT(*) FROM reports"), [(0,)])
        self.assertEqual(self.database("SELECT package FROM games WHERE package LIKE 'org.%' ORDER BY package"), [(mine,), (no_icon,)])
        self.assertEqual(sorted(os.path.relpath(f, self.data) for f in glob.glob(self.data + "/icons/**/*.png", recursive=True)),
                         [f"icons/waiting/{TEAM}.png", f"icons/waiting/{mine}.png"])
        self.assertIsNotNone(self.listed(mine))  # the owner's word
        self.assertIsNone(self.listed(no_icon))
        self.reports(no_icon, range(3))
        self.a_day_passes()
        self.assertIn("no-icon", self.listed(no_icon)["icon"])  # still none

    def test_a_short_look_does_not_replace_what_a_headset_said(self):
        self.start()
        package, looks = "org.good.game", {"duration": 40, "settings": DEFAULTS}
        self.reports(package, range(5), settings=OFF)
        self.reports("org.looked.at", range(3), **looks)
        self.a_day_passes()
        self.reports(package, range(5), **looks)
        self.a_day_passes()
        game = self.listed(package)
        self.assertEqual((game["status"], game["votes"], game["settings"]), ("working", {"working": 5, "partial": 0, "broken": 0}, OFF))
        self.assertEqual(game["status_by_version"]["75"]["status"], "working")
        game = self.listed("org.looked.at")  # that says nothing about it
        self.assertEqual((game["status"], game["reports"]), ("untested", 0))
        # What says something counts, however short: a crash, and a fix FrameLoad made.
        self.reports(package, range(2), duration=40, outcome="crashed")
        self.reports(package, range(2, 5), duration=40, auto_fix="foveation_off")
        self.a_day_passes()
        self.assertEqual(self.listed(package)["votes"], {"working": 0, "partial": 3, "broken": 2})

    def test_an_odd_version_code_does_not_speak_for_a_game(self):
        self.start()
        package, odd = "org.much.played", "2147483647"
        self.reports(package, range(26))
        self.reports(package, range(100, 103), version_code=odd, **BAD)
        self.reports("org.with.settings", range(26))
        self.reports("org.with.settings", range(100, 105), version_code=odd, settings=OFF)
        self.a_day_passes()
        game = self.listed(package)
        self.assertEqual((game["status"], game["status_version"]), ("working", "75"))
        self.assertEqual(game["status_by_version"][odd]["status"], "broken")  # who has it installed sees that
        self.assertEqual(self.listed("org.with.settings")["settings"], {})
        self.reports(package, range(7), version_code="80", **BAD)  # an update many have
        self.a_day_passes()
        game = self.listed(package)
        self.assertEqual((game["status"], game["status_version"]), ("broken", "80"))

    def test_what_the_owner_decides_shows_at_once(self):
        self.start(workers=4)
        package = "org.some.game"
        self.reports(package, range(3))
        self.a_day_passes()
        status, headers, _ = self.ask("/api/v1/compat.php")
        self.assertIsNotNone(self.listed(package))
        self.assertEqual(self.ask("/api/v1/compat.php", If_None_Match=headers["ETag"])[::2], (304, b""))
        self.assertEqual(self.ask("/api/v1/compat.php", If_None_Match='W/"%s-gzip"' % headers["ETag"].strip('"'))[0], 304)
        self.assertNotIn("max-age", headers["Cache-Control"])  # nor may a cache on the way keep it

        # The list is not worked out for every request: a change that nobody announced is not in it yet.
        self.database("UPDATE games SET title = 'Changed by hand' WHERE package = ?", package, keep_list=True)
        self.assertEqual(self.listed(package)["title"], "A Game")

        def places():
            return [package.encode() in self.call(path)[1] for path in ("/api/v1/compat.php", "/", "/sitemap.php")] + [
                self.call("/api/v1/compat.php?packages=" + package)[1].startswith(b'{"games":{"org.'),
                self.call("/game.php?package=" + package)[0] == 200]
        for command, shown in (("hide", False), ("show", True), ("block", False), ("show", True), ("delete", False)):
            self.assertEqual(places(), [not shown] * 5)
            self.admin(command, package)
            self.assertEqual(places(), [shown] * 5, command)
        self.assertEqual(self.ask("/api/v1/compat.php", If_None_Match=headers["ETag"])[0], 200)

    def test_a_decision_while_the_list_is_worked_out(self):
        code = (f"require '{self.site}/app/bootstrap.php'; $n = 0;"
                "$make = function () use (&$n) { if (++$n === 1) list_changed(db()); return \"list $n\"; };"
                "echo kept('x', $make), ', ', kept('x', $make), ', ', kept('x', $make);")
        run = subprocess.run(["php", "-r", code], capture_output=True, text=True, timeout=20)
        self.assertEqual(run.stdout, "list 1, list 2, list 2", run.stderr)

    def test_the_list_stays_as_short_as_frameload_can_read(self):
        self.start()
        self.call("/")
        now = int(time.time())
        db = sqlite3.connect(os.path.join(self.data, "frameload.sqlite"))
        games = [(f"org.junk{n}.game", "\U0001F600" * 120) for n in range(4500)] + [("org.liked.game", "Liked")]
        db.executemany(f"INSERT INTO games (package, title, updated_at) VALUES (?, ?, {now})", games)
        db.executemany("INSERT INTO reports (package, version_code, install_hash, ip_hash, session_end, outcome, rating, "
                       f"duration, drew, created_at) VALUES (?, ?, ?, 'i', {now}, 'quit', 'working', 600, 1, {now - 90000})",
                       [(package, "3", h) for package, _ in games for h in ("a", "b", "c")]
                       + [("org.liked.game", str(v), f"{v}-{h}") for v in range(30) for h in range(v + 3)])
        db.execute("UPDATE meta SET value = 'x' WHERE key = 'list_version'")
        db.commit()
        db.close()
        size = len(self.call("/api/v1/compat.php")[1])
        self.assertLess(size, 4 * 1024 * 1024)
        self.assertGreater(size, 3 * 1024 * 1024)
        with patch.object(compat_reports, "SERVER", self.base), patch.object(compat_reports, "_urlopen", open_url), \
                patch.object(compat_reports, "CACHE_FILE", os.path.join(self.tmp, "list.json")), \
                patch.object(compat_reports, "_sync_installed"):
            self.addCleanup(compat_reports._state.update, list=None, fetched=0.0)
            compat_reports._state.update(list={}, fetched=0.0)
            compat_reports._fetch()
            games = compat_reports._state["list"]
        self.assertIn(TEAM, games)
        self.assertEqual(len(games["org.liked.game"]["status_by_version"]), 20)
        self.assertIn("29", games["org.liked.game"]["status_by_version"])
        left = next(f"org.junk{n}.game" for n in range(4500) if f"org.junk{n}.game" not in games)
        self.assertEqual(self.listed(left), None)
        self.assertIn(left.encode(), self.call("/api/v1/compat.php?packages=" + left)[1])
        self.assertIn("Not on the list for lack of room", self.admin())

    def test_tens_of_thousands_of_made_up_games_leave_the_list_standing(self):
        self.start(options=("-d", "memory_limit=128M"))
        self.call("/")
        now = int(time.time())
        db = sqlite3.connect(os.path.join(self.data, "frameload.sqlite"))
        games = [(f"org.junk{n}.game", f"Junk {n}") for n in range(40000)] + [("org.liked.game", "Liked"), ("org.approved.game", "A")]
        db.executemany(f"INSERT INTO games (package, title, updated_at) VALUES (?, ?, {now})", games)
        db.execute("UPDATE games SET state = 'approved' WHERE package = 'org.approved.game'")
        db.executemany("INSERT INTO reports (package, version_code, install_hash, ip_hash, session_end, outcome, rating, "
                       f"duration, drew, created_at) VALUES (?, '3', ?, 'i', {now}, 'quit', 'working', 600, 1, {now - 90000})",
                       [(package, h) for package, _ in games[:40000] for h in "abc"] + [("org.liked.game", h) for h in "abcd"])
        db.execute("UPDATE meta SET value = 'x' WHERE key = 'list_version'")
        db.commit()
        db.close()
        status, answer = self.call("/api/v1/compat.php")
        self.assertEqual(status, 200)
        listed = json.loads(answer)["games"]
        self.assertLessEqual({TEAM, "org.liked.game", "org.approved.game"}, set(listed))
        self.assertLessEqual(len(listed), 5000)
        for path in ("/", "/sitemap.php", "/game.php?package=org.junk39999.game"):
            self.assertEqual(self.call(path)[0], 200, path)
        tool = subprocess.run(["php", "-d", "memory_limit=128M", os.path.join(self.site, "app", "admin.php")], capture_output=True,
                              text=True, timeout=60)
        self.assertEqual((tool.returncode, tool.stderr), (0, ""))
        self.assertIn("On the list without your word: approve, hide or block (4000", tool.stdout)

    def test_masses_of_made_up_versions_leave_the_list_standing(self):
        self.start(options=("-d", "memory_limit=128M"))
        self.call("/")
        now = int(time.time())
        db = sqlite3.connect(os.path.join(self.data, "frameload.sqlite"))
        games = [f"org.junk{n}.game" for n in range(4900)] + ["org.liked.game"]
        db.executemany(f"INSERT INTO games (package, title, updated_at) VALUES (?, ?, {now})", [(g, g) for g in games])
        db.executemany("INSERT INTO reports (package, version_code, install_hash, ip_hash, session_end, outcome, rating, foveation, "
                       f"duration, drew, created_at) VALUES (?, ?, ?, 'i', ?, 'quit', 'working', 'off', 600, 1, {now - 90000})",
                       [(g, str(v), "abc"[v % 3], now - v) for g in games[:-1] for v in range(24)]
                       + [("org.liked.game", "7", h, now) for h in "abc"])
        db.execute("UPDATE meta SET value = 'x' WHERE key = 'list_version'")
        db.commit()
        db.close()
        status, answer = self.call("/api/v1/compat.php")
        self.assertEqual(status, 200)
        listed = json.loads(answer)["games"]
        self.assertEqual((listed["org.junk0.game"]["reports"], listed["org.junk0.game"]["status_by_version"]), (3, {}))
        self.assertEqual(listed["org.liked.game"]["status_by_version"]["7"]["reports"], 3)

    def test_the_hourly_limits_know_a_connection_not_an_address(self):
        self.config("'reports_per_hour_per_ip' => 3, 'icon_uploads_per_hour_per_ip' => 2, 'trusted_proxies' => ['127.0.0.1']")
        self.start()

        def send(address, times=1, **kw):
            self.headers = {"X-Forwarded-For": address}
            return [self.report(TEAM, str(uuid.uuid4()), **kw)[0] for _ in range(times)]
        self.assertEqual(send("2001:db8:1:1::1", 2) + send("2001:db8:1:1:ffff::2", 2), [200, 200, 200, 429])
        for net in range(2, 6):
            self.assertEqual(send(f"2001:db8:1:{net}::1", 3), [200] * 3)
        self.assertEqual(send("2001:db8:1:77::1"), [429])  # five times as much for the whole /48
        self.assertEqual(send("2001:db8:2:1::1"), [200])
        self.assertEqual(send("192.0.2.1", 3) + send("::ffff:192.0.2.1") + send("192.0.2.2"), [200, 200, 200, 429, 200])
        # What the sender itself wrote into the header is not believed, only what the proxy added.
        self.assertEqual(send("198.51.100.7, 192.0.2.1"), [429])

        self.assertEqual(self.report(TEAM, "x")[0], 429)
        self.headers = {"X-Forwarded-For": "192.0.2.9"}  # icons: each try counts, refused ones too
        errors = [json.loads(self.call("/api/v1/icon.php", {"package": TEAM, "icon": "bm90IGFuIGltYWdl"})[1])["error"] for _ in range(3)]
        self.assertEqual(errors[2], "too many icons, try later")
        self.assertNotIn("too many", errors[0] + errors[1])

    def test_a_proxy_is_known_by_its_address_however_the_server_writes_it(self):
        code = (f"$_SERVER = ['REMOTE_ADDR' => $argv[1], 'HTTP_X_FORWARDED_FOR' => '192.0.2.1'];"
                f"require '{self.site}/app/bootstrap.php'; echo client_ip();")
        self.config("'trusted_proxies' => ['127.0.0.1']")
        for caller, sender in (("127.0.0.1", "192.0.2.1"), ("::ffff:127.0.0.1", "192.0.2.1"), ("::ffff:192.0.2.9", "192.0.2.9")):
            self.assertEqual(subprocess.run(["php", "-r", code, caller], capture_output=True, text=True, timeout=20).stdout, sender)

    def test_nobody_is_believed_about_their_address_without_a_proxy(self):
        self.config("'reports_per_hour_per_ip' => 3")
        self.start()
        answers = []
        for n in range(4):
            self.headers = {"X-Forwarded-For": f"192.0.2.{n}"}
            answers.append(self.report(TEAM, f"h{n}")[0])
        self.assertEqual(answers, [200, 200, 200, 429])

    def test_web_pages_cannot_make_their_visitors_report(self):
        self.start()
        self.call("/")  # makes the database
        body = {"install_id": str(uuid.uuid4()), "package": TEAM, "outcome": "quit", "session_end": self.clock, "duration": 5}
        for path in ("/api/v1/report.php", "/api/v1/icon.php"):
            for headers, code in (({"Origin": "https://evil.example"}, 403), ({"Sec_Fetch_Site": "cross-site"}, 403),
                                  ({"Content_Type": "text/plain"}, 415), ({"Content_Type": "application/x-www-form-urlencoded"}, 415)):
                self.assertEqual(self.ask(path, body, **headers)[0], code)
            status, headers, _ = self.ask(path, method="OPTIONS", Origin="https://evil.example")
            self.assertEqual((status, [h for h in headers if h.lower().startswith("access-control")]), (405, []))
        self.assertEqual(self.database("SELECT COUNT(*) FROM reports"), [(0,)])
        self.assertEqual(self.ask("/api/v1/compat.php", Origin="https://other.example")[1]["Access-Control-Allow-Origin"], "*")
        # What FrameLoad itself sends arrives.
        raw = {"compat": {"share": True, "install_id": str(uuid.uuid4())}}
        record = {"package": TEAM, "outcome": "quit", "end": self.clock, "duration": 300, "frames": {"drew": True}, "settings": DEFAULTS}
        with patch.object(compat_reports, "SERVER", self.base), patch.object(compat_reports, "_urlopen", open_url), \
                patch.object(compat_reports, "CACHE_FILE", os.path.join(self.tmp, "list.json")), \
                patch.object(compat_reports.Config, "get", return_value=type("C", (), {"raw": raw})()):
            self.assertEqual((compat_reports.send(record, {"package": TEAM}) or {}).get("rating"), "working")

    def test_games_that_leave_the_teams_list(self):
        self.start()
        gone, played, kept = "com.gone.game", "com.played.game", "com.kept.game"
        added = "".join(f"\n    ['{p}', 'Its Title', 'Unity', 'broken', '1', 'A note.', ['foveation' => 'off']]," for p in (gone, played, kept))
        self.change_seed(("const CURATED = [", "const CURATED = [" + added))
        self.assertEqual(self.listed(gone)["note"], "A note.")
        self.report(gone, "h0", icon=picture(200))
        self.database("DELETE FROM reports")
        self.reports(played, range(3))
        self.a_day_passes()
        self.admin("approve", kept)
        self.change_seed(("const CURATED = [" + added, "const CURATED = ["))
        self.assertIsNone(self.listed(gone))
        self.assertEqual(self.database("SELECT COUNT(*) FROM games WHERE package = ?", gone), [(0,)])
        self.assertEqual(glob.glob(self.data + "/icons/waiting/*.png"), [])
        game = self.listed(played)  # what headsets reported stands
        self.assertEqual((game["status"], game["title"], game["settings"], game["tested_version"]), ("working", "Its Title", {}, ""))
        self.assertEqual(self.listed(kept)["status"], "untested")

    def test_unofficial_ports_stay_off_the_list(self):
        self.start()
        packages = ["com.Zhes.RickAndMortyVR", "com.mrf.zephyrinteractive.planeinaroom", "com.portalVR.source"]
        for package in packages:
            self.reports(package, range(4))
        self.a_day_passes()
        self.assertEqual([self.listed(p) for p in packages], [None] * 3)
        self.assertNotIn("new", self.admin("list"))  # nothing for the owner to decide
        self.admin("show", packages[0])  # but the owner may
        self.database("DELETE FROM meta WHERE key = 'curated_hash'")  # the list is applied again
        self.assertEqual([self.listed(p) is None for p in packages], [False, True, True])

    def test_deleting_an_unofficial_port_does_not_put_it_back(self):
        self.start()
        package = "com.portalVR.source"
        self.reports(package, range(3))
        self.assertIn("3 reports", self.admin("delete", package))
        self.assertEqual(self.database("SELECT COUNT(*) FROM reports"), [(0,)])
        self.reports(package, range(3))
        self.a_day_passes()
        self.assertIsNone(self.listed(package))
        self.admin("block", package)
        self.admin("delete", package)
        self.assertEqual(self.report(package, "h9")[0], 403)  # still blocked

    def test_the_teams_other_settings_are_in_every_versions(self):
        self.start()
        self.change_seed(("     ['min_frameload' => '1.4.1']],", "     ['min_frameload' => '1.4.1', 'hide_space_warp' => true]],"))
        self.reports("com.camouflaj.salmon", range(5), settings=OFF)
        self.a_day_passes()
        game = self.listed("com.camouflaj.salmon")
        self.assertEqual(game["settings"], {**OFF, "min_frameload": "1.4.1", "hide_space_warp": True})
        self.assertEqual(game["settings_by_version"], {"75": game["settings"]})

    def test_a_site_without_a_secret_makes_a_key_for_addresses(self):
        for public in ("change-me", "replace-with-a-long-random-string"):
            self.config("'reports_per_hour_per_ip' => 9", secret=public)
            self.start(workers=4)
            with ThreadPoolExecutor(4) as pool:
                self.assertEqual(list(pool.map(lambda n: self.report(TEAM, f"{public}{n}", session_end=self.clock - n)[0], range(4))), [200] * 4)
            address, install = self.database("SELECT ip_hash, install_hash FROM reports ORDER BY id DESC")[0]
            for text in ("ip:127.0.0.1", "ip:7f000001"):
                self.assertNotIn(address[16:], hmac.new(public.encode(), text.encode(), hashlib.sha256).hexdigest())
            self.assertIn(install, [hmac.new(public.encode(), f"install:{uuid.uuid5(uuid.NAMESPACE_DNS, public + str(n))}".encode(),
                                             hashlib.sha256).hexdigest() for n in range(4)])  # so no headset counts twice
        self.assertEqual(self.database("SELECT COUNT(DISTINCT ip_hash) FROM reports"), [(1,)])
        for options in ((), ("-d", "disable_functions=link,symlink")):  # as many hosts have it
            self.assertEqual(glob.glob(self.data + "/secret*"), [self.data + "/secret.php"])
            self.assertEqual(os.stat(self.data + "/secret.php").st_mode & 0o777, 0o600)
            os.remove(self.data + "/secret.php")
            self.start(options=options)
            self.assertEqual(self.report(TEAM, "h0")[0], 200)

    def test_an_engines_default_icon_is_refused_and_a_games_own_is_not(self):
        self.start()
        cube = picture(0, background=(0, 0, 0), logo=(225, 225, 225), box=(24, 24, 71, 71))
        logo = picture(0, background=(20, 8, 40), logo=(255, 190, 40), box=(24, 24, 71, 71))
        self.assertIn("default icon", self.report(TEAM, "h0", icon=cube)[1]["icon"])
        self.assertEqual(self.report(TEAM, "h0", icon=logo)[1]["icon"], "waiting")

    def test_odd_values_in_a_report(self):
        self.start()
        self.assertEqual(self.report("org.a.game", "h0", title="I <3 VR & \"more\"")[0], 200)
        self.assertEqual(self.database("SELECT title FROM reports"), [("I <3 VR & \"more\"",)])
        self.assertEqual(self.report("org.a.game", "h1", outcome=["quit"])[0], 422)
        for package in (["org.a.game"], "org.a.game\n"):
            self.assertEqual(self.report(package, "h1")[0], 422)
        self.assertEqual(self.report("org.a.game", "h2", title=["x"], settings={"gpu_driver": ["sysmem"], "foveation": ["off"]})[0], 200)
        self.assertEqual(self.report("org.a.game", "h3", version_code=["1"], fps=[1], duration=[1], auto_fix=[1], icon=["x"])[0], 200)
        self.assertEqual(self.call("/api/v1/icon.php", {"package": ["org.a.game"], "icon": "x"})[0], 422)
        for path in ("/game.php?package[]=a.b", "/icon.php?package[]=a.b"):
            self.assertEqual(self.call(path)[0], 404)
        self.assertEqual(json.loads(self.call("/api/v1/compat.php?packages[]=a.b")[1])["games"], {})

    def test_links_and_what_search_engines_read(self):
        self.start()
        self.report(TEAM, "h0", icon=picture(200))
        self.admin("icon-approve", TEAM)
        self.headers = {"Host": "evil.example"}
        self.assertNotIn(b"evil", self.ask("/api/v1/compat.php")[2])
        game = self.listed(TEAM)
        self.assertEqual(game["url"], f"{SITE}/game.php?package={TEAM}")
        for path, image in (("/", "/assets/img/hero.jpg"), ("/api.php", "/assets/img/hero.jpg"), ("/impressum.php", ""),
                            ("/datenschutz.php", ""), (f"/game.php?package={TEAM}", game["icon"][len(SITE):].replace("&", "&amp;"))):
            page = self.call(path)[1].decode()
            self.assertIn(f'<link rel="canonical" href="{SITE}{path}">', page)
            self.assertIn(f'<meta property="og:image" content="{SITE}{image}', page)
            self.assertNotIn("evil", page)
        for path in ("/impressum.php", "/datenschutz.php"):
            german, english = self.call(path)[1].decode().split('<hr id="english">')
            self.assertIn('<div lang="de">', german)
            self.assertEqual(german.split('<div lang="de">')[1].count("</div>"), 1)
            self.assertNotIn('lang="de"', english)
        self.assertNotIn("canonical", self.call("/game.php?package=org.not.there")[1].decode())
        self.assertIn(f"Sitemap: {SITE}/sitemap.php", self.call("/robots.txt")[1].decode())
        self.report("org.new.game", "h0")
        self.admin("approve", "org.new.game")  # without results
        places = [e.text for e in xml.etree.ElementTree.fromstring(self.call("/sitemap.php")[1]).iter() if e.tag.endswith("loc")]
        self.assertIn(game["url"], places)
        self.assertIn(SITE + "/", places)
        self.assertNotIn(f"{SITE}/game.php?package=org.new.game", places)

    def test_every_file_is_php_and_a_missing_extension_is_named(self):
        for folder, _, names in os.walk(self.site):
            for name in names:
                if name.endswith(".php"):
                    run = subprocess.run(["php", "-l", os.path.join(folder, name)], capture_output=True, text=True, timeout=20)
                    self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        bare = subprocess.run(["php", "-n", "-m"], capture_output=True, text=True, timeout=20).stdout.split()
        if "mbstring" in bare and "pdo_sqlite" in bare:
            self.skipTest("this PHP has its extensions built in")
        self.start(options=("-n",))
        self.assertEqual((self.call("/")[0], self.call("/api/v1/compat.php")[0]), (503, 503))
        self.assertFalse(json.loads(self.call("/api/v1/report.php", {})[1])["ok"])
        self.assertNotIn(b"extension", self.call("/")[1])
        with open(self.errors, encoding="utf-8") as f:
            self.assertRegex(f.read(), "PHP's (pdo_sqlite|mbstring) extension is missing")
        os.remove(self.errors)

    def test_a_broken_database_shows_no_details(self):
        with open(os.path.join(self.data, "frameload.sqlite"), "w") as f:
            f.write("no database " * 100)
        self.start()
        for path in ("/", "/api/v1/compat.php"):
            status, body = self.call(path)
            self.assertEqual(status, 503)
            self.assertNotIn(b"PDO", body)
        with open(self.errors, encoding="utf-8") as f:
            self.assertIn("file is not a database", f.read())
        os.remove(self.errors)

    def test_a_database_that_cannot_be_changed_is_not_waited_for(self):
        path = os.path.join(self.data, "frameload.sqlite")
        db = sqlite3.connect(path)
        db.executescript(OLD_SCHEMA)
        db.close()
        code = (f"require '{self.site}/app/bootstrap.php'; $pdo = new PDO('sqlite:{path}', null, null, "
                "[PDO::SQLITE_ATTR_OPEN_FLAGS => PDO::SQLITE_OPEN_READONLY]); $start = microtime(true);"
                "try { write_ahead($pdo); } catch (PDOException $e) { echo $e->getMessage(), '|', microtime(true) - $start; }")
        said, seconds = subprocess.run(["php", "-r", code], capture_output=True, text=True, timeout=20).stdout.split("|")
        self.assertIn("readonly", said)
        self.assertLess(float(seconds), 2)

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
        # A 2D app: what its report says about its picture gives the site the rating FrameLoad has.
        records = [{"package": TEAM, "kind": "2d", "outcome": o, "duration": d, "frames": {"drew": None}, "auto_fix": "", "settings": {}}
                   for o, d, w, f in sessions if w and not f]
        with patch.object(compat_reports, "_install_id", return_value="x"):
            sent = [compat_reports.payload(record, {"package": TEAM}) for record in records]
        run = subprocess.run(["php", "-r", code, json.dumps([(s["outcome"], s["duration"], s["drew"], "") for s in sent])],
                             capture_output=True, text=True, timeout=20)
        rated = json.loads(run.stdout)
        self.assertEqual(rated, [compat_reports.rating(record) for record in records])
        self.assertEqual({r for r, s in zip(rated, sent) if s["outcome"] == "quit" and s["duration"] >= 120}, {"working"})


if __name__ == "__main__":
    unittest.main()
