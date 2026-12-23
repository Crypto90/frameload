# Freeze guard

The whole text of item 21 of section 4a in [AGENTS.md](../../AGENTS.md), which has only the rules nobody may break.
"Item" with a number means an item of that section. Change both when a rule changes.

## 21. Freeze guard

**Freeze guard.** Running games are found through `/proc/locks` (the flock launch.sh holds on `.launch.lock`); reading it takes no lock, so it can never make a launch think its game is already starting. Do not probe that lock with flock. Only installs, moves and restores take it on purpose (`placing.launch_lock`, items 40 and 43); running_games() knows them by the process that holds the game's change lock too.

Three independent switches (`guard.enabled` = memory watchdog, `memory_limit`, `stop_frozen`), all on by default: memory is limited with `podman update --memory` (RAM minus 2.5 GB) a few seconds into a session, in a thread beside the tick (`_limit`: podman can take half a minute when memory is short); the watchdog stops games on PSI `full avg10` >= 20 % for 3 samples or < 3 % RAM available with swap full: this check comes before everything in a tick that asks podman, and ends the game first (`kill_cgroup()`: 1 into `cgroup.kill` of the container's cgroup, which is looked up once when the session starts; only a path with `/libpod-`, never Steam's own cgroup), else through `podman kill`, without copying logs or asking anything before (never put anything in front of that); a VR game whose picture froze for `frozen_seconds` (15/30/60/120, default 30, `snap_frozen_seconds()`) is stopped, or only reported with `stop_frozen` off.

Frames are FrameBridge's `pacing:` lines (every 5 s, `%.1f fps`) and `focus: lost / back after / session ending` lines; launch.log is read at most 1 MiB per tick, from its end when more is waiting. Ages use `time.monotonic()`, and a gap of more than 10 s between ticks (suspend) restarts every game's wait.

Only at the limit does the guard look further: the headset in standby (vrserver.txt `[CCVTrackedHmdDriver] in State...`, written only when it changes, so `HmdLog` follows the file from tick to tick; no state found = unknown = awake; when it wakes, every game gets the full wait again, `_wait_again`), a background game (up to `FOCUS_WAIT_MAX` 120 s: a frozen game never logs "back"), the Steam menu open (`steam_ui.dashboard_visible()`, read-only) all wait, and standby or the menu restart the full wait once they end.

A game whose own GPU time (`perf.app_pids/render_fds/gpu_time_ns`, DRM fdinfo `drm-engine-gpu`) is >= 5 % over the limit keeps running (one "info" event); unreadable GPU time is no veto. A game that still loads (`perf.work_done`: it reads at least 512 KB/s from the drive, or its main thread uses 25 % of a core, over the last 10 s) is waited for up to `LOADING_WAIT_MAX` 120 s; other threads do not count, sound goes on in a hung game. VR games without FrameBridge are judged by GPU time alone (drawing after 3 ticks >= 5 %, frozen after < 1 % for the limit) and only stopped when the headset is known awake and the Steam menu known closed. 2D apps are never judged.

`stop()`'s result decides the message. `GameLauncher.running_containers(strict=True)` raises when podman does not answer: then the launch lock tells whether the game runs, the kernel ends its container, and what cannot be confirmed is an error, never "stopped". Once podman has hung, do not ask it again in the same stop (each question costs 15 to 30 s). The library's `is_running` and `placing._runs` ask `GameLauncher.launcher_runs()` then: the launch lock, and because FramePort's launchers take none, the game's own process (`perf.app_runs`), so that a podman that is broken for good does not keep a game as it is. launch.sh's own `podman kill` has a time limit, because it holds the lock meanwhile. Logs and threads are copied before a stop only while memory is not short (`perf.memory_tight`).

Settings version 2 (`SETTINGS_VERSION`) drops the `stop_frozen`/`frozen_seconds` saved by v1.3.5-1.3.7 once.

Every tick also hands ended sessions to `sessions.finalize` (in a thread, whatever the switches say) and every 30 s runs `sessions.sweep`.
