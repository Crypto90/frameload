"""redact(): takes out of a log what identifies the player, before it is copied, saved or sent.

Session reports, GitHub issues, FrameLoad's own log and the printed self-test all go through this one function. It
knows patterns, so something a game writes in a form of its own can remain. Versions, times, addresses in memory and
code names stay readable: they are what the log is read for. tests/test_privacy.py has a sample of every kind.
"""
from __future__ import annotations

import functools
import getpass
import ipaddress
import os
import re
import socket
from typing import List, Tuple

from ..config import HOME

# Host and user names that many headsets share, or that are ordinary words of a log.
GENERIC_HOSTS = ("localhost", "steamdeck", "steamos", "steamframe", "steam-frame", "steam", "frame", "linux", "android")
GENERIC_USERS = ("deck", "root", "user", "steam", "gamer", "player", "system", "data", "app", "shell", "android")
UNIT_SUFFIXES = ("service", "socket", "scope", "slice", "timer", "target", "mount", "device", "so")

# What may stand between a name and its value: = : and the quotes of JSON, also of JSON inside a string, or only the
# quotes ("AccountName"  "x" in Steam's files).
_IS = r"(?:\\?[\"']?[ \t]{0,8}[=:][ \t]{0,8}\\?[\"']?|[\"'][ \t]{1,8}[\"'])"
# A value in quotes to its end, spaces and all.
_QUOTED = r"(?<=[\"'])[^\"'\\\n]"
_NOTHING = r"(?!(?:null|none|true|false)\b|<)"

# (pattern, replacement), in this order. Every quantifier in front of a fixed character has a limit: a log can hold
# lines of many KB without a space.
_RULES: Tuple[Tuple["re.Pattern[str]", str], ...] = tuple((re.compile(p, re.I), r) for p, r in (
    # Passwords, keys and tokens
    (r"(?<=://)[^\s:/@\"']{1,128}:[^\s/@\"']{1,256}(?=@)", "<secret>"),
    (r"(?:(?<![0-9A-Za-z])|(?<=%7C))ey[AJ][\w-]{8,}\.[\w-]{8,}(?:\.[\w-]*)?", "<secret>"),
    (r"\b(?:github_pat_|gh[pousr]_)\w{16,}", "<secret>"),
    (rf"(\bauthorization{_IS}(?:(?:basic|bearer|token|oauth)[ \t]+)?)(?!(?:basic|bearer|token|oauth)\b)[\w.~+/|-]{{6,}}={{0,2}}",
     r"\1<secret>"),
    (r"(\b(?:set-)?cookie:[ \t]{0,4})[\w.-]{1,64}=[^\n]+", r"\1<secret>"),
    (r"(\bbearer[ \t]+)(?=[\w.~+/-]*\d)[\w.~+/-]{8,}={0,2}", r"\1<secret>"),
    (rf"((?:pass(?:word|wd|phrase)|psk|\bpwd(?!{_IS}[/~])|(?:api|secret|private|access)[_-]?key|secret){_IS})"
     rf"{_NOTHING}(?:{_QUOTED}{{3,256}}|[^\s\"'\\&,;(){{}}\[\]]{{3,}})", r"\1<secret>"),
    # "token" is an ordinary word of Android's (token=android.os.BinderProxy@1f): only a value with a digit and no @.
    (rf"((?:token|ticket|session_?id){_IS})(?=[^\s\"'&,;]{{0,256}}\d)[\w.~+/%|-]{{12,}}=*(?!@)(?![\w.~+/%|-])", r"\1<secret>"),
    (r"([?&](?:[\w-]{0,32}(?:signature|credential)|sig|auth|key|code)=)[^\s&\"'<]{8,}", r"\1<secret>"),
    (rf"(\be?ssid{_IS})(?:(?<=[\"'])[^\"'\n]{{1,64}}|(?<![\"'])[^\s\"',;<][^,;\n]{{0,31}})", r"\1<wifi>"),
    (r"(\bssid\s+[\"'])[^\"'\n]{1,64}", r"\1<wifi>"),
    # Accounts
    (rf"(\b(?:steam_?(?:app_?)?user|(?:user|player|persona|account|nick|login|steam)[_ ]?name){_IS}){_NOTHING}"
     rf"(?:{_QUOTED}{{1,64}}|[^\s\"'\\&,;<(){{}}\[\]]{{1,64}})", r"\1<name>"),
    (r"(?<!\d)7656119\d{10}(?!\d)", "<steamid>"),
    (r"\[?\b[UG]:[0-5]:\d{3,}(?::\d+)?\b\]?", "<steamid>"),
    (r"\bSTEAM_[0-5]:[01]:\d+", "<steamid>"),
    (r"(userdata[/\\]+)\d+", r"\1<id>"),
    (rf"((?:account|steam|friend|player|user|profile|oculus|meta|org[_ -]?scoped)[_ ]?id(?:32|64)?(?:{_IS}|[ \t]{{1,4}}))\d{{6,}}\b", r"\1<id>"),
    # Devices
    (rf"((?:(?:android|device|machine|hardware|advertising|install|installation|unique)[_-]?id|uniqueIdentifier){_IS})"
     r"(?!0x)(?=[\w-]*\d)[\w-]{8,}", r"\1<id>"),
    (r"\bLH[RB]-[0-9A-F]{6,}\b", "<serial>"),
    (r"(serial(?:[ _-]?(?:number|num|no))?[\\\"' \t=:#\[\]]{1,8})(?=[A-Z0-9-]*\d)(?=[A-Z0-9-]*[A-Z]|\d{8})[A-Z0-9][A-Z0-9-]{5,}\b",
     r"\1<serial>"),
))

# Not a piece of system@framework@boot.oat, how Android writes a path into a file name: a backtrace names such files.
EMAIL_RE = re.compile(r"(?<![\w.+@-])[\w.+-]{1,64}(?:@|%40)(?!\d+\.\d)(?:[\w-]{1,63}\.){1,8}([A-Za-z]{2,24})(?![\w@-])")
# aa:bb:cc:dd:ee:ff, with - or _ too, and the eight parts of an EUI-64
MAC_RE = re.compile(r"(?<![0-9A-Za-z])[0-9A-Fa-f]{2}([:_-])[0-9A-Fa-f]{2}(?:\1[0-9A-Fa-f]{2}){4}"
                    r"(?:\1[0-9A-Fa-f]{2}\1[0-9A-Fa-f]{2})?(?!\1[0-9A-Fa-f]{2}(?![0-9A-Za-z]))(?![0-9A-Za-z])")
IPV4_RE = re.compile(r"(?<![\d.])(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})(?!\d|\.\d)")
# An address on the internet (2..., 3...), at home (fc.., fd..) or on the cable (fe80): four digits come first, which
# no time (12:34:56) and hardly a C++ name (std::string) has.
IPV6_RE = re.compile(r"(?:(?<![\w:])|(?<=[a-z]{3}:))(?:[23][0-9a-f]{3}|f[cd][0-9a-f]{2}|fe[89ab][0-9a-f])"
                     r"(?::[0-9a-f]{0,4}){2,9}(?:%[\w.-]{1,16})?(?!\w)", re.I)
# "SteamVR 2.9.6.1", "version=1.2.3.4", "v1.29.4.0": four numbers after such a word are a version when the first is
# below 10. Not "Unity: 5.6.7.8": there the word is the log's tag.
VERSION_BEFORE_RE = re.compile(
    r"(?:(?:version(?:_?(?:name|code|id))?|(?<![a-z])(?:v|ver|versions|build|release|revision|rev|firmware))[\s:=/(\[\\\"'_-]{0,6}|"
    r"(?<![a-z])(?:driver|sdk|runtime|engine|plugin|loader|openxr|vulkan|opengl|egl|gles|steamvr|steamos|openvr|lepton|proton|"
    r"wine|mesa|turnip|android|unity|unreal|ue4|ue5|godot|frameport|frameload|framebridge|ovrport|ovrplugin|vrapi|python|"
    r"kernel|rootfs|podman|fmod|wwise)[ /_-])v?$", re.I)
PORT_AFTER_RE = re.compile(r":\d{2,5}\b|/\d{1,2}\b(?!\.)")


@functools.lru_cache(maxsize=4)
def _own_rules(home: str, host: str, user: str) -> List[Tuple["re.Pattern[str]", str]]:
    """What is special about this headset: its home folder, host name and user name."""
    rules: List[Tuple["re.Pattern[str]", str]] = []
    for folder in sorted({home, os.path.realpath(home)} if home else (), key=len, reverse=True):
        if len(folder) > 1:
            rules.append((re.compile(re.escape(folder) + r"(?![\w-])"), "~"))
    # The user's folder on any drive and of any user: /home/<name>, /run/media/<name>.
    rules.append((re.compile(r"(?<![\w.~-])((?:/var|/mnt/\w+)?/home/|/run/media/)(?!<)[^/\s\"':;,)\]]+"), r"\1<user>"))
    if len(user) > 2 and user.lower() not in GENERIC_USERS:
        name = re.escape(user)
        rules.append((re.compile(rf"(?<=[/\\]){name}(?![\w.-])|(?<![\w.-]){name}(?=@[\w<])"
                                 rf"|(?<=user=){name}\b|(?<=USER=){name}\b|(?<=user ){name}\b|(?<=\(){name}(?=\))"), "<user>"))
    for name in dict.fromkeys((host, host.split(".", 1)[0])):
        if len(name) > 2 and name.lower() not in GENERIC_HOSTS:
            # name-2.local: how the network calls the second device of that name
            rules.append((re.compile(rf"(?<![\w-]){re.escape(name)}(?![\w-](?!\d{{1,3}}\.local))", re.I), "<host>"))
    return rules


def _user() -> str:
    try:
        return getpass.getuser()
    except (OSError, KeyError, ImportError):  # no such user in /etc/passwd
        return ""


def _email(m: "re.Match[str]") -> str:
    return m.group(0) if m.group(1).lower() in UNIT_SUFFIXES else "<email>"  # user@1000.service


def _mac(m: "re.Match[str]") -> str:
    if re.search(r"(?:^|[^0-9A-Za-z])[0-9A-Fa-f]{2}[:_-]$", m.string[max(0, m.start() - 4):m.start()]):
        return m.group(0)  # a piece of something longer, a certificate's fingerprint
    # With - or _ it could be a date and time, which has no letters.
    return "<mac>" if m.group(1) == ":" or re.search("[A-Fa-f]", m.group(0)) else m.group(0)


def _ipv6(m: "re.Match[str]") -> str:
    found = address = m.group(0)
    while address.count(":") > 1:
        try:
            ipaddress.IPv6Address(address.split("%", 1)[0])
            return "<ip>" + found[len(address):]
        except ValueError:  # "2003:e5::1: timed out", or a port behind it
            address = address[:address.rindex(":")]
    return found


def redact(text: str, keep: str = "") -> str:
    """The text without the home folder, user and host name, addresses (network, hardware, e-mail), Steam and other
    account ids, serial numbers, tokens and passwords. keep: text that stays although it looks like an address (a
    game's version, 1.40.6.2)."""
    for pattern, replacement in _own_rules(HOME, socket.gethostname(), _user()):
        text = pattern.sub(replacement, text)
    for pattern, replacement in _RULES:
        text = pattern.sub(replacement, text)
    text = EMAIL_RE.sub(_email, text)
    text = MAC_RE.sub(_mac, text)
    text = IPV6_RE.sub(_ipv6, text)

    def ipv4(m: "re.Match[str]") -> str:
        parts = [int(p) for p in m.groups()]
        if max(parts) > 255 or parts[0] in (0, 127) or m.group(0) in keep:
            return m.group(0)
        if parts[0] < 10 and VERSION_BEFORE_RE.search(text, max(0, m.start() - 40), m.start()) \
                and not PORT_AFTER_RE.match(text, m.end()):
            return m.group(0)
        return "<ip>"
    return IPV4_RE.sub(ipv4, text)
