"""How the server answers: always, to nobody for ever, and without sending again what the browser has."""
from __future__ import annotations
import tests  # noqa: F401 - first: a throwaway home folder and no network

import http.client
import json
import os
import shutil
import socket
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr
from io import StringIO
from unittest.mock import patch

from frameload import server as server_module
from frameload.manager import files as file_manager
from frameload.server import FrameLoadApiHandler, FrameLoadHTTPServer
from frameload.system import access


class ServerCase(unittest.TestCase):
    """FrameLoad's server. Connections from 127.0.0.1 are the headset's, from the rest of 127.x.x.x other devices'."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.patch(access, "PAIRED_FILE", os.path.join(self.tmp, "paired.json"))
        self.patch(access, "is_loopback", lambda address: address == "127.0.0.1")
        self.server = FrameLoadHTTPServer(("127.0.0.1", 0), FrameLoadApiHandler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def patch(self, target, name, *value, **kwargs):
        p = patch.object(target, name, *value, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def connect(self, address="127.0.0.1"):
        conn = socket.create_connection(("127.0.0.1", self.port), timeout=10, source_address=(address, 0))
        self.addCleanup(conn.close)
        return conn

    def request(self, method, path, headers=None, body=None, address="127.0.0.1"):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10, source_address=(address, 0))
        try:
            conn.request(method, path, json.dumps(body) if body is not None else None, headers or {})
            resp = conn.getresponse()
            return resp.status, dict(resp.getheaders()), resp.read()
        finally:
            conn.close()

    def pair(self):
        return {"Cookie": f"{access.COOKIE_NAME}={access.redeem(access.new_code()['code'], 'Phone')}"}


def ended(conn, within):
    """Whether the server closes a connection within so many seconds."""
    conn.settimeout(within)
    try:
        return conn.recv(1) == b""
    except ConnectionResetError:
        return True
    except TimeoutError:
        return False


class TestConnections(ServerCase):
    def test_other_devices_get_only_so_many_connections(self):
        self.patch(server_module, "MAX_CONNECTIONS_PER_DEVICE", 3)
        self.patch(server_module, "MAX_CONNECTIONS", 5)
        first = [self.connect("127.0.0.2") for _ in range(3)]
        self.assertTrue(ended(self.connect("127.0.0.2"), 5))
        others = [self.connect("127.0.0.3") for _ in range(2)]
        self.assertTrue(ended(self.connect("127.0.0.3"), 5))  # all other devices together
        self.assertTrue(ended(self.connect("127.0.0.4"), 5))
        for conn in first + others:
            self.assertFalse(ended(conn, 0.05))
        headset = [self.connect() for _ in range(8)]  # the headset is never turned away
        self.assertEqual(self.request("GET", "/")[0], 200)
        first[0].close()  # a place is free again
        for _ in range(50):
            with self.server._remote_lock:
                if len(self.server._remote) < 5:
                    break
            time.sleep(0.05)
        self.assertEqual(self.request("GET", "/", address="127.0.0.3")[0], 200)
        del headset

    def test_a_client_that_says_nothing_is_let_go(self):
        self.patch(FrameLoadApiHandler, "timeout", 0.3)
        said = StringIO()
        with redirect_stderr(said):
            silent = self.connect("127.0.0.2")
            half = self.connect("127.0.0.2")
            half.sendall(b"GET / HT")
            short = self.connect()
            short.sendall(b"POST /api/installed/uninstall HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 50\r\n\r\n{\"pack")
            with patch("frameload.server.Uninstaller.uninstall") as uninstall:
                self.assertIn(b" 400 ", short.recv(100).split(b"\r\n")[0])
            uninstall.assert_not_called()
            for conn in (silent, half):
                self.assertTrue(ended(conn, 5))
        self.assertEqual(said.getvalue(), "")  # browsers do this all the time

    def test_a_slow_phone_still_gets_a_large_file(self):
        """The timeout is for a phone that takes nothing at all, not for how long the whole file needs."""
        self.patch(FrameLoadApiHandler, "timeout", 1)
        self.patch(server_module, "SEND_BYTES", 16 * 1024)
        big = os.path.join(self.tmp, "big.bin")
        with open(big, "wb") as f:
            f.write(b"x" * 9_000_000)  # more than the system's buffers take
        self.patch(FrameLoadApiHandler, "serve_index", lambda handler: handler.serve_file(big, "application/octet-stream"))
        conn = socket.socket()
        self.addCleanup(conn.close)
        conn.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 64 * 1024)
        conn.settimeout(10)
        conn.connect(("127.0.0.1", self.port))
        conn.sendall(b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        got, started = 0, time.monotonic()
        while piece := conn.recv(512 * 1024):
            got += len(piece)
            if time.monotonic() - started < 2.5:
                time.sleep(0.1)
        self.assertGreater(time.monotonic() - started, 2)
        self.assertGreater(got, 9_000_000)

    def test_an_upload_may_pause_longer(self):
        self.patch(FrameLoadApiHandler, "timeout", 0.3)
        self.patch(file_manager, "UPLOAD_DIR", os.path.join(self.tmp, "uploads"))
        conn = self.connect("127.0.0.2")
        cookie = self.pair()["Cookie"]
        conn.sendall(f"POST /api/upload?session=abcdef12&name=a.apk HTTP/1.1\r\nHost: 127.0.0.1\r\nCookie: {cookie}\r\n"
                     "Content-Length: 6\r\n\r\nabc".encode())
        time.sleep(0.8)
        conn.sendall(b"def")
        self.assertIn(b" 200 ", conn.recv(100).split(b"\r\n")[0])
        with open(os.path.join(self.tmp, "uploads", "abcdef12", "a.apk"), "rb") as f:
            self.assertEqual(f.read(), b"abcdef")

        self.patch(server_module, "UPLOAD_TIMEOUT", 0.3)
        conn = self.connect("127.0.0.2")
        conn.sendall(f"POST /api/upload?session=abcdef12&name=b.apk HTTP/1.1\r\nHost: 127.0.0.1\r\nCookie: {cookie}\r\n"
                     "Content-Length: 6\r\n\r\nabc".encode())
        self.assertIn(b" 400 ", conn.recv(100).split(b"\r\n")[0])
        self.assertEqual(os.listdir(os.path.join(self.tmp, "uploads", "abcdef12")), ["a.apk"])

    def test_a_removed_devices_upload_ends(self):
        self.patch(file_manager, "UPLOAD_DIR", os.path.join(self.tmp, "uploads"))
        self.patch(file_manager, "RECHECK", 0)
        conn, half = self.connect("127.0.0.2"), 1024 * 1024
        conn.sendall(f"POST /api/upload?session=abcdef12&name=a.apk HTTP/1.1\r\nHost: 127.0.0.1\r\nCookie: {self.pair()['Cookie']}\r\n"
                     f"Content-Length: {2 * half}\r\n\r\n".encode() + b"x" * half)
        self.assertFalse(ended(conn, 0.3))
        access.revoke()
        conn.sendall(b"x" * half)
        self.assertIn(b" 403 ", conn.recv(100).split(b"\r\n")[0])
        self.assertEqual(os.listdir(os.path.join(self.tmp, "uploads", "abcdef12")), [])

    def test_an_unpaired_device_sends_nothing_large(self):
        with patch.object(access, "redeem", return_value=None) as redeem, patch("frameload.server.time.sleep"):
            self.assertEqual(self.request("POST", "/api/pair", body={"code": "1", "label": "x" * 2000}, address="127.0.0.2")[0], 413)
            redeem.assert_not_called()
            self.assertEqual(self.request("POST", "/api/pair", body={"code": "1"}, address="127.0.0.2")[0], 403)
            redeem.assert_called_once_with("1", "", "127.0.0.2")
        with patch.object(FrameLoadApiHandler, "read_json_body") as read:
            self.assertEqual(self.request("POST", "/api/installed/stop", body={"package": "a.b"}, address="127.0.0.2")[0], 401)
        read.assert_not_called()


class TestErrors(ServerCase):
    def test_an_error_in_a_route_is_an_answer(self):
        log = StringIO()
        with redirect_stderr(log), patch("frameload.server.steam_session.status", side_effect=RuntimeError("broken here")), \
                patch("frameload.server.steam_session.restart_steam", side_effect=KeyError("and here")):
            for method, path in (("GET", "/api/steam/status"), ("POST", "/api/steam/restart")):
                status, headers, body = self.request(method, path)
                self.assertEqual((status, headers["Content-Type"]), (500, "application/json; charset=utf-8"))
                self.assertIn("FrameLoad Log", json.loads(body)["error"])
                self.assertNotIn("broken", body.decode())
        self.assertIn("broken here", log.getvalue())  # what the log is for
        self.assertIn("and here", log.getvalue())

    def test_headers_of_a_begun_answer_are_dropped(self):
        def begin(handler):
            handler.send_response(200)
            handler.send_header("Content-Length", "5000")
            raise ValueError("too late")

        with redirect_stderr(StringIO()), patch.object(FrameLoadApiHandler, "serve_index", begin):
            status, headers, body = self.request("GET", "/")
        self.assertEqual((status, headers["Content-Length"]), (500, str(len(body))))

    def test_a_number_is_no_file(self):
        """Python takes a number in place of a path for one of the program's open files, and closes it after use."""
        with open(os.path.join(self.tmp, "server.log"), "w", encoding="utf-8") as log, \
                patch("frameload.manager.mods.InstalledManager.get_game", return_value={"package": "com.a.b", "base": self.tmp}):
            for path in ("/api/installed/mods/inject", "/api/local/inspect", "/api/local/install", "/api/system/protocol"):
                for value in (log.fileno(), True, 1.5, [], {"a": 1}):
                    for key in ("source_path", "apk_path", "obb_path", "url"):
                        status, _, body = self.request("POST", path, body={"package": "com.a.b", key: value})
                        self.assertEqual((status, json.loads(body)["error"]), (400, f"{key} has to be text"))
            os.fstat(log.fileno())  # still open
            for path in ("/api/local/inspect", "/api/local/install"):  # nothing chosen
                self.assertEqual(self.request("POST", path, body={"source_path": None, "apk_path": None})[0], 400)

    def test_any_pairing_code_gets_an_answer(self):
        access.new_code()
        with patch("frameload.server.time.sleep"):
            for code in ("١٢٣٤٥٦", "\ud800", "é", "", None, 5, [1], {"a": 1}, "1234567", "12 34 56"):
                self.assertEqual(self.request("POST", "/api/pair", body={"code": code}, address=f"127.0.1.{len(str(code)) + 1}")[0],
                                 403, repr(code))

    def test_the_headset_hears_which_device_used_the_code(self):
        code = access.new_code()["code"]
        self.assertEqual(json.loads(self.request("GET", "/api/access/code")[2])["used"], "")
        body = {"code": code, "label": "  Marlene's\n<b>phone</b> "}
        self.assertEqual(self.request("POST", "/api/pair", body=body, address="127.0.0.2")[0], 200)
        state = json.loads(self.request("GET", "/api/access/code")[2])
        self.assertEqual((state["active"], state["used"]), (False, "Marlene's <b>phone</b>"))
        access.new_code()
        self.assertEqual(json.loads(self.request("GET", "/api/access/code")[2])["used"], "")

    def test_the_name_is_offered_only_where_something_answers_for_it(self):
        there = os.path.join(self.tmp, "socket")
        open(there, "w").close()
        for host, socket_file, wanted in (("SteamFrame", there, "http://steamframe.local:"), ("frame.lan", there, "http://frame.local:"),
                                          ("SteamFrame", there + "-not", ""), ("localhost", there, ""), ("bad name", there, "")):
            with patch.object(access, "MDNS_SOCKET", socket_file), patch.object(access.socket, "gethostname", return_value=host):
                url = json.loads(self.request("GET", "/api/access/devices")[2])["name_url"]
            self.assertTrue(url.startswith(wanted) if wanted else url == "", (host, url))

    def test_the_offered_name_leads_here(self):
        """Also with the network's domain in the host name, and after the headset got another one while this runs."""
        self.patch(access, "MDNS_SOCKET", self.tmp)
        self.patch(server_module, "_local_names", frozenset({"localhost", "steamframe", "steamframe.local"}))
        for host in ("SteamFrame", "frame.fritz.box", "renamed", "renamed.lan"):
            with patch.object(access.socket, "gethostname", return_value=host):
                address = json.loads(self.request("GET", "/api/access/devices")[2])["name_url"].removeprefix("http://")
                self.assertTrue(server_module.is_trusted_host(address), (host, address))
                self.assertFalse(server_module.is_trusted_host("evil.local:5050"))

    def test_what_a_device_calls_itself_can_be_read(self):
        for label, wanted in (("i\u202ePhone\u2066", "i Phone"), ("\u202e\u200b", "Device"), ("\x1b[2JPhone\0\n", "[2JPhone"),
                              ("Tom\u2019s \U0001f4f1", "Tom\u2019s \U0001f4f1"), ("x" * 900, "x" * 60)):
            self.assertTrue(access.redeem(access.new_code()["code"], label, "127.0.0.2"))
            self.assertEqual((access.code_state()["used"], access.devices()[-1]["label"]), (wanted, wanted))

    def test_a_full_drive_does_not_use_up_the_code(self):
        code = access.new_code()["code"]
        with patch.object(access, "write_json", side_effect=OSError(28, "No space left on device")):
            status, _, body = self.request("POST", "/api/pair", body={"code": code}, address="127.0.0.2")
        self.assertEqual((status, "drive" in json.loads(body)["error"]), (507, True))
        self.assertEqual(self.request("POST", "/api/pair", body={"code": code}, address="127.0.0.2")[0], 200)


class TestRequests(ServerCase):
    def test_other_sites_cannot_call_the_reading_routes_either(self):
        with patch("frameload.server.ensure_host_podman_fixes") as fixes:
            for path in ("/api/system", "/api/config", "/api/updates?force=1", "/api/system/screenshot?take=1", "/api/thumbnail/a.b"):
                for site in ("cross-site", "same-site"):
                    self.assertEqual(self.request("GET", path, {"Sec-Fetch-Site": site})[0], 403, (path, site))
            for headers in ({}, {"Sec-Fetch-Site": "same-origin"}, {"Sec-Fetch-Site": "none"}):
                self.assertEqual(self.request("GET", "/api/config", headers)[0], 200, headers)
                self.assertEqual(self.request("GET", "/api/system", headers)[0], 200, headers)
            self.assertEqual(self.request("GET", "/", {"Sec-Fetch-Site": "cross-site"})[0], 200)  # a link to the dashboard
        fixes.assert_not_called()  # reading the system's state changes nothing on it

    def test_head_sends_headers_only_and_starts_nothing(self):
        for path in ("/", "/live", "/static/css/style.css"):
            status, headers, body = self.request("HEAD", path)
            self.assertEqual((status, body), (200, b""), path)
            self.assertEqual(int(headers["Content-Length"]), len(self.request("GET", path)[2]), path)
        self.assertEqual(self.request("HEAD", "/static/none.css")[0], 404)
        with patch.object(FrameLoadApiHandler, "handle_get") as get:
            for path in ("/api/system", "/api/system/screenshot?take=1", "/api/live/stream", "/api/updates?force=1"):
                self.assertEqual(self.request("HEAD", path)[::2], (405, b""), path)
        get.assert_not_called()
        conn = self.connect()
        conn.sendall(b"HEAD / HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        answer = b""
        while piece := conn.recv(65536):
            answer += piece
        self.assertTrue(answer.endswith(b"\r\n\r\n"))  # nothing after the headers

    def test_no_other_page_can_show_it_in_a_frame(self):
        for method, path in (("GET", "/"), ("GET", "/live"), ("GET", "/static/css/style.css"), ("GET", "/api/config"),
                             ("GET", "/api/none"), ("GET", "/api/thumbnail/x"), ("POST", "/api/none"), ("HEAD", "/")):
            headers = self.request(method, path)[1]
            self.assertEqual((headers["X-Frame-Options"], headers["Content-Security-Policy"], headers["X-Content-Type-Options"],
                              headers["Cross-Origin-Resource-Policy"]),
                             ("DENY", "frame-ancestors 'none'", "nosniff", "same-origin"), path)

    def test_a_client_that_asks_first_may_send(self):
        conn = self.connect()
        conn.sendall(b"POST /api/links/dismiss HTTP/1.1\r\nHost: 127.0.0.1\r\nExpect: 100-continue\r\nContent-Length: 2\r\n\r\n")
        self.assertEqual(conn.recv(1000), b"HTTP/1.1 100 Continue\r\n\r\n")
        conn.sendall(b"{}")
        self.assertIn(b"HTTP/1.1 200 ", conn.recv(1000))

    def test_the_keyboard_opens_only_when_asked(self):
        with patch("frameload.config.Config.save"), patch("frameload.system.steamos.trigger_steam_keyboard",
                                                          return_value={"success": True}) as trigger:
            for on in (False, True):
                status, _, body = self.request("POST", "/api/system/keyboard", body={"auto_trigger": on})
                self.assertEqual((status, json.loads(body)), (200, {"success": True, "auto_trigger": on, "mode": "auto"}))
            trigger.assert_not_called()
            for action in ("show", "hide"):
                self.request("POST", "/api/system/keyboard", body={"action": action})
                trigger.assert_called_with(action=action)


class TestCopies(ServerCase):
    """The browser keeps files and asks whether they are still current."""

    def again(self, path, tag, **kwargs):
        return self.request("GET", path, {"If-None-Match": tag, **kwargs})

    def test_a_file_is_sent_once(self):
        for path in ("/", "/live", "/static/js/app.js", "/static/css/style.css", "/static/assets/icon.png"):
            status, headers, body = self.request("GET", path)
            self.assertEqual((status, headers["Cache-Control"]), (200, "no-cache"))
            tag = headers["ETag"]
            for known in (tag, f"W/{tag}", f'"old", {tag}'):
                status, headers, rest = self.again(path, known)
                self.assertEqual((status, headers["ETag"], rest), (304, tag, b""), path)
            for other in ('"old"', "*", "", tag[:-2] + '"'):
                self.assertEqual(self.again(path, other)[::2], (200, body), (path, other))

    def test_a_changed_file_is_sent_again(self):
        path = os.path.join(self.tmp, "poster.jpg")
        with open(path, "wb") as f:
            f.write(b"\xff\xd8\xff one")
        self.patch(FrameLoadApiHandler, "serve_index", lambda handler: handler.serve_file(path, "image/jpeg"))
        tag = self.request("GET", "/")[1]["ETag"]
        before = os.stat(path)
        with open(path, "wb") as f:
            f.write(b"\xff\xd8\xff two")
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))  # as an archive would restore it
        self.assertEqual(self.again("/", tag)[::2], (200, b"\xff\xd8\xff two"))

    def test_the_page_changes_with_the_look_and_with_the_device(self):
        with patch("frameload.server.appearance", return_value=("a", "light")):
            tag = self.request("GET", "/")[1]["ETag"]
            self.assertEqual(self.again("/", tag)[0], 304)
        with patch("frameload.server.appearance", return_value=("d", "light")):
            self.assertIn(b'data-skin="d"', self.again("/", tag)[2])
        status, _, page = self.request("GET", "/", {"If-None-Match": tag}, address="127.0.0.2")
        self.assertEqual((status, b"pairing-code" in page), (200, True))  # a removed device gets the pairing page
        self.assertIn(b'data-remote="1"', self.request("GET", "/", {"If-None-Match": tag, **self.pair()}, address="127.0.0.2")[2])

    def test_a_device_in_use_keeps_its_session(self):
        device = self.pair()
        _, headers, _ = self.request("GET", "/", device, address="127.0.0.2")
        for known in ("", headers["ETag"]):
            cookie = self.request("GET", "/", {"If-None-Match": known, **device}, address="127.0.0.2")[1]["Set-Cookie"]
            self.assertEqual(cookie.split("; ")[0], device["Cookie"])
            self.assertIn("Max-Age=31536000; HttpOnly; SameSite=Strict", cookie)
        self.assertNotIn("Set-Cookie", self.request("GET", "/", device)[1])  # the headset needs none
        self.assertNotIn("Set-Cookie", self.request("GET", "/", {"Cookie": device["Cookie"] + "x"}, address="127.0.0.2")[1])

    def test_a_placeholder_cover_is_not_kept(self):
        self.patch(server_module, "DATA_DIR", self.tmp)
        with patch("frameload.installer.artwork.ArtworkManager._fetch_cover_art", return_value=None):
            status, headers, body = self.request("GET", "/api/thumbnail/com.some.game")
        self.assertEqual((status, headers["Content-Type"], headers["Cache-Control"], int(headers["Content-Length"])),
                         (200, "image/svg+xml", "no-cache", len(body)))
        self.assertNotIn("ETag", headers)
        os.makedirs(os.path.join(self.tmp, ".meta", "thumbnails"))
        with open(os.path.join(self.tmp, ".meta", "thumbnails", "com.some.game.jpg"), "wb") as f:
            f.write(b"\xff\xd8\xff cover")
        status, headers, body = self.request("GET", "/api/thumbnail/com.some.game")
        self.assertEqual((headers["Content-Type"], body), ("image/jpeg", b"\xff\xd8\xff cover"))


class TestUninstallRoute(ServerCase):
    def test_the_page_learns_what_was_kept_before_the_server_ends(self):
        summary = {"success": False, "details": ["The game stays in /x."]}
        with patch("frameload.server.Uninstaller.uninstall_frameload_app", return_value=summary) as uninstall, \
                patch("frameload.server.end_after_uninstall") as end:
            self.assertEqual(self.request("POST", "/api/system/uninstall-app", body={"confirm": "yes"})[0], 400)
            uninstall.assert_not_called()
            status, _, body = self.request("POST", "/api/system/uninstall-app", body={"confirm": "UNINSTALL", "keep_backups": True})
            self.assertEqual((status, json.loads(body)), (200, {"success": True, "summary": summary}))
            uninstall.assert_called_once_with(purge_games=False, keep_backups=True, stop_service_last=True)
            time.sleep(0.1)
            end.assert_called_once_with()

            uninstall.side_effect = RuntimeError("no")
            with redirect_stderr(StringIO()):
                status, _, body = self.request("POST", "/api/system/uninstall-app", body={"confirm": "UNINSTALL"})
            self.assertEqual((status, json.loads(body)["success"]), (500, False))
            time.sleep(0.1)
            end.assert_called_once_with()  # it goes on running, so the player can try again


if __name__ == "__main__":
    unittest.main()
