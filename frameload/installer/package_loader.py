"""Universal package and archive loader supporting APK, XAPK, APKS, ZIP bundles, and loose directories."""
from __future__ import annotations

import contextlib
import glob
import json
import os
import re
import shutil
import tempfile
import zipfile
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterator, List, Optional, Set, Tuple

from ..config import CACHE_DIR
from ..system import fsutil
from . import placing, porting, programs
from .apk_analysis import ARM64, MANIFEST, MAX_MANIFEST_BYTES, ApkAnalysis, inspect_apk, read_member
from .axml import read_manifest
from .lepton_quest import LeptonInstaller, find_release_obb, is_own_obb
from .linux_native import LinuxNativeInstaller
from .windows_proton import WindowsProtonInstaller

# What an install from a file records as its origin: such an app gets no updates from an app source.
FILE_ORIGIN = {"source": "file"}
LEFT_OUT_LISTED = 40  # files of a folder an install would not copy, largest first
INSTRUCTION_FILES = ("install.txt", "release.manifest", "readme.txt", "notes.txt")
INSTRUCTIONS_MAX = 16 * 1024
ANY_OBB = re.compile(r"(?:main|patch)\.\d+\.(.+)\.obb", re.I)
SPLIT_NAME = re.compile(r"(^|/)(config\.|split_)[^/]*\.apk$|(^|/)splits/(?!base-master)[^/]*\.apk$", re.I)
WHOLE_NAMES = ("universal.apk", "base.apk", "game.apk", "base-master.apk")  # the APK to install, the surest first


@dataclass
class ApkPart:
    """One APK of a folder or bundle: a whole app, or a part of one (a split APK)."""
    path: str
    size: int
    package: str = ""
    split: str = ""           # the part's name, "" for a whole app or the base of one that has parts
    needs_parts: bool = False  # Android refuses this base without its parts
    abis: Set[str] = field(default_factory=set)
    has_content: bool = False  # code, libraries or files: more than translations or pictures of another size

    @staticmethod
    def read(path: str, size: int, apk_file: Any) -> "ApkPart":
        part = ApkPart(path, size)
        try:
            with zipfile.ZipFile(apk_file) as apk:
                names = apk.namelist()
                info = read_manifest(read_member(apk, MANIFEST, MAX_MANIFEST_BYTES))
            part.package, part.split, part.needs_parts = info.package, info.split, info.split_required
            part.abis = {name.split("/")[1] for name in names if name.startswith("lib/") and name.count("/") == 2}
            part.has_content = bool(part.abis) or any(re.match(r"assets/|classes\d*\.dex$", name) for name in names)
        except (OSError, KeyError, ValueError, zipfile.BadZipFile):  # not readable: its name is what there is
            part.has_content = True
        if not part.split and not part.package and SPLIT_NAME.search(path):
            part.split = os.path.splitext(os.path.basename(path))[0]
        return part


def choose_apk(parts: List[ApkPart], package: str = "") -> Tuple[ApkPart, List[ApkPart]]:
    """(the APK to install, the parts it does not run without) of a folder or bundle. package: the app a bundle says it
    holds. Used for the preview and for the install, so both name the same one."""
    whole = [part for part in parts if not part.split]
    if not whole:
        raise ValueError("These are only parts of an app (split APKs), without its main part, base.apk. Choose the file or "
                         "folder that has all of them.")

    def order(part: ApkPart) -> Tuple[bool, int, int, str]:
        name = os.path.basename(part.path).lower()
        rank = WHOLE_NAMES.index(name) if name in WHOLE_NAMES else len(WHOLE_NAMES)
        if "standalones/" in part.path.lower():  # one whole APK for each kind of headset
            rank = 0 if "arm64" in name else len(WHOLE_NAMES) + 1
        elif package and package in name:
            rank = min(rank, 1)
        return bool(package and part.package and part.package != package), rank, -part.size, part.path

    base = min(whole, key=order)
    if os.path.basename(base.path).lower() == "universal.apk" or "standalones/" in base.path.lower():
        return base, []
    parts = [part for part in parts if part.split and part.package in ("", base.package)]
    abis = set().union(base.abis, *(part.abis for part in parts))
    # Not missed: translations and pictures of another size, and libraries for other processors than the headset's.
    # (With none for the headset's at all, install_source refuses the app and says so.)
    if base.needs_parts and parts or any(part.has_content and (not part.abis or ARM64 in part.abis or ARM64 not in abis)
                                         for part in parts):
        return base, parts
    return base, []


@contextlib.contextmanager
def staging_folder() -> Iterator[str]:
    """Where a bundle is unpacked to while it is installed. Clean Cache leaves it alone until then."""
    folder = tempfile.mkdtemp(prefix="frameload_pkg_", dir=CACHE_DIR if os.path.isdir(CACHE_DIR) else None)
    try:
        with fsutil.folder_in_use(folder):
            yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def clean_stale_staging() -> int:
    """Removes what an install that was cut off (a restart, an empty battery) had unpacked."""
    removed = 0
    for folder in glob.glob(os.path.join(glob.escape(CACHE_DIR), "frameload_*")):
        if re.match(r"frameload_(pkg|win|lin)_", os.path.basename(folder)) and not fsutil.is_in_use(folder):
            shutil.rmtree(folder, ignore_errors=True)
            removed += 1
    return removed


class PackageLoader:
    @staticmethod
    def inspect_source(source_path: str, program: str = "", whole_folder: Optional[bool] = None,
                       replaces: Optional[str] = None) -> Dict[str, Any]:
        """Inspects any input source: Android APK/XAPK/APKS, Windows EXE/Directory, Linux AppImage/ELF, or ZIP. The rest
        is what the player chose for a Windows or Linux program: see inspect_windows_source."""
        if not os.path.exists(source_path):
            raise FileNotFoundError(f"Source not found: {source_path}")

        if os.path.isdir(source_path):
            return PackageLoader._inspect_directory(source_path, program=program, replaces=replaces)

        ext = os.path.splitext(source_path)[1].lower()
        if ext in (".xapk", ".apks", ".zip"):
            return PackageLoader._inspect_archive(source_path, ext, program, replaces)
        elif ext == ".apk":
            return PackageLoader._inspect_single_apk(source_path)
        elif ext == ".exe":
            return WindowsProtonInstaller.inspect_windows_source(source_path, whole_folder=whole_folder, replaces=replaces)
        elif ext in (".appimage", ".sh"):
            return LinuxNativeInstaller.inspect_linux_source(source_path, replaces=replaces)
        else:
            # Check for ELF binary
            try:
                with open(source_path, "rb") as f:
                    magic = f.read(4)
                    if magic == b"\x7fELF":
                        return LinuxNativeInstaller.inspect_linux_source(source_path, replaces=replaces)
            except OSError:
                pass
            raise ValueError(f"Unsupported file format: {ext} (supported: .apk, .xapk, .apks, .zip, .exe, .AppImage, .sh, or folder)")

    @staticmethod
    def _analysis_fields(analysis: ApkAnalysis) -> Dict[str, Any]:
        """What the sideload preview shows about an APK before it is installed."""
        return {
            "is_vr": analysis.is_vr,
            "engine": analysis.engine,
            "version_name": analysis.version_name,
            "xr_runtime": analysis.xr_runtime,
            "framebridge": analysis.framebridge,
            "hand_tracking": analysis.hand_tracking,
            "compat": analysis.compat,
        }

    @staticmethod
    def _parts_compat(base: ApkPart, parts: List[ApkPart]) -> Dict[str, Any]:
        """What the preview says about an app that comes in parts, in the form of ApkAnalysis.compat. Only "needs_port"
        can be installed, and never as it is."""
        abis = set().union(base.abis, *(part.abis for part in parts))
        count = len(parts) + 1
        if abis and ARM64 not in abis:
            level, label = "blocked", "Cannot run on Steam Frame"
            text = f"Only built for {', '.join(sorted(abis))}. Lepton runs 64-bit ARM (arm64-v8a) apps only."
        elif (tools := porting.status())["installed"] and tools["tools_ready"]:
            level, label = "needs_port", "Is put together when you install it"
            text = (f"This app comes in {count} parts (split APKs), and the Steam Frame runs an app only as one APK. FrameLoad "
                    "makes one of them with its porting tools when you install it. That takes a few minutes.")
        else:
            level, label = "blocked", "Needs the porting tools first"
            text = (f"This app comes in {count} parts (split APKs), and the Steam Frame runs an app only as one APK. FrameLoad "
                    "can make one of them with its porting tools, which are not set up yet: press Set Up Now under "
                    "System > Quest Game Porting, then install this again. Or get the app as one APK.")
        return {"level": level, "label": label, "issues": [{"severity": "error", "code": "parts", "message": text}]}

    @staticmethod
    def _find_obb(dir_path: str, apk_path: str, pkg: str, obbs: List[str]) -> Optional[str]:
        """The OBB data of an app in a folder (what LeptonInstaller takes as obb_path). Never another app's."""
        def is_foreign(name: str) -> bool:
            named = ANY_OBB.fullmatch(name)
            return bool(named) and named.group(1).lower() != pkg.lower()

        found = find_release_obb(dir_path, apk_path, pkg)
        if found and os.path.isdir(found) and os.path.basename(found) != pkg:  # obb/, which can hold several apps' files
            names = sorted(os.listdir(found))
            if any(is_foreign(name) for name in names):
                found = next((os.path.join(found, name) for name in names if is_own_obb(name, pkg)), None)
        if found:
            return found
        # One with a name of its own (org.loose.game.obb): named after the app, or the only one there is.
        own = [path for path in obbs if not is_foreign(os.path.basename(path))]
        return next((path for path in own if pkg in os.path.basename(path)), own[0] if len(obbs) == 1 and own else None)

    @staticmethod
    def _inspect_program(path: str, program: str, replaces: Optional[str]) -> Dict[str, Any]:
        """A folder or ZIP without an Android app: a Windows program, else a Linux one."""
        with contextlib.suppress(FileNotFoundError):
            return WindowsProtonInstaller.inspect_windows_source(path, program, replaces=replaces)
        with contextlib.suppress(FileNotFoundError):
            return LinuxNativeInstaller.inspect_linux_source(path, program, replaces)
        raise FileNotFoundError(f"No installable APK, EXE, or Linux executables found in {path}")

    @staticmethod
    def _inspect_directory(dir_path: str, package: str = "", program: str = "", replaces: Optional[str] = None) -> Dict[str, Any]:
        """Scans a loose directory (e.g. from USB drive or MicroSD card) for Android, Windows, or Linux apps. package: the
        app that a bundle, whose unpacked files these are, says it holds."""
        apks = []
        obbs = []

        for root, dirs, files in os.walk(dir_path):
            for f in files:
                lower = f.lower()
                full = os.path.join(root, f)
                if lower.endswith(".apk"):
                    apks.append(full)
                elif lower.endswith(".obb"):
                    obbs.append(full)

        if not apks:
            return PackageLoader._inspect_program(dir_path, program, replaces)

        primary_apk, parts = apks[0], []
        if len(apks) > 1:
            found = [ApkPart.read(os.path.relpath(apk, dir_path), os.path.getsize(apk), apk) for apk in apks]
            base, parts = choose_apk(found, package)
            primary_apk = os.path.join(dir_path, base.path)

        analysis = inspect_apk(primary_apk)
        if parts:
            analysis.compat = PackageLoader._parts_compat(base, parts)
        pkg = analysis.package_name
        used = [os.path.join(dir_path, part.path) for part in parts]
        matched_obb = PackageLoader._find_obb(dir_path, primary_apk, pkg, obbs)

        folder_name = os.path.basename(dir_path.rstrip("/"))
        title = folder_name.replace("_", " ").replace("-", " ")
        if "." in title and title.startswith("com."):
            title = title.split(".")[-1].capitalize()

        return {
            "source_type": "directory",
            "path": dir_path,
            "package_name": pkg,
            "title": analysis.label or title,
            **PackageLoader._analysis_fields(analysis),
            "primary_apk": primary_apk,
            "all_apks": apks,
            "parts": [primary_apk, *used] if parts else [],
            "version_code": analysis.version_code,
            "matched_obb": matched_obb,
            "has_obb": matched_obb is not None,
            "obb_count": len(obbs),
            "size_bytes": sum(os.path.getsize(a) for a in apks) + (sum(os.path.getsize(o) for o in obbs) if obbs else 0),
            **PackageLoader._left_out(dir_path, [primary_apk, *used], matched_obb, pkg),
        }

    @staticmethod
    def _left_out(dir_path: str, apks: List[str], matched_obb: Optional[str], pkg: str) -> Dict[str, Any]:
        """The files of a folder an install would not copy (neither the APK nor the OBB data): a release
        whose data lies somewhere the installer does not look shows up here instead of going missing."""
        installed_dir = matched_obb if matched_obb and os.path.isdir(matched_obb) else None
        loose_obb_dir = os.path.dirname(matched_obb) if matched_obb and os.path.isfile(matched_obb) else None
        left: List[Dict[str, Any]] = []
        for root, dirs, files in os.walk(dir_path):
            if installed_dir and os.path.abspath(root).startswith(os.path.abspath(installed_dir)):
                dirs[:] = []
                continue
            for name in files:
                full = os.path.join(root, name)
                if full in apks or full == matched_obb or (loose_obb_dir and root == loose_obb_dir and is_own_obb(name, pkg)):
                    continue
                try:
                    left.append({"path": os.path.relpath(full, dir_path), "bytes": os.path.getsize(full)})
                except OSError:
                    continue
        left.sort(key=lambda f: -f["bytes"])
        # A release's own instructions (Rookie's install.txt, release.manifest), small text read as is.
        instructions = {}
        for f in left:
            if os.path.basename(f["path"]).lower() in INSTRUCTION_FILES and f["bytes"] <= INSTRUCTIONS_MAX:
                try:
                    with open(os.path.join(dir_path, f["path"]), "r", encoding="utf-8", errors="replace") as fh:
                        instructions[f["path"]] = fh.read()
                except OSError:
                    continue
        return {"left_out": left[:LEFT_OUT_LISTED], "left_out_count": len(left),
                "left_out_bytes": sum(f["bytes"] for f in left), "instructions": instructions}

    @staticmethod
    def _inspect_archive(archive_path: str, ext: str, program: str = "", replaces: Optional[str] = None) -> Dict[str, Any]:
        """Inspects an XAPK, APKS, or ZIP archive without full extraction."""
        with programs.open_zip(archive_path) as zf:
            namelist = zf.namelist()
            manifest_info = {}
            if "manifest.json" in namelist:
                try:
                    raw = read_member(zf, "manifest.json", MAX_MANIFEST_BYTES)
                    manifest_info = dict(json.loads(raw.decode("utf-8", errors="replace")))
                except Exception:
                    pass

            pkg_name = manifest_info.get("package_name") or manifest_info.get("package")
            title = manifest_info.get("name") or manifest_info.get("title")

            apks = [info for info in zf.infolist() if info.filename.lower().endswith(".apk")]
            obb_entries = [n for n in namelist if n.lower().endswith(".obb")]

            if not apks:
                if ext == ".zip":
                    return PackageLoader._inspect_program(archive_path, program, replaces)
                raise ValueError(f"{os.path.basename(archive_path)} holds no Android app (APK).")

            primary_entry, parts, compat = apks[0].filename, [], {}
            bundle_package = str(pkg_name or "")
            if len(apks) > 1:
                found = []
                for info in apks:
                    with zf.open(info) as apk:
                        found.append(ApkPart.read(info.filename, info.file_size, apk))
                base, parts = choose_apk(found, bundle_package)
                primary_entry, pkg_name = base.path, base.package or pkg_name
                if parts:
                    compat = PackageLoader._parts_compat(base, parts)

            engine = "Unknown"
            if not pkg_name:
                base_name = os.path.basename(archive_path)
                pkg_match = re.search(r"([a-zA-Z0-9_]+(?:\.[a-zA-Z0-9_]+){2,})", base_name)
                if pkg_match:
                    pkg_name = pkg_match.group(1)
                else:
                    pkg_name = os.path.splitext(base_name)[0]

            if not title:
                title = os.path.splitext(os.path.basename(archive_path))[0].replace("_", " ").replace("-", " ")

            return {
                "source_type": "archive",
                "format": ext.lstrip("."),
                "path": archive_path,
                "package_name": pkg_name,
                "bundle_package": bundle_package,
                "title": title,
                "is_vr": None,  # known once the base APK has been extracted and read
                "engine": engine,
                "primary_entry": primary_entry,
                "apk_entries": [info.filename for info in apks],
                "parts": [primary_entry, *(part.path for part in parts)] if parts else [],
                "obb_entries": obb_entries,
                "has_obb": len(obb_entries) > 0,
                "size_bytes": os.path.getsize(archive_path),
                "compat": compat,
            }

    @staticmethod
    def _inspect_single_apk(apk_path: str) -> Dict[str, Any]:
        """Inspects a single APK and checks for adjacent OBB files or folders."""
        analysis = inspect_apk(apk_path)
        pkg = analysis.package_name

        # Look for adjacent OBB
        dir_name = os.path.dirname(os.path.abspath(apk_path))
        base_no_ext = os.path.splitext(apk_path)[0]

        matched_obb: Optional[str] = None
        # Check <path>/<pkg>/
        candidate_dir = os.path.join(dir_name, pkg)
        if os.path.isdir(candidate_dir):
            matched_obb = candidate_dir
        # Check <path>/Android/obb/<pkg>/
        elif os.path.isdir(os.path.join(dir_name, "Android", "obb", pkg)):
            matched_obb = os.path.join(dir_name, "Android", "obb", pkg)
        # Check <base_no_ext>.obb
        elif os.path.isfile(f"{base_no_ext}.obb"):
            matched_obb = f"{base_no_ext}.obb"
        # Loose main./patch.<version>.<pkg>.obb beside the APK (the installer takes all of them)
        else:
            loose = sorted(n for n in os.listdir(dir_name) if is_own_obb(n, pkg))
            if loose:
                matched_obb = os.path.join(dir_name, loose[0])

        title = os.path.basename(apk_path).replace(".apk", "").replace("_", " ")

        return {
            "source_type": "apk",
            "path": apk_path,
            "package_name": pkg,
            "title": analysis.label or title,
            **PackageLoader._analysis_fields(analysis),
            "primary_apk": apk_path,
            "matched_obb": matched_obb,
            "has_obb": matched_obb is not None,
            "size_bytes": os.path.getsize(apk_path),
        }

    @staticmethod
    @contextlib.contextmanager
    def _unpacked(info: Dict[str, Any]) -> Iterator[str]:
        """The content of an inspected archive in a folder of its own, gone when the block ends. "" for anything else."""
        if not info["source_type"].startswith("archive"):
            yield ""
            return
        with staging_folder() as folder:
            programs.unpack(info["path"], folder)
            yield folder

    @staticmethod
    def install_source(
        source_path: str,
        title: str = "",
        obb_path: Optional[str] = None,
        device_id: Optional[str] = None,
        force_flat: Optional[bool] = None,
        custom_settings: Optional[Dict[str, Any]] = None,
        target_anchor: Optional[str] = None,
        program: str = "",
        whole_folder: Optional[bool] = None,
        replaces: Optional[str] = None,
        log: Callable[[str], None] = print,
    ) -> Dict[str, Any]:
        """Installs any supported source (APK, XAPK, APKS, ZIP, Windows EXE, or Linux AppImage) to SSD or MicroSD.

        program, whole_folder, replaces: what the player chose for a Windows or Linux program (inspect_windows_source);
        programs.SameName is raised while the last is needed and missing. An app in parts (split APKs) is put together
        first, which takes minutes and is reported to log: see install_parts_in_background."""
        info = PackageLoader.inspect_source(source_path, program, whole_folder, replaces)
        if info.get("same_name"):
            raise programs.SameName(info["same_name"])

        with PackageLoader._unpacked(info) as folder:
            # 1. Windows and Linux programs
            if info.get("runtime") in ("proton", "linux_native"):
                options: Dict[str, Any] = {
                    "source_path": folder or source_path, "title": title,
                    "force_vr": not force_flat if force_flat is not None else None,
                    "device_id": device_id, "target_anchor": target_anchor,
                    "replaces": replaces, "unpacked_from": source_path if folder else "",
                }
                if folder or os.path.isdir(source_path):
                    options["program"] = program
                if info["runtime"] == "proton":
                    res = WindowsProtonInstaller.install_windows_app(whole_folder=whole_folder, **options)
                else:
                    res = LinuxNativeInstaller.install_linux_app(**options)

            # 2. Android apps: an APK, a folder, or an archive (.xapk, .apks, .zip)
            else:
                final_title = title or info["title"]
                if folder:
                    info = PackageLoader._inspect_directory(folder, info["bundle_package"])
                app: Dict[str, Any] = {
                    "package_name": info["package_name"], "title": final_title,
                    "obb_path": obb_path or info.get("matched_obb"), "custom_settings": custom_settings,
                    "force_flat": force_flat, "device_id": device_id, "target_anchor": target_anchor,
                    "origin": FILE_ORIGIN,
                }
                if info.get("parts"):
                    PackageLoader._refuse_parts(info)
                    with porting.merged(info["parts"], info["package_name"], info["version_code"], log) as (apk, unported):
                        log("Installing the ported build...")
                        res = LeptonInstaller.install_quest_game(apk_path=apk, **app)
                        if unported and res["framebridge"]:
                            try:
                                porting.keep_original(unported, res["base"])
                            except OSError as e:  # the app is installed: a full drive must not make it look failed
                                log(f"The untouched APK could not be kept for a later port: {e}")
                        log(f"Done: {res['compat'].get('label', '')}")
                else:
                    res = LeptonInstaller.install_quest_game(apk_path=info["primary_apk"], **app)
            if folder:
                res["extracted_from"] = source_path
            return res

    @staticmethod
    def _refuse_parts(info: Dict[str, Any]) -> None:
        """Raises ValueError when an app in parts cannot be put together here: half an app would never start."""
        if info["compat"]["level"] == "blocked":
            raise ValueError(f"{info['compat']['issues'][0]['message']} Nothing was installed.")

    @staticmethod
    def install_parts_in_background(source_path: str, done: Callable[[], None], **options: Any) -> Optional[Dict[str, Any]]:
        """For an app that comes in parts (split APKs): starts install_source (options) as a porting job, because it takes
        minutes, and answers with that job in "porting". done is called when the app is installed. None for everything
        else, which install_source does at once."""
        if not os.path.isdir(source_path) and not source_path.lower().endswith((".xapk", ".apks", ".zip")):
            return None
        try:
            info = PackageLoader.inspect_source(source_path, replaces=options.get("replaces"))
        except (OSError, ValueError):
            return None  # install_source says what is wrong with it
        if not info.get("parts"):
            return None
        PackageLoader._refuse_parts(info)
        package, title = info["package_name"], options.get("title") or info["title"]
        if not options.get("target_anchor"):  # known now, not after minutes of work
            placing.choose_library(package, title, options.get("device_id"))
        if placing.is_running(package):
            raise placing.GameRunning(title, package)

        def work(log: Callable[[str], None]) -> Dict[str, Any]:
            res = PackageLoader.install_source(source_path, log=log, **options)
            done()
            return res

        job = porting.PortingJobs.start("port", work, package=package, queue=True)
        return {"success": True, "package": package, "title": title, "compat": info["compat"],
                "porting": {"needed": True, "started": True, "reason": "merging", "job": job}}
