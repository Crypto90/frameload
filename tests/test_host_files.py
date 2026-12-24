"""Files FrameLoad shares with the system: podman's containers.conf, and the log of a server without systemd."""
from __future__ import annotations
import tests  # noqa: F401 - first: a throwaway home folder and no network

import os
import re
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from frameload.system import applog, steamos

try:
    import tomllib
except ImportError:
    tomllib = None

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")


class TempCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def write(self, path, text):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(text)

    def read(self, path):
        with open(path, encoding="utf-8", newline="") as f:
            return f.read()


@unittest.skipUnless(tomllib, "needs Python 3.11")
class TestContainersConf(TempCase):
    def setUp(self):
        super().setUp()
        self.conf = os.path.join(self.tmp, "containers", "containers.conf")
        p = patch.object(steamos, "CONTAINERS_CONF", self.conf)
        p.start()
        self.addCleanup(p.stop)

    def test_the_line_goes_into_the_table_that_is_there(self):
        rest = '[engine]\nruntime = "crun"\n'
        for text in ("", "\n", "[containers]\n", "[containers]", "[containers]\npids_limit = 0\n" + rest, "[ containers ]  # mine\nlog_size_max = 5\n",
                     "  [containers]\n\n  pids_limit = 0\n", "[containers]\r\npids_limit = 0\r\n", rest, rest.rstrip(), "# [containers]\n" + rest,
                     'x = "[containers]"\n', "# keyring = true\n"):
            self.write(self.conf, text)
            self.assertEqual(steamos.ensure_host_podman_fixes(), ["podman keyring=false configured"], text)
            data = tomllib.loads(self.read(self.conf))
            self.assertIs(data["containers"].pop("keyring"), False, text)
            self.assertEqual({k: v for k, v in data.items() if v}, {k: v for k, v in tomllib.loads(text).items() if v}, text)
            for line in text.split("\n"):
                self.assertIn(line, self.read(self.conf))
            self.assertEqual(steamos.ensure_host_podman_fixes(), [])  # once
        os.remove(self.conf)
        self.assertEqual(len(steamos.ensure_host_podman_fixes(strict=True)), 1)

    def test_a_file_it_cannot_be_added_to_stays_as_it_is(self):
        for text in ('containers = { pids_limit = 0 }\n', "[containers\n", "[containers]\n[containers]\n", "\x00"):
            self.write(self.conf, text)
            self.assertEqual(steamos.ensure_host_podman_fixes(), [], text)
            with self.assertRaisesRegex(ValueError, "was left as it is"):
                steamos.ensure_host_podman_fixes(strict=True)  # the button says so
            self.assertEqual(self.read(self.conf), text)
        self.write(self.conf, "[containers]\nkeyring = true\n")  # the player's own choice
        self.assertEqual(steamos.ensure_host_podman_fixes(strict=True), [])
        self.assertEqual(self.read(self.conf), "[containers]\nkeyring = true\n")

    def test_a_full_drive_leaves_the_old_file(self):
        self.write(self.conf, "[containers]\npids_limit = 0\n")
        with patch("frameload.system.fsutil.os.fsync", side_effect=OSError(28, "No space left on device")):
            self.assertEqual(steamos.ensure_host_podman_fixes(), [])
        self.assertEqual(self.read(self.conf), "[containers]\npids_limit = 0\n")
        self.assertEqual(os.listdir(os.path.dirname(self.conf)), ["containers.conf"])


class TestServerLog(TempCase):
    """What a FrameLoad without systemd writes, and what System > FrameLoad Log shows of it."""

    def test_the_log_shows_the_file_run_sh_writes(self):
        run_sh = self.read(os.path.join(ROOT, "run.sh"))
        self.assertIn('DATA_DIR="$HOME/.local/share/frameload"\n', run_sh)
        self.assertIn('LOG_FILE="$DATA_DIR/server.log"\n', run_sh)
        home = os.path.expanduser("~")
        self.assertEqual(applog.SERVER_LOG, os.path.join(home, ".local/share/frameload/server.log"))
        log = os.path.join(self.tmp, "server.log")
        with patch.object(applog, "SERVER_LOG", log), patch.object(applog, "_run", return_value=""):  # an empty journal
            self.assertEqual((applog.read()["source"], applog.read()["lines"]), ("", []))
            self.write(log + ".1", "old 1\nold 2\n")
            self.write(log, "new 1\nMain process exited\n")
            answer = applog.read()
        self.assertEqual((answer["source"], answer["lines"]), ("server.log", ["old 1", "old 2", "new 1", "Main process exited"]))
        self.assertEqual(answer["lifecycle"], ["Main process exited"])

        def systemd(cmd, main_pid=0):
            return f"MainPID={main_pid}\n" if cmd[0] == "systemctl" else "" if "-k" in cmd else "what the service said\n"
        with patch.object(applog, "SERVER_LOG", log):
            with patch.object(applog, "_run", side_effect=systemd):  # this server was started without the service
                self.assertEqual(applog.read()["lines"][-1], "Main process exited")
            with patch.object(applog, "_run", side_effect=lambda cmd: systemd(cmd, os.getpid())):
                self.assertEqual((applog.read()["source"], applog.read()["lines"]), ("journal", ["what the service said"]))

    @unittest.skipUnless(shutil.which("bash"), "needs bash")
    def test_a_restart_keeps_what_the_last_run_wrote(self):
        """run.sh's own lines, with a stand-in for the server."""
        run_sh = self.read(os.path.join(ROOT, "run.sh"))
        start = re.search(r"    # What the runs before it wrote stays.*?server\.log|    # What the runs before it wrote stays", run_sh)
        lines = run_sh[start.start():run_sh.index('    echo $! > "$PID_FILE"')]
        self.assertIn("nohup /usr/bin/python3 -m frameload.cli serve", lines)
        script = f"set -euo pipefail\nLOG_FILE={self.tmp}/server.log PORT=1\n" + lines.replace(
            "nohup /usr/bin/python3 -m frameload.cli serve --host 0.0.0.0 --port", "echo why it ended").replace("2>&1 &", "2>&1")

        def run():
            subprocess.run(["bash", "-c", script], check=True, timeout=20, capture_output=True)

        log = os.path.join(self.tmp, "server.log")
        run()
        run()
        self.assertEqual(self.read(log).count("why it ended"), 2)
        self.assertEqual(self.read(log).count("--- FrameLoad starts: 20"), 2)
        self.assertEqual(os.listdir(self.tmp), ["server.log"])
        self.write(log, "x" * 2_000_001 + "\nthe end\n")
        run()
        self.assertTrue(self.read(log + ".1").endswith("the end\n"))
        self.assertLess(os.path.getsize(log), 200)


if __name__ == "__main__":
    unittest.main()
