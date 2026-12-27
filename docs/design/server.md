# The server, who may use it, and the settings

The whole text of items 12, 41 and 44 of section 4a in [AGENTS.md](../../AGENTS.md), which has only the rules nobody may break.
"Item" with a number means an item of that section. Change both when a rule changes.

## 12. Only loopback is trusted

**Only loopback is trusted.** Any other client must hold a paired session (`system/access.py`). New API routes inherit this from `do_GET`/`do_POST`; do not add routes that bypass `authorized()`. A paired device has full control (both pairing screens say so), but only the headset (`client_is_local()`) changes app sources and trusted host names, lets devices in and out, and turns the VR game mirror on or gives it a config.

Wrong pairing codes count per address (`MAX_ATTEMPTS`; `MAX_ATTEMPTS_ALL` withdraws the code), a session ends after `SESSION_DAYS` without use, and a record without `last_seen` (paired up to v1.6.1) starts its time at the next write. Both pairing screens say that the connection is plain http. On the device that stands above the field for the code, because the sixth digit connects it. A name that is offered as an address (`access.easy_name`) has to be one `is_trusted_host` takes: both ask `access.local_name()`, which is the name the headset has now, without the network's domain.

There is no route that writes config.json as a whole, and `porting.frameport_command` is only set by hand in the file: never add either. A POST body that cannot be read answers 400, never counts as `{}`; a POST that acts on one game belongs under `/api/installed/` or in `ONE_GAME_ROUTES`, so `require_package()` refuses it without a package.

## 41. Settings (config.py)

**Settings (config.py).** Change them `with Config.lock:` and save in the same block. `Config.get()["section"] = value` takes the lock and saves by itself, but a value made from the old one needs the block around both.

`Config.save()` replaces config.json in one step and keeps `config.json.bak`; when it fails it puts the settings back and raises `SettingsNotSaved`, whose text is for the player: let it pass (`answer()` in server.py turns it into a 507), never catch it as success. Only for what has to go off on a full drive too (the VR game mirror, sharing compatibility reports, First Steps) there is `Config.hold(section, ...)`: the values stay for the running program, over `load()` and failed saves, until a save works; the server tries that every 10 seconds (`save_held`). A new section needs an entry in `DEFAULT_CONFIG`, which also gives its type. Lock order: a module's own lock first, then `Config.lock`. `tests/test_settings_file.py` holds these rules.

## 44. What the server answers (server.py)

**What the server answers (server.py).** Routes live in `handle_get` / `handle_post`; `answer()` around them logs an error of ours and answers 500 JSON, so never let a route end without an answer and never catch only to hide. Send with `send_json`, `send_text`, `send_body` (in pieces of `SEND_BYTES`: a socket timeout counts for one whole `sendall`, so one large write would cut slow phones off) or, for pages and files, `serve_file` / `send_checked` (ETag, 304). `end_headers` adds the headers every answer needs (nosniff, not in a frame, `Connection: close`).

A connection ends after `REQUEST_TIMEOUT` without traffic (`UPLOAD_TIMEOUT` for uploads, `VIEWER_TIMEOUT` for Live View), and other devices get at most `MAX_CONNECTIONS` at once, `MAX_CONNECTIONS_PER_DEVICE` each; the headset is never refused. `request_allowed()` checks Host, Origin and Sec-Fetch-Site for GETs too, because some of them do work; 0.0.0.0 is no trusted host, because browsers send no Sec-Fetch-Site to it, and `Cross-Origin-Resource-Policy` keeps other pages from loading pictures. Paths, ids and addresses in a POST body have to be text (`TEXT_FIELDS`): Python takes a number for one of the program's open files and closes it. HEAD works for pages and files only (405 under `/api/`). The port is `config.server_port()` (FRAMELOAD_PORT, else 5050, as in run.sh), not a setting. `frameload` commands that change a setting ask the running server (`cli.ask_server`) and write config.json only when there is none. `tests/test_server_answers.py` and `tests/test_cli.py` hold these rules.
