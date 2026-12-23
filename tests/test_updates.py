"""Unit tests for FrameLoad Updates Manager."""
from __future__ import annotations
import tests  # noqa: F401 - first: a throwaway home folder and no network

import json
import os
import shlex
import shutil
import stat
import subprocess
import tempfile
import unittest
import urllib.error
from unittest.mock import MagicMock, patch

from frameload.catalog.models import CatalogGame
from frameload.manager import updates
from frameload.manager.updates import UpdateManager, parse_version


def release(tag, has_update=True, checked=True):
    """What check_app_update() says about the latest release."""
    return {"latest_tag": tag, "has_update": has_update, "checked": checked, "current_version": "1.0.0"}


class TestUpdateManager(unittest.TestCase):
    def test_parse_version(self):
        self.assertEqual(parse_version("1.0.0"), (1, 0, 0))
        self.assertEqual(parse_version("v1.2.3"), (1, 2, 3))
        self.assertEqual(parse_version("v2.10.4-beta1"), (2, 10, 4))
        self.assertEqual(parse_version("invalid"), (0, 0, 0))
        self.assertTrue(parse_version("v1.0.1") > parse_version("v1.0.0"))
        self.assertTrue(parse_version("v2.0.0") > parse_version("v1.9.9"))

    def check(self, answer, current="1.6.1"):
        """What a look at GitHub's latest release says; answer is the release, or the error of the request."""
        def urlopen(req, timeout=0):
            if isinstance(answer, Exception):
                raise answer
            resp = MagicMock(status=200)
            resp.__enter__.return_value = resp
            resp.read.return_value = json.dumps(answer).encode()
            return resp
        with patch("urllib.request.urlopen", urlopen), patch.object(updates, "__version__", current), \
                patch("subprocess.run", side_effect=AssertionError("nothing but the release decides")):
            return UpdateManager.check_app_update(force=True)

    def test_only_a_newer_release_is_an_update(self):
        self.addCleanup(updates._check_cache.update, time=0.0, data=None)
        for is_git in (True, False):  # main moves on between two releases: that is no update
            with patch("os.path.exists", return_value=is_git):
                res = self.check({"tag_name": "v1.6.2"})
                self.assertEqual((res["has_update"], res["latest_version"], res["is_git"]), (True, "1.6.2", is_git))
                for current in ("1.6.2", "1.7.0"):
                    self.assertFalse(self.check({"tag_name": "v1.6.2"}, current)["has_update"], current)
                res = self.check(OSError("no network"))
                self.assertEqual((res["has_update"], res["checked"], res["current_version"]), (False, False, "1.6.1"))

    def updates_for(self, installed, listed):
        """The updates for one installed game when the catalog has these games."""
        games = [CatalogGame(**{"name": "Test Game", "release_name": f"r{i}", "package_name": "com.test.game",
                                "version_code": "1", "last_updated": "2026-10-01", "size_bytes": 1, **game})
                 for i, game in enumerate(listed)]
        mirror = MagicMock(games=games, games_by_pkg={g.package_name: g for g in games})
        mirror.get_game.side_effect = lambda wanted: next((g for g in games if g.id == wanted), None)
        game = {"package": "com.test.game", "title": "Test Game", "installed_time": 1000, **installed}
        with patch("frameload.manager.installed.InstalledManager.list_installed", return_value=[game]), \
                patch.object(updates, "Downloader") as downloader:
            found = [u["new_version"] for u in UpdateManager.check_game_updates(mirror)["games"]]
            UpdateManager.update_all_games(mirror)
        self.assertEqual(len(found), downloader.get.return_value.add_to_queue.call_count)
        return found

    def test_an_older_or_the_same_version_is_no_update(self):
        for listed, found in (("121", ["121"]), ("120", []), ("95", []), ("1000", ["1000"]), ("0121", ["0121"])):
            self.assertEqual(self.updates_for({"version_code": "120"}, [{"version_code": listed}]), found, listed)
        self.assertEqual(self.updates_for({"version_code": "9"}, [{"version_code": "10"}]), ["10"])  # numbers, not texts

    def test_the_date_counts_only_without_two_version_codes(self):
        for installed, listed, found in (("", "7", ["7"]), ("120", "", ["2026-10-01"]), ("1.2", "7", ["7"])):
            self.assertEqual(self.updates_for({"version_code": installed}, [{"version_code": listed}]), found)
        now = 4102444800  # after the catalog's date
        self.assertEqual(self.updates_for({"version_code": "", "installed_time": now}, [{}]), [])
        self.assertEqual(self.updates_for({"version_code": "", "installed_time": 0}, [{}]), [])  # nothing to compare
        self.assertEqual(self.updates_for({"version_code": ""}, [{"last_updated": "soon"}]), [])

    def test_another_app_with_the_same_title_is_no_update(self):
        self.assertEqual(self.updates_for({"version_code": "1"}, [{"package_name": "com.other", "version_code": "9"}]), [])

    def test_a_check_that_did_not_work_is_no_up_to_date(self):
        release = MagicMock(status=200)
        release.__enter__.return_value = release
        release.read.return_value = b'{"tag_name": "v0.0.1"}'
        answers = []

        def ask(request, timeout=0):
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        clock = [1000.0]
        with patch.object(updates.urllib.request, "urlopen", side_effect=ask), patch.object(updates, "ROOT_DIR", tempfile.gettempdir()), \
                patch.object(updates.time, "time", side_effect=lambda: clock[0]), \
                patch.dict(updates._check_cache, {"time": 0.0, "data": None}):
            answers[:] = [urllib.error.URLError("no route to host")]
            res = UpdateManager.check_app_update()
            self.assertIn("no route to host", res["error"])
            self.assertEqual((res["checked"], res["has_update"], res["is_git"]), (False, False, False))
            self.assertEqual(res["latest_version"], res["current_version"])
            clock[0] += 60  # not asked again right away
            self.assertFalse(UpdateManager.check_app_update()["checked"])
            clock[0] += 300
            answers[:] = [release]
            res = UpdateManager.check_app_update()
            self.assertEqual((res["checked"], res["error"], res["latest_version"]), (True, "", "0.0.1"))
            clock[0] += 5 * 3600  # an answer is good for six hours
            self.assertTrue(UpdateManager.check_app_update()["checked"])
            answers[:] = [urllib.error.HTTPError("https://api.example", 403, "rate limit", {}, None)]
            self.assertIn("HTTP 403", UpdateManager.check_app_update(force=True)["error"])
            answers[:] = [urllib.error.HTTPError("https://api.example", 404, "no release", {}, None)]
            self.assertEqual(UpdateManager.check_app_update(force=True)["error"], "")

    @patch("frameload.manager.installed.InstalledManager.list_installed")
    def test_check_game_updates_mock(self, mock_list):
        mock_list.return_value = [
            {
                "package": "com.test.game",
                "title": "Test Game",
                "installed_time": 1000,
                "settings": {"version_code": "1"}
            }
        ]

        mock_mirror = MagicMock()
        mock_cat_game = MagicMock()
        mock_cat_game.id = "test-id"
        mock_cat_game.package_name = "com.test.game"
        mock_cat_game.name = "Test Game"
        mock_cat_game.version_code = "2"  # newer version
        mock_cat_game.release_name = "Test.Game.v2"
        mock_cat_game.size_formatted = "1.2 GB"
        mock_cat_game.last_updated = "2026-10-01"

        mock_mirror.games_by_pkg = {"com.test.game": mock_cat_game}
        mock_mirror.games = [mock_cat_game]

        res = UpdateManager.check_game_updates(mock_mirror)
        self.assertEqual(res["updates_count"], 1)
        self.assertEqual(res["games"][0]["package"], "com.test.game")
        self.assertEqual(res["games"][0]["new_version_code"], "2")

    @patch("subprocess.Popen")
    @patch("subprocess.run")
    @patch("os.path.exists")
    def test_perform_app_update_git(self, mock_exists, mock_run, mock_popen):
        mock_exists.return_value = True  # is_git
        mock_proc = MagicMock()
        mock_proc.returncode = 0
        mock_proc.stdout = "Already up to date."
        mock_proc.stderr = ""
        mock_run.return_value = mock_proc

        with patch.object(UpdateManager, "_check_app_update_now", return_value=release("v9.9.9")):
            res = UpdateManager.perform_app_update()
        self.assertTrue(res["success"])
        self.assertIn("FrameLoad updated successfully", res["message"])
        # Verify install.sh was called with --no-restart
        install_calls = [c for c in mock_run.call_args_list if any("--no-restart" in str(arg) for arg in c[0])]
        self.assertTrue(len(install_calls) >= 1)


def _remove_readonly(func, path, _exc):
    os.chmod(path, stat.S_IWRITE)  # git's object files are read-only, which stops rmtree on Windows
    func(path)


@unittest.skipUnless(shutil.which("git"), "needs git")
class TestGitInstallUpdate(unittest.TestCase):
    """A git install that cannot fast-forward reports why and changes nothing: no stash, no restart."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fl-git-update-")
        self.addCleanup(shutil.rmtree, self.tmp, onerror=_remove_readonly)
        self.env = dict(os.environ, GIT_AUTHOR_NAME="Test", GIT_AUTHOR_EMAIL="test@example.org",
                        GIT_COMMITTER_NAME="Test", GIT_COMMITTER_EMAIL="test@example.org")
        origin, upstream, self.app = (os.path.join(self.tmp, n) for n in ("origin.git", "upstream", "app"))
        self.git(self.tmp, "init", "-q", "--bare", origin)
        os.makedirs(upstream)
        self.git(upstream, "init", "-q")
        self.git(upstream, "checkout", "-q", "-b", "main")
        self.write(upstream, "run.sh", "echo v1\n")
        self.write(upstream, "install.sh", "echo install\n")
        self.git(upstream, "add", ".")
        self.git(upstream, "commit", "-q", "-m", "v1")
        self.git(upstream, "push", "-q", origin, "main")
        self.git(self.tmp, "clone", "-q", "-b", "main", origin, self.app)
        self.origin, self.upstream = origin, upstream
        self.commit("v2")  # the release the headset has not pulled yet
        self.git(upstream, "tag", "-a", "v9.9.9", "-m", "v9.9.9")
        self.git(upstream, "push", "-q", origin, "v9.9.9")
        self.commit("not released yet")
        self.old_head = self.git(self.app, "rev-parse", "HEAD")
        self.latest = release("v9.9.9")

        # git really runs; install.sh and the service restart are only recorded.
        real_run, real_popen = subprocess.run, subprocess.Popen
        self.calls = []

        def run(args, **kwargs):
            if args[0] == "git":
                return real_run(args, **kwargs)
            self.calls.append(list(args))
            return subprocess.CompletedProcess(args, 0, "", "")

        def popen(args, *more, **kwargs):  # subprocess.run starts git through Popen too
            if args[0] == "git":
                return real_popen(args, *more, **kwargs)
            self.calls.append(list(args))
            return MagicMock()
        for p in (patch.object(UpdateManager, "_check_app_update_now", lambda: self.latest),
                  patch.object(updates, "ROOT_DIR", self.app),
                  patch.object(updates.subprocess, "run", side_effect=run),
                  patch.object(updates.subprocess, "Popen", side_effect=popen)):
            p.start()
            self.addCleanup(p.stop)

    def git(self, cwd, *args):
        return subprocess.run(["git", *args], cwd=cwd, env=self.env, check=True, capture_output=True,
                               text=True).stdout.strip()

    def commit(self, what):
        """One more commit on main, in the origin too."""
        self.write(self.upstream, "run.sh", f"echo {what}\n")
        self.git(self.upstream, "commit", "-q", "-am", what)
        self.git(self.upstream, "push", "-q", self.origin, "main")

    def write(self, folder, name, text):
        with open(os.path.join(folder, name), "w", encoding="utf-8", newline="\n") as f:
            f.write(text)

    def read_run_sh(self):
        with open(os.path.join(self.app, "run.sh"), encoding="utf-8") as f:
            return f.read().strip()

    def ran(self):
        """(install.sh ran, the service restart was started)"""
        return (any(c[0] == "bash" and "--no-restart" in c for c in self.calls),
                any(c[:2] == ["bash", "-c"] for c in self.calls))

    def test_the_restart_works_in_any_folder(self):
        with patch.object(updates, "ROOT_DIR", os.path.join(self.tmp, "Bob's $HOME games")):
            os.rename(self.app, updates.ROOT_DIR)
            self.assertTrue(UpdateManager.perform_app_update()["success"])
            command = next(c[2] for c in self.calls if c[:2] == ["bash", "-c"])
            self.assertEqual(shlex.split(command).count(os.path.join(updates.ROOT_DIR, "run.sh")), 2, command)

    def test_a_second_working_tree_is_not_overwritten_with_a_release(self):
        """git worktree keeps .git as a file: an update from a release would replace what is being worked on there."""
        tree = os.path.join(self.tmp, "tree")
        self.git(self.app, "worktree", "add", "-q", "--detach", tree)
        self.write(tree, "run.sh", "echo my own work\n")
        with patch.object(updates, "ROOT_DIR", tree), patch.object(updates, "_install_release") as release_installed:
            res = UpdateManager.perform_app_update()
        release_installed.assert_not_called()
        self.assertIn("Local changes", res["error"])
        with open(os.path.join(tree, "run.sh"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "echo my own work\n")

    def test_local_changes_block_the_update_and_are_named(self):
        self.write(self.app, "run.sh", "echo my own fix\n")
        res = UpdateManager.perform_app_update()
        self.assertFalse(res["success"])
        self.assertIn("Local changes", res["error"])
        self.assertIn("run.sh", res["error"])
        self.assertEqual(res["local_changes"], ["run.sh"])
        self.assertEqual(self.read_run_sh(), "echo my own fix")  # kept where it was, not stashed
        self.assertEqual(self.git(self.app, "stash", "list"), "")
        self.assertEqual(self.git(self.app, "rev-parse", "HEAD"), self.old_head)
        self.assertEqual(self.ran(), (False, False))

        self.git(self.app, "checkout", "--", "run.sh")
        res = UpdateManager.perform_app_update()
        self.assertTrue(res["success"], res)
        self.assertEqual(self.read_run_sh(), "echo v2")  # the release, not what main holds by now
        self.assertEqual(self.ran(), (True, True))

    def test_a_pull_that_was_cut_off_says_how_to_go_on(self):
        self.write(self.app, "run.sh", "echo v")  # git was writing the file
        self.write(os.path.join(self.app, ".git"), "index.lock", "")
        res = UpdateManager.perform_app_update()
        self.assertFalse(res["success"])
        self.assertIn("run.sh", res["error"])
        self.assertIn("delete that folder and run FrameLoad's install command", res["error"])

    def test_nothing_is_pulled_onto_a_drive_that_is_almost_full(self):
        """git would stop half-way, with some new files, some old ones and some cut off."""
        with patch.object(updates.shutil, "disk_usage", return_value=MagicMock(free=3_000_000)):
            res = UpdateManager.perform_app_update()
        self.assertFalse(res["success"])
        self.assertIn("almost full. Nothing was changed.", res["error"])
        self.assertEqual((self.git(self.app, "rev-parse", "HEAD"), self.ran()), (self.old_head, (False, False)))

    def test_a_shallow_clone_gets_the_release_too(self):
        """install.sh clones with --depth 1."""
        self.git(self.upstream, "push", "-q", "-f", self.origin, f"{self.old_head}:refs/heads/main")
        shutil.rmtree(self.app, onerror=_remove_readonly)
        self.git(self.tmp, "clone", "-q", "--depth", "1", "-b", "main", "file://" + self.origin, self.app)
        self.git(self.upstream, "push", "-q", self.origin, "main")
        res = UpdateManager.perform_app_update()
        self.assertTrue(res["success"], res)
        self.assertEqual(self.read_run_sh(), "echo v2")
        self.assertEqual(self.git(self.app, "rev-parse", "HEAD"), self.git(self.upstream, "rev-parse", "v9.9.9^{commit}"))

        # Then the player goes on to main, and the next release still arrives.
        self.git(self.app, "pull", "-q", "--ff-only", "origin", "main")
        self.commit("v3")
        self.git(self.upstream, "tag", "v9.9.10")
        self.git(self.upstream, "push", "-q", self.origin, "v9.9.10")
        self.latest = release("v9.9.10")
        self.assertTrue(UpdateManager.perform_app_update()["success"])
        self.assertEqual(self.read_run_sh(), "echo v3")

    def test_a_checkout_that_is_ahead_stays(self):
        self.git(self.app, "pull", "-q", "--ff-only", "origin", "main")
        self.latest = release("v9.9.9", has_update=False)
        res = UpdateManager.perform_app_update()
        self.assertTrue(res["success"], res)
        self.assertEqual(self.read_run_sh(), "echo not released yet")

    def test_without_an_answer_from_github_nothing_is_an_update(self):
        self.latest = release("v1.0.0", has_update=False, checked=False)
        res = UpdateManager.perform_app_update()
        self.assertFalse(res["success"])
        self.assertIn("Check the network", res["error"])
        self.assertEqual(self.ran(), (False, False))

    def test_any_other_git_failure_is_reported_with_git_output(self):
        self.write(self.app, "notes.txt", "not in the way\n")  # an unrelated local file is not blamed
        self.git(self.app, "remote", "set-url", "origin", os.path.join(self.tmp, "missing.git"))
        res = UpdateManager.perform_app_update()
        self.assertFalse(res["success"])
        self.assertTrue(res["error"].startswith("git pull failed:"), res["error"])
        self.assertIn("missing.git", res["error"])
        self.assertEqual(self.git(self.app, "rev-parse", "HEAD"), self.old_head)
        self.assertEqual(self.ran(), (False, False))


if __name__ == "__main__":
    unittest.main()

