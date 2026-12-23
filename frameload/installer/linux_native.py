"""Native Linux ARM64 binary, AppImage, and shell launcher installer for Steam Frame."""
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

LINUX_LAUNCH_TEMPLATE = r"""#!/usr/bin/env bash
# FrameLoad Linux Native Launcher for {title}
set -euo pipefail

app_dir={anchor_q}
program="$app_dir/bin/"{rel_q}
""" + programs.LAUNCH_SETUP + r"""
export SteamAppId={appid}
export XDG_DATA_HOME="$app_dir/data"
export XDG_CONFIG_HOME="$app_dir/config"
mkdir -p "$XDG_DATA_HOME" "$XDG_CONFIG_HOME"

# OpenXR SteamVR configuration if VR game
if [[ "{is_vr}" == "True" ]]; then
    # The Frame's SteamVR is the system's active OpenXR runtime; only point at a file that exists.
    if [[ -z "${{XR_RUNTIME_JSON:-}}" ]]; then
        for runtime in /opt/steamvr/steamxr_linuxarm64.json /usr/share/openxr/1/openxr_steamvr.json; do
            if [[ -f "$runtime" ]]; then export XR_RUNTIME_JSON="$runtime"; break; fi
        done
    fi
fi

cd "$(dirname "$program")"
chmod +x "$program"
""" + programs.LAUNCH_RUN + r"""run "$program" "$@"
"""

ARM64 = 0xB7
PROCESSORS = {0x03: "32-bit PC processors (x86)", 0x3E: "PC processors (x86-64)", 0x28: "32-bit ARM processors"}
NEVER_STARTED = re.compile(r"\.(so(\.[\d.]+)?|a|o|txt|json)$", re.I)
PROGRAM_NAMES = (".sh", ".appimage", ".arm64", ".aarch64", ".x86_64", ".x86", ".bin", ".run")
TOOLS = re.compile(r"unins|crash|update|setup|install|configure", re.I)  # come with a program


class LinuxNativeInstaller:
    @staticmethod
    def machine(start: bytes) -> int:
        """The processor a program is built for, from its first bytes. 0 for a script or when it does not say."""
        return int.from_bytes(start[18:20], "big" if start[5] == 2 else "little") \
            if start[:4] == b"\x7fELF" and len(start) >= 20 else 0

    @staticmethod
    def programs_of(items: List[programs.Item], name: str) -> List[Tuple[programs.Item, int]]:
        """What can be started in a folder or ZIP (name) with the processor it is for, the best guess first: scripts and
        ELF programs. Not every file that may be started is one: on many drives all files may."""
        found = []
        for item in items:
            file = os.path.basename(item.path).lower()
            if item.is_hidden or NEVER_STARTED.search(file) \
                    or not (item.mode & 0o111 or "." not in file or file.endswith(PROGRAM_NAMES)):
                continue
            start = item.start()
            is_elf = start[:4] == b"\x7fELF" and start[16:17] in (b"\x02", b"\x03")  # a program, no object file
            if is_elf or start[:2] == b"#!" or file.endswith((".sh", ".appimage")):
                found.append((item, LinuxNativeInstaller.machine(start)))

        def plain(text: str) -> str:
            return re.sub(r"[^a-z0-9]", "", text.lower())

        def order(program: Tuple[programs.Item, int]) -> Tuple[Any, ...]:
            item, machine = program
            file = os.path.basename(item.path)
            stem = plain(os.path.splitext(file)[0])
            item.is_tool = bool(TOOLS.search(file))
            named = len(stem) > 2 and plain(name).startswith(stem)  # MyGame in MyGame-linux-arm64
            return (item.is_tool, machine not in (0, ARM64), not named, item.path.count("/"), machine != ARM64,
                    -item.size, item.path)

        return sorted(found, key=order)

    @staticmethod
    def compat(program: str, machines: Dict[str, int]) -> Dict[str, Any]:
        """A warning when a program is built for another processor than the headset's, else {}. machines: every program
        of the folder with the processor it is for; a script is judged by the programs beside it."""
        built_for = {machines[program]} - {0} or set(machines.values()) - {0}
        if not built_for or ARM64 in built_for:
            return {}
        name = PROCESSORS.get(min(built_for), "another kind of processor")
        return {"level": "likely", "label": "Built for another processor", "issues": [{
            "severity": "error", "code": "processor", "message":
            f"This program is built for {name}. The Steam Frame has a 64-bit ARM processor, so it probably does not start. "
            "Look for an ARM64 (aarch64) version of it."}]}

    @staticmethod
    def inspect_linux_source(source_path: str, program: str = "", replaces: Optional[str] = None,
                             unpacked_from: str = "") -> Dict[str, Any]:
        """Inspects an AppImage, Linux executable or shell script, or a folder or ZIP with one: which file is started and
        which app it is. program: the file the player chose. replaces: see programs.settle. unpacked_from: the ZIP
        that source_path is the content of."""
        if not os.path.exists(source_path):
            raise FileNotFoundError(f"Source not found: {source_path}")

        source = unpacked_from or source_path
        name = os.path.basename(source.rstrip("/"))
        is_zip = os.path.isfile(source_path) and name.lower().endswith(".zip")
        alone = os.path.isfile(source_path) and not is_zip
        is_vr = False
        kind = "elf"
        if not alone:
            title = name if os.path.isdir(source) else os.path.splitext(name)[0]
            with programs.contents(source_path) as items:
                found = LinuxNativeInstaller.programs_of(items, title)
                total_size = sum(item.size for item in items)
            if not found:
                raise FileNotFoundError(f"No Linux executables found in {source}")
        else:
            total_size = os.path.getsize(source_path)
            lower = source_path.lower()
            if lower.endswith(".appimage"):
                kind = "appimage"
                title = name.replace(".AppImage", "").replace(".appimage", "")
            elif lower.endswith(".sh"):
                kind = "script"
                title = name.replace(".sh", "")
            else:
                title = name

            # Inspect binary for OpenXR
            chunk = b""
            try:
                with open(source_path, "rb") as f:
                    chunk = f.read(1024 * 1024 * 2)
                    if b"openxr" in chunk.lower() or b"steamvr" in chunk.lower():
                        is_vr = True
            except OSError:
                pass
            found = [(programs.Item(name, total_size, 0, bytes), LinuxNativeInstaller.machine(chunk))]

        title = title.replace("_", " ").replace("-", " ")
        files = [item for item, _ in found]
        choice = programs.settle("linux", title, source, files, program, replaces, alone=alone)
        return {
            "source_type": "archive_linux" if is_zip else "linux_native",
            "format": "zip" if is_zip else kind,
            "path": source_path,
            "package_name": choice.package,
            "name": title,
            "title": choice.title or title,
            "is_vr": is_vr,
            "program": choice.main,
            "programs": programs.listed(files),
            "same_name": choice.others,
            "primary_bin": choice.main if is_zip else source_path if alone else os.path.join(source_path, choice.main),
            "size_bytes": total_size,
            "runtime": "linux_native",
            "compat": LinuxNativeInstaller.compat(choice.main, {item.path: machine for item, machine in found}),
        }

    @staticmethod
    def install_linux_app(
        source_path: str,
        title: str = "",
        force_vr: Optional[bool] = None,
        device_id: Optional[str] = None,
        target_anchor: Optional[str] = None,
        program: str = "",
        replaces: Optional[str] = None,
        unpacked_from: str = "",
    ) -> Dict[str, Any]:
        """Installs a Native Linux application or AppImage on the Steam Frame. For the last three see
        inspect_linux_source. Raises programs.SameName when the player has to say whether this replaces an installed
        app of the same name."""
        info = LinuxNativeInstaller.inspect_linux_source(source_path, program, replaces, unpacked_from)
        if info["same_name"]:
            raise programs.SameName(info["same_name"])
        pkg = info["package_name"]
        final_title = info["title"] if title.strip() in ("", info["name"]) else title.strip()
        is_vr = force_vr if force_vr is not None else info["is_vr"]
        info["source"] = os.path.realpath(unpacked_from or source_path)

        with placing.target(pkg, final_title, target_anchor, device_id) as place:
            return LinuxNativeInstaller._install_into(place, pkg, final_title, source_path, info, is_vr)

    @staticmethod
    def _install_into(place: placing.Target, pkg: str, final_title: str, source_path: str, info: Dict[str, Any],
                      is_vr: bool) -> Dict[str, Any]:
        anchor = place.anchor
        bin_dir = os.path.join(anchor, "bin")
        data_dir = os.path.join(anchor, "data")
        config_dir = os.path.join(anchor, "config")
        art_dir = os.path.join(anchor, "artwork")

        rel_bin = info["program"]
        if os.path.isdir(source_path):
            files = placing.below(source_path, bin_dir)
        else:
            files = [(source_path, os.path.join(bin_dir, rel_bin))]
        place.check_room(files)
        for d in (bin_dir, data_dir, config_dir, art_dir):
            os.makedirs(d, exist_ok=True)
        place.put(files)
        for path in {rel_bin, *(other["path"] for other in info["programs"])}:  # not every drive or ZIP keeps the marks
            os.chmod(os.path.join(bin_dir, path), 0o755)

        # Setup Artwork
        ArtworkManager.ensure_artwork(pkg, final_title, art_dir)

        launch_script = os.path.join(anchor, "launch.sh")
        kept_id = place.record.get("appid")  # the shortcut of an installed app keeps its id, whatever its title is now
        appid = kept_id if isinstance(kept_id, int) and kept_id else shortcut_appid(f'"{launch_script}"', final_title)
        now = time.time()

        def write(appid: int) -> None:
            """The launcher and the record."""
            programs.write_launcher(anchor, LINUX_LAUNCH_TEMPLATE.format(
                title=re.sub(r"\s+", " ", final_title),
                anchor_q=shlex.quote(anchor),
                rel_q=shlex.quote(rel_bin),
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
                "runtime": "linux_native",
                "kind": "linux_native",
                "anchor": anchor,
                "appid": appid,
                "device_id": place.device_id,
                "primary_bin": rel_bin,
                "source": info["source"],
                "compat": info["compat"],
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
            "install_type": "linux_native",
            "runtime": "linux_native",
            "is_vr": is_vr,
            "program": rel_bin,
            "compat": info["compat"],
            "anchor": anchor,
            "device_id": place.device_id,
            "appid": appid,
            "steam": steam_res
        }
