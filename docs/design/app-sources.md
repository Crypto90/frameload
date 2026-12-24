# 2D app sources

The whole text of item 26 of section 4a in [AGENTS.md](../../AGENTS.md), which has only the rules nobody may break.
"Item" with a number means an item of that section. Change both when a rule changes.

## 26. 2D app sources

**2D app sources.** Every source is an F-Droid repository. Only `index-v1.jar` is read (`repo_index.read_index_v1`; a v2 reader would sit beside it), and only after `verify_index_jar` has checked its JAR signature against the source's key: pinned in `app_sources.BUILTIN_SOURCES`, or stored in config `app_sources.custom` when a repository is added (the user's fingerprint, or the one the check saw). Never parse an unverified index, and keep the declared-size caps, the `repo.timestamp` rollback check and, for added repositories, https only and public addresses only (`check_public_host` when added and `_public_create_connection` on every connection, redirects and APK downloads included: 127.0.0.1:8080 is Steam's CEF debugger; the server fetches no pictures from them). Sync is manual and one source at a time (`_SYNC_LOCK`; F-Droid's index takes about 250 MB while it is parsed); there is no background sync, and one added later must skip while the freeze guard sees a running game.

`deployment.json` `origin` says where an app came from (`app_origin()`; `{"source": "file"}` for files and `{"source": "link"}` for install links; older 2D installs without one count as F-Droid). Updates come only from the origin source and only when the listed `signer` matches or is unknown; switching sources needs the same key (`switch_refusal`). `install_quest_game(expected_package=…)` refuses an APK whose package differs from the catalog's before anything is copied, and the downloader refuses a second task for a package that has one running. F-Droid entry ids stay md5(package); other sources use md5(`<source>/<package>`). Adding, removing and hiding sources is allowed only at the headset (`handle_app_sources`, like pairing codes).
