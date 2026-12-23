"""The tests never touch the home folder of whoever runs them, nor the network (tests/__init__.py)."""
from __future__ import annotations
import tests

import ast
import glob
import importlib.util
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request

from frameload import config

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)


class TestIsolation(unittest.TestCase):
    def test_every_test_file_starts_with_import_tests(self):
        for path in sorted(glob.glob(os.path.join(HERE, "test_*.py"))):
            with open(path, encoding="utf-8") as f:
                body = ast.parse(f.read()).body
            imported = []
            for node in body:
                if isinstance(node, ast.Import):
                    imported += [alias.name.split(".")[0] for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    imported.append((node.module or "").split(".")[0])
            before = imported[:imported.index("tests")] if "tests" in imported else imported
            with self.subTest(os.path.basename(path)):
                self.assertIn("tests", imported, "write `import tests` above its other imports")
                self.assertFalse({"frameload", "scripts"} & set(before), "`import tests` has to come before this")

    def test_the_home_folder_is_a_temporary_one(self):
        self.assertEqual(os.path.expanduser("~"), tests.HOME)
        for folder in (config.HOME, config.STEAM_DIR, config.FRAMELOAD_DIR, config.CONFIG_FILE, config.ANCHOR_DIR):
            self.assertEqual(os.path.commonpath([folder, tests.HOME]), tests.HOME)
        self.assertTrue(os.environ["XDG_RUNTIME_DIR"].startswith(tests.HOME + os.sep))
        self.assertFalse({"bus", "systemd"} & set(os.listdir(os.environ["XDG_RUNTIME_DIR"])))  # a real podman makes folders there

    def test_nothing_gets_out(self):
        begun = time.monotonic()
        with self.assertRaises(ConnectionRefusedError):
            socket.create_connection(("192.0.2.1", 443), timeout=30)
        with self.assertRaises(socket.gaierror):
            socket.create_connection(("frameload.test", 443), timeout=30)
        with socket.socket() as sock:
            self.assertNotEqual(sock.connect_ex(("192.0.2.1", 443)), 0)
        for url in ("https://frameload.test/", "http://192.0.2.1/"):
            with self.assertRaises(urllib.error.URLError):
                urllib.request.urlopen(url, timeout=30)
        self.assertLess(time.monotonic() - begun, 10)
        with socket.create_server(("127.0.0.1", 0)) as server:  # this machine itself can be reached
            socket.create_connection(server.getsockname(), timeout=5).close()

    def test_however_the_tests_are_started(self):
        """test_appearance saves settings: with the real home folder, config.json would be there afterwards."""
        ways = [["-m", "unittest", "discover", "tests", "-p", "test_appearance.py"],
                ["-m", "unittest", "tests.test_appearance"]]
        if importlib.util.find_spec("pytest"):
            ways.append(["-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/test_appearance.py"])
        for way in ways:
            with self.subTest(way), tempfile.TemporaryDirectory() as home:
                env = {**os.environ, "HOME": home, "USERPROFILE": home}
                run = subprocess.run([sys.executable, *way], cwd=REPO, env=env, capture_output=True, text=True, timeout=60)
                self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                self.assertEqual(os.listdir(home), [])


if __name__ == "__main__":
    unittest.main()
