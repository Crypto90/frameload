"""The files of a release and how they are published: scripts/, setup.py and native/framebridge/build.sh. `gh`, `curl`
and FramePort are stand-ins."""
from __future__ import annotations
import tests  # noqa: F401 - first: a throwaway home folder and no network

import contextlib
import fnmatch
import hashlib
import io
import json
import os
import re
import runpy
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import types
import unittest
from unittest.mock import patch

from frameload import __version__
from scripts import build_release, sync_release_notes

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NATIVE = os.path.join(REPO, "native", "framebridge")


def read(*parts):
    with open(os.path.join(REPO, *parts), encoding="utf-8") as f:
        return f.read()


def write(path, text, mode=0o644):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(text if isinstance(text, bytes) else text.encode())
    os.chmod(path, mode)


class Folder(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fl-release-")
        self.addCleanup(shutil.rmtree, self.tmp, True)


class TestVersions(unittest.TestCase):
    def test_every_place_has_the_same_version(self):
        newest = re.search(r"^## \[v(\d+\.\d+\.\d+)\]", read("CHANGELOG.md"), re.M)[1]
        self.assertEqual(newest, __version__, "CHANGELOG.md's newest version and frameload/__init__.py")
        self.assertEqual(self.setup()["version"], __version__)

    def test_a_tag_that_is_not_this_version_is_refused(self):
        self.assertEqual(build_release.wrong_for_tag(f"v{__version__}"), [])
        for tag in (__version__, "v0.0.1", f"v{__version__}-rc1"):
            self.assertIn(f"The tag is {tag}", build_release.wrong_for_tag(tag)[0])
        with patch.object(build_release, "VERSION", "99.0.0"):
            self.assertIn("CHANGELOG.md has no section '## [v99.0.0]'", build_release.wrong_for_tag("v99.0.0")[0])

    def setup(self):
        """What setup.py tells setuptools, which need not be installed."""
        given = {}
        stand_in = types.SimpleNamespace(setup=lambda **kwargs: given.update(kwargs), find_packages=lambda **kwargs: kwargs)
        with patch.dict(sys.modules, setuptools=stand_in):
            runpy.run_path(os.path.join(REPO, "setup.py"))
        return given

    def test_setup_py_brings_every_file_of_the_dashboard(self):
        given = self.setup()
        self.assertEqual(given["packages"], {"include": ["frameload", "frameload.*"]})  # not the tests
        patterns = given["package_data"]["frameload"]
        for name in build_release.released_files():
            if name.startswith("frameload/") and not name.endswith(".py"):
                folder, file = os.path.split(name[len("frameload/"):])
                self.assertTrue(any(os.path.dirname(p) == folder and fnmatch.fnmatch(file, os.path.basename(p)) for p in patterns), name)


class TestArchive(Folder):
    def build(self, folder, **more):
        dist = os.path.join(self.tmp, folder)
        os.makedirs(dist)
        with patch.multiple(build_release, DIST_DIR=dist, **more), contextlib.redirect_stdout(io.StringIO()):
            archive = build_release.create_standalone_tarball()
            build_release.generate_checksums([archive, build_release.create_self_extracting_installer(archive)])
        return {name: build_release.sha256_file(os.path.join(dist, name)) for name in os.listdir(dist)}

    def source(self):
        """A FrameLoad without git, as a source archive has it."""
        root = os.path.join(self.tmp, "source")
        for name, text in {"frameload/__init__.py": "", "frameload/web/static/js/app.js": "", "run.sh": "#!/bin/bash\n",
                           "README.md": "![Banner](docs/images/banner.jpg)", "docs/images/banner.jpg": "picture",
                           "frameload/__pycache__/cli.cpython-313.pyc": "x", "notes.txt": "mine"}.items():
            write(os.path.join(root, name), text)
        return root

    def test_the_same_source_gives_the_same_files(self):
        """Whenever, wherever and by whomever it is built."""
        root = self.source()
        with patch.dict(os.environ, SOURCE_DATE_EPOCH="1800000000"):
            first = self.build("first", ROOT_DIR=root)
            for folder, _, names in os.walk(root):
                for name in names:
                    os.utime(os.path.join(folder, name), (1, 1))
                    os.chmod(os.path.join(folder, name), 0o600)
            with patch.object(time, "time", return_value=1):
                self.assertEqual(self.build("second", ROOT_DIR=root), first)
        self.assertEqual(len(first), 3)

    def test_what_is_in_it(self):
        root = self.source()
        self.build("dist", ROOT_DIR=root)
        with tarfile.open(os.path.join(self.tmp, "dist", f"frameload-v{__version__}-standalone.tar.gz")) as tar:
            self.assertEqual(tar.getnames(), ["README.md", "frameload/__init__.py", "frameload/web/static/js/app.js", "run.sh"])
            self.assertEqual({m.name: m.mode for m in tar}["run.sh"], 0o755)
            self.assertAlmostEqual(tar.getmember("run.sh").mtime, time.time(), delta=60)  # see release_time()
            readme = tar.extractfile("README.md").read().decode()
        self.assertEqual(readme, f"![Banner](https://raw.githubusercontent.com/Crypto90/frameload/v{__version__}/docs/images/banner.jpg)")

    def test_this_checkout(self):
        files = build_release.released_files()
        for name in ("frameload/cli.py", "frameload/web/static/css/skins/f.css", "frameload/web/static/fonts/OFL.txt",
                     "install.sh", "uninstall.sh", "LICENSE"):
            self.assertIn(name, files)
        self.assertFalse([name for name in files if name.startswith(("docs/", "tests/", "website/")) or name.endswith(".pyc")])

    def test_the_readme_has_all_its_pictures_and_no_other_is_kept(self):
        linked = set(re.findall(r"\((docs/images/[^)]+)\)", read("README.md")))
        self.assertNotIn("docs/images", re.sub(r"\(docs/images/[^)]+\)", "", read("README.md")))  # the archive's are rewritten
        there = {os.path.relpath(os.path.join(folder, name), REPO).replace(os.sep, "/")
                 for folder, _, names in os.walk(os.path.join(REPO, "docs", "images")) for name in names}
        self.assertEqual(linked - there, set())
        artwork = {f"docs/images/steam/{name}.png" for name in ("capsule_device", "hero_device", "icon_device", "logo")}  # AGENTS.md
        self.assertEqual(there - linked - artwork, set())


GH = r'''#!/bin/bash
# gh release view|create|download|edit|upload <tag> ...: one release, whose files lie in $GH_STATE/files.
echo "$*" >> "$GH_STATE/log"
command="$2"; shift 3
case "$command" in
    view) [[ -f "$GH_STATE/draft" ]] || { echo "release not found" >&2; exit 1; }
          cat "$GH_STATE/draft"; ls "$GH_STATE/files" ;;
    create) echo false > "$GH_STATE/draft"; for f; do [[ "$f" == --* ]] && break; cp "$f" "$GH_STATE/files/"; done ;;
    download) cp "$GH_STATE/files/$2" "$4/" ;;
    upload) [[ ! -e "$GH_STATE/files/$1" ]] || { echo "asset under the same name already exists" >&2; exit 1; }
            cp "$1" "$GH_STATE/files/" ;;
    edit) case "$*" in *--draft=false*) echo false > "$GH_STATE/draft" ;; esac ;;
esac
'''


@unittest.skipIf(os.name == "nt" or not shutil.which("bash"), "needs bash")
class TestPublish(Folder):
    NAMES = ("frameload-v1.0.1-standalone.tar.gz", "frameload-installer.sh", "SHA256SUMS")

    def setUp(self):
        super().setUp()
        self.script = os.path.join(self.tmp, "scripts", "publish_release.sh")
        write(self.script, read("scripts", "publish_release.sh"))
        write(os.path.join(self.tmp, "bin", "gh"), GH, 0o755)
        self.state = os.path.join(self.tmp, "state")
        os.makedirs(os.path.join(self.state, "files"))
        for name in (*self.NAMES, "RELEASE_NOTES.md"):
            write(os.path.join(self.tmp, "dist", name), f"new {name}")

    def published(self, *names, draft=False, text="new"):
        write(os.path.join(self.state, "draft"), f"{str(draft).lower()}\n")
        for name in names:
            write(os.path.join(self.state, "files", name), f"{text} {name}")

    def publish(self):
        env = {**os.environ, "PATH": os.path.join(self.tmp, "bin") + os.pathsep + os.environ["PATH"], "GH_STATE": self.state}
        run = subprocess.run(["bash", self.script, "v1.0.1"], env=env, capture_output=True, text=True, timeout=60)
        with open(os.path.join(self.state, "log"), encoding="utf-8") as f:
            self.log = f.read()
        return run.returncode, run.stdout + run.stderr

    def assertComplete(self):
        for name in self.NAMES:
            with open(os.path.join(self.state, "files", name), encoding="utf-8") as f:
                self.assertEqual(f.read(), f"new {name}")
        with open(os.path.join(self.state, "draft"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "false\n")

    def test_a_pushed_tag_gets_its_release(self):
        code, out = self.publish()
        self.assertEqual(code, 0, out)
        self.assertComplete()
        self.assertIn("release create v1.0.1", self.log)
        self.assertIn("--notes-file RELEASE_NOTES.md", self.log)

    def test_a_release_published_on_the_web_page_gets_files_and_notes(self):
        self.published()
        code, out = self.publish()
        self.assertEqual(code, 0, out)
        self.assertComplete()
        self.assertNotIn("release create", self.log)
        self.assertIn("release edit v1.0.1 --title FrameLoad v1.0.1 --notes-file RELEASE_NOTES.md", self.log)
        self.assertLess(self.log.index("upload v1.0.1 frameload-v"), self.log.index("upload v1.0.1 SHA256SUMS"))

    def test_an_interrupted_one_is_finished(self):
        self.published(self.NAMES[0], draft=True)
        code, out = self.publish()
        self.assertEqual(code, 0, out)
        self.assertComplete()

    def test_published_files_are_never_replaced(self):
        self.published(*self.NAMES)
        code, out = self.publish()
        self.assertEqual(code, 0, out)
        self.assertIn("Nothing to do", out)
        self.published(*self.NAMES[1:], text="old")
        code, out = self.publish()
        self.assertEqual(code, 1, out)
        self.assertIn("v1.0.1 is published already, with another frameload-installer.sh", out)
        self.assertNotRegex(self.log, "edit|upload|create")

    def test_nothing_is_published_without_the_files(self):
        os.remove(os.path.join(self.tmp, "dist", self.NAMES[0]))
        write(os.path.join(self.state, "log"), "")
        code, out = self.publish()
        self.assertEqual((code, self.log), (1, ""), out)


class TestSyncReleaseNotes(unittest.TestCase):
    def test_only_frameload_versions_are_touched(self):
        releases = [{"tag_name": tag, "id": n, "body": "its own text"} for n, tag in
                    enumerate((f"v{__version__}", "framebridge-1.4.0-p2", "v0.0.1", "v1.6.0-rc1"))]
        sent = []

        def request(url, method="GET", token="", data=None):
            if method == "GET":
                return releases
            sent.append((url, json.loads(data)))

        with patch.object(sync_release_notes, "github_request", side_effect=request), \
                patch.object(sync_release_notes, "get_github_token", return_value="t"), contextlib.redirect_stdout(io.StringIO()):
            sync_release_notes.sync_all_releases()
        self.assertEqual([url.rsplit("/", 1)[1] for url, _ in sent], ["0"])
        self.assertEqual(sent[0][1]["name"], f"FrameLoad v{__version__}")
        self.assertIn(build_release.extract_changelog_section(__version__), sent[0][1]["body"])


@unittest.skipIf(os.name == "nt" or not shutil.which("bash") or not shutil.which("patch"), "needs bash and patch")
class TestFrameBridgeBuild(Folder):
    """build.sh with a small FramePort: one adapter source, whose build is a copy of it."""

    ABIS = ("arm64-v8a", "armeabi-v7a")

    def setUp(self):
        super().setUp()
        self.native = os.path.join(self.tmp, "framebridge")
        shutil.copytree(NATIVE, self.native)
        os.remove(os.path.join(self.native, "wait_balance.patch"))
        write(os.path.join(self.native, "one.patch"), "--- a/native/adapter.c\n+++ b/native/adapter.c\n@@ -1 +1 @@\n-as released\n+fixed\n")
        write(os.path.join(self.native, "PATCHES"), "# comment\n\none.patch 1.4.0\n")
        shipped = {f"artifacts/{abi}/libopenxr_loader_generic.so": f"shipped {abi}" for abi in self.ABIS}
        files = {**shipped, "native/adapter.c": "as released\n", "LICENSE": "GPL-3.0", "THIRD_PARTY_NOTICES.md": "notices",
                 "artifacts/SHA256SUMS": "".join(f"{hashlib.sha256(text.encode()).hexdigest()}  .{name[len('artifacts'):]}\n"
                                                 for name, text in shipped.items()),
                 "native/build.py": "import shutil\nfor abi in ('arm64-v8a', 'armeabi-v7a'):\n"
                                    "    shutil.copy('native/adapter.c', f'artifacts/{abi}/libopenxr_loader_generic.so')\n"}
        with tarfile.open(os.path.join(self.tmp, "fp.tgz"), "w:gz") as tar:
            for name, text in files.items():
                info = tarfile.TarInfo(f"frameport-1.4.0/{name}")
                info.size = len(text.encode())
                tar.addfile(info, io.BytesIO(text.encode()))
        write(os.path.join(self.tmp, "bin", "curl"), f'#!/bin/bash\necho "$2" >> "{self.tmp}/curl.log"\n'
                                                     f'cp "{self.tmp}/fp.tgz" "${{@: -1}}"\n', 0o755)

    def build(self, *args):
        env = {**os.environ, "PATH": os.path.join(self.tmp, "bin") + os.pathsep + os.environ["PATH"]}
        run = subprocess.run(["bash", os.path.join(self.native, "build.sh"), *args], env=env, capture_output=True, text=True, timeout=60)
        return run.returncode, run.stdout, run.stderr

    def test_a_version_that_a_patch_is_for(self):
        out = os.path.join(self.tmp, "out")
        code, _, errors = self.build(out, "1.4.0")
        self.assertEqual(code, 0, errors)
        self.assertEqual(sorted(os.listdir(out)), ["LICENSE", "ORIGINAL_SHA256SUMS", "SHA256SUMS", "THIRD_PARTY_NOTICES.md",
                                                   *(f"libopenxr_loader_generic-{abi}.so" for abi in self.ABIS)])
        with open(os.path.join(out, "libopenxr_loader_generic-arm64-v8a.so"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "fixed\n")
        with open(os.path.join(out, "ORIGINAL_SHA256SUMS"), encoding="utf-8") as f:
            self.assertIn(hashlib.sha256(b"shipped arm64-v8a").hexdigest(), f.read())

    def test_a_version_with_its_own_fix_is_not_built(self):
        code, _, errors = self.build(os.path.join(self.tmp, "out"), "1.4.1")
        self.assertEqual(code, 1)
        self.assertIn("No patches apply to this version", errors)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "curl.log")), "nothing is downloaded for it")

    def test_which_patches_are_for_which_version(self):
        write(os.path.join(self.native, "PATCHES"), "one.patch 1.4.0\ntwo.patch 1.10.2\nthree.patch -\n")
        for version, patches in (("1.3.9", "one two three"), ("1.4.0", "one two three"), ("1.4.1", "two three"),
                                 ("1.10.2", "two three"), ("1.11.0", "three"), ("2.0", "three")):
            self.assertEqual(self.build("--patches", version)[:2], (0, "".join(f"{p}.patch\n" for p in patches.split())), version)

    def test_every_patch_here_is_named_in_patches(self):
        named = [line.split()[0] for line in read("native", "framebridge", "PATCHES").splitlines() if line and line[0] != "#"]
        self.assertEqual(sorted(named), sorted(name for name in os.listdir(NATIVE) if name.endswith(".patch")))
        run = subprocess.run(["bash", os.path.join(NATIVE, "build.sh"), "--patches", "1.4.2"], capture_output=True, text=True, timeout=60)
        self.assertEqual((run.returncode, run.stdout), (0, ""))  # FramePort 1.4.1 and later have the fix


if __name__ == "__main__":
    unittest.main()
