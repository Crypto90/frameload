"""Brings games installed by older FrameLoad versions to the current on-disk layout."""
from __future__ import annotations

import contextlib
import errno
import filecmp
import json
import os
import re
import shutil
from typing import Any, Dict, List, Optional

from ..catalog.extractor import drop_links
from ..config import DATA_DIR
from ..system import fsutil
from .installed import InstalledManager, away

LAYOUT_VERSION = 16  # 16: the version comes from the APK again; OBB files that are missing, cut off or replaced;
#     FrameBridge values that the dashboard did not show (from v1.2, v1.3 or a backup) go
# 15: launch.sh says so when FrameLoad is just updating the game
# 14: APKs judged again against Lepton's Android 11 (API 30)
# 11: launch.sh sets the permissions a release's install.txt asks for (container_setup.txt)
# 10: install.txt data placed in another game of the same version code is moved to its own
# 9: a left-behind release's install.txt is carried out; 8: its OBB folder is moved in
LEPTON_KINDS = ("quest", "flat")
failed: Dict[str, str] = {}  # package -> why its migration failed at this start, for the health check
# Files FrameLoad wrote up to v1.3.1 that nothing on the headset reads.
STALE_FILES = (
    "hand_tracking.json", "framebridge_hands.conf", "lepton-window.json",
    "lepton-app/lepton-window.json", "lepton-data/local.prop",
)
STALE_DATA_FILES = ("local.prop", "hand_tracking.json", "framebridge_hands.conf")


def flatten_obb(app_dir: str, package: str) -> int:
    """Moves lepton-app/obb/<package>/* up into lepton-app/obb/, where Lepton links OBB files from. A second copy of a
    file that is there already goes."""
    nested = os.path.join(app_dir, "obb", package)
    if not os.path.isdir(nested):
        return 0
    moved = 0
    for name in os.listdir(nested):
        target = os.path.join(app_dir, "obb", name)
        source = os.path.join(nested, name)
        if os.path.exists(target):
            if os.path.isfile(source) and os.path.isfile(target) and filecmp.cmp(source, target, shallow=False):
                os.remove(source)
            continue
        shutil.move(source, target)
        moved += 1
    if not os.listdir(nested):
        os.rmdir(nested)
    return moved


def restore_release_obb(app_dir: str, package: str, version_code: str, data_dir: Optional[str] = None) -> int:
    """Moves a game's OBB files in from its extracted mirror release where lepton-app/obb/ lacks them.

    Up to v1.4.0 the install hook looked for Android/obb/ and obb/ only, while mirror releases keep the
    folder as <release>/<package>/ beside the APK: the game was installed without its data, which stayed
    behind in DATA_DIR/<release>/. Only a release of the installed version is used. When this is cut off, the next
    start goes on with it: what is still missing is still in the release."""
    from ..installer.lepton_quest import LeptonInstaller, find_release_obb

    for release in _releases_of(package, version_code, data_dir):
        found = find_release_obb(release, None, package)
        if not found:
            continue
        _, files = LeptonInstaller._obb_files(found, package, os.path.join(app_dir, "obb"))
        missing = [(src, dst) for src, dst in files if not os.path.isdir(src) and _is_missing(src, dst)]
        for src, dst in missing:
            _move_in(src, dst)
        if missing:
            # What is left is the APK the game was installed from: a second copy of lepton-app/game.apk.
            shutil.rmtree(release, ignore_errors=True)
            return len(missing)
    return 0


def _is_missing(src: str, dst: str) -> bool:
    """Whether a game lacks a file of its release, or has only the first part of it: a copy that was cut off. Any other
    file with that name is somebody's own (a mod)."""
    if not os.path.lexists(dst):
        return True
    if not os.path.isfile(dst) or os.path.getsize(dst) >= os.path.getsize(src):
        return False
    with open(src, "rb") as whole, open(dst, "rb") as part:
        while block := part.read(1024 * 1024):
            if whole.read(len(block)) != block:
                return False
    return True


def _move_in(src: str, dst: str) -> None:
    """Moves one file. It has its own name only once it is complete, also on another drive."""
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    try:
        os.replace(src, dst)
    except OSError as e:
        if e.errno != errno.EXDEV:
            raise
        incoming = dst + ".incoming"  # placing.INCOMING: the game's next install removes a left one
        try:
            shutil.copy2(src, incoming)
            os.replace(incoming, dst)
        finally:
            with contextlib.suppress(OSError):
                os.remove(incoming)


def remove_replaced_obb(app_dir: str, package: str, version_code: str) -> int:
    """Up to v1.6.1 every update left the OBB files of the version before beside its own (main.<version>.<package>.obb).
    They go when the installed version has files of its own: with any other number it is not certain which are used."""
    from ..installer.lepton_quest import replaced_obb

    folder = os.path.join(app_dir, "obb")
    names = os.listdir(folder) if version_code and os.path.isdir(folder) else []
    old = replaced_obb(names, [n for n in names if n.split(".")[1:2] == [version_code]], package)
    for name in old:
        os.remove(os.path.join(folder, name))
    return len(old)


def is_old_release(name: str) -> bool:
    """Whether a folder in DATA_DIR is a mirror release that a version up to v1.6.0 unpacked ("Game v12+1.0 -VRP")."""
    return re.search(r" v\d+\+", name) is not None


def release_belongs_to(release: str, package: str) -> bool:
    """Whether an extracted release is this package's: it holds <package>.apk or a <package> folder, or its
    release.manifest names the package. A version code alone says nothing (many games are version 1)."""
    for dirpath, dirnames, filenames in os.walk(release):
        if dirpath[len(release):].count(os.sep) >= 3:
            dirnames[:] = []
        if f"{package}.apk" in filenames or package in dirnames:
            return True
        if "release.manifest" in filenames:
            try:
                with open(os.path.join(dirpath, "release.manifest"), "r", encoding="utf-8", errors="replace") as f:
                    if f";{package};" in f.read():
                        return True
            except OSError:
                pass
    return False


def _releases_of(package: str, version_code: str, data_dir: Optional[str] = None) -> List[str]:
    """Extracted mirror releases of this game and version that an install left in DATA_DIR. Up to v1.6.0 they
    were unpacked into a folder there named after the release; newer ones are in DATA_DIR/releases."""
    data_dir = data_dir or DATA_DIR
    try:
        names = sorted(n for n in os.listdir(data_dir) if version_code and f" v{version_code}+" in n)
    except OSError:
        return []
    paths = [os.path.join(data_dir, n) for n in names]
    # Neither the release itself nor anything in it may be a link: it could lead out of DATA_DIR.
    found = [p for p in paths if os.path.isdir(p) and not os.path.islink(p) and release_belongs_to(p, package)]
    for path in found:
        drop_links(path)
    return found


def move_misplaced_script_data(base: str, package: str, bases: Dict[str, str]) -> List[str]:
    """Layout 9 as first shipped matched releases by version code alone, so a game of the same version
    code (Rick and Morty, version 1) got another game's install.txt data (PortalVR's /sdcard/source).
    The game the script names gets it back."""
    import shlex
    from ..installer import release_script

    path = os.path.join(base, release_script.RECORD_NAME)
    try:
        with open(path, "r", encoding="utf-8") as f:
            record = json.load(f)
    except (OSError, ValueError):
        return []
    if record.get("package"):
        return []  # recorded by a version that matched releases by package
    named = {p for line in record.get("done", []) + record.get("skipped", []) + record.get("permissions", [])
             for p in re.findall(r"[A-Za-z][\w]*(?:\.[\w]+)+", line) if p in bases}
    if package in named or len(named) != 1:
        record["package"] = package
        with open(path, "w", encoding="utf-8") as f:
            json.dump(record, f, indent=2)
        return []
    owner = named.pop()
    owner_base = bases[owner]
    moved = 0
    for line in record.get("done", []):
        args = shlex.split(line)
        if args[:2] != ["adb", "push"] or len(args) < 4:
            continue
        src, dst = args[-2], args[-1]
        here = release_script.device_path(dst, base, package)
        there = release_script.device_path(dst, owner_base, owner)
        if not here or not there:
            continue
        if dst.endswith("/"):
            here, there = os.path.join(here, os.path.basename(src)), os.path.join(there, os.path.basename(src))
        if not os.path.exists(here) or os.path.exists(there):
            continue
        os.makedirs(os.path.dirname(there), exist_ok=True)
        shutil.move(here, there)
        moved += 1
    for line in reversed(record.get("done", [])):  # the folders its mkdir lines made, if now empty
        args = shlex.split(line)
        if args[:3] == ["adb", "shell", "mkdir"]:
            for target in reversed(args[3:]):
                folder = release_script.device_path(target, base, package) if not target.startswith("-") else None
                if folder and os.path.isdir(folder) and not os.listdir(folder):
                    os.rmdir(folder)
    record["package"] = owner
    with open(os.path.join(owner_base, release_script.RECORD_NAME), "w", encoding="utf-8") as f:
        json.dump(record, f, indent=2)
    os.remove(path)
    return [f"moved {moved} item(s) of {owner}'s install.txt to {owner}"]


def run_release_script(base: str, package: str, version_code: str, data_dir: Optional[str] = None) -> List[str]:
    """Carries out the install.txt of a left-behind release once (installs up to v1.4.2 ignored it)."""
    from ..installer import release_script
    from ..installer.lepton_quest import find_release_obb

    if os.path.isfile(os.path.join(base, release_script.RECORD_NAME)):
        return []
    for release in _releases_of(package, version_code, data_dir):
        if not release_script.find_script(release):
            continue
        record = release_script.run(release, package, base)
        if record is None:
            continue
        changes = [f"carried out the release's install.txt ({len(record['done'])} step(s))"]
        if record["failed"]:
            changes.append(f"{len(record['failed'])} install.txt step(s) failed: {'; '.join(record['failed'])}")
        elif not find_release_obb(release, None, package):
            shutil.rmtree(release, ignore_errors=True)  # nothing left in it that the game needs
        return changes
    return []


def container_setup_from_record(base: str, package: str) -> List[str]:
    """Layouts 9 and 10 recorded an install.txt's permission lines without setting them."""
    from ..installer import release_script

    if os.path.isfile(os.path.join(base, release_script.SETUP_NAME)):
        return []
    try:
        with open(os.path.join(base, release_script.RECORD_NAME), "r", encoding="utf-8") as f:
            record = json.load(f)
    except (OSError, ValueError):
        return []
    count = release_script.write_container_setup(base, package, record.get("permissions", []))
    return [f"sets {count} permission(s) of its install.txt at each start"] if count else []


def needs_migration(package: str) -> bool:
    """Games installed by FramePort share the folder; their files are FramePort's to manage."""
    dep = InstalledManager.get_game(package) or {}
    return (dep.get("kind", "quest") in LEPTON_KINDS and dep.get("installed_by") == "frameload"
            and dep.get("layout_version", 1) < LAYOUT_VERSION and not away(dep))


def migrate_game(game: Dict[str, Any], bases: Optional[Dict[str, str]] = None) -> List[str]:
    """Migrates one install. Returns what was changed. bases: every installed game's folder. Raises when a step fails
    (a full drive): the game counts as migrated only after the last one, so the next start tries it again."""
    from ..installer.apk_analysis import inspect_apk
    from .tuning import TuningManager

    package = game["package"]
    base = game.get("base") or game.get("anchor")
    changes: List[str] = []

    # Judge the APK again: newer versions recognise more apps that cannot run, and v1.2.x to v1.3.1 could not read a
    # manifest and took the version from the file's name.
    apk = os.path.join(base, "lepton-app", "game.apk")
    version_code, judged = str(game.get("version_code") or ""), {}
    with contextlib.suppress(Exception):
        analysis = inspect_apk(apk)
        judged.update(compat=analysis.compat, framebridge=analysis.framebridge,
                      hand_tracking=analysis.hand_tracking, xr_runtime=analysis.xr_runtime)
        if analysis.manifest_parsed:
            version_code = str(analysis.version_code or "")
            judged.update(version_code=version_code, version_name=analysis.version_name, engine=analysis.engine,
                          apk_size=os.path.getsize(apk))

    changes += move_misplaced_script_data(base, package, bases or {package: base})

    moved = flatten_obb(os.path.join(base, "lepton-app"), package)
    if moved:
        changes.append(f"moved {moved} OBB file(s) to where Lepton reads them")
    changes += run_release_script(base, package, version_code)
    changes += container_setup_from_record(base, package)
    restored = restore_release_obb(os.path.join(base, "lepton-app"), package, version_code)
    if restored:
        changes.append(f"installed {restored} OBB item(s) the download had left behind")
    replaced = remove_replaced_obb(os.path.join(base, "lepton-app"), package, version_code)
    if replaced:
        changes.append(f"removed {replaced} OBB file(s) of older versions")

    files_dir = os.path.join(base, "lepton-data/external/Android/data", package, "files")
    stale = [os.path.join(base, rel) for rel in STALE_FILES] + [os.path.join(files_dir, n) for n in STALE_DATA_FILES]
    removed = 0
    for path in stale:
        if os.path.isfile(path):
            os.remove(path)
            removed += 1
    if removed:
        changes.append(f"removed {removed} unused file(s)")

    dep = InstalledManager.get_game(package)
    if dep:
        if judged and judged["compat"].get("level") != (dep.get("compat") or {}).get("level"):
            changes.append(f"compatibility is now: {judged['compat'].get('label', '')}")
        if judged.get("version_code", dep.get("version_code")) != dep.get("version_code"):
            changes.append(f"its version is {judged['version_name']} (code {version_code})")
        # The app's own icon, which the dashboard draws Steam artwork from.
        art_dir = os.path.join(dep["anchor"], "artwork")
        if os.path.isdir(art_dir) and not any(os.path.isfile(os.path.join(art_dir, "apk_icon" + e)) for e in (".png", ".webp", ".jpg")):
            from ..installer.artwork import extract_apk_icon
            if extract_apk_icon(apk, art_dir):
                changes.append("found the app's icon for its Steam artwork")
        TuningManager.update_dep(package, lambda now: now.update(judged))  # settings saved meanwhile stay
        if TuningManager.apply_tuning_to_game(package):
            changes.append("rewrote the launcher")
        TuningManager.update_dep(package, lambda now: now.update(layout_version=LAYOUT_VERSION))
    return changes


def migrate_installs() -> Dict[str, List[str]]:
    """Migrates every FrameLoad-installed Lepton app that is not running. Safe to call on every start."""
    report: Dict[str, List[str]] = {}
    try:
        games = InstalledManager.list_installed()
    except Exception as e:
        print(f"[FrameLoad] Migration skipped: {e}")
        return report
    from ..installer import placing
    failed.clear()
    running = {g["package"] for g in games if g.get("is_running")}
    bases = {g["package"]: g.get("base") or g.get("anchor") for g in games
             if g.get("kind") in LEPTON_KINDS and g["package"] not in running}
    for game in games:
        package = game["package"]
        if game.get("is_running") or not needs_migration(package):
            continue
        try:
            # Held still: it cannot be started, and nothing else changes it.
            with placing.target(package, game.get("title", package), os.path.dirname(game["anchor"])):
                report[package] = migrate_game(game, bases)
        except fsutil.GameBusy:
            continue  # it was started just now, or is being moved: at the next start
        except Exception as e:
            failed[package] = str(e)
            report[package] = [f"failed: {e}"]
            print(f"[FrameLoad] Could not migrate {package}: {e}")
    return report
