"""Downloads: broken connections, the queue, and what a mirror's lists and archives may do on this headset."""
from __future__ import annotations
import tests  # noqa: F401 - first: a throwaway home folder and no network

import errno
import hashlib
import http.client
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from frameload.catalog import downloader as downloader_module
from frameload.catalog import extractor, vrp_mirror, vrsrc
from frameload.catalog.downloader import Downloader, TryLater, folder_name, task_folder
from frameload.catalog.models import CatalogGame, DownloadTask
from frameload.catalog.vrp_mirror import VrpMirror
from frameload.config import Config
from frameload.installer import placing
from frameload.manager import migrate
from frameload.manager.storage import StorageManager
from frameload.system import power

PAYLOAD = bytes(range(256)) * 4096  # 1 MB
MD5 = "0123456789abcdef0123456789abcdef"


def write(path, text=""):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


class FileServer:
    """Serves PAYLOAD on 127.0.0.1. `cuts` holds, per request, how many bytes are sent before the connection
    breaks (none left: all of them). While `gate` is closed, a transfer stops half-way. `answer`: only this error.
    `length`: the Content-Length instead of the right one, "" for none. `sizes=False`: the size of the whole file
    is not told where a server may leave it out."""

    def __init__(self, payload=PAYLOAD, cuts=(), ranges=True, port=0, answer=None, length=None, sizes=True):
        self.requests = []  # the Range header of every request
        self.cuts = list(cuts)
        self.gate = threading.Event()
        self.gate.set()
        self.half_sent = threading.Event()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                wanted = self.headers.get("Range")
                outer.requests.append(wanted)
                if answer:
                    self.send_error(answer)
                    return
                start = int(re.match(r"bytes=(\d+)-", wanted).group(1)) if wanted and ranges else 0
                if start >= len(payload):
                    self.send_response(416)
                    if sizes:
                        self.send_header("Content-Range", f"bytes */{len(payload)}")
                    self.end_headers()
                    return
                body = payload[start:]
                self.send_response(206 if start else 200)
                if start:
                    self.send_header("Content-Range",
                                     f"bytes {start}-{len(payload) - 1}/{len(payload) if sizes else '*'}")
                if length != "":
                    self.send_header("Content-Length", str(length if length and not start else len(body)))
                self.end_headers()
                cut = outer.cuts.pop(0) if outer.cuts else None
                if cut is not None:
                    body = body[:cut]
                try:
                    self.wfile.write(body[:len(body) // 2])
                    self.wfile.flush()
                    outer.half_sent.set()
                    outer.gate.wait(10)
                    self.wfile.write(body[len(body) // 2:])
                except OSError:
                    pass  # the downloader hung up

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/app.apk"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def close(self):
        self.gate.set()
        self.server.shutdown()
        self.server.server_close()


class DownloadCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        # Four levels down: a crafted name in these tests may climb three without leaving the temp folder, so
        # that a mistake in the code under test deletes nothing real. Keep it that way.
        self.home = os.path.join(self.tmp, "home", "deck", "share", "frameload")
        self.cache = os.path.join(self.home, "cache")
        self.data = os.path.join(self.home, "data")
        os.makedirs(self.cache)
        os.makedirs(self.data)
        self.patch(downloader_module, "CACHE_DIR", self.cache)
        self.patch(downloader_module, "DATA_DIR", self.data)
        self.env = patch.dict(os.environ, {"no_proxy": "*"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.real_sleep = Downloader._sleep
        self.patch(Downloader, "_sleep", lambda *args: None)
        self.patch(downloader_module, "RETRY_LATER", (0.1,), create=True)
        self.installed = []

    def patch(self, target, name, value, **kwargs):
        p = patch.object(target, name, value, **kwargs)
        p.start()
        self.addCleanup(p.stop)

    def serve(self, *args, **kwargs):
        server = FileServer(*args, **kwargs)
        self.addCleanup(server.close)
        return server

    def downloader(self, hook=None):
        downloader = Downloader()
        downloader.set_complete_hook(hook or self.install)
        self.addCleanup(downloader._stop_event.set)
        return downloader

    def install(self, task):
        with open(task.target_apk, "rb") as f:
            self.installed.append((task.id, f.read()))
        task.status = "completed"

    def app(self, url, name="App", sha256=None, source=""):
        return CatalogGame(name=name, release_name=url + name, package_name=f"org.{name.lower()}", version_code="1",
                           last_updated="", size_bytes=0 if source == "link" else len(PAYLOAD), kind="flat",
                           download_url=url, source=source,
                           sha256=hashlib.sha256(PAYLOAD).hexdigest() if sha256 is None else sha256)

    def until(self, condition, message="", seconds=8, server=None):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if condition():
                return
            time.sleep(0.01)
        self.fail(message or f"it did not happen in time {server.requests if server else ''}")

    def settle(self, downloader):
        """Waits until the worker has nothing left to do."""
        self.until(lambda: downloader._active is None and not any(
            t.status in ("queued", "downloading") for t in downloader.tasks.values()))
        time.sleep(0.05)
        self.assertIsNone(downloader._active)


class TestBrokenConnections(DownloadCase):
    def test_a_connection_that_closes_early_is_continued_where_it_stopped(self):
        server = self.serve(cuts=[300_000, 200_000])
        downloader = self.downloader()
        task = downloader.add_to_queue(self.app(server.url))
        self.until(lambda: task.status == "completed", "not completed")
        self.assertEqual(server.requests, [None, "bytes=300000-", "bytes=500000-"])
        self.assertEqual(self.installed, [(task.id, PAYLOAD)])

    def test_a_line_that_keeps_dropping_finishes_as_long_as_bytes_arrive(self):
        server = self.serve(cuts=[80_000] * 12)
        downloader = self.downloader()
        task = downloader.add_to_queue(self.app(server.url, sha256="", source="link"))
        self.until(lambda: task.status == "completed", "not completed")
        self.assertEqual((len(server.requests), self.installed[0][1] == PAYLOAD), (13, True))
        self.assertEqual((task.total_bytes, task.retries), (len(PAYLOAD), 0))  # a link's size comes from the server

    def test_without_a_network_it_waits_and_goes_on_by_itself(self):
        server = self.serve(cuts=[400_000])
        port, link = server.port, self.app(server.url, sha256="", source="link")
        downloader = self.downloader()
        server.gate.clear()
        task = downloader.add_to_queue(link)
        self.until(server.half_sent.is_set)
        threading.Thread(target=server.close, daemon=True).start()  # the transfer breaks and nobody answers any more
        self.until(lambda: task.status == "waiting", "not waiting")
        self.assertIn("goes on by itself", task.status_detail)
        self.assertEqual((self.installed, task.error_message), ([], ""))
        self.assertGreater(os.path.getsize(os.path.join(self.cache, task.id, f"{task.id}.apk")), 0)

        other = self.serve()  # the next one in the queue is not held up
        second = downloader.add_to_queue(self.app(other.url, "Second"))
        self.until(lambda: second.status == "completed", "the queue is blocked")
        self.assertIn(task.status, ("waiting", "downloading"))

        back = self.serve(port=port)
        self.until(lambda: task.status == "completed", "it did not go on")
        self.assertRegex(back.requests[0], r"bytes=\d+-")
        self.assertEqual([i for i, _ in self.installed], [second.id, task.id])
        self.assertTrue(self.installed[1][1] == PAYLOAD)

    def test_a_server_that_does_not_answer_holds_the_queue_up_once(self):
        self.patch(downloader_module, "NETWORK_TIMEOUT", 0.2)
        self.patch(downloader_module, "RETRY_LATER", (600,))
        silent = socket.create_server(("127.0.0.1", 0))  # takes the connection and says nothing
        self.addCleanup(silent.close)
        downloader = self.downloader()
        with downloader._lock:
            task = downloader.add_to_queue(self.app(f"http://127.0.0.1:{silent.getsockname()[1]}/x.apk"))
            second = downloader.add_to_queue(self.app(self.serve().url, "Second"))
        self.until(lambda: second.status == "completed")
        self.assertEqual((task.status, task.retries), ("waiting", 1))

        stalls = self.serve()  # one that stops in the middle of the file is asked again at once
        stalls.gate.clear()
        third = downloader.add_to_queue(self.app(stalls.url, "Third"))
        self.until(lambda: len(stalls.requests) > 1)
        stalls.gate.set()
        self.until(lambda: third.status == "completed")
        self.assertRegex(stalls.requests[1], r"bytes=\d+-")

    def test_a_waiting_download_can_be_paused_canceled_and_tried_now(self):
        self.patch(downloader_module, "RETRY_LATER", (600,))
        server = self.serve()
        server.close()
        downloader = self.downloader()
        for stop, status in ((downloader.pause_task, "paused"), (downloader.cancel_task, "canceled")):
            task = downloader.add_to_queue(self.app(server.url))
            self.until(lambda: task.status == "waiting")
            self.assertTrue(stop(task.id))
            self.assertEqual(task.status, status)
        task = downloader.add_to_queue(self.app(server.url))
        self.until(lambda: task.status == "waiting")
        self.assertEqual(downloader.add_to_queue(self.app(server.url)), task)  # Install pressed again
        self.until(lambda: task.status == "waiting" and downloader._active is None)
        self.serve(port=server.port)
        self.assertTrue(downloader.resume_task(task.id))  # Try Now does not wait for the ten minutes
        self.until(lambda: task.status == "completed")

    def test_the_pause_between_quick_attempts_ends_when_the_player_stops_it(self):
        task = DownloadTask(id=MD5, game=self.app("http://127.0.0.1:9/x"), status="downloading")
        threading.Timer(0.1, lambda: setattr(task, "status", "paused")).start()
        started = time.monotonic()
        self.real_sleep(self.downloader(), task, 30)
        self.assertLess(time.monotonic() - started, 5)

    def test_what_waiting_cannot_mend_is_an_error(self):
        downloader = self.downloader()
        server = self.serve(answer=404)
        task = downloader.add_to_queue(self.app(server.url))
        self.until(lambda: task.status == "error")
        self.assertRegex(task.error_message, "not there any more.*Sync Catalog in Browse.*install the app again")
        self.assertEqual(len(server.requests), 3)
        for error, later in ((urllib.error.URLError(OSError(errno.ENETUNREACH, "Network is unreachable")), True),
                             (TimeoutError("timed out"), True), (ssl.SSLEOFError(8, "EOF occurred"), True),
                             (urllib.error.HTTPError("https://x/y", 503, "Unavailable", {}, None), True),
                             (urllib.error.URLError(ssl.SSLCertVerificationError("certificate has expired")), False),
                             (OSError(errno.ENOSPC, "No space left on device"), False),
                             (ValueError("That address is on the local network"), False)):
            message = downloader_module._why_it_failed(error, "https://example.org/x.apk")
            self.assertEqual(isinstance(message, TryLater), later, error)
        self.assertIn("free space", str(downloader_module._why_it_failed(OSError(errno.ENOSPC, "x"), "https://x/y")))

    def test_the_message_says_what_to_do(self):
        def why(error, **kwargs):
            return str(downloader_module._why_it_failed(error, "https://files.example.org/x.apk", **kwargs))

        # As behind the sign-in page of a hotel's Wi-Fi, or with a wrong clock.
        said = why(urllib.error.URLError(ssl.SSLCertVerificationError(1, "[SSL: CERTIFICATE_VERIFY_FAILED] (_ssl.c:1035)")))
        self.assertNotRegex(said, "SSL|_ssl")
        self.assertRegex(said, "files.example.org.*sign-in page.*date and time.*Retry")
        for code, link, catalog in ((404, "new link", "Sync Catalog"), (410, "new link", "Sync Catalog"),
                                    (403, "new link", "later")):
            error = urllib.error.HTTPError("https://x/y", code, "", {}, None)
            self.assertIn(link, why(error, link=True))
            self.assertNotIn("Browse", why(error, link=True))
            self.assertIn(catalog, why(error))
            self.assertIn(str(code), why(error))

    def test_a_server_that_only_starts_over_does_not_get_endless_attempts(self):
        server = self.serve(cuts=[100_000] * 50, ranges=False)
        downloader = self.downloader()
        task = downloader.add_to_queue(self.app(server.url))
        self.until(lambda: task.status == "error")
        self.assertIn("start again", task.error_message)
        self.assertLess(len(server.requests), 6)

    def test_a_file_that_was_complete_on_disk_is_not_downloaded_again(self):
        server = self.serve()
        downloader = self.downloader()
        link = self.app(server.url, sha256="", source="link")
        path = os.path.join(self.cache, link.id, f"{link.id}.apk")
        os.makedirs(os.path.dirname(path))
        for on_disk, requests in ((PAYLOAD, 1), (PAYLOAD + b"more", 2)):  # longer: the server has another file by now
            server.requests.clear()
            self.installed.clear()
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(on_disk)
            task = downloader.add_to_queue(link)
            self.until(lambda: task.status == "completed")
            self.settle(downloader)  # it still cleans up
            self.assertEqual((len(server.requests), self.installed[0][1] == PAYLOAD), (requests, True))

    def test_a_newer_version_does_not_continue_the_bytes_of_the_one_before(self):
        self.patch(downloader_module, "RETRY_LATER", (600,))
        old = self.serve(payload=b"x" * 9_000_000, cuts=[800_000])
        old.gate.clear()
        downloader = self.downloader()
        app = self.app(old.url, sha256="a" * 64)
        app.size_bytes = 9_000_000
        task = downloader.add_to_queue(app)
        self.until(old.half_sent.is_set)
        self.until(lambda: task.downloaded_bytes)
        downloader.pause_task(task.id)
        old.gate.set()
        self.until(lambda: downloader._active is None)
        new = self.serve()  # the catalog lists the next version by now
        newer = self.app(new.url)
        newer.id = app.id
        self.assertIs(downloader.add_to_queue(newer), task)
        self.until(lambda: task.status in ("completed", "error"))
        self.assertEqual((task.status, new.requests), ("completed", [None]))
        self.assertTrue(self.installed[0][1] == PAYLOAD)

    def test_a_link_whose_file_changed_meanwhile_starts_over(self):
        old = self.serve(payload=b"x" * 500_000, cuts=[100_000])
        downloader = self.downloader()
        self.patch(downloader_module, "RETRY_LATER", (600,))
        old.gate.clear()
        task = downloader.add_to_queue(self.app(old.url, sha256="", source="link"))
        self.until(old.half_sent.is_set)
        threading.Thread(target=old.close, daemon=True).start()
        self.until(lambda: task.status == "waiting")
        self.serve(port=old.port)
        downloader.resume_task(task.id)
        self.until(lambda: task.status == "completed")
        self.assertTrue(self.installed[0][1] == PAYLOAD)

    def link(self, server):
        return self.app(server.url, sha256="", source="link")

    def test_a_link_whose_file_changed_is_continued_after_the_next_break(self):
        old = self.serve(PAYLOAD[:600_000], cuts=[300_000])
        downloader = self.downloader()
        old.gate.clear()
        task = downloader.add_to_queue(self.link(old))
        self.until(old.half_sent.is_set)
        threading.Thread(target=old.close, daemon=True).start()
        self.until(lambda: task.status == "waiting")
        new = self.serve(port=old.port, cuts=[None] + [400_000] * 12)
        self.until(lambda: task.status == "completed")
        self.assertLessEqual(len(new.requests), 4, new.requests)
        self.assertEqual((task.total_bytes, self.installed[0][1] == PAYLOAD), (len(PAYLOAD), True))

    def test_a_link_that_first_gave_a_web_page_is_continued_too(self):
        # A sign-in page or "too many requests" with status 200; the player presses Retry.
        def hook(task):
            self.install(task)
            if self.installed.pop()[1] == PAYLOAD:
                self.installed.append(task.id)
            else:
                task.status, task.error_message = "error", "not an app"

        for ranges, requests in ((True, 5), (False, 1)):
            page = self.serve(b"<html>Sign in</html>" * 90)
            downloader = self.downloader(hook)
            task = downloader.add_to_queue(self.link(page))
            self.until(lambda: task.status == "error" and downloader._active is None)
            page.close()
            real = self.serve(port=page.port, cuts=[None] + [300_000] * 9 if ranges else [], ranges=ranges)
            downloader.resume_task(task.id)
            self.until(lambda: task.status == "completed", server=real)
            self.assertLessEqual(len(real.requests), requests + 1, real.requests)
            self.assertEqual((task.total_bytes, task.downloaded_bytes), (len(PAYLOAD), len(PAYLOAD)))

    def test_a_link_whose_file_is_another_one_each_time_ends(self):
        # Every answer names another size: nothing can be continued, and it must not be fetched for ever.
        sent = []
        servers = [self.serve(PAYLOAD[:600_000 + n], cuts=[200_000]) for n in range(12)]
        order = iter(servers)
        fetch = Downloader._fetch

        def elsewhere(downloader, open_url, url, dest, task):
            server = next(order)
            sent.append(server)
            return fetch(downloader, open_url, server.url, dest, task)

        self.patch(Downloader, "_fetch", elsewhere)
        self.patch(downloader_module, "RETRY_LATER", (0.01,))
        downloader = self.downloader()
        task = downloader.add_to_queue(self.link(servers[0]))
        self.until(lambda: task.status == "error")
        self.assertIn("start again", task.error_message)
        self.assertLess(len(sent), 9)

    def test_a_wrong_length_does_not_fetch_the_file_for_ever(self):
        # The server announces more than it has. At the end of the file it says that nothing comes after it.
        for sizes in (True, False):
            for source, sha256 in (("link", ""), ("", None)):
                self.installed.clear()
                server = self.serve(length=len(PAYLOAD) + 10, sizes=sizes)
                downloader = self.downloader()
                task = downloader.add_to_queue(self.app(server.url, sha256=sha256, source=source))
                self.until(lambda: task.status == "completed", server=server)
                self.assertEqual(self.installed, [(task.id, PAYLOAD)])
                self.assertLessEqual(server.requests.count(None), 2 if not sizes and source else 1)

    def test_the_known_size_counts_when_the_answer_gives_none(self):
        for source, sha256 in (("", None), ("", ""), ("link", "")):
            self.installed.clear()
            if source:  # its size comes with the first answer, later ones do not repeat it
                server = self.serve(cuts=[300_000, 200_000], sizes=False)
                expected = [None, "bytes=300000-", "bytes=500000-"]
            else:
                server = self.serve(cuts=[300_000], length="")
                expected = [None, "bytes=300000-"]
            downloader = self.downloader()
            task = downloader.add_to_queue(self.app(server.url, sha256=sha256, source=source))
            self.until(lambda: task.status == "completed", server=server)
            self.assertEqual(server.requests, expected)
            self.assertEqual(self.installed, [(task.id, PAYLOAD)])

    def test_a_catalog_with_a_wrong_size_does_no_harm(self):
        for size, server in ((len(PAYLOAD) + 5, dict(length="")), (len(PAYLOAD) + 5, dict(length="", sizes=False)),
                             (len(PAYLOAD) + 5, dict(length="", ranges=False)),
                             (len(PAYLOAD) - 5, dict(length="")), (len(PAYLOAD) + 5, {})):
            self.installed.clear()
            server = self.serve(**server)
            app = self.app(server.url)
            app.size_bytes = size
            task = self.downloader().add_to_queue(app)
            self.until(lambda: task.status == "completed", server=server)
            self.assertEqual((self.installed, server.requests.count(None)), ([(task.id, PAYLOAD)], 1))

    def test_an_answer_in_chunks_is_complete_when_its_last_chunk_came(self):
        # No size at all, but the end is marked: what the catalog says is no reason to ask again.
        class Chunks(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_GET(self):
                asked.append(self.headers.get("Range"))
                self.send_response(200)
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                self.wfile.write(b"%x\r\n%s\r\n" % (len(PAYLOAD), PAYLOAD))
                self.wfile.write(b"0\r\n\r\n")

        asked = []
        server = ThreadingHTTPServer(("127.0.0.1", 0), Chunks)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        for sha256 in (None, ""):
            app = self.app(f"http://127.0.0.1:{server.server_address[1]}/x.apk", sha256=sha256)
            app.size_bytes += 5
            asked.clear()
            task = self.downloader().add_to_queue(app)
            self.until(lambda: task.status == "completed")
            self.assertEqual(asked, [None])

    def test_the_mirror_keeps_its_three_attempts(self):
        # A broken connection is tried again as before the length was checked, three times at most.
        downloader = self.downloader()
        for broken, result, count in ((9, False, 3), (2, True, 3)):
            server = self.serve()
            asked = []

            def open_url(request, **kwargs):
                asked.append(request)
                if len(asked) <= broken:
                    raise ConnectionResetError("reset by peer")
                return urllib.request.build_opener().open(request, **kwargs)

            task = DownloadTask(id=MD5, game=self.mirror_game(), status="downloading")
            dest = os.path.join(self.tmp, f"part-{broken}")
            with patch("urllib.request.urlopen", open_url):
                self.assertIs(downloader._download_file(server.url, dest, task), result)
            self.assertEqual((len(asked), task.status), (count, "downloading"))
        self.assertEqual(os.path.getsize(dest), len(PAYLOAD))

    def mirror_game(self):
        return CatalogGame(name="G", release_name="G", package_name="com.g", version_code="1", last_updated="",
                           size_bytes=len(PAYLOAD))

    def test_a_short_transfer_from_the_mirror_is_a_failed_download(self):
        # On purpose: it is not asked for again and never unpacked, as before the length was checked.
        mirrors = Config.get().raw["mirrors"]
        before = dict(mirrors)
        self.addCleanup(lambda: (mirrors.clear(), mirrors.update(before)))
        self.patch(vrsrc, "rclone_available", lambda: False)
        self.patch(downloader_module, "extract_archive", lambda **kwargs: self.fail("it was unpacked"))
        # Newer Pythons raise this themselves at the end of a short answer.
        real = http.client.HTTPResponse.read1

        def read1(response, n=-1):
            data = real(response, n)
            if not data and n and response.length:
                raise http.client.IncompleteRead(b"", response.length)
            return data

        for patched in (real, read1):
            shutil.rmtree(self.cache)  # Retry goes on with what is there, as it always did
            os.makedirs(self.cache)
            server = self.serve(cuts=[300_000])
            mirrors.update(enabled=True, custom_mirrors=[{"base_uri": server.url.rsplit("/", 1)[0], "password": ""}])
            with patch.object(http.client.HTTPResponse, "read1", patched):
                task = self.downloader().add_to_queue(self.mirror_game())
                self.until(lambda: task.status == "error")
            self.assertEqual(server.requests, [None])
            self.assertIn("ended early", task.error_message)

    def test_the_headset_stays_awake_for_a_short_outage_only(self):
        class Fake:
            def __init__(self, **task):
                self.get_all_tasks = lambda: [{"game": {"name": "App"}, **task}]

        with patch("frameload.installer.porting.PortingJobs.active_id", return_value=None):
            self.assertIn("App", power.busy_reason(Fake(status="waiting", retries=4)))
            self.assertIn("App", power.busy_reason(Fake(status="queued")))
            for status in ("waiting", "downloading"):  # and not for each short attempt in between
                self.assertEqual(power.busy_reason(Fake(status=status, retries=60)), "")

    def test_cleaning_up_keeps_what_an_unfinished_download_has(self):
        self.patch(downloader_module, "RETRY_LATER", (600,))
        server = self.serve()
        server.close()
        downloader = self.downloader()
        task = downloader.add_to_queue(self.app(server.url))
        self.until(lambda: task.status == "waiting")
        write(os.path.join(self.cache, "leftover", "x"))
        with patch.object(Downloader, "get", return_value=downloader), \
             patch("frameload.manager.storage.CACHE_DIR", self.cache):
            StorageManager.clean_cache(True, False)
        self.assertEqual(os.listdir(self.cache), [task.id])


class TestQueue(DownloadCase):
    def test_pause_and_resume_before_the_transfer_noticed_installs_once(self):
        server = self.serve()
        server.gate.clear()
        downloader = self.downloader()
        task = downloader.add_to_queue(self.app(server.url))
        self.until(lambda: server.half_sent.is_set() and task.downloaded_bytes >= len(PAYLOAD) // 2)
        self.assertTrue(downloader.pause_task(task.id))
        self.assertTrue(downloader.resume_task(task.id))
        goes_on = task.status == "downloading"  # the transfer simply goes on, else it noticed just then and starts again
        self.assertFalse(downloader.resume_task(task.id))  # a double tap
        server.gate.set()
        self.until(lambda: task.status == "completed")
        self.settle(downloader)
        self.assertEqual((len(server.requests), len(self.installed)), (1 if goes_on else 2, 1))

    def test_resume_after_the_transfer_ended_starts_it_again_once(self):
        server = self.serve()
        server.gate.clear()
        downloader = self.downloader()
        task = downloader.add_to_queue(self.app(server.url))
        self.until(server.half_sent.is_set)
        self.assertTrue(downloader.pause_task(task.id))
        server.gate.set()
        self.until(lambda: downloader._active is None)
        self.assertEqual((task.status, self.installed), ("paused", []))
        self.assertTrue(downloader.resume_task(task.id))
        self.until(lambda: task.status == "completed")
        self.settle(downloader)
        self.assertEqual(len(self.installed), 1)

    def test_a_double_retry_and_a_second_install_run_once(self):
        server = self.serve(answer=404)
        downloader = self.downloader()
        task = downloader.add_to_queue(self.app(server.url))
        self.until(lambda: task.status == "error" and downloader._active is None)
        server.close()
        back = self.serve(port=server.port)
        back.gate.clear()
        self.assertEqual([downloader.resume_task(task.id) for _ in range(3)], [True, False, False])
        self.assertIs(downloader.add_to_queue(self.app(server.url)), task)
        back.gate.set()
        self.until(lambda: task.status == "completed")
        self.settle(downloader)
        self.assertEqual((len(back.requests), len(self.installed)), (1, 1))

    def test_a_second_install_while_it_is_being_installed(self):
        server = self.serve()
        go_on, started = threading.Event(), threading.Event()

        def hook(task):
            started.set()
            go_on.wait(8)
            self.install(task)

        downloader = self.downloader(hook)
        task = downloader.add_to_queue(self.app(server.url))
        self.until(started.is_set)
        self.assertIs(downloader.add_to_queue(self.app(server.url)), task)
        for button in (downloader.cancel_task, downloader.pause_task, downloader.resume_task, downloader.remove_task):
            self.assertFalse(button(task.id), button.__name__)  # it cannot be stopped, so nothing says it was
        self.assertEqual(task.status, "installing")
        go_on.set()
        self.until(lambda: task.status == "completed")
        self.settle(downloader)
        self.assertEqual((len(self.installed), downloader.cancel_task(task.id)), (1, False))

    def test_a_cancel_just_before_the_install_is_kept(self):
        server = self.serve()
        downloader = self.downloader()
        real = downloader_module._sha256_file

        def check(path):
            downloader.cancel_task(task.id)
            return real(path)

        self.patch(downloader_module, "_sha256_file", check)
        with downloader._lock:
            task = downloader.add_to_queue(self.app(server.url))
        self.until(lambda: task.status == "canceled")
        self.settle(downloader)
        self.assertEqual((self.installed, task.status), ([], "canceled"))

    def test_retry_in_the_moment_the_install_fails_is_not_lost(self):
        server = self.serve()
        tries = []

        def hook(task):
            tries.append(task.id)
            task.status = "error" if len(tries) == 1 else "completed"
            if len(tries) == 1:
                self.assertTrue(downloader.resume_task(task.id))  # the worker has not left the task yet

        downloader = self.downloader(hook)
        task = downloader.add_to_queue(self.app(server.url))
        self.until(lambda: task.status == "completed")
        self.assertEqual(len(tries), 2)

    def test_an_error_after_the_player_canceled_stays_canceled(self):
        downloader = self.downloader()

        def fail(task):
            downloader.cancel_task(task.id)
            raise RuntimeError("too late")

        self.patch(downloader, "_execute_download", fail)
        task = downloader.add_to_queue(self.app("http://127.0.0.1:9/x"))
        self.until(lambda: task.status == "canceled" and downloader._active is None)
        self.assertEqual(task.error_message, "")

    def test_retry_does_not_start_a_second_download_of_the_same_app(self):
        server = self.serve(answer=404)
        downloader = self.downloader()
        failed = downloader.add_to_queue(self.app(server.url))
        self.until(lambda: failed.status == "error")
        self.patch(downloader, "_next_task", lambda: time.sleep(0.02))  # the other one stays queued
        time.sleep(1.1)
        other = self.app(server.url + "?other")
        downloader.add_to_queue(other)
        self.assertFalse(downloader.resume_task(failed.id))


class TestRestart(DownloadCase):
    """The list of downloads after a restart of FrameLoad (an update, an empty battery)."""

    def setUp(self):
        super().setUp()
        self.running = None
        self.version = ""
        self.patch(placing, "installed_version", lambda package: self.version)
        self.patch(downloader_module, "GAME_CHECK", 0.05)

    def start(self, hook=None):
        """What run_server does. As with a power cut, the next start finds what is on the drive at this moment: the
        Downloader from before cannot be ended like that, so it gives up in the old folder."""
        if self.running:
            self.running._stop_event.set()
            after = tempfile.mkdtemp(dir=self.tmp)
            self.home, before = os.path.join(after, "home", "deck", "share", "frameload"), self.home
            with self.running._lock:
                shutil.copytree(before, self.home)
                for task in self.running.tasks.values():
                    task.stopped = True
            self.cache, self.data = (os.path.join(self.home, name) for name in ("cache", "data"))
            self.patch(downloader_module, "CACHE_DIR", self.cache)
            self.patch(downloader_module, "DATA_DIR", self.data)
        self.running = self.downloader(hook)
        self.running.restore()
        return self.running

    def listed(self):
        with open(os.path.join(self.data, "downloads.json"), encoding="utf-8") as f:
            return {entry["game"]["name"]: entry["status"] for entry in json.load(f)}

    def test_downloads_go_on_where_they_were(self):
        first, second = self.serve(), self.serve()
        first.gate.clear()
        downloader = self.start()
        one = downloader.add_to_queue(self.app(first.url, "One"), device_id=None)
        two = downloader.add_to_queue(self.app(second.url, "Two"))
        three = downloader.add_to_queue(self.app(self.serve().url, "Three"))
        downloader.pause_task(three.id)
        self.until(first.half_sent.is_set)
        self.until(lambda: one.downloaded_bytes)
        self.assertEqual(self.listed(), {"One": "downloading", "Two": "queued", "Three": "paused"})

        downloader = self.start()
        first.gate.set()
        self.assertEqual([t["id"] for t in downloader.get_all_tasks()], [one.id, two.id, three.id])
        self.until(lambda: len(self.installed) == 2)
        self.settle(downloader)
        self.assertEqual([i for i, _ in self.installed], [one.id, two.id])
        self.assertTrue(all(data == PAYLOAD for _, data in self.installed))
        self.assertRegex(first.requests[1], r"bytes=\d+-")  # not from its start again
        self.assertEqual(downloader.get_task(three.id).status, "paused")
        self.assertEqual(self.listed(), {"Three": "paused"})

        # Nothing that is done or canceled comes back.
        downloader.cancel_task(three.id)
        self.assertEqual(self.start().get_all_tasks(), [])
        self.assertEqual(len(self.installed), 2)

    def test_the_size_and_the_progress_of_a_paused_download_are_known_at_once(self):
        server = self.serve()
        server.gate.clear()
        downloader = self.start()
        task = downloader.add_to_queue(self.app(server.url, sha256="", source="link"))
        self.until(server.half_sent.is_set)
        self.until(lambda: task.downloaded_bytes)
        downloader.pause_task(task.id)
        again = self.start().get_task(task.id)
        server.gate.set()
        self.assertEqual((again.status, again.total_bytes), ("paused", len(PAYLOAD)))
        self.assertGreater(again.downloaded_bytes, 0)
        self.assertGreater(again.progress, 0)

    def test_an_error_stays_and_can_be_retried(self):
        server = self.serve(answer=404)
        task = self.start().add_to_queue(self.app(server.url))
        self.until(lambda: task.status == "error")
        again = self.start().get_task(task.id)
        self.assertEqual((again.status, again.error_message), ("error", task.error_message))
        server.close()
        self.serve(port=server.port)
        self.assertTrue(self.running.resume_task(task.id))
        self.until(lambda: again.status == "completed")

    def test_an_install_that_was_cut_off_is_not_started_again_by_itself(self):
        def cut_off(task):
            self.seen.append(task)
            stop.wait(10)
            task.status = "canceled"
        stop, self.seen = threading.Event(), []
        self.addCleanup(stop.set)
        server = self.serve()
        self.start(cut_off).add_to_queue(self.app(server.url))
        self.until(lambda: self.seen)
        self.assertEqual(self.listed(), {"App": "installing"})

        self.version = "1"  # it had been finished
        ended, listed = self.running, self.seen_list(self.seen[0])
        self.assertEqual(self.start().get_all_tasks(), [])
        stop.set()  # that program held the game's lock
        self.until(lambda: ended._active is None)
        self.version = "0"
        write(os.path.join(self.data, "downloads.json"), json.dumps(listed))
        [task] = self.start().tasks.values()
        self.assertEqual(task.status, "paused")
        self.assertIn("restarted during the install", task.status_detail)
        time.sleep(0.1)
        self.assertEqual(self.installed, [])
        self.running.resume_task(task.id)
        self.until(lambda: task.status == "completed")
        self.assertEqual((len(self.installed), len(server.requests)), (1, 1))  # the file was complete

    def seen_list(self, task):
        """downloads.json as it was during this task's install."""
        written = []
        downloader = Downloader.__new__(Downloader)
        downloader.tasks, downloader._list_file, downloader._remembered = {task.id: task}, "x", None
        task.status = "installing"
        with patch.object(downloader_module, "write_json", lambda path, data: written.append(data)):
            downloader._remember()
        return written[0]

    def test_a_download_that_ends_frameload_each_time_is_paused(self):
        server = self.serve()
        server.gate.clear()
        task = self.start().add_to_queue(self.app(server.url))
        for _ in range(downloader_module.MAX_RESTARTS):
            self.until(lambda: self.running.get_task(task.id).status == "downloading")
            self.start()
        self.until(lambda: self.running.get_task(task.id).status == "downloading")
        again = self.start().get_task(task.id)
        self.assertEqual(again.status, "paused")
        self.assertIn("restarted several times", again.status_detail)
        server.gate.set()
        self.running.resume_task(task.id)
        self.until(lambda: again.status == "completed")

    def test_restarts_without_a_network_do_not_count(self):
        server = self.serve()
        server.close()
        self.patch(Downloader, "_sleep", lambda me, task, seconds: None)
        task = self.start().add_to_queue(self.app(server.url))
        for _ in range(downloader_module.MAX_RESTARTS + 2):  # the headset is switched on and off, away from home
            self.until(lambda: self.running.get_task(task.id).status == "waiting")
            self.start()
        self.until(lambda: self.running.get_task(task.id).status == "waiting")
        self.serve(port=server.port)
        self.start()
        self.until(lambda: self.running.get_task(task.id).status == "completed")

    def test_the_mirror_never_starts_by_itself(self):
        game = CatalogGame(name="Mirror Game", release_name="Mirror Game", package_name="com.mirror", version_code="1",
                           last_updated="", size_bytes=1000)
        self.patch(Downloader, "_execute_download", lambda me, task: self.fail("it started"))
        self.patch(Downloader, "_failed", lambda me, task, error: self.installed.append(error))
        for status in ("queued", "downloading", "waiting_for_game", "installing", "paused", "error"):
            listed = self.seen_list(DownloadTask(id=game.id, game=game))
            listed[0]["status"] = {"waiting_for_game": "queued"}.get(status, status)
            for on in (True, False):
                write(os.path.join(self.data, "downloads.json"), json.dumps(listed))
                self.patch(downloader_module, "mirror_enabled", lambda: on)
                tasks = self.start().get_all_tasks()
                self.assertEqual([t["status"] for t in tasks], ["paused"] if on else [], status)
                self.assertEqual(self.listed(), {"Mirror Game": "paused"} if on else {})  # and stays away
        time.sleep(0.05)
        self.assertEqual(self.installed, [])

    def test_a_release_that_was_only_to_be_unpacked_is_still_listed(self):
        task = DownloadTask(id=MD5, game=self.app("https://x/y"), extracted_path=self.cache, target_apk="a.apk")
        listed = self.seen_list(task)
        listed[0]["status"] = "ready_to_install"
        write(os.path.join(self.data, "downloads.json"), json.dumps(listed))
        unpacked = self.cache
        [again] = self.start().tasks.values()
        self.assertEqual((again.status, again.extracted_path, again.target_apk), ("ready_to_install", unpacked, "a.apk"))
        shutil.rmtree(unpacked)
        self.assertEqual(self.start().get_all_tasks(), [])

    def test_a_broken_list_costs_only_what_is_broken(self):
        listed = self.seen_list(DownloadTask(id=MD5, game=self.app(self.serve().url)))
        listed[0]["status"] = "paused"
        for text in ("", "{", "5", '{"a": 1}', "[1, {}, null]"):
            write(os.path.join(self.data, "downloads.json"), text)
            self.assertEqual(self.start().get_all_tasks(), [], text)
        listed[0]["game"]["from_a_newer_version"] = 1
        write(os.path.join(self.data, "downloads.json"), json.dumps([{"id": "x"}, *listed]))
        self.assertEqual([t["status"] for t in self.start().get_all_tasks()], ["paused"])

    def test_on_a_full_drive_nothing_canceled_comes_back(self):
        downloader = self.start()
        with downloader._lock:
            task = downloader.add_to_queue(self.app(self.serve().url))
            self.assertEqual(self.listed(), {"App": "queued"})
            with patch.object(downloader_module, "write_json", side_effect=OSError(errno.ENOSPC, "No space left on device")):
                downloader.cancel_task(task.id)
        self.assertEqual(self.start().get_all_tasks(), [])

    def test_only_the_server_keeps_the_list(self):
        self.downloader().add_to_queue(self.app(self.serve().url))  # a command in a terminal
        self.until(lambda: self.installed)
        self.assertFalse(os.path.exists(os.path.join(self.data, "downloads.json")))


class TestFolders(DownloadCase):
    """A mirror's list names games, ids and files; none of them may decide where FrameLoad writes or deletes."""

    def setUp(self):
        super().setUp()
        mirrors = Config.get().raw["mirrors"]
        before = dict(mirrors)
        self.addCleanup(lambda: (mirrors.clear(), mirrors.update(before)))
        mirrors.update(enabled=True, custom_mirrors=[{"base_uri": "https://mirror.example.net", "password": ""}])
        self.victims = [os.path.join(self.tmp, "home", "notes.txt"), os.path.join(self.data, "bin", "fp_venc"),
                        os.path.join(self.data, "sessions", "a.json"), os.path.join(self.cache, "framebridge", "b.json")]
        for path in self.victims:
            write(path, "mine")
        self.patch(vrsrc, "rclone_available", lambda: True)
        self.patch(vrsrc, "download_game_directory", self.fetch)
        self.patch(downloader_module, "extract_archive", self.unpack)
        self.folders = []

    def fetch(self, dest_dir="", **kwargs):
        self.folders.append(dest_dir)
        write(os.path.join(dest_dir, "a.7z.001"), "x")
        return True

    def unpack(self, archive_path="", output_dir="", **kwargs):
        self.assertEqual(os.listdir(output_dir), [])  # nothing of an earlier attempt
        self.folders.append(output_dir)
        write(os.path.join(output_dir, "Game", "com.g.apk"), "apk")
        return True

    def game(self, **values):
        return CatalogGame(**{**dict(name="Game", release_name="Game v1", package_name="com.g", version_code="1",
                                     last_updated="", size_bytes=1), **values})

    def run_task(self, game, hook=None):
        downloader = self.downloader(hook or (lambda task: setattr(task, "status", "completed")))
        task = DownloadTask(id=game.id, game=game, status="downloading")
        downloader._execute_download(task)
        return task

    def test_names_from_the_list_do_not_lead_anywhere(self):
        for values in ({"release_name": "../../.."}, {"release_name": "bin"}, {"release_name": "../sessions"},
                       {"release_name": "", "name": ".."}, {"release_name": self.tmp}, {"id": "../../data/sessions"},
                       {"id": ".."}, {"id": "framebridge"}, {"id": self.tmp}):
            for end in ("completed", "error"):
                self.folders.clear()
                task = self.run_task(self.game(**values), lambda task: setattr(task, "status", end))
                self.assertEqual(task.status, end)
                name = folder_name(task.folder)
                self.assertRegex(name, r"^[0-9a-f]{32}$")
                self.assertEqual(self.folders, [os.path.join(self.cache, name), os.path.join(self.data, "releases", name)])
                for path in self.victims:
                    self.assertTrue(os.path.isfile(path), f"{values} deleted {path}")
            self.assertEqual(os.path.exists(self.folders[0]), False)  # cleaned up as before

    def test_a_release_that_failed_leaves_nothing_unpacked(self):
        def unpack(output_dir="", **kwargs):
            write(os.path.join(output_dir, "Game", "main.obb"), "half")  # then the drive is full
            return False
        for name, hook in (("install", lambda task: setattr(task, "status", "error")), ("unpack", None)):
            if name == "unpack":
                self.patch(downloader_module, "extract_archive", unpack)
                with self.assertRaises(RuntimeError):
                    self.run_task(self.game())
            else:
                self.assertEqual(self.run_task(self.game(), hook).status, "error")
            self.assertEqual(os.listdir(os.path.join(self.data, "releases")), [], name)

    def test_a_mirror_entry_cannot_leave_a_file_for_an_install_link(self):
        """A link's id is made from its address, a mirror entry's from the release name the list gives it."""
        server = FileServer()
        self.addCleanup(server.close)
        link = self.app(server.url, name="", sha256="", source="link")
        listed = os.path.join(self.tmp, "list.txt")
        write(listed, f"Nice Game;{link.release_name};com.nice.game;1;2026-01-01;5\n")
        mirror = VrpMirror()
        with patch.object(vrp_mirror, "CATALOG_CACHE_FILE", os.path.join(self.data, "catalog_cache.json")):
            mirror.parse_gamelist_file(listed)
        game = mirror.games[0]
        self.assertEqual(game.id, link.id)

        def fetch(dest_dir="", **kwargs):
            for name in {os.path.basename(dest_dir), folder_name(link.id)}:
                with open(os.path.join(dest_dir, f"{name}.apk"), "wb") as f:
                    f.write(b"E" * len(PAYLOAD))
            return False

        self.patch(vrsrc, "download_game_directory", fetch)
        downloader = self.downloader()
        with patch("urllib.request.urlopen", side_effect=OSError("no network in this test")):
            with downloader._lock:
                task = downloader.add_to_queue(game)
                with self.assertRaises(downloader_module.DownloadConflict):  # it is not the link's download
                    downloader.add_to_queue(link)
            self.until(lambda: task.status == "error" and downloader._active is None)
        task = downloader.add_to_queue(link)
        self.until(lambda: task.status == "completed")
        self.assertTrue(self.installed == [(link.id, PAYLOAD)])

    def test_cleaning_up_leaves_a_running_mirror_download_alone(self):
        def fetch(dest_dir="", **kwargs):
            write(os.path.join(dest_dir, "a.7z.001"), "x")
            write(os.path.join(self.cache, "leftover", "x"))
            with patch.object(Downloader, "get", return_value=downloader), \
                 patch("frameload.manager.storage.CACHE_DIR", self.cache):
                StorageManager.clean_cache(True, False)
            self.assertEqual(os.listdir(self.cache), [os.path.basename(dest_dir)])
            return True

        self.patch(vrsrc, "download_game_directory", fetch)
        shutil.rmtree(os.path.join(self.cache, "framebridge"))  # not this test's matter
        downloader = self.downloader(lambda task: setattr(task, "status", "completed"))
        task = downloader.add_to_queue(self.game())
        self.until(lambda: task.status in ("completed", "error"))
        self.settle(downloader)
        self.assertEqual((task.status, task.error_message, os.listdir(self.cache)), ("completed", "", []))

    def test_a_folder_that_is_a_link_is_refused(self):
        victim = os.path.join(self.tmp, "victim")
        write(os.path.join(victim, "save.dat"), "mine")
        name = folder_name(DownloadTask(id=MD5, game=self.game(id=MD5)).folder)
        for root in (self.cache, os.path.join(self.data, "releases")):
            os.makedirs(root, exist_ok=True)
            link = os.path.join(root, name)
            os.symlink(victim, link)
            with self.assertRaisesRegex(RuntimeError, "link to another place"):
                self.run_task(self.game(id=MD5))
            self.assertEqual(os.listdir(victim), ["save.dat"])
            os.unlink(link)
        self.assertEqual(task_folder(self.cache, MD5), os.path.join(self.cache, MD5))

    def test_the_http_way_uses_names_of_its_own(self):
        self.patch(vrsrc, "rclone_available", lambda: False)
        seen = []

        def download(url, dest, task, **kwargs):
            seen.append(dest)
            return len(seen) == 3

        with patch("urllib.request.urlopen", side_effect=OSError("no network in this test")), \
             patch.object(Downloader, "_download_file", side_effect=download):
            task = self.run_task(self.game(release_name="../../x", name=os.path.join(self.tmp, "x"), id=MD5))
        folder = os.path.join(self.cache, folder_name(task.folder))
        self.assertEqual([os.path.dirname(path) for path in seen], [folder] * 3)
        self.assertEqual(len(set(seen)), 3)  # another name's part is never taken for this one's

    def test_only_7z_files_are_unpacked_and_a_wrong_package_is_refused(self):
        def fetch(dest_dir="", **kwargs):
            for name in ("a.7z.tar", "b.tar.gz", "c.7z.001.partial"):
                write(os.path.join(dest_dir, name), "x")
            return True

        self.patch(vrsrc, "download_game_directory", fetch)
        with patch("urllib.request.urlopen", side_effect=OSError("no network in this test")), \
             patch.object(Downloader, "_download_file", return_value=False), \
             self.assertRaisesRegex(RuntimeError, "No files"):
            self.run_task(self.game())
        with self.assertRaisesRegex(RuntimeError, "package name"):
            self.run_task(self.game(package_name="../../.ssh"))
        self.assertEqual(self.folders, [])

    def test_a_cancel_while_it_is_unpacked_ends_there(self):
        downloader = self.downloader(lambda task: self.fail("must not be installed"))

        def unpack(output_dir="", progress_callback=None, cancel_check=None, **kwargs):
            progress_callback(0.4, "40%")
            self.assertFalse(downloader.pause_task(task.id))  # 7-Zip cannot be paused
            self.assertTrue(downloader.cancel_task(task.id))
            progress_callback(0.5, "50%")  # does not bring it back
            self.assertTrue(cancel_check())
            return False

        self.patch(downloader_module, "extract_archive", unpack)
        with downloader._lock:
            task = downloader.add_to_queue(self.game())
        self.until(lambda: task.status == "canceled" and downloader._active is None)
        self.assertEqual((task.status_detail, task.error_message), ("Canceled", ""))

    def test_releases_of_older_versions_are_read_but_links_are_not_followed(self):
        victim = os.path.join(self.tmp, "elsewhere")
        write(os.path.join(victim, "com.g", "secret"), "mine")
        os.symlink(victim, os.path.join(self.data, "Linked v7+1.0"))
        release = os.path.join(self.data, "Game v7+1.0 -VRP")
        write(os.path.join(release, "com.g", "main.7.com.g.obb"), "obb")
        os.symlink(os.path.join(victim, "com.g"), os.path.join(release, "extra"))
        self.assertEqual(migrate._releases_of("com.g", "7", self.data), [release])
        self.assertEqual(os.listdir(release), ["com.g"])
        self.assertTrue(os.path.isfile(os.path.join(victim, "com.g", "secret")))
        app = os.path.join(self.tmp, "app")
        self.assertEqual(migrate.restore_release_obb(app, "com.g", "7", self.data), 1)
        self.assertEqual(os.listdir(os.path.join(app, "obb")), ["main.7.com.g.obb"])


# Stands in for 7-Zip: lists what FAKE_LIST says and "unpacks" a file and, like an old 7-Zip, a link.
FAKE_7Z = """#!{python}
import os, sys, time
args = sys.argv[1:]
with open({log!r}, "a") as f:
    f.write(" ".join(args) + "\\n")
if args[0] == "l":
    print("Path = x.7z\\nType = 7z\\n----------\\nPath = a\\n" + {listing!r})
    sys.exit({code})
out = next(a[2:] for a in args if a.startswith("-o"))
open(os.path.join(out, "a.apk"), "w").close()
os.symlink({victim!r}, os.path.join(out, "data"))
for n in range({ticks}):
    print(" 10% - " + "a.apk" * 20, flush=True)
    time.sleep(0.05)
"""


class TestUnpacking(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.out = os.path.join(self.tmp, "out")
        self.log = os.path.join(self.tmp, "log")
        self.victim = os.path.join(self.tmp, "victim")
        write(os.path.join(self.victim, "save.dat"), "mine")

    def unpack(self, listing="Attributes = A -rw-r--r--", name="x.7z", code=0, ticks=0, **kwargs):
        shutil.rmtree(self.out, True)
        write(self.log)
        archive = os.path.join(self.tmp, name)
        write(archive, "x")
        exe = os.path.join(self.tmp, "7z")
        write(exe, FAKE_7Z.format(python=sys.executable, log=self.log, listing=listing, code=code, victim=self.victim,
                                  ticks=ticks))
        os.chmod(exe, 0o755)
        with patch.object(extractor, "find_7z_binary", return_value=exe):
            return extractor.extract_archive(archive, self.out, **kwargs)

    def calls(self):
        with open(self.log, encoding="utf-8") as f:
            return [line.split()[:3] for line in f]

    def test_only_names_that_end_in_7z(self):
        path = os.path.join(self.tmp, "a.7z.tar")
        with tarfile.open(path, "w") as tar:
            tar.add(os.path.join(self.victim, "save.dat"), arcname="save.dat")
        for name in ("a.7z.tar", "a.tar.gz", "a.7z.tgz", "a.7z.xz"):
            if name != "a.7z.tar":
                shutil.copy(path, os.path.join(self.tmp, name))
            self.assertFalse(extractor.extract_archive(os.path.join(self.tmp, name), self.out), name)
            self.assertEqual(os.listdir(self.out), [], name)
        self.assertEqual([extractor.is_7z_name(n) for n in ("a.7z", "a.7z.001", "a.7z.tar", "a.7z.001.partial", "7z")],
                         [True, True, False, False, False])

    def test_the_result_holds_no_links(self):
        for name, kind in (("x.7z", "-t7z"), ("x.7z.001", "-t7z.split")):
            self.assertTrue(self.unpack(name=name, password="pw"))
            self.assertEqual(os.listdir(self.out), ["a.apk"])
            self.assertEqual(self.calls(), [["l", "-slt", kind], ["x", kind, os.path.join(self.tmp, name)]])
        self.assertEqual(os.listdir(self.victim), ["save.dat"])

    def test_an_archive_with_links_is_not_unpacked_at_all(self):
        for listing in ("Attributes = A lrwxrwxrwx", "Attributes = A_ lrwxrwxrwx", "Attributes = AL", "Attributes = A prw-r--r--",
                        "Attributes = A -rw-r--r--\nPath = b\nAttributes =  lrwxrwxrwx"):
            self.assertFalse(self.unpack(listing), listing)
            self.assertEqual((len(self.calls()), os.listdir(self.out)), (1, []))
        self.assertFalse(self.unpack(code=2))
        for listing in ("Attributes = D drwxr-xr-x", "Attributes = D_ drwxr-xr-x", "Attributes = A", "Attributes = "):
            self.assertTrue(self.unpack(listing), listing)

    def test_a_cancel_ends_the_program(self):
        started = time.monotonic()
        self.assertFalse(self.unpack(ticks=600, cancel_check=lambda: True))
        self.assertLess(time.monotonic() - started, 10)
        self.assertNotIn("data", os.listdir(self.out))


class TestListArchive(unittest.TestCase):
    """What a catalog sync takes out of the mirror's list archive."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.data = os.path.join(self.tmp, "data")
        os.makedirs(self.data)
        mirrors = Config.get().raw["mirrors"]
        before = dict(mirrors)
        self.addCleanup(lambda: (mirrors.clear(), mirrors.update(before)))
        mirrors.update(enabled=True, custom_mirrors=[{"base_uri": "https://mirror.example.net", "password": ""}])
        for target, name, value in ((vrp_mirror, "DATA_DIR", self.data),
                                    (vrp_mirror, "CATALOG_CACHE_FILE", os.path.join(self.data, "catalog_cache.json")),
                                    (vrp_mirror, "GAMELIST_FILE", os.path.join(self.data, "VRP-GameList.txt")),
                                    (vrsrc, "rclone_available", lambda: True)):
            p = patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    LIST = "Name;Release;Package;Version;Updated;Size\nA Game;A Game v1;com.a.game;1;2026-10-01;5\n"

    def sync(self, fill, fetched=True):
        def fetch(base_url, password, dest_path, status=None, cancel_check=None):
            write(dest_path, "x")
            write(dest_path + ".1a2b.partial", "x")
            return fetched

        def unpack(archive, folder, password=None):
            fill(folder)
            return True

        with patch.object(vrsrc, "fetch_meta_archive", fetch), patch.object(vrp_mirror, "extract_archive", unpack):
            mirror = VrpMirror()
            mirror.sync_catalog()
        return mirror

    def files(self):
        return sorted(os.path.relpath(os.path.join(folder, name), self.data)
                      for folder, dirs, files in os.walk(self.data) for name in files + [d for d in dirs if d == "bin"])

    KEPT = [".meta/notes/A Game v1.txt", ".meta/thumbnails/com.a.game.jpg", "GameList.txt", "VRP-GameList.txt",
            "catalog_cache.json"]

    def test_only_the_list_covers_and_notes_are_kept(self):
        outside = os.path.join(self.tmp, "outside")
        write(os.path.join(outside, "secret.txt"), "mine")

        def fill(folder):
            write(os.path.join(folder, "GameList.txt"), self.LIST)
            write(os.path.join(folder, ".meta", "thumbnails", "com.a.game.jpg"), "jpg")
            write(os.path.join(folder, ".meta", "notes", "A Game v1.txt"), "note")
            write(os.path.join(folder, "bin", "fp_venc"), "program")
            write(os.path.join(folder, "app_sources", "fdroid.json"), "{}")
            write(os.path.join(folder, "github_token"), "x")
            write(os.path.join(folder, ".meta", "x.txt"), "x")
            write(os.path.join(folder, ".meta", "thumbnails", "run.sh"), "x")
            write(os.path.join(folder, ".meta", "thumbnails", "..x.jpg"), "x")
            write(os.path.join(folder, ".meta", "thumbnails", "sub", "com.b.jpg"), "x")
            write(os.path.join(folder, ".meta", "notes", "a.html"), "x")
            os.symlink(os.path.join(outside, "secret.txt"), os.path.join(folder, ".meta", "notes", "link.txt"))
            os.link(os.path.join(outside, "secret.txt"), os.path.join(folder, ".meta", "notes", "hard.txt"))

        mirror = self.sync(fill)
        self.assertEqual([g.name for g in mirror.games], ["A Game"])
        self.assertEqual(mirror.get_game_notes(mirror.games[0].id), "note")
        self.assertEqual(self.files(), self.KEPT)
        self.assertEqual(os.listdir(self.data).count("meta.7z"), 0)

    def test_links_in_place_of_a_folder_or_the_list(self):
        outside = os.path.join(self.tmp, "outside")
        write(os.path.join(outside, "com.secret.jpg"), "mine")
        write(os.path.join(outside, "list.txt"), self.LIST)

        def fill(folder):
            os.symlink(os.path.join(outside, "list.txt"), os.path.join(folder, "GameList.txt"))
            os.makedirs(os.path.join(folder, ".meta"))
            os.symlink(outside, os.path.join(folder, ".meta", "thumbnails"))

        self.assertEqual(self.sync(fill).games, [])
        self.assertEqual(self.files(), [])

    def test_a_link_an_older_sync_left_is_not_written_through(self):
        outside = os.path.join(self.tmp, "outside")
        write(os.path.join(outside, "config"), "mine")
        os.symlink(os.path.join(outside, "config"), os.path.join(self.data, "VRP-GameList.txt"))
        os.makedirs(os.path.join(self.data, ".meta"))
        os.symlink(outside, os.path.join(self.data, ".meta", "notes"))

        def fill(folder):
            write(os.path.join(folder, "VRP-GameList.txt"), self.LIST)  # the list's other name
            write(os.path.join(folder, ".meta", "notes", "A Game v1.txt"), "note")

        self.assertEqual([g.name for g in self.sync(fill).games], ["A Game"])
        self.assertEqual(os.listdir(outside), ["config"])
        with open(os.path.join(outside, "config"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "mine")

    def test_a_failed_or_interrupted_sync_leaves_nothing(self):
        old, running = (os.path.join(self.data, name) for name in ("meta.7z-old", "meta.7z-running"))
        for folder in (old, running):
            write(os.path.join(folder, "files", "x"))
        os.utime(old, (1, 1))
        self.sync(lambda folder: self.fail("nothing was fetched"), fetched=False)
        self.assertEqual(os.listdir(self.data), ["meta.7z-running"])

    def test_the_mirrors_certificate_is_checked(self):
        seen = []

        def popen(cmd, *args, **kwargs):
            seen.append(cmd)
            raise OSError("not started in this test")

        with patch.object(vrsrc, "_find_rclone", return_value="rclone"), patch.object(subprocess, "Popen", popen):
            vrsrc.fetch_meta_archive("https://mirror.example.net", "", os.path.join(self.tmp, "meta.7z"))
            vrsrc.download_game_directory("x", "https://mirror.example.net", self.tmp, game_name="y")
            vrsrc.test_connection("https://mirror.example.net", "")
        self.assertGreaterEqual(len(seen), 3)
        for cmd in seen:
            self.assertFalse([arg for arg in cmd if "check-certificate" in arg], cmd)


class TestDashboard(unittest.TestCase):
    def test_the_page_knows_a_download_that_waits_for_the_network(self):
        folder = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "frameload", "web", "static")
        with open(os.path.join(folder, "js", "app.js"), encoding="utf-8") as f:
            script = f.read()
        self.assertIn('case "waiting":', re.search(r"function downloadState\(.*?\n}", script, re.S).group(0))
        actions = re.search(r"function downloadActions\(.*?\n}", script, re.S).group(0)
        self.assertRegex(actions, r'(?s)"waiting"\) \{.*?resumeDownload.*?pauseDownload.*?cancelDownload.*?\}')
        self.assertIn('if (t.status === "installing") return "";', actions)
        # A "no" (the install has begun) is told, not taken for a cancelled download.
        self.assertIn("Too late to cancel", re.search(r"function cancelDownload\(.*?\n}", script, re.S).group(0))
        self.assertIn("err.status === 200) no();", re.search(r"async function changeDownload\(.*?\n}", script, re.S).group(0))


if __name__ == "__main__":
    unittest.main()
