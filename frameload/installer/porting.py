"""On-device porting of Quest games, by driving FramePort's command line on the headset.

A game built for Meta's runtime needs three things FrameLoad has no code of its own for: OVRPort's
conversion to generic OpenXR (a Java tool), FramePort's native FrameBridge adapter, and re-signing.
FramePort (GPL-3.0, github.com/spoopyghosty0/frameport) publishes all of it behind a command line
that runs on Linux ARM64, so FrameLoad installs that into its own folder and calls:

    frameport tools install            # Java runtime, OVRPort, apksigner (FramePort downloads them)
    frameport scan <folder>            # analyse the APK, pick the patches
    frameport build <package> --outdir <dir>

FRAMEPORT_HOME keeps FramePort's data inside FrameLoad's folder and out of the user's own FramePort.
"""
from __future__ import annotations

import contextlib
import glob
import http.client
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
import zipfile
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from ..config import CACHE_DIR, FRAMELOAD_DIR, Config
from ..system.fsutil import GameBusy, game_change, is_recent
from . import placing
from .apk_analysis import inspect_apk

FRAMEPORT_REPO = "spoopyghosty0/frameport"
RELEASE_API = f"https://api.github.com/repos/{FRAMEPORT_REPO}/releases/latest"
RELEASE_BY_VERSION = f"https://api.github.com/repos/{FRAMEPORT_REPO}/releases/tags/v{{version}}"
VENV_DIR = os.path.join(FRAMELOAD_DIR, "frameport-venv")
FRAMEPORT_HOME = os.path.join(FRAMELOAD_DIR, "frameport-home")
STAGING_DIR = os.path.join(CACHE_DIR, "port-source")
OUTPUT_DIR = os.path.join(CACHE_DIR, "ported")
UNPORTED_APK = "unported.apk"
KEY_BACKUP_DIR = os.path.join(os.path.expanduser("~"), "Documents", "FrameLoad-signing-keys")
# FramePort dependencies that have no ready-made ARM64 package and need a C compiler, which SteamOS
# does not ship. FramePort imports them only inside the patches that use them (UnityPy: "Unity: turn
# off MSAA"), so its command line works without them.
OPTIONAL_DEPENDENCIES = ("unitypy",)
LIMITED_MARKER = os.path.join(VENV_DIR, "frameload-limited.txt")
STATE_FILE = os.path.join(FRAMELOAD_DIR, "porting_state.json")
RETRY_SECONDS = 6 * 3600           # after a failed automatic setup (no network, for instance)
UPDATE_CHECK_SECONDS = 7 * 24 * 3600  # FramePort gains per-game fixes often

Log = Callable[[str], None]


class PortingError(RuntimeError):
    pass


def _venv_cli() -> str:
    return os.path.join(VENV_DIR, "Scripts" if os.name == "nt" else "bin", "frameport.exe" if os.name == "nt" else "frameport")


def find_cli() -> Optional[List[str]]:
    """The FramePort command to run: a configured one, FrameLoad's own install, or one on PATH."""
    configured = Config.get().get("porting", {}).get("frameport_command")
    if configured:
        return [str(c) for c in configured] if isinstance(configured, list) else [str(configured)]
    if os.path.isfile(_venv_cli()):
        return [_venv_cli()]
    found = shutil.which("frameport")
    return [found] if found else None


def _env() -> Dict[str, str]:
    env = dict(os.environ)
    env["FRAMEPORT_HOME"] = FRAMEPORT_HOME
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return env


def _lowest_priority() -> None:
    """In the child: OVRPort (Java) and the signing tools take every core for minutes; a game that runs
    meanwhile (Epic Roller Coasters hung the GPU while one was porting) gets the CPU first."""
    try:
        os.nice(19)
    except OSError:
        pass


def _run(cmd: List[str], log: Log, timeout: int) -> Tuple[int, str]:
    """Runs a command, streaming its output to the log. Returns (exit code, output). After timeout seconds it is ended
    with all it started: a Java that hangs would keep its output open, and no other game could be ported any more."""
    log("$ " + " ".join(cmd))
    # Idle disk priority too (ionice -c3: reads only when nothing else does); children inherit both.
    ionice = shutil.which("ionice")
    try:
        proc = subprocess.Popen(([ionice, "-c3"] if ionice else []) + cmd, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, env=_env(), text=True, encoding="utf-8",
                                errors="replace", preexec_fn=_lowest_priority if os.name == "posix" else None,
                                start_new_session=True)
    except OSError as e:
        raise PortingError(f"Could not start {cmd[0]}: {e}") from e

    def end() -> None:
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)

    lines: List[str] = []
    killer = threading.Timer(timeout, end)
    killer.daemon = True
    killer.start()
    try:
        for line in proc.stdout:  # type: ignore[union-attr]
            line = line.rstrip()
            lines.append(line)
            log(line)
        code = proc.wait()
    except BaseException:  # Ctrl-C in a terminal does not reach a session of its own
        end()
        raise
    finally:
        killer.cancel()
        if proc.stdout:
            proc.stdout.close()
    return code, "\n".join(lines)


def status() -> Dict[str, Any]:
    """Whether porting is set up on this machine."""
    cli = find_cli()
    info: Dict[str, Any] = {
        "installed": False,
        "command": cli,
        "version": "",
        "tools_ready": False,
        "tools": [],
        "managed": bool(cli and cli[0] == _venv_cli()),
        "limited": "",
    }
    if info["managed"] and os.path.isfile(LIMITED_MARKER):
        try:
            with open(LIMITED_MARKER, "r", encoding="utf-8") as f:
                info["limited"] = f.read().strip()
        except OSError:
            pass
    if not cli:
        return info
    try:
        ver = subprocess.run(cli + ["--version"], capture_output=True, text=True, timeout=60, env=_env())
        match = re.search(r"FramePort\s+(\S+)", ver.stdout)
        info["installed"] = ver.returncode == 0 and bool(match)
        info["version"] = match.group(1) if match else ""
        if info["installed"]:
            tools = subprocess.run(cli + ["tools", "status"], capture_output=True, text=True, timeout=120, env=_env())
            for line in tools.stdout.splitlines():
                parts = line.split()
                if len(parts) >= 2:
                    info["tools"].append({"name": parts[0], "installed": parts[1] == "installed"})
            needed = [t for t in info["tools"] if t["name"].lower() != "revive"]
            info["tools_ready"] = bool(needed) and all(t["installed"] for t in needed)
    except (OSError, subprocess.SubprocessError) as e:
        info["error"] = str(e)
    return info


def latest_wheel() -> Tuple[str, str]:
    """(version, download URL) of FramePort's command-line wheel in its newest release."""
    return _release_wheel(RELEASE_API)


def _release_wheel(url: str) -> Tuple[str, str]:
    req = urllib.request.Request(url, headers={"User-Agent": "FrameLoad", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        release = json.load(resp)
    for asset in release.get("assets", []):
        name = asset.get("name", "")
        if name.startswith("frameport-") and name.endswith("-py3-none-any.whl"):
            return release.get("tag_name", ""), asset["browser_download_url"]
    raise PortingError("FramePort's release has no command-line wheel.")


def _keys_dir() -> str:
    return os.path.join(FRAMEPORT_HOME, "overport-workspace", "signatures")


def backup_signing_keys() -> str:
    """Copies the per-game signing keys out of FrameLoad's folder. Returns the folder, '' if none."""
    source = _keys_dir()
    keys = [n for n in os.listdir(source) if n.endswith(".keystore")] if os.path.isdir(source) else []
    if not keys:
        return ""
    os.makedirs(KEY_BACKUP_DIR, exist_ok=True)
    for name in keys:
        shutil.copy2(os.path.join(source, name), os.path.join(KEY_BACKUP_DIR, name))
    return KEY_BACKUP_DIR


def _install_without_optional(pip: List[str], venv_python: str, wheel: str, log: Log) -> Tuple[int, str]:
    """Second attempt: FramePort itself, then every dependency except the ones that need a compiler."""
    log("A dependency could not be built on this system (no C compiler). Installing FramePort without it...")
    code, out = _run(pip + ["--no-deps", wheel], log, 900)
    if code:
        return code, out
    listing = subprocess.run(
        [venv_python, "-c", "from importlib.metadata import requires; print('\\n'.join(requires('frameport') or []))"],
        capture_output=True, text=True, timeout=60, env=_env())
    wanted, skipped = [], []
    for line in listing.stdout.splitlines():
        requirement, _, marker = line.partition(";")
        if "extra" in marker:  # development extras
            continue
        name = re.match(r"[A-Za-z0-9_.\-]+", requirement.strip())
        if not name:
            continue
        if name.group(0).lower() in OPTIONAL_DEPENDENCIES:
            skipped.append(name.group(0))
        else:
            wanted.append(requirement.strip())
    if not wanted:
        return 1, "FramePort's dependency list could not be read: " + listing.stderr[-300:]
    code, out = _run(pip + wanted, log, 1800)
    if not code:
        note = (f"Installed without {', '.join(skipped) or 'an optional dependency'}: "
                "FramePort's \"Unity: turn off MSAA\" fix is not available on this system.")
        with open(LIMITED_MARKER, "w", encoding="utf-8") as f:
            f.write(note)
        log(note)
    return code, out


def _pip_install(wheel: str, log: Log, again: bool = False) -> None:
    """Installs or upgrades FramePort's wheel in FrameLoad's own Python environment. again: the version that is
    installed already, to get its files back (pip's --upgrade alone does nothing then)."""
    venv_python = os.path.join(os.path.dirname(_venv_cli()), "python.exe" if os.name == "nt" else "python")
    if not os.path.isfile(venv_python):
        code, out = _run([sys.executable or "python3", "-m", "venv", VENV_DIR], log, 300)
        if code:
            raise PortingError("Could not create a Python environment for FramePort: " + out[-400:])
    pip = [venv_python, "-m", "pip", "install", "--disable-pip-version-check", "--no-cache-dir", "--upgrade"]
    code, out = _run(pip + (["--force-reinstall", "--no-deps"] if again else []) + [wheel], log, 1800)
    if code and not again:
        code, out = _install_without_optional(pip, venv_python, wheel, log)
    if code or not os.path.isfile(_venv_cli()):
        raise PortingError("pip could not install FramePort: " + out[-600:])


def setup(log: Log) -> Dict[str, Any]:
    """Installs FramePort's command line into FrameLoad's folder and lets it fetch its tools."""
    os.makedirs(FRAMEPORT_HOME, exist_ok=True)
    cli = find_cli()
    if not cli:
        version, wheel = latest_wheel()
        log(f"Installing FramePort {version} (command line) into {VENV_DIR}")
        try:
            _pip_install(wheel, log)
        except PortingError:
            shutil.rmtree(VENV_DIR, ignore_errors=True)
            raise
        cli = [_venv_cli()]
    log("Downloading FramePort's tools (Java runtime, OVRPort, apksigner)...")
    code, out = _run(cli + ["tools", "install"], log, 3600)
    if code:
        raise PortingError("FramePort could not install its tools: " + out[-600:])
    if os.path.isdir(KEY_BACKUP_DIR):  # keys saved by an earlier uninstall
        _run(cli + ["tools", "import-keys", KEY_BACKUP_DIR], log, 120)
    return status()


def update(log: Log, wheel: str, version: str) -> Dict[str, Any]:
    """Moves FrameLoad's own FramePort to a newer release and refreshes its tools."""
    log(f"Updating FramePort to {version}")
    _pip_install(wheel, log)
    code, out = _run([_venv_cli(), "tools", "install", "--update"], log, 3600)
    if code:
        log("FramePort's tools could not be refreshed; the installed ones stay in use.")
    result = status()
    # A newer FramePort may port what the previous one could not.
    if clear_failed_ports() and is_auto():
        result["ported"] = port_pending(log)
    return result


def repair_adapter(version: str, log: Log) -> None:
    """Installs FrameLoad's own FramePort again when an older FrameLoad left FramePort 1.4.0's adapter in it
    (framebridge_patch.has_old_adapter). Done once per FramePort version; when it could not be installed, the next
    port after RETRY_SECONDS tries again. The port goes on either way."""
    from . import framebridge_patch

    if not version or not framebridge_patch.has_old_adapter(VENV_DIR):
        return
    last = _state().get("adapter_repair") or {}
    if last.get("version") == version and (last.get("done") or is_recent(last.get("time"), RETRY_SECONDS)):
        return
    attempt = {"version": version, "time": time.time()}
    _save_state(adapter_repair=attempt)
    log(f"FramePort {version} still has the adapter of FramePort 1.4.0. Installing FramePort {version} again...")
    try:
        _pip_install(_release_wheel(RELEASE_BY_VERSION.format(version=version))[1], log, again=True)
    except (OSError, http.client.HTTPException, ValueError, KeyError, PortingError) as e:
        log(f"That did not work, so this game gets the old adapter: {e}")
        return
    _save_state(adapter_repair={**attempt, "done": True})


def _stage(apk_path: str, package: str) -> str:
    """A folder holding only this game's APK, the layout `frameport scan` expects."""
    folder = os.path.join(STAGING_DIR, package)
    shutil.rmtree(folder, ignore_errors=True)
    os.makedirs(folder)
    _link_or_copy(apk_path, os.path.join(folder, f"{package}.apk"))
    return folder


def _link_or_copy(source: str, target: str) -> None:
    try:
        os.link(source, target)
    except OSError:
        shutil.copy2(source, target)


def _cli_version(cli: List[str]) -> str:
    try:
        ver = subprocess.run(cli + ["--version"], capture_output=True, text=True, timeout=60, env=_env())
    except (OSError, subprocess.SubprocessError):
        return ""
    match = re.search(r"FramePort\s+(\S+)", ver.stdout)
    return match.group(1) if match else ""


def port_apk(apk_path: str, package: str, log: Log) -> str:
    """Converts one Quest APK for the Steam Frame and returns the path of the signed result."""
    if find_cli() and not os.path.isfile(apk_path):
        raise PortingError(f"APK not found: {apk_path}")
    result = _build(lambda: _stage(apk_path, package), package, log)
    if not inspect_apk(result).framebridge:
        raise PortingError("The built APK does not contain the FrameBridge adapter.")
    return result


@contextlib.contextmanager
def merged(parts: List[str], package: str, version_code: str, log: Log) -> Iterator[Tuple[str, str]]:
    """One APK of an app that comes in parts (split APKs; the first is the base), made and signed by FramePort, which
    also ports it when it is a Quest game: (that APK, the same one before porting). Both are gone when the block ends."""
    unpacked = os.path.join(FRAMEPORT_HOME, "bundles", package)  # FramePort's merged copies of this app
    # A folder of its own each time, and no copy of an earlier version: FramePort would go on using that one.
    staging = os.path.join(STAGING_DIR, f"{package}-{uuid.uuid4().hex[:8]}")
    for left in (unpacked, *glob.glob(os.path.join(glob.escape(STAGING_DIR), f"{package}-*"))):  # by one that was cut off
        shutil.rmtree(left, ignore_errors=True)

    def stage() -> str:
        folder = os.path.join(staging, package)
        os.makedirs(folder)
        for number, part in enumerate(parts):
            _link_or_copy(part, os.path.join(folder, f"{number:02d}-{os.path.basename(part)}"))
        return folder

    result = ""
    try:
        result = _build(stage, package, log)
        made = inspect_apk(result)
        if (made.package_name, made.version_code) != (package, version_code) \
                or any(issue["code"] == "splits" for issue in made.compat["issues"]):
            raise PortingError("FramePort could not make one APK of this app's parts.")
        yield result, next(iter(glob.glob(os.path.join(glob.escape(unpacked), "*", f"{package}.apk"))), "")
    finally:
        shutil.rmtree(staging, ignore_errors=True)
        shutil.rmtree(unpacked, ignore_errors=True)
        folder = os.path.realpath(os.path.dirname(result)) if result else ""
        if any(folder.startswith(os.path.realpath(own) + os.sep) for own in (OUTPUT_DIR, FRAMEPORT_HOME)):
            shutil.rmtree(folder, ignore_errors=True)


def _build(stage: Callable[[], str], package: str, log: Log) -> str:
    """Lets FramePort analyse and build what stage() puts into a folder. Returns the path of the signed APK."""
    cli = find_cli()
    if not cli:
        raise PortingError("FramePort is not set up yet.")

    if cli[0] == _venv_cli():  # FrameLoad's own FramePort: its adapter may get FrameLoad's patches
        from . import framebridge_patch
        version = _cli_version(cli)
        try:
            repair_adapter(version, log)
            framebridge_patch.ensure(version, VENV_DIR, log)
        except OSError as e:
            log(f"FrameBridge patch skipped: {e}")

    folder = stage()
    outdir = os.path.join(OUTPUT_DIR, package)
    shutil.rmtree(outdir, ignore_errors=True)
    os.makedirs(outdir)
    try:
        code, out = _run(cli + ["scan", folder], log, 1800)
        if code:
            raise PortingError("FramePort could not analyse the game: " + out[-600:])
        code, out = _run(cli + ["build", package, "--outdir", outdir, "--verbose"], log, 7200)
        built = re.search(r"^" + re.escape(package) + r": (OK|CHECKS FAILED) -> (.+)$", out, re.M)
        if not built:
            # FramePort prints one line with the reason; the full output is in the job's log.
            reason = re.search(r"^" + re.escape(package) + r": FAILED (.+)$", out, re.M)
            raise PortingError("FramePort could not port this game: "
                               + (reason.group(1).strip() if reason else out[-400:]))
        result = built.group(2).strip()
        if not os.path.isfile(result):
            raise PortingError(f"FramePort reported {result}, but that file does not exist.")
        if built.group(1) != "OK":
            log("FramePort's own checks reported problems with this build; it may not start.")
        return result
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _is_original_of(original: str, current: str) -> bool:
    """Whether the untouched APK kept from an earlier port is the one the installed APK was made from. After an update
    it is the old version's: porting that would take the game back to it."""
    if not os.path.isfile(original):
        return False
    try:
        installed = inspect_apk(current)
        return installed.framebridge and inspect_apk(original).version_code == installed.version_code
    except (OSError, ValueError, zipfile.BadZipFile):
        return False


def keep_original(apk_path: str, base: str) -> None:
    """Keeps the untouched APK of a ported game: a later FramePort may port it better. It is there whole or not at all:
    a cut off one takes room for nothing."""
    original = os.path.join(base, UNPORTED_APK)
    with contextlib.suppress(FileNotFoundError):
        os.remove(original)
    try:
        _link_or_copy(apk_path, original + placing.INCOMING)
        os.replace(original + placing.INCOMING, original)
    finally:
        with contextlib.suppress(OSError):
            os.remove(original + placing.INCOMING)


def port_installed_game(package: str, log: Log) -> Dict[str, Any]:
    """Ports a game that is already installed and replaces its APK. Saves and OBB files stay."""
    from ..manager.installed import InstalledManager, require_drive
    from .lepton_quest import LeptonInstaller

    dep = InstalledManager.get_game(package)
    if not dep or dep.get("kind", "quest") != "quest":
        raise PortingError(f"{package} is not an installed Quest game.")
    require_drive(dep)
    base = dep.get("base") or dep.get("anchor")
    anchor = dep.get("anchor") or base
    current = os.path.join(base, "lepton-app", "game.apk")
    original = os.path.join(base, UNPORTED_APK)
    # An update replaced the APK the original was kept of: then the new one is ported, and kept instead.
    source = original if _is_original_of(original, current) else current
    if placing.is_running(package):  # known now, not after minutes of converting
        raise placing.GameRunning(dep.get("title", package), package)

    ported = port_apk(source, package, log)

    try:
        # Held from this look to the last file: an update that ends in between must not be replaced by the version before.
        with game_change(package, "updated", wait=placing.WAIT):
            # Converting takes minutes: what was built from an APK that is gone by now must not replace the present one.
            now = InstalledManager.get_game(package)
            if not now:
                raise PortingError(f"{dep.get('title', package)} was uninstalled while it was being ported.")
            if now.get("time") != dep.get("time") or now.get("anchor") != dep.get("anchor"):
                raise GameBusy(f"{dep.get('title', package)} was updated or moved while it was being ported. Port it again.")
            if source == current:
                keep_original(current, base)
            log("Installing the ported build...")
            result = LeptonInstaller.install_quest_game(
                package_name=package, title=dep.get("title", package), apk_path=ported,
                target_anchor=os.path.dirname(anchor), device_id=dep.get("device_id", "internal"))
    finally:
        shutil.rmtree(os.path.dirname(ported), ignore_errors=True)
    log(f"Done: {result['compat'].get('label', '')}")
    return result


def is_auto() -> bool:
    """Whether Quest games that need it are ported right after they are installed."""
    return bool(Config.get().get("porting", {}).get("auto", True))


def needs_port(game: Dict[str, Any]) -> bool:
    return game.get("kind") == "quest" and (game.get("compat") or {}).get("level") == "needs_port"


def _set_flags(package: str, **flags: Any) -> None:
    """Records porting state (port_pending, port_failed, port_error) in a game's deployment.json."""
    from ..manager.tuning import TuningManager

    try:
        TuningManager.update_dep(package, lambda dep: dep.update(flags))
    except FileNotFoundError:  # uninstalled meanwhile
        pass


def _set_pending(package: str, pending: bool, requested: bool = False) -> None:
    """Marks a game as waiting for the porting tools. requested: a player asked for this game (Port &
    Play, Set Up Now for it), so it is ported even with automatic porting switched off."""
    if pending and requested:
        _set_flags(package, port_pending=True, port_requested=True)
    elif pending:
        _set_flags(package, port_pending=True)
    else:
        _set_flags(package, port_pending=False, port_requested=False)


def pending_games() -> List[Dict[str, Any]]:
    """Installed Quest games that still need porting and have not already failed to port.

    With automatic porting on that is every such game, wherever it came from; with it off, only
    games a player asked to port (games queued while it was still on wait until it is on again)."""
    from ..manager.installed import InstalledManager, away

    automatic = is_auto()
    found = []
    for game in InstalledManager.list_installed():
        dep = InstalledManager.get_game(game["package"]) or {}
        if needs_port(dep) and not away(dep) and not dep.get("port_failed") and (automatic or dep.get("port_requested")):
            found.append({"package": game["package"], "title": dep.get("title", game["package"])})
    return found


# FramePort 1.4.0 makes every game it ports report a Meta Quest 3 (its device.headset_model patch). Games
# ported before still say "Oculus Quest2" and pick Quest 2 quality presets and refresh rates (Epic Roller
# Coasters: HeadsetType Oculus_Quest_2 before, Meta_Quest_3 and a 90 Hz request after porting it again).
QUEST3_SINCE = (1, 4, 0)


def _version_tuple(version: str) -> Tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version.split("+")[0].split(".dev")[0])[:3])


def headset_of(dep: Dict[str, Any]) -> str:
    """The headset a game's APK reports (apk_analysis.headset_identity), read once and kept on the game."""
    from .apk_analysis import headset_identity

    if "headset" not in dep:
        apk = os.path.join(dep.get("base") or dep.get("anchor") or "", "lepton-app", "game.apk")
        if not os.path.isfile(apk):
            return ""  # on a card that is out (FramePort keeps files there): asked again once it is back
        dep["headset"] = headset_identity(apk)
        try:
            _set_flags(dep["package"], headset=dep["headset"])
        except (OSError, KeyError):
            pass
    return dep["headset"]


def quest2_games(frameport_version: str) -> List[Dict[str, Any]]:
    """Games FrameLoad ported that still report a Quest 2 and have not been ported again with this FramePort."""
    from ..manager.installed import InstalledManager, away

    if not frameport_version or _version_tuple(frameport_version) < QUEST3_SINCE:
        return []
    found = []
    for game in InstalledManager.list_installed():
        dep = InstalledManager.get_game(game["package"]) or {}
        if away(dep) or dep.get("kind") != "quest" or dep.get("installed_by") != "frameload" or not dep.get("framebridge"):
            continue
        if dep.get("identity_ported_with") == frameport_version or headset_of(dep) != "quest2":
            continue
        found.append({"package": game["package"], "title": dep.get("title", game["package"])})
    return found


def port_as_quest3(log: Log, frameport_version: str) -> List[str]:
    """Ports every game that still reports a Quest 2 again, one at a time and never while a game runs. Each
    is tried once per FramePort version; a failure only goes to the log, the game keeps its working build."""
    from ..manager.installed import InstalledManager

    done = []
    for game in quest2_games(frameport_version):
        if any(g.get("is_running") for g in InstalledManager.list_installed()):
            log("A game is running: the others are ported again later.")
            break
        log(f"Porting {game['title']} again so it sees a Meta Quest 3...")
        try:
            port_installed_game(game["package"], log)
            done.append(game["package"])
        except GameBusy as e:  # it was started meanwhile: tried again later
            log(str(e))
            continue
        except Exception as e:  # the old build still works: keep it
            log(f"{game['title']}: {e}")
        # Recorded once the attempt is over: a port cut off by a restart is tried again.
        _set_flags(game["package"], identity_ported_with=frameport_version)
    return done


# Runs with FrameLoad's own adapter, and nobody has tried it with FramePort's yet: ported again only when the player asks.
KEEP_OLD_ADAPTER = ("co.yomune.gargantua",)


def note_old_adapters(frameport_version: str) -> List[str]:
    """Marks the games that still carry FrameLoad's own adapter (old_adapter on the game: its page offers to port it
    again) once FramePort has a better one. Reads each APK once. Returns the titles of the marked ones."""
    from ..manager.installed import InstalledManager
    from . import framebridge_patch

    if _version_tuple(frameport_version or "") < framebridge_patch.OWN_FIX_SINCE:
        return []
    marked = []
    for game in InstalledManager.list_installed():
        dep = InstalledManager.get_game(game["package"]) or {}
        if dep.get("kind") != "quest" or dep.get("installed_by") != "frameload" or not dep.get("framebridge"):
            continue
        if "old_adapter" not in dep:
            apk = os.path.join(dep.get("base") or dep.get("anchor") or "", "lepton-app", "game.apk")
            if not os.path.isfile(apk):
                continue  # on a card that is out, as in headset_of
            dep["old_adapter"] = framebridge_patch.has_patch(apk, framebridge_patch.OUR_MARKER)
            try:
                _set_flags(game["package"], old_adapter=dep["old_adapter"])
            except OSError:
                pass
        if dep["old_adapter"]:
            marked.append(dep.get("title", game["package"]))
    return marked


def stuck_games(frameport_version: str) -> List[Dict[str, Any]]:
    """Games FrameLoad ported that another adapter can help: ported again with it once (per patched build, or per
    FramePort version since that has the fix itself). Those whose last session never showed a picture and whose build
    cannot end a frame the game never began (SWORDS of GARGANTUA), and those with FrameLoad's own adapter that never
    showed one either, or are Unreal games it can crash."""
    from ..manager import sessions
    from ..manager.installed import InstalledManager, away
    from . import framebridge_patch

    if not frameport_version:
        return []
    own_fix = _version_tuple(frameport_version) >= framebridge_patch.OWN_FIX_SINCE
    build = framebridge_patch.find_build(frameport_version)
    if not build and not own_fix:
        return []
    tag = build["tag"] if build else f"frameport-{frameport_version}"
    found = []
    for game in InstalledManager.list_installed():
        dep = InstalledManager.get_game(game["package"]) or {}
        if away(dep) or dep.get("kind") != "quest" or dep.get("installed_by") != "frameload" or not dep.get("framebridge") \
                or dep.get("patch_ported_with") == tag:
            continue
        record = sessions.last_record(game["package"]) or {}
        if not record or record.get("outcome") in ("start_failed", "interrupted"):
            continue
        # Known to have drawn nothing for a while: not one that was stopped while it loaded, or that nobody watched.
        never = (record.get("frames") or {}).get("drew") is False and int(record.get("duration") or 0) >= 60
        if own_fix and dep.get("old_adapter"):
            crashes = record.get("outcome") == "crashed" and record.get("signal") == "SIGSEGV" \
                and "unreal" in str(dep.get("engine")).lower()
            helps = (never or crashes) and game["package"] not in KEEP_OLD_ADAPTER
        else:
            base = dep.get("base") or dep.get("anchor") or ""
            helps = never and not framebridge_patch.has_patch(os.path.join(base, "lepton-app", "game.apk"))
        if helps:
            found.append({"package": game["package"], "title": dep.get("title", game["package"]), "tag": tag})
    return found


def port_with_patch(log: Log, frameport_version: str) -> List[str]:
    """Ports the stuck games again, one at a time and never while a game runs."""
    from ..manager.installed import InstalledManager

    done = []
    for game in stuck_games(frameport_version):
        if any(g.get("is_running") for g in InstalledManager.list_installed()):
            log("A game is running: the others are ported again later.")
            break
        log(f"Porting {game['title']} again: a newer FrameBridge can help it (it showed no picture, or crashed)...")
        try:
            port_installed_game(game["package"], log)
            done.append(game["package"])
        except GameBusy as e:
            log(str(e))
            continue
        except Exception as e:
            log(f"{game['title']}: {e}")
        _set_flags(game["package"], patch_ported_with=game["tag"])
    return done


def port_and_record(package: str, log: Log) -> Dict[str, Any]:
    """Ports one installed game. A failure is remembered on the game, so automatic porting does not
    repeat a port that takes minutes and fails the same way until FramePort changes or the user asks."""
    try:
        return port_installed_game(package, log)
    except GameBusy:
        raise  # says nothing about the port: it is tried again
    except Exception as e:
        _set_flags(package, port_failed=True, port_error=str(e)[:500], port_pending=False, port_requested=False)
        raise


def clear_failed_ports() -> int:
    """Lets games that failed to port be tried again (after a FramePort update)."""
    from ..manager.installed import InstalledManager

    cleared = 0
    for game in InstalledManager.list_installed():
        dep = InstalledManager.get_game(game["package"]) or {}
        if dep.get("port_failed"):
            _set_flags(game["package"], port_failed=False, port_error="")
            cleared += 1
    return cleared


def auto_setup_enabled() -> bool:
    """Whether FrameLoad fetches and updates the porting tools by itself."""
    return bool(Config.get().get("porting", {}).get("auto_setup", True))


def _state() -> Dict[str, Any]:
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(**changes: Any) -> None:
    data = _state()
    data.update(changes)
    try:
        os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f)
    except OSError:
        pass


def ensure_ready() -> Optional[Dict[str, Any]]:
    """Starts the one-time setup in the background unless porting is ready or already being set up.
    Returns the setup job, or None when there is nothing to do."""
    running = PortingJobs.active()
    if running and running["kind"] == "setup":
        return running
    current = status()
    if current["installed"] and current["tools_ready"]:
        return None
    _save_state(last_attempt=time.time())
    return PortingJobs.start("setup", setup_and_port_pending, queue=True)


def _installed() -> List[Dict[str, Any]]:
    from ..manager.installed import InstalledManager

    return InstalledManager.list_installed()


def background_maintenance() -> Optional[Dict[str, Any]]:
    """Run shortly after FrameLoad starts: sets porting up the first time and keeps FramePort current,
    so nobody has to press a button. Only on a Steam Frame, and only when allowed in the settings."""
    from ..system.steamos import is_steam_frame
    from . import framebridge_patch

    if not auto_setup_enabled() or not is_steam_frame():
        return None
    state = _state()
    now = time.time()
    current = status()
    if not (current["installed"] and current["tools_ready"]):
        if is_recent(state.get("last_attempt"), RETRY_SECONDS, now):
            return None
        return ensure_ready()
    if is_auto() and pending_games() and not PortingJobs.active():  # "blocked" games are not "needs_port"
        # Games already in the library (installed by an older version, or downloaded) are ported too.
        return PortingJobs.start("port", lambda log: {"ported": port_pending(log)}, queue=True)
    version = current["version"]
    note_old_adapters(version)
    if is_auto() and not PortingJobs.active() and quest2_games(version) \
            and not any(g.get("is_running") for g in _installed()):
        return PortingJobs.start("port", lambda log: {"ported": port_as_quest3(log, version)}, queue=True)
    if is_auto() and not PortingJobs.active() and stuck_games(version) \
            and not any(g.get("is_running") for g in _installed()):
        return PortingJobs.start("port", lambda log: {"ported": port_with_patch(log, version)}, queue=True)
    # An older FramePort needs FrameLoad's own adapter for some games, and its successor has a better one: no week's wait.
    wait = UPDATE_CHECK_SECONDS if _version_tuple(version) >= framebridge_patch.OWN_FIX_SINCE else RETRY_SECONDS
    if not current["managed"] or is_recent(state.get("last_update_check"), wait, now):
        return None
    _save_state(last_update_check=now)
    try:
        version, wheel = latest_wheel()
    except Exception:
        return None
    if version.lstrip("vV") == current["version"]:
        return None
    return PortingJobs.start("update", lambda log: update(log, wheel, version), queue=True)


def auto_port(installed: Dict[str, Any], requested: bool = False) -> Dict[str, Any]:
    """Called after an install and before a launch: ports the game when it needs it.

    If porting has not been set up yet, the game is marked as waiting and (unless switched off) the
    setup starts now; the game is ported as soon as it finishes. requested: the player pressed
    Port & Play, which ports the game even with the automatic switches off."""
    if not needs_port(installed):
        return {"needed": False, "started": False}
    package = installed["package"]
    if not is_auto() and not requested:
        return {"needed": True, "started": False, "reason": "disabled"}
    if installed.get("port_failed"):
        return {"needed": True, "started": False, "reason": "failed", "error": installed.get("port_error", "")}
    for job in PortingJobs._jobs.values():  # already being ported: show that job instead of queueing again
        if job["kind"] == "port" and job["package"] == package and job["status"] in ("running", "queued"):
            return {"needed": True, "started": True, "job": PortingJobs.public(job)}
    current = status()
    if not (current["installed"] and current["tools_ready"]):
        _set_pending(package, True, requested=requested)
        if not auto_setup_enabled() and not requested:
            return {"needed": True, "started": False, "reason": "not_set_up"}
        job = ensure_ready()
        return {"needed": True, "started": bool(job), "job": job, "reason": "setting_up"}
    job = PortingJobs.start("port", lambda log: port_and_record(package, log), package=package, queue=True)
    return {"needed": True, "started": True, "job": job}


def port_pending(log: Log, failed: Optional[List[Dict[str, str]]] = None) -> List[str]:
    """Ports every game that is waiting to be ported. Returns the packages that worked; the ones
    that did not are added to failed ({package, title, error}) when a list is given."""
    done = []
    for game in pending_games():
        log(f"Porting {game['title']}...")
        try:
            port_and_record(game["package"], log)
            done.append(game["package"])
        except Exception as e:  # one failing game must not stop the others
            log(f"{game['title']}: {e}")
            if failed is not None:
                failed.append({"package": game["package"], "title": game["title"], "error": str(e)[:500]})
    return done


def setup_and_port_pending(log: Log) -> Dict[str, Any]:
    result = setup(log)
    # With automatic porting off, pending_games() holds only the games a player asked for (Port & Play).
    failed: List[Dict[str, str]] = []
    result["ported"] = port_pending(log, failed)
    result["failed"] = failed
    return result


# What a job is doing, for a progress bar instead of raw console output. Each marker is a piece of a
# log line FrameLoad itself writes or a command it runs; (step index, progress the bar jumps to,
# progress it may creep up to while that step produces output).
JOB_STEPS = {
    "setup": ["Installing FramePort", "Downloading Java, OVRPort and the signing tool", "Finishing"],
    "update": ["Updating FramePort", "Refreshing its tools", "Finishing"],
    "port": ["Reading the game", "Converting it for the Steam Frame", "Signing", "Installing"],
}
JOB_MARKERS = {
    "setup": [("Installing FramePort", 0, 5, 50), (" -m venv ", 0, 8, 50), ("pip install", 0, 12, 50),
              ("Downloading FramePort's tools", 1, 55, 93), ("tools import-keys", 2, 95, 97),
              ("Porting ", 2, 96, 99)],
    "update": [("Updating FramePort", 0, 5, 60), ("tools install", 1, 65, 95)],
    "port": [(" scan ", 0, 6, 18), (" build ", 1, 20, 82), (": OK -> ", 2, 86, 90), (": CHECKS FAILED -> ", 2, 86, 90),
             ("Installing the ported build", 3, 92, 98), ("Done: ", 3, 100, 100)],
}


def track_progress(job: Dict[str, Any], line: str) -> None:
    """Moves a job's step and progress from one line of its log."""
    for marker, step, start, ceiling in JOB_MARKERS.get(job["kind"], []):
        if marker in line and (step, start) >= (job["step"], job["progress"]):
            job.update(step=step, progress=float(start), ceiling=float(ceiling))
            return
    # No marker: the step is still producing output, so the bar keeps moving a little.
    job["progress"] = min(job.get("ceiling", 0.0), job["progress"] + 0.15)


class PortingJobs:
    """Background jobs for setup and porting; one runs at a time (they are heavy on a headset)."""
    _lock = threading.Lock()
    _jobs: Dict[str, Dict[str, Any]] = {}
    _busy = threading.Lock()

    @classmethod
    def start(cls, kind: str, work: Callable[[Log], Any], package: str = "", queue: bool = False) -> Dict[str, Any]:
        """Starts a job. With queue=True it waits its turn behind a running one instead of being refused."""
        with cls._lock:
            busy = any(job["status"] in ("running", "queued") for job in cls._jobs.values())
            if busy and not queue:
                raise PortingError("Another porting job is still running.")
            job = {"id": uuid.uuid4().hex[:12], "kind": kind, "package": package,
                   "status": "queued" if busy else "running",
                   "log": [], "error": "", "result": None, "started": time.time(), "finished": 0.0,
                   "step": 0, "progress": 0.0, "ceiling": 4.0}
            cls._jobs[job["id"]] = job
            ended = [j for j in cls._jobs.values() if j["status"] not in ("running", "queued")]
            for old in sorted(ended, key=lambda j: j["started"])[:-10]:
                cls._jobs.pop(old["id"], None)

        def log(line: str) -> None:
            job["log"].append(line)
            del job["log"][:-2000]
            track_progress(job, line)

        def run() -> None:
            with cls._busy:
                job["status"] = "running"
                job["started"] = time.time()  # time spent waiting in the queue is not time spent working
                try:
                    job["result"] = work(log)
                    job["status"] = "done"
                    job["progress"] = 100.0
                    job["step"] = len(JOB_STEPS.get(kind, [])) - 1
                except Exception as e:  # reported to the user through the job
                    job["error"] = str(e)
                    job["status"] = "error"
                    log(f"Failed: {e}")
                finally:
                    job["finished"] = time.time()

        threading.Thread(target=run, daemon=True, name=f"porting-{kind}").start()
        return cls.public(job)

    @classmethod
    def last_error(cls, kind: str) -> str:
        """The error of the most recent job of this kind, '' if it worked or never ran."""
        jobs = sorted((j for j in cls._jobs.values() if j["kind"] == kind), key=lambda j: j["started"])
        return jobs[-1]["error"] if jobs and jobs[-1]["status"] == "error" else ""

    @classmethod
    def get(cls, job_id: str) -> Optional[Dict[str, Any]]:
        job = cls._jobs.get(job_id)
        return cls.public(job) if job else None

    @classmethod
    def active(cls) -> Optional[Dict[str, Any]]:
        for wanted in ("running", "queued"):
            for job in cls._jobs.values():
                if job["status"] == wanted:
                    return cls.public(job)
        return None

    @classmethod
    def active_id(cls) -> str:
        """The running (or next) job's id without its log: cheap enough for the dashboard's poll."""
        for wanted in ("running", "queued"):
            for job in cls._jobs.values():
                if job["status"] == wanted:
                    return job["id"]
        return ""

    @staticmethod
    def public(job: Dict[str, Any]) -> Dict[str, Any]:
        out = {k: job[k] for k in ("id", "kind", "package", "status", "error", "started", "finished")}
        out["steps"] = JOB_STEPS.get(job["kind"], [])
        out["step"] = job.get("step", 0)
        out["progress"] = int(job.get("progress", 0))
        out["elapsed"] = int((job["finished"] or time.time()) - job["started"])
        out["log"] = job["log"][-400:]
        result = job["result"]
        out["result"] = result if isinstance(result, dict) else None
        return out
