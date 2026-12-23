# install.sh, run.sh and updates

The whole text of items 4.1 and 5.4 (sections 4 and 5) in [AGENTS.md](../../AGENTS.md), which has only the rules nobody may break.
"Item" with a number means an item of that section. Change both when a rule changes.

## 4.1. The server without a systemd user bus

**Autostart Fallback:** In `install.sh`, if `systemctl --user` fails to connect, configure `~/.config/autostart/frameload.desktop` and start the daemon directly using `run.sh --daemon`.

That server appends to `FRAMELOAD_DIR/server.log` (over 2 MB it becomes `server.log.1`), which System > FrameLoad Log reads when the running server is not the service's (`applog.SERVER_LOG`).

`run.sh --kill` stops the service and the server run.sh started itself: the pid in `frameload.pid` counts only while its command line is `-m frameload.cli serve` (the file outlives a reboot).

The server takes its port before it does anything else and ends with status 69 (`server.PORT_IN_USE`) when it is taken; the unit's `RestartPreventExitStatus` keeps systemd from trying again. `run.sh` waits up to 20 s for a service that is starting instead of starting a second server beside it.

## 5.4. Installing and updating from a terminal

**From a terminal:** `install.sh` read from a pipe, or run outside FrameLoad's folder, updates the install in `FRAMELOAD_INSTALL_DIR` first: `git pull --ff-only origin main` with `.git` (on failure show git's message and stop, never stash), else the latest release, checked against `SHA256SUMS`. A folder is FrameLoad's only by FrameLoad's own files (`is_frameload`); any other folder that is not empty is refused.

Everything new, a first git checkout included, is made ready in `.frameload-update.XXXXXX` inside the folder and then moved in, the program first and `.git` last; an old item stays in that folder's `old/` until the new one is in place, so the next run finishes what a power cut stopped (`put_back`). One update at a time: it holds `flock` on the install folder, as `UpdateManager.perform_app_update` does. `frameload-installer.sh` only hands its archive over (`FRAMELOAD_RELEASE_ARCHIVE`) and runs the `install.sh` inside it, so its files are made ready the same way; a git install it updates with git. git replaces files one by one, so both updaters refuse a git update with less than 50 MB free.

Then it restarts the server (`run.sh --kill`, then the service or `run.sh --daemon`), except with `--no-restart` / `--update`, while a game or app runs (`guard.open_apps`, which also finds what holds no launch lock) or while the server moves a game (GET `/api/storage/moves`): then it must say that the old version keeps running and how to restart it. It never asks questions (a pipe has no stdin) and ends with exit 1 and no success message when nothing was installed or the wrong version runs; it reads that from `version` in GET `/api/config`, which is not a setting and never goes into config.json. `tests/test_install_script.py` runs the scripts with stand-ins for curl, systemctl and git's remote.
