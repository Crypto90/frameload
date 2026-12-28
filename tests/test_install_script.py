"""install.sh, run.sh and frameload-installer.sh really run here, each test in a throwaway home.

curl, systemctl and the other system tools are stand-ins: curl serves files from a folder instead of GitHub, systemctl
starts and stops what the service file says, git clones from a local repository. FrameLoad's port 5050 is replaced by a
free one in the copies of the scripts, so a FrameLoad on this machine is never touched. The program is a small one with
the modules the scripts use; TestTheRealProgram runs FrameLoad itself. The servers run as SERVER instead of
"-m frameload.cli serve", so that nothing on this machine takes them for a real one."""
from __future__ import annotations
import tests  # noqa: F401 - first: a throwaway home folder and no network

import contextlib
import fcntl
import hashlib
import importlib.util
import io
import json
import os
import random
import re
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
import urllib.request
from unittest.mock import patch

from frameload import server

REPO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
SCRIPTS = ("install.sh", "run.sh", "uninstall.sh")
DOWNLOADS = "https://github.com/Crypto90/frameload/releases/latest/download/"

SERVER = "-m frameload.cli_test serve"

# In a release: the files are put in place as always, and the rest of the installation is left out (it takes a second).
FILES_ONLY = "#!/bin/bash\n# FrameLoad: 1-Click On-Device Installer for Steam Frame\necho files only\n"

# A program with the modules install.sh and run.sh call. "serve" answers /api/config, without a version when
# ~/tells-no-version is there (FrameLoad up to v1.6.0), and only after as many seconds as ~/starts-slowly says. It ends
# when its home folder is gone.
PROGRAM = {
    "frameload/__init__.py": '__version__ = "{version}"\n',
    "frameload/cli.py": "# in cli_test.py\n",
    "frameload/cli_test.py": '''
import http.server, json, os, sys, threading, time
from . import __version__
config = {{}} if os.path.exists(os.path.expanduser("~/tells-no-version")) else {{"version": __version__}}
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        moving = os.path.exists(os.path.expanduser("~/moving"))
        moves = [{{"title": "Old", "running": False}}, {{"title": "Neon Drift", "running": moving}}]
        data = json.dumps({{"moves": moves}} if self.path == "/api/storage/moves" else config).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
    def log_message(self, *args):
        pass
def end_with_the_test():
    while os.path.isdir(os.environ["HOME"]):
        time.sleep(0.5)
    os._exit(0)
if __name__ == "__main__" and sys.argv[1] == "serve":
    threading.Thread(target=end_with_the_test, daemon=True).start()
    port = int(sys.argv[sys.argv.index("--port") + 1])
    if os.path.exists(os.path.expanduser("~/starts-slowly")):
        with open(os.path.expanduser("~/starts-slowly")) as f:
            time.sleep(float(f.read()))
    http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
''',
    "frameload/manager/__init__.py": "",
    "frameload/manager/guard.py": '''
import os
def open_apps():
    return [{{"title": "Neon Drift", "package": "com.neon.drift"}}] if os.path.exists(os.path.expanduser("~/playing")) else []
''',
    "frameload/system/__init__.py": "",
    "frameload/system/shortcuts.py": "def register_frameload(app_dir):\n    return {{'success': True, 'users': {{}}}}\n",
    "frameload/system/steamos.py": "def ensure_host_podman_fixes():\n    pass\n",
}

CURL = r'''#!/bin/bash
# curl [-fsSL] [-o file] url: the files of the release from $STUB_WWW, nothing else.
out="" url=""
while (( $# )); do
    case "$1" in -o) out="$2"; shift ;; -*) ;; *) url="$1" ;; esac
    shift
done
echo "$url" >> "$STUB_WWW/../curl.log"
file="$STUB_WWW/${url#https://github.com/Crypto90/frameload/releases/latest/download/}"
[[ "$url" == https://github.com/Crypto90/frameload/releases/latest/download/* && -f "$file" ]] || {
    echo "curl: (22) The requested URL returned error: 404" >&2; exit 22; }
if [[ -n "$out" ]]; then cat "$file" > "$out"; else cat "$file"; fi
'''

SYSTEMCTL = r'''#!/bin/bash
# systemctl --user <command> [--now] [--quiet] frameload.service, one service, no restarts by itself.
[[ -f "$HOME/no-systemd" ]] && { echo "Failed to connect to user scope bus" >&2; exit 1; }
shift
echo "$*" >> "$HOME/systemctl.log"
unit="$HOME/.config/systemd/user/frameload.service" enabled="$HOME/enabled" pidfile="$HOME/service.pid"
running() { [[ -f "$pidfile" ]] && grep -qv ") Z " "/proc/$(cat "$pidfile")/stat" 2>/dev/null; }
start() {
    running && return 0
    local cmd; cmd="$(sed -n 's/^ExecStart=//p' "$unit")"
    cd "$(sed -n 's/^WorkingDirectory=//p' "$unit" | sed 's/%%/%/g')" || exit 1
    PYTHONPATH="$PWD" setsid $cmd >/dev/null 2>&1 < /dev/null &
    echo $! > "$pidfile"
}
stop() {
    running && kill "$(cat "$pidfile")"
    while running; do sleep 0.05; done
    rm -f "$pidfile"
}
case "$1" in
    daemon-reload) ;;
    enable) touch "$enabled"; [[ "$*" == *--now* ]] && start ;;
    disable) rm -f "$enabled" ;;
    is-enabled) [[ -f "$enabled" ]] ;;
    is-active) if running; then echo active; else echo inactive; exit 3; fi ;;
    start) start ;;
    stop) stop ;;
    restart) stop; start ;;
    *) exit 1 ;;
esac
'''


def free_port():
    """Below the range the system gives to outgoing connections, so that none takes it while a server restarts."""
    while True:
        port = random.randint(20000, 32000)
        with socket.socket() as s, contextlib.suppress(OSError):
            s.bind(("127.0.0.1", port))
            return port


def alive(pid):
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as f:
            return f.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def plain(text):
    return re.sub(r"\x1b\[[0-9;]*m", "", text)


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("bash") and os.path.exists("/usr/bin/python3"),
                     "the scripts need Linux, bash and /usr/bin/python3")
class ScriptCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fl-install-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, "home")
        self.app = os.path.join(self.home, "Applications", "FrameLoad")
        self.data = os.path.join(self.home, ".local", "share", "frameload")
        self.www = os.path.join(self.tmp, "www")
        self.port = free_port()
        self.write("home/.local/share/frameload/config.json", '{"mine": 1}')
        os.makedirs(self.www)
        for name, text in (("curl", CURL), ("systemctl", SYSTEMCTL), ("hostname", "#!/bin/sh\necho 192.0.2.1\n"),
                           *((n, "#!/bin/sh\nexit 1\n") for n in ("7za", "7z", "podman", "pgrep", "xdg-mime", "flatpak"))):
            self.write("stubs/" + name, text, 0o755)
        self.write("gitconfig", f'[user]\nname = Test\nemail = test@example.org\n[url "file://{self.tmp}/origin.git"]\n'
                                "insteadOf = https://github.com/Crypto90/frameload.git\n[protocol \"file\"]\nallow = always\n")
        self.env = {**{k: v for k, v in os.environ.items() if not k.startswith(("FRAMELOAD_", "GIT_", "PYTHON"))},
                    "HOME": self.home, "PATH": f"{self.tmp}/stubs:{os.environ.get('PATH', '/usr/bin:/bin')}",
                    "STUB_WWW": self.www, "GIT_CONFIG_GLOBAL": f"{self.tmp}/gitconfig", "GIT_CONFIG_SYSTEM": "/dev/null",
                    "XDG_RUNTIME_DIR": self.tmp, "PYTHONDONTWRITEBYTECODE": "1", "LC_ALL": "C.UTF-8"}
        self.addCleanup(self.stop_servers)

    def stop_servers(self):
        for path in (os.path.join(self.home, "service.pid"), os.path.join(self.data, "frameload.pid")):
            with contextlib.suppress(OSError, ValueError):
                with open(path, encoding="utf-8") as f:
                    pid = int(f.read())
                with open(f"/proc/{pid}/cmdline", encoding="utf-8") as f:
                    if str(self.port) in f.read().split("\0"):
                        os.kill(pid, signal.SIGKILL)

    def write(self, name, text, mode=0o644):
        path = os.path.join(self.tmp, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.chmod(path, mode)
        return path

    def read(self, *parts):
        with open(os.path.join(self.tmp, *parts), encoding="utf-8") as f:
            return f.read()

    def script(self, name):
        with open(os.path.join(REPO, name), encoding="utf-8") as f:
            text = f.read().replace("5050", str(self.port)).replace("sleep 0.5", "sleep 0.1")
        return text.replace("-m frameload.cli serve", SERVER)

    def program(self, folder, version, **more):
        """Writes a FrameLoad of this version into the folder (inside self.tmp)."""
        files = {name: text.format(version=version) for name, text in PROGRAM.items()}
        files.update(more.get("files", {}))
        for name in SCRIPTS:
            files.setdefault(name, self.script(name))
        for name, text in files.items():
            self.write(os.path.join(folder, name), text, 0o755 if name in SCRIPTS else 0o644)

    def release(self, version, **more):
        """Publishes a release of this version: the archive and SHA256SUMS that curl finds."""
        shutil.rmtree(os.path.join(self.tmp, "src"), ignore_errors=True)
        self.program("src", version, **more)
        name = f"frameload-v{version}-standalone.tar.gz"
        with tarfile.open(os.path.join(self.www, name), "w:gz") as tar:
            for item in sorted(os.listdir(os.path.join(self.tmp, "src"))):
                tar.add(os.path.join(self.tmp, "src", item), arcname=item)
        with open(os.path.join(self.www, name), "rb") as f:
            digest = hashlib.sha256(f.read()).hexdigest()
        self.write("www/SHA256SUMS", f"{'0' * 64}  frameload-installer.sh\n{digest}  {name}\n")
        return os.path.join(self.www, name)

    def run_bash(self, *args, stdin=None, cwd=None):
        proc = subprocess.run(["bash", *args], cwd=cwd or self.tmp, env=self.env, input=stdin or "", text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60, encoding="utf-8")
        return proc.returncode, plain(proc.stdout)

    def one_liner(self, *args, cwd=None):
        """curl -fsSL .../main/install.sh | bash [-s -- args]"""
        return self.run_bash("-s", "--", *args, stdin=self.script("install.sh"), cwd=cwd)

    def installed(self, *args):
        """bash ~/Applications/FrameLoad/install.sh"""
        return self.run_bash(os.path.join(self.app, "install.sh"), *args)

    def run_sh(self, arg):
        """bash ~/Applications/FrameLoad/run.sh <arg>"""
        with patch.dict(self.env, FRAMELOAD_PORT=str(self.port)):
            return self.run_bash(os.path.join(self.app, "run.sh"), arg)

    def running(self):
        """(version the server on the port tells, its pid); (None, None) without a server"""
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/api/config", timeout=2) as resp:
                version = json.load(resp).get("version", "unknown")
        except OSError:
            return None, None
        for pid in (int(p) for p in os.listdir("/proc") if p.isdigit()):
            with contextlib.suppress(OSError):
                with open(f"/proc/{pid}/cmdline", encoding="utf-8") as f:
                    args = f.read().split("\0")
                if args[1:4] == SERVER.split() and str(self.port) in args:
                    return version, pid
        return version, None

    def cut_off(self, command, item):
        """The one-liner is killed (an empty battery) when it runs this command with this argument."""
        stub = os.path.join(self.tmp, "stubs", command)
        real = shutil.which(command)
        if os.path.exists(stub):
            real = stub + ".real"
            os.rename(stub, real)
        self.write(stub, f'''#!/bin/bash
for arg; do
    [[ "$arg" == {item} ]] || continue
    installer=$PPID
    while read -r _ _ _ parent _ < /proc/$installer/stat && [[ $parent != {os.getpid()} ]]; do installer=$parent; done
    kill -9 $installer
    exit 1
done
exec {real} "$@"
''', 0o755)
        code, out = self.one_liner()
        os.remove(stub)
        if real == stub + ".real":
            os.rename(real, stub)
        self.assertEqual(code, -signal.SIGKILL, (command, item, out))
        self.assertTrue([name for name in os.listdir(self.app) if name.startswith(".frameload-update.")], (command, item))

    def assertUserData(self):
        self.assertEqual(self.read(self.data, "config.json"), '{"mine": 1}')

    def assertNoSuccess(self, code, out):
        self.assertNotEqual(code, 0, out)
        self.assertNotIn("successfully", out)


class TestOneLineInstaller(ScriptCase):
    def test_a_new_install_takes_the_release_when_git_has_nothing(self):
        self.release("1.0.1")
        code, out = self.one_liner()
        self.assertEqual(code, 0, out)
        self.assertIn("FrameLoad 1.0.1 successfully installed!\n", out)  # and no version before it
        self.assertNotIn("unbound variable", out)
        self.assertEqual(self.running()[0], "1.0.1")
        self.assertEqual(sorted(os.listdir(self.app)), ["frameload", *SCRIPTS])
        self.assertUserData()

    def test_a_release_install_gets_the_new_release_and_runs_it(self):
        self.release("1.0.0", files={"frameload/gone.py": "", "docs/old.md": "old"})
        self.one_liner()
        old_pid = self.running()[1]
        self.assertTrue(old_pid)
        self.write(os.path.join(self.app, "my-notes.txt"), "mine")
        self.release("1.0.1", files={"docs/new.md": "new"})

        code, out = self.one_liner(cwd=self.app)  # the terminal may well be in FrameLoad's folder
        self.assertEqual(code, 0, out)
        self.assertIn("Updated the files from FrameLoad 1.0.0 to 1.0.1", out)
        self.assertIn("FrameLoad 1.0.1 successfully installed! (before: 1.0.0)", out)
        version, pid = self.running()
        self.assertEqual(version, "1.0.1")
        self.assertNotEqual(pid, old_pid)
        self.assertFalse(alive(old_pid))
        self.assertFalse(os.path.exists(os.path.join(self.app, "frameload", "gone.py")))
        self.assertEqual(os.listdir(os.path.join(self.app, "docs")), ["new.md"])
        self.assertEqual(self.read(self.app, "my-notes.txt"), "mine")
        self.assertEqual(sorted(os.listdir(self.app)), ["docs", "frameload", "install.sh", "my-notes.txt", "run.sh",
                                                        "uninstall.sh"])  # nothing left over
        self.assertUserData()

        # Again: the newest version is there already, and a broken file is repaired.
        os.remove(os.path.join(self.app, "frameload", "system", "shortcuts.py"))
        code, out = self.one_liner()
        self.assertEqual(code, 0, out)
        self.assertIn("FrameLoad 1.0.1 is the newest version", out)
        self.assertTrue(os.path.isfile(os.path.join(self.app, "frameload", "system", "shortcuts.py")))

    def test_a_release_that_cannot_be_used_changes_nothing(self):
        self.release("1.0.1")
        self.one_liner()
        before = self.running()
        self.assertEqual(before[0], "1.0.1")
        files = {name: self.read(self.app, name) for name in ("frameload/__init__.py", *SCRIPTS)}

        def refused(reason):
            code, out = self.one_liner()
            self.assertNoSuccess(code, out)
            self.assertIn(reason, out)
            self.assertIn("Nothing was changed", out)
            self.assertEqual({name: self.read(self.app, name) for name in files}, files)
            self.assertEqual(sorted(os.listdir(self.app)), ["frameload", *SCRIPTS])
            self.assertEqual(self.running(), before)

        archive = self.release("1.0.2")
        with open(archive, "ab") as f:
            f.write(b"x")
        refused("does not match its checksum")
        os.remove(archive)
        refused("could not be downloaded")
        os.remove(os.path.join(self.www, "SHA256SUMS"))
        refused("could not be downloaded")
        self.release("1.0.2", files={"frameload/cli.py": ""})
        refused("not complete (frameload/cli.py is missing)")
        self.assertUserData()

    def test_nothing_downloaded_is_no_success(self):
        code, out = self.one_liner()
        self.assertNoSuccess(code, out)
        self.assertIn("could not be downloaded from GitHub", out)
        self.assertEqual(os.listdir(self.app), [])
        self.assertIsNone(self.running()[0])

    def test_a_folder_with_other_files_is_left_alone(self):
        self.release("1.0.1")
        self.write(os.path.join(self.app, "docs", "letter.txt"), "mine")
        code, out = self.one_liner()
        self.assertNoSuccess(code, out)
        self.assertIn("holds other files, but no FrameLoad", out)
        self.assertEqual(os.listdir(self.app), ["docs"])
        self.assertEqual(self.read(self.app, "docs", "letter.txt"), "mine")
        # What an interrupted installer left there does not count.
        shutil.rmtree(self.app)
        self.write(os.path.join(self.app, ".frameload-update.Ab12Cd", "new", "run.sh"), "")
        code, out = self.one_liner()
        self.assertEqual((code, self.running()[0]), (0, "1.0.1"), out)
        self.assertEqual(sorted(os.listdir(self.app)), ["frameload", *SCRIPTS])

    def test_somebody_elses_files_are_never_taken_for_a_frameload(self):
        self.release("1.0.1", files={"docs/new.md": "new", "README.md": "new"})
        ours = self.script("install.sh")
        for files in ({"install.sh": "#!/bin/bash\necho mine\n", "run.sh": "mine", "docs/letter.txt": "mine"},
                      {"install.sh": ours, "docs/letter.txt": "mine", "README.md": "mine"},  # only our installer was downloaded
                      {"frameload/game.apk": "mine"}, {"frameload/frameload/cli.py": "mine", "docs/letter.txt": "mine"}):
            shutil.rmtree(self.app, ignore_errors=True)
            for name, text in files.items():
                self.write(os.path.join(self.app, name), text)
            code, out = self.one_liner()
            self.assertNoSuccess(code, out)
            self.assertIn("holds other files, but no FrameLoad. Nothing was changed.", out)
            self.assertEqual({name: self.read(self.app, name) for name in files}, files)
            self.assertEqual(sorted(os.listdir(self.app)), sorted({name.split("/")[0] for name in files}))

    def test_a_broken_install_is_repaired(self):
        self.program(self.app, "1.0.1")
        self.write(os.path.join(self.app, "my-notes.txt"), "mine")
        self.release("1.0.2", files={"install.sh": FILES_ONLY, "README.md": ""})
        for broken in ("frameload/__init__.py", "frameload/cli.py", "install.sh", "run.sh", "frameload"):
            path = os.path.join(self.app, broken)
            shutil.rmtree(path) if os.path.isdir(path) else os.remove(path)
            code, out = self.one_liner()
            self.assertEqual(code, 0, (broken, out))
            self.assertEqual(sorted(os.listdir(self.app)), ["README.md", "frameload", "install.sh", "my-notes.txt", "run.sh",
                                                            "uninstall.sh"], broken)
            self.assertTrue(os.path.exists(path), broken)

        shutil.rmtree(os.path.join(self.app, "frameload"))
        self.write(os.path.join(self.app, "install.sh"), self.script("install.sh"))
        self.release("1.0.3")
        code, out = self.installed()  # the installer that is still there does it too
        self.assertEqual((code, self.running()[0]), (0, "1.0.3"), out)
        self.assertIn("FrameLoad 1.0.3 successfully installed!", out)

    # Every step at which an update can end: downloading, unpacking, before and after each file is moved out and in.
    STEPS = [("curl", "*/SHA256SUMS"), ("tar", "*.tar.gz"), *(("mv", item) for name in ("frameload", "docs", *SCRIPTS)
             for item in (f"{{app}}/{name}", f"*/new/{name}")), ("rm", "{app}/.frameload-update.[!?]*")]

    def test_an_update_that_was_cut_off_loses_nothing(self):
        sums = os.path.join(self.www, "SHA256SUMS")
        self.program("before", "1.0.1", files={"docs/old.md": "old"})
        self.release("1.0.2", files={"docs/new.md": "new"})
        for command, item in self.STEPS:
            shutil.rmtree(self.app, ignore_errors=True)
            shutil.copytree(os.path.join(self.tmp, "before"), self.app)
            self.write(os.path.join(self.app, "my-notes.txt"), "mine")
            self.cut_off(command, item.replace("{app}", self.app))
            # Without a network the next run brings back what had been moved out: nothing is missing or half there.
            os.rename(sums, sums + ".away")
            code, out = self.one_liner()
            os.rename(sums + ".away", sums)
            self.assertNoSuccess(code, out)
            self.assertIn("could not be downloaded", out)
            self.assertEqual(sorted(os.listdir(self.app)), sorted(["docs", "frameload", "my-notes.txt", *SCRIPTS]), (command, item))
            for name in ("docs", "frameload", *SCRIPTS):
                self.assertTrue(any(subprocess.run(["diff", "-r", os.path.join(self.tmp, side, name), os.path.join(self.app, name)],
                                                   capture_output=True).returncode == 0 for side in ("before", "src")), (item, name))

        self.cut_off("mv", "*/new/frameload")
        self.assertFalse(os.path.exists(os.path.join(self.app, "frameload")))
        code, out = self.one_liner()
        self.assertEqual((code, self.running()[0]), (0, "1.0.2"), out)
        self.assertEqual(sorted(os.listdir(self.app)), ["docs", "frameload", "install.sh", "my-notes.txt", "run.sh", "uninstall.sh"])
        self.assertUserData()

    def test_a_first_install_that_was_cut_off_is_finished_by_the_next_run(self):
        self.release("1.0.1", files={"README.md": "", "docs/new.md": "new", "install.sh": FILES_ONLY})
        for command, item in [step for step in self.STEPS if "{app}/" not in step[1]] + [("mv", "*/new/README.md")]:
            shutil.rmtree(self.app, ignore_errors=True)
            self.cut_off(command, item)
            code, out = self.one_liner()
            self.assertEqual(code, 0, (command, item, out))
            self.assertIn("files only", out)
            self.assertEqual(sorted(os.listdir(self.app)), ["README.md", "docs", "frameload", *SCRIPTS], (command, item))

    def test_a_full_drive_is_named_beside_the_network(self):
        self.release("1.0.1")
        full = CURL.replace('if [[ -n "$out" ]]; then', 'if [[ -n "$out" ]]; then head -c 99 "$file" > "$out"; '
                            'echo "curl: (23) Failure writing output to destination" >&2; exit 23; fi\nif [[ -n "$out" ]]; then')
        self.write("stubs/curl", full, 0o755)
        code, out = self.one_liner()  # a first install
        self.assertNoSuccess(code, out)
        self.assertIn("the free space on the drive", out)
        self.write("stubs/curl", CURL, 0o755)
        self.one_liner()
        self.release("1.0.2")
        for name, text in (("curl", full), ("tar", "#!/bin/sh\necho 'tar: Cannot write: No space left on device' >&2\nexit 2\n")):
            self.write(f"stubs/{name}", text, 0o755)
            code, out = self.one_liner()
            self.assertNoSuccess(code, out)
            self.assertIn("Nothing was changed.", out)
            self.assertIn("the free space on the drive", out)
            self.assertEqual(self.running()[0], "1.0.1")
            self.write("stubs/curl", CURL, 0o755)

    def test_files_come_back_when_the_new_ones_cannot_be_put_in_place(self):
        self.release("1.0.1")
        self.one_liner()
        self.release("1.0.2")
        # mv fails for the third item it is asked to move into the folder
        self.write("stubs/mv", '#!/bin/bash\n[[ "$1" == */new/run.sh ]] && { echo "mv: no space" >&2; exit 1; }\n'
                               'exec /usr/bin/env -u X PATH=/usr/bin:/bin mv "$@"\n', 0o755)
        code, out = self.one_liner()
        self.assertNoSuccess(code, out)
        self.assertIn("The old ones are back in place", out)
        self.assertIn('"1.0.1"', self.read(self.app, "frameload", "__init__.py"))
        self.assertEqual(sorted(os.listdir(self.app)), ["frameload", *SCRIPTS])
        self.assertEqual(self.running()[0], "1.0.1")

    def test_one_update_at_a_time(self):
        self.write("home/no-systemd", "")  # run.sh starts the server: it must not keep the lock
        self.release("1.0.1")
        self.one_liner()
        self.release("1.0.2")
        self.write(os.path.join(self.app, ".frameload-update.abc123", "new", "run.sh"), "the dashboard's updater put it here")
        folder = os.open(self.app, os.O_RDONLY)  # and it locks the folder (manager/updates.py)
        fcntl.flock(folder, fcntl.LOCK_EX)
        code, out = self.one_liner()
        self.assertNoSuccess(code, out)
        self.assertIn("is being updated already", out)
        self.assertTrue(os.path.exists(os.path.join(self.app, ".frameload-update.abc123", "new", "run.sh")))
        os.close(folder)
        for _ in range(2):
            code, out = self.one_liner()
            self.assertEqual((code, self.running()[0]), (0, "1.0.2"), out)


@unittest.skipUnless(shutil.which("git"), "needs git")
class TestGitInstall(ScriptCase):
    def setUp(self):
        super().setUp()
        self.git("init", "-q", "--bare", "-b", "main", os.path.join(self.tmp, "origin.git"))
        self.git("init", "-q", "-b", "main", os.path.join(self.tmp, "up"))
        self.publish("1.0.0")
        code, out = self.one_liner()
        self.assertEqual(code, 0, out)
        self.assertTrue(os.path.isdir(os.path.join(self.app, ".git")))
        self.first = self.git("rev-parse", "--short", "HEAD", cwd=self.app)

    def git(self, *args, cwd=None):
        return subprocess.run(["git", *args], cwd=cwd or self.tmp, env=self.env, check=True, capture_output=True,
                              text=True).stdout.strip()

    def publish(self, version, note="", **more):
        self.program("up", version, **more)
        self.write("up/notes.txt", note)
        self.git("add", "-A", cwd=os.path.join(self.tmp, "up"))
        self.git("commit", "-q", "-m", version + note, cwd=os.path.join(self.tmp, "up"))
        self.git("push", "-q", f"{self.tmp}/origin.git", "main", cwd=os.path.join(self.tmp, "up"))
        return self.git("rev-parse", "--short", "HEAD", cwd=os.path.join(self.tmp, "up"))

    def test_a_link_in_the_repository_arrives_too(self):
        os.symlink("NOTES.md", os.path.join(self.tmp, "up", "notes_link.md"))
        self.write("up/NOTES.md", "x")
        self.publish("1.0.1")
        shutil.rmtree(self.app)
        self.assertEqual(self.one_liner()[0], 0)
        self.assertTrue(os.path.islink(os.path.join(self.app, "notes_link.md")))
        self.assertEqual(self.git("status", "--porcelain", cwd=self.app), "")

    def test_updates_with_git_and_restarts_even_when_the_version_stays_the_same(self):
        self.write(os.path.join(self.app, "mine.txt"), "mine")  # a file git does not know is not in the way
        second = self.publish("1.0.1")
        code, out = self.one_liner()
        self.assertEqual(code, 0, out)
        self.assertIn(f"Updated the files from FrameLoad 1.0.0 ({self.first}) to 1.0.1 ({second})", out)
        version, pid = self.running()
        self.assertEqual(version, "1.0.1")
        third = self.publish("1.0.1", "a fix between two releases")
        code, out = self.one_liner()
        self.assertEqual(code, 0, out)
        self.assertIn(f"1.0.1 ({second}) to 1.0.1 ({third})", out)
        self.assertNotEqual(self.running()[1], pid)
        self.assertEqual(self.read(self.app, "mine.txt"), "mine")
        self.assertEqual(self.git("status", "--porcelain", cwd=self.app), "?? mine.txt")
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "curl.log")), "a git install needs no release")

    def test_a_first_install_that_was_cut_off_is_finished_by_the_next_run(self):
        files = {"install.sh": FILES_ONLY, ".gitignore": "*.pyc\n"}
        self.publish("1.0.1", files=files)
        self.release("1.0.1", files=files)
        for command, item in (("git", "clone"), ("mv", "*/new/frameload"), ("mv", "*/new/notes.txt"), ("mv", "*/new/.git"),
                              ("rm", "*/.frameload-update.[!?]*")):
            shutil.rmtree(self.app)
            self.cut_off(command, item)
            code, out = self.one_liner()
            self.assertEqual(code, 0, (command, item, out))
            self.assertIn("files only", out)
            self.assertFalse([name for name in os.listdir(self.app) if name.startswith(".frameload-update")], (command, item))
            if item in ("*/new/notes.txt", "*/new/.git"):  # the program is there, but not git's folder: a release install
                self.assertFalse(os.path.exists(os.path.join(self.app, ".git")), item)
            else:
                self.assertEqual(self.git("status", "--porcelain", cwd=self.app), "", (command, item))

    def test_a_failed_pull_shows_what_git_says_and_keeps_changed_files(self):
        before = self.running()
        self.write(os.path.join(self.app, "notes.txt"), "my own change")
        self.publish("1.0.1", "in the way")
        code, out = self.one_liner()
        self.assertNoSuccess(code, out)
        self.assertIn("would be overwritten by merge", out)
        self.assertIn("FrameLoad was not updated", out)
        self.assertIn(f"delete the folder {self.app} and run this again", out)
        self.assertEqual(self.read(self.app, "notes.txt"), "my own change")
        self.assertEqual(self.git("stash", "list", cwd=self.app), "")
        self.assertEqual(self.git("rev-parse", "--short", "HEAD", cwd=self.app), self.first)
        self.assertEqual(self.running(), before)

        self.git("checkout", "--", "notes.txt", cwd=self.app)
        shutil.move(f"{self.tmp}/origin.git", f"{self.tmp}/away.git")  # no network
        code, out = self.one_liner()
        self.assertNoSuccess(code, out)
        self.assertIn("origin.git", out)
        self.assertEqual(self.running(), before)

    def test_nothing_is_pulled_onto_a_drive_that_is_almost_full(self):
        """git would stop half-way, with some new files, some old ones and some cut off."""
        self.publish("1.0.1")
        self.write("stubs/df", "#!/bin/sh\necho 'Filesystem 1024-blocks Used Available Capacity Mounted on'\n"
                               "echo '/dev/nvme0n1p8 900000 896000 4000 100% /home'\n", 0o755)
        code, out = self.one_liner()
        self.assertNoSuccess(code, out)
        self.assertIn("almost full. Nothing was changed.", out)
        self.assertEqual(self.git("rev-parse", "--short", "HEAD", cwd=self.app), self.first)
        self.assertEqual(self.running()[0], "1.0.0")

    def test_the_file_of_a_release_updates_with_git_too(self):
        """frameload-installer.sh over it would leave files that git takes for changes made by hand, and refuse every update."""
        build = load_build_release()
        with patch.object(build, "DIST_DIR", self.www), contextlib.redirect_stdout(io.StringIO()):
            installer = build.create_self_extracting_installer(self.release("1.0.1"))
        second = self.publish("1.0.1")
        code, out = self.run_bash(installer)
        self.assertEqual(code, 0, out)
        self.assertIn(f"Updated the files from FrameLoad 1.0.0 ({self.first}) to 1.0.1 ({second})", out)
        self.assertEqual(self.git("status", "--porcelain", cwd=self.app), "")


class TestWhatRunsAfterwards(ScriptCase):
    """An update by hand (git pull, or new files in the folder) and install.sh."""

    def setUp(self):
        super().setUp()
        self.program(self.app, "1.0.0")

    def start_old_then_update(self):
        """1.0.0 runs, as the service or without systemd as run.sh starts it, and the files become those of 1.0.1."""
        self.write("home/.config/systemd/user/frameload.service",
                   f"WorkingDirectory={self.app}\nExecStart=/usr/bin/python3 {SERVER} --host 0.0.0.0 --port {self.port}\n")
        self.run_bash("-c", "systemctl --user enable frameload.service")
        self.run_sh("--daemon")
        version, self.old_pid = self.running()
        self.assertEqual(version, "1.0.0")
        self.program(self.app, "1.0.1")

    def test_the_service_is_restarted(self):
        self.start_old_then_update()
        self.env["FRAMELOAD_PORT"] = "1"  # set for something else in this terminal: the service has its own port
        code, out = self.installed()
        self.assertEqual(code, 0, out)
        self.assertIn("FrameLoad 1.0.1 is verified RUNNING", out)
        self.assertEqual(self.running()[0], "1.0.1")
        self.assertFalse(alive(self.old_pid))
        self.assertIn("(before: 1.0.0)", out)  # the server that ran said so
        self.assertFalse(os.path.exists(os.path.join(self.data, "frameload.pid")), "no second server beside the service")

    def test_a_running_game_keeps_the_old_server_and_the_installer_says_so(self):
        self.start_old_then_update()
        self.write("home/playing", "")
        code, out = self.installed()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.running(), ("1.0.0", self.old_pid))
        self.assertIn("The old FrameLoad (1.0.0) keeps running until FrameLoad is restarted. Neon Drift is running", out)
        self.assertIn(f'To restart it: bash "{self.app}/install.sh"', out)
        self.assertNotIn("verified RUNNING", out)
        os.remove(os.path.join(self.home, "playing"))  # the game is closed, and the player does what it says
        code, out = self.installed()
        self.assertEqual((code, self.running()[0]), (0, "1.0.1"), out)
        self.assertNotIn("keeps running", out)

        # No server ran: starting one ends nothing.
        self.write("home/playing", "")
        self.run_sh("--kill")
        code, out = self.installed()
        self.assertEqual((code, self.running()[0]), (0, "1.0.1"), out)
        self.assertNotIn("keeps running", out)

    def test_a_move_to_another_drive_is_not_cut_off(self):
        self.write("home/moving", "")
        self.start_old_then_update()
        code, out = self.installed()
        self.assertEqual((code, self.running()), (0, ("1.0.0", self.old_pid)), out)
        self.assertIn("The old FrameLoad (1.0.0) keeps running until FrameLoad is restarted. "
                      "Neon Drift is being moved to another drive", out)
        os.remove(os.path.join(self.home, "moving"))
        code, out = self.installed()
        self.assertEqual((code, self.running()[0]), (0, "1.0.1"), out)

    def test_a_server_that_does_not_tell_its_version(self):
        """FrameLoad up to v1.6.0"""
        self.write("home/tells-no-version", "")
        self.run_sh("--daemon")
        version, old_pid = self.running()
        self.assertEqual(version, "unknown")
        os.remove(os.path.join(self.home, "tells-no-version"))
        self.program(self.app, "1.0.1")
        self.write("home/playing", "")
        code, out = self.installed()
        self.assertEqual((code, self.running()), (0, ("unknown", old_pid)), out)
        self.assertIn("The old FrameLoad keeps running until FrameLoad is restarted.", out)
        os.remove(os.path.join(self.home, "playing"))
        code, out = self.installed()
        self.assertEqual((code, self.running()[0]), (0, "1.0.1"), out)
        self.assertIn("FrameLoad 1.0.1 successfully installed!\n", out)

    def test_only_the_expected_7zip_is_installed(self):
        """7-Zip comes from the internet and is run: a file with another checksum must never be."""
        self.write("7zip/7zzs", "#!/bin/sh\necho 7-Zip\n", 0o755)
        archive = os.path.join(self.tmp, "7zip.tar.xz")
        with tarfile.open(archive, "w:xz") as tar:
            tar.add(os.path.join(self.tmp, "7zip", "7zzs"), arcname="7zzs")
        with open(archive, "rb") as f:
            digest = hashlib.sha256(f.read()).hexdigest()
        self.write("stubs/which", '#!/bin/sh\n[ "$1" = 7za ] && exit 1\nexec /usr/bin/which "$@"\n', 0o755)
        curl = "#!/bin/bash\n[[ -e $HOME/offline ]] && exit 6\n[[ \"$*\" == *ip7z/7zip/releases* ]] && cp %s \"$3\"\n"
        self.write("stubs/curl", curl % archive, 0o755)
        installed = os.path.join(self.data, "bin", "7za")

        code, out = self.installed()
        self.assertEqual(code, 0, out)  # FrameLoad itself is fine without it
        self.assertIn("7-Zip is not the file FrameLoad expects", out)
        self.assertEqual(os.listdir(os.path.join(self.data, "bin")), [])

        self.write("home/offline", "")
        self.assertIn("7-Zip could not be downloaded", self.installed()[1])
        self.assertEqual(os.listdir(os.path.join(self.data, "bin")), [])
        os.remove(os.path.join(self.home, "offline"))

        script = os.path.join(self.app, "install.sh")
        text = re.sub(r"SHA256=[0-9a-f]{64}", "SHA256=" + digest, self.read(script))
        self.write(script, text, 0o755)
        code, out = self.installed()
        self.assertIn("Installed standalone 7za", out)
        self.assertEqual(os.listdir(os.path.join(self.data, "bin")), ["7za"])
        self.assertEqual(subprocess.run([installed], capture_output=True, text=True).stdout, "7-Zip\n")

    def test_an_unanswered_question_about_games_counts_as_a_game(self):
        self.start_old_then_update()
        self.write(os.path.join(self.app, "frameload", "manager", "guard.py"), "raise RuntimeError\n")
        code, out = self.installed()
        self.assertEqual((code, self.running()), (0, ("1.0.0", self.old_pid)), out)
        self.assertIn("could not check whether a game is running", out)

    def test_the_updaters_flags_leave_the_server_alone(self):
        self.start_old_then_update()
        for flag in ("--no-restart", "--update"):
            code, out = self.installed(flag)
            self.assertEqual((code, self.running()), (0, ("1.0.0", self.old_pid)), out)
            self.assertIn(f"because of {flag}", out)
        # What the updater in the dashboard does then
        self.run_bash("-c", "systemctl --user is-active frameload.service && systemctl --user restart frameload.service")
        self.run_sh("--daemon")
        self.assertEqual(self.running()[0], "1.0.1")

    def test_without_systemd_the_server_is_replaced_too(self):
        self.write("home/no-systemd", "")
        self.start_old_then_update()
        code, out = self.installed()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.running()[0], "1.0.1")
        self.assertTrue(os.path.isfile(os.path.join(self.home, ".config", "autostart", "frameload.desktop")))
        self.assertFalse(alive(self.old_pid))
        # The service takes over from a server started without it, instead of fighting it for the port.
        os.remove(os.path.join(self.home, "no-systemd"))
        direct = self.running()[1]
        code, out = self.installed()
        self.assertEqual(code, 0, out)
        self.assertFalse(alive(direct))
        self.assertEqual(str(self.running()[1]), self.read("home/service.pid").strip())

    def test_no_second_server_beside_a_service_that_starts_slowly(self):
        """Steam starts FrameLoad while the service is still coming up: a second server would take its port."""
        self.write("home/.config/systemd/user/frameload.service",
                   f"WorkingDirectory={self.app}\nExecStart=/usr/bin/python3 {SERVER} --host 0.0.0.0 --port {self.port}\n")
        self.run_bash("-c", "systemctl --user enable frameload.service")
        self.write("home/starts-slowly", "4")
        code, out = self.run_sh("--daemon")
        self.assertEqual(code, 0, out)
        self.assertEqual(str(self.running()[1]), self.read("home/service.pid").strip())
        self.assertFalse(os.path.exists(os.path.join(self.data, "frameload.pid")))

        # A service that ends at once is not waited for: run.sh starts the server itself.
        os.remove(os.path.join(self.home, "starts-slowly"))
        self.run_sh("--kill")
        self.write("home/.config/systemd/user/frameload.service", f"WorkingDirectory={self.app}\nExecStart=/bin/false\n")
        begun = time.monotonic()
        code, out = self.run_sh("--daemon")
        self.assertEqual(code, 0, out)
        self.assertEqual(str(self.running()[1]), self.read(self.data, "frameload.pid").strip())
        self.assertLess(time.monotonic() - begun, 10)

    def test_an_old_server_that_cannot_be_stopped_is_no_success(self):
        self.write("home/no-systemd", "")
        self.start_old_then_update()
        os.remove(os.path.join(self.data, "frameload.pid"))  # nobody knows this server
        code, out = self.installed()
        self.assertNoSuccess(code, out)
        self.assertIn("could not be stopped", out)
        self.assertIn("Restart the headset", out)
        os.kill(self.old_pid, signal.SIGKILL)

    def test_a_server_that_does_not_start_is_no_success(self):
        self.write("home/no-systemd", "")
        self.write(os.path.join(self.app, "frameload", "cli_test.py"), "raise SystemExit('broken build')\n")
        for name in ("install.sh", "run.sh"):  # do not wait the full time for it
            self.write(os.path.join(self.app, name), self.script(name).replace("sleep 0.1", "sleep 0.01"), 0o755)
        code, out = self.installed()
        self.assertNoSuccess(code, out)
        self.assertIn("its server did not start", out)
        self.assertIn("broken build", out)


class TestWhatIsWritten(ScriptCase):
    def test_a_folder_with_special_characters_in_its_name(self):
        self.app = os.path.join(self.home, """My "VR" Games' 100% $HOME `x` \\n""")
        self.program(self.app, "1.0.1")
        code, out = self.installed()
        self.assertEqual((code, self.running()[0]), (0, "1.0.1"), out)
        self.assertIn("Successfully registered FrameLoad", out)

        def command(path):
            """The program and its arguments in a desktop entry, read as the Desktop Entry Specification says."""
            line = re.search("^Exec=(.*)$", self.read(path), re.M)[1]
            line = re.sub(r"\\(.)", lambda m: {"s": " ", "n": "\n", "t": "\t", "r": "\r"}.get(m[1], m[1]), line)
            if not line.startswith('"'):
                return tuple(line.split(" ", 1))
            program, arguments = re.fullmatch(r'"((?:[^"`$\\]|\\["`$\\])*)" (.*)', line).groups()
            return re.sub(r"\\(.)", r"\1", program).replace("%%", "%"), arguments

        run_sh = os.path.join(self.app, "run.sh")
        launcher = "home/.local/share/applications/frameload.desktop"
        self.assertEqual(command(launcher), (run_sh, "%u"))
        icon = re.search("^Icon=(.*)$", self.read(launcher), re.M)[1].replace("\\\\", "\\")
        self.assertEqual(icon, os.path.join(self.app, "frameload/web/static/assets/icon.png"))
        code, out = self.run_bash(os.path.join(self.home, ".local", "bin", "frameload"), "--kill")
        self.assertEqual(out, "FrameLoad server stopped.\n")

        unit = "home/.config/systemd/user/frameload.service"
        escaped = self.app.replace("%", "%%")
        self.assertIn(f"\nWorkingDirectory={escaped}\n", self.read(unit))
        escaped = escaped.replace("\\", "\\\\").replace('"', '\\"')
        self.assertIn(f'\nEnvironment="PYTHONPATH={escaped}"\n', self.read(unit))
        self.assertIn(f"\nRestartPreventExitStatus={server.PORT_IN_USE}\n", self.read(unit))
        if shutil.which("systemd-analyze"):
            check = subprocess.run(["systemd-analyze", "--user", "verify", os.path.join(self.tmp, unit)], env=self.env,
                                   capture_output=True, text=True, timeout=60)
            self.assertNotIn("frameload.service", check.stdout + check.stderr)

        self.write("home/no-systemd", "")
        code, out = self.installed()
        self.assertEqual(code, 0, out)
        self.assertEqual(command("home/.config/autostart/frameload.desktop"), (run_sh, "--daemon"))

        self.app = os.path.join(self.home, "Applications", "FrameLoad")  # the usual folder needs no quotes
        self.program(self.app, "1.0.1")
        self.assertEqual(self.installed()[0], 0)
        self.assertIn(f"\nExec={self.app}/run.sh %u\n", self.read(launcher))

    def test_the_pictures_of_older_releases_are_removed(self):
        ours = ("banner.jpg", "banner_option1_stream.jpg", "screenshot_catalog.png", "steamframe_clean_studio.jpg",
                "looks/look-a.jpg", "steam/hero.png", "features/porting.jpg")
        self.program(self.app, "1.0.1", files={f"docs/images/{name}": "picture" for name in ours})
        self.write(os.path.join(self.app, "docs", "images", "my-frame.jpg"), "mine")
        code, out = self.installed()
        self.assertEqual(code, 0, out)
        self.assertEqual(os.listdir(os.path.join(self.app, "docs", "images")), ["my-frame.jpg"])
        os.remove(os.path.join(self.app, "docs", "images", "my-frame.jpg"))
        self.assertEqual(self.installed()[0], 0)
        self.assertFalse(os.path.exists(os.path.join(self.app, "docs")))

        self.program(self.app, "1.0.1", files={"docs/images/banner.jpg": "picture"})  # git has them on its list
        os.makedirs(os.path.join(self.app, ".git"))
        self.assertEqual(self.installed()[0], 0)
        self.assertTrue(os.path.exists(os.path.join(self.app, "docs", "images", "banner.jpg")))

    def test_not_with_sudo(self):
        self.release("1.0.1")
        self.write("stubs/id", "#!/bin/sh\necho 0\n", 0o755)
        self.env["SUDO_USER"] = "deck"
        for run in (self.one_liner, self.installed):
            self.program(self.app, "1.0.0") if run == self.installed else None
            code, out = run()
            self.assertNoSuccess(code, out)
            self.assertIn("Run this as your normal user, not with sudo", out)
        self.assertEqual(os.listdir(os.path.join(self.home, "Applications")), ["FrameLoad"])
        self.assertIsNone(self.running()[0])


def load_build_release():
    spec = importlib.util.spec_from_file_location("build_release", os.path.join(REPO, "scripts", "build_release.py"))
    build = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build)
    return build


class TestReleaseInstaller(ScriptCase):
    def installer(self, version):
        build = load_build_release()
        with patch.object(build, "DIST_DIR", self.www), contextlib.redirect_stdout(io.StringIO()):
            return build.create_self_extracting_installer(self.release(version))

    def test_updates_a_running_install(self):
        self.program(self.app, "1.0.0")
        self.run_sh("--daemon")
        old_pid = self.running()[1]
        self.assertTrue(old_pid)
        code, out = self.run_bash(self.installer("1.0.1"))
        self.assertEqual(code, 0, out)
        self.assertIn("FrameLoad 1.0.1 successfully installed! (before: 1.0.0)", out)
        self.assertEqual(self.running()[0], "1.0.1")
        self.assertFalse(alive(old_pid))
        self.assertUserData()

    def test_a_cut_off_download_changes_nothing(self):
        self.program(self.app, "1.0.0")
        path = self.installer("1.0.1")
        with open(path, "r+b") as f:
            f.truncate(os.path.getsize(path) - 200)
        code, out = self.run_bash(path)
        self.assertNoSuccess(code, out)
        self.assertIn("not downloaded completely", out)
        self.assertIn('"1.0.0"', self.read(self.app, "frameload", "__init__.py"))

    def test_a_full_drive_changes_nothing(self):
        self.program(self.app, "1.0.0", files={"frameload/gone.py": ""})
        path = self.installer("1.0.1")
        files = {name: self.read(self.app, name) for name in PROGRAM}
        self.write("stubs/tar", f"""#!/bin/bash
# The drive fills up while the program is unpacked: half of it is there, one file is cut off.
{shutil.which("tar")} "$@" || exit
[[ "$*" == *" install.sh" ]] && exit
rm -f "${{@: -1}}"/run.sh; : > "${{@: -1}}/frameload/cli.py"; echo "tar: No space left on device" >&2; exit 2
""", 0o755)
        code, out = self.run_bash(path)
        self.assertNoSuccess(code, out)
        self.assertIn("Nothing was changed. Check the free space on the drive", out)
        self.assertEqual({name: self.read(self.app, name) for name in PROGRAM}, files)
        self.assertEqual(sorted(os.listdir(self.app)), ["frameload", *SCRIPTS])

        os.remove(os.path.join(self.tmp, "stubs", "tar"))
        code, out = self.run_bash(path)  # room again: the new program, without files of the old one
        self.assertEqual(code, 0, out)
        self.assertIn('"1.0.1"', self.read(self.app, "frameload", "__init__.py"))
        self.assertFalse(os.path.exists(os.path.join(self.app, "frameload", "gone.py")))


class TestKill(ScriptCase):
    """run.sh --kill and the start of a server stop FrameLoad's own server only."""

    def setUp(self):
        super().setUp()
        self.program(self.app, "1.0.1")
        self.write("home/no-systemd", "")
        self.pid_file = os.path.join(self.data, "frameload.pid")
        # Another program that got the number in the old pid file, with FrameLoad's name among its arguments.
        self.other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "frameload.cli serve"])
        self.addCleanup(self.other.wait)
        self.addCleanup(self.other.kill)

    def test_another_program_with_the_old_number_is_left_alone(self):
        self.write(self.pid_file, f"{self.other.pid}\n")
        code, out = self.run_sh("--kill")
        self.assertEqual((code, out), (0, "FrameLoad server stopped.\n"))
        self.assertIsNone(self.other.poll())
        self.assertFalse(os.path.exists(self.pid_file))
        self.write(self.pid_file, f"{self.other.pid}\n")
        code, out = self.run_sh("--daemon")
        self.assertEqual(code, 0, out)
        self.assertIsNone(self.other.poll())
        self.assertEqual(self.read(self.pid_file).strip(), str(self.running()[1]))

    def test_stops_its_own_server_and_waits_for_it(self):
        self.run_sh("--daemon")
        pid = self.running()[1]
        self.assertTrue(pid)
        code, out = self.run_sh("--kill")
        self.assertEqual((code, out), (0, "FrameLoad server stopped.\n"))
        self.assertFalse(alive(pid))
        for text in ("", "not a number\n", "-1\n", "999999999\n"):
            self.write(self.pid_file, text)
            self.assertEqual(self.run_sh("--kill")[0], 0)
            self.assertFalse(os.path.exists(self.pid_file))
        self.assertEqual(self.run_sh("--kill")[0], 0)  # no file at all

    def test_says_when_a_server_it_does_not_know_still_runs(self):
        self.run_sh("--daemon")
        pid = self.running()[1]
        os.remove(self.pid_file)
        code, out = self.run_sh("--kill")
        self.assertEqual(code, 1)
        self.assertIn("still runs at", out)
        os.kill(pid, signal.SIGKILL)


class TestTheRealProgram(ScriptCase):
    def test_a_second_server_ends_before_it_does_anything(self):
        """It says so with an exit status after which the service is not started again (install.sh)."""
        with socket.create_server(("0.0.0.0", self.port)), \
                patch.object(server.threading, "Thread") as thread, patch.object(server.Downloader, "get") as downloader, \
                contextlib.redirect_stdout(io.StringIO()) as out, self.assertRaises(SystemExit) as end:
            server.run_server(port=self.port)
        self.assertEqual(end.exception.code, server.PORT_IN_USE)
        self.assertIn(f"Port {self.port} is in use", out.getvalue())
        thread.assert_not_called()
        downloader.assert_not_called()

    def test_the_real_program_updates(self):
        """FrameLoad itself, its version told by /api/config, and a game that really holds its launch lock."""
        def program(version):
            shutil.rmtree(os.path.join(self.app, "frameload"), ignore_errors=True)
            shutil.copytree(os.path.join(REPO, "frameload"), os.path.join(self.app, "frameload"),
                            ignore=shutil.ignore_patterns("__pycache__", "assets", "fonts"))
            self.write(os.path.join(self.app, "frameload", "__init__.py"), f'__version__ = "{version}"\n')
            self.write(os.path.join(self.app, "frameload", "cli_test.py"),
                       "import runpy\nrunpy.run_module('frameload.cli', run_name='__main__')\n")
            for name in SCRIPTS:
                self.write(os.path.join(self.app, name), self.script(name), 0o755)

        program("1.0.1")
        code, out = self.installed()
        self.assertEqual((code, self.running()[0]), (0, "1.0.1"), out)
        program("1.0.2")
        game = "home/Applications/quest-frame/com.neon.drift/"
        self.write(game + "deployment.json", '{"package": "com.neon.drift", "title": "Neon Drift", "kind": "quest"}')
        with open(self.write(game + ".launch.lock", ""), "w", encoding="utf-8") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            code, out = self.installed()
        self.assertEqual((code, self.running()[0]), (0, "1.0.1"), out)
        self.assertIn("The old FrameLoad (1.0.1) keeps running until FrameLoad is restarted. Neon Drift is running", out)
        code, out = self.installed()
        self.assertEqual((code, self.running()[0]), (0, "1.0.2"), out)
        self.assertNotIn("version", json.loads(self.read(self.data, "config.json")))

    def test_the_real_release_installs_updates_and_uninstalls(self):
        """The files that scripts/build_release.py makes of this checkout, from the first install to the end."""
        source = os.path.join(self.tmp, "source")
        shutil.copytree(os.path.join(REPO, "frameload"), os.path.join(source, "frameload"),
                        ignore=shutil.ignore_patterns("__pycache__"))
        for name in ("README.md", "CHANGELOG.md", "LICENSE", "setup.py"):
            shutil.copy(os.path.join(REPO, name), source)
        for name in SCRIPTS:
            self.write(os.path.join(source, name), self.script(name), 0o755)
        self.write(os.path.join(source, "frameload", "cli_test.py"),
                   "import runpy\nrunpy.run_module('frameload.cli', run_name='__main__')\n")
        build = load_build_release()

        def publish(version):
            self.write(os.path.join(source, "frameload", "__init__.py"), f'__version__ = "{version}"\n')
            with patch.multiple(build, ROOT_DIR=source, DIST_DIR=self.www, VERSION=version), \
                    contextlib.redirect_stdout(io.StringIO()):
                archive = build.create_standalone_tarball()
                installer = build.create_self_extracting_installer(archive)
                build.generate_checksums([archive, installer])
            return installer

        code, out = self.run_bash(publish("1.0.1"))
        self.assertEqual((code, self.running()[0]), (0, "1.0.1"), out)
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/static/css/skins/a.css", timeout=5) as resp:
            self.assertEqual(resp.status, 200)
        publish("1.0.2")
        code, out = self.one_liner()
        self.assertEqual((code, self.running()[0]), (0, "1.0.2"), out)
        self.assertIn("(before: 1.0.1)", out)
        for path in ("/static/i18n/de.js", "/static/js/i18n.js"):  # the languages came along
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}", timeout=5) as resp:
                self.assertEqual(resp.status, 200, path)
        self.assertEqual(self.read("home/service.pid").strip(), str(self.running()[1]))
        self.assertEqual(json.loads(self.read(self.data, "config.json"))["mine"], 1)

        self.write(os.path.join(self.data, "backups", "com.neon.drift_save_1.tar.gz"), "saves")
        code, out = self.run_bash(os.path.join(self.app, "uninstall.sh"), "--yes")
        self.assertEqual(code, 0, out)
        self.assertIn("FrameLoad was uninstalled", out)
        self.assertIsNone(self.running()[0])
        self.assertFalse(os.path.exists(self.app))
        self.assertEqual(os.listdir(self.data), ["backups"])
        left = [os.path.join(folder, name) for folder in (".config", ".local") for _, _, names in
                os.walk(os.path.join(self.home, folder)) for name in names if "frameload" in name]
        self.assertEqual(left, [])


if __name__ == "__main__":
    unittest.main()
