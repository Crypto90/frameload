"""Mods and custom songs: where a zip's files land, and folders that belong to the game's container."""
from __future__ import annotations
import tests  # noqa: F401 - first: a throwaway home folder and no network

import os
import shutil
import stat
import sys
import unittest
import zipfile
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_saves import SavesCase, read, write  # noqa: E402

from frameload.manager.mods import ModManager  # noqa: E402
from frameload.system import fsutil  # noqa: E402

SABER = "com.beatgames.beatsaber"


class TestMods(SavesCase):
    def setUp(self):
        super().setUp()
        self.folder = self.game(self.internal, SABER)
        self.files = os.path.join(self.folder, "lepton-data", "external", "Android", "data", SABER, "files")

    def zip(self, name, *files):
        path = os.path.join(self.tmp, name)
        with zipfile.ZipFile(path, "w") as zf:
            for file in files:
                zf.writestr(file, "" if file.endswith("/") else "x")
        return path

    def tree(self, folder):
        return sorted(os.path.relpath(os.path.join(root, f), folder) for root, _, files in os.walk(folder) for f in files)

    def test_a_folder_around_a_song_is_left_out(self):
        for number, files in enumerate((("info.dat", "a.egg"), ("Song (me)/", "Song (me)/info.dat", "Song (me)/a.egg"),
                                        ("Song/info.dat", "Song/a.egg", "__MACOSX/Song/._a.egg"))):
            res = ModManager.inject_mod(SABER, self.zip(f"song{number}.zip", *files))
            self.assertEqual(self.tree(res["destination"]), ["a.egg", "info.dat"])
            self.assertEqual((res["files_injected"], res["destination"]), (2, os.path.join(self.files, "CustomSongs", f"song{number}")))
        # Songs in several folders, a folder the player named and other games' mods keep theirs.
        res = ModManager.inject_mod(SABER, self.zip("pack.zip", "One/info.dat", "Two/info.dat"))
        self.assertEqual(self.tree(res["destination"]), ["One/info.dat", "Two/info.dat"])
        res = ModManager.inject_mod(SABER, self.zip("sub.zip", "Song/info.dat"), target_subpath="CustomLevels")
        self.assertEqual(self.tree(res["destination"]), ["Song/info.dat"])
        self.game(self.internal, "com.other.game")
        res = ModManager.inject_mod("com.other.game", self.zip("mod.zip", "BepInEx/x.dll"))
        self.assertEqual(self.tree(res["destination"]), ["BepInEx/x.dll"])

    def test_the_game_can_read_and_write_it(self):
        res = ModManager.inject_mod(SABER, self.zip("song.zip", "info.dat", "deep/a.egg"))
        songs = os.path.dirname(res["destination"])
        modes = {name: stat.S_IMODE(os.stat(os.path.join(songs, name)).st_mode)
                 for name in ("", "song", "song/deep", "song/info.dat", "song/deep/a.egg")}
        self.assertEqual(modes, {"": 0o777, "song": 0o777, "song/deep": 0o777, "song/info.dat": 0o666, "song/deep/a.egg": 0o666})
        self.assertEqual([n for n in os.listdir(self.folder) if n.startswith(".mod")], [])

    def test_folders_the_game_made_itself(self):
        # They belong to the container's user: only its namespace gets in.
        write(os.path.join(self.files, "CustomSongs", "own", "info.dat"))
        ran, real = [], fsutil.unshare

        def unshare(args, *rest, **how):
            ran.append(args[0])
            return real(args, *rest, **how)
        denied = PermissionError(13, "Permission denied")
        with patch.object(fsutil, "unshare", unshare), patch("frameload.manager.mods.shutil.copytree", side_effect=denied), \
                patch("frameload.manager.mods.os.chmod", side_effect=denied):
            res = ModManager.inject_mod(SABER, self.zip("song.zip", "Song/info.dat"))
        self.assertEqual((self.tree(res["destination"]), ran), (["info.dat"], ["mkdir", "cp", "chmod", "chmod"]))
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(res["destination"], "info.dat")).st_mode) & 0o666, 0o666)

        with patch("frameload.system.fsutil.shutil.rmtree"):  # as this user nothing goes
            self.assertTrue(ModManager.delete_mod(SABER, "song:own"))
            self.assertFalse(os.path.exists(os.path.join(self.files, "CustomSongs", "own")))
            with patch.object(fsutil, "podman", return_value=None):
                self.assertFalse(ModManager.delete_mod(SABER, "song:song"))  # and it is not said that it did
        with patch("frameload.manager.mods.shutil.copytree", side_effect=denied), patch.object(fsutil, "podman", return_value=None), \
                self.assertRaisesRegex(OSError, "could not be put into the game's folder"):
            ModManager.inject_mod(SABER, self.zip("two.zip", "info.dat"))

    def test_the_one_that_was_chosen_is_deleted(self):
        for name in ("Pack\\one", "one"):  # a zip made on Windows can leave such a name
            write(os.path.join(self.files, "mods", name, "x"))
        self.assertTrue(ModManager.delete_mod(SABER, "mod:Pack\\one"))
        self.assertEqual(os.listdir(os.path.join(self.files, "mods")), ["one"])

    def test_a_link_the_game_made_leads_nowhere_else(self):
        outside = write(os.path.join(self.tmp, "outside", "mine", "x"))
        os.symlink(os.path.dirname(os.path.dirname(outside)), os.path.join(self.files, "CustomSongs"))
        for call in (lambda: ModManager.inject_mod(SABER, self.zip("song.zip", "info.dat")),
                     lambda: ModManager.delete_mod(SABER, "song:mine")):
            with self.assertRaisesRegex(ValueError, "link that leads out"):
                call()
        self.assertEqual((os.listdir(os.path.join(self.tmp, "outside")), read(outside)), (["mine"], "x"))

    def test_no_link_in_the_way_is_followed(self):
        """In place of the folder all mods are in, and deeper than the one a mod goes to."""
        mine = write(os.path.join(self.tmp, "outside", "mods", "mine", "info.dat"), "mine")
        outside = os.path.join(self.tmp, "outside")
        shutil.rmtree(self.files, ignore_errors=True)
        os.symlink(outside, self.files)
        for call in (lambda: ModManager.inject_mod(SABER, self.zip("song.zip", "info.dat"), target_subpath="mods/mine"),
                     lambda: ModManager.delete_mod(SABER, "mod:mine")):
            with self.assertRaisesRegex(ValueError, "link that leads out"):
                call()
        os.remove(self.files)
        os.makedirs(os.path.join(self.files, "mods", "pack"))
        for link, target in (("data", os.path.join(outside, "mods", "mine")), ("data2", os.path.join(outside, "new"))):
            os.symlink(target, os.path.join(self.files, "mods", "pack", link))
            with self.assertRaisesRegex(ValueError, "link that leads out"):
                ModManager.inject_mod(SABER, self.zip("pack.zip", f"{link}/info.dat" if link == "data" else link), target_subpath="mods/pack")
        self.assertEqual((read(mine), os.listdir(outside), os.listdir(os.path.dirname(mine))), ("mine", ["mods"], ["info.dat"]))
        os.symlink(os.path.join(self.files, "elsewhere"), os.path.join(self.files, "mods", "inside"))  # leads to its own data
        os.mkdir(os.path.join(self.files, "elsewhere"))
        self.assertTrue(ModManager.inject_mod(SABER, self.zip("in.zip", "a"), target_subpath="mods/inside")["success"])

    def test_shared_files_the_player_keeps_on_a_card(self):
        here, card = os.path.join(self.folder, "lepton-data", "external"), os.path.join(self.tmp, "on-the-card")
        shutil.move(here, card)
        os.symlink(card, here)
        self.assertTrue(ModManager.inject_mod(SABER, self.zip("song.zip", "info.dat"))["success"])
        self.assertEqual([m["name"] for m in ModManager.list_mods(SABER)], ["song"])
        self.assertTrue(ModManager.delete_mod(SABER, "song:song"))
    def test_data_the_player_keeps_on_another_drive(self):
        """lepton-data/external is then a link that the player made: a game cannot change what is in lepton-data."""
        external, card = os.path.join(self.folder, "lepton-data", "external"), os.path.join(self.tmp, "card", "of-saber")
        os.makedirs(self.files, exist_ok=True)
        os.makedirs(os.path.dirname(card))
        os.rename(external, card)
        os.symlink(card, external)
        self.assertTrue(ModManager.inject_mod(SABER, self.zip("song.zip", "info.dat"))["success"])
        self.assertTrue(os.path.isfile(os.path.join(card, "Android", "data", SABER, "files", "CustomSongs", "song", "info.dat")))
        os.symlink(self.tmp, os.path.join(self.files, "out"))  # the game's own links lead nowhere there either
        with self.assertRaisesRegex(ValueError, "link that leads out"):
            ModManager.inject_mod(SABER, self.zip("mod.zip", "a"), target_subpath="out")

    def test_not_while_the_game_is_moved(self):
        song = self.zip("song.zip", "info.dat")
        import threading
        said = []

        def inject():
            try:
                ModManager.inject_mod(SABER, song)
            except fsutil.GameBusy as e:
                said.append(str(e))
        with fsutil.game_change(SABER, "moved"), patch("frameload.system.fsutil.time.sleep"), \
                patch("frameload.system.fsutil.time.monotonic", side_effect=iter(range(0, 1000, 2))):
            t = threading.Thread(target=inject)
            t.start()
            t.join(10)
        self.assertEqual(len(said), 1)
        self.assertIn("being moved", said[0])


if __name__ == "__main__":
    unittest.main()
