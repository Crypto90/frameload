"""The dashboard API is unauthenticated: only its own pages may call it."""
from __future__ import annotations
import tests  # noqa: F401 - first: a throwaway home folder and no network

import contextlib
import http.client
import json
import os
import re
import socket
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from frameload.server import MAX_BODY_BYTES, ONE_GAME_ROUTES, FrameLoadApiHandler, is_trusted_host, is_valid_package


class TestValidators(unittest.TestCase):
    def test_package_names(self):
        for good in ("com.beatgames.beatsaber", "org.example.app_2", "win.my-game"):
            self.assertTrue(is_valid_package(good), good)
        for bad in ("", "..", "../etc", "a/b", "a\\b", "com..evil", ".hidden", "a b", None, 5, "x" * 300):
            self.assertFalse(is_valid_package(bad), repr(bad))

    def test_trusted_hosts(self):
        for good in ("127.0.0.1:5050", "localhost:5050", "192.168.1.20:5050", "[::1]:5050", "10.0.0.5"):
            self.assertTrue(is_trusted_host(good), good)
        for bad in ("", "evil.example:5050", "rebind.attacker.net", "localhost.evil.com:5050",
                    "0.0.0.0:5050", "[::]:5050", "[::ffff:0.0.0.0]:5050"):  # leads here, and a browser keeps quiet about the page
            self.assertFalse(is_trusted_host(bad), bad)


class TestRequestOrigin(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FrameLoadApiHandler)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def request(self, method, path, headers=None, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            payload = json.dumps(body).encode() if body is not None else None
            conn.putrequest(method, path, skip_host=True)
            sent = {"Host": f"127.0.0.1:{self.port}"}
            sent.update(headers or {})
            if payload is not None:
                sent.setdefault("Content-Type", "application/json")
                sent["Content-Length"] = str(len(payload))
            for key, value in sent.items():
                conn.putheader(key, value)
            conn.endheaders(payload)
            resp = conn.getresponse()
            return resp.status, dict(resp.getheaders()), resp.read()
        finally:
            conn.close()

    def test_same_origin_requests_work(self):
        status, headers, body = self.request("GET", "/api/tuning/presets")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertIn("schema", data)
        self.assertNotIn("spoof_profiles", data)
        self.assertNotIn("Access-Control-Allow-Origin", headers)

        origin = f"http://127.0.0.1:{self.port}"
        status, _, _ = self.request("POST", "/api/installed/stop", {"Origin": origin}, {"package": "com.not.installed"})
        self.assertEqual(status, 200)

    def test_the_config_tells_the_running_version_but_never_keeps_it(self):
        from frameload import __version__, config
        status, _, body = self.request("GET", "/api/config")
        data = json.loads(body)
        self.assertEqual((status, data["version"]), (200, __version__))  # install.sh compares it
        self.assertNotIn("version", config.Config.get().raw)
        with contextlib.suppress(FileNotFoundError), open(config.CONFIG_FILE, encoding="utf-8") as f:
            self.assertNotIn("version", json.load(f))

    def test_other_sites_cannot_call_the_api(self):
        evil = {"Origin": "https://evil.example"}
        self.assertEqual(self.request("GET", "/api/config", evil)[0], 403)
        self.assertEqual(self.request("POST", "/api/system/uninstall-app", evil,
                                      {"confirm": "UNINSTALL", "purge_games": True})[0], 403)
        self.assertEqual(self.request("POST", "/api/installed/stop", {"Origin": "null"}, {"package": "a.b"})[0], 403)
        self.assertEqual(self.request("POST", "/api/installed/stop", {"Sec-Fetch-Site": "cross-site"},
                                      {"package": "a.b"})[0], 403)

    def test_dns_rebinding_host_is_refused(self):
        rebind = {"Host": f"rebind.attacker.net:{self.port}"}
        self.assertEqual(self.request("GET", "/api/config", rebind)[0], 403)
        self.assertEqual(self.request("POST", "/api/installed/stop", rebind, {"package": "a.b"})[0], 403)

    def test_preflight_grants_nothing(self):
        status, headers, _ = self.request("OPTIONS", "/api/installed/uninstall", {"Origin": "https://evil.example"})
        self.assertEqual(status, 204)
        self.assertNotIn("Access-Control-Allow-Origin", headers)

    def test_package_names_are_validated(self):
        self.assertEqual(self.request("POST", "/api/installed/uninstall", body={"package": "../../home"})[0], 400)
        self.assertEqual(self.request("POST", "/api/storage/batch-uninstall", body={"packages": ["ok.app", "../x"]})[0], 400)
        self.assertEqual(self.request("GET", "/api/installed/tuning/..%2F..%2Fetc")[0], 400)
        self.assertEqual(self.request("GET", "/api/installed/mods?package=../x")[0], 400)

    def test_extra_host_names_can_be_allowed(self):
        from frameload.config import Config
        name = {"Host": f"frame.home.arpa:{self.port}"}
        self.assertEqual(self.request("GET", "/api/tuning/presets", name)[0], 403)
        cfg = Config.get()
        server_cfg = dict(cfg["server"])
        previous = list(server_cfg.get("allowed_hosts", []))
        server_cfg["allowed_hosts"] = previous + ["frame.home.arpa"]
        cfg["server"] = server_cfg
        try:
            self.assertEqual(self.request("GET", "/api/tuning/presets", name)[0], 200)
        finally:
            server_cfg["allowed_hosts"] = previous
            cfg["server"] = server_cfg

    def test_diagnostics_and_porting_endpoints(self):
        status, _, body = self.request("GET", "/api/system/doctor")
        self.assertEqual(status, 200)
        self.assertIn("checks", json.loads(body))
        status, _, body = self.request("GET", "/api/porting/status")
        self.assertEqual(status, 200)
        self.assertIn("installed", json.loads(body))
        self.assertEqual(self.request("GET", "/api/porting/jobs/unknown")[0], 404)
        self.assertEqual(self.request("POST", "/api/porting/port", body={"package": "com.not.installed"})[0], 404)
        self.assertEqual(self.request("POST", "/api/porting/port", {"Origin": "https://evil.example"},
                                      {"package": "a.b"})[0], 403)

    def test_move_targets_route(self):
        from unittest.mock import patch
        from frameload.manager.storage import StorageManager
        targets = {"package": "a.b", "size_bytes": 1, "devices": [{"id": "ext_sd", "unusable": ""}]}
        with patch.object(StorageManager, "move_targets", return_value=targets) as move_targets:
            status, _, body = self.request("GET", "/api/storage/move-targets?package=a.b")
        self.assertEqual((status, json.loads(body)), (200, targets))
        move_targets.assert_called_once_with("a.b")
        self.assertEqual(self.request("GET", "/api/storage/move-targets?package=com.not.installed")[0], 404)
        self.assertEqual(self.request("GET", "/api/storage/move-targets?package=../x")[0], 400)

    def test_app_that_cannot_run_is_not_started(self):
        from unittest.mock import patch
        from frameload.manager.installed import InstalledManager
        from frameload.manager.launcher import GameLauncher
        dep = {"package": "com.blocked", "kind": "quest", "compat": {"level": "blocked", "issues": [
            {"severity": "error", "code": "signature_check", "message": "It checks its own signature."}]}}
        with patch.object(InstalledManager, "get_game", return_value=dep), patch.object(GameLauncher, "launch") as launch:
            status, _, body = self.request("POST", "/api/installed/launch", body={"package": "com.blocked"})
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual((data["success"], data["error"]), (False, "It checks its own signature."))
        launch.assert_not_called()

    def raw(self, path, headers, body=b""):
        """A request written by hand; its sending side is closed after the body, as when a phone drops off."""
        with socket.create_connection(("127.0.0.1", self.port), timeout=10) as conn:
            lines = [f"POST {path} HTTP/1.1", f"Host: 127.0.0.1:{self.port}", *headers, "", ""]
            conn.sendall("\r\n".join(lines).encode() + body)
            conn.shutdown(socket.SHUT_WR)
            answer = b""
            try:
                while chunk := conn.recv(65536):
                    answer += chunk
            except ConnectionResetError:
                pass  # part of the body was left unread; the answer is here already
        head, _, text = answer.partition(b"\r\n\r\n")
        return int(head.split()[1]), json.loads(text)

    def test_a_body_that_cannot_be_read_does_nothing(self):
        whole = json.dumps({"package": "com.some.game", "keep_saves": True}).encode()
        bodies = {
            "cut off": ([f"Content-Length: {len(whole) + 5}"], whole),
            "cut off in the middle": ([f"Content-Length: {len(whole)}"], whole[:20]),
            "nothing arrived": ([f"Content-Length: {len(whole)}"], b""),
            "not JSON": (["Content-Length: 9"], b"package=x"),
            "a list": (["Content-Length: 2"], b"[]"),
            "a word": (["Content-Length: 4"], b"null"),
            "not text": (["Content-Length: 3"], b"\xff\xfe{"),
            "too deep": (["Content-Length: 100000"], b"[" * 100000),
            "no number": (["Content-Length: many"], b""),
            "less than nothing": (["Content-Length: -1"], whole),
            "in chunks": (["Transfer-Encoding: chunked"], b"%x\r\n%s\r\n0\r\n\r\n" % (len(whole), whole)),
        }
        with patch("frameload.server.Uninstaller.uninstall") as uninstall, \
                patch("frameload.server.access.revoke") as revoke, patch("frameload.server.StorageManager.clean_cache") as clean:
            for what, (headers, body) in bodies.items():
                for path in ("/api/installed/uninstall", "/api/access/revoke", "/api/storage/clean-cache"):
                    status, answer = self.raw(path, headers, body)
                    self.assertEqual(status, 400, (what, path))
                    self.assertIn("nothing was done", answer["error"])
            self.assertEqual(self.raw("/api/installed/uninstall", [f"Content-Length: {MAX_BODY_BYTES + 1}"])[0], 413)
            for mock in (uninstall, revoke, clean):
                mock.assert_not_called()
            uninstall.return_value = {"success": True}
            self.assertEqual(self.raw("/api/installed/uninstall", [f"Content-Length: {len(whole)}"], whole)[0], 200)
            uninstall.assert_called_once_with("com.some.game", keep_saves=True)

    def test_a_request_about_one_game_has_to_name_it(self):
        with open(os.path.join(os.path.dirname(__file__), "..", "frameload", "server.py"), encoding="utf-8") as f:
            source = f.read()
        routes = set(re.findall(r'"(/api/installed/[a-z/-]+[a-z])"', source[source.index("def handle_post"):]))
        self.assertIn("/api/installed/uninstall", routes)
        routes = sorted(routes - {"/api/installed/stop-all"} | ONE_GAME_ROUTES)
        self.assertGreater(len(routes), 15)
        for path in routes:
            for body in (None, {}, {"pkg": "a.b"}, {"package": ""}, {"package": None}, {"package": "../x"}, {"package": ["a.b"]}):
                self.assertEqual(self.request("POST", path, body=body)[0], 400, (path, body))
        for path in ("/api/storage/batch-uninstall", "/api/storage/batch-move"):
            for body in (None, {}, {"packages": None}, {"packages": "a.b"}):
                self.assertEqual(self.request("POST", path, body=body)[0], 400, (path, body))
        self.assertEqual(self.request("POST", "/api/installed/artwork/..", body={"slots": {}})[0], 400)

    def test_requests_that_need_no_body_work_without_one(self):
        done = {"success": True}
        with patch("frameload.server.GameLauncher.stop_all", return_value=done), \
                patch("frameload.server.UpdateManager.update_all_games", return_value=done), \
                patch("frameload.server.UpdateManager.perform_app_update", return_value=done), \
                patch("frameload.manager.guard.running_games", return_value=[]), \
                patch("frameload.server.install_lepton_request", return_value=True), \
                patch("frameload.server.StorageManager.clean_cache", return_value=done), \
                patch("frameload.server.ensure_host_podman_fixes", return_value=[]):
            # What the dashboard sends without a body, and what has always taken its defaults from an empty one.
            for path in ("/api/downloads/clear", "/api/installed/stop-all", "/api/updates/all-games", "/api/updates/app",
                         "/api/system/install_lepton", "/api/system/fix_keyring", "/api/storage/clean-cache"):
                for body in (None, {}):
                    status, _, answer = self.request("POST", path, body=body)
                    self.assertEqual((status, json.loads(answer)["success"]), (200, True), path)

    def test_both_pairing_screens_say_what_a_paired_device_may_do(self):
        for page in ("index.html", "pair.html"):  # the headset's Phone & PC Access card, and the page the device sees
            with open(os.path.join(os.path.dirname(__file__), "..", "frameload", "web", "templates", page), encoding="utf-8") as f:
                self.assertRegex(f.read(), r"full control of FrameLoad and can also install and start programs on th(is|e) headset")

    def test_static_files_cannot_escape(self):
        self.assertEqual(self.request("GET", "/static/../server.py")[0], 404)
        self.assertEqual(self.request("GET", "/static/css/style.css")[0], 200)


if __name__ == "__main__":
    unittest.main()
