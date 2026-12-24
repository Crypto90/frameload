"""The frameload command: which server it talks to, and that a failure is one for scripts too."""
from __future__ import annotations
import tests  # noqa: F401 - first: a throwaway home folder and no network

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from frameload import cli
from frameload import config as config_module
from frameload.config import Config, server_port
from frameload.server import FrameLoadApiHandler

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")


class CliCase(unittest.TestCase):
    """A FrameLoad folder of its own, and FRAMELOAD_PORT set to the port of the server that serve() starts."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        for name in ("FRAMELOAD_DIR", "CACHE_DIR", "DATA_DIR", "BACKUP_DIR", "ANCHOR_DIR"):
            self.start(patch.object(config_module, name, self.tmp))
        self.path = os.path.join(self.tmp, "config.json")
        self.start(patch.object(config_module, "CONFIG_FILE", self.path))
        self.start(patch.object(Config, "_instance", None))
        self.start(patch.dict(os.environ))
        os.environ.pop("FRAMELOAD_PORT", None)

    def start(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def serve(self, handler=FrameLoadApiHandler):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        os.environ["FRAMELOAD_PORT"] = str(server.server_address[1])

    def run_cli(self, *args):
        out = io.StringIO()
        code = 0
        with patch("sys.argv", ["frameload", *args]), redirect_stdout(out), redirect_stderr(out):
            try:
                cli.main()
            except SystemExit as e:
                code = e.code
        return code, out.getvalue()

    def hosts(self):
        with open(self.path, encoding="utf-8") as f:
            return json.load(f)["server"]["allowed_hosts"]


class TestPort(CliCase):
    def test_the_same_rule_as_run_sh(self):
        self.assertEqual(server_port(), 5050)
        for value, port in (("6000", 6000), ("", 5050)):
            os.environ["FRAMELOAD_PORT"] = value
            self.assertEqual(server_port(), port)
        for value in ("0", "70000", "x", "-1", "5.5", "²"):
            os.environ["FRAMELOAD_PORT"] = value
            with self.assertRaisesRegex(ValueError, "FRAMELOAD_PORT is not a port number"):
                server_port()
        with patch.object(cli, "run_server") as run:
            code, said = self.run_cli("serve")
            self.assertEqual((code, "not a port number" in said), (1, True))
            for value, args, port in (("6000", (), 6000), ("6000", ("--port", "7000"), 7000), ("", (), 5050)):
                os.environ["FRAMELOAD_PORT"] = value
                self.run_cli("serve", *args)
                run.assert_called_with(host="0.0.0.0", port=port)
                self.run_cli(*([] if not args else ["serve", *args]))
                run.assert_called_with(host="0.0.0.0", port=port)

    def test_an_old_port_setting_changes_nothing(self):
        """Up to v1.6.1 config.json held server.port, and links went there while the server was on 5050."""
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"server": {"host": "0.0.0.0", "port": 9, "auto_open_browser": False, "allowed_hosts": ["frame.lan"]}}, f)
        self.assertEqual(server_port(), 5050)
        self.assertEqual(Config.get()["server"]["allowed_hosts"], ["frame.lan"])
        self.serve()
        with patch("frameload.server.ProtocolHandler.handle_url", return_value={"success": True}) as handle:
            self.assertEqual(self.run_cli("frameload://launch?package=a.b")[0], 0)
        handle.assert_called_once_with("frameload://launch?package=a.b")


class TestFailures(CliCase):
    def test_every_command_that_fails_ends_with_1(self):
        self.serve()
        no = {"success": False, "error": "It did not work."}
        with patch.object(cli.StorageManager, "move_game", return_value=no), \
                patch.object(cli.PackageLoader, "install_source", return_value=no), \
                patch.object(cli.ModManager, "inject_mod", return_value=no), \
                patch.object(cli.GameLauncher, "launch", return_value=no), patch.object(cli.GameLauncher, "stop", return_value=no), \
                patch.object(cli.Uninstaller, "uninstall", return_value=no), \
                patch("frameload.server.ProtocolHandler.handle_url", return_value=no):
            for command in (["move", "a.b", "internal"], ["install", "/x.apk"], ["inject-mod", "a.b", "/x.zip"], ["launch", "a.b"],
                            ["stop", "a.b"], ["uninstall", "a.b"], ["handle-url", "frameload://launch?package=a.b"],
                            ["frameload://launch?package=a.b"]):
                code, said = self.run_cli(*command)
                self.assertEqual((code, "It did not work." in said), (1, True), command)
        with patch.object(cli.Uninstaller, "uninstall_frameload_app", return_value={"success": False, "details": ["Keys stayed."]}):
            code, said = self.run_cli("uninstall-app", "-y")
        self.assertEqual((code, "Keys stayed." in said, "successfully" in said), (1, True, False))

    def test_a_command_that_works_ends_with_0(self):
        yes = {"success": True, "package": "a.b"}
        with patch.object(cli.StorageManager, "move_game", return_value=yes), \
                patch.object(cli.PackageLoader, "install_source", return_value=yes), \
                patch("frameload.installer.porting.needs_port", return_value=False), \
                patch.object(cli.GameLauncher, "launch", return_value=yes):
            for command in (["move", "a.b", "internal"], ["install", "/x.apk"], ["launch", "a.b"]):
                self.assertEqual(self.run_cli(*command)[0], 0, command)

    def test_a_link_without_a_server(self):
        os.environ["FRAMELOAD_PORT"] = "1"
        for command in (["frameload://launch?package=a.b"], ["handle-url", "frameload://launch?package=a.b"]):
            code, said = self.run_cli(*command)
            self.assertEqual((code, "FrameLoad is not running" in said), (1, True))


class TestAllowHost(CliCase):
    def test_the_running_server_keeps_it(self):
        """The command is a process of its own, and the server writes its settings back with every change."""
        self.serve()
        running = Config.get()
        running["ui"] = {"skin": "b"}

        def allow_host(*args):
            home = os.path.join(self.tmp, "home")  # the file it would write itself is another one here
            return subprocess.run([sys.executable, "-m", "frameload.cli", "allow-host", *args], cwd=ROOT, text=True, timeout=30,
                                  env={**os.environ, "HOME": home}, capture_output=True).stdout

        self.assertIn("frame.home.arpa", allow_host("http://Frame.Home.arpa:5050/"))
        self.assertEqual(self.hosts(), ["frame.home.arpa"])
        running["ui"] = {"skin": "c"}  # the next change in the dashboard
        self.assertEqual(self.hosts(), ["frame.home.arpa"])
        allow_host("frame.home.arpa", "--remove")
        self.assertEqual(self.hosts(), [])

    def test_a_name_is_kept_once(self):
        self.serve()
        for name in ("frame.home.arpa", "second.lan", "FRAME.home.arpa"):
            self.assertEqual(self.run_cli("allow-host", name)[0], 0)
        self.assertEqual(self.hosts(), ["second.lan", "frame.home.arpa"])

    def test_without_a_server_or_with_an_older_one_the_file_is_changed(self):
        class Old(BaseHTTPRequestHandler):
            def do_POST(self):
                self.send_error(404)

            def log_message(self, *args):
                pass

        self.serve(Old)
        self.assertEqual(self.run_cli("allow-host", "one.lan")[0], 0)
        os.environ["FRAMELOAD_PORT"] = "1"
        self.assertEqual(self.run_cli("allow-host", "two.lan")[0], 0)
        self.assertEqual(self.hosts(), ["one.lan", "two.lan"])

    def test_what_is_no_host_name_is_refused(self):
        Config.get()["server"] = {"allowed_hosts": ["http://typed.lan"]}  # up to v1.6.1 anything could be added
        for port in (None, "1"):
            if port:
                os.environ["FRAMELOAD_PORT"] = port
            else:
                self.serve()
            for name in ("not a name", "*", "a..b"):
                code, said = self.run_cli("allow-host", name)
                self.assertEqual((code, "not a host name" in said), (1, True), name)
            self.assertEqual(self.hosts(), ["http://typed.lan"])
        self.assertEqual(self.run_cli("allow-host", "http://typed.lan", "--remove")[0], 0)
        self.assertEqual(self.hosts(), [])


if __name__ == "__main__":
    unittest.main()
