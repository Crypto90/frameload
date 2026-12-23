"""Windows executable (PCVR & Flat) and Proton compatibility runner installer for Steam Frame."""
from __future__ import annotations

import os
import re
import shlex
import time
from typing import Any, Dict, List, Optional, Tuple

from ..system.fsutil import write_json
from ..system.shortcuts import register_game_in_steam, shortcut_appid
from . import placing, programs
from .artwork import ArtworkManager, steam_icon

WINDOWS_LAUNCH_TEMPLATE = r"""#!/usr/bin/env bash
# FrameLoad Windows Proton Launcher for {title}
set -euo pipefail

app_dir={anchor_q}
program="$app_dir/app/"{rel_q}
""" + programs.LAUNCH_SETUP + r"""
export SteamAppId={appid}
# Proton sets up its VR bridge only when SteamGameId is present.
export SteamGameId="${{SteamGameId:-{appid}}}"
export STEAM_COMPAT_CLIENT_INSTALL_PATH="$HOME/.local/share/Steam"
export STEAM_COMPAT_DATA_PATH="$app_dir/pfx"
export WINEPREFIX="$app_dir/pfx/pfx"
mkdir -p "$app_dir/pfx"

# PCVR OpenXR / SteamVR configuration
if [[ "{is_vr}" == "True" ]]; then
    # The Frame's SteamVR is the system's active OpenXR runtime; only point at a file that exists.
    if [[ -z "${{XR_RUNTIME_JSON:-}}" ]]; then
        for runtime in /opt/steamvr/steamxr_linuxarm64.json /usr/share/openxr/1/openxr_steamvr.json; do
            if [[ -f "$runtime" ]]; then export XR_RUNTIME_JSON="$runtime"; break; fi
        done
    fi
    export PRESSURE_VESSEL_FILESYSTEMS_RO="/usr/share/openxr:/opt/steamvr"
    export WINE_VR_DISABLE_SURFACE=0
fi

# Detect best available Proton runner
PROTON_BIN=""
for cand in \
    "$HOME/.steam/steam/compatibilitytools.d"/GE-Proton*/proton \
    "$HOME/.steam/steam/steamapps/common/Proton - Experimental/proton" \
    "$HOME/.steam/steam/steamapps/common/Proton"*/proton \
    "$HOME/.local/share/Steam/compatibilitytools.d"/GE-Proton*/proton \
    "$HOME/.local/share/Steam/steamapps/common/Proton - Experimental/proton" \
    "$HOME/.local/share/Steam/steamapps/common/Proton 9.0/proton" \
    "$HOME/.local/share/Steam/steamapps/common/Proton 8.0/proton" \
    /run/media/*/*/steamapps/common/Proton*/proton \
    "/usr/share/steam/compatibilitytools.d"/GE-Proton*/proton \
    "/usr/bin/proton"; do
    if [[ -x "$cand" ]]; then
        PROTON_BIN="$cand"
        break
    fi
done

cd "$(dirname "$program")"
if [[ -n "$PROTON_BIN" ]]; then
    start=("$PROTON_BIN" run "$program" "$@")
elif which wine >/dev/null 2>&1; then
    start=(wine "$program" "$@")
else
    fail "Neither Proton nor Wine was found. Install Proton Experimental from your Steam library (Tools), then try again."
fi
""" + programs.LAUNCH_RUN + r"""rc=0
run "${{start[@]}}" || rc=$?
# A launcher that starts the game and closes leaves it running: this ends when nothing of it runs any more.
while env -u STEAM_COMPAT_DATA_PATH grep -qszxF "STEAM_COMPAT_DATA_PATH=$STEAM_COMPAT_DATA_PATH" /proc/[0-9]*/environ; do
    sleep 2
done
exit "$rc"
"""

VR_LIBRARIES = ("openxr_loader.dll", "openvr_api.dll", "vrclient.dll", "libopenxr_loader.dll")
# Tools that come with a program, by the name of the file or of a folder it is in.
TOOLS = re.compile(r"unins|crash|reporter|update|setup|redist|dotnet|dxweb|oalinst|physx", re.I)
TOOL_FOLDERS = re.compile(r"_?common_?redist|_?redist(ributables?)?|directx|dotnet(fx)?|vc_?redist|__installer|"
                          r"prereq(uisite)?s?", re.I)


class WindowsProtonInstaller:
    @staticmethod
    def programs_of(items: List[programs.Item]) -> List[programs.Item]:
        """The .exe files of a folder or ZIP, the one that most likely is the program first."""
        folders, files = set(), {item.path.lower() for item in items}
        for path in files:
            while "/" in path:
                path = path.rsplit("/", 1)[0]
                folders.add(path)

        def order(item: programs.Item) -> Tuple[bool, bool, int, int, str]:
            *parents, name = item.path.split("/")
            stem = os.path.splitext(item.path.lower())[0]
            item.is_tool = bool(TOOLS.search(name)) or any(TOOL_FOLDERS.fullmatch(folder) for folder in parents)
            # Unity's data folder and Godot's data file are named after the program; Unreal names its own like this.
            sure = f"{stem}_data" in folders or f"{stem}.pck" in files or stem.endswith("-win64-shipping")
            return item.is_tool, not sure, len(parents), -item.size, item.path

        return sorted((item for item in items if item.path.lower().endswith(".exe") and not item.is_hidden), key=order)

    @staticmethod
    def inspect_windows_source(source_path: str, program: str = "", whole_folder: Optional[bool] = None,
                               replaces: Optional[str] = None, unpacked_from: str = "") -> Dict[str, Any]:
        """Inspects a Windows .exe, a folder or a ZIP: VR or not, which .exe is started and which app it is.

        program: the .exe the player chose in it. whole_folder: whether an .exe that has more files around it
        (program_folder) is installed with them; None means yes. replaces: see programs.settle. unpacked_from: the
        ZIP that source_path is the content of."""
        if not os.path.exists(source_path):
            raise FileNotFoundError(f"Source not found: {source_path}")

        source = unpacked_from or source_path
        alone = os.path.isfile(source_path) and source_path.lower().endswith(".exe")
        around = programs.program_folder(source_path) if alone else ""
        folder = around if whole_folder is not False else ""
        name = os.path.basename(source.rstrip("/"))
        is_vr = False
        engine = "Generic"

        if alone:
            title = name.replace(".exe", "").replace("_", " ")
            if folder:
                name = os.path.relpath(os.path.realpath(source_path), folder)
            total_size, program = os.path.getsize(source_path), name
            found = [programs.Item(name, total_size, 0, bytes)]
            # Inspect binary for VR DLL imports
            try:
                with open(source_path, "rb") as f:
                    chunk = f.read(1024 * 1024 * 4).lower()  # First 4MB
                    is_vr = b"openxr" in chunk or b"openvr" in chunk or b"vrclient" in chunk
            except OSError:
                pass
        else:
            title = (name if os.path.isdir(source) else os.path.splitext(name)[0]).replace("_", " ").replace("-", " ")

        extra: Dict[str, Any] = {}
        if around or not alone:
            with programs.contents(around or source_path) as items:
                size = sum(item.size for item in items)
                if around:
                    extra = {"program_folder": around, "program_folder_bytes": size, "whole_folder": bool(folder)}
                else:
                    found = WindowsProtonInstaller.programs_of(items)
                if folder or not alone:
                    total_size = size
                    for item in items:
                        lower = os.path.basename(item.path).lower()
                        if lower in VR_LIBRARIES:
                            is_vr = True
                        elif "unity" in lower:
                            engine = "Unity"
                        elif "unreal" in lower or lower.endswith(".uproject"):
                            engine = "Unreal"
            if not found:
                raise FileNotFoundError(f"No .exe executables found in {source}")

        choice = programs.settle("win", title, source, found, program, replaces, alone=alone and not folder)
        is_zip = not alone and os.path.isfile(source_path)
        return {
            "source_type": "archive_windows" if is_zip else "windows_proton",
            "format": "zip" if is_zip else "exe" if alone else "dir",
            "path": source_path,
            "package_name": choice.package,
            "name": title,
            "title": choice.title or title,
            "is_vr": is_vr,
            "engine": engine,
            "program": choice.main,
            "programs": programs.listed(found),
            "same_name": choice.others,
            "primary_exe": choice.main if is_zip else source_path if alone else os.path.join(source_path, choice.main),
            "size_bytes": total_size,
            "runtime": "proton",
            **extra,
        }

    @staticmethod
    def install_windows_app(
        source_path: str,
        title: str = "",
        force_vr: Optional[bool] = None,
        device_id: Optional[str] = None,
        target_anchor: Optional[str] = None,
        program: str = "",
        whole_folder: Optional[bool] = None,
        replaces: Optional[str] = None,
        unpacked_from: str = "",
    ) -> Dict[str, Any]:
        """Installs a Windows PCVR or Flat application on the Steam Frame via Proton. source_path is an .exe or a folder;
        for the rest see inspect_windows_source. Raises programs.SameName when the player has to say whether this
        replaces an installed app of the same name."""
        info = WindowsProtonInstaller.inspect_windows_source(source_path, program, whole_folder, replaces, unpacked_from)
        if info["same_name"]:
            raise programs.SameName(info["same_name"])
        pkg = info["package_name"]
        final_title = info["title"] if title.strip() in ("", info["name"]) else title.strip()
        is_vr = force_vr if force_vr is not None else info["is_vr"]
        if info.get("whole_folder"):
            source_path = info["program_folder"]
        info["source"] = os.path.realpath(unpacked_from or info["path"])

        with placing.target(pkg, final_title, target_anchor, device_id) as place:
            return WindowsProtonInstaller._install_into(place, pkg, final_title, source_path, info, is_vr)

    @staticmethod
    def _install_into(place: placing.Target, pkg: str, final_title: str, source_path: str, info: Dict[str, Any],
                      is_vr: bool) -> Dict[str, Any]:
        anchor = place.anchor
        app_dir = os.path.join(anchor, "app")
        pfx_dir = os.path.join(anchor, "pfx")
        art_dir = os.path.join(anchor, "artwork")

        # The program's files go into <anchor>/app
        rel_exe = info["program"]
        if os.path.isdir(source_path):
            files = placing.below(source_path, app_dir)
        else:
            files = [(source_path, os.path.join(app_dir, rel_exe))]
        place.check_room(files)
        for d in (app_dir, pfx_dir, art_dir):
            os.makedirs(d, exist_ok=True)
        place.put(files)

        # Setup Artwork
        ArtworkManager.ensure_artwork(pkg, final_title, art_dir)

        launch_script = os.path.join(anchor, "launch.sh")
        kept_id = place.record.get("appid")  # the shortcut of an installed app keeps its id, whatever its title is now
        appid = kept_id if isinstance(kept_id, int) and kept_id else shortcut_appid(f'"{launch_script}"', final_title)
        now = time.time()

        def write(appid: int) -> None:
            """The launcher and the record."""
            programs.write_launcher(anchor, WINDOWS_LAUNCH_TEMPLATE.format(
                title=re.sub(r"\s+", " ", final_title),
                anchor_q=shlex.quote(anchor),
                rel_q=shlex.quote(rel_exe),
                appid=appid,
                is_vr=str(is_vr)
            ))
            write_json(os.path.join(anchor, "deployment.json"), {
                "package": pkg,
                "title": final_title,
                "version": "1.0",
                "time": now,
                "installed_at": int(now),
                "is_vr": is_vr,
                "engine": info.get("engine", "Generic"),
                "runtime": "proton",
                "kind": "pcvr" if is_vr else "windows_flat",
                "anchor": anchor,
                "appid": appid,
                "device_id": place.device_id,
                "primary_exe": rel_exe,
                "source": info["source"],
            })

        write(appid)

        # Register in Steam library
        icon_path = steam_icon(art_dir)
        steam_res = register_game_in_steam(
            title=final_title,
            launch_script_path=launch_script,
            anchor_dir=anchor,
            icon_path=icon_path,
            artwork_dir=art_dir,
            is_vr=is_vr
        )
        if programs.steam_id(steam_res, appid) != appid:
            appid = programs.steam_id(steam_res, appid)
            write(appid)

        return {
            "success": True,
            "package": pkg,
            "title": final_title,
            "install_type": "windows_proton",
            "runtime": "proton",
            "is_vr": is_vr,
            "program": rel_exe,
            "anchor": anchor,
            "device_id": place.device_id,
            "appid": appid,
            "steam": steam_res
        }
