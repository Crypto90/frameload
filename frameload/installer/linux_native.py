"""Native Linux ARM64 binary, AppImage, and shell launcher installer for Steam Frame."""
from __future__ import annotations

import os
import re
import shlex
import time
from typing import Any, Dict, Optional

from ..system.fsutil import write_json
from ..system.shortcuts import game_appid, register_game_in_steam
from . import placing
from .artwork import ArtworkManager, steam_icon

LINUX_LAUNCH_TEMPLATE = r"""#!/usr/bin/env bash
# FrameLoad Linux Native Launcher for {title}
set -euo pipefail

app_dir={anchor_q}
bin_path="$app_dir/bin/{rel_bin}"
[[ -f "$bin_path" ]] || {{ echo "Executable missing: $bin_path" >&2; exit 1; }}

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

cd "$(dirname "$bin_path")"
chmod +x "$bin_path"
exec "$bin_path" "$@"
"""


class LinuxNativeInstaller:
    @staticmethod
    def inspect_linux_source(source_path: str) -> Dict[str, Any]:
        """Inspects an AppImage, Linux executable, or shell script."""
        if not os.path.exists(source_path):
            raise FileNotFoundError(f"Source not found: {source_path}")

        is_dir = os.path.isdir(source_path)
        is_vr = False
        total_size = 0
        primary_bin = source_path
        kind = "elf"

        if is_dir:
            bins = []
            for root, _, files in os.walk(source_path):
                for f in files:
                    full = os.path.join(root, f)
                    total_size += os.path.getsize(full)
                    if os.access(full, os.X_OK) and not f.endswith((".so", ".a", ".txt", ".json")):
                        bins.append(full)
            if not bins:
                # Find any non-extension file
                for root, _, files in os.walk(source_path):
                    for f in files:
                        if "." not in f:
                            bins.append(os.path.join(root, f))
            if not bins:
                raise FileNotFoundError(f"No Linux executables found in {source_path}")
            primary_bin = bins[0]
            folder_name = os.path.basename(source_path.rstrip("/"))
            title = folder_name.replace("_", " ").replace("-", " ")
        else:
            total_size = os.path.getsize(source_path)
            lower = source_path.lower()
            if lower.endswith(".appimage"):
                kind = "appimage"
                title = os.path.basename(source_path).replace(".AppImage", "").replace(".appimage", "")
            elif lower.endswith(".sh"):
                kind = "script"
                title = os.path.basename(source_path).replace(".sh", "")
            else:
                title = os.path.basename(source_path)

            # Inspect binary for OpenXR
            try:
                with open(source_path, "rb") as f:
                    chunk = f.read(1024 * 1024 * 2)
                    if b"openxr" in chunk.lower() or b"steamvr" in chunk.lower():
                        is_vr = True
            except OSError:
                pass

        title = title.replace("_", " ").replace("-", " ")
        clean_name = re.sub(r"[^a-zA-Z0-9_]", "", title.lower().replace(" ", "_"))
        pkg = f"linux.{clean_name}"

        return {
            "source_type": "linux_native",
            "format": kind,
            "path": source_path,
            "package_name": pkg,
            "title": title,
            "is_vr": is_vr,
            "primary_bin": primary_bin,
            "size_bytes": total_size,
            "runtime": "linux_native"
        }

    @staticmethod
    def install_linux_app(
        source_path: str,
        title: str = "",
        force_vr: Optional[bool] = None,
        device_id: Optional[str] = None,
        target_anchor: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Installs a Native Linux application or AppImage on the Steam Frame."""
        info = LinuxNativeInstaller.inspect_linux_source(source_path)
        pkg = info["package_name"]
        final_title = placing.clean_title(title or info["title"], pkg)
        is_vr = force_vr if force_vr is not None else info["is_vr"]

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

        primary_bin = info["primary_bin"]
        if os.path.isdir(source_path):
            rel_bin = os.path.relpath(primary_bin, source_path)
            files = placing.below(source_path, bin_dir)
        else:
            rel_bin = os.path.basename(primary_bin)
            files = [(primary_bin, os.path.join(bin_dir, rel_bin))]
        place.check_room(files)
        for d in (bin_dir, data_dir, config_dir, art_dir):
            os.makedirs(d, exist_ok=True)
        place.put(files)
        if not os.path.isdir(source_path):
            os.chmod(os.path.join(bin_dir, rel_bin), 0o755)

        # Setup Artwork
        ArtworkManager.ensure_artwork(pkg, final_title, art_dir)

        # Generate launch script
        launch_script = os.path.join(anchor, "launch.sh")
        appid = game_appid(launch_script, final_title)

        script_content = LINUX_LAUNCH_TEMPLATE.format(
            title=final_title,
            anchor_q=shlex.quote(anchor),
            rel_bin=rel_bin,
            appid=appid,
            is_vr=str(is_vr)
        )

        with open(launch_script, "w", encoding="utf-8") as f:
            f.write(script_content)
        os.chmod(launch_script, 0o755)

        # Save deployment metadata
        meta = {
            "package": pkg,
            "title": final_title,
            "version": "1.0",
            "installed_at": int(time.time()),
            "is_vr": is_vr,
            "runtime": "linux_native",
            "kind": "linux_native",
            "anchor": anchor,
            "appid": appid,
            "device_id": place.device_id,
            "primary_bin": rel_bin
        }
        write_json(os.path.join(anchor, "deployment.json"), meta)

        # Register in Steam library
        icon_path = steam_icon(art_dir)
        steam_res = register_game_in_steam(
            title=final_title,
            launch_script_path=launch_script,
            anchor_dir=anchor,
            icon_path=icon_path,
            artwork_dir=art_dir,
            is_vr=is_vr,
            appid=appid
        )

        return {
            "success": True,
            "package": pkg,
            "title": final_title,
            "install_type": "linux_native",
            "runtime": "linux_native",
            "is_vr": is_vr,
            "anchor": anchor,
            "device_id": place.device_id,
            "appid": appid,
            "steam": steam_res
        }
