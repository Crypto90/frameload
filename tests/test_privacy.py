"""redact(): what a report, an issue on GitHub or the printed self-test must not contain, and what must stay readable."""
from __future__ import annotations
import tests  # noqa: F401 - first: a throwaway home folder and no network

import os
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from frameload.manager import sessions  # noqa: E402
from frameload.system import doctor, privacy  # noqa: E402

GOES = [  # (in a log, what must not be left of it, what must be)
    # the home folder and the user's name in any path
    ("open /home/marlene/Applications/quest-frame/a", "marlene", "~/Applications/quest-frame/a"),
    ("open '/home/marlene'", "marlene", "'~'"),
    ("copied to /run/media/marlene/SD512/quest-frame", "marlene", "/SD512/quest-frame"),
    ("file:///run/media/someone.else/SD/x", "someone.else", "/SD/x"),
    ("/var/home/other-user/x and /home/other-user/y", "other-user", "/y"),
    ("mount /mnt/data/marlene/roms", "marlene", "/mnt/data/<user>/roms"),
    ("marlene@Wohnzimmer:~$ ls", "marlene", "~$ ls"),
    ("sudo: session opened for user marlene(uid=1000)", "marlene", "uid=1000"),
    ("uid=1000(marlene) USER=marlene", "marlene", "uid=1000"),
    # the host name, however it is written
    ("http://wohnzimmer.local:5050", "wohnzimmer", ".local:5050"),
    ("10:01 WOHNZIMMER kernel: x", "WOHNZIMMER", "kernel: x"),
    ("http://wohnzimmer-2.local:5050", "wohnzimmer", ".local:5050"),
    # IPv4: at home and on the internet, also the European providers' 2... and 5...
    ("connected to 192.168.1.23:5050", "192.168", ":5050"),
    ("peer 93.184.216.34", "93.184", "peer"),
    ("connect 2.201.17.4 failed", "2.201", "failed"),
    ("InetAddress /5.61.200.9:27015", "5.61", ":27015"),
    ("ip=8.8.4.4", "8.8.4.4", "ip="),
    ("via 1.2.3.4/24 dev wlan0", "1.2.3.4", "dev wlan0"),
    ("runtime 5.61.200.9:443", "5.61", "runtime"),
    ("(5.61.200.9)", "5.61", "("),
    # IPv6
    ("inet6 2003:e5:9f00:1200:a1b2:c3ff:fed4:e5f6/64 scope global", "c3ff", "scope global"),
    ("connect to [2a02:8108:41c0::1f]:443", "8108", ":443"),
    ("2a02:8108:41c0::1f: timed out", "8108", ": timed out"),
    ("/2003:e5:9f00:1200:a1b2:c3ff:fed4:e5f6:443 refused", "c3ff", ":443 refused"),
    ("addr:fe80::d6f5:4bff:fe12:3456%wlan0", "fe12", "addr:"),
    ("FD12:3456:789A::1", "789A", ""),
    ("::ffff:192.168.1.5", "192.168", "::ffff:"),
    # hardware addresses
    ("mac aa:bb:cc:dd:ee:ff", "bb:cc", "mac"),
    ("BSSID:AA:BB:CC:DD:EE:FF:", "BB:CC", "BSSID"),
    ("hw d4-f5-4b-12-34-56", "f5-4b", "hw"),
    ("/org/bluez/hci0/dev_D4_F5_4B_12_34_56/x", "F5_4B", "/org/bluez/hci0/dev_"),
    ("eui d4:f5:4b:ff:fe:12:34:56", "4b:ff", "eui"),
    # Steam and other accounts
    ("steam 76561198012345678", "7656119", "steam"),
    ("avatar_76561198012345678.png", "7656119", "avatar_"),
    ("Logged on [U:1:52079950] ok", "52079950", "ok"),
    ("U:1:52079950", "52079950", ""),
    ("STEAM_0:1:26039975 joined", "26039975", "joined"),
    ("/userdata/52079950/config", "52079950", "/config"),
    ("AccountID: 52079950", "52079950", "AccountID"),
    ('{"user_id":"3712345678901234","a":1}', "37123456", '"a":1'),
    ("App-scoped user id: 3712345678901234 ok", "37123456", "ok"),
    ("Got account id 52079950 back", "52079950", "back"),
    ('"SteamID"\t\t"52079950"', "52079950", "SteamID"),
    # the name of an account
    ("SteamAppUser=mk_1990 SteamUser=mk_1990 LANG=de", "mk_1990", "LANG=de"),
    ('"AccountName"\t\t"mk_1990"', "mk_1990", "AccountName"),
    ('{"username":"mk_1990","level":3}', "mk_1990", '"level":3'),
    ('{\\"userName\\":\\"mk_1990\\",\\"level\\":3}', "mk_1990", "level"),
    ('personaName: "Marlene K. 1990", state 1', "K. 1990", "state 1"),
    ("nick name = mk_1990, team 2", "mk_1990", "team 2"),
    # mail
    ("signed in as marlene.b+vr@mail.example.co.uk.", "example", "signed in as"),
    ("to: x@163.com", "163", "to:"),
    ("GET /login?mail=marlene%40mail.example.org&x=1", "mail.example", "&x=1"),
    # tokens and passwords
    ("Authorization: Bearer abc.DEF-123_xyz", "DEF", "Authorization"),
    ("authorization: Basic bWFybGVuZTpwYXNz", "bWFy", ""),
    ("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.c2lnbmF0dXJl", "eyJ", ""),
    ("steamLoginSecure=1%7C%7CeyAidHlwIjogIkpXVCIgfQ.eyAiaXNzIjogInI6MDAifQ.c2ln", "eyA", "steamLoginSecure"),
    ("access_token=OC|1234567890|9f8e7d6c5b4a3f2e", "9f8e", "access_token"),
    ("Authorization: OAuth OC|1234567890|9f8e7d6c5b4a3f2e", "9f8e", "Authorization"),
    ("Cookie: browserid=2938471; sid=Zk3-abcDEF", "Zk3", "Cookie"),
    ("Set-Cookie: sid=Zk3-abcDEF; Path=/", "Zk3", "Cookie"),
    ("https://cdn.example.org/a.bundle?X-Amz-Signature=9f8e7d6c5b4a&v=1", "9f8e", "a.bundle"),
    ("GET /v1?access_token=OC1a2b3c4d5e6f7a&x=1", "OC1a", "&x=1"),
    ('{"refreshToken":"9f8e7d6c5b4a3f2e","ok":true}', "9f8e", '"ok":true'),
    ('payload {\\"token\\":\\"9f8e7d6c5b4a3f2e\\"}', "9f8e", "payload"),
    ("password=hunter2 next", "hunter2", "next"),
    ('"password": "correct horse, battery", next', "horse", "next"),
    ("wifi psk: 'correcthorse'", "correcthorse", "wifi"),
    ("api_key=AIzaSyD-abc", "AIza", ""),
    ("https://marlene:geheim@example.org/x", "geheim", "example.org/x"),
    ("push to github_pat_11ABCDEFG0abcdefghij_xyz", "11ABC", "push to"),
    ('SSID: "Marlenes WLAN", freq 5180', "Marlenes", "freq 5180"),
    ('wlan0 ESSID:"Marlenes WLAN"', "Marlenes", "wlan0"),
    ("ssid=Fritz Box 7590, level=-50", "Fritz", "level=-50"),
    # serial numbers and device ids
    ("[ro.serialno]: [FV1234ABCD]", "FV1234", "ro.serialno"),
    ("Serial number FV9A0012345 attached", "FV9A", "attached"),
    ('"serialNumber": "12345678901"', "123456789", ""),
    ("controller LHR-1A2B3C4D ready", "1A2B", "ready"),
    ("android_id=9774d56d682e549c", "9774d5", "android_id"),
    ("deviceUniqueIdentifier: 0f1e2d3c4b5a69788796a5b4c3d2e1f0", "0f1e", ""),
]

STAYS = [
    "10-15 12:34:56.123  1234  1250 I FrameBridge: pacing: 72.0 fps, displayTime vs predicted: avg 1.2 ms",
    "[2026.12.22-10.15.30:123][ 42]LogInit: Build: ++UE4+Release-4.27-CL-18319896",
    "std::vector<int>::push_back face::add dead::beef c10::Add a::b::c abc::def",
    "SteamVR 2.9.6.1 started, OpenXR runtime 1.0.34.0, Chrome/120.0.6099.71",
    "SteamVR version: 2.9.6.1", '"versionName":"1.29.4.0"', "OVRPlugin v1.89.0.0", "listening on 0.0.0.0:5050 and 127.0.0.1:8080",
    "Lepton 3.0.5 (rootfs 2026.09.1) starting up", "android.hardware.graphics.mapper@4.0-impl.so",
    "systemd[812]: user@1000.service: Main process exited, code=killed, status=9/KILL",
    "token=android.os.BinderProxy@1f2e3d4 token: null, windowToken=Token{1f2e3d4 ActivityRecord}",
    "userId=10095 pid=1234 sessionId: 5 serial 4211 deviceID = 0x43050a01 userdata 0",
    "#01 pc 00000000000a1b2c  /data/app/~~x/lib/arm64/libunity.so (BuildId: 1a2b3c4d5e6f7a8b9c0d1a2b3c4d5e6f7a8b9c0d)",
    "SHA1: 5E:8F:16:06:2E:A3:CD:2C:4A:0D:54:78:76:BA:A6:F3:8C:AB:F6:25", "saved 26-10-15-12-30-45.png",
    "/sdcard/Android/data/com.test.game/files", "/data/media/0/Android/obb/com.test.game/main.1.com.test.game.obb",
    "oom-kill:constraint=CONSTRAINT_MEMCG,task=MainThread-UE4,pid=1205,uid=110095",
    "Basic information about the bearer certificate; the serial port; password check done",
    "msm_dpu ae01000.display-controller: [drm:recover_worker [msm]] *ERROR* 67.5.10.1: hangcheck recover!".replace("67.5.10.1", "a740"),
    "username=null, playerName: None, user id 10, the player name is missing, displayName=Built-in Screen",
    "InputDispatcher: keycode=KEYCODE_HOME cookie=0x7f12 signature matches, GET /x?code=404&key=a", '"name"  "Beat Saber"',
    "#03 pc 0000000000012345  /data/dalvik-cache/arm64/system@framework@boot.oat (art_jni_trampoline+92)",
    "/data/dalvik-cache/arm64/data@app@com.test.game-1@base.apk@classes.dex",
    "PWD=/tmp", "0000:01:00.0 1920x1080@72.0", "Steam Frame: yes",
]


class TestRedact(unittest.TestCase):
    def setUp(self):
        for p in (patch.object(privacy, "HOME", "/home/marlene"), patch.object(privacy.getpass, "getuser", return_value="marlene"),
                  patch.object(privacy.socket, "gethostname", return_value="Wohnzimmer.fritz.box")):
            p.start()
            self.addCleanup(p.stop)

    def test_what_identifies_the_player_goes(self):
        for line, gone, left in GOES:
            with self.subTest(line):
                for text in (line, f"12:00 I Unity: {line} ;", f"a\n{line}\nb"):
                    out = privacy.redact(text)
                    self.assertNotIn(gone.lower(), out.lower())
                    self.assertIn(left, out)
                    self.assertEqual(privacy.redact(out), out)  # nothing is taken out twice

    def test_the_log_stays_readable(self):
        for line in STAYS:
            with self.subTest(line):
                self.assertEqual(privacy.redact(line), line)

    def test_a_games_own_version_stays(self):
        self.assertEqual(privacy.redact("Beat Saber 1.40.6.2, from 1.40.6.3", keep="1.40.6.2-beta"), "Beat Saber 1.40.6.2, from <ip>")

    def test_common_names_are_not_taken_out_of_the_text(self):
        with patch.object(privacy.getpass, "getuser", return_value="deck"), \
                patch.object(privacy.socket, "gethostname", return_value="steamframe"), patch.object(privacy, "HOME", "/home/deck"):
            self.assertEqual(privacy.redact("steamframe deck: /usr/share/deck, /run/media/deck/SD"),
                             "steamframe deck: /usr/share/deck, /run/media/<user>/SD")

    def test_a_long_log_takes_no_time(self):
        lines = ["10-15 12:34:56.123  1234  1250 I Unity: loading asset_%d from /home/marlene/x token" % i for i in range(20000)]
        blobs = ["A1b2" * 100000, "a." * 100000, "12:" * 100000, "password" * 20000, "1-" * 100000, "/" * 100000, "token=" * 20000]
        begun = time.process_time()  # its own work: the machine can be busy with other tests
        privacy.redact("\n".join(lines + blobs))
        self.assertLess(time.process_time() - begun, 6)

    def test_a_line_without_spaces_takes_no_time_either(self):
        for piece in ("token=", "session_id:", "password=", "serial=", "android_id=", "a.b@", "ab:", "/home/", "eyJaaaaaaaaaa."):
            begun = time.process_time()
            privacy.redact(piece * (100_000 // len(piece)))  # what a game writes is not ours
            self.assertLess(time.process_time() - begun, 3, piece)

    def test_it_is_the_one_every_report_uses(self):
        self.assertIs(sessions.redact, privacy.redact)
        report = {"checks": [{"name": "Dashboard address", "state": "info", "detail": "http://Wohnzimmer.local:5050"},
                             {"name": "Storage", "state": "ok", "detail": "9 GB free in /home/marlene."},
                             {"name": "Device", "state": "ok", "detail": "SteamOS 0.4.3.1 20261201.1 (aarch64)"}]}
        printed = doctor.format_report(report)  # `frameload doctor`: README asks people to post it
        self.assertEqual(printed.splitlines()[1:], ["[ ok ] Storage: 9 GB free in ~.",
                                                    "[ ok ] Device: SteamOS 0.4.3.1 20261201.1 (aarch64)"])
        self.assertNotIn("Wohnzimmer", printed)
        self.assertIn("Wohnzimmer.local", doctor.format_report(report, full=True))


if __name__ == "__main__":
    unittest.main()
