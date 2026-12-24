# Saves, moves, backups and uninstalling

The whole text of items 23 and 43 of section 4a in [AGENTS.md](../../AGENTS.md), which has only the rules nobody may break.
"Item" with a number means an item of that section. Change both when a rule changes.

## 23. Uninstalling FrameLoad

**Uninstalling.** Every way to remove FrameLoad ends in `Uninstaller.uninstall_frameload_app` (uninstall.sh calls it from a temp copy of the package, by function, so it also works with older installs). The dashboard runs it inside `frameload.service`, and stopping that service kills the process: it passes `stop_service_last=True` (the service is only disabled), answers with the summary, whose `details` the page shows, and then ends itself with `Uninstaller.stop_own_service()`. FrameLoad's own Steam shortcut is found with `shortcuts.is_frameload_itself()`, never by a substring: games live in `quest-frame` folders that may sit on a drive named FrameLoad.

The signing keys of ported games are copied to `~/Documents/FrameLoad-signing-keys` before any data is deleted, and kept in place when that copy fails. With `purge_games`, every folder in every library folder goes through `Uninstaller._uninstall` (`_uninstall_library`); what could not be backed up, or is being changed by something else, stays and is named in `details`. These rules hold for the uninstaller of v1.3.7 and later; with an older install, uninstall.sh only fixes the shortcut matching.

## 43. Saves come first

**Saves come first.** Everything that moves, uninstalls, backs up or restores a game holds `fsutil.game_change(package, "moved")` (one change per game, across threads and processes; `GameBusy` = HTTP 409) and reads the record inside it. `installed.read_record()` is the only reader of deployment.json for the library: the folder and drive are where the file was found, never what it says (`base` changes only when it equalled the stored `anchor`: FramePort keeps `base` on a card), the package must name the folder, and texts are strings.

`moved_from` in a record means its drive came back under another path: keep that key when writing the record; `StorageManager.repair_returned_games()` (server start, a change of the drives, never per request, never while the game runs) corrects the launcher, shortcut and record and removes it.

Copies in a library folder start with a dot (`.moving-<pkg>~<id>`, which the server's start deletes while the game itself is there (`get_game`, not `away`): else it may be all that is left; `.moved-<pkg>~<id>`, which only the game's next move or its uninstall does); `.removing-<pkg>~<id>` is a game whose uninstall has begun (`Uninstaller.finish_uninstalls` goes on with it at the server's start). `.kept-<pkg>~<id>` is a folder that only looks like the rest of an unfinished move (`installed.is_a_rest`, a guess): nothing may ever delete it, the player is told where it is.

**Which folder is the game** when several drives have one is decided in `installed.pick_game()` only (behind `get_game`, `list_installed` and `placing.installed_places`): the folder its record names, else the one played last; a copy or an unfinished move, whose record names another folder that is still there (`moved_from`), never wins, unless that folder is only the rest of a move v1.6.0 did not finish (`is_a_rest`). Never take the first folder found.

`away(dep)` means that only a copy is on the internal storage and its card is out: nothing is started from it or saved into it (`require_drive`), and it takes over no shortcut. An action that needs the launcher and the shortcut to be right calls `StorageManager.ready_game()`.

A move holds the game's launch lock, compares both folders inside the container namespace (`fsutil.tree_files`: this user cannot see an app's private saves), and the original goes only after `fsutil.drive_writes` said that the copy is on the drive; it has no time limit, only one for standing still. A setting can be saved during a whole move: `fsutil.move_tree(live=, hold=)` compares the files that are written meanwhile once more under `tuning.record_lock`, and `_settle_move`/`_repair` write only where the game is into the record that is on the drive then.

A backup is written as `.part`, read back to its end (`backup.read_archive`; tarfile alone accepts a cut archive, and tar's exit status 2 means a full drive or one unreadable file), then renamed.

A restore (`restore_tree.py`: plan, build, swap) backs up the present state first (files that cannot be read do not stop it: what the swap replaced stays in `lepton-data/old-saves~<id>` then, and `warning` names it), puts the new state together beside it and changes places by renames, which are undone after a crash (`finish_restores`): the game's own two folders are exactly the backup's afterwards, elsewhere in the shared storage nothing is taken away. A backup of v1.3.1 or older holds `external/` only, packed outside the container namespace: it says nothing about the private saves, so those stay, and `restore_tree.entries` translates its owners (`SaveBackupManager.name_old_backups` gives the ones named after an APK file their package's name). File names are taken as they are: games make files with a backslash in their name. Links are stored and restored as they are; one that leads out of the game's data and Android's folders (`leads_out`) is left out, and the backup says so when it is made. `NoSaveData` means lepton-data is there and empty; a missing lepton-data is an error.

Uninstalling deletes `<library folder>/<package>` only, one folder per call (`device_id`: the one on that drive, which the Storage tab sends) and of a linked folder only the link; `warning` says what is left. Its calls of podman have a time limit: when podman hangs, a game that runs, or whose launcher cannot tell, stays installed. `tests/test_saves.py` holds these rules.
