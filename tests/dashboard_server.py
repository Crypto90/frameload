"""The dashboard's real server on a small made-up library, for tests in a browser (test_dashboard_browser.py) and to
look at a change by hand: HOME=<an empty folder> python3 tests/dashboard_server.py [port]

It prints its port. What runs is what the file $HOME/running names (one package per line). Nothing leaves the machine:
every connection to another address is refused (allow_only_this_machine), the update check is made up, and the VR catalog
holds invented titles. HOME must be a folder of its own: it is filled."""
from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def allow_only_this_machine() -> None:
    """Covers, the compatibility list and app lists are looked up on the internet: not from a test."""
    connect, look_up = socket.socket.connect, socket.getaddrinfo
    here = ("127.0.0.1", "::1", "localhost")

    def local_connect(sock, address):
        if sock.family != getattr(socket, "AF_UNIX", None) and str(address[0]) not in here:
            raise OSError(f"refused in a test: {address[0]}")
        return connect(sock, address)

    def local_look_up(host, *args, **kwargs):
        if host not in here:
            raise OSError(f"refused in a test: {host}")
        return look_up(host, *args, **kwargs)
    socket.socket.connect, socket.getaddrinfo = local_connect, local_look_up
    for name in list(os.environ):
        if name.lower().endswith("_proxy"):  # a proxy on this machine would carry it outside all the same
            del os.environ[name]
    os.environ["PATH"] = "/nonexistent"  # and no program of this machine is started: no Steam, no systemctl, no podman


HOME = os.path.expanduser("~")
MARK = os.path.join(HOME, ".frameload-test-home")
if os.listdir(HOME) and not os.path.exists(MARK):
    sys.exit(f"This fills HOME with test games, and {HOME} is not empty: start it with HOME set to an empty folder.")
open(MARK, "w").close()
allow_only_this_machine()

from frameload import config, server  # noqa: E402
from frameload.catalog.downloader import Downloader  # noqa: E402
from frameload.catalog.models import CatalogGame  # noqa: E402
from frameload.catalog.vrp_mirror import VrpMirror  # noqa: E402
from frameload.manager.installed import InstalledManager  # noqa: E402
from frameload.manager.storage import StorageManager  # noqa: E402
from frameload.manager.updates import UpdateManager  # noqa: E402

GAMES = [("com.studio.alpha", "Alpha Arena", "quest"), ("com.studio.beta", "Beta Beats", "quest"),
         ("com.studio.gamma", "Gamma Golf", "quest"), ("com.studio.delta", "Delta Dash", "quest"),
         ("org.apps.notes", "Notes", "flat"), ("org.apps.radio", "Radio", "flat")]
real_devices = StorageManager.get_devices


def devices():
    """This machine's own drive and two made-up ones: a card and a stick."""
    inner = dict(real_devices()[0], is_default=True)
    extra = [("ext_card", "microSD Card (card)", "microsd"), ("ext_stick", "USB Drive (stick)", "usb")]
    return [inner] + [dict(inner, id=i, name=name, label=i, path=os.path.join(HOME, i), is_default=False, is_external=True,
                           is_sd_card=kind == "microsd", device_type=kind, supports_lepton=True, filesystem="ext4")
                      for i, name, kind in extra]


def running():
    try:
        with open(os.path.join(HOME, "running"), encoding="utf-8") as f:
            wanted = f.read().split()
    except OSError:
        return []
    return [f"lepton-steamlaunch-{100 + i}" for i, (package, _, _) in enumerate(GAMES) if package in wanted]


def seed():
    now = int(time.time())
    for i, (package, title, kind) in enumerate(GAMES):
        folder = os.path.join(config.ANCHOR_DIR if i != 3 else os.path.join(HOME, "ext_card", "quest-frame"), package)
        os.makedirs(os.path.join(folder, "lepton-app"), exist_ok=True)
        os.makedirs(os.path.join(folder, "lepton-data"), exist_ok=True)
        with open(os.path.join(folder, "lepton-app", "game.apk"), "wb") as f:
            f.write(b"\0" * (4096 * (i + 1)))
        with open(os.path.join(folder, ".last_played"), "w", encoding="utf-8") as f:
            f.write(str(now - 3600 * (i + 1)))
        with open(os.path.join(folder, "deployment.json"), "w", encoding="utf-8") as f:
            json.dump({"package": package, "title": title, "appid": 100 + i, "kind": kind, "is_vr": kind == "quest", "anchor": folder,
                       "base": folder, "time": now - 86400 * (i + 1), "version_name": "1.0", "version_code": "1",
                       "layout_version": 99, "framebridge": kind == "quest", "compat": {"level": "ready", "label": "Ready"}}, f)
    os.makedirs(os.path.join(HOME, "ext_stick"), exist_ok=True)


def main() -> None:
    seed()
    StorageManager.get_devices = staticmethod(devices)
    InstalledManager._get_running_lepton_containers = staticmethod(running)
    UpdateManager._check_app_update_now = staticmethod(lambda: {
        "has_update": False, "current_version": server.__version__, "latest_version": server.__version__, "is_git": False})
    Downloader.get()
    config.Config.get()["mirrors"] = dict(config.Config.get()["mirrors"], enabled=True)  # for the invented titles below
    config.Config.get()["compat"] = {"show": False, "share": False}
    mirror = VrpMirror()
    titles = [CatalogGame(name=f"Test Title {n:03}", release_name=f"Test Title {n:03}", package_name=f"com.titles.t{n:03}",
                          version_code="1", last_updated="2026-01-01", size_bytes=1000 + n, downloads=1000 - n) for n in range(130)]
    mirror.games, mirror.games_by_id = titles, {g.id: g for g in titles}
    server._mirror_instance = mirror
    httpd = ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1]) if len(sys.argv) > 1 else 0), server.FrameLoadApiHandler)
    httpd.daemon_threads = True
    print(httpd.server_address[1], flush=True)
    threading.Thread(target=lambda: (sys.stdin.read(), os._exit(0)), daemon=True).start()  # ends with the test that started it
    httpd.serve_forever()


if __name__ == "__main__":
    main()
