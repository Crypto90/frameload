"""Send to GitHub: the token kept on the headset only, the issue a report becomes, one issue per problem
(later sessions with the same signature become comments), what the player is shown before anything is posted, and
the routes the dashboard uses."""
from __future__ import annotations
import tests  # noqa: F401 - first: a throwaway home folder and no network

import http.client
import io
import json
import os
import stat
import sys
import threading
import time
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_sessions import NATIVE_CRASH, PACING, PKG, START_PROC, TOMBSTONE, SessionCase  # noqa: E402

from frameload.config import Config  # noqa: E402
from frameload.manager import github_reports, sessions  # noqa: E402
from frameload.server import FrameLoadApiHandler  # noqa: E402
from frameload.system import privacy  # noqa: E402

TOKEN = "github_pat_" + "A1b2C3d4" * 6
REAL_URLOPEN = github_reports._urlopen  # GitHubCase puts FakeGitHub in its place


class Response(io.BytesIO):
    def __init__(self, status, payload):
        super().__init__(json.dumps(payload).encode() if payload is not None else b"")
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeGitHub:
    """api.github.com as far as FrameLoad uses it: one repository with issues and comments."""

    def __init__(self):
        self.issues = {}
        self.comments = []
        self.requests = []
        self.refuse_labels = False
        self.status = None  # answer every request with this status
        self.repo = {"private": False}  # what it says about the repository
        self.old_name = ""  # it was called that before: GET is led on, a POST is not
        self.lose_answers = False  # it takes what is posted, and the connection breaks

    def __call__(self, req, timeout=None):
        method, url = req.get_method(), req.full_url
        body = json.loads(req.data) if req.data else None
        self.requests.append((method, url, body, dict(req.header_items())))
        assert url.startswith("https://api.github.com/"), url
        path = url[len("https://api.github.com"):]
        if self.old_name and path.startswith(f"/repos/{self.old_name}"):
            if method == "POST":
                raise urllib.error.HTTPError(url, 307, "no", {}, io.BytesIO(b'{"message": "Moved Permanently"}'))
            path = path.replace(self.old_name, "Crypto90/frameload", 1)
        if self.status:
            raise urllib.error.HTTPError(url, self.status, "no", {}, io.BytesIO(b'{"message": "Bad credentials"}'))
        if method == "GET" and path == "/repos/Crypto90/frameload":
            return Response(200, {"full_name": "Crypto90/frameload", "has_issues": True, **self.repo})
        if method == "GET" and path.startswith("/repos/Crypto90/frameload/issues?"):
            return Response(200, [i for i in self.issues.values() if i["state"] == "open"])
        if method == "GET" and "/comments?" in path:
            return Response(200, [{"body": body, "html_url": f"c{n}"} for n, body in self.comments if f"/issues/{n}/" in path])
        if method == "GET" and path.startswith("/repos/Crypto90/frameload/issues/"):
            return Response(200, self.issues[int(path.rsplit("/", 1)[1])])
        if method == "POST" and path == "/repos/Crypto90/frameload/issues":
            if self.refuse_labels and "labels" in body:
                raise urllib.error.HTTPError(url, 422, "no", {}, io.BytesIO(b'{"message": "Validation Failed"}'))
            number = len(self.issues) + 1
            self.issues[number] = {"number": number, "state": "open", "body": body["body"], "title": body["title"],
                                   "labels": body.get("labels", []),
                                   "html_url": f"https://github.com/Crypto90/frameload/issues/{number}"}
            if self.lose_answers:
                raise TimeoutError("timed out")
            return Response(201, self.issues[number])
        if method == "POST" and path.endswith("/comments"):
            number = int(path.split("/")[-2])
            self.comments.append((number, body["body"]))
            if self.lose_answers:
                raise http.client.IncompleteRead(b"{")
            return Response(201, {"html_url": f"https://github.com/Crypto90/frameload/issues/{number}#c{len(self.comments)}"})
        raise AssertionError(f"unexpected {method} {path}")

    def posted(self):
        return [body for method, _, body, _ in self.requests if method == "POST"]


class GitHubCase(SessionCase):
    def setUp(self):
        super().setUp()
        self.github = FakeGitHub()
        cfg = Config.get()
        saved = cfg.raw.get("reports")
        self.addCleanup(lambda: cfg.raw.__setitem__("reports", saved) if saved is not None else cfg.raw.pop("reports", None))
        cfg.raw.pop("reports", None)
        for p in (patch.object(github_reports, "TOKEN_FILE", os.path.join(self.tmp, "github_token")),
                  patch.object(github_reports, "STATE_FILE", os.path.join(self.tmp, "github_reports.json")),
                  patch.object(github_reports, "_urlopen", self.github),
                  patch.dict(github_reports._prepared, clear=True),
                  patch.object(Config, "save")):
            p.start()
            self.addCleanup(p.stop)

    def crash(self, ago=10):
        _, end = self.session([START_PROC, PACING, NATIVE_CRASH], crash=TOMBSTONE, ago=ago)
        sessions.finalize(PKG)
        return end

    @staticmethod
    def send(*args, **kwargs):
        """The player looks at the text and sends it."""
        shown = github_reports.prepare(*args, **kwargs)
        return github_reports.send(shown["id"]) if "id" in shown else shown


class TestToken(GitHubCase):
    def test_the_token_stays_in_its_own_file_and_never_comes_back(self):
        res = github_reports.save_settings({"token": f"  {TOKEN}\n", "repo": "https://github.com/Crypto90/frameload.git"})
        self.assertEqual(res, {"repo": "Crypto90/frameload", "default_repo": "Crypto90/frameload", "configured": True,
                               "hint": "...C3d4"})
        self.assertNotIn(TOKEN, json.dumps(Config.get().raw))  # GET /api/config hands the config out
        with open(github_reports.TOKEN_FILE, encoding="utf-8") as f:
            self.assertEqual(f.read().strip(), TOKEN)
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(os.stat(github_reports.TOKEN_FILE).st_mode), 0o600)

        with self.assertRaises(ValueError):
            github_reports.save_settings({"token": "my password"})
        with self.assertRaises(ValueError):
            github_reports.save_settings({"repo": "not a repo/../x"})
        self.assertTrue(github_reports.settings()["configured"])  # a refused token leaves the old one

        self.assertFalse(github_reports.save_settings({"clear": True})["configured"])
        self.assertFalse(os.path.exists(github_reports.TOKEN_FILE))

    def test_test_asks_github_with_the_token(self):
        github_reports.save_settings({"token": TOKEN})
        res = github_reports.check()
        self.assertTrue(res["success"], res)
        method, url, _, headers = self.github.requests[0]
        self.assertEqual((method, url), ("GET", "https://api.github.com/repos/Crypto90/frameload"))
        self.assertEqual(headers["Authorization"], f"Bearer {TOKEN}")
        self.assertNotIn(TOKEN, json.dumps(res))

        self.github.status = 401
        res = github_reports.check()
        self.assertFalse(res["success"])
        self.assertIn("refused the token", res["error"])


    def test_a_redirect_takes_the_token_to_github_only(self):
        github_reports.save_settings({"token": TOKEN})
        seen, leads_to = [], {}

        class Stand(BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append((self.server.server_address[1], self.path, self.headers.get("Authorization")))
                self.send_response(301 if self.path in leads_to else 200)
                self.send_header("Location", leads_to.get(self.path, ""))
                self.end_headers()
                self.wfile.write(b'{"full_name": "a/b"}')

            def log_message(self, *args):
                pass
        servers = [ThreadingHTTPServer(("127.0.0.1", 0), Stand) for _ in range(2)]
        for server in servers:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
        github, other = (server.server_address[1] for server in servers)
        with patch.object(github_reports, "API", f"http://127.0.0.1:{github}"), patch.object(github_reports, "_urlopen", REAL_URLOPEN):
            leads_to["/old"] = f"http://127.0.0.1:{github}/new"  # a renamed repository
            self.assertEqual(github_reports._request("GET", "/old"), (200, {"full_name": "a/b"}))
            leads_to["/old"] = f"http://127.0.0.1:{other}/new"
            self.assertEqual(github_reports._request("GET", "/old")[0], 301)
        self.assertEqual(seen, [(github, path, f"Bearer {TOKEN}") for path in ("/old", "/new", "/old")])


class TestSend(GitHubCase):
    def setUp(self):
        super().setUp()
        github_reports.save_settings({"token": TOKEN})

    def test_without_a_token_nothing_is_sent(self):
        github_reports.save_settings({"clear": True})
        self.crash()
        res = self.send(PKG)
        self.assertEqual(res, {"success": False, "error": github_reports.NO_TOKEN})
        self.assertEqual(self.github.requests, [])

    def test_a_crash_becomes_an_issue_once(self):
        self.write("dashboard.log", "12:00:01 waiting for the first picture\nresult: hidden 1\n")
        self.write(".last_launch", json.dumps({"time": int(time.time()) - 320, "via": "direct", "pending": True}))
        end = self.crash()
        res = self.send(PKG, note=f"Crashed when I opened the map, see {os.path.expanduser('~')}/x")
        self.assertEqual((res["success"], res["number"], res["comment"]), (True, 1, False))
        issue = self.github.issues[1]
        self.assertTrue(issue["title"].startswith("Test Game crashed"), issue["title"])
        self.assertIn(PKG, issue["title"])
        self.assertEqual(issue["labels"], ["crash-report", "crash"])
        body = issue["body"]
        self.assertLess(len(body), 65536)
        self.assertIn(f"frameload-signature: {res['signature']}", body)
        self.assertIn("**Cause:**", body)
        self.assertIn("SIGSEGV", body)
        self.assertIn("libgallium_dri.so", body)  # the backtrace
        self.assertIn("result: hidden 1", body)  # Steam's menu at the start, kept with the session
        self.assertIn("directly by FrameLoad", body)
        self.assertIn("Crashed when I opened the map", body)
        home = os.path.expanduser("~")
        if len(home) > 1:
            self.assertNotIn(home, body)

        again = self.send(PKG)  # the same session: no second issue
        self.assertEqual((again["already"], again["number"]), (True, 1))
        self.assertEqual(len(self.github.issues), 1)
        self.assertEqual(self.github.comments, [])
        self.assertIn(f"{PKG}:{end}", github_reports._state()["sent"])

    def test_the_same_crash_again_is_a_comment_on_its_issue(self):
        self.crash(ago=30)
        first = self.send(PKG)
        self.crash(ago=10)  # a later session, same game version, same crash place
        second = self.send(PKG)
        self.assertEqual((second["number"], second["comment"]), (first["number"], True))
        self.assertEqual(len(self.github.issues), 1)
        self.assertTrue(self.github.comments[0][1].startswith("**Seen again.**"))

        # FrameLoad forgot its own record (reinstalled): the open issue is found by its signature.
        os.remove(github_reports.STATE_FILE)
        self.crash(ago=2)
        third = self.send(PKG)
        self.assertEqual((third["number"], third["comment"]), (first["number"], True))

    def test_a_crash_after_its_issue_was_closed_opens_a_new_one(self):
        self.crash(ago=30)
        self.send(PKG)
        self.github.issues[1]["state"] = "closed"  # fixed, or so it seemed
        self.crash(ago=10)
        res = self.send(PKG)
        self.assertEqual((res["number"], res["comment"]), (2, False))
        self.assertIn("**Earlier issue:** #1 (closed)", self.github.issues[2]["body"])

    def test_after_a_closed_issue_the_one_somebody_opened_since_gets_the_comment(self):
        self.crash(ago=30)
        first = self.send(PKG)
        self.github.issues[1]["state"] = "closed"
        self.github.issues[2] = dict(self.github.issues[1], number=2, state="open",  # sent from another headset
                                     html_url="https://github.com/Crypto90/frameload/issues/2")
        self.assertIn(first["signature"], self.github.issues[2]["body"])
        self.crash(ago=10)
        res = self.send(PKG)
        self.assertEqual((res["number"], res["comment"]), (2, True))
        self.assertEqual(len(self.github.issues), 2)
        self.assertNotIn("Earlier issue", self.github.comments[0][1])

    def test_the_log_of_a_running_game_is_sent_once(self):
        self.write(".last_played", f"{int(time.time()) - 60}\n")
        self.write("launch.log", "\n".join([START_PROC, PACING]) + "\n")
        first = self.send(PKG, source="live")
        self.write("launch.log", "\n".join([START_PROC, PACING, PACING]) + "\n")  # it goes on writing
        again = self.send(PKG, source="live")
        self.assertEqual((again.get("already"), again["number"]), (True, first["number"]))
        self.assertEqual((len(self.github.issues), self.github.comments), (1, []))
        # Another problem in it is news, and so is the next start.
        self.write("launch.log", "\n".join([START_PROC, "App installation failed!"]) + "\n")
        self.assertEqual(self.send(PKG, source="live")["number"], 2)
        self.write(".last_played", f"{int(time.time())}\n")
        self.assertTrue(self.send(PKG, source="live")["comment"])

    def test_nothing_in_an_issue_names_the_player(self):
        home, host = "/home/marlene", "Wohnzimmer"
        self.dep.update(title="Test Game of marlene@example.org", version_name="1.40.6.2")
        self.write(".launch_error", f"Game files missing at {home}/Applications/x (storage not mounted?) on {host}\n")
        with patch.object(privacy, "HOME", home), patch.object(privacy.socket, "gethostname", return_value=host), \
                patch.object(privacy.getpass, "getuser", return_value="marlene"):
            sessions.finalize(PKG)
            self.send(PKG, note=f"it says {home}/x")
        issue = self.github.issues[1]
        self.assertIn("**Cause:** Game files missing at ~/Applications/x", issue["body"])
        self.assertIn("1.40.6.2", issue["title"])
        self.assertEqual(issue["body"].count("1.40.6.2"), 2)  # the game's version is no address
        for text in (issue["body"], issue["title"]):
            for name in (home, "marlene", host):
                self.assertNotIn(name.lower(), text.lower())

    def test_a_label_github_refuses_does_not_stop_the_report(self):
        self.github.refuse_labels = True
        self.crash()
        res = self.send(PKG)
        self.assertTrue(res["success"], res)
        self.assertEqual(self.github.issues[1]["labels"], [])

    def test_a_refused_token_sends_nothing_and_remembers_nothing(self):
        self.crash()
        self.github.status = 403
        res = self.send(PKG)
        self.assertFalse(res["success"])
        self.assertIn("Issues: read and write", res["error"])
        self.assertEqual(github_reports._state()["sent"], {})

    def test_a_long_log_with_backticks_still_fits(self):
        lines = [START_PROC, PACING] + [f"line {i} ```` {'x' * 200}" for i in range(2000)] + [NATIVE_CRASH]
        self.session(lines, crash=TOMBSTONE)
        sessions.finalize(PKG)
        self.send(PKG)
        body = self.github.issues[1]["body"]
        self.assertLessEqual(len(body), github_reports.BODY_MAX)
        self.assertIn("`````text\n", body)  # a fence longer than any run of backticks in the log
        self.assertTrue(body.rstrip().endswith("</sub>"))

    def test_without_a_recorded_session_the_current_log_is_sent(self):
        self.write("launch.log", "\n".join([START_PROC, PACING]) + "\n")
        self.write("show.log", f"{time.strftime('%Y-%m-%d %H:%M:%S')} Show: reopened; started via direct; menu open: True\n")
        res = self.send(PKG, source="live")
        self.assertTrue(res["success"], res)
        body = self.github.issues[1]["body"]
        self.assertIn("no finished session recorded", body)
        self.assertIn("Show: reopened", body)  # the presses of Show belong in the report


class TestLookFirst(GitHubCase):
    """What prepare() shows is what send() posts, or nothing is posted."""

    def setUp(self):
        super().setUp()
        github_reports.save_settings({"token": TOKEN})

    def test_what_is_posted_is_what_was_shown(self):
        self.crash(ago=30)
        shown = github_reports.prepare(PKG, note="\u00e4 \u4e16 \U0001f600 \"quoted\"\r\n\ttab")
        self.assertEqual((shown["success"], shown["comment"], shown["number"], shown["repo"], shown["public"]),
                         (True, False, None, "Crypto90/frameload", True))
        self.assertEqual(self.github.posted(), [])  # nothing is sent by looking
        self.assertNotIn(TOKEN, json.dumps(shown))
        # Whatever changes meanwhile, the text does not.
        self.dep.update(title="Another Name", version_name="9.9")
        self.write("dashboard.log", "written later\n")
        res = github_reports.send(shown["id"])
        self.assertEqual((res["success"], res["number"]), (True, 1), res)
        self.assertEqual(self.github.posted(), [{key: shown[key] for key in ("title", "body", "labels")}])

        self.crash(ago=10)
        self.dep.update(title="Test Game", version_name="1.0")
        shown = github_reports.prepare(PKG)
        self.assertEqual((shown["comment"], shown["number"]), (True, 1))
        self.assertNotIn("title", shown)  # a comment has none
        self.assertTrue(github_reports.send(shown["id"])["comment"])
        self.assertEqual(self.github.posted()[1:], [{"body": shown["body"]}])

    def test_who_can_read_it(self):
        self.crash()
        for says, public in (({"private": True}, False), ({"private": False}, True), ({}, None), ({"private": "x"}, None)):
            self.github.repo = says
            self.assertIs(github_reports.prepare(PKG)["public"], public, says)
        answers, asked = self.github, []

        def not_told(req, timeout=None):
            if req.full_url.endswith("/repos/Crypto90/frameload"):
                asked.append(req)
                raise urllib.error.HTTPError(req.full_url, 404, "no", {}, io.BytesIO(b"{}"))
            return answers(req, timeout)
        with patch.object(github_reports, "_urlopen", not_told):
            shown = github_reports.prepare(PKG)
        self.assertEqual((shown["success"], shown["public"], len(asked)), (True, None, 1))
        self.github.repo = {"has_issues": False}
        self.assertIn("Issues are turned off", github_reports.prepare(PKG)["error"])

    def test_a_text_that_is_gone_is_not_sent(self):
        self.crash()
        shown = github_reports.prepare(PKG)
        for nothing in ("", "x" * 22, PKG):
            self.assertTrue(github_reports.send(nothing)["look_again"])
        with patch.object(github_reports, "PREPARED_SECONDS", -1):  # 15 minutes later
            res = github_reports.send(shown["id"])
        self.assertEqual((res["success"], res["look_again"]), (False, True))
        self.assertIn("15 minutes", res["error"])
        first = github_reports.prepare(PKG)
        later = [github_reports.prepare(PKG) for _ in range(github_reports.PREPARED_MAX)]
        self.assertEqual(len(github_reports._prepared), github_reports.PREPARED_MAX)
        self.assertTrue(github_reports.send(first["id"])["look_again"])
        self.assertEqual(self.github.posted(), [])
        self.assertTrue(github_reports.send(later[0]["id"])["success"])

    def test_an_issue_closed_between_looking_and_sending(self):
        self.crash(ago=30)
        self.send(PKG)
        self.crash(ago=10)
        shown = github_reports.prepare(PKG)
        self.assertEqual(shown["number"], 1)
        self.github.issues[1]["state"] = "closed"
        res = github_reports.send(shown["id"])
        self.assertEqual((res["success"], res["look_again"]), (False, True))
        self.assertIn("#1 is not open any more", res["error"])
        self.assertEqual((len(self.github.issues), self.github.comments), (1, []))
        again = github_reports.prepare(PKG)
        self.assertEqual((again["comment"], again["again_of"]), (False, 1))
        self.assertIn("**Earlier issue:** #1 (closed)", again["body"])
        self.assertEqual(github_reports.send(again["id"])["number"], 2)

    def test_an_issue_opened_between_looking_and_sending(self):
        self.crash(ago=30)
        shown = github_reports.prepare(PKG)
        self.github.issues[1] = {"number": 1, "state": "open", "body": shown["body"], "html_url": "https://github.com/Crypto90/frameload/issues/1"}
        res = github_reports.send(shown["id"])
        self.assertTrue(res["look_again"])
        self.assertIn("#1 about the same problem is open", res["error"])
        self.assertEqual(self.github.posted(), [])
        self.assertEqual(github_reports.prepare(PKG)["number"], 1)

    def test_another_repository_between_looking_and_sending(self):
        self.crash()
        shown = github_reports.prepare(PKG)
        github_reports.save_settings({"repo": "someone/else"})
        res = github_reports.send(shown["id"])
        self.assertTrue(res["look_again"])
        self.assertIn("someone/else", res["error"])
        self.assertEqual(self.github.posted(), [])

    def test_a_session_that_was_sent_has_nothing_to_send(self):
        self.crash()
        self.send(PKG)
        self.github.requests.clear()
        github_reports.save_settings({"repo": "someone/else"})  # it says where it went, not where the next one goes
        shown = github_reports.prepare(PKG)
        self.assertEqual((shown["already"], shown["number"], shown["repo"]), (True, 1, "Crypto90/frameload"))
        self.assertNotIn("id", shown)
        self.assertEqual(self.github.requests, [])

    def test_two_at_once_post_once(self):
        self.crash()
        ids = [github_reports.prepare(PKG)["id"] for _ in range(2)]
        ids += ids  # two pages, and each pressed twice
        answers, ready = [], threading.Barrier(len(ids))

        def press(report_id):
            ready.wait(10)
            answers.append(github_reports.send(report_id))
        threads = [threading.Thread(target=press, args=(i,)) for i in ids]
        for t in threads:
            t.start()
        for t in threads:
            t.join(20)
        self.assertEqual(len(self.github.posted()), 1)
        self.assertEqual(sorted(bool(a.get("already")) for a in answers), [False, True, True, True])

    def test_a_full_drive_does_not_send_a_text_twice(self):
        self.crash()
        shown = github_reports.prepare(PKG)
        with patch.object(github_reports, "_save_state", side_effect=OSError("The drive is full")):
            self.assertTrue(github_reports.send(shown["id"])["success"])
        self.assertTrue(github_reports.send(shown["id"])["already"])
        self.assertEqual(len(self.github.posted()), 1)

    def test_a_failed_sending_can_be_tried_again(self):
        self.crash()
        shown = github_reports.prepare(PKG)
        self.github.status = 401
        res = github_reports.send(shown["id"])
        self.assertIn("refused the token", res["error"])
        self.assertNotIn("look_again", res)
        self.assertIn("refused the token", github_reports.prepare(PKG)["error"])
        self.github.status = None
        self.assertEqual(github_reports.send(shown["id"])["number"], 1)
        self.assertEqual(self.github.posted()[-1]["body"], shown["body"])

    def test_what_cannot_be_seen_is_written_out(self):
        rlo, tag = "\u202e", "\U000e0068"  # turns the text around; nothing on any screen
        self.dep["title"] = f"Test{rlo} \n  Game\u200b \u4e16\U0001f600"
        self.write("launch.log", "\n".join([START_PROC, PACING, f"a{tag}b\x00c\ud800d\u00ade\tf"]).encode("utf-8", "surrogatepass").decode("utf-8", "replace") + "\n")
        shown = github_reports.prepare(PKG, source="live")
        self.assertIn("a<U+E0068>b<U+0000>c", shown["body"])
        self.assertIn("d<U+00AD>e\tf", shown["body"])
        self.assertIn("**Game:** Test<U+202E>", shown["body"])
        self.assertTrue(shown["title"].startswith("Test<U+202E> Game<U+200B> \u4e16\U0001f600: "), shown["title"])  # on one line, as it is shown
        for text in (shown["title"], shown["body"]):
            self.assertEqual([c for c in text if not c.isprintable() and c not in "\n\t"], [])
        self.write("launch.log", f"{START_PROC}\n" + "\x01" * 60000)  # longer when it is written out
        body = github_reports.prepare(PKG, source="live")["body"]
        self.assertLessEqual(len(body), github_reports.BODY_MAX)
        self.assertTrue(body.rstrip().endswith("</sub>"))

    def test_a_renamed_repository_is_shown_and_gets_the_report(self):
        self.github.old_name = "someone/before"
        github_reports.save_settings({"repo": "someone/before"})
        self.crash(ago=30)
        shown = github_reports.prepare(PKG)
        self.assertEqual((shown["repo"], shown["public"]), ("Crypto90/frameload", True))  # where it goes, not where it went once
        res = github_reports.send(shown["id"])
        self.assertEqual((res["success"], res.get("number"), res["repo"]), (True, 1, "Crypto90/frameload"), res)
        self.github.issues[1]["state"] = "closed"
        self.crash(ago=10)
        self.assertEqual(github_reports.prepare(PKG)["again_of"], 1)

    def test_an_issue_that_moved_away_is_not_the_one_with_its_number_here(self):
        self.crash(ago=30)
        self.send(PKG)
        # GitHub answers for #1 from the repository it is in now. There it is #2, which is another issue here.
        there = "https://github.com/someone/else/issues/2"
        self.github.issues = {1: dict(self.github.issues[1], number=2, html_url=there, body="listed there, not here"),
                              2: {"number": 2, "state": "open", "body": "Something else", "html_url": "https://github.com/Crypto90/frameload/issues/2"}}
        self.crash(ago=10)
        shown = github_reports.prepare(PKG)
        self.assertEqual((shown["comment"], shown["number"]), (False, None))

    def test_an_answer_that_is_lost_does_not_send_it_twice(self):
        self.crash(ago=30)
        for again in (False, True):  # a new issue, then a comment on it
            shown = github_reports.prepare(PKG)
            self.assertEqual(shown["comment"], again)
            self.github.lose_answers = True
            res = github_reports.send(shown["id"])
            self.assertFalse(res["success"])
            self.assertIn("may have the report", res["error"])
            self.github.lose_answers = False
            if again:  # the dialog was closed and opened again
                res = github_reports.prepare(PKG)
            else:
                res = github_reports.send(shown["id"])
            self.assertEqual((res["success"], res.get("already"), res["number"], res["comment"]), (True, True, 1, again), res)
            self.assertEqual(len(self.github.posted()), 1 + again)
            self.assertTrue(github_reports.prepare(PKG)["already"])
            self.crash(ago=10)

    def test_a_broken_answer_and_a_limit_are_explained(self):
        self.crash()
        for broken in (http.client.IncompleteRead(b"[{"), http.client.BadStatusLine("x"), ConnectionResetError("reset")):
            with patch.object(github_reports, "_urlopen", side_effect=broken):
                self.assertIn("GitHub cannot be reached", github_reports.prepare(PKG)["error"])

        def too_often(req, timeout=None):
            raise urllib.error.HTTPError(req.full_url, 403, "no", {}, io.BytesIO(b'{"message": "API rate limit exceeded for user ID 1."}'))
        with patch.object(github_reports, "_urlopen", too_often):
            error = github_reports.prepare(PKG)["error"]
        self.assertIn("Try again later", error)
        self.assertNotIn("Give it access", error)

    def test_no_answer_is_explained(self):
        self.crash()
        with patch.object(github_reports, "_urlopen", side_effect=urllib.error.URLError("timed out")) as asked:
            res = github_reports.prepare(PKG)
        self.assertEqual((res["success"], asked.call_count), (False, 1))
        self.assertIn("GitHub cannot be reached", res["error"])


class TestRoutes(GitHubCase):
    def setUp(self):
        super().setUp()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FrameLoadApiHandler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def call(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=10)
        try:
            payload = json.dumps(body).encode() if body is not None else None
            conn.request(method, path, body=payload, headers={"Content-Type": "application/json",
                                                              "Content-Length": str(len(payload or b""))})
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read() or b"{}")
        finally:
            conn.close()

    def test_settings_send_and_no_token_in_any_answer(self):
        status, res = self.call("POST", "/api/reports/github/settings", {"token": TOKEN})
        self.assertEqual((status, res["configured"]), (200, True))
        status, res = self.call("GET", "/api/reports/github")
        self.assertEqual((status, res["hint"]), (200, "...C3d4"))
        self.assertNotIn(TOKEN, json.dumps(res))
        self.assertNotIn(TOKEN, json.dumps(self.call("GET", "/api/config")[1]))
        self.assertEqual(self.call("POST", "/api/reports/github/settings", {"token": "nope"})[0], 400)

        self.crash()
        # A page of an older FrameLoad names the game: nobody has seen that text.
        for body in ({"package": PKG}, {"package": PKG, "source": "live"}, {"id": ""}, {"id": 5}, {"id": [PKG]}, {}):
            status, res = self.call("POST", "/api/reports/github/send", body)
            self.assertEqual((status, res["success"]), (400, False), body)
            self.assertIn("Reload this page", res["error"])
        self.assertEqual(self.github.requests, [])

        status, shown = self.call("POST", "/api/reports/github/prepare", {"package": PKG})
        self.assertEqual((status, shown["success"], self.github.posted()), (200, True, []))
        self.assertNotIn(TOKEN, json.dumps(shown))
        status, res = self.call("POST", "/api/reports/github/send", {"id": shown["id"]})
        self.assertEqual((status, res["success"], res["number"]), (200, True, 1))
        self.assertEqual(self.github.posted()[0]["body"], shown["body"])
        self.assertEqual(self.call("POST", "/api/reports/github/prepare", {"package": "../x"})[0], 400)

        with patch.object(FrameLoadApiHandler, "client_is_local", return_value=False):  # not paired
            self.assertEqual(self.call("POST", "/api/reports/github/prepare", {"package": PKG})[0], 401)
            self.assertEqual(self.call("POST", "/api/reports/github/send", {"id": shown["id"]})[0], 401)
            self.assertEqual(self.call("GET", "/api/reports/github")[0], 401)


class TestDashboard(unittest.TestCase):
    def test_buttons_and_card(self):
        web = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "frameload", "web")
        with open(os.path.join(web, "templates", "index.html"), encoding="utf-8") as f:
            page = f.read()
        with open(os.path.join(web, "static", "js", "app.js"), encoding="utf-8") as f:
            js = f.read()
        for needle in ('id="session-github"', 'id="log-github"', 'id="github-token"', 'type="password"',
                       "Issues: Read and write", 'id="github-reports-card"', 'id="github-report-text"'):
            self.assertIn(needle, page)
        for needle in ("/api/reports/github/prepare", "/api/reports/github/send", "/api/reports/github/settings", "/api/reports/github/check"):
            self.assertIn(needle, js)


if __name__ == "__main__":
    unittest.main()
