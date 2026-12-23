# Steam artwork and shortcuts

The whole text of item 19 of section 4a in [AGENTS.md](../../AGENTS.md), which has only the rules nobody may break.
"Item" with a number means an item of that section. Change both when a rule changes.

## 19. Steam artwork pipeline and shortcuts.vdf

**Steam artwork pipeline.** At install the APK's launcher icon is extracted (`artwork.extract_apk_icon`), downloaded pictures are kept, and missing slots get a plain placeholder; `artwork.json` records each slot's source. A cover is looked for on GitHub (config `artwork.look_online`, System > Game Covers) also when the poster is only `generated` or `composed`; only a 404 counts as "there is none" (`.miss`, a week). The dashboard (`composeArtwork` in app.js) draws placeholders on a canvas and POSTs them to `/api/installed/artwork/<pkg>`; the server writes them and calls `shortcuts.refresh_grid_artwork()`, which uses the appid stored in each user's shortcut. Never compute grid file names from the title. The icon slot is the APK's launcher icon whenever `artwork.apk_icon_kind()` is "full" (a cover is copied into it otherwise; an adaptive icon's foreground layer alone is drawn over the app's colours; old cover copies and WebP icons are redrawn, see `icon_redraw()`), and shortcuts point at `artwork.steam_icon()`, never at a hard-coded `icon.png`.

`shortcuts.register_frameload()` (install.sh, its updates, and `steam_session.resync_shortcuts()` for Restart Steam Now / `frameload sync-shortcuts`) writes FrameLoad's own shortcut only for Steam users whose list lacks a working one, and never renames it or replaces its pictures. Moving a game moves its shortcut (`shortcuts.move_shortcut`), keeping its appid.

**`shortcuts.change_list()` is the only writer of shortcuts.vdf**: one lock for all processes, a list that cannot be written again byte for byte counts as damaged and stays untouched (the other accounts go on), an empty file is not an empty list, and the file is read again when Steam wrote it meanwhile.

Of a tile that exists `upsert_shortcut` changes only Exe, StartDir and OpenVR; its name only while it is one FrameLoad gave it (`steam_session.titles_of`, or the id still fits the name), its icon only while it lies in the game's artwork folder. Steam writes fields in another case (`AppName`): use `_get`/`_field`.

Grid pictures are replaced only when they are FrameLoad's (checksums in `steam_pictures.json`); never delete `<appid>.json`. A running Steam writes its own old list back when it exits: moves and removals are therefore written down under `GONE` in `steam_shortcuts.json` (a move before it changes the tile: what an earlier move the other way noted would undo it after a crash) and applied while Steam is stopped (`steam_session.settle`, `resync_shortcuts`) until a later start of Steam has read a list without the old tile. Never remove a tile only because its launcher is missing: its card may be out. `tests/test_steam_library.py` holds these rules.
