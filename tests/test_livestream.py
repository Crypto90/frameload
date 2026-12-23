import json
import os
import queue
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import tests  # noqa: F401 - first: a throwaway home folder and no network

from frameload.server import FrameLoadApiHandler, FrameLoadHTTPServer  # noqa: E402
from frameload.system import livestream as live  # noqa: E402


def box(kind, payload=b""):
    return struct.pack(">I4s", 8 + len(payload), kind.encode()) + payload


def full(kind, version, flags, payload=b""):
    return box(kind, bytes([version]) + flags.to_bytes(3, "big") + payload)


def moof(first_flags=None, track=1, default_flags=None):
    tf_flags = 0x20 if default_flags is not None else 0
    tfhd = full("tfhd", 0, tf_flags, struct.pack(">I", track) + (struct.pack(">I", default_flags)
                                                                 if default_flags is not None else b""))
    if first_flags is not None:
        trun = full("trun", 0, 0x4, struct.pack(">II", 1, first_flags))
    else:
        trun = full("trun", 0, 0, struct.pack(">I", 1))
    return box("moof", box("traf", tfhd + trun))


def init_segment():
    tkhd = full("tkhd", 0, 3, struct.pack(">III", 0, 0, 1) + b"\0" * 60)
    hdlr = full("hdlr", 0, 0, b"\0\0\0\0vide" + b"\0" * 12)
    trak = box("trak", tkhd + box("mdia", hdlr))
    avcc = b"avcC" + bytes([1, 0x64, 0x00, 0x28])
    return box("ftyp", b"isom") + box("moov", trak + box("stsd", avcc)), trak


class TestLiveStream(unittest.TestCase):
    def test_keyframes_and_codecs(self):
        init, _ = init_segment()
        self.assertEqual(live.video_track(init), 1)
        self.assertEqual(live.codecs(init), "avc1.640028")
        self.assertTrue(live.is_keyframe(moof(first_flags=0), 1))
        self.assertFalse(live.is_keyframe(moof(first_flags=live.SAMPLE_NON_SYNC), 1))
        self.assertTrue(live.is_keyframe(moof(default_flags=0), 1))
        self.assertFalse(live.is_keyframe(moof(first_flags=0, track=2), 1))  # the sound track says nothing

    def test_splitter_cuts_init_and_fragments_whatever_the_reads(self):
        init, _ = init_segment()
        frag = moof(first_flags=0) + box("mdat", b"x" * 50)
        stream = init + frag + frag
        out = []
        splitter = live.Splitter()
        for i in range(0, len(stream), 7):  # odd read sizes
            out += splitter.feed(stream[i:i + 7])
        self.assertEqual([k for k, _ in out], ["init", "fragment", "fragment"])
        self.assertEqual(out[0][1], init)
        self.assertEqual(out[1][1], frag)

    def test_the_script_uses_the_headset_view_and_the_outputs_monitor(self):
        text = live.script("/dev/video99", "720p", None)
        self.assertIn('-f v4l2 -input_format rgb24 -i "/dev/video99"', text)
        self.assertIn('"$sink.monitor"', text)
        self.assertIn("libx264", text)
        self.assertIn("nice -n 10", text)
        self.assertIn("frag_duration", text)


@unittest.skipIf(os.name == "nt" or not shutil.which("bash"), "the encoder is a bash script")
class TestViewers(unittest.TestCase):
    """The real stream with a stand-in encoder: a script that prints the init segment, then keyframe fragments."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.init, _ = init_segment()
        self.fragment = moof(first_flags=0) + box("mdat", b"x" * 60000)
        for name, data in (("init", self.init), ("fragment", self.fragment)):
            with open(os.path.join(self.tmp, name), "wb") as f:
                f.write(data)
        # Runs until the file "end" exists. About 500 fragments a second: a viewer's queue is full in half a second.
        self.script = f"cd {self.tmp}; cat init; while [ ! -e end ]; do cat fragment; sleep 0.002; done"
        self.procs = []
        popen = subprocess.Popen

        def started(*args, **kwargs):
            self.procs.append(popen(*args, **kwargs))
            return self.procs[-1]

        for p in (patch.object(live, "script", side_effect=lambda *a: self.script), patch.object(live, "venc", return_value=None),
                  patch.object(live.subprocess, "Popen", side_effect=started),
                  patch("frameload.system.screenshot.device", return_value="/dev/null")):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.stop_everything)

    def stop_everything(self):
        open(os.path.join(self.tmp, "end"), "w").close()
        for proc in self.procs:
            proc.kill()
            proc.wait()
            proc.stdout.close()
            proc.stderr.close()
        live.LiveStream.lock = threading.Lock()  # a test that failed must not hang the next one
        live.LiveStream.proc, live.LiveStream.viewers = None, []

    def within(self, seconds, action, *args):
        """What action returns; fails when it takes longer (a call that waits for a viewer never returns)."""
        out = queue.Queue()

        def run():
            try:
                out.put(action(*args))
            except Exception as e:
                out.put(e)
        threading.Thread(target=run, daemon=True).start()
        try:
            result = out.get(timeout=seconds)
        except queue.Empty:
            self.fail(f"{action.__name__} hangs")
        if isinstance(result, Exception):
            raise result
        return result

    def watch(self, quality="720p", choose=False):
        return self.within(8, live.LiveStream.subscribe, quality, choose)

    def wait_until(self, condition, seconds=8):
        deadline = time.time() + seconds
        while not condition():
            self.assertLess(time.time(), deadline, "timed out")
            time.sleep(0.02)

    def entries(self, feed):
        out = []
        while not feed.empty():
            out.append(feed.get_nowait())
        return out

    def test_a_viewer_who_stops_reading_is_dropped_and_nobody_else_notices(self):
        init, gop, stuck = self.watch()
        self.assertEqual((init, gop[0]), (self.init, self.fragment))
        self.wait_until(lambda: stuck not in live.LiveStream.viewers)
        self.wait_until(lambda: not stuck.empty())
        self.assertEqual(self.entries(stuck), [None])  # told to reconnect, not fed 24 s of old picture first
        _, _, feed = self.watch()  # the same stream goes on
        self.assertEqual(feed.get(timeout=3), self.fragment)
        self.assertEqual(len(self.procs), 1)
        self.within(3, live.LiveStream.unsubscribe, stuck)
        self.within(3, live.LiveStream.unsubscribe, feed)

    def test_stop_another_quality_and_the_encoders_end_with_a_full_queue(self):
        # An encoder that fills the viewer's queue exactly and then waits, so the end itself meets a full queue.
        self.script = (f"cd {self.tmp}; cat init fragment; while [ ! -e go ]; do sleep 0.01; done; "
                       "cat fragment fragment fragment; while [ ! -e end ]; do sleep 0.01; done")
        go, end = os.path.join(self.tmp, "go"), os.path.join(self.tmp, "end")
        for what in ("stop", "quality", "end"):
            with self.subTest(what), patch.object(live, "VIEWER_QUEUE", 3):
                feed = self.watch()[2]
                encoder = self.procs[-1]
                open(go, "w").close()
                self.wait_until(feed.full)
                if what == "stop":
                    self.within(5, live.LiveStream.stop)
                elif what == "quality":
                    self.watch("480p", choose=True)
                    self.assertEqual(live.LiveStream.status()["quality"], "480p")
                else:
                    open(end, "w").close()
                self.wait_until(lambda: encoder.poll() is not None)
                self.wait_until(lambda: not feed.full())
                self.assertEqual(self.entries(feed), [None])
                self.within(5, live.LiveStream.stop)
                self.assertEqual((live.LiveStream.status()["running"], live.LiveStream.viewers), (False, []))
                for path in (go, end):
                    if os.path.exists(path):
                        os.remove(path)

    def test_two_viewers_with_different_saved_qualities_watch_one_stream(self):
        self.script = f"cd {self.tmp}; cat init fragment; while [ ! -e end ]; do sleep 0.01; done"
        self.watch("1080p")
        for _ in range(3):  # a phone that has 480p saved, and connects again whenever the picture breaks off
            self.watch("480p")
        self.assertEqual((len(self.procs), live.LiveStream.status()["quality"]), (1, "1080p"))
        self.watch("480p", choose=True)  # picked in the menu: everyone gets it
        self.watch("1080p")
        self.assertEqual((len(self.procs), live.LiveStream.status()["quality"]), (2, "480p"))
        with open(os.path.join(os.path.dirname(live.__file__), "..", "web", "templates", "live.html"), encoding="utf-8") as f:
            page = f.read()
        self.assertEqual(page.count("connect(true)"), 1)
        self.assertIn('quality.addEventListener("change", () => { store.set("quality", quality.value); if (paused) chosen = true; else connect(true); });', page)

    @unittest.skipUnless(os.path.isdir("/proc/self"), "needs /proc")
    def test_an_encoder_that_ends_by_itself_leaves_nothing_behind(self):
        def group(proc):
            left = []
            for name in filter(str.isdigit, os.listdir("/proc")):
                try:
                    with open(f"/proc/{name}/stat", encoding="utf-8", errors="replace") as f:
                        fields = f.read().rpartition(") ")[2].split()
                except OSError:
                    continue
                if fields[0] != "Z" and int(fields[2]) == proc.pid:
                    left.append(name)
            return left
        self.script = f"cd {self.tmp}; exec 3< <(sleep infinity); cat init fragment; while [ ! -e end ]; do sleep 0.01; done; exit 1"
        feed = self.watch()[2]
        self.assertTrue(group(self.procs[0]))
        open(os.path.join(self.tmp, "end"), "w").close()  # the hardware encoder gave up
        self.assertIsNone(feed.get(timeout=5))
        self.wait_until(lambda: not group(self.procs[0]))

    def test_an_encoder_that_hangs_is_replaced_when_a_viewer_connects_again(self):
        self.script = f"cd {self.tmp}; cat init fragment; while [ ! -e end ]; do sleep 0.01; done"
        with patch.object(live, "STALLED", 0.3):
            old = self.watch()[2]
            self.watch()  # it has just begun: both watch the same one
            self.assertEqual(len(self.procs), 1)
            time.sleep(0.5)  # SteamVR's view went away, and the server ended both after 30 s without a picture
            _, gop, _ = self.watch()
            self.assertEqual((len(self.procs), gop), (2, [self.fragment]))
            self.assertIsNone(old.get(timeout=3))
            self.watch()
            self.assertEqual(len(self.procs), 2)
        self.wait_until(lambda: self.procs[0].poll() is not None)

    def test_a_viewer_who_keeps_up_gets_everything_up_to_the_end(self):
        self.script = f"cd {self.tmp}; cat init fragment; sleep 0.5; cat fragment fragment"
        feed = self.watch()[2]
        self.assertEqual([feed.get(timeout=5) for _ in range(3)], [self.fragment, self.fragment, None])

    def test_the_encoder_stops_after_its_last_viewer_even_when_that_one_got_stuck(self):
        with patch.object(live, "IDLE_STOP", 0.1):
            self.watch()  # never read, never unsubscribed
            self.wait_until(lambda: self.procs[0].poll() is not None)
        self.assertFalse(live.LiveStream.status()["running"])

    def test_a_closed_laptop_lid(self):
        """Over a real socket: a viewer whose computer stops reading, while the connection stays open."""
        server = FrameLoadHTTPServer(("127.0.0.1", 0), FrameLoadApiHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        port = server.server_address[1]
        gone = []
        unsubscribe = live.LiveStream.unsubscribe

        def call(method, path):
            request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method,
                                             data=b"{}" if method == "POST" else None)
            with urllib.request.urlopen(request, timeout=10) as response:
                return json.loads(response.read())

        def left(feed):
            unsubscribe(feed)
            gone.append(feed)

        with patch.object(live, "VIEWER_TIMEOUT", 3), patch.object(live.LiveStream, "unsubscribe", side_effect=left):
            lid = socket.create_connection(("127.0.0.1", port), timeout=10)
            self.addCleanup(lid.close)
            lid.sendall(b"GET /api/live/stream?quality=720p HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
            answer = lid.recv(1000)  # and from here on it reads nothing more
            self.assertIn(b"200 OK", answer)
            self.assertIn(b"X-Quality: 720p", answer)
            self.wait_until(lambda: live.LiveStream.sent and not live.LiveStream.viewers)

            # The others, while its server thread still tries to write: a new viewer sees the picture, and Stop stops.
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/live/stream?quality=720p", timeout=10) as other:
                wanted = self.init + self.fragment * 3
                self.assertEqual(other.read(len(wanted)), wanted)
                self.assertTrue(call("POST", "/api/live/stop")["success"])
            self.assertFalse(call("GET", "/api/live/status")["running"])
            self.wait_until(lambda: self.procs[-1].poll() is not None)
            self.wait_until(lambda: len(gone) == 2)  # both server threads are done, the stuck one after its time limit

    def test_a_removed_device_sees_nothing_more(self):
        from frameload.system import access
        server = FrameLoadHTTPServer(("127.0.0.1", 0), FrameLoadApiHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with patch.object(access, "PAIRED_FILE", os.path.join(self.tmp, "paired.json")), \
                patch.object(FrameLoadApiHandler, "client_is_local", return_value=False), \
                patch("frameload.server.LIVE_RECHECK", 0.2):
            token = access.redeem(access.new_code()["code"], "Phone")
            request = urllib.request.Request(f"http://127.0.0.1:{server.server_address[1]}/api/live/stream?quality=720p",
                                             headers={"Cookie": f"{access.COOKIE_NAME}={token}"})
            with urllib.request.urlopen(request, timeout=10) as phone:
                started = time.time()
                while time.time() - started < 0.6:  # it stays paired, so it goes on
                    self.assertTrue(phone.read(len(self.fragment)))
                access.revoke()
                self.within(5, phone.read)  # up to the end, which comes now
        self.assertTrue(live.LiveStream.status()["running"])  # other viewers would go on


if __name__ == "__main__":
    unittest.main()
