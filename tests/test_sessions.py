"""How a game's session ended ("What happened"): the launcher's record, the outcome, the kept evidence,
the report Copy Log hands out, and the routes the dialog uses."""
from __future__ import annotations
import tests  # noqa: F401 - first: a throwaway home folder and no network

import http.client
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from frameload import __version__
from frameload.installer import lepton_quest
from frameload.installer.lepton_quest import LAUNCH_SCRIPT_TEMPLATE, LeptonInstaller
from frameload.manager import compat_reports, migrate, sessions
from frameload.manager.installed import InstalledManager
from frameload.manager.launcher import GameLauncher
from frameload.server import FrameLoadApiHandler
from frameload.system import access

PKG = "com.test.game"


def lc(sec, pid, level, tag, msg):
    """A logcat line as Lepton mirrors it (-v threadtime), sec seconds into the session."""
    minute, second = divmod(sec, 60)
    return f"10-15 12:{minute:02d}:{second:02d}.123  {pid:>5} {pid:>5} {level} {tag:<8}: {msg}"


START_PROC = lc(0, 500, "I", "ActivityManager", f"Start proc 1234:{PKG}/u0a95 for top-activity {{{PKG}/.Main}}")
PACING = lc(5, 1234, "I", "FrameBridge", "FrameBridge: pacing: 72.0 fps, displayTime vs predicted: avg 1.2 ms")
NATIVE_CRASH = lc(70, 1234, "F", "libc", "Fatal signal 11 (SIGSEGV), code 1 (SEGV_MAPERR), fault addr 0x0 in tid 1250 "
                                         f"(RenderThread), pid 1234 ({PKG})")
TOMBSTONE = [lc(71, 1300, "F", "DEBUG", m) for m in (
    "*** *** *** *** *** *** *** *** *** *** *** *** *** *** *** ***",
    "Build fingerprint: 'lepton/lepton/lepton:14/x/y:user/release-keys'",
    f"pid: 1234, tid: 1250, name: RenderThread  >>> {PKG} <<<",
    "signal 11 (SIGSEGV), code 1 (SEGV_MAPERR), fault addr 0x0",
    "backtrace:",
    "      #00 pc 000000000004f9b8  /vendor/lib64/dri/libgallium_dri.so (BuildId: 1a2b)",
    "      #01 pc 00000000000a1b2c  /data/app/~~x/lib/arm64/libunity.so",
)]


class SessionCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.base = os.path.join(self.tmp, "quest-frame", PKG)
        os.makedirs(self.base)
        self.dump = os.path.join(self.tmp, "logs", "lepton-logcats", "steamlaunch-4242")
        self.dep = {"package": PKG, "title": "Test Game", "appid": 4242, "base": self.base, "anchor": self.base,
                    "kind": "quest", "is_vr": True, "framebridge": True, "engine": "Unity", "version_name": "1.2.3",
                    "version_code": 45, "xr_runtime": "framebridge", "installed_by": "frameload",
                    "compat": {"level": "ok", "label": "Ported with FramePort"}}
        self.kernel = []
        for p in (patch.object(sessions, "SESSION_DIR", os.path.join(self.tmp, "sessions")),
                  patch.object(InstalledManager, "get_game", side_effect=lambda pkg: dict(self.dep) if pkg == PKG else None),
                  patch.object(sessions, "kernel_lines", side_effect=lambda *a, **kw: list(self.kernel))):
            p.start()
            self.addCleanup(p.stop)
        self.records_since(time.time() - 30 * 86400)  # FrameLoad has kept records for a month

    def records_since(self, when):
        self.write(".created", f"{when}\n", base=sessions.SESSION_DIR)

    def write(self, rel, text, base=None):
        path = os.path.join(base or self.base, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        return path

    def session(self, lines, rc=0, crash=None, length=300, ago=10):
        """A finished session as launch.sh (layout 7) and Lepton leave it."""
        end = int(time.time()) - ago
        start = end - length
        self.write(".last_played", f"{start}\n")
        self.write(".session_end", f"{start} {end} {rc}\n")
        with open(os.path.join(self.base, ".playtime"), "a", encoding="utf-8") as f:
            f.write(f"{start} {end}\n")
        self.write("launch.log", "\n".join(lines + [f"Dumping logcat to {self.dump}", "Exited!"]) + "\n")
        if crash is not None:
            self.write("logcat-crash.log", "\r\n".join(crash) + "\r\n", base=self.dump)
        return start, end


class TestLauncherRecord(unittest.TestCase):
    def test_launcher_records_the_end_and_keeps_lepton_logs(self):
        body = LAUNCH_SCRIPT_TEMPLATE.split("stop() {{", 1)[1]
        # The exit status is gone after the first command, so it is taken first.
        self.assertEqual(body.strip().split(";", 1)[0], "local rc=$?")
        self.assertIn('"$started" "$ended" "$rc" > "$app_dir/.session_end"', body)
        self.assertIn("printf '%s %s\\n' \"$started\" \"$ended\" >> \"$app_dir/.playtime\"", body)  # still two fields
        # A podman that hangs must not keep the launcher, and with it the game's lock.
        self.assertIn('timeout 15s podman kill "lepton-steamlaunch-$SteamAppId"', body)
        self.assertIn("export LEPTON_DUMP_LOGCAT=1", LAUNCH_SCRIPT_TEMPLATE)
        self.assertIn('fail "Lepton runtime not found on this system."', LAUNCH_SCRIPT_TEMPLATE)
        self.assertGreaterEqual(migrate.LAYOUT_VERSION, 7)  # existing games get the new launcher (AGENTS.md 4a.15)


@unittest.skipIf(os.name == "nt" or not all(shutil.which(t) for t in ("bash", "flock", "setsid")),
                 "launch.sh runs on Linux")
class TestLauncherScript(unittest.TestCase):
    """Runs a real launch.sh with a stand-in Lepton and podman."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.base = os.path.join(self.tmp, "game")
        os.makedirs(os.path.join(self.base, "lepton-app"))
        stubs = os.path.join(self.tmp, "stubs")
        os.makedirs(stubs)
        self.lepton = os.path.join(self.tmp, "lepton")
        scripts = {
            os.path.join(stubs, "podman"): "#!/bin/sh\nexit 0\n",
            self.lepton: "#!/bin/bash\necho \"Lepton fake (rootfs 1) starting up dump=$LEPTON_DUMP_LOGCAT\"\n"
                         "if [[ $FAKE_LEPTON == sleep ]]; then exec sleep 30; fi\nexit \"$FAKE_LEPTON\"\n",
        }
        for path, text in scripts.items():
            with open(path, "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
            os.chmod(path, 0o755)
        self.env = dict(os.environ, HOME=self.tmp, FRAMELOAD_DETACHED="1",
                        PATH=stubs + os.pathsep + os.environ.get("PATH", ""))

    def launch(self, mode, lepton=None, terminate=False):
        with patch.object(lepton_quest, "lepton_status", return_value={"path": lepton or self.lepton}):
            script = LeptonInstaller.write_launcher(self.base, self.base, "com.t", "T", 99)
        for name in ("launch.log", ".session_end"):  # left by the previous start
            if os.path.exists(os.path.join(self.base, name)):
                os.remove(os.path.join(self.base, name))
        proc = subprocess.Popen(["bash", script], env=dict(self.env, FAKE_LEPTON=mode), start_new_session=True,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if terminate:
            log = os.path.join(self.base, "launch.log")
            deadline = time.time() + 20
            while time.time() < deadline and "starting up" not in (open(log).read() if os.path.exists(log) else ""):
                time.sleep(0.1)
            proc.send_signal(signal.SIGTERM)
        proc.wait(timeout=60)
        return proc.returncode

    def ended(self):
        with open(os.path.join(self.base, ".session_end"), encoding="utf-8") as f:
            start, end, rc = f.read().split()
        self.assertLessEqual(int(start), int(end))
        return int(rc)

    def test_the_exit_status_is_recorded(self):
        self.assertEqual(self.launch("0"), 0)
        self.assertEqual(self.ended(), 0)
        with open(os.path.join(self.base, "launch.log"), encoding="utf-8") as f:
            self.assertIn("dump=1", f.read())  # Lepton was asked to keep its logs
        self.assertEqual(self.launch("3"), 3)
        self.assertEqual(self.ended(), 3)
        self.assertEqual(self.launch("sleep", terminate=True), 143)  # Steam's Exit game
        self.assertEqual(self.ended(), 143)
        with open(os.path.join(self.base, ".playtime"), encoding="utf-8") as f:
            self.assertTrue(all(len(line.split()) == 2 for line in f))

    def test_a_missing_lepton_leaves_the_reason(self):
        self.assertEqual(self.launch("0", lepton=os.path.join(self.tmp, "nowhere")), 1)
        with open(os.path.join(self.base, ".launch_error"), encoding="utf-8") as f:
            self.assertIn("Lepton runtime not found", f.read())
        self.assertFalse(os.path.exists(os.path.join(self.base, ".session_end")))
        self.launch("0")  # a start that works removes it
        self.assertFalse(os.path.exists(os.path.join(self.base, ".launch_error")))


class TestClassify(unittest.TestCase):
    def outcome(self, lines, **kw):
        kw.setdefault("start", 1000)
        kw.setdefault("end", 1300)
        return sessions.classify(PKG, "Test Game", lines, **kw)

    def test_a_native_crash_names_the_thread_and_the_graphics_driver(self):
        res = self.outcome([START_PROC, PACING, NATIVE_CRASH], crash=TOMBSTONE, end=1080)
        self.assertEqual(res["outcome"], "crashed")
        self.assertTrue(res["popup"])
        self.assertEqual(res["headline"], "Test Game crashed")
        self.assertEqual((res["signal"], res["thread"], res["library"]), ("SIGSEGV", "RenderThread", "libgallium_dri.so"))
        self.assertIn("graphics driver", res["cause"])
        self.assertIn("1 min 20 s after it started", res["cause"])
        self.assertIn(NATIVE_CRASH, res["evidence"])
        self.assertTrue(any("libgallium_dri.so" in ln for ln in res["evidence"]))

    def test_a_java_crash_names_the_exception(self):
        lines = [START_PROC] + [lc(3, 1234, "E", "AndroidRuntime", m) for m in (
            "FATAL EXCEPTION: main", f"Process: {PKG}, PID: 1234", "java.lang.IllegalStateException: no headset",
            "\tat com.test.Main.onCreate(Main.java:12)", "Caused by: java.lang.NullPointerException: x", "\t... 5 more")]
        res = self.outcome(lines)
        self.assertEqual(res["outcome"], "crashed")
        self.assertIn("java.lang.IllegalStateException", res["cause"])
        self.assertTrue(res["evidence"][-1].endswith("Caused by: java.lang.NullPointerException: x"))

    def test_a_lost_graphics_device_is_a_gpu_hang(self):
        lines = [START_PROC, PACING, lc(40, 1234, "E", "MESA", "error: ZINK: vkQueueSubmit failed (VK_ERROR_DEVICE_LOST)"),
                 lc(41, 1234, "F", "libc", f"Fatal signal 6 (SIGABRT), code -1 in tid 1234 (main), pid 1234 ({PKG})")]
        res = self.outcome(lines)
        self.assertEqual(res["outcome"], "gpu_hang")
        self.assertEqual(res["headline"], "Test Game stopped: the graphics processor hung")
        kernel = ["1790000100.1 kernel: msm_dpu: [drm:a6xx_hangcheck] hangcheck detected gpu lockup rb 0"]
        self.assertEqual(self.outcome([START_PROC, PACING], kernel=kernel)["outcome"], "gpu_hang")
        chatter = ["1790000100.1 kernel: kgsl kgsl-3d0: adreno_start: GPU clock set to 680 MHz"]
        self.assertEqual(self.outcome([START_PROC, PACING], kernel=chatter)["outcome"], "quit")

    def test_another_programs_hang_is_not_the_games(self):
        def hang(*blamed, at=1295):
            """What the msm driver writes when it recovers from a hang (journalctl -o short-unix)."""
            at += 1790000000
            return [f"{at}.1 frame kernel: msm_dpu ae01000.dpu: [drm:hangcheck_handler [msm]] *ERROR* a740: hangcheck detected gpu lockup rb 2!",
                    f"{at}.2 frame kernel: msm_dpu ae01000.dpu: [drm:recover_worker [msm]] *ERROR* a740: hangcheck recover!"] + \
                   [f"{at}.2 frame kernel: msm_dpu ae01000.dpu: [drm:recover_worker [msm]] *ERROR* a740: offending task: {b}" for b in blamed]
        times = {"start": 1790000000, "end": 1790001300}

        def outcome(kernel, **kw):
            return self.outcome([START_PROC, PACING], kernel=kernel, **{**times, **kw})["outcome"]
        for theirs in ("chrome (/usr/lib/chrome --type=gpu-process)", "vrcompositor (/opt/steamvr/vrcompositor)"):
            self.assertEqual(outcome(hang(theirs)), "quit")
        for ours in (f"RenderThread ({PKG})", f"UnityGfxDeviceW ({PKG}:game --x)", f"{PKG[-15:]} (app_process64)"):
            self.assertEqual(outcome(hang(ours)), "gpu_hang")
        self.assertEqual(outcome(hang()), "gpu_hang")  # nobody is blamed: it may be the game's
        self.assertEqual(outcome(hang("chrome (chrome)", at=1200) + hang(at=1290)), "gpu_hang")
        self.assertEqual(outcome(hang(at=1200) + hang("chrome (chrome)", at=1290)), "gpu_hang")
        self.assertEqual(outcome(hang(f"RenderThread ({PKG})", at=300)), "quit")  # it played on for a quarter of an hour
        # A wrong address somewhere: the driver says so and goes on.
        fault = "1790001295.1 frame kernel: *** gpu fault: ttbr0=00000001d9c3f000 iova=0000000000001000 dir=READ type=TRANSLATION source=UCHE"
        self.assertEqual(outcome([fault]), "quit")
        self.assertEqual(outcome(["1790001295.1 frame kernel: adreno 3d00000.gpu: gpu fault ring 2 fence 5a1 status 00800005"]), "gpu_hang")
        # The other texts that name a hang follow the same rule.
        marker = {"by": "guard", "kind": "frozen", "time": 1790001299, "message": "Its picture had not changed for 31 s."}
        for kernel, named in ((hang("chrome (chrome)"), 0), (hang(), 1)):
            res = self.outcome([START_PROC, PACING], kernel=kernel, marker=marker, **times)
            self.assertEqual(res["cause"].count("graphics processor hung"), named)
            res = self.outcome([START_PROC, PACING], kernel=kernel, interrupted=True, **times)
            self.assertEqual(res["cause"].count("graphics processor hung"), named)

    def test_stops_are_told_by_their_markers(self):
        res = self.outcome([START_PROC, PACING], marker={"by": "player", "time": 1290})
        self.assertEqual((res["outcome"], res["popup"]), ("stopped_player", False))
        marker = {"by": "guard", "kind": "memory", "time": 1290,
                  "message": "The headset was about to freeze: the headset ran out of memory."}
        res = self.outcome([START_PROC, PACING, NATIVE_CRASH], marker=marker)  # whatever the log says after a kill
        self.assertEqual((res["outcome"], res["popup"]), ("guard_memory", True))
        self.assertIn("the headset ran out of memory", res["cause"])
        marker.update(kind="frozen", message="Its picture had not changed for 31 s.")
        self.assertEqual(self.outcome([START_PROC], marker=marker)["headline"], "Test Game froze and was stopped")
        old = {"by": "player", "time": 500}  # from an earlier session
        self.assertNotEqual(self.outcome([START_PROC, PACING], marker=old)["outcome"], "stopped_player")

    def test_steams_exit_is_not_a_crash(self):
        self.assertEqual(self.outcome([START_PROC, PACING], rc=143)["outcome"], "closed_by_steam")
        res = self.outcome([START_PROC, PACING, "Signal SIGTERM received, killing container..."])
        self.assertEqual((res["outcome"], res["popup"]), ("closed_by_steam", False))

    def test_a_game_lepton_could_not_start(self):
        res = self.outcome(["ERROR: APP_ACTIVITY is empty, check APK metadata?", "Early-exit"], rc=1, end=1004)
        self.assertEqual(res["outcome"], "start_failed")
        self.assertEqual(res["headline"], "Test Game could not start")
        self.assertEqual(res["cause"], "The APK has no launcher activity")
        self.assertIn("LAUNCHER", res["advice"])

    def test_a_log_line_alone_does_not_make_a_played_game_a_failed_start(self):
        # Unity asks for OpenXR 1.1 first and goes on with 1.0; an optional Meta library or data file is missing.
        asks = lc(2, 1234, "E", "OpenXR", "xrCreateInstance: XR_ERROR_API_VERSION_UNSUPPORTED")
        for line in (asks, lc(2, 1234, "E", "Unity", 'dlopen failed: library "libovrplatformloader.so" not found'),
                     lc(2, 1234, "W", "Unity", "Unable to find OBB"), "Early-exit"):
            res = self.outcome([START_PROC, line, PACING], end=4600)
            self.assertEqual((res["outcome"], res["popup"]), ("quit", False), line)
            notes = [f for f in res["findings"] if f["title"] in sessions.START_FAILURES]
            self.assertEqual([f["severity"] for f in notes], ["warn"], line)  # kept, no longer as the reason
        # The picture was only seen by the guard (Lepton's copy of the log had stopped).
        self.assertEqual(self.outcome([START_PROC, asks], end=4600, guard_state={"drew": True})["outcome"], "quit")
        # A 2D app never reports a picture: how long it ran decides.
        self.assertEqual(self.outcome([START_PROC, asks], end=4600, is_vr=False)["outcome"], "quit")

        # It never drew, or it ended soon after its start: the line is the reason, as before.
        for kw in ({"end": 4600}, {"end": 1100}, {"end": 1100, "is_vr": False}):
            res = self.outcome([START_PROC, asks], **kw)
            self.assertEqual((res["outcome"], res["cause"]), ("start_failed", "The game asks for OpenXR 1.1"), kw)
            self.assertIn(asks, res["evidence"])
            self.assertEqual(res["findings"][0]["severity"], "error")
        self.assertEqual(self.outcome([START_PROC, asks, PACING], end=1100)["outcome"], "start_failed")

    def test_the_real_ending_decides_once_the_game_ran(self):
        asks = lc(2, 1234, "E", "OpenXR", "xrCreateInstance: XR_ERROR_API_VERSION_UNSUPPORTED")
        lines = [START_PROC, asks, PACING]
        res = self.outcome(lines + [NATIVE_CRASH], crash=TOMBSTONE, end=4600)
        self.assertEqual((res["outcome"], res["signal"]), ("crashed", "SIGSEGV"))
        lost = lc(3000, 1234, "E", "MESA", "error: ZINK: vkQueueSubmit failed (VK_ERROR_DEVICE_LOST)")
        self.assertEqual(self.outcome(lines + [lost], end=4600)["outcome"], "gpu_hang")
        oom = [f"1790000100.2 kernel: Out of memory: Killed process 4321 ({PKG[-15:]}) total-vm:9000000kB"]
        self.assertEqual(self.outcome(lines, kernel=oom, end=4600)["outcome"], "out_of_memory")
        # The launcher's own exit code is no failed start either after an hour of play...
        res = self.outcome([START_PROC, PACING], rc=1, end=4600)
        self.assertEqual(res["outcome"], "quit")
        self.assertIn("error code 1", res["cause"])
        self.assertEqual(self.outcome([START_PROC, PACING, NATIVE_CRASH], rc=1, end=4600)["outcome"], "crashed")
        self.assertEqual(self.outcome([START_PROC], rc=1, end=1010)["outcome"], "start_failed")
        # ...but a launcher that says it could not start the game always means that.
        res = self.outcome(lines, launch_error="Lepton runtime not found on this system.", rc=1, end=4600)
        self.assertEqual((res["outcome"], res["cause"]), ("start_failed", "Lepton runtime not found on this system."))

    def test_a_game_that_drew_and_ended_soon_is_judged_by_its_ending_first(self):
        asks = lc(2, 1234, "E", "OpenXR", "xrCreateInstance: XR_ERROR_API_VERSION_UNSUPPORTED")
        lost = lc(90, 1234, "E", "MESA", "error: ZINK: vkQueueSubmit failed (VK_ERROR_DEVICE_LOST)")
        oom = [f"1790000100.2 kernel: Out of memory: Killed process 4321 ({PKG[-15:]}) total-vm:9000000kB"]
        quit_crash = [lc(69, 1234, "I", "Unity", "System.exit called, status: 0"), NATIVE_CRASH]
        for kw in ({}, {"rc": 1}):
            for lines, more, outcome in (([lost], {}, "gpu_hang"), ([NATIVE_CRASH], {"crash": TOMBSTONE}, "crashed"),
                                         ([], {"kernel": oom}, "out_of_memory"), (quit_crash, {}, "quit"),
                                         ([], {}, "start_failed")):
                res = self.outcome([START_PROC, asks, PACING, *lines], end=1095, **kw, **more)
                self.assertEqual(res["outcome"], outcome, (kw, lines))
                note = next(f for f in res["findings"] if f["title"] == "The game asks for OpenXR 1.1")
                self.assertEqual(note["severity"], "error" if outcome == "start_failed" else "warn", (kw, lines))
        # Without a picture the line stays the reason, whatever came after it.
        res = self.outcome([START_PROC, asks, NATIVE_CRASH], crash=TOMBSTONE, end=1080)
        self.assertEqual((res["outcome"], res["cause"]), ("start_failed", "The game asks for OpenXR 1.1"))

    def test_a_picture_only_androids_own_log_tells_of_counts(self):
        # Lepton's copy of the log ended early, and FrameLoad was down when the game ended: nobody else saw it draw.
        asks = lc(2, 1234, "E", "OpenXR", "xrCreateInstance: XR_ERROR_API_VERSION_UNSUPPORTED")
        system = [START_PROC, asks, PACING]
        res = self.outcome([START_PROC, asks], system=system, end=4600)
        self.assertEqual((res["outcome"], res["drew"]), ("quit", True))
        crash = self.outcome([START_PROC, asks], system=system + [NATIVE_CRASH], crash=[NATIVE_CRASH], rc=1, end=4600)
        self.assertEqual((crash["outcome"], crash["signal"]), ("crashed", "SIGSEGV"))

    def test_a_broken_rule_never_loses_the_session(self):
        from frameload.manager import launchlog
        with patch.object(launchlog, "RULES", [(r"Early-exit(", "error", sessions.START_FAILURES[0], "")] + launchlog.RULES):
            res = self.outcome(["Early-exit"], rc=1, end=1004)
        self.assertEqual((res["outcome"], res["cause"]), ("start_failed", "The container stopped early"))
        self.assertEqual(res["evidence"], ["Early-exit"])
        with patch.object(launchlog, "diagnose", side_effect=KeyError("title")):
            res = self.outcome([START_PROC, PACING, NATIVE_CRASH], crash=TOMBSTONE, end=1080)
        self.assertEqual((res["outcome"], res["findings"]), ("crashed", []))

    def test_a_vr_game_that_ends_within_seconds_without_a_picture(self):
        res = self.outcome([START_PROC, "Exited!"], end=1008)
        self.assertEqual((res["outcome"], res["popup"]), ("closed_early", True))
        self.assertIn("8 s after it started", res["cause"])
        self.assertEqual(self.outcome([START_PROC, PACING], end=1008)["outcome"], "quit")  # it drew
        self.assertEqual(self.outcome([START_PROC], end=1030, is_vr=False)["outcome"], "quit")  # 2D, 30 s

    def test_a_crash_while_quitting_is_a_normal_end(self):
        lines = [START_PROC, PACING, lc(100, 1234, "I", "Unity", "System.exit called, status: 0"),
                 lc(102, 1234, "F", "libc", f"Fatal signal 11 (SIGSEGV), code 1 in tid 1250 (UnityMain), pid 1234 ({PKG})")]
        res = self.outcome(lines)
        self.assertEqual((res["outcome"], res["popup"]), ("quit", False))
        self.assertEqual(res["quit_note"], "it crashed while closing")

    def test_another_process_crashing_is_not_the_games_crash(self):
        other = lc(50, 1500, "F", "libc", "Fatal signal 6 (SIGABRT), code -1 in tid 1501 (binder), pid 1500 (android.hardware.x)")
        unnamed = lc(51, 1600, "F", "libc", "Fatal signal 11 (SIGSEGV), code 1, fault addr 0x0")
        # An unfiltered mirror (Start proc lines present), and logcat's crash buffer, which is never filtered.
        res = self.outcome([START_PROC, PACING, other, unnamed], crash=[other, unnamed])
        self.assertEqual(res["outcome"], "quit")
        self.assertEqual(self.outcome([START_PROC, PACING], crash=[NATIVE_CRASH])["outcome"], "crashed")

    def test_the_kernel_ending_the_game_for_memory(self):
        kernel = [f"1790000100.2 kernel: Out of memory: Killed process 4321 ({PKG[-15:]}) total-vm:9000000kB",
                  "1790000100.3 kernel: Out of memory: Killed process 99 (chrome) total-vm:1kB"]
        res = self.outcome([START_PROC, PACING], kernel=kernel)
        self.assertEqual(res["outcome"], "out_of_memory")
        self.assertEqual(res["evidence"], kernel[:1])
        self.assertEqual(self.outcome([START_PROC, PACING], kernel=kernel[1:])["outcome"], "quit")

    def test_an_unreal_game_that_reached_its_memory_limit(self):
        """Unreal renames its main thread, so the kernel does not name the package."""
        scope = "/user.slice/user-1000.slice/user@1000.service/user.slice/libpod-abc.scope/container"
        limit = [f"1790000100.2 kernel: oom-kill:constraint=CONSTRAINT_MEMCG,nodemask=(null),cpuset=container,mems_allowed=0,"
                 f"oom_memcg={scope},task_memcg={scope},task=MainThread-UE4,pid=1205,uid=110095",
                 "1790000100.3 kernel: Memory cgroup out of memory: Killed process 1205 (MainThread-UE4) total-vm:9000000kB"]
        res = self.outcome([START_PROC, PACING], kernel=limit)
        self.assertEqual((res["outcome"], res["popup"], res["evidence"]), ("out_of_memory", True, limit))
        self.assertIn("memory limit that Freeze Guard gives games", res["cause"])
        # The headset's own memory: such a name could be another game's, its number tells.
        plain = ["1790000100.3 kernel: Out of memory: Killed process 1205 (GameThread) total-vm:9000000kB"]
        self.assertEqual(self.outcome([START_PROC, PACING], kernel=plain)["outcome"], "quit")
        self.assertEqual(self.outcome([START_PROC, PACING], kernel=plain, guard_state={"pids": [120, 1205]})["outcome"], "out_of_memory")
        self.assertEqual(self.outcome([START_PROC, PACING], kernel=plain, guard_state={"pids": [120]})["outcome"], "quit")
        # Not every name with "main" in it, and the count in the container's cgroup is enough by itself.
        other = ["1790000100.3 kernel: Memory cgroup out of memory: Killed process 7 (domain_helper) total-vm:1kB"]
        self.assertEqual(self.outcome([START_PROC, PACING], kernel=other)["outcome"], "quit")
        self.assertEqual(self.outcome([START_PROC, PACING], guard_state={"oom_killed": True})["outcome"], "out_of_memory")


class TestRecords(SessionCase):
    def test_evidence_is_kept_when_the_next_start_erases_it(self):
        start, end = self.session(["Lepton 3.0.5 (rootfs 2026.09.1) starting up at Wed Oct 15", "\x1b[31m" + START_PROC + "\x1b[0m",
                                   PACING, NATIVE_CRASH], crash=TOMBSTONE)
        record = sessions.finalize(PKG, guard_state={"fps": 72.0, "last_frame_age": 3, "drew": True})
        self.assertEqual(record["outcome"], "crashed")
        self.assertEqual((record["start"], record["end"], record["rc"]), (start, end, 0))
        self.assertEqual(record["lepton"], "3.0.5 (rootfs 2026.09.1)")
        self.assertTrue(record["sources"]["crash_log"])
        kept = os.path.join(sessions.SESSION_DIR, PKG)
        with open(os.path.join(kept, "logcat-crash.log"), encoding="utf-8", newline="") as f:
            self.assertNotIn("\r", f.read())  # Lepton's dump runs podman exec -it
        shown = sessions.detail(PKG)
        self.assertNotIn("\x1b", "\n".join(shown["lines"]))

        # The player starts the game again: launch.log is truncated and Lepton deletes its dump.
        self.write("launch.log", "Lepton 3.0.5 (rootfs 2026.09.1) starting up\n")
        self.write(".last_played", f"{end + 60}\n")
        shutil.rmtree(self.dump)
        self.assertEqual(sessions.detail(PKG)["lines"], shown["lines"])
        self.assertIn("libgallium_dri.so", sessions.report_text(PKG))
        self.assertIsNone(sessions.finalize(PKG))  # recorded once

    def test_a_game_that_needs_metas_runtime_is_recorded(self):
        missing = lc(2, 1234, "E", "Unity", 'dlopen failed: library "libOVRPlugin.so" not found')
        self.session([START_PROC, missing], length=20)
        record = sessions.finalize(PKG)
        self.assertEqual((record["outcome"], record["popup"], record["cause"]),
                         ("start_failed", True, "The game needs Meta's runtime"))
        self.assertEqual(record["evidence"], [missing])
        # What Happened, Launch Log and the report all read the same line.
        self.assertIn("Port & Play", json.dumps(sessions.detail(PKG)["findings"]))
        self.assertIn("Port & Play", json.dumps(sessions.detail(PKG, source="live")["findings"]))
        self.assertIn("The game needs Meta's runtime", sessions.report_text(PKG))

    def test_the_compatibility_report_of_a_played_game_with_such_a_line(self):
        from frameload.manager import compat_reports
        asks = lc(2, 1234, "E", "OpenXR", "xrCreateInstance: XR_ERROR_API_VERSION_UNSUPPORTED")
        drew = {"fps": 72.0, "last_frame_age": 1, "drew": True}
        self.session([START_PROC, asks, PACING], length=3600)
        self.assertEqual(compat_reports.rating(sessions.finalize(PKG, guard_state=drew)), "working")
        self.session([START_PROC, asks, PACING, NATIVE_CRASH], length=3600, ago=5)
        record = sessions.finalize(PKG, guard_state=drew)
        self.assertEqual((record["outcome"], compat_reports.rating(record)), ("crashed", "partial"))
        self.session([START_PROC, asks], length=3600, ago=3)  # an hour of black
        self.assertEqual(compat_reports.rating(sessions.finalize(PKG, guard_state={"drew": False})), "broken")

    def test_each_gpu_hang_takes_the_next_graphics_step(self):
        from frameload.manager.tuning import TuningManager
        hang = lc(40, 1234, "E", "MESA", "error: ZINK: vkQueueSubmit failed (VK_ERROR_DEVICE_LOST)")
        self.session([START_PROC, PACING, hang])
        with patch.object(TuningManager, "effective_settings", return_value={"foveation": "gaze"}), \
                patch.object(TuningManager, "save_game_tuning") as save:
            record = sessions.finalize(PKG)
        self.assertEqual(record["outcome"], "gpu_hang")
        save.assert_called_once_with(PKG, {"foveation": "off"})
        self.assertEqual(record["auto_fix"], "foveation_off")
        self.assertIn("turned off Foveated rendering", record["advice"])

        # Hung again with foveation off: the driver draws straight to memory next time.
        self.session([START_PROC, PACING, hang], ago=5)
        with patch.object(TuningManager, "effective_settings",
                          return_value={"foveation": "off", "gpu_driver": "default"}), \
                patch.object(TuningManager, "save_game_tuning") as save:
            record = sessions.finalize(PKG)
        save.assert_called_once_with(PKG, {"gpu_driver": "sysmem"})
        self.assertEqual(record["auto_fix"], "gpu_sysmem")
        self.assertIn("Direct to memory", record["advice"])

        # Both already set: nothing to change, and the advice no longer promises a cure from them.
        self.session([START_PROC, PACING, hang], ago=3)
        with patch.object(TuningManager, "effective_settings",
                          return_value={"foveation": "off", "gpu_driver": "sysmem"}), \
                patch.object(TuningManager, "save_game_tuning") as save:
            record = sessions.finalize(PKG)
        save.assert_not_called()
        self.assertEqual(record["auto_fix"], "")
        self.assertIn("already off", record["advice"])
        self.assertIn("FramePort", record["advice"])
        self.dep["installed_by"] = "frameport"
        self.assertEqual(sessions._fix_after_gpu_hang(PKG, self.dep), "")

    def test_a_stopped_games_log_comes_from_the_copy_stop_took(self):
        start, end = self.session([START_PROC])
        snapshot = self.write(".stop_logcat.log", lc(9, 1234, "E", "SRCENG", "Unable to load gameinfo.txt") + "\n")
        os.utime(snapshot, (end, end))
        record = sessions.finalize(PKG)
        self.assertTrue(record["sources"]["main_log"])
        self.assertIn("Unable to load gameinfo.txt", sessions.report_text(PKG, full=True))

    def test_uninstalling_forgets_the_mute_too(self):
        _, end = self.session([START_PROC, PACING, NATIVE_CRASH], crash=TOMBSTONE)
        sessions.finalize(PKG)
        sessions.acknowledge(PKG, end, mute=True)
        sessions.forget(PKG)
        self.assertNotIn(PKG, sessions._muted())

    def test_sessions_ended_while_the_dialog_was_off_never_pop_up(self):
        self.session([START_PROC, PACING, NATIVE_CRASH], crash=TOMBSTONE)
        with patch.object(sessions, "_dialog_on", return_value=False):
            record = sessions.finalize(PKG)
        self.assertEqual(record["outcome"], "crashed")
        self.assertFalse(record["popup"])
        self.assertEqual(sessions.pending(), [])

    def test_a_newer_start_leaves_the_log_alone(self):
        start, end = self.session([START_PROC, PACING, NATIVE_CRASH])
        self.write(".last_played", f"{end + 30}\n")  # started again before FrameLoad looked
        self.assertIsNone(sessions.finalize(PKG))

    def test_alerts_until_dismissed_muted_or_old(self):
        self.assertEqual(sessions.pending(), [])
        _, end = self.session([START_PROC, PACING, NATIVE_CRASH], crash=TOMBSTONE)
        sessions.finalize(PKG)
        alerts = sessions.pending()
        self.assertEqual([(a["package"], a["outcome"]) for a in alerts], [(PKG, "crashed")])
        self.assertEqual(sessions.pending(now=end + 3 * 86400 + 1), [])  # three days later nobody is asked
        self.assertTrue(sessions.acknowledge(PKG, end))
        self.assertEqual(sessions.pending(), [])
        self.assertTrue(sessions.summary(PKG)["abnormal"])  # its page still has What Happened

        sessions.acknowledge(PKG, mute=True)  # Don't Show for This Game
        self.session([START_PROC, PACING, NATIVE_CRASH], ago=5)
        self.assertEqual(sessions.finalize(PKG)["outcome"], "crashed")
        self.assertEqual(sessions.pending(), [])
        self.assertTrue(sessions.load(PKG)["muted"])
        sessions.acknowledge(PKG, mute=False)
        self.assertEqual(len(sessions.pending()), 1)

        _, end = self.session([START_PROC, PACING], ago=1)  # a normal end replaces it, without a dialog
        self.assertEqual(sessions.finalize(PKG)["outcome"], "quit")
        self.assertEqual(sessions.pending(), [])
        self.assertFalse(sessions.summary(PKG)["abnormal"])

    def test_a_player_stop_keeps_a_fresh_guard_marker(self):
        sessions.mark_stop(PKG, "guard", "frozen", "Its picture had not changed for 30 s.")
        self.assertFalse(sessions.mark_stop(PKG, "player"))  # the guard's own call to Stop
        with open(os.path.join(sessions.SESSION_DIR, f"{PKG}.stop.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["by"], "guard")
        self.assertTrue(sessions.mark_stop(PKG, "player", now=time.time() + 20))  # later: the player's own

    def test_stop_notes_who_stopped_the_game(self):
        running = {"lepton-steamlaunch-4242"}

        def fake_run(cmd, **kwargs):
            result = type("R", (), {"stdout": "", "returncode": 0})()
            if cmd[:2] == ["podman", "ps"]:
                result.stdout = "\n".join(running)
            elif cmd[:2] == ["podman", "kill"]:
                running.discard(cmd[2])
            return result

        with patch("subprocess.run", side_effect=fake_run), patch("time.sleep"):
            self.assertTrue(GameLauncher.stop(PKG)["stopped"])
        with open(os.path.join(sessions.SESSION_DIR, f"{PKG}.stop.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["by"], "player")
        start, end = self.session([START_PROC, PACING, NATIVE_CRASH], ago=0)
        record = sessions.finalize(PKG)
        self.assertEqual((record["outcome"], record["popup"]), ("stopped_player", False))
        self.assertFalse(os.path.exists(os.path.join(sessions.SESSION_DIR, f"{PKG}.stop.json")))  # used up

    def test_a_restart_in_the_middle_of_a_game(self):
        start, end = self.session([START_PROC, PACING])
        sessions.finalize(PKG)
        self.write(".last_played", f"{end + 100}\n")  # started again, and then the headset rebooted
        self.write("launch.log", START_PROC + "\n" + PACING + "\n")
        self.kernel = ["1790000100.1 kernel: msm_dpu: hangcheck detected gpu lockup"]
        self.assertIsNone(sessions.record_interrupted(PKG, boot=end + 50))  # booted before it started
        record = sessions.record_interrupted(PKG, boot=end + 400)
        self.assertEqual(record["outcome"], "interrupted")
        self.assertEqual(record["headline"], "Test Game was running when the headset restarted")
        self.assertIn("graphics processor hung", record["cause"])
        self.assertTrue(record["popup"])
        self.assertIsNone(sessions.record_interrupted(PKG, boot=end + 400))  # once

    def test_a_session_whose_launcher_could_not_note_its_end(self):
        start, end = self.session([START_PROC, PACING])
        sessions.finalize(PKG)
        self.write(".last_played", f"{end + 100}\n")  # the next one: its launcher was killed with it
        self.write("launch.log", START_PROC + "\n" + PACING + "\n")
        now = end + 700
        self.assertIsNone(sessions.finalize(PKG, {"start": end + 100, "ended": 0}, now=now))  # started again meanwhile
        self.assertIsNone(sessions.finalize(PKG, {"start": start, "ended": now}, now=now))
        record = sessions.finalize(PKG, {"start": end + 100, "ended": now, "drew": True}, now=now)
        self.assertEqual((record["outcome"], record["start"], record["end"], record["end_source"]), ("quit", end + 100, now, "guard"))
        self.assertIsNone(sessions.record_interrupted(PKG, boot=now + 9000))  # the headset restarted hours later

        # Nobody saw it end, but its log had long been silent when the headset went off.
        self.write(".last_played", f"{now + 10}\n")
        log = self.write("launch.log", START_PROC + "\n")
        os.utime(log, (now + 500, now + 500))
        with patch.object(sessions, "previous_boot_end", return_value=now + 5000):
            self.assertIsNone(sessions.record_interrupted(PKG, boot=now + 9000))
        with patch.object(sessions, "previous_boot_end", return_value=now + 520):
            self.assertEqual(sessions.record_interrupted(PKG, boot=now + 9000)["outcome"], "interrupted")

    def test_a_clock_that_ran_ahead(self):
        ahead = 40 * 86400
        start, end = self.session([START_PROC, PACING], ago=-ahead)  # the clock says next month
        with patch.object(sessions.time, "time", return_value=end + 5):
            self.assertEqual(sessions.finalize(PKG)["end"], end)
        self.assertIsNone(sessions.finalize(PKG))  # it is right again: that session is still recorded once
        _, end = self.session([START_PROC, PACING, NATIVE_CRASH], ago=20)
        self.assertEqual(sessions.finalize(PKG)["end"], end)
        self.assertEqual(len(sessions.pending()), 1)

        # A restart in the middle of a game, after a session from the future.
        self.write(".session_end", f"{start} {start + 300} 0\n")
        with open(sessions._record_path(PKG), "w", encoding="utf-8") as f:
            json.dump({"start": start, "end": start + 300}, f)
        now = int(time.time())
        self.write(".last_played", f"{now - 500}\n")
        self.write(".playtime", "")
        self.assertEqual(sessions.record_interrupted(PKG, boot=now - 100)["outcome"], "interrupted")

    def test_a_clock_put_right_in_the_middle_of_a_game_makes_no_session_of_years(self):
        self.session([START_PROC, PACING], length=3 * 365 * 86400)
        record = sessions.finalize(PKG)
        self.assertEqual((record["outcome"], record["duration"]), ("quit", 0))
        self.assertEqual(record["cause"], "It closed normally.")
        self.assertFalse(compat_reports.says_something(record))  # nobody knows how long it ran
        self.session([START_PROC, PACING], rc=1, length=3 * 365 * 86400, ago=5)  # it drew: it did not fail to start
        record = sessions.finalize(PKG)
        self.assertEqual((record["outcome"], record["popup"]), ("quit", False))

    def test_a_first_start_with_the_clock_ahead_does_not_silence_every_session(self):
        self.records_since(time.time() + 90 * 86400)
        self.assertLess(sessions._records_since(), time.time() + 1)
        self.session([START_PROC, PACING, NATIVE_CRASH], ago=-1)
        self.assertTrue(sessions.finalize(PKG)["popup"])
        self.records_since(time.time() + 600)  # a clock that is only a little off is left alone
        self.assertGreater(sessions._records_since(), time.time() + 500)

    def test_a_session_that_cannot_be_judged_is_recorded_once(self):
        _, end = self.session([START_PROC, PACING])
        with patch.object(sessions, "classify", side_effect=ValueError("odd log")) as classify:
            for _ in range(3):
                sessions.sweep([{"package": PKG}], live=())
            self.assertEqual(classify.call_count, 1)
        record = sessions.load(PKG)
        self.assertEqual((record["outcome"], record["end"], record["popup"]), ("unknown", end, False))
        self.assertIn("odd log", record["cause"])
        self.assertIn("odd log", sessions.report_text(PKG))
        self.assertIn(PACING, sessions.detail(PKG)["lines"])
        self.session([START_PROC, PACING], ago=5)  # the next one is judged again
        self.assertEqual(sessions.finalize(PKG)["outcome"], "quit")

    def test_a_full_drive_is_not_written_to_every_30_s(self):
        self.addCleanup(sessions._failed.clear)
        self.session([START_PROC, PACING])
        full = OSError(28, "No space left on device")
        now, tries = time.time(), []
        with patch.object(sessions, "_copy_launch_log", side_effect=full) as copy, patch.object(sessions, "_write_json", side_effect=full):
            for t in range(0, 8000, 30):
                before = copy.call_count
                self.assertIsNone(sessions.finalize(PKG, now=now + t))
                if copy.call_count > before:
                    tries.append(t)
        self.assertEqual(tries, [0, 30, 330, 3930, 7530])
        self.assertIsNone(sessions.finalize(PKG, now=now + 8000))
        self.assertEqual(sessions.finalize(PKG, now=now + 12000)["outcome"], "quit")  # there is room again

    def test_a_log_of_hundreds_of_megabytes_is_not_read_whole(self):
        with patch.object(sessions, "LOG_COPY_MAX", 120000), patch.object(sessions, "LOG_TAIL_BYTES", 20000), \
                patch.object(sessions, "LOG_BLOCK", 7000):
            missing = lc(30, 1234, "E", "Unity", 'dlopen failed: library "libOVRPlugin.so" not found')
            noise = [lc(i % 60, 1234, "I", "Unity", f"line {i} " + "y" * 60) for i in range(3000)]
            path = self.write("launch.log", "\n".join([START_PROC, *noise[:1500], missing, PACING, *noise[1500:]]) + "\n")
            text = sessions.cut_log(path)
            self.assertLess(len(text), 60000)
            for line in (START_PROC, missing, PACING, noise[-1], noise[5]):
                self.assertTrue(line + "\n" in text, line)
            self.assertFalse("line 700 " in text)
            live = sessions.detail(PKG, source="live")
            self.assertTrue(live["truncated"])
            self.assertIn("The game needs Meta's runtime", json.dumps(live["findings"]))  # named in its middle only
            self.assertLess(len(sessions.report_text(PKG, full=True, source="live")), 65000)
            # A log without line ends, and one that ends within a line.
            self.write("launch.log", "z" * 300000 + "\npacing")
            self.assertTrue(sessions.cut_log(path).endswith("pacing"))
        self.assertIsNone(sessions.cut_log(os.path.join(self.tmp, "nothing")))

    def test_a_long_log_that_is_emptied_while_it_is_read(self):
        path = self.write("launch.log", "a plain line\n" * 20000)
        keep = sessions._lines_to_keep

        def started_again(block):
            open(path, "w").close()  # launch.sh empties the log
            return keep(block)
        out = []
        with patch.object(sessions, "LOG_COPY_MAX", 120000), patch.object(sessions, "LOG_TAIL_BYTES", 20000), \
                patch.object(sessions, "LOG_BLOCK", 30000), patch.object(sessions, "_lines_to_keep", side_effect=started_again):
            reader = threading.Thread(target=lambda: out.append(sessions.cut_log(path)), daemon=True)
            reader.start()
            reader.join(5)
            self.assertTrue(out, "cut_log goes on for ever")
        self.assertTrue(out[0].startswith("a plain line\n"))

    def test_a_launcher_that_could_not_start_lepton(self):
        self.write(".launch_error", "Lepton runtime not found on this system.\n")
        record = sessions.finalize(PKG)
        self.assertEqual(record["outcome"], "start_failed")
        self.assertEqual(record["cause"], "Lepton runtime not found on this system.")
        self.assertIn("self-test under System", record["advice"])

    def test_sessions_from_before_frameload_kept_records_are_recorded_as_seen(self):
        shutil.rmtree(sessions.SESSION_DIR)  # the first start of a FrameLoad that keeps records
        self.session([START_PROC, PACING, NATIVE_CRASH], crash=TOMBSTONE)
        made = sessions.catch_up([{"package": PKG}], live=set())
        self.assertEqual(made[0]["outcome"], "crashed")
        self.assertEqual(sessions.pending(), [])  # an update does not greet the player with an old crash
        self.assertTrue(sessions.summary(PKG)["abnormal"])  # but its page has What Happened

        self.records_since(time.time() - 5)
        self.session([START_PROC, PACING, NATIVE_CRASH], ago=2)  # ended while FrameLoad was not running
        self.assertEqual(sessions.catch_up([{"package": PKG}], live={PKG}), [])  # a running game is left alone
        sessions.catch_up([{"package": PKG}], live=set())
        self.assertEqual(len(sessions.pending()), 1)

    def test_report_for_copying(self):
        home = sessions.HOME
        noise = "\n".join(f"12:00:{i % 60:02d} line {i} " + "x" * 90 for i in range(100000))  # about 10 MB
        self.session(["Lepton 3.0.5 (rootfs 2026.09.1) starting up", START_PROC, PACING,
                      f"\x1b[32mloading {home}/Applications/quest-frame/{PKG}/lepton-app/game.apk\x1b[0m",
                      "connected to 192.168.1.23:5050, mac aa:bb:cc:dd:ee:ff, steam 76561198012345678",
                      noise, NATIVE_CRASH], crash=TOMBSTONE)
        sessions.finalize(PKG)
        text = sessions.report_text(PKG)
        self.assertLessEqual(len(text), sessions.COPY_MAX_CHARS)
        for part in ("FrameLoad session report", f"FrameLoad {__version__}", "Test Game", PKG, "Ported with FramePort",
                     "Lepton: 3.0.5 (rootfs 2026.09.1)", "Test Game crashed", "libgallium_dri.so", "Crash backtrace:"):
            self.assertIn(part, text)
        full = sessions.report_text(PKG, full=True)
        self.assertGreater(len(full), sessions.COPY_MAX_CHARS)
        self.assertIn("~/Applications/quest-frame", full)
        for secret in (home + os.sep + "Applications", home + "/Applications", "192.168.1.23", "aa:bb:cc:dd:ee:ff",
                       "76561198012345678", "\x1b"):
            self.assertNotIn(secret, full)
            self.assertNotIn(secret, text)

    def test_report_of_the_current_log(self):
        self.write("launch.log", "Lepton 3.0.5 (rootfs 1) starting up\nApp installation failed!\n")
        text = sessions.report_text(PKG, source="live")
        self.assertIn("no finished session recorded", text)
        self.assertIn("Android refused to install the APK", text)
        self.assertIn("App installation failed!", text)


class TestTheGamesRecord(SessionCase):
    """What a finished session changes on the game itself: deployment.json and the launcher of its next start."""

    HANG = lc(400, 1234, "E", "MESA", "error: ZINK: vkQueueSubmit failed (VK_ERROR_DEVICE_LOST)")
    ASKS_90 = lc(3, 1234, "I", "FrameBridge", "FrameBridge: refresh rate: app asked for 90.0 Hz, requested 90.0 Hz: "
                                              "result -1000101000")

    def setUp(self):
        super().setUp()
        from frameload.manager import compat_reports, quality
        from frameload.manager.tuning import DEFAULTS, TuningManager
        self.tuning = TuningManager
        self.write("deployment.json", json.dumps(dict(self.dep, hand_tracking="none", settings={})))
        for p in (patch.object(InstalledManager, "get_game", side_effect=self.stored),
                  patch.object(TuningManager, "get_global_tuning", side_effect=lambda: DEFAULTS.copy()),
                  patch.object(TuningManager, "recommended_settings", return_value={}),
                  patch.object(quality, "enabled", return_value=True), patch.object(compat_reports, "report")):
            p.start()
            self.addCleanup(p.stop)

    def stored(self, pkg=PKG):
        try:
            with open(os.path.join(self.base, "deployment.json"), encoding="utf-8") as f:
                return json.load(f)
        except OSError:
            return None

    def launcher(self):
        with open(os.path.join(self.base, "launch.sh"), encoding="utf-8") as f:
            return f.read()

    def fixed(self, record):
        """The dialog and the report say foveation is off: the record and the launcher must say so too."""
        self.assertEqual((record["outcome"], record["auto_fix"]), ("gpu_hang", "foveation_off"))
        self.assertIn("turned off Foveated rendering", record["advice"])
        self.assertEqual(record["settings"]["foveation"], "gaze")  # what the session ran with
        self.assertEqual(self.stored()["settings"].get("foveation"), "off")
        self.assertIn("export VK_INSTANCE_LAYERS=''", self.launcher())

    def test_the_fix_after_a_hang_survives_the_rate_the_game_asked_for(self):
        self.session([START_PROC, self.ASKS_90, PACING, self.HANG], length=600)
        self.fixed(sessions.finalize(PKG))
        self.assertEqual(self.stored()["game_refresh_rate"], 90)
        with open(os.path.join(self.base, ".refresh_rate"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "90\n")

    def test_the_fix_after_a_hang_survives_automatic_quality(self):
        self.tuning.update_dep(PKG, lambda dep: dep.update(auto_quality={"scale": 1.2}))
        self.session([START_PROC, self.ASKS_90, PACING, self.HANG], length=600)
        record = sessions.finalize(PKG)
        self.fixed(record)
        self.assertEqual(self.stored()["auto_quality"]["scale"], 1.0)
        self.assertEqual(self.stored()["game_refresh_rate"], 90)
        self.assertIn("back to 1.0x", record["quality"])

    def test_a_hang_soon_after_the_first_picture_is_fixed_whatever_else_the_log_says(self):
        asks = lc(2, 1234, "E", "Unity", "XR_ERROR_API_VERSION_UNSUPPORTED, trying OpenXR 1.0")
        self.session([START_PROC, asks, PACING, self.HANG], length=95)
        self.fixed(sessions.finalize(PKG, {"drew": True}))
        self.session([START_PROC, asks, PACING, self.HANG], length=95, ago=5)
        self.assertEqual(sessions.finalize(PKG, {"drew": True})["auto_fix"], "gpu_sysmem")

    def test_a_session_nobody_watched_is_recorded_with_the_picture_its_log_shows(self):
        from frameload.manager import compat_reports
        self.session([START_PROC], length=3600)
        self.write("logcat-main.log", "\n".join([START_PROC, PACING]) + "\n", base=self.dump)
        record = sessions.finalize(PKG)  # caught up when FrameLoad started: no guard saw it
        self.assertEqual((record["outcome"], record["frames"]["drew"]), ("quit", True))
        self.assertEqual(compat_reports.rating(record), "working")
        self.session([START_PROC], length=3600, rc=143, ago=8)  # ended with Steam's Exit game
        record = sessions.finalize(PKG)
        self.assertEqual((record["outcome"], record["frames"]["drew"]), ("closed_by_steam", True))
        os.remove(os.path.join(self.dump, "logcat-main.log"))
        self.session([START_PROC], length=3600, ago=5)
        self.assertIsNone(sessions.finalize(PKG)["frames"]["drew"])  # nothing tells

    def test_the_second_hang_takes_the_second_step(self):
        self.session([START_PROC, self.ASKS_90, PACING, self.HANG], length=600)
        self.fixed(sessions.finalize(PKG))
        self.session([START_PROC, PACING, self.HANG], length=600, ago=5)
        self.assertEqual(sessions.finalize(PKG)["auto_fix"], "gpu_sysmem")
        self.assertEqual(self.stored()["settings"], {"foveation": "off", "gpu_driver": "sysmem"})
        self.assertIn("sysmem", self.launcher())

    def test_a_setting_saved_while_the_evidence_is_copied_is_kept(self):
        def slow(*args, **kwargs):  # the player saves in the dashboard meanwhile
            self.tuning.save_game_tuning(PKG, {"haptic_scale": 0.5})
            return []
        self.session([START_PROC, self.ASKS_90, PACING, self.HANG], length=600)
        with patch.object(sessions, "kernel_lines", side_effect=slow):
            self.fixed(sessions.finalize(PKG))
        self.assertEqual(self.stored()["settings"], {"haptic_scale": 0.5, "foveation": "off"})
        self.assertEqual(self.stored()["game_refresh_rate"], 90)

        # The setting the fix is about: the player's choice stays, and no fix is claimed.
        def chosen(*args, **kwargs):
            self.tuning.save_game_tuning(PKG, {"gpu_driver": "nolrz"})
            return []
        self.session([START_PROC, PACING, self.HANG], length=600, ago=5)
        with patch.object(sessions, "kernel_lines", side_effect=chosen):
            record = sessions.finalize(PKG)
        self.assertEqual((record["outcome"], record["auto_fix"]), ("gpu_hang", ""))
        self.assertEqual(self.stored()["settings"]["gpu_driver"], "nolrz")

    def test_a_game_stopped_to_be_moved_or_uninstalled_is_left_alone(self):
        self.tuning.update_dep(PKG, lambda dep: dep.update(auto_quality={"scale": 1.2}))
        before = self.stored()
        slow = [lc(10 + i, 1234, "I", "FrameBridge", "FrameBridge: pacing: 40.0 fps, x") for i in range(30)]
        for ago, kind in ((9, "move"), (6, "uninstall")):
            _, end = self.session([START_PROC, self.ASKS_90, PACING] + slow, length=600, ago=ago)
            sessions.mark_stop(PKG, "frameload", kind, "It was stopped.", now=end)
            self.assertEqual(sessions.finalize(PKG)["outcome"], "stopped_frameload")
            self.assertEqual(self.stored(), before)
            self.assertFalse(os.path.exists(os.path.join(self.base, "launch.sh")))
        self.session([START_PROC, self.ASKS_90, PACING] + slow, length=600, ago=3)  # any other end changes it
        self.assertIn("resolution down", sessions.finalize(PKG)["quality"])
        self.assertEqual((self.stored()["game_refresh_rate"], self.stored()["auto_quality"]["scale"]), (90, 1.1))

    def test_a_game_uninstalled_while_its_session_is_recorded_does_not_come_back(self):
        def uninstalled(*args, **kwargs):
            shutil.rmtree(self.base)
            return []
        self.session([START_PROC, self.ASKS_90, PACING, self.HANG], length=600)
        with patch.object(sessions, "kernel_lines", side_effect=uninstalled):
            record = sessions.finalize(PKG)
        self.assertEqual((record["outcome"], record["auto_fix"]), ("gpu_hang", ""))  # no fix is claimed
        self.assertFalse(os.path.exists(self.base))


class TestSessionRoutes(SessionCase):
    def setUp(self):
        super().setUp()
        self.local = True
        for p in (patch.object(FrameLoadApiHandler, "client_is_local", side_effect=lambda: self.local),
                  patch.object(access, "PAIRED_FILE", os.path.join(self.tmp, "paired.json")),
                  patch("frameload.server.get_system_summary", return_value={}),
                  patch.object(sessions, "HOME", self.tmp)):
            p.start()
            self.addCleanup(p.stop)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FrameLoadApiHandler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        _, self.end = self.session([START_PROC, PACING, NATIVE_CRASH], crash=TOMBSTONE)
        sessions.finalize(PKG)

    def request(self, method, path, body=None, cookie=""):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=20)
        try:
            payload = json.dumps(body).encode() if body is not None else None
            headers = {"Cookie": cookie} if cookie else {}
            if payload is not None:
                headers["Content-Length"] = str(len(payload))
            conn.request(method, path, body=payload, headers=headers)
            resp = conn.getresponse()
            return resp.status, dict(resp.getheaders()), resp.read()
        finally:
            conn.close()

    def test_dialog_routes(self):
        status, _, body = self.request("GET", "/api/system")
        self.assertEqual(status, 200)
        info = json.loads(body)
        self.assertTrue(info["session_dialog"])
        self.assertEqual([a["package"] for a in info["session_alerts"]], [PKG])

        self.assertEqual(self.request("GET", "/api/sessions/bad..pkg")[0], 400)
        self.assertEqual(self.request("GET", "/api/sessions/com.not.installed")[0], 404)
        status, _, body = self.request("GET", f"/api/sessions/{PKG}")
        detail = json.loads(body)
        self.assertEqual((status, detail["record"]["outcome"], detail["client_local"]), (200, "crashed", True))
        self.assertIn("Test Game crashed", detail["copy_text"])
        self.assertTrue(detail["excerpt"])
        live = json.loads(self.request("GET", f"/api/sessions/{PKG}?source=live")[2])
        self.assertFalse(live["session"])

        status, headers, body = self.request("GET", f"/api/sessions/{PKG}/report.txt")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "text/plain; charset=utf-8")
        self.assertRegex(headers["Content-Disposition"], rf'^attachment; filename="frameload-{PKG}-\d{{8}}-\d{{6}}\.txt"$')
        self.assertEqual((headers["Cache-Control"], headers["X-Content-Type-Options"]), ("no-store", "nosniff"))
        self.assertIn(b"FrameLoad session report", body)

        status, _, body = self.request("POST", "/api/sessions/save", {"package": PKG})
        saved = json.loads(body)
        self.assertEqual(status, 200)
        self.assertEqual(os.path.dirname(saved["path"]), os.path.join(self.tmp, "Downloads"))
        self.assertTrue(os.path.isfile(saved["path"]))

        self.assertEqual(self.request("POST", "/api/sessions/seen", {"package": PKG, "end": "soon"})[0], 200)
        self.assertEqual(len(json.loads(self.request("GET", "/api/system")[2])["session_alerts"]), 1)  # not that one
        self.assertEqual(self.request("POST", "/api/sessions/seen", {"package": PKG, "end": self.end})[0], 200)
        self.assertEqual(json.loads(self.request("GET", "/api/system")[2])["session_alerts"], [])

    def test_other_devices(self):
        self.local = False
        self.assertEqual(self.request("GET", f"/api/sessions/{PKG}")[0], 401)
        self.assertEqual(self.request("GET", f"/api/sessions/{PKG}/report.txt")[0], 401)
        self.assertEqual(self.request("POST", "/api/sessions/seen", {"package": PKG})[0], 401)
        token = access.redeem(access.new_code()["code"], "Phone")
        cookie = f"{access.COOKIE_NAME}={token}"
        status, _, body = self.request("GET", f"/api/sessions/{PKG}", cookie=cookie)
        self.assertFalse(json.loads(body)["client_local"])  # the phone downloads report.txt instead
        self.assertEqual(self.request("GET", f"/api/sessions/{PKG}/report.txt", cookie=cookie)[0], 200)
        self.assertEqual(self.request("POST", "/api/sessions/save", {"package": PKG}, cookie=cookie)[0], 403)


if __name__ == "__main__":
    unittest.main()
