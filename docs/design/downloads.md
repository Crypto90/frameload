# The VR game mirror and downloads

The whole text of items 37, 38 and 39 of section 4a in [AGENTS.md](../../AGENTS.md), which has only the rules nobody may break.
"Item" with a number means an item of that section. Change both when a rule changes.

## 37. The VR game mirror is opt-in

**The VR game mirror is opt-in (the owner's choice).** `config.mirror_enabled()` is the one switch (config `mirrors.enabled`: `None` = never chosen = off, except where `custom_mirrors` shows a config applied before the switch existed).

Every piece of code that contacts a mirror host asks it first: `VrpMirror` (no address and no games while off; `_show()` also refuses a list that a sync still running brings in, and that sync's rclone is ended), the downloader, the cover lookup in `artwork._fetch_cover_art` (a cover request names the player's game), `frameload sync`.

Only someone at the headset turns it on: the switch in System > Mirror Manager (`POST /api/mirrors/enabled`) or applying a mirror config, whose address follows the rule for added app sources (`parse_repo_url`, `check_public_host`: https, a public host); a config applied before that rule keeps working. Every paired device may turn it off. Never enable it from an update, a migration, a link or a default, and removing a config turns it off instead of falling back to the bundled mirror.

Turning it off or removing the config always works for the running program, also when config.json cannot be written (`Config.hold`, item 41): the answer then has `saved: false` and says that it is on again after a restart until there is room. Turning it on fails when it cannot be saved. A player's own config (`config.has_own_mirror()`) is the only address used: no fallback to the default mirror or `vrpirates.wiki`. No `frameload://` link does anything with the mirror. `tests/test_mirror_opt_in.py` holds these rules.

## 38. Nothing a mirror sends decides a path

**Nothing a mirror sends decides a path.** Downloads and unpacked releases live in `downloader.task_folder(root, task.folder)` below `CACHE_DIR` and `DATA_DIR/releases` (`task.folder`, never `task.id`: a mirror's list decides its ids, so its downloads get names no other download can have); never build a path from `release_name`, `name`, an id or a file name of a list or an HTTP answer, and call `task_folder()` again before every delete. `extractor.extract_archive` takes `.7z`/`.7z.NNN` (and `.zip`) only, refuses 7z archives with links and drops links from the result; do not unpack mirror files any other way. A sync unpacks in a temporary folder and `VrpMirror._take_meta` copies out the list, covers and notes only. Never pass `--no-check-certificate`. `tests/test_downloads.py` holds these rules; its crafted names must not be able to leave the test's temp folder.

## 39. Download states

**Download states.** `task.status` alone says what is queued (no separate queue), so change it only under `Downloader._lock`; the worker moves on with `_advance()`, which fails once the player paused or canceled. `waiting` means no connection: the worker tries again by itself (`RETRY_LATER`) and others go ahead. It is for app sources and install links only; the VR game mirror keeps `QUICK_TRIES` attempts per file, and a file it ends early (`CutShort`) is a failed download, neither continued nor unpacked (on purpose: patience is for app sources).

An install that has begun cannot be canceled, so a task becomes `installing` only in `_try_install`, once it holds the game's change lock and the game does not run. A new state must be added to `ACTIVE_STATES`, `power.busy_reason`, `_remember`/`_restored` and app.js (`downloadState`, `downloadActions`, `renderDownloadsDrawer`).

**The list survives a restart** in `DATA_DIR/downloads.json`, which only the server writes (`Downloader.restore()` in `run_server`): call `_remember()` with the lock held after a change of `status` the next start has to know. App sources and install links go on by themselves; mirror games come back `paused` only, and not at all while the mirror is off; `installing` comes back `paused`, finished and canceled ones never. The partial file of an app is named after the catalog's checksum (`_partial`), so two versions never share one.
