"""Every test file starts with `import tests`, before anything of FrameLoad. From then on, however the tests were
started (`discover tests`, one module, pytest), the home folder is an empty temporary one and nothing leaves this
machine: FrameLoad works out its folders when it is imported, and the tests must never reach the settings, games or
server of whoever runs them. tests/test_isolation.py checks this."""
from __future__ import annotations

import atexit
import errno
import ipaddress
import os
import shutil
import socket
import sys
import tempfile

if "frameload.config" in sys.modules:
    raise RuntimeError("frameload was imported before the tests got a home folder of their own: put `import tests` first")

HOME = tempfile.mkdtemp(prefix="fl-tests-home-")
_PID = os.getpid()


def _remove_home() -> None:
    if os.getpid() == _PID:  # not in a forked child
        shutil.rmtree(HOME, ignore_errors=True)


atexit.register(_remove_home)

for _name in [n for n in os.environ if n.startswith(("FRAMELOAD_", "XDG_")) or n == "DBUS_SESSION_BUS_ADDRESS"]:
    del os.environ[_name]
os.environ["HOME"] = os.environ["USERPROFILE"] = HOME  # USERPROFILE: Windows
# Empty, so that systemctl --user finds no session: the real one runs the FrameLoad of whoever runs the tests.
os.environ["XDG_RUNTIME_DIR"] = os.path.join(HOME, "run")
os.mkdir(os.environ["XDG_RUNTIME_DIR"], 0o700)

# For the programs that tests start (curl, git, a FrameLoad server): a proxy that nobody answers.
for _name in ("http_proxy", "https_proxy", "all_proxy"):
    os.environ[_name] = os.environ[_name.upper()] = "http://127.0.0.1:9"
os.environ["no_proxy"] = os.environ["NO_PROXY"] = "localhost,127.0.0.1,::1"

_connect, _connect_ex, _getaddrinfo = socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo


def _is_here(host: object) -> bool:
    host = host.decode("ascii", "replace") if isinstance(host, bytes) else host
    if not host or host == "localhost":
        return True
    try:
        address = ipaddress.ip_address(str(host))
    except ValueError:
        return False
    return address.is_loopback or address.is_unspecified


def _leaves(sock: socket.socket, address: tuple) -> bool:
    return sock.family in (socket.AF_INET, socket.AF_INET6) and not _is_here(address[0])


def _guarded_connect(self, address):
    if _leaves(self, address):
        raise ConnectionRefusedError(errno.ECONNREFUSED, f"the tests have no network ({address[0]})")
    return _connect(self, address)


def _guarded_connect_ex(self, address):
    return errno.ECONNREFUSED if _leaves(self, address) else _connect_ex(self, address)


def _guarded_getaddrinfo(host, *args, **kwargs):
    try:
        ipaddress.ip_address(host if isinstance(host, str) else "")  # only written differently, nobody is asked
    except ValueError:
        if not _is_here(host):
            raise socket.gaierror(socket.EAI_NONAME, f"the tests have no network ({host})") from None
    return _getaddrinfo(host, *args, **kwargs)


socket.socket.connect = _guarded_connect
socket.socket.connect_ex = _guarded_connect_ex
socket.getaddrinfo = _guarded_getaddrinfo
