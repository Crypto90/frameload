"""Self-test: checks, on the headset, every assumption FrameLoad makes about the Steam Frame.

`frameload doctor` prints the result (ready to post: see format_report); the dashboard shows it under System. Each check reports what
it found, so a failing one says what to look at instead of leaving a game that silently won't start.
"""
from __future__ import annotations

import glob
import importlib.util
import os
import platform
import re
import shutil
import socket
from typing import Any, Dict, List

from ..config import ANCHOR_DIR, HOME, STEAM_DIR, server_port
from .privacy import redact
from .steamos import CONTAINERS_CONF, get_os_release, is_steam_frame, is_steam_running, lepton_status, storage_info

OK, WARN, FAIL, INFO = "ok", "warn", "fail", "info"


def _check(name: str, state: str, detail: str) -> Dict[str, str]:
    return {"name": name, "state": state, "detail": detail}


def _cameras() -> List[str]:
    names = []
    for path in sorted(glob.glob("/sys/class/video4linux/*/name")):
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                names.append(f"{os.path.basename(os.path.dirname(path))}: {f.read().strip()}")
        except OSError:
            continue
    return names


def _steam_interface() -> Dict[str, str]:
    """Steam's interface on 127.0.0.1:8080 (CEF devtools): Show and the closing of Steam's menu at a
    VR game's first picture go through it."""
    from . import steam_ui
    address = "127.0.0.1:8080"
    try:
        visible = steam_ui.steam_js("SteamClient.OpenVR.VROverlay.IsDashboardVisible()", timeout=3)
    except Exception as e:
        return _check("Steam's interface", WARN,
                      f"{address} does not answer ({e}): Show and the closing of Steam's menu when a VR game "
                      "starts cannot work. Restart Steam; if this stays, Steam was started without its debugging port.")
    if not isinstance(visible, bool):
        return _check("Steam's interface", WARN, "Steam answers, but not with the menu's state: its interface may have changed.")
    return _check("Steam's interface", OK, "Answers on 127.0.0.1:8080; Steam's menu is open." if visible else
                                           "Answers on 127.0.0.1:8080; Steam's menu is closed.")


def _steamvr_settings() -> Dict[str, str]:
    """launch.sh sets each game's refresh rate through SteamVR's IVRSettings (steamvr_settings.py)."""
    from . import steamvr_settings

    lib = next((p for p in steamvr_settings.OPENVR_LIBS if os.path.isfile(p)), "")
    if not lib:
        return _check("SteamVR refresh rate", WARN, "SteamVR's libopenvr_api.so was not found: games stay at the "
                                                    "panel's current rate.")
    try:
        vr = steamvr_settings.SteamVRSettings.open()
    except OSError as e:
        return _check("SteamVR refresh rate", WARN, f"SteamVR's settings could not be opened: {e}")
    if vr is None:
        return _check("SteamVR refresh rate", INFO, "SteamVR is not running; checked again with the next self-test.")
    vr.close()
    return _check("SteamVR refresh rate", OK, "SteamVR's per-game settings answer: each game gets its refresh rate.")


def _keep_awake() -> Dict[str, str]:
    """Whether SteamOS keeps the promise Keep Awake is built on: seen on this headset, not assumed (power.history)."""
    from . import power

    if not power.KeepAwake.available():
        return _check("Keep Awake", WARN, "This system has no systemd-inhibit, so FrameLoad cannot keep it awake.")
    seen = power.history()
    if seen["slept"]:
        return _check("Keep Awake", WARN,
                      f"The headset slept for {seen['slept'] / 60:.0f} min in all although FrameLoad kept it awake. If you did not "
                      "send it to sleep yourself, choose a longer time until sleep in Steam's settings before long "
                      "downloads, and please report this.")
    if seen["held"] >= 1800:
        return _check("Keep Awake", OK, f"Kept the headset awake for {seen['held'] / 60:.0f} min so far; it never slept meanwhile.")
    return _check("Keep Awake", INFO, "Not used for long yet, so FrameLoad cannot tell whether it works on this headset. To "
                                      "try it: choose a short time until sleep in Steam's settings, press Until I Switch It "
                                      "Off under System > Keep Awake, leave the headset for longer than that, then run this again.")


def run_checks() -> Dict[str, Any]:
    checks: List[Dict[str, str]] = []
    osr = get_os_release()
    os_label = f"{osr.get('NAME', platform.system())} {osr.get('VERSION_ID', '')} {osr.get('BUILD_ID', '')} ({platform.machine()})".strip()
    on_frame = is_steam_frame()
    checks.append(_check("Device", OK if on_frame else WARN,
                         os_label if on_frame else f"{os_label} - not SteamOS on ARM64, so this is not a Steam Frame."))

    lepton = lepton_status()
    checks.append(_check("Lepton", OK if lepton["installed"] else FAIL,
                         lepton["path"] if lepton["installed"]
                         else "Not found in any Steam library. It ships with the Frame; Steam can reinstall it (app 3029110)."))

    podman = shutil.which("podman")
    checks.append(_check("podman", OK if podman else FAIL, podman or "Not found; Lepton's containers need it."))
    keyring = False
    try:
        with open(CONTAINERS_CONF, "r", encoding="utf-8") as f:
            keyring = bool(re.search(r"^\s*keyring\s*=\s*false", f.read(), re.M))
    except OSError:
        pass
    checks.append(_check("podman keyring fix", OK if keyring else WARN,
                         "keyring = false is set." if keyring
                         else "Not set: after about 200 game starts per boot every container fails. System > Apply Podman Keyring Leak Fix."))

    missing = [tool for tool in ("bash", "flock", "setsid", "find") if not shutil.which(tool)]
    checks.append(_check("Launcher tools", FAIL if missing else OK,
                         "Missing: {0}".format(", ".join(missing)) if missing else "bash, flock, setsid and find are available."))

    users = glob.glob(os.path.join(STEAM_DIR, "userdata", "*", "config"))
    checks.append(_check("Steam library", OK if users else WARN,
                         f"No Steam user found under {STEAM_DIR}; shortcuts cannot be added." if not users else
                         f"{STEAM_DIR} ({len(users)} user(s)); Steam is running." if is_steam_running() else
                         f"{STEAM_DIR} ({len(users)} user(s)); Steam is not running."))

    if is_steam_running():
        checks.append(_steam_interface())

    try:
        from ..manager.installed import InstalledManager
        games = InstalledManager.list_installed()
    except Exception as e:
        games = []
        checks.append(_check("Installed games", FAIL, f"Could not read the library: {e}"))
    lepton_games = [g for g in games if g.get("kind") in ("quest", "flat")]
    no_apk = [g["package"] for g in lepton_games if not g.get("apk_present")]
    unported = [g["title"] for g in lepton_games if (g.get("compat") or {}).get("level") == "needs_port"]
    blocked = [g["title"] for g in lepton_games if (g.get("compat") or {}).get("level") == "blocked"]
    from ..manager import migrate
    waiting = [g for g in lepton_games if migrate.needs_migration(g["package"])]
    state = FAIL if no_apk else (WARN if unported or blocked or waiting else OK)
    detail = [f"{len(games)} installed in {ANCHOR_DIR}."]
    if no_apk:
        detail.append(f"Missing game.apk: {', '.join(no_apk)}.")
    if unported:
        detail.append(f"Need porting: {', '.join(unported)}.")
    if blocked:
        detail.append(f"Cannot run: {', '.join(blocked)}.")
    if waiting:
        why = next((migrate.failed[g["package"]] for g in waiting if g["package"] in migrate.failed), "")
        names = ", ".join(g["title"] for g in waiting)
        detail.append(f"Not brought up to date for this FrameLoad yet: {names} ({why})." if why else
                      f"Not brought up to date for this FrameLoad yet: {names}.")
        detail.append("Close them, check the free space, then restart FrameLoad.")
    checks.append(_check("Installed games", state, " ".join(detail)))

    try:
        from ..installer import porting
        port = porting.status()
        ready = port["installed"] and port["tools_ready"]
        checks.append(_check("Quest porting (FramePort)", OK if ready else INFO,
                             f"FramePort {port['version']} with its tools. {port['limited']}" if ready and port.get("limited")
                             else f"FramePort {port['version']} with its tools." if ready
                             else "FramePort is installed; its tools are not." if port["installed"]
                             else "Not set up. Needed only for Quest games that are not ported yet."))
    except Exception as e:
        checks.append(_check("Quest porting (FramePort)", WARN, str(e)))
        port = {"version": ""}

    # Ported games are told they run on a Meta Quest 3 (FramePort 1.4.0's headset_model; porting.port_as_quest3).
    ported = [g for g in lepton_games if g.get("framebridge") and g.get("headset")]
    quest2 = [g["title"] for g in ported if g.get("headset") == "quest2"]
    try:
        from ..installer.porting import QUEST3_SINCE, _version_tuple
        new_enough = bool(port.get("version")) and _version_tuple(port["version"]) >= QUEST3_SINCE
    except Exception:
        new_enough = False
    seen = [f"{len(ported) - len(quest2)} of {len(ported)} ported games see a Meta Quest 3." if ported else "No ported games yet."]
    if quest2:
        seen.append(f"Still Quest 2: {', '.join(quest2)}.")
        if not new_enough:
            seen.append("FramePort is older than 1.4.0, so they stay that way until it updates.")
    checks.append(_check("Headset identity", OK if ported and not quest2 else (WARN if quest2 else INFO), " ".join(seen)))
    checks.append(_steamvr_settings())
    from . import screenshot
    view = screenshot.device()
    checks.append(_check("Headset view", OK if view else INFO,
                         f"{view}: screenshots of what the headset shows (System > Headset Screenshot)." if view else
                         "SteamVR's headset view webcam (/dev/video99) is not there: no headset screenshots."))
    if port.get("version"):
        try:
            from ..installer import framebridge_patch
            from ..installer.porting import _version_tuple, note_old_adapters
            build = framebridge_patch.find_build(port["version"])
            old = note_old_adapters(port["version"])
            own_fix = _version_tuple(port["version"]) >= framebridge_patch.OWN_FIX_SINCE
            fixes = [f"FramePort {port['version']} ports with FrameLoad's fixes ({build['tag']})." if build else
                     f"FramePort {port['version']} has the fix for games that stop at their loading screen itself." if own_fix else
                     f"FramePort {port['version']} is too old for the fix of games that stop at their loading screen; "
                     "FrameLoad updates it by itself."]
            if old:
                fixes += [f"Ported with FrameLoad's older one: {', '.join(old)}.",
                          "If one crashes while it loads, press Port Again on its page."]
            checks.append(_check("FrameBridge fixes", OK if build or own_fix else INFO, " ".join(fixes)))
        except Exception as e:
            checks.append(_check("FrameBridge fixes", WARN, str(e)))
    venv_ok = all(importlib.util.find_spec(m) for m in ("venv", "ensurepip"))
    version = platform.python_version()
    checks.append(_check("Python", OK if venv_ok else WARN, version if venv_ok else
                         f"{version}; venv/ensurepip missing, so FramePort cannot be installed automatically."))

    store = storage_info()
    checks.append(_check("Storage", OK if store["free_gb"] >= 5 else WARN, f"{store['free_gb']} GB free in {HOME}."))

    checks.append(_keep_awake())

    cameras = _cameras()
    checks.append(_check("Cameras", INFO,
                         "; ".join(cameras) if cameras else "No video devices are visible to this user."))
    runtime = os.path.expanduser("~/.config/openxr/1/active_runtime.json")
    hands = ["Controller-driven (XR_EXT_hand_tracking from the controllers' finger sensors).",
             "The Frame has no camera hand tracking."]
    if os.path.exists(runtime):
        hands.append(f"OpenXR runtime: {os.path.realpath(runtime)}.")
    checks.append(_check("Hand tracking", INFO, " ".join(hands)))

    node = socket.gethostname()
    checks.append(_check("Dashboard address", INFO,
                         f"Reachable by IP address, http://localhost:{server_port()} or http://{node}.local:{server_port()}. "
                         "Other host names: frameload allow-host <name>."))

    worst = FAIL if any(c["state"] == FAIL for c in checks) else (WARN if any(c["state"] == WARN for c in checks) else OK)
    return {"state": worst, "on_frame": on_frame, "checks": checks}


def format_report(report: Dict[str, Any], full: bool = False) -> str:
    """What `frameload doctor` prints: people post it when they ask for help, so without the home folder, host name
    and the like (privacy.redact) unless `full`."""
    marks = {OK: "[ ok ]", WARN: "[warn]", FAIL: "[FAIL]", INFO: "[info]"}
    text = "\n".join(f"{marks[c['state']]} {c['name']}: {c['detail']}" for c in report["checks"])
    return text if full else redact(text)
