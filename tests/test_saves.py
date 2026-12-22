"""What keeps a player's saves: moving, backing up, restoring and uninstalling games, and cards that come back
under another path. `podman` is a stand-in script here that runs the commands it is given."""
from __future__ import annotations

import http.client
import io
import json
import os
import shutil
import stat
import sys
import tarfile
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from axml_builder import manifest, write_apk  # noqa: E402

from frameload import cli, config  # noqa: E402
from frameload.manager import backup, installed, sessions, storage  # noqa: E402
from frameload.manager.backup import DamagedBackup, SaveBackupManager  # noqa: E402
from frameload.manager.installed import InstalledManager  # noqa: E402
from frameload.manager.storage import StorageManager  # noqa: E402
from frameload.manager.uninstaller import Uninstaller  # noqa: E402
from frameload.system import fsutil, shortcuts, steam_session  # noqa: E402
from frameload.system.steam_vdf import vdf_decode, vdf_encode  # noqa: E402

PKG = "com.studio.game"

# `podman unshare cmd...` runs cmd. FAKE_TAR: cut = the drive is full half-way, one = a file cannot be read.
FAKE_PODMAN = r"""#!/usr/bin/env bash
[[ "$1" == unshare ]] || exit 0
shift
"$@"; code=$?
if [[ "$1" == tar && "$2" == -czf ]]; then
    case "${FAKE_TAR:-}" in
        cut) size=$(stat -c %s "$3"); truncate -s $((size / 2)) "$3"
             echo "tar: $3: Wrote only 4096 of 10240 bytes" >&2; echo "tar: Error is not recoverable: exiting now" >&2; exit 2;;
        one) echo "tar: internal/x/save.lock: Cannot open: Permission denied" >&2
             echo "tar: Exiting with failure status due to previous errors" >&2; exit 2;;
    esac
fi
exit $code
"""


def write(path, data="x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(data)
    return path


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


class SavesCase(unittest.TestCase):
    """A headset in a temp folder: internal storage, a card called SD, one Steam user."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="fl-saves-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.internal = os.path.join(self.tmp, "home", "Applications", "quest-frame")
        os.makedirs(self.internal)
        self.media = os.path.join(self.tmp, "media")
        os.makedirs(os.path.join(self.media, "SD", "quest-frame"))
        self.backups = os.path.join(self.tmp, "backups")
        self.steam = os.path.join(self.tmp, "steam")
        self.vdf = os.path.join(self.steam, "userdata", "123", "config", "shortcuts.vdf")
        os.makedirs(os.path.dirname(self.vdf))

        fake = write(os.path.join(self.tmp, "bin", "podman"), FAKE_PODMAN)
        os.chmod(fake, os.stat(fake).st_mode | stat.S_IEXEC)
        for p in (
            patch.dict(os.environ, {"PATH": os.path.dirname(fake) + os.pathsep + os.environ["PATH"], "FAKE_TAR": ""}),
            patch.object(config, "DATA_DIR", os.path.join(self.tmp, "data")),
            patch.object(sessions, "SESSION_DIR", os.path.join(self.tmp, "data", "sessions")),
            patch.object(installed, "ANCHOR_DIR", self.internal),
            patch.object(storage, "ANCHOR_DIR", self.internal),
            patch.object(StorageManager, "get_devices", side_effect=self.devices),
            patch.object(backup, "BACKUP_DIR", self.backups),
            patch.object(backup, "AUTO_INDEX", os.path.join(self.backups, "automatic.json")),
            patch.object(shortcuts, "STEAM_DIR", self.steam),
            patch.object(shortcuts, "get_steam_users", return_value=["123"]),
            patch.object(steam_session, "STATE_FILE", os.path.join(self.tmp, "steam_shortcuts.json")),
            patch.object(storage, "MOVE_HEADROOM", 0),
        ):
            p.start()
            self.addCleanup(p.stop)

    def devices(self):
        out = [{"id": "internal", "name": "Internal Storage", "path": os.path.join(self.tmp, "home"),
                "is_external": False, "total_bytes": 10**12, "free_bytes": 10**11, "used_bytes": 1}]
        for name in sorted(os.listdir(self.media)):
            out.append({"id": f"ext_{name}", "name": f"microSD Card ({name})", "path": os.path.join(self.media, name),
                        "is_external": True, "total_bytes": 10**12, "free_bytes": 10**11, "used_bytes": 1})
        return out

    def card(self, name="SD"):
        return os.path.join(self.media, name, "quest-frame")

    def game(self, library, pkg=PKG, save="level 9", **record):
        folder = os.path.join(library, pkg)
        for name in ("lepton-app", "lepton-shaders", "artwork"):
            os.makedirs(os.path.join(folder, name))
        write(os.path.join(folder, "lepton-app", "game.apk"), "apk " * 5000)
        os.makedirs(os.path.join(folder, "lepton-data", "external", "Android", "data", pkg, "files"))
        if save:
            write(self.save_of(library, pkg), save)
        dep = {"package": pkg, "title": "Game", "appid": 77, "base": folder, "anchor": folder, "device_id": "internal",
               "kind": "quest", "is_vr": True, "framebridge": False, "hand_tracking": "none",
               "installed_by": "frameload", "layout_version": 14, **record}
        write(os.path.join(folder, "deployment.json"), json.dumps({k: v for k, v in dep.items() if v is not None}))
        write(os.path.join(folder, "launch.sh"), f"#!/usr/bin/env bash\napp_dir={folder}\n")
        return folder

    def save_of(self, library, pkg=PKG):
        return os.path.join(library, pkg, "lepton-data", "internal", pkg, "files", "save.dat")

    def shortcut(self, *folders):
        entries = {str(i): {"appid": 77 + i, "appname": "Game", "Exe": f'"{f}/launch.sh"', "StartDir": f,
                            "LaunchOptions": "mine"} for i, f in enumerate(folders)}
        with open(self.vdf, "wb") as f:
            f.write(vdf_encode({"shortcuts": entries}))

    def tiles(self):
        with open(self.vdf, "rb") as f:
            return [(v["Exe"].strip('"'), v["appid"]) for v in vdf_decode(f.read())["shortcuts"].values()]

    def other_drive(self):
        """Makes the temp folders behave like two drives: a plain rename between them fails."""
        real = os.rename

        def rename(src, dst):
            if (src.startswith(self.media)) != (dst.startswith(self.media)):
                raise OSError(18, "Invalid cross-device link")
            return real(src, dst)
        p = patch("frameload.system.fsutil.os.rename", side_effect=rename)
        p.start()
        self.addCleanup(p.stop)

    def names(self, library):
        return sorted(os.listdir(library))


class TestMove(SavesCase):
    def setUp(self):
        super().setUp()
        self.other_drive()

    def test_two_moves_at_once_never_lose_the_game(self):
        for round_ in range(4):
            here, there = (self.internal, self.card()) if round_ % 2 == 0 else (self.card(), self.internal)
            if not round_:
                self.game(self.internal)
            start, results = threading.Barrier(3), []

            def move(target="ext_SD" if round_ % 2 == 0 else "internal"):
                start.wait(10)
                try:
                    results.append(StorageManager.move_game(PKG, target)["moved"])
                except fsutil.GameBusy as e:
                    results.append(str(e))
            threads = [threading.Thread(target=move) for _ in range(3)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(30)
            self.assertEqual(results.count(True), 1, results)
            for other in (r for r in results if r is not True):
                self.assertTrue(other is False or "being moved" in other, results)
            self.assertEqual(read(self.save_of(there)), "level 9")
            self.assertEqual((self.names(here), self.names(there)), ([], [PKG]))

    def test_the_record_is_read_again_once_the_move_has_the_game(self):
        self.game(self.internal)
        with fsutil.game_change(PKG, "moved"):
            out = []
            t = threading.Thread(target=lambda: out.append(self.outcome(StorageManager.move_game, PKG, "ext_SD")))
            t.start()
            t.join(10)
        self.assertIn("This game is being moved right now", out[0])
        self.assertTrue(StorageManager.move_game(PKG, "ext_SD")["moved"])
        self.assertFalse(StorageManager.move_game(PKG, "ext_SD")["moved"])  # it is there already
        res = StorageManager.batch_move([PKG, "not/a/package"], "internal")
        self.assertEqual((res["moved_count"], len(res["errors"])), (1, 1))
        self.assertEqual(read(self.save_of(self.internal)), "level 9")

    @staticmethod
    def outcome(call, *args):
        try:
            return call(*args)
        except Exception as e:
            return str(e)

    def test_a_move_that_fails_deletes_only_its_own_copy(self):
        folder = self.game(self.internal)
        # Without the lock (another FrameLoad version, say) someone else finishes first: that copy stays.
        taken = os.path.join(self.card(), PKG)
        real = fsutil.unshare

        def slow(args, timeout=3600):
            result = real(args, timeout)
            if args[0] == "cp":
                write(os.path.join(taken, "other"), "the other copy")
            return result
        with patch("frameload.system.fsutil.unshare", side_effect=slow), self.assertRaises(OSError):
            fsutil.move_tree(folder, taken)
        self.assertEqual(self.names(self.card()), [PKG])
        self.assertEqual(self.names(taken), ["other"])
        self.assertEqual(read(self.save_of(self.internal)), "level 9")

        shutil.rmtree(taken)
        with patch("frameload.system.fsutil.tree_stats", side_effect=[(3, 30), (2, 20)]), self.assertRaises(OSError):
            fsutil.move_tree(folder, taken)
        self.assertEqual(self.names(self.card()), [])
        self.assertTrue(os.path.isfile(self.save_of(self.internal)))

    def test_a_copy_on_its_way_is_not_in_the_library(self):
        self.game(self.internal)
        seen = []
        real = fsutil.tree_stats

        def look(path):
            seen.append(([g["anchor"] for g in InstalledManager.list_installed()], self.names(self.card())))
            return real(path)
        with patch("frameload.system.fsutil.tree_stats", side_effect=look):
            StorageManager.move_game(PKG, "ext_SD")
        for anchors, names in seen:
            self.assertEqual(anchors, [os.path.join(self.internal, PKG)])
            self.assertTrue(names[0].startswith(f".moving-{PKG}~"), names)

    def test_what_a_crash_left_goes_with_the_next_move_of_that_game(self):
        self.game(self.internal)
        for library, name in ((self.card(), f".moving-{PKG}~0123abcd"), (self.internal, f".moved-{PKG}~0123abcd"),
                              (self.card(), f".moving-{PKG}.two~0123abcd"), (self.card(), f".moving-{PKG}~mine")):
            write(os.path.join(library, name, "lepton-data", "x"))
        StorageManager.move_game(PKG, "ext_SD")
        self.assertEqual(self.names(self.internal), [])
        self.assertEqual(self.names(self.card()), [f".moving-{PKG}.two~0123abcd", f".moving-{PKG}~mine", PKG])

    def test_an_original_that_cannot_be_deleted_is_not_found_as_the_game(self):
        self.game(self.internal)
        with patch("frameload.system.fsutil.remove_tree", return_value=False):
            res = StorageManager.move_game(PKG, "ext_SD")
        self.assertTrue(res["success"])
        self.assertIn("could not be deleted", res["warning"])
        self.assertEqual([g["anchor"] for g in InstalledManager.list_installed()], [os.path.join(self.card(), PKG)])

    def test_the_shortcut_moves_along_and_a_frameport_launcher_stays_its_own(self):
        folder = self.game(self.internal, installed_by="frameport")
        write(os.path.join(folder, "launch.sh"), f"#!/bin/bash\n# FramePort\napp_dir={folder}\n")
        self.shortcut(folder)
        StorageManager.move_game(PKG, "ext_SD")
        new = os.path.join(self.card(), PKG)
        self.assertEqual(self.tiles(), [(f"{new}/launch.sh", 77)])
        self.assertEqual(read(os.path.join(new, "launch.sh")), f"#!/bin/bash\n# FramePort\napp_dir={new}\n")
        dep = json.loads(read(os.path.join(new, "deployment.json")))
        self.assertEqual((dep["anchor"], dep["base"], dep["device_id"]), (new, new, "ext_SD"))
        self.assertFalse({"moved_from", "device_name", "is_external"} & set(dep))

    def test_a_game_whose_files_are_elsewhere_is_not_torn_apart(self):
        files = os.path.join(self.media, "SD", "FramePort", PKG)
        write(os.path.join(files, "lepton-data", "internal", PKG, "save.dat"))
        folder = self.game(self.internal, base=files, anchor=None, device_id=None, installed_by="frameport")
        os.makedirs(os.path.join(self.media, "USB"))
        with self.assertRaisesRegex(RuntimeError, "FramePort"):
            StorageManager.move_game(PKG, "ext_USB")
        self.assertTrue(os.path.isdir(folder))
        self.assertTrue(all(d["unusable"] for d in StorageManager.move_targets(PKG)["devices"]))

    def test_a_move_that_breaks_after_the_files_moved_is_finished_later(self):
        folder = self.game(self.internal)
        self.shortcut(folder)
        with patch.object(shortcuts, "move_shortcut", side_effect=OSError(28, "No space left on device")), \
                self.assertRaisesRegex(RuntimeError, "Restart FrameLoad"):
            StorageManager.move_game(PKG, "ext_SD")
        self.assertEqual(StorageManager.repair_returned_games(), [])
        new = os.path.join(self.card(), PKG)
        self.assertEqual(self.tiles(), [(f"{new}/launch.sh", 77)])
        self.assertNotIn("moved_from", json.loads(read(os.path.join(new, "deployment.json"))))


class TestBackup(SavesCase):
    def setUp(self):
        super().setUp()
        self.game(self.internal)
        self.save = self.save_of(self.internal)
        with open(self.save, "wb") as f:
            f.write(os.urandom(200_000))

    def archives(self):
        return sorted(n for n in os.listdir(self.backups) if n != "automatic.json") if os.path.isdir(self.backups) else []

    def test_a_whole_backup(self):
        res = SaveBackupManager.backup_saves(PKG)
        self.assertEqual((res["complete"], res["warning"], self.archives()), (True, "", [res["filename"]]))
        self.assertIn(f"internal/{PKG}/files/save.dat", [m.name for m in backup.read_archive(res["path"])])
        again = SaveBackupManager.backup_saves(PKG)  # within the same second
        self.assertEqual(len(self.archives()), 2)
        self.assertTrue(backup.BACKUP_NAME.fullmatch(again["filename"]))

    def test_a_cut_backup_is_deleted_and_reported(self):
        os.environ["FAKE_TAR"] = "cut"
        with self.assertRaisesRegex(OSError, "could not be finished: .*Wrote only"):
            SaveBackupManager.backup_saves(PKG)
        with patch("frameload.manager.backup.shutil.disk_usage", return_value=shutil._ntuple_diskusage(10, 10, 0)), \
                self.assertRaisesRegex(OSError, "not have enough room"):
            SaveBackupManager.backup_saves(PKG)
        self.assertEqual(self.archives(), [])

    def test_a_backup_that_lacks_a_file_is_kept_and_says_so(self):
        os.environ["FAKE_TAR"] = "one"
        res = SaveBackupManager.backup_saves(PKG)
        self.assertTrue(res["success"])
        self.assertFalse(res["complete"])
        self.assertIn("files are missing from it (internal/x/save.lock: Cannot open: Permission denied)", res["warning"])
        self.assertEqual(self.archives(), [res["filename"]])

    def test_without_podman_one_unreadable_file_does_not_cost_the_others(self):
        write(os.path.join(os.path.dirname(self.save), "a.dat"), "a")
        real = tarfile.TarFile.add

        def add(tar, name, *args, **kwargs):
            if str(name).endswith("a.dat"):
                raise PermissionError(13, "Permission denied", name)
            return real(tar, name, *args, **kwargs)
        with patch("frameload.system.fsutil.podman", return_value=None):
            with patch.object(tarfile.TarFile, "add", add):
                res = SaveBackupManager.backup_saves(PKG)
            self.assertFalse(res["complete"])
            self.assertIn("a.dat", res["warning"])
            self.assertIn(f"internal/{PKG}/files/save.dat", [m.name for m in backup.read_archive(res["path"])])

            def full(tar, *args, **kwargs):
                raise OSError(28, "No space left on device")
            with patch.object(tarfile.TarFile, "addfile", full), patch.object(tarfile.TarFile, "close", full), \
                    self.assertRaisesRegex(OSError, "enough room"):
                SaveBackupManager.backup_saves(PKG)
        self.assertEqual(self.archives(), [res["filename"]])

    def test_what_a_crash_left_unfinished_goes(self):
        write(os.path.join(self.backups, f"{PKG}_save_20260101_000000.tar.gz.part"))
        write(os.path.join(self.backups, f"{PKG}_save_x_save_20260101_000000.tar.gz.part"))  # another package's
        res = SaveBackupManager.backup_saves(PKG)
        self.assertEqual(self.archives(), sorted([res["filename"], f"{PKG}_save_x_save_20260101_000000.tar.gz.part"]))

    def test_automatic_backups_never_push_out_the_good_ones(self):
        good = [SaveBackupManager.backup_before_change(PKG)["filename"] for _ in range(3)]
        os.environ["FAKE_TAR"] = "cut"
        for _ in range(4):
            self.assertIsNone(SaveBackupManager.backup_before_change(PKG))
        self.assertEqual(self.archives(), good)
        os.environ["FAKE_TAR"] = "one"
        partial = [SaveBackupManager.backup_before_change(PKG)["filename"] for _ in range(4)]
        self.assertEqual(self.archives(), good + partial)
        os.environ["FAKE_TAR"] = ""
        newest = SaveBackupManager.backup_before_change(PKG)["filename"]  # the ones that lack files go first
        self.assertEqual(self.archives(), good[1:] + [newest])

    def test_an_index_of_an_older_version(self):
        old = [f"{PKG}_save_2026010{i}_000000.tar.gz" for i in range(1, 4)]
        for name in old:
            write(os.path.join(self.backups, name))
        write(os.path.join(self.backups, "automatic.json"), json.dumps({PKG: old}))
        new = SaveBackupManager.backup_before_change(PKG)["filename"]
        self.assertEqual(self.archives(), sorted(old[1:] + [new]))
        self.assertEqual(json.loads(read(os.path.join(self.backups, "automatic.json"))), {PKG: old[1:] + [new]})

    def test_a_missing_data_folder_is_not_an_empty_one(self):
        shutil.rmtree(os.path.join(self.internal, PKG, "lepton-data"))
        with self.assertRaises(FileNotFoundError) as missing:
            SaveBackupManager.backup_saves(PKG)
        self.assertNotIsInstance(missing.exception, backup.NoSaveData)
        os.makedirs(os.path.join(self.internal, PKG, "lepton-data"))
        with self.assertRaises(backup.NoSaveData):
            SaveBackupManager.backup_saves(PKG)

    def test_a_cut_archive_is_refused_before_the_present_saves_change(self):
        res = SaveBackupManager.backup_saves(PKG)
        with open(self.save, "w", encoding="utf-8") as f:
            f.write("newer")
        whole = os.path.join(self.backups, res["filename"])
        with open(whole, "rb") as f:
            data = f.read()
        self.assertGreater(len(data), 100_000)
        cut = os.path.join(self.backups, f"{PKG}_save_20260101_000000.tar.gz")

        # Cut in the packed data, a flipped byte, and a proper gzip file whose tar ends between two files.
        between = io.BytesIO()
        with tarfile.open(whole) as src, tarfile.open(fileobj=between, mode="w") as dst:
            for member in src.getmembers()[:-1]:
                dst.addfile(member, src.extractfile(member) if member.isfile() else None)
            end = dst.offset
        import gzip
        for broken in (data[:len(data) // 2], data[:-4], data[:5000] + bytes([data[5000] ^ 255]) + data[5001:],
                       gzip.compress(between.getvalue()[:end]), b""):
            with open(cut, "wb") as f:
                f.write(broken)
            with self.assertRaisesRegex(DamagedBackup, "present saves are as they were"):
                SaveBackupManager.restore_backup(PKG, os.path.basename(cut))
            self.assertEqual(read(self.save), "newer")
        with patch("frameload.manager.backup.shutil.disk_usage", return_value=shutil._ntuple_diskusage(10, 9, 1)), \
                self.assertRaisesRegex(OSError, "Nothing was restored"):
            SaveBackupManager.restore_backup(PKG, res["filename"])
        self.assertEqual(read(self.save), "newer")
        self.assertTrue(SaveBackupManager.restore_backup(PKG, res["filename"]))
        self.assertEqual(os.path.getsize(self.save), 200_000)

    def test_a_game_being_moved_is_not_backed_up_or_updated(self):
        out = []

        def attempt():
            for call in (SaveBackupManager.backup_saves, SaveBackupManager.backup_before_change, Uninstaller.uninstall):
                try:
                    call(PKG)
                except fsutil.GameBusy as e:
                    out.append(str(e))
        with fsutil.game_change(PKG, "moved"):
            t = threading.Thread(target=attempt)
            t.start()
            t.join(10)
        self.assertEqual(len(out), 3)
        self.assertTrue(all("being moved" in text for text in out))


class TestUninstall(SavesCase):
    def test_only_a_package_name_uninstalls_anything(self):
        self.game(self.internal)
        write(os.path.join(self.tmp, "home", "Applications", "other", "x"))
        for bad in ("", None, ".", "..", "../other", f"{PKG}/", f"{PKG}/lepton-data", "*", " "):
            with self.assertRaises(ValueError):
                Uninstaller.uninstall(bad)
            res = StorageManager.batch_uninstall([bad])
            self.assertEqual((res["uninstalled_count"], res["reclaimed_bytes"]), (0, 0))
            for call in (SaveBackupManager.backup_saves, lambda p: StorageManager.move_game(p, "ext_SD")):
                with self.assertRaises((ValueError, FileNotFoundError)):
                    call(bad)
            self.assertIsNone(InstalledManager.get_game(bad))
        self.assertTrue(os.path.isfile(self.save_of(self.internal)))
        self.assertTrue(os.path.isdir(os.path.join(self.tmp, "home", "Applications", "other")))

    def test_the_command_line_says_what_is_wrong(self):
        self.game(self.internal)
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err), self.assertRaises(SystemExit) as stop, \
                patch.object(sys, "argv", ["frameload", "uninstall", "", "--keep-saves"]):
            cli.main()
        self.assertEqual(stop.exception.code, 1)
        self.assertIn("Nothing was uninstalled", err.getvalue())
        out = io.StringIO()
        with redirect_stdout(out), patch.object(sys, "argv", ["frameload", "uninstall", PKG, "--keep-saves"]):
            cli.main()
        self.assertIn(f"Save backup: {PKG}_save_", out.getvalue())
        self.assertEqual(self.names(self.internal), [])

    def test_a_linked_folder_is_not_followed(self):
        real = self.game(os.path.join(self.tmp, "elsewhere"))
        os.symlink(real, os.path.join(self.internal, PKG))
        res = Uninstaller.uninstall(PKG)
        self.assertFalse(res["success"])
        self.assertIn("link", res["error"])
        self.assertTrue(os.path.isfile(self.save_of(os.path.join(self.tmp, "elsewhere"))))

    def test_no_saves_counts_only_when_the_data_folder_is_there(self):
        folder = self.game(self.internal, save="")
        shutil.rmtree(os.path.join(folder, "lepton-data"))
        res = Uninstaller.uninstall(PKG, keep_saves=True)
        self.assertTrue(res["backup_failed"])
        self.assertIn("no save data folder", res["error"])
        self.assertTrue(os.path.isdir(folder))
        os.makedirs(os.path.join(folder, "lepton-data"))
        self.assertTrue(Uninstaller.uninstall(PKG, keep_saves=True)["success"])

    def test_a_game_with_a_broken_record_is_backed_up_too(self):
        folder = self.game(self.card())
        write(os.path.join(folder, "deployment.json"), "{broken")
        with patch.object(SaveBackupManager, "backup_saves", side_effect=OSError("disk full")):
            self.assertTrue(Uninstaller.uninstall(PKG, keep_saves=True)["backup_failed"])
        self.assertTrue(os.path.isdir(folder))
        res = Uninstaller.uninstall(PKG, keep_saves=True)
        self.assertTrue(res["success"], res)
        self.assertEqual(len(SaveBackupManager.list_backups(PKG)), 1)
        self.assertFalse(os.path.exists(folder))

    def test_an_incomplete_backup_leaves_the_game(self):
        self.game(self.internal)
        os.environ["FAKE_TAR"] = "one"
        res = Uninstaller.uninstall(PKG, keep_saves=True)
        self.assertFalse(res["success"])
        self.assertIn("files are missing", res["error"])
        self.assertTrue(os.path.isfile(self.save_of(self.internal)))
        self.assertEqual(len(SaveBackupManager.list_backups(PKG)), 1)

    def test_files_frameport_keeps_elsewhere_are_named(self):
        files = os.path.join(self.media, "SD", "FramePort", PKG)
        save = write(os.path.join(files, "lepton-data", "internal", PKG, "save.dat"))
        self.game(self.internal, base=files, anchor=None, device_id=None, installed_by="frameport")
        res = Uninstaller.uninstall(PKG, keep_saves=True)
        self.assertTrue(res["success"])
        self.assertIn(files, res["warning"])
        self.assertTrue(os.path.isfile(save))
        self.assertIn(f"internal/{PKG}/save.dat", [m.name for m in backup.read_archive(os.path.join(self.backups, res["backup"]))])


class TestRemoveFrameLoadWithGames(SavesCase):
    def purge(self, keep_backups=True):
        home = os.path.join(self.tmp, "home")
        with patch("frameload.manager.uninstaller.HOME", home), \
                patch("frameload.manager.uninstaller.FRAMELOAD_DIR", os.path.join(home, "none")), \
                patch("frameload.manager.uninstaller.unregister_app_from_steam", return_value=True), \
                patch("frameload.installer.porting.backup_signing_keys", return_value=""):
            return Uninstaller.uninstall_frameload_app(purge_games=True, keep_backups=keep_backups, purge_all_data=False,
                                                       remove_install_dir=False, stop_service_last=True)

    def test_everything_whose_saves_cannot_be_kept_stays(self):
        self.game(self.internal, "com.fine")
        broken = self.game(self.card(), "com.broken")  # its record cannot be read, its saves can
        write(os.path.join(broken, "deployment.json"), "{")
        nodata = self.game(self.card(), "com.nodata")
        shutil.rmtree(os.path.join(nodata, "lepton-data"))
        odd = self.game(self.internal, "My Game v1.2")
        busy = self.game(self.internal, "com.busy")
        os.makedirs(os.path.join(self.internal, "empty"))
        ready, done = threading.Event(), threading.Event()

        def hold():
            with fsutil.game_change("com.busy", "moved"):
                ready.set()
                done.wait(20)
        t = threading.Thread(target=hold)
        t.start()
        ready.wait(10)
        res = self.purge()
        self.assertEqual(self.names(self.internal), sorted([os.path.basename(odd), os.path.basename(busy)]))
        self.assertEqual(self.names(self.card()), ["com.nodata"])
        self.assertEqual((res["games_removed_count"], res["games_kept_count"]), (2, 3))
        self.assertEqual({b["package"] for b in SaveBackupManager.list_backups()}, {"com.fine", "com.broken"})
        for name in ("My Game v1.2", "com.busy", "com.nodata"):
            self.assertTrue(any(name in line for line in res["details"]), res["details"])

        res = self.purge(keep_backups=False)  # the player wants no backups: only a game being moved stays
        self.assertEqual(self.names(self.internal), ["com.busy"])
        self.assertFalse(os.path.exists(self.card()))
        done.set()
        t.join(10)
        self.purge(keep_backups=False)
        self.assertFalse(os.path.exists(self.internal))

    def test_a_card_under_another_path(self):
        self.game(self.card())
        os.rename(os.path.join(self.media, "SD"), os.path.join(self.media, "SD1"))
        res = self.purge()
        self.assertEqual((res["games_removed_count"], res["games_kept_count"]), (1, 0))
        self.assertEqual(len(SaveBackupManager.list_backups(PKG)), 1)


class TestReturnedCard(SavesCase):
    """A card is mounted as SD1 because SD was taken, or got a new label."""

    def remount(self, old="SD", new="SD1"):
        os.rename(os.path.join(self.media, old), os.path.join(self.media, new))
        return os.path.join(self.card(new), PKG)

    def test_every_action_finds_the_game_where_it_is(self):
        old = self.game(self.card(), device_id="ext_SD")
        self.shortcut(old)
        new = self.remount()
        dep = InstalledManager.get_game(PKG)
        self.assertEqual((dep["anchor"], dep["base"], dep["device_id"], dep["is_external"]), (new, new, "ext_SD1", True))
        [entry] = InstalledManager.list_installed()
        self.assertEqual((entry["anchor"], entry["base"], entry["device_id"]), (new, new, "ext_SD1"))
        self.assertTrue(entry["apk_present"])
        res = Uninstaller.uninstall(PKG, keep_saves=True)
        self.assertTrue(res["success"], res)
        with tarfile.open(os.path.join(self.backups, res["backup"])) as tar:
            self.assertIn(f"internal/{PKG}/files/save.dat", tar.getnames())
        self.assertFalse(os.path.exists(new))
        self.assertEqual(self.tiles(), [])

    def test_the_launcher_record_and_shortcut_are_put_right(self):
        old = self.game(self.card(), device_id="ext_SD", settings={"foveation": "fixed"})
        self.shortcut(old, "/opt/other")
        new = self.remount()
        write(os.path.join(self.card("SD1"), "win.app", "deployment.json"), json.dumps(
            {"package": "win.app", "kind": "pcvr", "anchor": os.path.join(self.card(), "win.app"), "installed_by": "frameload"}))
        write(os.path.join(self.card("SD1"), "win.app", "launch.sh"), f"app_dir={self.card()}/win.app\nexec proton\n")

        self.assertEqual(StorageManager.repair_returned_games(), [])
        dep = json.loads(read(os.path.join(new, "deployment.json")))
        self.assertEqual((dep["anchor"], dep["base"], dep["device_id"]), (new, new, "ext_SD1"))
        self.assertEqual(dep["settings"], {"foveation": "fixed"})
        self.assertNotIn("moved_from", dep)
        self.assertIn(f"app_dir={new}\n", read(os.path.join(new, "launch.sh")))
        self.assertIn("lepton", read(os.path.join(new, "launch.sh")))
        self.assertEqual(self.tiles(), [(f"{new}/launch.sh", 77), ("/opt/other/launch.sh", 78)])
        self.assertEqual(read(os.path.join(self.card("SD1"), "win.app", "launch.sh")),
                         f"app_dir={self.card('SD1')}/win.app\nexec proton\n")

        with patch.object(StorageManager, "_repair") as again:  # nothing left to do
            StorageManager.repair_returned_games()
        again.assert_not_called()
        back = self.remount("SD1", "SD")
        StorageManager.repair_returned_games()
        self.assertEqual(self.tiles()[0], (f"{back}/launch.sh", 77))

    def test_a_record_written_before_the_repair_keeps_the_old_place(self):
        from frameload.manager.tuning import TuningManager
        old = self.game(self.card(), device_id="ext_SD")
        self.shortcut(old)
        new = self.remount()
        TuningManager.save_game_tuning(PKG, {"foveation": "off"})
        StorageManager.repair_returned_games()
        self.assertEqual(self.tiles(), [(f"{new}/launch.sh", 77)])

    def test_not_while_the_game_runs(self):
        old = self.game(self.card())
        self.shortcut(old)
        new = self.remount()
        launcher = read(os.path.join(new, "launch.sh"))
        with patch.object(StorageManager, "_is_running", return_value=True):
            self.assertEqual(StorageManager.repair_returned_games(), [PKG])
        self.assertEqual(read(os.path.join(new, "launch.sh")), launcher)
        self.assertEqual(self.tiles(), [(f"{old}/launch.sh", 77)])
        self.assertEqual(StorageManager.repair_returned_games(), [])
        self.assertEqual(self.tiles(), [(f"{new}/launch.sh", 77)])

    def test_a_copied_game_does_not_take_the_shortcut_of_the_original(self):
        folder = self.game(self.internal)
        self.shortcut(folder)
        copy = os.path.join(self.card(), PKG)
        shutil.copytree(folder, copy)
        before = read(os.path.join(copy, "launch.sh"))
        StorageManager.repair_returned_games()
        self.assertEqual(self.tiles(), [(f"{folder}/launch.sh", 77)])
        self.assertEqual(read(os.path.join(copy, "launch.sh")), before)
        self.assertEqual(InstalledManager.get_game(PKG)["anchor"], folder)

    def test_a_record_cannot_claim_another_games_shortcut(self):
        gone = os.path.join(self.internal, "com.other.game")
        self.shortcut(gone)
        self.game(self.card(), anchor=gone, base=gone)
        StorageManager.repair_returned_games()
        self.assertEqual(self.tiles(), [(f"{gone}/launch.sh", 77)])

    def test_the_way_to_frameport_files_on_a_card_that_is_out_is_kept(self):
        files = os.path.join(self.media, "SD", "FramePort", PKG)
        folder = self.game(self.internal, base=files, anchor=None, device_id=None, installed_by="frameport")
        before = read(os.path.join(folder, "deployment.json"))
        self.assertEqual(InstalledManager.get_game(PKG)["base"], files)
        StorageManager.repair_returned_games()
        self.assertEqual(read(os.path.join(folder, "deployment.json")), before)
        res = Uninstaller.uninstall(PKG, keep_saves=True)
        self.assertTrue(res["backup_failed"])
        self.assertIn("connect it first", res["error"])

    def test_moving_a_game_that_was_not_put_right_yet(self):
        old = self.game(self.card())
        self.shortcut(old)
        self.remount()
        StorageManager.move_game(PKG, "internal")
        new = os.path.join(self.internal, PKG)
        self.assertEqual(self.tiles(), [(f"{new}/launch.sh", 77)])
        self.assertEqual(read(self.save_of(self.internal)), "level 9")


class TestRecords(SavesCase):
    def listed(self):
        overview = StorageManager.get_storage_overview("ext_SD")
        return sorted(g["package"] for g in InstalledManager.list_installed()), sorted(g["package"] for g in overview["games"])

    def test_a_record_that_does_not_name_its_folder_is_left_out(self):
        self.game(self.card())
        evil = "x');alert(1)//"
        self.game(self.card(), evil)
        self.game(self.card(), "com.second", package=evil)
        self.game(self.card(), "com.third", package=PKG)
        self.game(self.card(), "com.fourth", package=["com.fourth"])
        write(os.path.join(self.card(), "com.fifth", "deployment.json"), "[]")
        self.assertEqual(self.listed(), ([PKG], [PKG]))
        for name in (evil, "com.second", "com.third", "com.fourth", "com.fifth"):
            self.assertIsNone(InstalledManager.get_game(name))

    def test_installs_of_every_origin_stay_in_the_library(self):
        # v1.0: no device_id or versions. A record without a package. FramePort: no anchor, numbers of its own.
        self.game(self.card(), "com.old.game", device_id=None, layout_version=None)
        self.game(self.card(), "com.nameless", package=None)
        self.game(self.card(), "com.fp.game", anchor=None, device_id=None, installed_by="frameport", kind=None)
        self.game(self.card(), "rift.lone_echo", anchor=None, kind="pcvr", installed_by="frameport")
        self.game(self.card(), "win.halflife", base=None, kind="pcvr")
        self.game(self.card(), "linux.tool", base=None, kind="linux_native")
        names = ["com.fp.game", "com.nameless", "com.old.game", "linux.tool", "rift.lone_echo", "win.halflife"]
        self.assertEqual(self.listed(), (names, names))
        for name in names:
            self.assertEqual(InstalledManager.get_game(name)["package"], name)

    def test_texts_are_texts(self):
        self.game(self.card(), title={"a": 1}, engine=["x"], version_name=2.5, xr_runtime=None, headset=7, kind=3.0,
                  appid="*", time="<b>")
        [game] = InstalledManager.list_installed()
        self.assertEqual((game["title"], game["engine"], game["version_name"], game["headset"], game["appid"],
                          game["installed_time"]), (PKG, "Unknown", "2.5", "7", 0, 0))
        [entry] = StorageManager.get_storage_overview("ext_SD")["games"]
        self.assertEqual((entry["title"], entry["appid"]), (PKG, 0))
        self.assertNotIn("title", InstalledManager.get_game(PKG))

    def test_an_install_named_after_its_file_gets_its_packages_name(self):
        name = "Beat Saber v1.29"
        folder = self.game(self.internal, name)
        write_apk(os.path.join(folder, "lepton-app", "game.apk"), manifest_node=manifest(PKG), libs=["libmain.so"])
        write(os.path.join(folder, "lepton-data", "internal", PKG, "save.dat"), "level 9")
        self.shortcut(folder)
        self.assertEqual(InstalledManager.list_installed(), [])
        StorageManager.repair_returned_games()
        new = os.path.join(self.internal, PKG)
        self.assertEqual([g["package"] for g in InstalledManager.list_installed()], [PKG])
        self.assertEqual(self.tiles(), [(f"{new}/launch.sh", 77)])
        self.assertIn(f"app_dir={new}\n", read(os.path.join(new, "launch.sh")))
        self.assertEqual(read(os.path.join(new, "lepton-data", "internal", PKG, "save.dat")), "level 9")


class TestRoutes(SavesCase):
    def setUp(self):
        super().setUp()
        from http.server import ThreadingHTTPServer

        from frameload.server import FrameLoadApiHandler
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FrameLoadApiHandler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def post(self, path, body):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=20)
        try:
            conn.request("POST", path, body=json.dumps(body), headers={"Content-Type": "application/json"})
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read())
        finally:
            conn.close()

    def test_a_busy_game_answers_409_with_a_message(self):
        self.game(self.internal)
        with fsutil.game_change(PKG, "moved"):
            for path in ("/api/storage/move", "/api/installed/uninstall", "/api/installed/backup"):
                status, body = self.post(path, {"package": PKG, "target_device_id": "ext_SD"})
                self.assertEqual((path, status), (path, 409))
                self.assertIn("This game is being moved right now", body["error"])
        self.assertTrue(os.path.isfile(self.save_of(self.internal)))
        status, body = self.post("/api/installed/uninstall", {"keep_saves": True})
        self.assertEqual(status, 400)
        self.assertTrue(os.path.isfile(self.save_of(self.internal)))
        status, body = self.post("/api/installed/backup", {"package": PKG})
        self.assertEqual((status, body["complete"]), (200, True))


if __name__ == "__main__":
    unittest.main()
