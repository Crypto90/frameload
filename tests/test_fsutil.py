"""Tests for the shared file helpers: package names, replacing JSON files, one change per game at a time."""
from __future__ import annotations
import tests  # noqa: F401 - first: a throwaway home folder and no network

import json
import os
import resource
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from frameload import config
from frameload.system import fsutil

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class TestWriteJson(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = os.path.join(self.dir.name, "a.json")

    def test_a_failed_write_keeps_the_old_file(self):
        fsutil.write_json(self.path, {"a": 1})
        os.chmod(self.path, 0o600)
        for broken in (patch("frameload.system.fsutil.os.fsync", side_effect=OSError(28, "No space left on device")),
                       patch("frameload.system.fsutil.os.replace", side_effect=OSError(5, "I/O error"))):
            with broken, self.assertRaises(OSError):
                fsutil.write_json(self.path, {"a": 2})
        with self.assertRaises(TypeError):
            fsutil.write_json(self.path, {"a": object()})
        with open(self.path, encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"a": 1})
        self.assertEqual(os.listdir(self.dir.name), ["a.json"])
        fsutil.write_json(self.path, {"a": 3})
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)

    def test_a_linked_file_stays_a_link(self):
        link = os.path.join(self.dir.name, "link.json")
        os.symlink(self.path, link)
        fsutil.write_json(link, [1])
        self.assertTrue(os.path.islink(link) and os.path.isfile(self.path))


class TestGameChange(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        patcher = patch.object(config, "DATA_DIR", self.dir.name)
        patcher.start()
        self.addCleanup(patcher.stop)

    def attempt(self, package="com.a", wait=0.0):
        """Tries it on another thread: the message it got, or '' when it was let in."""
        out = []

        def run():
            try:
                with fsutil.game_change(package, "uninstalled", wait=wait):
                    out.append("")
            except fsutil.GameBusy as e:
                out.append(str(e))
        t = threading.Thread(target=run)
        t.start()
        t.join(10)
        return out[0]

    def test_one_change_at_a_time(self):
        with fsutil.game_change("com.a", "moved"):
            with fsutil.game_change("com.a", "backed up"):
                self.assertIn("being moved", self.attempt())
            self.assertIn("being moved", self.attempt())  # leaving the inner one frees nothing
            self.assertEqual(self.attempt("com.b"), "")
        self.assertEqual(self.attempt(), "")
        with self.assertRaises(ZeroDivisionError), fsutil.game_change("com.a", "moved"):
            1 / 0
        self.assertEqual(self.attempt(), "")

    def test_waiting(self):
        entered, leave = threading.Event(), threading.Event()

        def hold():
            with fsutil.game_change("com.a", "moved"):
                entered.set()
                leave.wait(10)
        t = threading.Thread(target=hold)
        t.start()
        entered.wait(10)
        threading.Timer(0.3, leave.set).start()
        with fsutil.game_change("com.a", "updated", wait=10):
            pass
        t.join(10)

    def test_another_process(self):
        code = ("import sys\nfrom frameload import config\nconfig.DATA_DIR = sys.argv[1]\n"
                "from frameload.system import fsutil\n"
                "try:\n    with fsutil.game_change('com.a', 'moved'): print('in')\n"
                "except fsutil.GameBusy as e: print(e)")

        def other():
            return subprocess.run([sys.executable, "-c", code, self.dir.name], cwd=ROOT, capture_output=True,
                                  text=True, env={**os.environ, "HOME": self.dir.name}).stdout
        with fsutil.game_change("com.a", "updated"):
            self.assertIn("being updated", other())
        self.assertEqual(other().strip(), "in")

    def test_without_a_lock_file(self):
        with patch("frameload.system.fsutil.os.makedirs", side_effect=OSError(28, "No space left on device")):
            with fsutil.game_change("com.a", "moved"):
                self.assertIn("being moved", self.attempt())
            self.assertEqual(self.attempt(), "")

    def test_a_full_drive_changes_neither_the_result_nor_the_reason(self):
        with fsutil.game_change("com.b", "moved"):
            pass  # its lock file holds text already
        soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
        resource.setrlimit(resource.RLIMIT_FSIZE, (0, hard))  # every write to a file fails, as on a full drive
        self.addCleanup(resource.setrlimit, resource.RLIMIT_FSIZE, (soft, hard))
        for package in ("com.a", "com.b"):
            with fsutil.game_change(package, "uninstalled"):
                self.assertIn("This game is being ", self.attempt(package))
            with self.assertRaisesRegex(RuntimeError, "Free 3 GB more"), fsutil.game_change(package, "updated"):
                raise RuntimeError("Free 3 GB more")
            self.assertEqual(self.attempt(package), "")

    def test_no_package_name(self):
        for bad in ("", None, "..", "a/b", "../a"):
            with self.assertRaises(ValueError), fsutil.game_change(bad, "moved"):
                pass


class TestNotedTimes(unittest.TestCase):
    def test_a_time_in_the_future_was_noted_by_a_wrong_clock(self):
        for noted, recent in ((1000, True), (901, True), (900, False), (0, False), (1001, False), (None, False), ("990", False)):
            self.assertEqual(fsutil.is_recent(noted, 100, now=1000), recent, noted)


if __name__ == "__main__":
    unittest.main()
