"""Installs Android apps (Quest VR and 2D) for Valve's Lepton container on the Steam Frame.

The on-disk layout and launcher follow FramePort's (GPL-3.0) conventions, so both tools can manage
the same library: an anchor folder per game with launch.sh + deployment.json, and the game's files
(lepton-app/, lepton-data/, lepton-shaders/, settings.conf) in deployment.json["base"].
"""
from __future__ import annotations

import contextlib
import os
import re
import shlex
import time
from typing import Any, Dict, List, Optional, Tuple

from ..system.fsutil import write_json
from ..system.shortcuts import game_appid, register_game_in_steam
from ..system.steamos import lepton_status
from . import placing
from .apk_analysis import ApkAnalysis, headset_identity, inspect_apk, refuse_what_is_no_app
from .artwork import ArtworkManager

FLATSCREEN_MARKER = "lepton-show-flatscreen"
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# Steam opens its "Resume game" menu over a game's first frame. This helper hides it once the game
# is drawing (see system/steam_ui.py); FRAMELOAD_KEEP_DASHBOARD=1 leaves the menu alone.
DASHBOARD_LINE = ('[[ -n "${{FRAMELOAD_KEEP_DASHBOARD:-}}" ]] || PYTHONPATH={repo_q} python3 -m frameload.system.steam_ui '
                  '"$app_dir/launch.log" $$ >"$app_dir/dashboard.log" 2>&1 9>&- &')
# The Frame's OpenXR runtime offers only the panel's current rate, so a game's own request for 90 or 120 Hz is
# refused. SteamVR picks the rate from its per-game setting when the session starts: set it first (see
# system/steamvr_settings.py; the rate is <app_dir>/.refresh_rate, written by tuning.py).
REFRESH_RATE_LINE = ('timeout 10s env PYTHONPATH={repo_q} python3 -m frameload.system.steamvr_settings "$app_dir" '
                     '"$SteamAppId" >"$app_dir/refresh-rate.log" 2>&1 9>&- || true\n')

LAUNCH_SCRIPT_TEMPLATE = r"""#!/usr/bin/env bash
# FrameLoad Steam Frame launcher for {title} ({pkg})
set -euo pipefail

app_dir={base_q}
# Why a start failed, for FrameLoad's "What happened" dialog (Steam keeps this script's output to itself).
fail() {{ echo "$1" >&2; {{ echo "$1" > "$app_dir/.launch_error"; }} 2>/dev/null || true; exit 1; }}
[[ -d "$app_dir/lepton-app" ]] || fail "Game files missing at $app_dir (storage not mounted?)"

# One launcher per game: a second Lepton started while the first still boots stops its container.
# FrameLoad takes the lock too while it replaces the game's files, and writes that into it (installer/placing.py).
exec 9>>"$app_dir/.launch.lock"
if ! flock -n 9; then
    [[ ! -s "$app_dir/.launch.lock" ]] || fail "$(head -c 300 "$app_dir/.launch.lock")"
    echo "already starting or running: second launch ignored" >&2; exit 0
fi
: >"$app_dir/.launch.lock"

# Lepton ships with the Steam Frame; its folder depends on the Steam library it lives in.
lepton={lepton_q}
if [[ ! -x "$lepton" ]]; then
    for candidate in "$HOME/.steam/steam/steamapps/common/Lepton/lepton" \
                     "$HOME/.local/share/Steam/steamapps/common/Lepton/lepton" /usr/bin/lepton; do
        if [[ -x "$candidate" ]]; then lepton="$candidate"; break; fi
    done
fi
[[ -x "$lepton" ]] || fail "Lepton runtime not found on this system."
rm -f "$app_dir/.launch_error"

# Some games create folders the app inside Lepton cannot write to (it writes through the folder's
# group), which breaks saving. Repair them before and during every launch.
fix_perms() {{
    find "$app_dir/lepton-data/external" -type d \( ! -perm -u+rwx -o ! -perm -g+rwx \) \
        -exec chmod u+rwx,g+rwx {{}} + 2>/dev/null || true
}}

# Android cannot create an app's external files/cache folders inside Lepton, so create them here.
mkdir -p "$app_dir/lepton-data/external/Android/data/{pkg}/files" \
         "$app_dir/lepton-data/external/Android/data/{pkg}/cache" 2>/dev/null || true
fix_perms
# Also ends the game when whoever started this launcher (Steam's reaper) is gone.
parent=$PPID
# Started by FrameLoad itself rather than Steam: its server restarts on updates, so don't follow it.
[[ -n "${{FRAMELOAD_DETACHED:-}}" ]] && parent=1
( while sleep 2 && kill -0 $$ 2>/dev/null; do
      fix_perms
      if [[ $parent -gt 1 ]] && ! kill -0 "$parent" 2>/dev/null; then kill -TERM $$; fi
  done ) 9>&- & permfix=$!

export SteamAppId={appid}
export STEAM_COMPAT_INSTALL_PATH="$app_dir/lepton-app"
export STEAM_COMPAT_DATA_PATH="$app_dir/lepton-data"
export STEAM_COMPAT_SHADER_PATH="$app_dir/lepton-shaders"
export STEAM_COMPAT_LIBRARY_PATHS="$app_dir"
export LEPTON_ENV_FRAMEBRIDGE_CONFIG="$app_dir/settings.conf"
export XDG_RUNTIME_DIR="/run/user/$(id -u)"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
export IS_PARENT=true
# Lepton keeps Android's logs (with crash backtraces) only when a game ends within 30 s; keep them after every session.
export LEPTON_DUMP_LOGCAT=1
{extra_env}
child=''
started=''
stop() {{
    local rc=$?; trap - EXIT INT TERM; local ended; ended=$(date +%s)
    # One line per session (start end) for FrameLoad's "last played" and play time.
    [[ -n "$started" ]] && printf '%s %s\n' "$started" "$ended" >> "$app_dir/.playtime" 2>/dev/null || true
    # How it ended (start end exit-status), for FrameLoad's "What happened" dialog.
    [[ -n "$started" ]] && printf '%s %s %s\n' "$started" "$ended" "$rc" > "$app_dir/.session_end" 2>/dev/null || true
    kill $permfix 2>/dev/null || true
    [[ -n "$child" ]] && kill -TERM -- "-$child" 2>/dev/null || true
    # A podman that hangs must not hold the game's lock: it would count as running until it answers.
    timeout 15s podman kill "lepton-steamlaunch-$SteamAppId" >/dev/null 2>&1 || true
}}
trap stop EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

{refresh_rate}started=$(date +%s)
echo "$started" > "$app_dir/.last_played" 2>/dev/null || true
setsid "$lepton" start >"$app_dir/launch.log" 2>&1 &
child=$!
# Permissions a release's install.txt asks for (appops / pm grant): set in the game's container as soon
# as Android has the app. FrameLoad wrote only checked lines here (installer/release_script.py).
if [[ -s "$app_dir/container_setup.txt" ]]; then
    ( exec >"$app_dir/container_setup.log" 2>&1
      for _ in $(seq 1 240); do
          podman exec "lepton-steamlaunch-$SteamAppId" pm path {pkg} >/dev/null 2>&1 && break
          sleep 0.5
      done
      echo "$(date +%T) the app is installed"
      while read -r -a cmd; do
          [[ ${{#cmd[@]}} -gt 0 ]] || continue
          echo "$(date +%T) ${{cmd[*]}}"
          podman exec "lepton-steamlaunch-$SteamAppId" "${{cmd[@]}}" || echo "exit status $?"
      done < "$app_dir/container_setup.txt"
      podman exec "lepton-steamlaunch-$SteamAppId" appops get {pkg} || true ) 9>&- &
fi
{dashboard}
wait "$child"
"""


def is_own_obb(name: str, package_name: str) -> bool:
    """An Android expansion file of exactly this package: main.<version>.<package>.obb or patch.<...>."""
    return re.fullmatch(r"(main|patch)\.\d+\." + re.escape(package_name) + r"\.obb", name, re.I) is not None


def replaced_obb(present: List[str], new: List[str], package_name: str) -> List[str]:
    """Which OBB files belong to an older version than the new ones: main.<version>.<package>.obb with a lower version
    than any new main, and the same for patch. Files with any other name are never among them."""
    versions: Dict[str, List[int]] = {}
    for name in new:
        if is_own_obb(name, package_name):
            kind, version = name.lower().split(".")[:2]
            versions.setdefault(kind, []).append(int(version))
    old = []
    for name in set(present) - set(new):
        if is_own_obb(name, package_name):
            kind, version = name.lower().split(".")[:2]
            if kind in versions and int(version) < min(versions[kind]):
                old.append(name)
    return sorted(old)


def find_obb_dir(path: Optional[str], package_name: str) -> Optional[str]:
    """The folder whose contents belong in Android/obb/<package>/, for the layouts dumps come in."""
    if not path or not os.path.isdir(path):
        return None
    # A folder named after the package is the whole Android/obb/<package> of a release, whatever it holds
    # (Marvel's Iron Man has Audio_<lang>.obb, Rick and Morty a files/ folder with no .obb at all).
    for own in (path, os.path.join(path, package_name)):
        try:
            if os.path.basename(os.path.normpath(own)) == package_name and os.path.isdir(own) and os.listdir(own):
                return own
        except OSError:
            pass
    for candidate in (
        os.path.join(path, "obb", package_name),
        os.path.join(path, "Android", "obb", package_name),
        path,
        os.path.join(path, "obb"),
    ):
        try:
            if os.path.isdir(candidate) and any(n.lower().endswith(".obb") for n in os.listdir(candidate)):
                return candidate
        except OSError:
            continue
    return None


def find_release_obb(root: Optional[str], apk_path: Optional[str], package_name: str) -> Optional[str]:
    """The OBB folder (or loose main.<v>.<package>.obb) of an extracted release; None when it has none.

    Mirror archives hold one folder named after the release, so the APK and its <package>/ folder sit one
    level below the extraction root: <root>/<release>/<package>.apk and <root>/<release>/<package>/."""
    folders: List[str] = []
    if apk_path:
        folders.append(os.path.dirname(os.path.abspath(apk_path)))
    if root and os.path.isdir(root):
        folders.append(root)
        for dirpath, dirnames, _ in os.walk(root):
            if dirpath[len(root):].count(os.sep) >= 3:
                dirnames[:] = []
                continue
            dirnames.sort()
            if package_name in dirnames:
                folders.append(dirpath)
    for folder in dict.fromkeys(folders):
        # Not find_obb_dir(folder): the release folder itself also holds the APK, which is no OBB.
        for candidate in (os.path.join(folder, "Android", "obb"), os.path.join(folder, "obb")):
            found = find_obb_dir(candidate, package_name)
            if found:
                return found
        own = os.path.join(folder, package_name)
        try:
            if os.path.isdir(own) and os.listdir(own):
                return own
        except OSError:
            continue
    for folder in dict.fromkeys(folders):
        try:
            loose = sorted(n for n in os.listdir(folder) if is_own_obb(n, package_name))
        except OSError:
            continue
        if loose:
            return os.path.join(folder, loose[0])
    return None


class LeptonInstaller:
    @staticmethod
    def set_flatscreen(app_dir: str, on: bool) -> None:
        """Lepton shows an app's 2D window only when its app folder holds this marker; otherwise the
        app runs headless and only OpenXR output reaches the headset."""
        marker = os.path.join(app_dir, FLATSCREEN_MARKER)
        if on:
            os.makedirs(app_dir, exist_ok=True)
            open(marker, "a").close()
        elif os.path.exists(marker):
            os.remove(marker)

    @staticmethod
    def write_launcher(anchor: str, base: str, package_name: str, title: str, appid: Any,
                       env: Optional[Dict[str, str]] = None, hide_dashboard: bool = False) -> str:
        """Writes <anchor>/launch.sh, the script the game's Steam shortcut runs."""
        extra = "".join(
            f"export {k}={shlex.quote(str(v))}\n" for k, v in (env or {}).items()
            if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k)
        )
        text = LAUNCH_SCRIPT_TEMPLATE.format(
            title=re.sub(r"\s+", " ", title),
            pkg=package_name,
            base_q=shlex.quote(base),
            appid=int(appid or 0),
            lepton_q=shlex.quote(lepton_status()["path"] or "/usr/bin/lepton"),
            extra_env=extra,
            dashboard=DASHBOARD_LINE.format(repo_q=shlex.quote(REPO_ROOT)) if hide_dashboard else "",
            refresh_rate=REFRESH_RATE_LINE.format(repo_q=shlex.quote(REPO_ROOT)) if hide_dashboard else "",
        )
        path = os.path.join(anchor, "launch.sh")
        tmp = path + ".tmp"
        # A new file, so a launcher that is running keeps reading the old one.
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.chmod(tmp, 0o755)
        os.replace(tmp, path)
        return path

    @staticmethod
    def _obb_files(obb_path: Optional[str], package_name: str, target: str) -> Tuple[int, placing.Files]:
        """(how many files and folders, what to copy where) of an app's OBB data. They sit directly in
        lepton-app/obb/, which Lepton links to Android/obb/<package>."""
        if obb_path and os.path.isfile(obb_path):
            # A main.<version>.<package>.obb often comes with a patch.<version>.<package>.obb beside it.
            folder = os.path.dirname(os.path.abspath(obb_path))
            names = {os.path.basename(obb_path)} | {n for n in os.listdir(folder) if is_own_obb(n, package_name)}
            return len(names), [(os.path.join(folder, name), os.path.join(target, name)) for name in sorted(names)]
        obb_dir = find_obb_dir(obb_path, package_name)
        return (len(os.listdir(obb_dir)), placing.below(obb_dir, target)) if obb_dir else (0, [])

    @staticmethod
    def _remove_old_obb(obb_dir: str, new: List[str], package_name: str) -> None:
        """An OBB file's name holds its version, so the one of the version before stays beside the new one, with
        gigabytes nothing reads."""
        for name in replaced_obb(os.listdir(obb_dir), new, package_name):
            with contextlib.suppress(OSError):
                os.remove(os.path.join(obb_dir, name))

    @staticmethod
    def install_quest_game(
        package_name: str,
        title: str,
        apk_path: str,
        obb_path: Optional[str] = None,
        custom_settings: Optional[Dict[str, Any]] = None,
        force_flat: Optional[bool] = None,
        target_anchor: Optional[str] = None,
        device_id: Optional[str] = None,
        icon_url: str = "",
        origin: Optional[Dict[str, Any]] = None,
        expected_package: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Installs a Quest VR or 2D Android APK for Lepton and adds it to the Steam library.

        force_flat=True shows the app as a 2D window; anything else trusts the APK's own manifest.
        origin is recorded in deployment.json (where the app came from: an app source, or
        {"source": "file"}); None keeps what an earlier install recorded. expected_package is the package
        a catalog listed: an APK for any other package is refused before anything is copied, so a
        repository cannot replace another app's install.

        device_id is the drive the player chose (see placing.choose_library), target_anchor the library folder a
        caller has settled on. Raises placing.GameRunning while the app runs. A failed install changes nothing.
        """
        analysis = inspect_apk(apk_path)
        refuse_what_is_no_app(analysis)
        if expected_package and analysis.manifest_parsed and analysis.package_name != expected_package:
            raise ValueError(f"The downloaded app ({analysis.package_name}) is not the one the catalog listed "
                             f"({expected_package}); nothing was installed.")
        if analysis.manifest_parsed:
            package_name = analysis.package_name  # Lepton keys data and OBB folders on the real package
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.\-]*", package_name or "") or ".." in package_name:
            raise ValueError(f"Invalid package name: {package_name!r}")
        is_vr = False if force_flat else analysis.is_vr
        title = placing.clean_title(title or analysis.label, package_name)

        with placing.target(package_name, title, target_anchor, device_id) as place:
            return LeptonInstaller._install_into(place, package_name, title, apk_path, obb_path, analysis, is_vr,
                                                 custom_settings, icon_url, origin)

    @staticmethod
    def _install_into(place: placing.Target, package_name: str, title: str, apk_path: str, obb_path: Optional[str],
                      analysis: ApkAnalysis, is_vr: bool, custom_settings: Optional[Dict[str, Any]], icon_url: str,
                      origin: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        anchor, base = place.anchor, place.base
        app_dir = os.path.join(base, "lepton-app")
        data_dir = os.path.join(base, "lepton-data")
        art_dir = os.path.join(anchor, "artwork")
        dest_apk = os.path.join(app_dir, "game.apk")
        obb_target = os.path.join(app_dir, "obb")

        # Without OBB data (a port, an update of the APK alone) the game keeps what it has. The APK comes last:
        # should the replacing be cut off, the old one still finds its own OBB files.
        obb_count, files = LeptonInstaller._obb_files(obb_path, package_name, obb_target)
        files.append((apk_path, dest_apk))
        place.check_room(files)
        # An update, port or reinstall replaces the APK of a game that may hold saves: keep a copy first.
        if os.path.isfile(dest_apk):
            from ..manager.backup import SaveBackupManager
            SaveBackupManager.backup_before_change(package_name, base)
        for d in (anchor, app_dir, obb_target, data_dir, os.path.join(base, "lepton-shaders"), art_dir):
            os.makedirs(d, exist_ok=True)
        place.put(files)
        # Lepton starts the single APK in the app folder; a second one makes its lookup ambiguous.
        for name in os.listdir(app_dir):
            if name.lower().endswith(".apk") and name != "game.apk":
                os.remove(os.path.join(app_dir, name))

        for sub in ("files", "cache"):
            os.makedirs(os.path.join(data_dir, "external/Android/data", package_name, sub), exist_ok=True)

        from .artwork import extract_apk_icon, steam_icon
        try:
            extract_apk_icon(dest_apk, art_dir)
            ArtworkManager.ensure_artwork(package_name, title, art_dir, icon_url=icon_url)
        except Exception as e:  # the new version is in place: its pictures must not stop it here
            print(f"[FrameLoad] No artwork for {title}: {e}")

        launch_script = os.path.join(anchor, "launch.sh")
        appid = game_appid(launch_script, title, place.record.get("appid"))

        from ..manager.tuning import TuningManager, normalize_settings, record_lock
        apk_size, headset = os.path.getsize(dest_apk), headset_identity(dest_apk)
        with record_lock(package_name):
            previous = place.read_record()  # an update keeps the game's settings, also those saved while it was copied
            settings = normalize_settings(previous.get("settings", {}), keep_defaults=True)
            settings.update(normalize_settings(custom_settings or {}, keep_defaults=True))

            dep = {
                "package": package_name,
                "title": title,
                "appid": appid,
                "base": base,
                "anchor": anchor,
                "device_id": place.device_id,
                "kind": "quest" if is_vr else "flat",
                "is_vr": is_vr,
                "engine": analysis.engine,
                "version_name": analysis.version_name,
                "version_code": analysis.version_code,
                "apk_size": apk_size,
                "xr_runtime": analysis.xr_runtime,
                "framebridge": analysis.framebridge,
                "hand_tracking": analysis.hand_tracking,
                "compat": analysis.compat,
                "settings": settings,
                "framebridge_keys": previous.get("framebridge_keys", []),
                "headset": headset,
                "installed_by": "frameload",
                "layout_version": 16,
                "time": time.time(),
            }
            # Learnt on this game, not on this APK: the rate it asks for, and which FramePort already re-ported it.
            for key in ("game_refresh_rate", "identity_ported_with", "patch_ported_with"):
                if previous.get(key):
                    dep[key] = previous[key]
            if origin is None:
                origin = previous.get("origin")  # a port or a reinstall keeps where the app came from
            if isinstance(origin, dict) and origin.get("source"):
                dep["origin"] = origin
            write_json(os.path.join(anchor, "deployment.json"), dep)
        # Only now that the new version is complete. Without OBB data of its own it uses what is there.
        LeptonInstaller._remove_old_obb(obb_target, [os.path.relpath(dst, obb_target) for _, dst in files], package_name)

        # Launcher, 2D-window marker and FrameBridge settings
        TuningManager.apply_tuning_to_game(package_name, dep=dep)

        steam_res = register_game_in_steam(
            title=title,
            launch_script_path=launch_script,
            anchor_dir=anchor,
            icon_path=steam_icon(art_dir),  # a placeholder icon.png keeps its path when the dashboard redraws it
            artwork_dir=art_dir,
            is_vr=is_vr,
            appid=appid,
        )

        return {
            "success": True,
            "package": package_name,
            "title": title,
            "appid": appid,
            "is_vr": is_vr,
            "kind": dep["kind"],
            "anchor": anchor,
            "base": base,
            "device_id": place.device_id,
            "obb_files": obb_count,
            "compat": analysis.compat,
            "hand_tracking": analysis.hand_tracking,
            "framebridge": analysis.framebridge,
            "steam": steam_res,
        }
