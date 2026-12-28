"""Automatic quality: each game's resolution scale and refresh rate follow what it managed last time.

After a session (sessions._store) FrameLoad looks at FrameBridge's pacing lines (frames per second, every 5 s)
against the rate the game ran at, and at the game's own share of the graphics processor (guard.py, DRM fdinfo):

* steady at its rate with the GPU busy less than HEADROOM of the time: one step sharper (+0.1, up to MAX_SCALE).
  A game that was capped to 72 Hz first gets its own rate back, after RATE_BACK_AFTER such sessions (twice as many
  each time it was capped again);
* more than SLOW_SHARE of the windows under 90 % of its rate (FramePort's "slow-frames" rule): the extra resolution
  FrameLoad gave it goes back one step. When it was slow SLOW_SESSIONS times in a row, not just on one bad evening:
  the refresh rate to 72 Hz, then below 1.0x (MIN_SCALE), that only while the GPU is what holds it up. Back up from
  there it goes like the rate: after RATE_BACK_AFTER steady sessions, twice as many each time it had to go down again;
* a GPU hang, crash or frozen picture after FrameLoad raised the scale: back to 1.0x.

A step that went wrong is not taken again (`ceiling`). A new version of the game or a new port writes the record
afresh and so forgets all this; Restore recommended settings does it by hand.

Only for VR games FrameLoad ported (FrameBridge reads the scale) and only for settings the player has not set, for
the game or, the resolution, for all games under System. The result lives on the game (deployment.json
`auto_quality`: scale, rate_cap, ceiling, note, and the counts slow, steady, caps, drops) and sits under its own settings in
TuningManager.inherited_settings / display_rate. System > Automatic quality switches it off.
"""
from __future__ import annotations

import re
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

from ..config import Config
from ..system.steamvr_settings import PANEL_RATES

PACING_RE = re.compile(r"FrameBridge: pacing: ([0-9.]+) fps")
STEP = 0.1
MAX_SCALE = 1.3
MIN_SCALE = 0.8
HEADROOM = 0.55
SLOW_SHARE = 0.3
SLOW_FACTOR = 0.9
MIN_WINDOWS = 18  # 18 pacing windows of 5 s after the first two: 1.5 minutes of play
CAPPED_RATE = 72
SLOW_SESSIONS = 2
RATE_BACK_AFTER = 3
# Above this the GPU holds a slow game up. Not higher: one that misses every second refresh waits for the next, so
# 13 ms of work a frame at 45 of 90 Hz are only 58 %.
GPU_LIMITED = 0.5
NORMAL_ENDS = ("quit", "stopped_player", "stopped_frameload", "closed_by_steam")
BAD_ENDS = ("gpu_hang", "crashed", "guard_frozen")


def enabled() -> bool:
    return bool(Config.get().raw.get("auto_quality", {}).get("enabled", True))


def set_enabled(on: bool) -> Dict[str, Any]:
    with Config.lock:
        cfg = Config.get()
        cfg["auto_quality"] = {**cfg.raw.get("auto_quality", {}), "enabled": bool(on)}
    return {"enabled": enabled()}


def _players_scale() -> bool:
    """Whether the player chose a resolution for all games under System: then it is theirs, sharper or saving."""
    from .tuning import DEFAULTS, TuningManager
    return TuningManager.get_global_tuning().get("scale", DEFAULTS["scale"]) != DEFAULTS["scale"]


def applied(dep: Dict[str, Any]) -> Dict[str, Any]:
    """The settings automatic quality gives this game now ({} when switched off or nothing learnt)."""
    auto = dep.get("auto_quality") or {}
    if not enabled() or not isinstance(auto, dict) or _players_scale():
        return {}
    return {"scale": float(auto["scale"])} if auto.get("scale") and float(auto["scale"]) != 1.0 else {}


def shown(dep: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """What a game's settings tell about it: nothing while it is off, and whose resolution counts."""
    auto = dep.get("auto_quality")
    if not enabled() or not isinstance(auto, dict):
        return None
    if _players_scale() and "resolution" in str(auto.get("note")):
        return {**auto, "scale": None, "note": f"{auto['note']} (the resolution you chose for all games under System wins)"}
    return auto


def rate_cap(dep: Dict[str, Any]) -> int:
    auto = dep.get("auto_quality") or {}
    return int(auto.get("rate_cap") or 0) if enabled() and isinstance(auto, dict) else 0


def pacing(lines: Iterable[str]) -> List[float]:
    return [float(m.group(1)) for m in map(PACING_RE.search, lines) if m]


def judge(fps: List[float]) -> Optional[Tuple[int, float]]:
    """(the rate the game ran at, share of its windows under 90 % of it), None with too little to judge. The
    first two windows (loading) are left out; the rate is the panel rate at or above the 90th percentile."""
    steady = fps[2:]
    if len(steady) < MIN_WINDOWS:
        return None
    p90 = sorted(steady)[int(0.9 * (len(steady) - 1))]
    target = min((r for r in PANEL_RATES if r >= p90 - 1.5), default=PANEL_RATES[-1])
    slow = sum(1 for v in steady if v < target * SLOW_FACTOR) / len(steady)
    return target, slow


def half_rate(fps: List[float], asked_rate: int) -> int:
    """The rate of the panel when a game drew evenly at half of it (36 of 72), else 0. It does that on purpose, with
    space warp, or because each of its frames just misses a refresh."""
    steady = sorted(fps[2:])
    p90 = steady[int(0.9 * (len(steady) - 1))]
    if sum(1 for v in steady if v < p90 * SLOW_FACTOR) > SLOW_SHARE * len(steady):
        return 0
    return next((r for r in ((72, asked_rate) if asked_rate else (72, 90, 120)) if abs(p90 - r / 2) <= 1.5), 0)


def _back_after(times: Any) -> int:
    """How many steady sessions in a row undo a step down that was taken this many times: 3, 6, 12, then 24."""
    return RATE_BACK_AFTER * 2 ** min(max(0, int(times) - 1), 3)


def decide(current: Dict[str, Any], fps: List[float], gpu_p80: Optional[float], outcome: str,
           own: Iterable[str], asked_rate: int) -> Tuple[Dict[str, Any], str]:
    """The next auto_quality for a game and why ("" when no setting changes; the counts in it may)."""
    own = set(own)
    scale = float(current.get("scale") or 1.0)
    cap = int(current.get("rate_cap") or 0)
    lower = {"scale": round(max(1.0, scale - STEP), 2), "ceiling": round(max(1.0, scale - STEP), 2)}
    if outcome in BAD_ENDS and scale > 1.0 and "scale" not in own:
        why = "back to 1.0x resolution after the session ended badly ({0})"
        return {**current, **lower, "scale": 1.0}, why.format(outcome)
    verdict = judge(fps)
    if not verdict or outcome not in NORMAL_ENDS + BAD_ENDS:
        return current, ""
    target, slow = verdict
    if slow > SLOW_SHARE:
        half = half_rate(fps, asked_rate)
        target = half or target
        current = {**current, "slow": int(current.get("slow") or 0) + 1, "steady": 0}
        if "scale" not in own and scale > 1.0:
            return {**current, **lower}, f"{slow:.0%} of the time under {target} Hz: resolution down to {lower['scale']:.1f}x"
        limited = gpu_p80 is not None and gpu_p80 > GPU_LIMITED
        if current["slow"] < SLOW_SESSIONS or (half and not limited):
            return current, ""
        if "refresh_rate" not in own and target > CAPPED_RATE and (asked_rate or target) > CAPPED_RATE and not cap:
            return {**current, "rate_cap": CAPPED_RATE, "caps": int(current.get("caps") or 0) + 1}, \
                f"{slow:.0%} of the time under {target} Hz: {CAPPED_RATE} Hz from its next start"
        if "scale" not in own and limited and scale > MIN_SCALE:
            new = round(max(MIN_SCALE, scale - STEP), 2)
            return {**current, "scale": new, "drops": int(current.get("drops") or 0) + 1}, \
                f"{slow:.0%} of the time under {target} Hz: resolution down to {new:.1f}x"
        return current, ""
    if current.get("slow"):
        current = {**current, "slow": 0}
    if outcome not in NORMAL_ENDS or gpu_p80 is None or gpu_p80 >= HEADROOM:
        return current, ""
    steady = int(current.get("steady") or 0) + 1
    if cap and "refresh_rate" not in own and (scale >= 1.0 or "scale" in own):
        if steady < _back_after(current.get("caps") or 1):
            return {**current, "steady": steady}, ""
        why = "steady at {0} Hz with the GPU busy {1} of the time: its own refresh rate again"
        return {**current, "rate_cap": 0, "steady": 0}, why.format(target, f"{gpu_p80:.0%}")
    if "scale" not in own and scale < min(MAX_SCALE, float(current.get("ceiling") or MAX_SCALE)):
        if scale < 1.0 and current.get("drops"):  # it was too slow at the next step: not at every good evening again
            if steady < _back_after(current["drops"]):
                return {**current, "steady": steady}, ""
            current = {**current, "steady": 0}
        new = round(min(MAX_SCALE, scale + STEP), 2)
        why = "steady at {0} Hz with the GPU busy {1} of the time: resolution up to {2}x"
        return {**current, "scale": new}, why.format(target, f"{gpu_p80:.0%}", f"{new:.1f}")
    return current, ""


def adjust(pkg: str, dep: Dict[str, Any], lines: List[str], gpu_p80: Optional[float], outcome: str,
           asked_rate: int = 0) -> str:
    """After a session: steps the game's automatic quality and rewrites its launcher. Returns why, or ""."""
    from .tuning import LEPTON_KINDS, TuningManager, normalize_settings

    if not enabled() or not dep.get("is_vr", True) or not dep.get("framebridge") \
            or dep.get("kind", "quest") not in LEPTON_KINDS or dep.get("installed_by", "frameload") != "frameload":
        return ""
    fps, why = pacing(lines), ""

    def step(game: Dict[str, Any]) -> None:
        nonlocal why
        current = game.get("auto_quality") if isinstance(game.get("auto_quality"), dict) else {}
        own = [*normalize_settings(game.get("settings", {}), keep_defaults=True), *(["scale"] if _players_scale() else [])]
        new, why = decide(current, fps, gpu_p80, outcome, own, asked_rate)
        if why:
            new = {**new, "note": why, "time": int(time.time())}
        if new:
            game["auto_quality"] = new
    try:
        TuningManager.update_dep(pkg, step)
        if why:
            TuningManager.apply_tuning_to_game(pkg)
            print(f"[FrameLoad] Automatic quality for {pkg}: {why}")
    except Exception as e:
        print(f"[FrameLoad] Could not change the automatic quality of {pkg}: {e}")
        return ""
    return why
