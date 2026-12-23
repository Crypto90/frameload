"""The dashboard in a real browser (Playwright's Chromium) on its real server with a made-up library: where the focus is,
what dialogs do with it, answers that say no, a server that goes away. The checks are in dashboard_browser.js.

Skipped where Node, Playwright or its browser is missing. Nothing here needs the network (see dashboard_server.py)."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(os.path.dirname(HERE), "frameload", "web")


def playwright_is_here():
    node = shutil.which("node")
    if not node:
        return False
    try:
        return subprocess.run([node, "-e", "require('playwright')"], cwd=HERE, capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


class TestInABrowser(unittest.TestCase):
    def test_the_dashboard(self):
        if not playwright_is_here():
            self.skipTest("Playwright for Node is not installed")
        home = tempfile.mkdtemp(prefix="fl-dashboard-")
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        server = subprocess.Popen([sys.executable, os.path.join(HERE, "dashboard_server.py")], env=dict(os.environ, HOME=home),
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        try:
            port = server.stdout.readline().strip()
            self.assertTrue(port.isdigit(), "the test server did not start")
            run = subprocess.run(["node", os.path.join(HERE, "dashboard_browser.js"), f"http://127.0.0.1:{port}/"],
                                 capture_output=True, text=True, encoding="utf-8", timeout=400)
        finally:
            server.stdin.close()  # it ends with its input
            server.stdout.close()
            server.wait(20)
        self.assertEqual(run.returncode, 0, run.stderr[-2000:])
        results = json.loads(run.stdout)
        if "skip" in results:
            self.skipTest(f"no browser: {results['skip']}")
        self.assertGreater(len(results), 25)
        for check, problem in results.items():
            with self.subTest(check):
                self.assertIsNone(problem)


class TestSources(unittest.TestCase):
    """What the browser checks rely on, for machines without one."""

    def setUp(self):
        self.app = self.read("static", "js", "app.js")
        self.page = self.read("templates", "index.html")

    @staticmethod
    def read(*parts):
        with open(os.path.join(WEB, *parts), encoding="utf-8") as f:
            return f.read()

    def test_every_request_goes_through_the_one_helper(self):
        # api() is what notices HTTP errors, {error} and success: false, and a server that does not answer.
        self.assertEqual(len(re.findall(r"\bfetch\(", self.app)), 1)
        self.assertIn("answer.success !== false", self.app)
        for look in "abcdef":
            self.assertNotIn("fetch(", self.read("static", "js", "skins", f"{look}.js"))

    def test_every_dialog_opens_and_closes_in_one_place(self):
        # openDialog / closeDialog move the focus; a class set elsewhere would leave it behind the dialog.
        self.assertEqual(len(re.findall(r'classList\.(?:add|remove)\("open"\)', self.app)), 2 + 3)  # and the Storage menu
        dialogs = re.findall(r'<div id="([\w-]+)" class="modal-backdrop[^"]*"', self.page)
        self.assertGreater(len(dialogs), 15)
        for dialog in dialogs:
            self.assertRegex(self.app, rf'openDialog\("{dialog}"', dialog)
            part = self.page[self.page.index(f'<div id="{dialog}"'):]
            tag = re.search(r'<div [^>]*aria-modal="true"[^>]*>', part[:700])
            self.assertTrue(tag, dialog)
            self.assertRegex(tag.group(0), r'role="(alert)?dialog"', dialog)
            title = re.search(r'aria-labelledby="([\w-]+)"', tag.group(0))
            if title:
                self.assertIn(f'id="{title.group(1)}"', self.page)
            else:
                self.assertIn("aria-label=", tag.group(0))

    def test_the_dialogs_lie_outside_what_they_shut_off(self):
        shell = self.page[self.page.index('<div class="app-shell">'):self.page.index('<div id="downloads-drawer"')]
        self.assertNotIn("modal-backdrop", shell)
        self.assertIn('querySelectorAll(".app-shell, #downloads-drawer")', self.app)

    def test_what_the_keyring_button_asks_the_self_test_for(self):
        name = re.search(r'c\.name === "([^"]+)"', self.app).group(1)
        with open(os.path.join(os.path.dirname(WEB), "system", "doctor.py"), encoding="utf-8") as f:
            self.assertIn(f'_check("{name}"', f.read())

    def test_every_look_names_its_tiles(self):
        # data-nav-key: how the focus finds a game again after a redraw.
        for look in "abcdef":
            source = self.read("static", "js", "skins", f"{look}.js")
            self.assertIn("data-nav-key=", source, look)
            self.assertNotIn("onkeydown", source, look)  # Enter and Space are gamepad.js's, once for all looks


if __name__ == "__main__":
    unittest.main()
