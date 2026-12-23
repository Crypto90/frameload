"""Windows and Linux programs: what is unpacked and started, which app it is, its launcher, and closing it."""
from __future__ import annotations
import tests  # noqa: F401 - first: a throwaway home folder and no network

import glob
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
import unittest
import zipfile
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from test_placing import CARD, INTERNAL, LibraryCase, read, write  # noqa: E402

from frameload import server  # noqa: E402
from frameload.installer import placing, programs  # noqa: E402
from frameload.installer.linux_native import LinuxNativeInstaller  # noqa: E402
from frameload.installer.package_loader import PackageLoader  # noqa: E402
from frameload.installer.windows_proton import WindowsProtonInstaller  # noqa: E402
from frameload.manager import launchlog, sessions  # noqa: E402
from frameload.manager.installed import InstalledManager  # noqa: E402
from frameload.manager.launcher import GameLauncher  # noqa: E402
from frameload.manager.storage import StorageManager  # noqa: E402
from frameload.manager.uninstaller import Uninstaller  # noqa: E402
from frameload.system import steam_session  # noqa: E402

ARM, PC = 0xB7, 0x3E
SCRIPT = "#!/bin/bash\n"
# Every one of these did something in the launcher when a file had it in its name.
AWKWARD = ('a"b', "it's", "$(touch HACKED)", "`touch HACKED`", "$HOME", "a\nb", "-rf", "two  spaces", "a;touch HACKED", "ä 日本",
           "back\\slash", "{x}", "%s")


def elf(machine, size=64):
    header = bytearray(max(size, 64))
    header[:6] = b"\x7fELF\x02\x01"
    header[16:20] = (2).to_bytes(2, "little") + machine.to_bytes(2, "little")
    return bytes(header)


def pack(path, files, unix=True):
    """A ZIP. files: name -> content, or (content, mode)."""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            content, mode = content if isinstance(content, tuple) else (content, 0o644)
            info = zipfile.ZipInfo("x")
            info.filename = name  # as it is, backslashes too
            info.create_system = 3 if unix else 0
            info.external_attr = ((mode if mode > 0o777 else 0o100000 | mode) << 16) if unix else 0
            archive.writestr(info, content)
    return path


class ProgramCase(LibraryCase):
    def setUp(self):
        super().setUp()
        cache = os.path.join(self.tmp, "cache")
        os.makedirs(cache)
        self.patch("frameload.installer.package_loader.CACHE_DIR", cache)
        self.source = os.path.join(self.tmp, "source")
        os.makedirs(self.source)

    def tearDown(self):
        self.assertEqual(os.listdir(os.path.join(self.tmp, "cache")), [])  # nothing unpacked stays

    def put(self, *path, data="x"):
        return write(os.path.join(self.source, *path), data)

    def install(self, path, **kwargs):
        return PackageLoader.install_source(path, **kwargs)

    def app(self, package, *parts):
        return os.path.join(self.libraries[INTERNAL], package, *parts)


class TestZipFiles(ProgramCase):
    def test_a_windows_zip_is_unpacked_and_its_program_started(self):
        path = pack(os.path.join(self.source, "Cool-Game_v1.zip"), {
            "CoolGame/CoolGame.exe": "MZ small", "CoolGame/CoolGame_Data/level0": "level",
            "CoolGame/_CommonRedist/vcredist/vc_redist.x64.exe": "MZ" * 500, "CoolGame/openxr_loader.dll": "MZ"})
        seen = PackageLoader.inspect_source(path)
        self.assertEqual((seen["source_type"], seen["runtime"], seen["is_vr"]), ("archive_windows", "proton", True))
        self.assertEqual(seen["program"], "CoolGame/CoolGame.exe")
        res = self.install(path)
        self.assertEqual((res["package"], res["title"], res["program"]),
                         (seen["package_name"], "Cool Game v1", "CoolGame/CoolGame.exe"))
        self.assertEqual(res["package"], "win.cool_game_v1")
        self.assertEqual(read(self.app(res["package"], "app", "CoolGame", "CoolGame_Data", "level0")), b"level")
        self.assertIn("CoolGame/CoolGame.exe", read(self.app(res["package"], "launch.sh")).decode())
        # The same ZIP again updates it, also after a new download in its place.
        pack(path, {"CoolGame/CoolGame.exe": "MZ new"})
        self.assertEqual(self.install(path)["package"], res["package"])
        self.assertEqual(read(self.app(res["package"], "app", "CoolGame", "CoolGame.exe")), b"MZ new")

    def test_a_linux_zip_keeps_what_can_be_started(self):
        path = pack(os.path.join(self.source, "Tool.zip"), {
            "Tool/LICENSE": "MIT", "Tool/README": ("text", 0o755), "Tool/tool": (elf(ARM), 0o755), "Tool/helper": (SCRIPT, 0o4755),
            "Tool/lib/libz.so.1": elf(ARM), "Tool/lib/libz.so": ("libz.so.1", 0o120777),
            "Tool/etc": ("/etc/passwd", 0o120777), "Tool/up": ("../../../secret", 0o120777)})
        res = self.install(path)
        self.assertEqual((res["package"], res["program"]), ("linux.tool", "Tool/tool"))
        folder = self.app("linux.tool", "bin", "Tool")
        self.assertEqual(sorted(os.listdir(folder)), ["LICENSE", "README", "helper", "lib", "tool"])  # no link out of it
        self.assertEqual(read(os.path.join(folder, "lib", "libz.so")), elf(ARM))
        self.assertFalse(any(os.path.islink(p) for p in glob.glob(folder + "/**", recursive=True)))
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(folder, "helper")).st_mode), 0o755)
        self.assertFalse(os.access(os.path.join(folder, "LICENSE"), os.X_OK))

    def test_a_zip_made_by_a_windows_tool(self):
        path = pack(os.path.join(self.source, "Old.zip"), {"Old\\bin\\Old.exe": "MZ", "Old\\data.pak": "pak"}, unix=False)
        res = self.install(path)
        self.assertEqual(res["program"], "Old/bin/Old.exe")
        self.assertEqual(read(self.app("win.old", "app", "Old", "data.pak")), b"pak")

        # Some write the folders too, with a \\ at the end.
        path = pack(os.path.join(self.source, "Dirs.zip"), {"Dirs\\": "", "Dirs\\Dirs.exe": "MZ", "Dirs\\saves\\": ""}, unix=False)
        self.assertEqual([p["path"] for p in PackageLoader.inspect_source(path)["programs"]], ["Dirs/Dirs.exe"])
        self.assertEqual(self.install(path)["program"], "Dirs/Dirs.exe")
        self.assertTrue(os.path.isdir(self.app("win.dirs", "app", "Dirs", "saves")))

    def test_nothing_lands_outside_and_the_player_is_told_why(self):
        for name in ("../evil.exe", "a/../../evil.exe", "/evil.exe", "..\\evil.exe", "C:\\evil.exe"):
            path = pack(os.path.join(self.source, "Bad.zip"), {"Good.exe": "MZ", name: "MZ"}, unix=False)
            with self.assertRaisesRegex(ValueError, "belongs outside its own folder"):
                self.install(path)
        self.assertEqual(glob.glob(self.tmp + "/**/evil.exe", recursive=True), [])

        path = pack(os.path.join(self.source, "Big.zip"), {"Game.exe": "MZ" * 100})
        free = shutil.disk_usage(self.tmp)
        with patch.object(programs.shutil, "disk_usage", lambda path: free._replace(free=1000)), \
                self.assertRaisesRegex(OSError, "Not enough free space on the internal storage to unpack Big.zip"):
            self.install(path)

        path = pack(os.path.join(self.source, "Secret.zip"), {"Game.exe": "MZ"})
        data = bytearray(read(path))
        data[data.index(b"PK\x01\x02") + 8] |= 1  # says that it is encrypted
        write(path, bytes(data))
        with self.assertRaisesRegex(ValueError, "has a password"):
            self.install(path)
        with self.assertRaisesRegex(ValueError, "damaged or incomplete"):
            self.install(write(os.path.join(self.source, "Half.zip"), read(path)[:20]))
        with self.assertRaisesRegex(FileNotFoundError, "No installable APK, EXE, or Linux"):
            self.install(pack(os.path.join(self.source, "Text.zip"), {"LICENSE": ("MIT", 0o755)}))
        self.assertEqual(os.listdir(self.libraries[INTERNAL]), [])


class TestWhichProgram(ProgramCase):
    def best(self, *files):
        shutil.rmtree(self.source)
        for name, size in files:
            self.put(*name.split("/"), data="M" * size)
        return WindowsProtonInstaller.inspect_windows_source(self.source)["program"]

    def test_the_game_wins_over_the_tools_beside_it(self):
        self.assertEqual(self.best(("Game.exe", 5), ("Game_Data/x", 1), ("Editor.exe", 90)), "Game.exe")
        self.assertEqual(self.best(("Game.exe", 5), ("_CommonRedist/oalinst.exe", 90), ("Redist/a.exe", 80), ("dxwebsetup.exe", 99),
                                   ("DirectX/b.exe", 99), ("UnityCrashHandler64.exe", 70), ("tools/pack.exe", 60)), "Game.exe")
        self.assertEqual(self.best(("Game.exe", 5), ("Game/Binaries/Win64/Game-Win64-Shipping.exe", 50),
                                   ("Engine/Extras/Redist/en-us/UE4PrereqSetup_x64.exe", 90)),
                         "Game/Binaries/Win64/Game-Win64-Shipping.exe")
        self.assertEqual(self.best(("small.exe", 5), ("large.exe", 9)), "large.exe")
        self.assertEqual(self.best(("setup.exe", 5)), "setup.exe")  # there is no other
        self.assertEqual(self.best(("__MACOSX/._Game.exe", 90), ("Game.exe", 5)), "Game.exe")

    def test_the_player_can_choose_and_an_update_keeps_the_choice(self):
        self.put("Game", "Game.exe", data="MZ" * 9)
        self.put("Game", "bin", "Other.exe", data="MZ")
        folder = os.path.join(self.source, "Game")
        seen = PackageLoader.inspect_source(folder)
        self.assertEqual([p["path"] for p in seen["programs"]], ["Game.exe", "bin/Other.exe"])
        self.assertEqual(self.install(folder)["program"], "Game.exe")
        self.assertEqual(self.install(folder, program="bin/Other.exe")["program"], "bin/Other.exe")
        self.assertEqual(PackageLoader.inspect_source(folder)["program"], "bin/Other.exe")
        self.assertEqual(self.install(folder)["program"], "bin/Other.exe")
        self.assertEqual(os.listdir(self.libraries[INTERNAL]), ["win.game"])
        for bad in ("../x.exe", "/bin/sh", "Missing.exe"):
            with self.assertRaisesRegex(ValueError, "is not a program in Game"):
                self.install(folder, program=bad)

    def test_an_installed_app_goes_on_with_its_program_unless_that_is_only_a_tool(self):
        self.put("Game", "Game.exe", data="MZ")
        self.put("Game", "deep", "bin", "Real.exe", data="MZ" * 9)
        self.put("Game", "Redist", "vcredist_x64.exe", data="MZ" * 99)
        folder = os.path.join(self.source, "Game")
        self.install(folder)
        record = self.app("win.game", "deployment.json")
        for used, wanted in (("deep/bin/Real.exe", "deep/bin/Real.exe"), ("Redist/vcredist_x64.exe", "Game.exe")):
            write(record, json.dumps({**json.loads(read(record)), "primary_exe": used}))
            self.assertEqual(self.install(folder)["program"], wanted)

    def test_linux_folders_start_a_program_for_this_processor(self):
        def best(**files):
            shutil.rmtree(self.source)
            for name, data in files.items():
                os.chmod(self.put("MyTool-linux", *name.replace("__", ".").split("/"), data=data), 0o755)
            seen = LinuxNativeInstaller.inspect_linux_source(os.path.join(self.source, "MyTool-linux"))
            return seen["program"], bool(seen["compat"])

        self.assertEqual(best(**{"AUTHORS": "x", "mytool": elf(ARM), "aaa": elf(PC), "bbb": elf(ARM), "lib/x__so": elf(ARM)}),
                         ("mytool", False))
        self.assertEqual(best(**{"readme__md": "x", "start__sh": SCRIPT, "bin/run": elf(ARM)}), ("start.sh", False))
        self.assertEqual(best(**{"__git/hooks/pre-commit": SCRIPT, "uninstall__sh": SCRIPT, "tool": elf(ARM)}), ("tool", False))
        self.assertEqual(best(**{"mytool__x86_64": elf(PC)}), ("mytool.x86_64", True))
        self.assertEqual(best(**{"start__sh": SCRIPT, "bin/run": elf(PC)}), ("start.sh", True))
        with self.assertRaises(FileNotFoundError):
            best(LICENSE="text")

    def test_a_pipe_in_a_folder_is_not_read(self):
        self.put("Piped", "tool", data=elf(ARM))
        os.mkfifo(os.path.join(self.source, "Piped", "socket"), 0o755)
        seen = []
        look = threading.Thread(target=lambda: seen.append(PackageLoader.inspect_source(os.path.join(self.source, "Piped"))),
                                daemon=True)
        look.start()
        look.join(5)
        self.assertEqual([p["path"] for p in seen[0]["programs"]] if seen else "it waits for the pipe", ["tool"])

    def test_a_program_for_another_processor_is_named_before_and_after_the_install(self):
        path = self.put("Thing.AppImage", data=elf(PC))
        compat = PackageLoader.inspect_source(path)["compat"]
        self.assertIn("PC processors (x86-64)", compat["issues"][0]["message"])
        self.install(path)
        self.assertEqual(InstalledManager.get_game("linux.thing")["compat"], compat)
        self.assertEqual(PackageLoader.inspect_source(self.put("Other.AppImage", data=elf(ARM)))["compat"], {})


class TestWholeFolder(ProgramCase):
    def folder_of(self, *path):
        return os.path.relpath(programs.program_folder(os.path.join(self.source, *path)), self.source)

    def test_only_sure_signs_ask_for_the_folder(self):
        for name in ("Unity/Game.exe", "Unity/Game_Data/x", "Godot/Game.exe", "Godot/Game.pck", "Dlls/Game.exe", "Dlls/SDL2.dll",
                     "Epic/Hero.exe", "Epic/Engine/x", "Epic/Hero/Binaries/Win64/Hero-Win64-Shipping.exe",
                     "Valve/game/bin/win64/hl.exe", "Valve/game/bin/win64/tier0.dll", "Alone/Tool.exe", "Alone/Notes_Data/x",
                     "Downloads/Tool.exe", "Downloads/stray.dll"):
            self.put(*name.split("/"))
        self.assertEqual(self.folder_of("Unity", "Game.exe"), "Unity")
        self.assertEqual(self.folder_of("Godot", "Game.exe"), "Godot")
        self.assertEqual(self.folder_of("Dlls", "Game.exe"), "Dlls")
        self.assertEqual(self.folder_of("Epic", "Hero.exe"), "Epic")
        self.assertEqual(self.folder_of("Epic", "Hero", "Binaries", "Win64", "Hero-Win64-Shipping.exe"), "Epic")
        self.assertEqual(self.folder_of("Valve", "game", "bin", "win64", "hl.exe"), "Valve/game")
        for alone in (("Alone", "Tool.exe"), ("Downloads", "Tool.exe")):
            self.assertEqual(programs.program_folder(os.path.join(self.source, *alone)), "")
        with patch.object(programs, "HOME", os.path.join(self.source, "Dlls", "user")):
            self.assertEqual(programs.program_folder(os.path.join(self.source, "Dlls", "Game.exe")), "")

    def test_the_exe_is_installed_with_its_folder_or_alone(self):
        exe = self.put("Pack", "Game.exe", data="MZ")
        self.put("Pack", "Game_Data", "level0", data="level")
        self.put("Pack", "openvr_api.dll")
        seen = PackageLoader.inspect_source(exe)
        self.assertEqual((seen["program_folder"], seen["program_folder_bytes"], seen["whole_folder"], seen["size_bytes"]),
                         (os.path.join(self.source, "Pack"), 8, True, 8))
        self.assertTrue(seen["is_vr"])
        self.assertEqual(self.install(exe)["package"], "win.game")
        self.assertEqual(read(self.app("win.game", "app", "Game_Data", "level0")), b"level")
        self.assertEqual(self.install(exe)["package"], "win.game")
        shutil.rmtree(self.app("win.game"))
        self.install(exe, whole_folder=False)
        self.assertEqual(os.listdir(self.app("win.game", "app")), ["Game.exe"])


class TestSameName(ProgramCase):
    def setUp(self):
        super().setUp()
        self.one = self.put("one", "Game.exe", data="MZ one")
        self.two = self.put("two", "Game.exe", data="MZ two")
        self.assertEqual(self.install(self.one, title="Halo")["package"], "win.game")
        write(self.app("win.game", "pfx", "save.dat"), "level 9")

    def test_another_program_of_the_same_name_asks_first(self):
        before = read(self.app("win.game", "deployment.json"))
        self.assertEqual(PackageLoader.inspect_source(self.two)["same_name"],
                         [{"package": "win.game", "title": "Halo", "device_name": "Internal Storage"}])
        with self.assertRaisesRegex(programs.SameName, r"Halo \(win\.game\)") as asked:
            self.install(self.two)
        self.assertEqual([app["package"] for app in asked.exception.choices], ["win.game"])
        self.assertEqual(read(self.app("win.game", "deployment.json")), before)

        res = self.install(self.two, title="Doom", replaces="")
        self.assertEqual((res["package"], res["title"]), ("win.game_2", "Doom"))
        self.assertEqual(read(self.app("win.game", "app", "Game.exe")), b"MZ one")
        self.assertEqual(os.listdir(self.app("win.game_2", "pfx")), [])
        # From now on each of them is known.
        self.assertEqual(PackageLoader.inspect_source(self.two)["title"], "Doom")
        self.assertEqual(self.install(self.two)["package"], "win.game_2")
        self.assertEqual(self.install(self.one)["package"], "win.game")

    def test_folders_and_zips_of_the_same_name_ask_too(self):
        for place in ("a", "b"):
            self.put(place, "Windows", "Game.exe", data="MZ the same engine")
            pack(self.put(place, "Demo.zip"), {"Game.exe": "MZ the same engine"})
        for name in ("Windows", "Demo.zip"):
            first = self.install(os.path.join(self.source, "a", name))["package"]
            with self.assertRaises(programs.SameName):
                self.install(os.path.join(self.source, "b", name))
            self.assertEqual(self.install(os.path.join(self.source, "b", name), replaces="")["package"], first + "_2")
            self.assertEqual(self.install(os.path.join(self.source, "a", name))["package"], first)

    def test_a_program_on_a_card_that_is_out_keeps_its_id(self):
        on_card = os.path.join(self.libraries[CARD], "win.game")
        shutil.move(self.app("win.game"), on_card)
        steam_session.note_written(os.path.join(on_card, "launch.sh"), "Halo")
        card = os.path.dirname(self.libraries[CARD])
        os.rename(card, card + ".out")
        for source in (self.one, self.two):  # what is on the card cannot be compared
            with self.assertRaisesRegex(programs.SameName, r"Halo \(win\.game\)"):
                self.install(source)
        with self.assertRaisesRegex(ValueError, "Halo is on a drive that is not connected"):
            self.install(self.two, replaces="win.game")
        self.assertEqual(self.install(self.two, replaces="", title="Doom")["package"], "win.game_2")
        os.rename(card + ".out", card)
        self.assertEqual({g["package"]: g["title"] for g in InstalledManager.list_installed()},
                         {"win.game": "Halo", "win.game_2": "Doom"})
        self.assertEqual(self.install(self.one)["package"], "win.game")
        # A drive that is there and has no games any more is not out: what was on it is gone.
        shutil.rmtree(self.libraries[CARD])
        seen = PackageLoader.inspect_source(self.one)
        self.assertEqual((seen["package_name"], [app["package"] for app in seen["same_name"]]), ("win.game", ["win.game_2"]))

    def test_a_new_version_keeps_folder_saves_title_and_tile(self):
        record = self.app("win.game", "deployment.json")
        write(record, json.dumps({**json.loads(read(record)), "appid": 4242}))
        res = self.install(self.two, title="Game", replaces="win.game")  # the form fills in the file's name
        self.assertEqual((res["package"], res["title"], res["appid"]), ("win.game", "Halo", 4242))
        self.assertEqual(read(self.app("win.game", "app", "Game.exe")), b"MZ two")
        self.assertEqual(read(self.app("win.game", "pfx", "save.dat")), b"level 9")
        self.assertIn(b"SteamAppId=4242\n", read(self.app("win.game", "launch.sh")))
        with self.assertRaisesRegex(ValueError, "not an installed app of this name"):
            self.install(self.two, replaces="win.other")

    def test_the_id_of_steam_s_own_shortcut_is_used(self):
        answer = {"success": True, "users": {"1": {"appid": 77}}}
        with patch("frameload.installer.windows_proton.register_game_in_steam", lambda **kwargs: answer):
            self.assertEqual(self.install(self.one)["appid"], 77)
        self.assertEqual(InstalledManager.get_game("win.game")["appid"], 77)
        self.assertIn(b"SteamAppId=77\n", read(self.app("win.game", "launch.sh")))

    def test_an_app_an_older_version_installed_keeps_its_id(self):
        record = self.app("win.game", "deployment.json")
        old = {k: v for k, v in json.loads(read(record)).items() if k not in ("source", "time")}
        write(record, json.dumps(old))
        self.assertEqual(self.install(self.one)["package"], "win.game")  # the same file
        # Names without a Latin letter all had the id "win." up to v1.6.1.
        write(self.app("win.", "deployment.json"), json.dumps({**old, "package": "win.", "title": "ゲーム",
                                                               "primary_exe": "ゲーム.exe", "anchor": self.app("win.")}))
        game = self.put("ゲーム.exe", data="MZ game")
        write(self.app("win.", "app", "ゲーム.exe"), "MZ game")
        self.assertEqual(self.install(game)["package"], "win.")
        other = self.install(self.put("映画.exe", data="MZ film"), replaces="")
        self.assertRegex(other["package"], r"^win\.app_[0-9a-f]{8}$")
        self.assertEqual(other["title"], "映画")

    def test_the_dashboard_asks_and_sends_the_answer(self):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.FrameLoadApiHandler)
        threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)

        def post(path, **body):
            http = HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=20)
            http.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
            with http.getresponse() as answer:
                self.addCleanup(http.close)
                return answer.status, json.loads(answer.read())

        status, data = post("/api/local/install", source_path=self.two)
        self.assertEqual((status, data["code"], data["same_name"][0]["package"]), (409, "same_name", "win.game"))
        status, data = post("/api/local/inspect", source_path=self.two)
        self.assertEqual((status, len(data["inspection"]["same_name"]), data["inspection"]["installed_on"]), (200, 1, None))
        status, data = post("/api/local/install", source_path=self.two, replaces="", program="", title="Game")
        self.assertEqual((status, data.get("package")), (200, "win.game_2"), data)


@unittest.skipUnless(shutil.which("bash") and sys.platform.startswith("linux"), "launchers are for Linux")
class TestLaunchers(ProgramCase):
    """Runs the launch.sh that FrameLoad writes, with a stand-in for Proton."""

    def setUp(self):
        super().setUp()
        self.home = os.path.join(self.tmp, "home")
        self.proton = write(os.path.join(self.home, ".steam/steam/compatibilitytools.d/GE-Proton9/proton"), SCRIPT + """
printf '%s\\n' "$PWD" "$@" >"$HOME/ran"
echo "proton speaks"
exec bash "$2"
""")
        os.chmod(self.proton, 0o755)
        self.env = {"PATH": os.environ["PATH"], "HOME": self.home, "DISPLAY": ":9"}

    def start(self, package, *args, **kwargs):
        return subprocess.run(["bash", self.app(package, "launch.sh"), *args], env=self.env, cwd=self.tmp,
                              capture_output=True, text=True, timeout=30, **kwargs)

    def test_awkward_names_start_and_run_nothing_else(self):
        for name in AWKWARD:
            with self.subTest(name=name):
                shutil.rmtree(self.source)
                self.put("Prog", name, f"{name}.exe", data='printf ran >"$HOME/real"\n')
                res = self.install(os.path.join(self.source, "Prog"), title=f"My {name}")
                launcher = self.app(res["package"], "launch.sh")
                self.assertEqual(subprocess.run(["bash", "-n", launcher]).returncode, 0)
                done = self.start(res["package"], "arg one")
                self.assertEqual(done.returncode, 0, done.stderr)
                program = self.app(res["package"], "app", name, f"{name}.exe")
                self.assertEqual(read(os.path.join(self.home, "ran")).decode(),
                                 "\n".join([os.path.dirname(program), "run", program, "arg one", ""]))
                self.assertEqual(read(os.path.join(self.home, "real")), b"ran")
                os.remove(os.path.join(self.home, "real"))

                tool = self.put("Tool", f"{name}.sh", data=SCRIPT + 'printf "%s" "$1" >"$HOME/real"\n')
                res = self.install(tool, title=f"Tool {name}")
                self.assertEqual(self.start(res["package"], "$x").returncode, 0)
                self.assertEqual(read(os.path.join(self.home, "real")), b"$x")
                for package in (res["package"], "win.prog"):
                    shutil.rmtree(self.app(package))
        self.assertEqual(glob.glob(self.tmp + "/**/HACKED", recursive=True), [])

    def test_a_name_that_is_no_text_still_starts_after_a_move(self):
        name = os.fsdecode(b"Caf\xe9")
        self.put("Prog", f"{name}.exe", data='printf ran >"$HOME/real"\n')
        package = self.install(os.path.join(self.source, "Prog"))["package"]
        old, new = self.app(package), os.path.join(self.libraries[CARD], package)
        shutil.move(old, new)
        StorageManager._point_launcher(InstalledManager.get_game(package), [old])
        self.libraries[INTERNAL] = self.libraries[CARD]  # where start() looks
        self.assertEqual(self.start(package).returncode, 0)
        self.assertEqual(read(os.path.join(self.home, "real")), b"ran")

    def test_the_log_the_play_time_and_the_exit_status_are_kept(self):
        exe = self.put("Game.exe", data="echo game speaks; sleep 1.1; exit 3\n")
        self.install(exe)
        self.assertEqual(self.start("win.game").returncode, 3)
        log = read(self.app("win.game", "launch.log")).decode()
        self.assertIn("proton speaks\ngame speaks\n", log)
        self.assertIn(f"starting {self.proton} run ", log)  # which Proton was found
        self.assertRegex(log, r"ended with exit status 3\n$")
        titles = [f["title"] for f in launchlog.read_log("win.game")["findings"]]
        self.assertIn("The program stopped with an error", titles)
        with patch("frameload.manager.sessions.summary", lambda package: None):
            game = next(g for g in InstalledManager.list_installed() if g["package"] == "win.game")
        self.assertLess(abs(game["last_played"] - time.time()), 20)
        self.assertGreaterEqual(game["playtime_seconds"], 1)
        self.assertLess(abs(game["installed_time"] - time.time()), 20)
        # It is no session for "What Happened", nor for a report to the compatibility list.
        self.patch(sessions, "SESSION_DIR", os.path.join(self.tmp, "sessions"))
        self.assertIsNone(sessions.finalize("win.game"))
        self.assertIsNone(sessions.record_interrupted("win.game", int(time.time()) + 5))

    def test_a_start_that_fails_says_why(self):
        self.install(self.put("Game.exe"))
        shutil.rmtree(os.path.dirname(self.proton))
        self.env["PATH"] = self.only("env", "grep", "date", "sleep", "dirname", "mkdir", "rm", "which", "id", "chmod")
        self.assertEqual(self.start("win.game").returncode, 1)
        self.assertIn("Neither Proton nor Wine was found", read(self.app("win.game", ".launch_error")).decode())
        found = launchlog.read_log("win.game")["findings"]
        self.assertIn("Neither Proton nor Wine was found", " ".join(f["advice"] for f in found))
        os.remove(self.app("win.game", "app", "Game.exe"))
        self.assertEqual(self.start("win.game").returncode, 1)
        self.assertIn("The program is missing", read(self.app("win.game", ".launch_error")).decode())

    def only(self, *names):
        """A PATH with nothing but these commands (no wine)."""
        folder = os.path.join(self.tmp, "bin")
        os.makedirs(folder)
        for name in ("bash", *names):
            os.symlink(shutil.which(name), os.path.join(folder, name))
        return folder

    def test_a_launcher_that_closes_leaves_the_session_open_until_the_game_ends(self):
        self.install(self.put("Game.exe", data="(sleep 2.5; echo the game ends) & exit 0\n"))
        begin = time.monotonic()
        self.assertEqual(self.start("win.game").returncode, 0)
        self.assertGreater(time.monotonic() - begin, 2.4)
        self.assertRegex(read(self.app("win.game", "launch.log")).decode(), r"the game ends\n.*exit status 0\n$")

    def test_a_program_that_was_started_twice_does_not_run_for_ever(self):
        """Proton takes long to show anything, so Play is pressed again."""
        self.install(self.put("Game.exe", data="sleep 1\n"))
        runs = []
        for _ in range(2):
            run = subprocess.Popen(["bash", self.app("win.game", "launch.sh")], env=self.env, start_new_session=True)
            self.addCleanup(lambda run=run: run.poll() is None and (os.killpg(run.pid, signal.SIGKILL), run.wait()))
            runs.append(run)
            time.sleep(0.5)  # else they look for each other at the same moment
        self.assertEqual([run.wait(10) for run in runs], [0, 0])
        self.assertFalse(placing.is_running("win.game"))

    def test_being_stopped_reaches_the_program(self):
        tool = self.put("tool.sh", data=SCRIPT + "trap 'echo saved; exit 0' TERM\necho up\nwhile :; do sleep 0.1; done\n")
        self.install(tool)
        run = subprocess.Popen(["bash", self.app("linux.tool", "launch.sh")], env=self.env)
        self.addCleanup(run.kill)
        log = self.app("linux.tool", "launch.log")
        self.until(lambda: os.path.isfile(log) and b"up\n" in read(log))
        self.assertTrue(placing.is_running("linux.tool"))
        run.terminate()
        self.assertEqual(run.wait(10), 143)
        self.assertIn(b"saved\n", read(log))
        self.assertRegex(read(self.app("linux.tool", ".playtime")).decode(), r"^\d+ \d+\n$")

    def test_without_a_display_it_takes_the_running_steam_s(self):
        self.install(self.put("tool.sh", data=SCRIPT + 'echo "on $DISPLAY and $XAUTHORITY"\n'))
        steam = os.path.join(self.tmp, "steam")
        shutil.copy2(shutil.which("bash"), steam)  # not sleep: where all of coreutils is one program, it goes by its name
        process = subprocess.Popen([steam, "-c", "read"], stdin=subprocess.PIPE,
                                   env={"DISPLAY": ":7", "XAUTHORITY": "/run/a b=c", "OTHER": "x"})
        self.addCleanup(process.stdin.close)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        del self.env["DISPLAY"]
        self.until(lambda: read(f"/proc/{process.pid}/comm") == b"steam\n")
        self.start("linux.tool")
        self.assertIn(b"on :7 and /run/a b=c\n", read(self.app("linux.tool", "launch.log")))

    def test_a_running_program_is_not_moved_uninstalled_or_called_stopped(self):
        self.install(self.put("tool.sh", data=SCRIPT + "echo up\nexec sleep 60\n"), title="My Tool")
        run = subprocess.Popen(["bash", self.app("linux.tool", "launch.sh")], env=self.env)
        self.addCleanup(run.wait)
        self.addCleanup(run.terminate)
        log = self.app("linux.tool", "launch.log")
        self.until(lambda: os.path.isfile(log) and b"up" in read(log))  # the tool itself, not a step of the launcher
        self.assertTrue(placing.is_running("linux.tool"))
        before = sorted(os.listdir(self.app("linux.tool")))
        for change in (lambda: Uninstaller.uninstall("linux.tool"), lambda: StorageManager.move_game("linux.tool", CARD)):
            with self.assertRaisesRegex(placing.GameRunning, "My Tool is running. Close it, then try again.*restart the headset"):
                change()
        self.assertEqual(sorted(os.listdir(self.app("linux.tool"))), before)
        self.assertEqual(os.listdir(self.libraries[CARD]), [])
        self.assertIn("Close it in its own window", GameLauncher.stop("linux.tool")["error"])
        run.terminate()
        run.wait(10)
        self.until(lambda: not placing.is_running("linux.tool"))
        self.assertIn("not running", GameLauncher.stop("linux.tool")["message"])
        with patch("frameload.manager.uninstaller.unregister_game_from_steam", lambda *a: True):
            self.assertTrue(Uninstaller.uninstall("linux.tool")["success"])


class TestDrive(ProgramCase):
    def test_the_chosen_drive_counts_and_the_default_only_without_one(self):
        self.default = CARD
        for kind, data in (("exe", "MZ"), ("sh", SCRIPT)):
            self.assertEqual(self.install(self.put(f"a.{kind}", data=data), device_id=INTERNAL)["device_id"], INTERNAL)
            self.assertEqual(self.install(self.put(f"b.{kind}", data=data), device_id=CARD)["device_id"], CARD)
            self.assertEqual(self.install(self.put(f"c.{kind}", data=data))["device_id"], CARD)

    def test_an_app_from_before_has_its_install_date(self):
        self.install(self.put("a.exe"))
        record = self.app("win.a", "deployment.json")
        write(record, json.dumps({**{k: v for k, v in json.loads(read(record)).items() if k != "time"}, "installed_at": 1700000000}))
        self.assertEqual(InstalledManager.get_game("win.a")["time"], 1700000000)


if __name__ == "__main__":
    unittest.main()
