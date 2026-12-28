"""Per-game settings for Android apps running in Lepton on the Steam Frame.

Every setting here maps to something the headset reads:

* Lepton environment variables (liblepton/mounting.sh passes FDM_DEBUG through; VK_INSTANCE_LAYERS
  selects Valve's Vulkan layers) and the `lepton-show-flatscreen` marker file.
* FrameBridge keys in settings.conf / framebridge.conf. Only APKs ported with FramePort contain the
  adapter that reads them, so those settings are reported as inactive for every other app.

Lepton has no way to change Android system properties per game (it writes its own lepton.prop with
ro.product.model=Lepton), so there is no device spoofing, MSAA, CPU/GPU level or similar here.
"""
from __future__ import annotations

import copy
import os
import threading
from typing import Any, Callable, Dict, List, Optional

from ..config import ANCHOR_DIR, Config
from ..installer import hand_tracking
from ..system import fsutil, steamvr_settings
from ..installer.apk_analysis import inspect_apk
from .installed import InstalledManager, require_drive

LEPTON_KINDS = ("quest", "flat")
REFRESH_RATES = (0, 72, 80, 90, 96, 108, 120, 144)

# scope: which apps show the setting. needs_framebridge: only read by FramePort-ported APKs.
SETTINGS_SCHEMA: List[Dict[str, Any]] = [
    {
        "key": "hand_input", "type": "choice", "default": "auto", "scope": "vr", "needs_framebridge": True,
        "title": "Hand input",
        "description": "Whether the game sees Touch controllers or the hand skeleton the Frame builds from its "
                       "controllers' finger sensors. Automatic passes hands only to games that require them.",
        "choices": [
            {"value": "auto", "label": "Automatic"},
            {"value": "controllers", "label": "Controllers"},
            {"value": "hands", "label": "Hands"},
        ],
    },
    {
        "key": "scale", "type": "range", "default": 1.0, "min": 0.5, "max": 2.0, "step": 0.05,
        "scope": "vr", "needs_framebridge": True, "unit": "x",
        "title": "Resolution scale",
        "description": "Multiplies the eye-buffer width and height the game renders at. 1.5 is 2.25 times the pixels.",
    },
    {
        "key": "refresh_rate", "type": "choice", "default": 0, "scope": "vr", "needs_framebridge": False,
        "title": "Refresh rate",
        "description": "Display refresh rate while this game runs, set in SteamVR before it starts. Game's choice "
                       "is the rate the game asks for (many Quest 3 games want 90 Hz), from its second start on.",
        "choices": [{"value": r, "label": "{0} Hz".format(r) if r else "Game's choice"} for r in REFRESH_RATES],
    },
    {
        "key": "haptic_scale", "type": "range", "default": 1.0, "min": 0.0, "max": 1.0, "step": 0.05,
        "scope": "vr", "needs_framebridge": True, "unit": "x",
        "title": "Vibration strength",
        "description": "Scales every controller vibration the game asks for.",
    },
    {
        "key": "hide_space_warp", "type": "bool", "default": False, "scope": "vr", "needs_framebridge": True,
        "title": "Turn off space warp",
        "description": "The game renders every frame itself. For games whose picture flickers or smears.",
    },
    {
        "key": "gl_error_clear", "type": "bool", "default": False, "scope": "vr", "needs_framebridge": True,
        "title": "Clear OpenGL errors",
        "description": "For OpenGL ES games whose memory keeps growing: errors the game leaves behind make SteamVR "
                       "take new memory every frame. FrameBridge clears them before each frame.",
    },
    {
        "key": "stable_local", "type": "bool", "default": False, "scope": "vr", "needs_framebridge": True,
        "title": "Keep the play space still",
        "description": "For games whose menus jump to where you look.",
    },
    {
        "key": "foveation", "type": "choice", "default": "gaze", "scope": "vr", "needs_framebridge": False,
        "title": "Foveated rendering",
        "description": "Valve's Vulkan layer lowers detail away from where you look. Fixed stops it following your "
                       "gaze (cures one-eye jitter in some games); Off loads none of Valve's Vulkan layers.",
        "choices": [
            {"value": "gaze", "label": "Follow gaze (default)"},
            {"value": "fixed", "label": "Fixed"},
            {"value": "off", "label": "Off"},
        ],
    },
    {
        "key": "gpu_driver", "type": "choice", "default": "default", "scope": "vr", "needs_framebridge": False,
        "title": "Graphics driver workaround",
        "description": "Changes how the headset's graphics driver (Mesa Turnip) draws, for games that freeze the "
                       "picture with a GPU hang. Direct to memory skips the tile memory; it costs some speed.",
        "choices": [
            {"value": "default", "label": "None (default)"},
            {"value": "sysmem", "label": "Direct to memory"},
            {"value": "nocb", "label": "No concurrent binning"},
            {"value": "nolrz", "label": "No depth pre-pass (LRZ)"},
            {"value": "noubwc", "label": "No compressed images"},
            {"value": "flushall", "label": "Flush after every pass (slow)"},
        ],
    },
    {
        "key": "text_input", "type": "bool", "default": False, "scope": "vr", "needs_framebridge": False,
        "title": "Allow typing",
        "description": "Shows the app's Android window behind its VR view so Steam's keyboard can type into it.",
    },
    {
        "key": "hide_navbar", "type": "bool", "default": True, "scope": "flat", "needs_framebridge": False,
        "title": "Hide Android navigation bar",
        "description": "Removes the back / home / recents bar that otherwise covers the app's own controls.",
    },
]
SCHEMA_BY_KEY = {s["key"]: s for s in SETTINGS_SCHEMA}
# gpu_driver choice -> Turnip's TU_DEBUG flags (src/freedreno/vulkan/tu_util.cc)
TU_DEBUG_FLAGS: Dict[str, str] = {
    "default": "", "sysmem": "sysmem", "nocb": "nocb", "nolrz": "nolrz", "noubwc": "noubwc", "flushall": "flushall",
}
DEFAULTS: Dict[str, Any] = {s["key"]: s["default"] for s in SETTINGS_SCHEMA}
FRAMEBRIDGE_KEYS = ("controller_fix", "scale", "refresh_rate", "haptic_scale", "hide_space_warp", "stable_local",
                    "gl_error_clear")

# Each preset sets only its own settings, so presets combine (Sharper and 120 Hz together); none touches
# foveation, which FrameLoad turns off by itself for games that hang the graphics processor.
PRESETS: Dict[str, Dict[str, Any]] = {
    "default": {
        "id": "default", "name": "Game defaults",
        "description": "The resolution and refresh rate the game picks itself.",
        "settings": {"scale": 1.0, "refresh_rate": 0},
    },
    "sharp": {
        "id": "sharp", "name": "Sharper",
        "description": "1.3x resolution scale: about 70% more pixels, clearer text and distance. Combines with 120 Hz.",
        "settings": {"scale": 1.3},
    },
    "smooth": {
        "id": "smooth", "name": "120 Hz",
        "description": "120 Hz display refresh. Combines with Sharper.",
        "settings": {"refresh_rate": 120},
    },
    "battery": {
        "id": "battery", "name": "Battery saver",
        "description": "0.85x resolution scale at 72 Hz.",
        "settings": {"scale": 0.85, "refresh_rate": 72},
    },
}

# Keys written by FrameLoad up to v1.3.1. None of them reached the game, so stored values are dropped
# rather than turned into settings that suddenly take effect.
LEGACY_KEYS = frozenset((
    "spoof_profile", "resolution_scale", "msaa", "anisotropic_filtering", "cpu_level", "gpu_level",
    "controller_models", "haptic_multiplier", "passthrough", "dynamic_foveation", "eye_tracking",
    "foveated_rendering", "hand_tracking",
))


def _coerce(key: str, value: Any) -> Any:
    """Returns a valid value for a setting, or raises ValueError."""
    spec = SCHEMA_BY_KEY[key]
    if spec["type"] == "bool":
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "on")
        return bool(value)
    if spec["type"] == "range":
        number = float(value)
        if number != number:  # NaN
            raise ValueError(f"{key}: not a number")
        return round(min(spec["max"], max(spec["min"], number)), 2)
    allowed = [c["value"] for c in spec["choices"]]
    if isinstance(spec["default"], int):
        value = int(float(value))
    if value not in allowed:
        raise ValueError(f"{key}: {value!r} is not one of {allowed}")
    return value


coerce_setting = _coerce


def normalize_settings(raw: Any, keep_defaults: bool = False) -> Dict[str, Any]:
    """Keeps the valid settings of a stored or submitted dict; default values only on request."""
    if not isinstance(raw, dict) or LEGACY_KEYS & raw.keys():
        return {}
    out: Dict[str, Any] = {}
    for key, value in raw.items():
        if key not in SCHEMA_BY_KEY:
            continue
        try:
            value = _coerce(key, value)
        except (ValueError, TypeError):
            continue
        if keep_defaults or value != DEFAULTS[key]:
            out[key] = value
    return out


def _update_conf(path: str, values: Dict[str, Any], remove: List[str]) -> None:
    """Sets and removes keys in a key=value file, keeping lines FrameLoad does not manage. Written only when that
    changes it, and not made when there is nothing to put into it."""
    lines: List[str] = []
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                lines = f.read().splitlines()
        except OSError:
            lines = []
    managed = set(values) | set(remove)
    kept = [ln for ln in lines if ln.split("=", 1)[0].strip() not in managed]
    kept += [f"{k}={v}" for k, v in values.items()]
    if kept == lines:
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("".join(ln + "\n" for ln in kept))


# The first words of a launcher of FrameLoad's (lepton_quest.LAUNCH_SCRIPT_TEMPLATE).
LAUNCHER_MARK = "# FrameLoad Steam Frame launcher for "

# What _ensure_analysis reads from the APK of a game installed before it was recorded.
ANALYSIS_KEYS = ("framebridge", "hand_tracking", "xr_runtime", "compat")

_record_locks: Dict[str, Any] = {}


def record_lock(package_name: str) -> Any:
    """One thread at a time changes a game's record and the launcher written from it.

    Not fsutil.game_change: a move or a backup holds that for minutes and refuses everybody else meanwhile, but a
    session that ends must get its fix written, a game must start and a setting must be saved then too. This one is
    held for moments only. It comes last: sessions and moves take it while they hold theirs, so nothing done under it
    may wait for a session, a change to a game or a download."""
    return _record_locks.setdefault(package_name, threading.RLock())


FRAMEPORT_LAUNCHER = ("FramePort installed this game and its launcher is FramePort's, so refresh rate, foveated rendering, "
                      "the graphics driver workaround and the window settings can only be changed in FramePort. The "
                      "settings under Game (FrameBridge) work here.")


class TuningManager:
    @staticmethod
    def get_presets() -> Dict[str, Dict[str, Any]]:
        return PRESETS

    @staticmethod
    def get_schema() -> List[Dict[str, Any]]:
        return SETTINGS_SCHEMA

    @staticmethod
    def get_global_tuning() -> Dict[str, Any]:
        """Defaults applied to every game that has no setting of its own."""
        merged = DEFAULTS.copy()
        merged.update(normalize_settings(Config.get().raw.get("game_defaults", {})))
        return merged

    @staticmethod
    def save_global_tuning(settings: Dict[str, Any]) -> Dict[str, Any]:
        with Config.lock:
            cfg = Config.get()
            current = normalize_settings(cfg.raw.get("game_defaults", {}))
            for key, value in (settings or {}).items():
                if key not in SCHEMA_BY_KEY:
                    continue
                value = _coerce(key, value)
                if value == DEFAULTS[key]:
                    current.pop(key, None)
                else:
                    current[key] = value
            cfg["game_defaults"] = current
        for game in InstalledManager.list_installed():
            if game.get("kind") in LEPTON_KINDS:
                TuningManager.apply_tuning_to_game(game["package"])
        return TuningManager.get_global_tuning()

    @staticmethod
    def _dep(package_name: str) -> Dict[str, Any]:
        dep = InstalledManager.get_game(package_name)
        if not dep:
            raise FileNotFoundError(f"Game {package_name} is not installed.")
        return dep

    @staticmethod
    def update_dep(package_name: str, change: Callable[[Dict[str, Any]], Any]) -> Dict[str, Any]:
        """Changes a game's record (deployment.json) and returns it. change(dep) gets the record as it is on the drive
        now and sets only its own keys, so whatever somebody else saved since the caller read it stays. Written only
        when something changed. FileNotFoundError when the game was uninstalled meanwhile: it must not come back. Also
        when its card is out: the record on the card would not have the change.

        The launcher is written from the record: call apply_tuning_to_game(package_name) afterwards, without a dep."""
        with record_lock(package_name):
            dep = TuningManager._dep(package_name)
            require_drive(dep)
            before = copy.deepcopy(dep)
            change(dep)
            if dep != before:
                TuningManager._write_dep(dep)
            return dep

    @staticmethod
    def _record_path(dep: Dict[str, Any]) -> str:
        return os.path.join(dep.get("anchor", os.path.join(ANCHOR_DIR, dep.get("package", ""))), "deployment.json")

    @staticmethod
    def _write_dep(dep: Dict[str, Any]) -> None:
        """For update_dep only: anything else would write a copy that is no longer up to date."""
        path = TuningManager._record_path(dep)
        if not os.path.isfile(path):
            raise FileNotFoundError(f"Game {dep.get('package', '')} is not installed.")
        fsutil.write_json(path, {k: v for k, v in dep.items() if k not in ("device_name", "is_external")})

    @staticmethod
    def _ensure_analysis(dep: Dict[str, Any]) -> bool:
        """Fills framebridge / hand_tracking for games installed before these were recorded."""
        if "framebridge" in dep and "hand_tracking" in dep:
            return False
        apk = os.path.join(dep.get("base", ""), "lepton-app", "game.apk")
        try:
            analysis = inspect_apk(apk)
            dep["framebridge"] = analysis.framebridge
            dep["hand_tracking"] = analysis.hand_tracking
            dep["xr_runtime"] = analysis.xr_runtime
            dep["compat"] = analysis.compat
        except Exception:
            dep.setdefault("framebridge", False)
            dep.setdefault("hand_tracking", "none")
        return True

    @staticmethod
    def _keep_analysis(dep: Dict[str, Any], found: Dict[str, Any]) -> None:
        """Puts what _ensure_analysis read into a record that still has none (an update brings its own)."""
        if "framebridge" not in dep or "hand_tracking" not in dep:
            dep.update({k: found[k] for k in ANALYSIS_KEYS if k in found})

    @staticmethod
    def writes_launcher(dep: Dict[str, Any]) -> bool:
        """Whether FrameLoad may write a game's launch.sh. FramePort's, for the games it installed, does what that one
        game needs and stays as it is; only where an older FrameLoad had replaced it already, FrameLoad goes on."""
        if dep.get("installed_by", "frameload") == "frameload":
            return True
        try:
            with open(os.path.join(dep.get("anchor") or dep.get("base") or "", "launch.sh"), "r", encoding="utf-8",
                      errors="replace") as f:
                return LAUNCHER_MARK in f.read(1000)
        except FileNotFoundError:
            return True
        except OSError:
            return False

    @staticmethod
    def recommended_settings(dep: Dict[str, Any]) -> Dict[str, Any]:
        """What the compatibility list recommends for this game ({} when nothing, or recommendations are off)."""
        from . import compat_reports

        try:
            return compat_reports.recommended(dep.get("package", ""), dep.get("version_code"))
        except Exception as e:
            print(f"[FrameLoad] Could not read recommended settings: {e}")
            return {}

    @staticmethod
    def inherited_settings(dep: Dict[str, Any]) -> Dict[str, Any]:
        """What a game gets without settings of its own: the defaults under System, then the list's recommendation."""
        from . import quality

        merged = TuningManager.get_global_tuning()
        merged.update(TuningManager.recommended_settings(dep))
        merged.update(quality.applied(dep))  # automatic quality: what the game managed last time
        return merged

    @staticmethod
    def effective_settings(dep: Dict[str, Any]) -> Dict[str, Any]:
        # A game's own value wins over the global default even when it equals the built-in default.
        merged = TuningManager.inherited_settings(dep)
        merged.update(normalize_settings(dep.get("settings", {}), keep_defaults=True))
        return merged

    @staticmethod
    def sync_recommended(package_name: str) -> bool:
        """Rewrites a game's launcher when the list's recommendation for it changed since it was last written.
        True when it did. Only games FrameLoad installed (FramePort's launchers are left as they are)."""
        dep = InstalledManager.get_game(package_name)
        if not dep or dep.get("kind", "quest") not in LEPTON_KINDS \
                or dep.get("installed_by", "frameload") != "frameload":
            return False
        current = TuningManager.recommended_settings(dep)
        if current == dep.get("recommended_applied", {}):
            return False
        TuningManager.update_dep(package_name, lambda now: now.update(recommended_applied=current))
        TuningManager.apply_tuning_to_game(package_name)
        print(f"[FrameLoad] Recommended settings for {package_name}: {current or 'none'}")
        return True

    @staticmethod
    def restore_recommended(package_name: str) -> Dict[str, Any]:
        """Drops the game's own settings and what automatic quality made of it: it gets the defaults under System plus the list's recommendation."""
        def change(dep: Dict[str, Any]) -> None:
            if dep.get("kind", "quest") not in LEPTON_KINDS:
                raise ValueError("Settings apply to Android apps running in Lepton only.")
            dep["settings"] = {}
            dep.pop("auto_quality", None)  # what automatic quality learnt: it begins again
            dep["recommended_applied"] = TuningManager.recommended_settings(dep)

        TuningManager.update_dep(package_name, change)
        TuningManager.apply_tuning_to_game(package_name)
        return TuningManager.get_game_tuning(package_name)

    @staticmethod
    def get_game_tuning(package_name: str) -> Dict[str, Any]:
        """The settings in effect for a game, plus what the UI needs to explain them."""
        from . import quality

        dep = TuningManager._dep(package_name)
        if dep.get("kind", "quest") in LEPTON_KINDS and TuningManager._ensure_analysis(dep):
            try:
                TuningManager.update_dep(package_name, lambda now: TuningManager._keep_analysis(now, dep))
            except OSError:
                pass
        result = TuningManager.effective_settings(dep)
        requirement = dep.get("hand_tracking", "none")
        own = normalize_settings(dep.get("settings", {}), keep_defaults=True)
        compat = dep.get("compat", {})
        if not TuningManager.writes_launcher(dep):
            compat = {**compat, "issues": [*compat.get("issues", []), {
                "severity": "warn", "code": "frameport_launcher", "message": FRAMEPORT_LAUNCHER}]}
        result.update({
            # The list's recommendation, and which of its values this game overrides with its own.
            "recommended": TuningManager.recommended_settings(dep),
            # Automatic quality (quality.py): its values sit under the game's own; note says why.
            "auto_quality": quality.shown(dep),
            "game_refresh_rate": int(dep.get("game_refresh_rate") or 0),
            "display_rate": TuningManager.display_rate(TuningManager.effective_settings(dep), dep),
            "own_keys": sorted(own),
            "package": package_name,
            "title": dep.get("title", package_name),
            "kind": dep.get("kind", "quest"),
            "is_vr": bool(dep.get("is_vr", True)),
            "engine": dep.get("engine", "Unknown"),
            "configurable": dep.get("kind", "quest") in LEPTON_KINDS,
            "framebridge": bool(dep.get("framebridge", False)),
            "hand_tracking_requirement": requirement,
            "hand_input_effective": hand_tracking.effective_mode(result["hand_input"], requirement),
            "compat": compat,
        })
        return result

    @staticmethod
    def save_game_tuning(package_name: str, settings: Dict[str, Any]) -> Dict[str, Any]:
        """Stores a game's settings and rewrites its launcher and FrameBridge files.

        The game keeps only the values that differ from what it would get anyway (the defaults under
        System, else the built-in ones). A submitted value equal to that is removed from the game's own
        settings, so a later change of the defaults still reaches it. Keys not submitted stay as they are."""
        def change(dep: Dict[str, Any]) -> None:
            if dep.get("kind", "quest") not in LEPTON_KINDS:
                raise ValueError("Settings apply to Android apps running in Lepton only.")
            if not isinstance(settings, dict):
                raise ValueError("settings must be an object")

            inherited = TuningManager.inherited_settings(dep)
            current = normalize_settings(dep.get("settings", {}), keep_defaults=True)
            ours = TuningManager.writes_launcher(dep)
            for key, value in settings.items():
                if key not in SCHEMA_BY_KEY:
                    continue
                value = _coerce(key, value)
                if not ours and not SCHEMA_BY_KEY[key]["needs_framebridge"] and value != {**inherited, **current}[key]:
                    raise ValueError(f"{SCHEMA_BY_KEY[key]['title']} was not changed, and nothing was saved. {FRAMEPORT_LAUNCHER}")
                if value == inherited[key]:
                    current.pop(key, None)
                else:
                    current[key] = value
            dep["settings"] = current

        TuningManager.update_dep(package_name, change)
        TuningManager.apply_tuning_to_game(package_name)
        return TuningManager.get_game_tuning(package_name)

    @staticmethod
    def framebridge_values(settings: Dict[str, Any], requirement: str) -> Dict[str, Any]:
        """FrameBridge settings.conf keys for the settings that differ from the adapter's defaults."""
        conf: Dict[str, Any] = {}
        fix = hand_tracking.controller_fix_for(settings["hand_input"], requirement)
        if fix is not None:
            conf["controller_fix"] = fix
        if settings["scale"] != 1.0:
            conf["scale"] = f"{settings['scale']:.2f}"
        if settings["refresh_rate"]:
            conf["refresh_rate"] = settings["refresh_rate"]
        if settings["haptic_scale"] != 1.0:
            conf["haptic_scale"] = f"{settings['haptic_scale']:.2f}"
        for key in ("hide_space_warp", "stable_local", "gl_error_clear"):
            if settings[key]:
                conf[key] = 1
        return conf

    @staticmethod
    def display_rate(settings: Dict[str, Any], dep: Dict[str, Any]) -> int:
        """The panel rate launch.sh asks SteamVR for. The game's own Refresh rate wins; else the higher of the default
        under System and the rate the game asked for in an earlier session (sessions.learn_refresh_rate), lowered to
        automatic quality's cap when the game could not hold it; else 0 (SteamVR's own)."""
        from . import quality

        own = normalize_settings(dep.get("settings", {}), keep_defaults=True).get("refresh_rate")
        if own:
            return int(own)
        rate = max(int(settings.get("refresh_rate") or 0), int(dep.get("game_refresh_rate") or 0))
        cap = quality.rate_cap(dep)
        return min(rate, cap) if rate and cap else rate

    @staticmethod
    def launch_env(settings: Dict[str, Any], is_vr: bool) -> Dict[str, str]:
        """Environment for `lepton start` (values FramePort verified on the headset)."""
        env: Dict[str, str] = {}
        props: List[str] = []
        if is_vr:
            if settings["foveation"] == "fixed":
                env["FDM_DEBUG"] = "disable_offsets"
            elif settings["foveation"] == "off":
                env["VK_INSTANCE_LAYERS"] = ""
            flags = TU_DEBUG_FLAGS.get(settings.get("gpu_driver", "default"))
            if flags:
                # Mesa on Android reads TU_DEBUG from the property debug.mesa.tu.debug (util/os_misc.c);
                # "startup" makes Turnip log the flags it took, so the session shows the workaround was active.
                props.append(f"debug.mesa.tu.debug={flags},startup")
        elif settings["hide_navbar"]:
            props.append("qemu.hw.mainkeys=1")
        if props:
            # These properties are only read at boot and Lepton has no setting for extra properties; it copies
            # LEPTON_GFXRECON_* values into the boot properties unescaped, so each further line adds one.
            env["LEPTON_GFXRECON_FRAMELOAD"] = "0\n" + "\n".join(props)
        return env

    @staticmethod
    def apply_tuning_to_game(package_name: str, settings: Optional[Dict[str, Any]] = None,
                             dep: Optional[Dict[str, Any]] = None) -> bool:
        """Writes a Lepton app's launcher, flat-window marker and FrameBridge settings, from its record as it is now.
        dep: a caller that has just written the whole record itself (an install, a move) passes it."""
        with record_lock(package_name):
            return TuningManager._apply(package_name, settings, dep or InstalledManager.get_game(package_name))

    @staticmethod
    def _apply(package_name: str, settings: Optional[Dict[str, Any]], dep: Optional[Dict[str, Any]]) -> bool:
        from ..installer.lepton_quest import LeptonInstaller

        if not dep or dep.get("kind", "quest") not in LEPTON_KINDS:
            return False
        if not os.path.isfile(TuningManager._record_path(dep)):
            return False  # uninstalled meanwhile: a launcher would bring its folder back
        if settings is not None:
            dep["settings"] = normalize_settings(settings, keep_defaults=True)

        base = dep.get("base", os.path.join(ANCHOR_DIR, package_name))
        anchor = dep.get("anchor", base)
        is_vr = bool(dep.get("is_vr", True))
        analysed = TuningManager._ensure_analysis(dep)
        effective = TuningManager.effective_settings(dep)

        if TuningManager.writes_launcher(dep):
            LeptonInstaller.set_flatscreen(os.path.join(base, "lepton-app"), (not is_vr) or effective["text_input"])
            if is_vr:
                steamvr_settings.write_rate(base, TuningManager.display_rate(effective, dep))
            LeptonInstaller.write_launcher(
                anchor=anchor, base=base, package_name=package_name, title=dep.get("title", package_name),
                appid=dep.get("appid", 0), env=TuningManager.launch_env(effective, is_vr),
                hide_dashboard=is_vr,
            )

        previous = [k for k in dep.get("framebridge_keys", []) if k in FRAMEBRIDGE_KEYS]
        conf = TuningManager.framebridge_values(effective, dep.get("hand_tracking", "none")) if is_vr else {}
        # In a game FrameLoad installed all of these keys are its own, also those it did not note: v1.2 and v1.3 wrote
        # some, and a restored backup brings framebridge.conf back as it was. FramePort's stay in a game of its own.
        ours = FRAMEBRIDGE_KEYS if dep.get("installed_by", "frameload") == "frameload" else previous
        stale = [k for k in ours if k not in conf]
        files_dir = os.path.join(base, "lepton-data/external/Android/data", package_name, "files")
        try:
            _update_conf(os.path.join(base, "settings.conf"), conf, stale)
            conf_path = os.path.join(files_dir, "framebridge.conf")
            if fsutil.leads_out(conf_path, base):
                raise OSError("its framebridge.conf is a link that leads out of the game's data folder")
            _update_conf(conf_path, conf, stale)
        except OSError as e:
            print(f"[FrameLoad] Could not write FrameBridge settings for {package_name}: {e}")

        if analysed or sorted(conf) != sorted(previous) or settings is not None:
            dep["framebridge_keys"] = sorted(conf)

            def keep(now: Dict[str, Any]) -> None:
                TuningManager._keep_analysis(now, dep)
                now["framebridge_keys"] = dep["framebridge_keys"]
                if settings is not None:
                    now["settings"] = dep["settings"]
            try:
                TuningManager.update_dep(package_name, keep)
            except OSError:
                pass
        return True

    @staticmethod
    def apply_preset(package_name: str, preset_name: str) -> Dict[str, Any]:
        """Sets a preset's own settings and keeps the others, so presets combine. Like any saved value, a
        preset value equal to the default is not stored: the game keeps following the defaults for it."""
        preset = PRESETS.get(preset_name)
        if not preset:
            raise ValueError(f"Unknown preset: {preset_name}")
        return TuningManager.save_game_tuning(package_name, preset["settings"])

    @staticmethod
    def batch_apply(preset_name: str, package_names: Optional[List[str]] = None) -> Dict[str, Any]:
        """Applies a preset to the given games, or to every installed Quest game."""
        if preset_name not in PRESETS:
            raise ValueError(f"Unknown preset: {preset_name}")
        if package_names is None:
            package_names = [g["package"] for g in InstalledManager.list_installed() if g.get("kind") == "quest"]

        results = []
        for pkg in package_names:
            try:
                TuningManager.apply_preset(pkg, preset_name)
                results.append({"package": pkg, "success": True})
            except Exception as e:
                results.append({"package": pkg, "success": False, "error": str(e)})
        return {
            "preset": preset_name,
            "applied_count": sum(1 for r in results if r["success"]),
            "total": len(package_names),
            "details": results,
        }
