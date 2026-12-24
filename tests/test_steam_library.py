"""The player's Steam library: what FrameLoad may change in shortcuts.vdf and the grid folder, and what it may not,
also when several FrameLoad processes or Steam itself write at the same time."""
from __future__ import annotations
import tests  # noqa: F401 - first: a throwaway home folder and no network

import contextlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_saves import PKG, SavesCase, read, write  # noqa: E402

from frameload.manager.installed import InstalledManager  # noqa: E402
from frameload.manager.launcher import GameLauncher  # noqa: E402
from frameload.manager.storage import StorageManager  # noqa: E402
from frameload.manager.uninstaller import Uninstaller  # noqa: E402
from frameload.system import fsutil, shortcuts, steam_session  # noqa: E402
from frameload.system.steam_vdf import VdfError, shortcut_appid, vdf_decode, vdf_encode  # noqa: E402

DAY = 86400


def raw_entry(name, exe, extra=b""):
    """An entry the way today's Steam writes it, with a field FrameLoad does not know (a 64-bit number)."""
    def text(key, value):
        return b"\x01" + key + b"\0" + value.encode("utf-8", "surrogateescape") + b"\0"
    return (b"\x02appid\0\x01\x02\x03\xf4" + text(b"AppName", name) + text(b"Exe", exe) + text(b"StartDir", '"/x"')
            + b"\x02IsHidden\0\x01\0\0\0" + b"\x07PlayTime\0" + b"\x01\x02\x03\x04\x05\x06\x07\x08" + extra
            + b"\0tags\0" + text(b"0", "Fav\udcffs") + b"\x08")


class SteamCase(SavesCase):
    def setUp(self):
        super().setUp()
        for p in (patch.object(shortcuts, "_left_as", {}), patch.object(steam_session, "steam_pid", return_value=None),
                  patch.object(steam_session, "APP_DIR", os.path.join(self.tmp, "no-frameload"))):
            p.start()
            self.addCleanup(p.stop)

    def list(self, user="123"):
        return os.path.join(self.steam, "userdata", user, "config", "shortcuts.vdf")

    def put(self, entries, user="123"):
        os.makedirs(os.path.dirname(self.list(user)), exist_ok=True)
        with open(self.list(user), "wb") as f:
            f.write(vdf_encode({"shortcuts": {str(i): e for i, e in enumerate(entries)}}))

    def entries(self, user="123"):
        with open(self.list(user), "rb") as f:
            return list(vdf_decode(f.read())["shortcuts"].values())

    def names(self, user="123"):
        if user.startswith("/"):
            return sorted(os.listdir(user))
        return [e.get("appname", e.get("AppName")) for e in self.entries(user)]

    def users(self, *users):
        p = patch.object(shortcuts, "get_steam_users", return_value=list(users))
        p.start()
        self.addCleanup(p.stop)

    def kept(self, mark):
        folder = os.path.dirname(self.vdf)
        return sorted(n for n in os.listdir(folder) if n.startswith(f"shortcuts.vdf.{mark}-"))

    def register(self, folder, title="Game", **more):
        return shortcuts.register_game_in_steam(title, os.path.join(folder, "launch.sh"), folder,
                                                os.path.join(folder, "artwork", "icon.png"), os.path.join(folder, "artwork"), **more)


class TestTheList(SteamCase):
    def test_entries_of_the_player_stay_byte_for_byte(self):
        mine = [raw_entry("Mein Spiel", '"/opt/mine"'), raw_entry("Zwei", '"/opt/two"', b"\x03Scale\0\0\0\x80\x3f")]
        data = b"\0shortcuts\0" + b"".join(b"\0" + str(i).encode() + b"\0" + e + b"\x08" for i, e in enumerate(mine)) + b"\x08\x08"
        with open(self.vdf, "wb") as f:
            f.write(data)
        folder = self.game(self.internal)
        self.assertTrue(self.register(folder)["success"])
        with open(self.vdf, "rb") as f:
            self.assertTrue(f.read().startswith(data[:-2]))  # what was there, then the new entry
        self.assertTrue(shortcuts.unregister_game_from_steam(os.path.join(folder, "launch.sh")))
        with open(self.vdf, "rb") as f:
            self.assertEqual(f.read(), data)

    def test_changes_at_the_same_time_all_arrive(self):
        self.put([{"appid": 5, "appname": "Mine", "Exe": '"/opt/mine"'}])
        # Threads of the dashboard and two more processes (a terminal, Restart Steam).
        code = ("import sys; from frameload.system import shortcuts\n"
                "for i in range(12): shortcuts.upsert_shortcut(sys.argv[1], f'\"/{sys.argv[2]}{i}\"', f'{sys.argv[2]}{i}', '/')")
        others = [subprocess.Popen([sys.executable, "-c", code, self.vdf, name], cwd=ROOT) for name in ("a", "b")]
        threads = [threading.Thread(target=lambda n=n: [shortcuts.upsert_shortcut(self.vdf, f'"/{n}{i}"', f"{n}{i}", "/")
                                                        for i in range(12)]) for n in ("c", "d")]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        for p in others:
            self.assertEqual(p.wait(60), 0)
        self.assertEqual(sorted(self.names()), sorted(["Mine"] + [f"{n}{i}" for n in "abcd" for i in range(12)]))

    def test_what_steam_writes_at_that_moment_is_not_lost(self):
        self.put([{"appid": 5, "appname": "Mine", "Exe": '"/opt/mine"'}])
        real, wrote = shortcuts.vdf_encode, []

        def encode(root):
            if len(wrote) == 1:  # after it was read, before it is written
                self.put([{"appid": 5, "appname": "Mine", "Exe": '"/opt/mine"'}, {"appid": 6, "appname": "New", "Exe": '"/opt/new"'}])
            wrote.append(1)
            return real(root)
        with patch.object(shortcuts, "vdf_encode", encode):
            shortcuts.upsert_shortcut(self.vdf, '"/g/launch.sh"', "Game", "/g")
        self.assertEqual(self.names(), ["Mine", "New", "Game"])

    def test_an_empty_file_is_not_an_empty_list(self):
        self.put([{"appid": 5, "appname": "Mine", "Exe": '"/opt/mine"'}])
        shortcuts.upsert_shortcut(self.vdf, '"/g/launch.sh"', "Game", "/g")  # leaves a backup
        with open(self.vdf, "rb") as f:
            whole = f.read()
        open(self.vdf, "w").close()

        def steam():  # it was only writing it
            time.sleep(0.3)
            with open(self.vdf, "wb") as f:
                f.write(whole)
        t = threading.Thread(target=steam)
        t.start()
        shortcuts.upsert_shortcut(self.vdf, '"/h/launch.sh"', "Two", "/h")
        t.join()
        self.assertEqual(self.names(), ["Mine", "Game", "Two"])

        open(self.vdf, "w").close()  # empty for good: the newest backup counts
        with patch("frameload.system.shortcuts.time.sleep"):
            shortcuts.upsert_shortcut(self.vdf, '"/i/launch.sh"', "Three", "/i")
        self.assertEqual(self.names(), ["Mine", "Three"])
        for name in self.kept("backup"):
            os.remove(os.path.join(os.path.dirname(self.vdf), name))
        open(self.vdf, "w").close()  # and without one, an install must not fail for good
        with patch("frameload.system.shortcuts.time.sleep"):
            shortcuts.upsert_shortcut(self.vdf, '"/i/launch.sh"', "Three", "/i")
        self.assertEqual(self.names(), ["Three"])

    def test_one_damaged_account_does_not_stop_the_others(self):
        self.users("111", "123", "222")
        for user in ("111", "222"):
            self.put([{"appid": 5, "appname": "Mine", "Exe": '"/opt/mine"'}], user)
        damaged = vdf_encode({"shortcuts": {"0": {"appid": 5, "appname": "Mine"}}})[:-9]
        with open(self.vdf, "wb") as f:
            f.write(damaged)
        folder = self.game(self.internal)
        with patch("frameload.system.shortcuts.time.sleep"):
            res = self.register(folder)
            self.assertEqual((res["success"], sorted(res["users"]), list(res["skipped"])), (True, ["111", "222"], ["123"]))
            self.assertEqual(steam_session.status()["damaged_accounts"], ["123"])
            self.assertTrue(StorageManager.move_game(PKG, "ext_SD")["moved"])
            for user in ("111", "222"):
                self.assertEqual(self.entries(user)[1]["Exe"], f'"{self.card()}/{PKG}/launch.sh"')
            gone = Uninstaller.uninstall(PKG)
        self.assertTrue(gone["success"] and gone["steam_shortcut_removed"], gone)
        self.assertIn("still shown in your Steam library (Steam's list of games is damaged)", gone["warning"])
        self.assertEqual((self.names("111"), self.names("222")), (["Mine"], ["Mine"]))
        with open(self.vdf, "rb") as f:
            self.assertEqual(f.read(), damaged)

    def test_lists_that_end_too_early_or_hold_something_unknown_are_damaged(self):
        whole = vdf_encode({"shortcuts": {"0": {"appid": 5, "appname": "Mine"}, "1": {"appid": 6, "appname": "Two"}}})
        for data in (whole[:-2], whole[:-3], whole[:20], whole + b"rest", b"\0shortcuts\0\x05x\0\0\0"):
            with self.subTest(data=data[-12:]), self.assertRaises(VdfError):
                shortcuts._parse(data)
        self.assertEqual(shortcuts._parse(whole[:-1]), shortcuts._parse(whole))  # some tools leave out the last byte

    def test_a_batch_does_not_push_out_the_backup_from_before_it(self):
        self.put([{"appid": 5, "appname": "Mine", "Exe": '"/opt/mine"'}])
        with open(self.vdf, "rb") as f:
            before = f.read()
        clock = [time.time()]
        with patch("frameload.system.shortcuts.time.strftime",
                   lambda form: time_strftime(form, time.localtime(clock[0]))):
            for i in range(12):
                clock[0] += 2
                shortcuts.upsert_shortcut(self.vdf, f'"/{i}"', str(i), "/")
            self.assertEqual((len(self.kept("backup")), len(self.kept("daily"))), (1, 1))
            for name in self.kept("backup") + self.kept("daily"):
                with open(os.path.join(os.path.dirname(self.vdf), name), "rb") as f:
                    self.assertEqual(f.read(), before)
            # On other days, with changes by Steam in between: five states and seven days stay.
            for i in range(20, 30):
                clock[0] += DAY
                shortcuts._left_as.clear()
                shortcuts.upsert_shortcut(self.vdf, f'"/{i}"', str(i), "/")
        self.assertEqual((len(self.kept("backup")), len(self.kept("daily"))), (5, 7))

    def test_nothing_is_written_when_nothing_changes(self):
        folder = self.game(self.internal)
        self.register(folder)
        there = self.kept("backup"), os.stat(self.vdf).st_mtime_ns, os.stat(self.vdf).st_ino
        self.register(folder)
        self.assertEqual((self.kept("backup"), os.stat(self.vdf).st_mtime_ns, os.stat(self.vdf).st_ino), there)


time_strftime = time.strftime


class TestThePlayersTile(SteamCase):
    def setUp(self):
        super().setUp()
        self.folder = self.game(self.internal)
        write(os.path.join(self.folder, "artwork", "icon.png"), "icon")
        write(os.path.join(self.folder, "artwork", "poster.png"), "poster")
        write(os.path.join(self.folder, "artwork", "hero.jpg"), "hero")
        self.grid = os.path.join(os.path.dirname(self.vdf), "grid")

    def edit(self, **fields):
        entry = self.entries()[0]
        for key, value in fields.items():
            entry.pop(key.lower(), None)
            entry[key] = value
        self.put([entry])

    def tile(self):
        self.assertEqual(len(self.entries()), 1)
        return self.entries()[0]

    def test_what_the_player_set_survives_updates_moves_and_restart_steam(self):
        self.register(self.folder)
        ident = self.tile()["appid"]
        chosen = {"AppName": "Beat Saber (mein)", "icon": "/home/deck/Pictures/saber.png", "IsHidden": 1, "AllowOverlay": 0,
                  "LaunchOptions": "X=1 %command%", "LastPlayTime": 1700000000, "ShortcutPath": "keep", "tags": {"0": "Fitness"}}
        self.edit(**chosen)
        here = os.path.join(self.card(), PKG)
        for what in (lambda: self.register(self.folder, "New Title"), steam_session.resync_shortcuts,
                     lambda: StorageManager.move_game(PKG, "ext_SD"), steam_session.resync_shortcuts):
            what()
            tile = self.tile()
            self.assertEqual({k: tile[k] for k in chosen}, chosen)
            self.assertEqual((tile["appid"], "appname" in tile), (ident, False))
        self.assertEqual((tile["Exe"], tile["StartDir"]), (f'"{here}/launch.sh"', here))

    def test_what_is_still_frameloads_changes(self):
        self.register(self.folder)
        self.register(self.folder, "Better Title", is_vr=False)  # installed again as a 2D app, from another catalogue
        tile = self.tile()
        self.assertEqual((tile["appname"], tile["OpenVR"], tile["tags"]), ("Better Title", 0, {"0": "FrameLoad 2D"}))
        # Steam ran meanwhile and wrote its own list back, with the first title.
        self.edit(appname="Game")
        self.register(self.folder, "Better Title")
        self.assertEqual(self.tile()["appname"], "Better Title")
        # The icon follows the artwork folder, which moves with the game.
        StorageManager.move_game(PKG, "ext_SD")
        self.assertEqual(self.tile()["icon"], os.path.join(self.card(), PKG, "artwork", "icon.png"))

    def test_a_tile_of_an_older_version(self):
        # No record of its name: with its first name still, its id says so.
        exe = f'"{self.folder}/launch.sh"'
        self.put([{"appid": shortcut_appid(exe, "Game"), "appname": "Game", "Exe": exe}])
        self.register(self.folder, "New Title")
        self.assertEqual(self.tile()["appname"], "New Title")
        os.remove(steam_session.STATE_FILE)
        self.edit(appname="Mine")
        self.register(self.folder, "New Title")
        self.assertEqual(self.tile()["appname"], "Mine")

    def pictures(self):
        return {n: read(os.path.join(self.grid, n)) for n in sorted(os.listdir(self.grid))}

    def test_pictures_the_player_chose_stay(self):
        ident = self.register(self.folder)["users"]["123"]["appid"]
        self.assertEqual(self.pictures(), {f"{ident}_hero.jpg": "hero", f"{ident}_icon.png": "icon", f"{ident}p.png": "poster"})
        write(os.path.join(self.grid, f"{ident}.json"), "logo position")
        os.remove(os.path.join(self.grid, f"{ident}p.png"))
        write(os.path.join(self.grid, f"{ident}p.jpg"), "SteamGridDB poster")
        write(os.path.join(self.grid, f"{ident}.png"), "a banner of the player's")
        for name in ("poster.png", "banner.png"):
            write(os.path.join(self.folder, "artwork", name), "redrawn")
        os.remove(os.path.join(self.folder, "artwork", "hero.jpg"))
        write(os.path.join(self.folder, "artwork", "hero.png"), "redrawn hero")
        for _ in range(2):
            shortcuts.refresh_grid_artwork(os.path.join(self.folder, "launch.sh"), os.path.join(self.folder, "artwork"))
            steam_session.resync_shortcuts()
            self.assertEqual(self.pictures(), {
                f"{ident}.json": "logo position", f"{ident}.png": "a banner of the player's", f"{ident}_hero.png": "redrawn hero",
                f"{ident}_icon.png": "icon", f"{ident}p.jpg": "SteamGridDB poster"})
        Uninstaller.uninstall(PKG)
        self.assertEqual(self.pictures(), {})
        self.assertEqual(shortcuts._own_pictures(), {})

    def test_pictures_an_older_version_gave_steam_are_known_by_what_is_in_them(self):
        exe = f'"{self.folder}/launch.sh"'
        self.put([{"appid": 3000000001, "appname": "Game", "Exe": exe}])
        write(os.path.join(self.grid, "3000000001p.png"), "poster")
        write(os.path.join(self.grid, "3000000001_hero.jpg"), "somebody's hero")
        shortcuts.know_own_pictures(InstalledManager.list_installed())
        for name in ("poster.png", "hero.jpg"):
            write(os.path.join(self.folder, "artwork", name), "redrawn")
        shortcuts.refresh_grid_artwork(os.path.join(self.folder, "launch.sh"), os.path.join(self.folder, "artwork"))
        self.assertEqual({k: v for k, v in self.pictures().items() if "icon" not in k},
                         {"3000000001_hero.jpg": "somebody's hero", "3000000001p.png": "redrawn"})


class TestSteamWritesItsListBack(SteamCase):
    """Steam reads the list when it starts and writes that one back, with its own changes, when it exits."""

    def start(self, ago=0.0):
        """Steam starts: what it reads is what it writes later. ago: seconds since then."""
        with open(self.vdf, "rb") as f:
            self.loaded = f.read()
        self.started = time.time() - ago
        self.running = patch.object(steam_session, "steam_started_at", side_effect=lambda: self.started)
        self.running.start()
        self.addCleanup(lambda: self.running and self.running.stop())
        with contextlib.suppress(FileNotFoundError):  # everything written down until now is older
            data = json.loads(read(steam_session.STATE_FILE))
            for entry in [*data.values(), *data.get(steam_session.GONE, {}).values()]:
                for key in ("time", "first"):
                    if key in entry:
                        entry[key] -= ago + 1
            write(steam_session.STATE_FILE, json.dumps(data))

    def exit(self):
        with open(self.vdf, "wb") as f:
            f.write(self.loaded)
        self.running.stop()
        self.running = None

    def installed(self, title="Game"):
        folder = self.game(self.internal, title=title)
        self.register(folder, title)
        entry = self.entries()[0]
        entry.update(LastPlayTime=1700000000, LaunchOptions="mine")
        self.put([entry, {"appid": 5, "appname": "Mine", "Exe": '"/opt/mine"'}])
        self.start(ago=100)
        return folder, entry["appid"]

    def test_a_moved_game_keeps_its_tile(self):
        folder, ident = self.installed()
        StorageManager.move_game(PKG, "ext_SD")
        new = os.path.join(self.card(), PKG, "launch.sh")
        self.assertEqual(steam_session.status()["pending"], ["Game"])
        self.assertTrue(steam_session.is_pending(new))  # Steam would start the old folder
        self.exit()
        self.assertEqual(self.tiles()[0], (f"{folder}/launch.sh", ident))  # the old tile is back
        shutil.move(os.path.join(self.media, "SD"), os.path.join(self.tmp, "out"))  # also with its card out
        steam_session.resync_shortcuts()
        self.assertEqual(self.tiles(), [(new, ident), ("/opt/mine", 5)])
        self.assertEqual(self.entries()[0]["LastPlayTime"], 1700000000)
        self.start()
        self.assertFalse(steam_session.status()["restart_needed"])
        self.assertEqual(json.loads(read(steam_session.STATE_FILE))[steam_session.GONE], {})  # over and done with

    def test_moved_twice_and_back(self):
        folder, ident = self.installed()
        StorageManager.move_game(PKG, "ext_SD")
        os.makedirs(os.path.join(self.media, "USB"))
        StorageManager.move_game(PKG, "ext_USB")
        self.exit()
        steam_session.resync_shortcuts()
        self.assertEqual(self.tiles(), [(f"{self.card('USB')}/{PKG}/launch.sh", ident), ("/opt/mine", 5)])
        self.start(ago=50)
        StorageManager.move_game(PKG, "internal")
        self.exit()
        steam_session.resync_shortcuts()
        self.assertEqual(self.tiles(), [(f"{folder}/launch.sh", ident), ("/opt/mine", 5)])

    def test_a_move_back_that_is_cut_off(self):
        class Dead(BaseException):
            pass
        self.other_drive()
        for step in (shortcuts, "move_shortcut"), (shortcuts, "register_game_in_steam"), (StorageManager, "_write_record"):
            folder = self.game(self.internal)
            self.shortcut(folder)
            StorageManager.move_game(PKG, "ext_SD")  # Steam still has to read this one
            with patch.object(*step, side_effect=Dead()), self.assertRaises(Dead):
                StorageManager.move_game(PKG, "internal")
            for _ in range(2):  # FrameLoad starts again, and a minute later
                StorageManager.repair_returned_games()
                steam_session.settle()
            self.assertEqual((self.tiles(), InstalledManager.get_game(PKG)["anchor"]),
                             ([(os.path.join(folder, "launch.sh"), 77)], folder), step[1])
            shutil.rmtree(folder)

    def test_an_uninstalled_game_does_not_come_back(self):
        folder, ident = self.installed()
        Uninstaller.uninstall(PKG)
        self.assertEqual(self.names(), ["Mine"])
        with patch.object(steam_session, "can_restart", return_value=True):
            status = steam_session.status()
        self.assertEqual((status["removed"], status["pending"], status["restart_needed"], status["can_restart"]),
                         (["Game"], [], True, True))
        self.exit()
        self.assertEqual(self.names(), ["Game", "Mine"])
        self.start()  # the player restarted Steam without FrameLoad: the dead tile is there again
        self.assertEqual(steam_session.status()["removed"], ["Game"])
        self.exit()
        steam_session.settle()
        self.assertEqual(self.names(), ["Mine"])
        os.remove(steam_session.STATE_FILE)  # one installed before FrameLoad kept such records
        self.game(self.internal)
        self.put([{"appid": 9, "appname": "Old one", "Exe": f'"{folder}/launch.sh"'}])
        self.start(ago=100)
        Uninstaller.uninstall(PKG)
        self.assertEqual(steam_session.status()["removed"], ["Old one"])
        self.exit()
        steam_session.settle()
        steam_session.settle()
        self.assertEqual([e["title"] for e in json.loads(read(steam_session.STATE_FILE))[steam_session.GONE].values()], ["Old one"])

    def test_a_game_steam_never_knew_needs_no_restart_when_it_goes(self):
        self.put([])
        self.start(ago=100)
        self.register(self.game(self.internal))
        self.assertTrue(steam_session.status()["restart_needed"])
        Uninstaller.uninstall(PKG)
        self.assertFalse(steam_session.status()["restart_needed"])

    def test_uninstalling_a_copy_leaves_the_tile_and_asks_for_nothing(self):
        folder, ident = self.installed()
        shutil.copytree(folder, os.path.join(self.card(), PKG))
        res = Uninstaller.uninstall(PKG, device_id="ext_SD")
        self.assertIn("Only the copy", res["warning"])
        self.assertEqual(self.tiles()[0], (f"{folder}/launch.sh", ident))
        self.assertFalse(steam_session.status()["restart_needed"])

    def test_a_game_that_was_moved_and_then_uninstalled(self):
        self.installed()
        StorageManager.move_game(PKG, "ext_SD")
        Uninstaller.uninstall(PKG)
        self.exit()
        steam_session.resync_shortcuts()
        self.assertEqual(self.names(), ["Mine"])

    def test_a_game_that_was_installed_again_keeps_its_tile(self):
        folder, _ = self.installed()
        Uninstaller.uninstall(PKG)
        self.register(self.game(self.internal))
        self.exit()
        steam_session.resync_shortcuts()
        self.assertEqual([t[0] for t in self.tiles()], [f"{folder}/launch.sh", "/opt/mine"])

    def test_play_after_steam_brought_the_old_tile_back(self):
        folder, ident = self.installed()
        StorageManager.move_game(PKG, "ext_SD")
        self.exit()
        self.start()
        self.assertEqual(steam_session.status()["pending"], ["Game"])
        starts = []
        with patch("frameload.system.steamos.is_steam_running", return_value=True), \
                patch("frameload.manager.launcher.subprocess.Popen", lambda cmd, **_: starts.append(cmd[0])), \
                patch.object(shortcuts, "get_active_steam_user", return_value="123"):
            for _ in range(2):
                self.assertFalse(GameLauncher.launch(PKG)["launched_via_steam"])
        self.assertEqual(starts, ["bash", "bash"])  # never through Steam, which has the old folder
        self.assertEqual(self.tiles(), [(f"{self.card()}/{PKG}/launch.sh", ident), ("/opt/mine", 5)])  # one tile, the old id

    def test_of_two_tiles_the_one_used_last_stays(self):
        old, new = "/a/launch.sh", "/b/launch.sh"
        for played, stays in (((9, 0), 1), ((9, 9), 1), ((9, 20), 2)):
            self.put([{"appid": 1, "Exe": f'"{old}"', "LastPlayTime": played[0]}, {"appid": 5, "Exe": '"/opt/mine"'},
                      {"appid": 2, "Exe": f'"{new}"', "LastPlayTime": played[1]}])
            self.assertTrue(shortcuts.move_shortcut(old, new, "/b"))
            self.assertEqual(sorted(self.tiles()), sorted([(new, stays), ("/opt/mine", 5)]))

    def test_only_what_was_written_down_is_removed(self):
        # A card is out: every launcher on it is missing, and its tiles stay.
        self.put([{"appid": 7, "appname": "On a card", "Exe": '"/run/media/deck/SD/quest-frame/com.x/launch.sh"'},
                  {"appid": 5, "appname": "Mine", "Exe": '"/opt/mine"'}])
        steam_session.resync_shortcuts()
        steam_session.settle()
        self.assertEqual(self.names(), ["On a card", "Mine"])

    def test_the_record_of_an_older_version_and_for_one(self):
        write(steam_session.STATE_FILE, json.dumps({"/x/launch.sh": {"title": "X", "time": 5.0, "first": 5.0}}))
        self.assertEqual(steam_session.titles_of("/x/launch.sh"), ["X"])
        steam_session.note_removed("/x/launch.sh")
        steam_session.note_written("/y/launch.sh", "Y")
        # v1.6.1 goes through every entry like this.
        for entry in json.loads(read(steam_session.STATE_FILE)).values():
            self.assertIsInstance(entry.get("first", entry.get("time", 0)), (int, float))


class TestTheGamesId(SteamCase):
    def test_an_update_without_a_tile_keeps_it(self):
        """The account that is used lost the tile (Steam wrote its older list back), another one has it."""
        from axml_builder import manifest, write_apk
        from frameload.installer.lepton_quest import LeptonInstaller
        self.users("123", "456")
        folder = self.game(self.internal)
        self.shortcut(folder)
        os.makedirs(os.path.dirname(self.list("456")))
        shutil.copy(self.vdf, self.list("456"))
        self.put([], "123")
        apk = write_apk(os.path.join(self.tmp, "new.apk"), manifest(PKG, version_code=2), libs=["libmain.so"])
        with patch.object(shortcuts, "get_active_steam_user", return_value="123"):
            self.assertEqual(LeptonInstaller.install_quest_game(PKG, "Another Name", apk)["appid"], 77)
        self.assertEqual([[e["appid"] for e in self.entries(u)] for u in ("123", "456")], [[77], [77]])
        self.assertIn("SteamAppId=77\n", read(os.path.join(folder, "launch.sh")))

    def test_the_launcher_has_the_id_the_record_has(self):
        """The game's container is named after the launcher's id: with another one in the record FrameLoad would not see
        that the game runs."""
        for i, more in enumerate(({"installed_by": "frameport"}, {"kind": "pcvr"}, {})):
            pkg = f"com.studio.game{i}"
            folder = self.game(self.internal, pkg, **more)
            write(os.path.join(folder, "launch.sh"), f"#!/bin/bash\napp_dir={folder}\nexport SteamAppId=77\nexport X=771\n")
            self.put([{"appid": 99, "appname": "Game", "Exe": f'"{folder}/launch.sh"'}])
            StorageManager.move_game(pkg, "ext_SD")
            launcher = read(os.path.join(self.card(), pkg, "launch.sh"))
            self.assertEqual((InstalledManager.get_game(pkg)["appid"], "export SteamAppId=99\n" in launcher), (99, True), more)
            self.assertEqual("export X=771\n" in launcher, bool(more))  # nothing else of it changes
        for i, (line, stays, appid) in enumerate((('export SteamAppId="77"', 'export SteamAppId="99"', 99),
                                                  ("id=77; export SteamAppId=$id", "id=77; export SteamAppId=$id", 77),
                                                  ("export SteamAppId=99", "export SteamAppId=99", 99))):
            pkg = f"com.studio.port{i}"
            folder = self.game(self.internal, pkg, installed_by="frameport")
            write(os.path.join(folder, "launch.sh"), f"#!/bin/bash\napp_dir={folder}\n{line}\n")
            self.put([{"appid": 99, "appname": "Game", "Exe": f'"{folder}/launch.sh"'}])
            StorageManager.move_game(pkg, "ext_SD")
            self.assertEqual((InstalledManager.get_game(pkg)["appid"], read(os.path.join(self.card(), pkg, "launch.sh")).splitlines()[2]),
                             (appid, stays))


class TestAnUninstallThatIsCutOff(SteamCase):
    def test_on_a_full_drive_the_tile_goes_too(self):
        folder = self.game(self.internal)
        self.shortcut(folder)
        real = shortcuts.write_file

        def full(path, data):
            if any(PKG in name for name in os.listdir(self.internal)):
                raise OSError(28, "No space left on device")
            real(path, data)
        with patch.object(shortcuts, "write_file", full):
            res = Uninstaller.uninstall(PKG)
        self.assertEqual((res["success"], res["warning"], res["steam_shortcut_removed"], self.entries()), (True, "", True, []))

    def test_it_is_finished_at_the_next_start(self):
        for moment, name in ((0, "frameload.manager.uninstaller.unregister_game_from_steam"),
                             (1, "frameload.system.fsutil.remove_tree")):
            with self.subTest(moment=moment):
                folder = self.game(self.card())
                self.register(folder)
                with patch(name, side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                    Uninstaller.uninstall(PKG)
                self.assertIsNone(InstalledManager.get_game(PKG))  # half a game is no game
                self.assertEqual([n.split("~")[0] for n in self.names(self.card())], [f".removing-{PKG}"])
                self.assertEqual(Uninstaller.finish_uninstalls(), [PKG])
                self.assertEqual((self.names(self.card()), self.names()), ([], []))

    def test_a_game_that_is_back_keeps_its_tile(self):
        folder = self.game(self.internal)
        write(os.path.join(self.internal, f".removing-{PKG}~0123abcd", "lepton-data", "x"))
        write(os.path.join(self.internal, ".removing-mine", "x"))
        self.register(folder)
        self.assertEqual(Uninstaller.finish_uninstalls(), [PKG])
        self.assertEqual((self.names(self.internal), self.names()), ([".removing-mine", PKG], ["Game"]))

    def test_what_a_move_left_goes_at_the_start(self):
        folder = self.game(self.internal)
        for name in (f".moving-{PKG}~0123abcd", f".moved-{PKG}~0123abcd", f".kept-{PKG}~0123abcd", f".moving-{PKG}"):
            write(os.path.join(self.card(), name, "lepton-data", "save.dat"))
        started, done = threading.Event(), threading.Event()

        def move():  # in a terminal, say: what it has copied so far is not a rest
            with fsutil.game_change(PKG, "moved"):
                started.set()
                done.wait(20)
        t = threading.Thread(target=move)
        t.start()
        started.wait(20)
        Uninstaller.finish_uninstalls()
        self.assertEqual(len(os.listdir(self.card())), 4)
        done.set()
        t.join()
        Uninstaller.finish_uninstalls()
        # The rest of the original goes with the next move only: up to v1.6.1 nobody asked the drive for the copy first.
        self.assertEqual(self.names(self.card()), [f".kept-{PKG}~0123abcd", f".moved-{PKG}~0123abcd", f".moving-{PKG}"])
        self.assertTrue(os.path.isdir(folder))

    def test_what_a_move_left_stays_when_the_game_is_gone(self):
        copy = write(os.path.join(self.card(), f".moving-{PKG}~0123abcd", "lepton-data", "save.dat"), "level 9")
        Uninstaller.finish_uninstalls()  # the headset was reset before the card came back
        self.assertEqual(read(copy), "level 9")
        # Only another copy of the game is here, and the card with the game itself is out.
        self.game(self.internal, anchor="/run/media/deck/OUT/quest-frame/" + PKG, base="/run/media/deck/OUT/quest-frame/" + PKG)
        Uninstaller.finish_uninstalls()
        self.assertEqual(read(copy), "level 9")

    def test_files_that_cannot_be_deleted_yet(self):
        self.game(self.internal)
        with patch("frameload.system.fsutil.remove_tree", return_value=False):
            res = Uninstaller.uninstall(PKG)
        self.assertTrue(res["success"])
        self.assertIn("could not be deleted yet", res["warning"])
        self.assertEqual(InstalledManager.list_installed(), [])
        Uninstaller.finish_uninstalls()
        self.assertEqual(self.names(self.internal), [])

    def test_a_card_that_cannot_be_written_keeps_the_game(self):
        folder = self.game(self.card())
        self.register(folder)
        with patch("frameload.system.fsutil.os.replace", side_effect=OSError(30, "Read-only file system")):
            res = Uninstaller.uninstall(PKG)
        self.assertFalse(res["success"])
        self.assertIn("was not uninstalled", res["error"])
        self.assertEqual(self.names(), ["Game"])
        self.assertEqual(read(self.save_of(self.card())), "level 9")


if __name__ == "__main__":
    unittest.main()
