"""SteamOS, hardware, and Lepton runtime discovery for Steam Frame."""
from __future__ import annotations

import glob
import json
import os
import platform
import re
import shutil
import subprocess
from typing import Any, Dict, List, Optional, Tuple

try:
    import tomllib
except ImportError:  # Python before 3.11
    tomllib = None  # type: ignore[assignment]

from ..config import ANCHOR_DIR, HOME, STEAM_DIR
from .fsutil import write_file

LEPTON_APPID = "3029110"
CONTAINERS_CONF = os.path.join(HOME, ".config/containers/containers.conf")
POWER_SUPPLY = "/sys/class/power_supply"
CHARGER_TYPES = ("Mains", "USB", "USB_C", "USB_PD", "USB_PD_DRP", "USB_DCP", "USB_CDP", "USB_ACA", "Wireless")


def get_os_release() -> Dict[str, str]:
    info: Dict[str, str] = {}
    if os.path.exists("/etc/os-release"):
        try:
            with open("/etc/os-release", "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    k, _, v = line.strip().partition("=")
                    if k:
                        info[k] = v.strip('"')
        except OSError:
            pass
    return info


def is_steamos() -> bool:
    info = get_os_release()
    return "steamos" in info.get("ID", "").lower() or "steamos" in info.get("NAME", "").lower()


def is_steam_frame() -> bool:
    """SteamOS on 64-bit ARM. The Frame is the only such device; a Steam Deck is x86_64."""
    return platform.machine().lower() in ("aarch64", "arm64") and is_steamos()


def steam_libraries() -> List[str]:
    libs = [os.path.join(STEAM_DIR, "steamapps")]
    vdf = os.path.join(STEAM_DIR, "steamapps/libraryfolders.vdf")
    if os.path.exists(vdf):
        try:
            with open(vdf, "r", encoding="utf-8", errors="replace") as f:
                text = f.read()
            for path in re.findall(r'"path"\s+"([^"]+)"', text):
                p = os.path.join(path, "steamapps")
                if p not in libs and os.path.isdir(p):
                    libs.append(p)
        except OSError:
            pass
    return libs


def find_app(name_regex: str) -> Optional[Dict[str, str]]:
    for lib in steam_libraries():
        for acf in glob.glob(os.path.join(lib, "appmanifest_*.acf")):
            try:
                with open(acf, "r", encoding="utf-8", errors="replace") as f:
                    text = f.read()
            except OSError:
                continue
            name_m = re.search(r'"name"\s+"([^"]*)"', text)
            if name_m and re.search(name_regex, name_m[1], re.IGNORECASE):
                appid_m = re.search(r'"appid"\s+"(\d+)"', text)
                installdir_m = re.search(r'"installdir"\s+"([^"]*)"', text)
                if appid_m and installdir_m:
                    return {
                        "appid": appid_m[1],
                        "name": name_m[1],
                        "dir": os.path.join(lib, "common", installdir_m[1])
                    }
    return None


def lepton_status() -> Dict[str, Any]:
    """Locates Lepton, which ships with the Steam Frame as a Steam app in one of its libraries."""
    app = find_app(r"^Lepton$") or find_app(r"Lepton")
    candidates = []
    if app:
        candidates.append(os.path.join(app["dir"], "lepton"))
    candidates.extend([
        os.path.join(STEAM_DIR, "steamapps/common/Lepton/lepton"),
        os.path.join(HOME, ".local/share/Steam/steamapps/common/Lepton/lepton"),
        "/usr/bin/lepton",
    ])

    lepton_bin = None
    for c in candidates:
        if os.path.isfile(c) and os.access(c, os.X_OK):
            lepton_bin = c
            break

    dev_app = find_app(r"Lepton Development")
    return {
        "installed": lepton_bin is not None,
        "path": lepton_bin,
        "appid": app["appid"] if app else LEPTON_APPID,
        "name": app["name"] if app else "Lepton",
        "has_dev_app": dev_app is not None,
    }


def install_lepton_request() -> bool:
    """Asks Steam to (re)install Lepton: a repair for a system whose copy has gone missing."""
    try:
        subprocess.Popen(
            ["steam", "-ifrunning", f"steam://install/{LEPTON_APPID}"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True
        )
        return True
    except OSError:
        return False


def proton_status() -> Dict[str, Any]:
    tools = []
    for lib in steam_libraries():
        for d in glob.glob(os.path.join(lib, "common/Proton*")):
            if os.path.isdir(d):
                tools.append(os.path.basename(d))
    return {
        "installed_tools": tools,
        "has_proton": len(tools) > 0,
    }


def ensure_host_podman_fixes(strict: bool = False) -> List[str]:
    """Prevents rootless podman from leaking a kernel session keyring per container start (keyring = false in
    containers.conf). Runs when the server starts and from System's button, which wants the reason (strict) when it
    does not work."""
    try:
        return _turn_keyring_off()
    except (OSError, ValueError) as e:
        message = f"{CONTAINERS_CONF} was left as it is, because keyring = false could not be added to it: {e}"
        if strict:
            raise ValueError(message) from e
        print(f"[FrameLoad] {message}")
        return []


def _turn_keyring_off() -> List[str]:
    text = ""
    if os.path.exists(CONTAINERS_CONF):
        with open(CONTAINERS_CONF, "r", encoding="utf-8", newline="") as f:
            text = f.read()
    if re.search(r"^\s*keyring\s*=", text, re.M):
        return []

    lines = "# FrameLoad: prevent rootless podman keyring exhaustion leak on Lepton\nkeyring = false\n"
    table = re.search(r"^[ \t]*\[[ \t]*containers[ \t]*\][ \t]*(#.*)?(\r?\n|$)", text, re.M)
    if table:
        head = text[:table.end()]
        text = head + ("" if head.endswith("\n") else "\n") + lines + text[table.end():]
    else:
        text += ("" if not text or text.endswith("\n") else "\n") + "[containers]\n" + lines
    if tomllib:
        tomllib.loads(text)  # podman starts no game with a containers.conf that is not valid
    os.makedirs(os.path.dirname(CONTAINERS_CONF), exist_ok=True)
    write_file(CONTAINERS_CONF, text.encode("utf-8"))
    return ["podman keyring=false configured"]


def battery_state() -> Optional[Dict[str, Any]]:
    if not os.path.exists(POWER_SUPPLY):
        return None

    def read_sys(path: str) -> str:
        try:
            with open(path, "r", encoding="utf-8") as f:
                return f.read().strip()
        except OSError:
            return ""

    battery = None
    plugged = False
    try:
        for name in sorted(os.listdir(POWER_SUPPLY)):
            d = os.path.join(POWER_SUPPLY, name)
            kind = read_sys(os.path.join(d, "type"))
            cap = read_sys(os.path.join(d, "capacity"))
            status = read_sys(os.path.join(d, "status"))
            online = read_sys(os.path.join(d, "online"))

            if kind == "Battery" and battery is None and cap.isdigit():
                battery = {
                    "percent": int(cap),
                    "status": status,
                }
            elif kind in CHARGER_TYPES and online == "1":
                plugged = True
    except OSError:
        pass

    if battery is not None:
        battery["plugged"] = plugged or battery["status"] in ("Charging", "Full")
        battery["draining"] = battery["status"] == "Discharging"
    return battery


def storage_info() -> Dict[str, Any]:
    usage = shutil.disk_usage(HOME)
    free_bytes, total_bytes = usage.free, usage.total
    used_bytes = total_bytes - free_bytes

    return {
        "free_bytes": free_bytes,
        "total_bytes": total_bytes,
        "used_bytes": used_bytes,
        "free_gb": round(free_bytes / (1024 ** 3), 1),
        "total_gb": round(total_bytes / (1024 ** 3), 1),
        "percent_used": round((used_bytes / max(total_bytes, 1)) * 100, 1),
    }


def _process_running(name: str) -> bool:
    try:
        return subprocess.run(["pgrep", "-x", name], capture_output=True, timeout=3).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def is_steam_running() -> bool:
    return _process_running("steam")


def is_desktop_mode() -> bool:
    return _process_running("plasmashell")


def get_system_summary() -> Dict[str, Any]:
    osr = get_os_release()
    uname = platform.uname()
    return {
        "hostname": uname.node,
        "arch": uname.machine,
        "os_name": osr.get("NAME", "Linux"),
        "os_version": osr.get("VERSION_ID", ""),
        "build_id": osr.get("BUILD_ID", ""),
        "is_steamos": is_steamos(),
        "is_steam_frame": is_steam_frame(),
        "steam_running": is_steam_running(),
        "desktop_mode": is_desktop_mode(),
        "lepton": lepton_status(),
        "proton": proton_status(),
        "battery": battery_state(),
        "storage": storage_info(),
    }


def trigger_steam_keyboard(action: str = "show") -> Dict[str, Any]:
    """Triggers the Steam Frame / SteamOS on-screen virtual keyboard.

    Supports:
    1. Steam Client URL protocol (steam -ifrunning steam://open/keyboard)
    2. KDE Plasma Virtual Keyboard DBus trigger (Desktop Mode)
    3. Wayland / gamescope ydotool / xdotool input synthesis (Super + X chord)
    """
    url = "steam://open/keyboard" if action != "hide" else "steam://close/keyboard"
    tried = []

    # 1. Primary Steam URI trigger
    try:
        proc = subprocess.run(
            ["steam", "-ifrunning", url],
            capture_output=True,
            text=True,
            timeout=3
        )
        tried.append("steam -ifrunning")
        if proc.returncode == 0:
            return {"success": True, "method": "steam_uri", "action": action}
    except Exception as e:
        tried.append(f"steam error: {e}")

    # 2. KDE Plasma Virtual Keyboard DBus trigger (Desktop Mode)
    if is_desktop_mode():
        try:
            dbus_cmd = [
                "qdbus", "org.kde.kded5", "/modules/keyboard",
                "org.kde.kded5.keyboard.show" if action != "hide" else "org.kde.kded5.keyboard.hide"
            ]
            res = subprocess.run(dbus_cmd, capture_output=True, text=True, timeout=2)
            tried.append("qdbus kded5")
            if res.returncode == 0:
                return {"success": True, "method": "kde_dbus", "action": action}
        except Exception as e:
            tried.append(f"dbus error: {e}")

    # 3. Input chord simulation (Steam + X / Super + X)
    try:
        if shutil.which("ydotool"):
            # KEY_LEFTMETA (125) + KEY_X (45)
            subprocess.run(["ydotool", "key", "125:1", "45:1", "45:0", "125:0"], capture_output=True, timeout=2)
            return {"success": True, "method": "ydotool_steam_x", "action": action}
        elif shutil.which("xdotool"):
            subprocess.run(["xdotool", "key", "super+x"], capture_output=True, timeout=2)
            return {"success": True, "method": "xdotool_steam_x", "action": action}
    except Exception as e:
        tried.append(f"chord error: {e}")

    return {
        "success": False,
        "action": action,
        "tried": tried,
        "error": "Could not invoke Steam OSK. Ensure Steam is running or press Steam + X."
    }

