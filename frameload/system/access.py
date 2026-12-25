"""Who may use the dashboard.

Requests from the headset itself (loopback) are trusted. Any other device on the network has to be
paired once: the headset's dashboard shows a six-digit code, the device enters it and receives a
session cookie. Without that, other machines on the same Wi-Fi could install or delete things.
A device that was not used for SESSION_DAYS has to be paired again.
"""
from __future__ import annotations

import contextlib
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import socket
import subprocess
import threading
import time
import urllib.parse
from typing import Any, Dict, List, Optional

from ..config import FRAMELOAD_DIR, Config
from .fsutil import write_json

PAIRED_FILE = os.path.join(FRAMELOAD_DIR, "paired_devices.json")
COOKIE_NAME = "frameload_session"
CODE_TTL = 300
MAX_ATTEMPTS = 5       # wrong codes from one address: it has to wait for the next code, other devices do not
MAX_ATTEMPTS_ALL = 50  # wrong codes from all addresses together: the code is withdrawn
MAX_DEVICES = 20
SESSION_DAYS = 90
SEEN_EVERY = 3600      # a device's last use is written at most this often (seconds)

_lock = threading.Lock()
# "wrong": address -> its wrong tries for this code; "withdrawn": the address of the last one when that ended the code;
# "used": what the device that was let in with it is called
_code: Dict[str, Any] = {"value": "", "expires": 0.0, "wrong": {}, "withdrawn": "", "used": ""}
MDNS_SOCKET = "/run/avahi-daemon/socket"  # there while avahi answers for <this machine>.local


def is_loopback(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address.split("%")[0])
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    return (mapped or ip).is_loopback


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _load() -> List[Dict[str, Any]]:
    try:
        with open(PAIRED_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return [d for d in data if isinstance(d, dict)] if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _save(devices: List[Dict[str, Any]]) -> None:
    os.makedirs(os.path.dirname(PAIRED_FILE), exist_ok=True)
    write_json(PAIRED_FILE, devices)
    with contextlib.suppress(OSError):
        os.chmod(PAIRED_FILE, 0o600)


def new_code() -> Dict[str, Any]:
    """A fresh pairing code, shown on the headset. Replaces any earlier one."""
    with _lock:
        _code.update(value=f"{secrets.randbelow(1000000):06d}", expires=time.time() + CODE_TTL, wrong={}, withdrawn="", used="")
        return {"code": _code["value"], "expires_in": CODE_TTL}


def code_state() -> Dict[str, Any]:
    """What the headset shows beside the code: whether it still works, which device used it, and which entered wrong ones."""
    with _lock:
        return {"active": bool(_code["value"]) and time.time() <= _code["expires"], "withdrawn": _code["withdrawn"],
                "used": _code["used"],
                "refused": [address for address, tries in _code["wrong"].items() if tries >= MAX_ATTEMPTS]}


def redeem(code: str, label: str = "", address: str = "") -> Optional[str]:
    """Exchanges a correct, unexpired code for a session token. A code works once."""
    code = str(code).strip()
    with _lock:
        wrong = _code["wrong"]
        if not _code["value"] or time.time() > _code["expires"] or wrong.get(address, 0) >= MAX_ATTEMPTS:
            return None
        if not re.fullmatch(r"[0-9]{6}", code) or not hmac.compare_digest(code, _code["value"]):
            wrong[address] = wrong.get(address, 0) + 1
            if sum(wrong.values()) >= MAX_ATTEMPTS_ALL:  # guessing
                _code.update(value="", expires=0.0, withdrawn=address or "another device")
            return None
        token = secrets.token_urlsafe(32)
        now = time.time()
        devices = [d for d in _load() if not _expired(d)]
        label = " ".join("".join(c if c.isprintable() else " " for c in label).split())[:60] or "Device"
        devices.append({"id": secrets.token_hex(6), "token_sha256": _digest(token), "label": label,
                        "created": now, "last_seen": now, "address": address})
        _save(devices[-MAX_DEVICES:])
        _code.update(value="", expires=0.0, used=label)
        return token


def _last_seen(device: Dict[str, Any]) -> Optional[float]:
    """When a device was last used; None when that is not known (paired with v1.6.1 or older, not used since)."""
    seen = device.get("last_seen")
    return float(seen) if isinstance(seen, (int, float)) else None


def _expired(device: Dict[str, Any]) -> bool:
    seen = _last_seen(device)
    return seen is not None and time.time() - seen > SESSION_DAYS * 86400


def is_valid(token: str, address: str = "") -> bool:
    """Whether this is a paired device's session. Notes that the device was used, and from where."""
    if not token:
        return False
    wanted = _digest(token)
    device = next((d for d in _load() if hmac.compare_digest(wanted, str(d.get("token_sha256", "")))), None)
    if device is None or _expired(device):
        return False
    if time.time() - (_last_seen(device) or 0) >= SEEN_EVERY:
        _note_use(wanted, address)
    return True


def _note_use(digest: str, address: str) -> None:
    with _lock, contextlib.suppress(OSError):  # a full drive must not lock a paired device out
        devices, now = _load(), time.time()
        used = next((d for d in devices if d.get("token_sha256") == digest), None)
        if used is None or now - (_last_seen(used) or 0) < SEEN_EVERY:  # removed, or another request was first
            return
        used.update(last_seen=now, address=address)
        for device in devices:
            if _last_seen(device) is None:  # from an older version: its SESSION_DAYS start now
                device["last_seen"] = now
        _save(devices)


def devices() -> List[Dict[str, Any]]:
    return [{"id": d.get("id", ""), "label": d.get("label", ""), "created": d.get("created", 0),
             "last_seen": _last_seen(d) or 0, "address": d.get("address", "")} for d in _load() if not _expired(d)]


# ----------------------------------------------------------------------------- the dashboard's extra host names

def host_name(typed: str) -> str:
    """The host name in what somebody typed, as a browser sends it; '' when there is none.
    'http://Frame.home.arpa:5050/' -> 'frame.home.arpa'"""
    typed = str(typed).strip().lower()
    try:
        host = (urllib.parse.urlsplit(typed if "//" in typed else f"//{typed}").hostname or "").rstrip(".")
        host = host.encode("idna").decode("ascii")
    except ValueError:  # UnicodeError is one too
        return ""
    return host if re.fullmatch(r"[a-z0-9_-]{1,63}(\.[a-z0-9_-]{1,63})*", host) else ""


def allow_host(name: str, remove: bool = False) -> List[str]:
    """Adds a name to server.allowed_hosts, or removes it. Returns the names that are allowed now."""
    typed, host = str(name).strip().lower(), host_name(name)
    with Config.lock:
        cfg = Config.get()
        before = [str(h) for h in cfg["server"].get("allowed_hosts", [])]
        if not host and not (remove and typed in before):  # up to v1.6.1 anything could be added
            raise ValueError(f"That is not a host name: {name}")
        hosts = [h for h in before if h not in (typed, host)] + ([] if remove else [host])
        cfg["server"] = {**cfg["server"], "allowed_hosts": hosts}
    return hosts


# Interfaces of containers and virtual bridges: another device cannot reach the headset through them.
VIRTUAL_INTERFACES = ("lo", "docker", "br-", "veth", "virbr", "podman", "cni", "tun", "tap", "wg")


def lan_addresses() -> List[Dict[str, str]]:
    """The headset's IPv4 addresses another device on the same network can open, Wi-Fi first."""
    found: List[Dict[str, str]] = []
    try:
        out = subprocess.run(["ip", "-4", "-o", "addr", "show", "scope", "global"],
                             capture_output=True, text=True, timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        out = ""
    for line in out.splitlines():
        # "3: wlan0    inet 192.168.1.23/24 brd 192.168.1.255 scope global dynamic wlan0 ..."
        match = re.match(r"^\d+:\s+(\S+)\s+inet\s+(\d+\.\d+\.\d+\.\d+)/", line)
        if match and not match.group(1).startswith(VIRTUAL_INTERFACES):
            found.append({"interface": match.group(1), "ip": match.group(2)})
    if not found:
        # Without iproute2: the address the system would send from (a UDP connect sends nothing).
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(("192.0.2.1", 9))
                ip = s.getsockname()[0]
            if not ipaddress.ip_address(ip).is_loopback:
                found.append({"interface": "", "ip": ip})
        except (OSError, ValueError):
            pass
    found.sort(key=lambda a: 0 if a["interface"].startswith(("wl", "wifi")) else 1)
    return found


def local_name() -> str:
    """<this machine>.local as avahi answers for it: without the network's domain, and with the name it has now."""
    name = host_name(socket.gethostname().split(".")[0])
    return f"{name}.local" if name and name != "localhost" else ""


def easy_name() -> str:
    """local_name(), which is easier to type than an address; '' when nothing here answers for it."""
    return local_name() if os.path.exists(MDNS_SOCKET) else ""


def revoke(device_id: str = "") -> int:
    """Forgets one paired device, or all of them when no id is given."""
    with _lock:
        current = _load()
        kept = [d for d in current if device_id and d.get("id") != device_id]
        _save(kept)
        return len(current) - len(kept)
