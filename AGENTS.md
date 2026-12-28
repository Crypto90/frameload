# AGENTS.md — FrameLoad Knowledge Base & Guidelines

> **Project:** FrameLoad  
> **Repository:** [https://github.com/Crypto90/frameload.git](https://github.com/Crypto90/frameload.git)  
> **Primary Target:** Valve Steam Frame (Galileo / Roy) running SteamOS (Linux ARM64 / aarch64)  
> **Runtime Environment:** Valve Lepton (Android Container Runtime), Proton ARM64 (FEX-Emu), Monado/SteamVR Native OpenXR

> **How to use this file:** the long items below give only the rules nobody may break. **Whoever changes such an area reads the file its item links to first** (`docs/design/`, → at its end): the whole rules, their reasons and what was measured on the headset are there. Change both when a rule changes. `tests/test_agents_map.py` checks the file map, the links and the numbers.

---

## 🎯 1. Project Mission & Core Principles

FrameLoad is an **all-in-one, 100% on-device VR sideloading engine, mirror catalog browser, and game manager** engineered specifically for the Valve Steam Frame standalone VR headset.

- **Zero-PC Requirement:** Operates entirely inside the headset. No companion PC, Android phone, sidecar daemon, or USB tethering is required.
- **Pure Native Python & Web Stack:** The backend uses the Python standard library only (3.11 or newer). The web UI is plain HTML, CSS and JavaScript without a build step, in six looks, with gamepad/controller navigation.
- **Port:** The web dashboard runs on port `5050` (`http://127.0.0.1:5050` or `http://<frame-ip>:5050`).

---

## 🔢 2. Versioning & Release Rules (CRITICAL)

Agents working on this repository **MUST** strictly follow this release versioning rule:

1. **Step Increment Rule:**
   - **ONLY** increment versions by `0.0.1`.
   - Progression: `1.0.0` → `1.0.1` → `1.0.2` → ... → `1.0.9` → **`1.1.0`**.
   - **NEVER** jump directly by `0.1.0` (e.g., from `1.0.0` directly to `1.1.0`). Jump to `0.1.0` only after `0.0.9`.
2. **Version Synchronization:**
   - When bumping a version, update **all** of the following:
     - `frameload/__init__.py` (`__version__ = "X.Y.Z"`)
     - (`setup.py` reads the version from `frameload/__init__.py`: nothing to change there)
     - `CHANGELOG.md` (document authentic release notes under `## [vX.Y.Z]`)
     - `scripts/build_release.py` (imports `__version__` dynamically from `frameload`)
     - `README.md` (it names no version; check that it still describes the program)
3. **Building Releases:**
   - Execute `python3 scripts/build_release.py` to create:
     - `dist/frameload-vX.Y.Z-standalone.tar.gz` (standalone tarball)
     - `dist/frameload-installer.sh` (self-extracting shell installer)
     - `dist/SHA256SUMS` (checksums)
     - `dist/RELEASE_NOTES.md` (release changelog)
   - A release holds what git tracks of the program (`RELEASED` in that script), so `git add` new files first. `docs/` stays out. The same commit always gives the same files, byte for byte.
4. **Publishing Releases:**
   - **GitHub Actions:** Pushing a git tag `v*` (e.g., `git push origin v1.0.2`), or publishing a release with a new tag on GitHub's web page, starts `.github/workflows/release.yml`. It stops when the tag, `__version__` and the section in `CHANGELOG.md` do not agree (`build_release.py --check-tag`), runs the tests, builds, and `scripts/publish_release.sh` gives the release its files and notes. A file that a release already has is never replaced: publish a new version instead. Pushes to `main` run the tests only. **Run workflow** only builds: the files are under Artifacts on the run's page.
   - **Without Actions:** on the tagged commit, `python3 scripts/build_release.py`, then `GH_TOKEN="$TOKEN" scripts/publish_release.sh vX.Y.Z` (needs `gh`).
5. **Latest Version Grep in Installation Commands:**
   - Never hardcode a static release version in general install instructions. Always dynamically query the latest release from the GitHub API or use GitHub's native redirect:
     ```bash
     TAG=$(curl -s https://api.github.com/repos/Crypto90/frameload/releases/latest | grep '"tag_name":' | cut -d'"' -f4)
     curl -fsSLO "https://github.com/Crypto90/frameload/releases/download/${TAG}/frameload-installer.sh"
     bash frameload-installer.sh
     ```
     Or via the direct GitHub redirect:
     ```bash
     curl -fsSLO https://github.com/Crypto90/frameload/releases/latest/download/frameload-installer.sh
     bash frameload-installer.sh
     ```

---

## 🏗️ 3. Architecture & Codebase Map

Every file under `frameload/` and `scripts/` is here, except `__init__.py` files that only mark a package. A folder without files below it stands for all of its files.

```
FrameLoad/
├── frameload/
│   ├── __init__.py           # The version, in this one place
│   ├── __main__.py           # python3 -m frameload: the same as cli.py
│   ├── cli.py                # Command-line interface and deep-link dispatcher
│   ├── config.py             # Global paths (HOME, STEAM_DIR, ANCHOR_DIR, FRAMELOAD_DIR) and the settings (Config, config.json)
│   ├── server.py             # ThreadingHTTPServer and REST API endpoints
│   ├── catalog/              # Mirror and 2D app sources, download queue
│   │   ├── app_sources.py    # 2D app sources (F-Droid, IzzyOnDroid, Guardian Project, added repos): sync, merge, origins
│   │   ├── repo_index.py     # Signed F-Droid repository index: JAR signature check (pure Python) and parser
│   │   ├── fdroid.py         # Names kept for older code: FDroidCatalog is the F-Droid source
│   │   ├── downloader.py     # Download queue and states, resumable downloads, task_folder(), installs when done
│   │   ├── extractor.py      # The one way to unpack mirror files: 7-Zip, without links and paths that lead out
│   │   ├── models.py         # CatalogGame and DownloadTask models
│   │   ├── vrp_mirror.py     # The VR game mirror (opt-in): config, sync, game list
│   │   ├── vrsrc.py          # rclone for the mirror: installs exactly one release of it, runs it
│   │   └── vrp-public.json   # Config of the default mirror, used only while the mirror is on
│   ├── installer/            # Sideloading, porting and launchers
│   │   ├── axml.py           # Binary AndroidManifest.xml + resources.arsc reader (pure Python)
│   │   ├── apk_analysis.py   # APK inspection + Steam Frame compatibility verdict
│   │   ├── apk_patcher.py    # Compatibility alias for apk_analysis (nothing is patched)
│   │   ├── hand_tracking.py  # Hand input modes -> FrameBridge controller_fix, status report
│   │   ├── porting.py        # Drives FramePort's CLI on the headset to port Quest games and merge split APKs (background jobs)
│   │   ├── framebridge_patch.py # Puts FrameLoad's patched adapter (native/framebridge) into FrameLoad's own FramePort
│   │   ├── artwork.py        # Icon from the APK, covers from GitHub, placeholders, artwork.json
│   │   ├── lepton_quest.py   # Lepton install layout, launch.sh generator, OBB pairing
│   │   ├── linux_native.py   # Linux native ARM64 & AppImage launcher via Monado / SteamVR
│   │   ├── package_loader.py # Universal loader (APK, XAPK, APKS, ZIP, Windows EXE, loose folders); choose_apk: base and parts of split apps
│   │   ├── programs.py       # Shared by windows_proton and linux_native: safe ZIP unpacking, which app a program is (settle), launch.sh's log and play time
│   │   ├── placing.py        # Which drive an install goes to; holds a game still and replaces its files all or none
│   │   ├── release_script.py # Carries out a mirror release's install.txt
│   │   └── windows_proton.py # Windows PCVR/flat EXEs via Proton ARM64, FEX-Emu, WineOpenXR
│   ├── manager/              # High-level management systems
│   │   ├── backup.py         # Save games backup and restore (~/.local/share/frameload/backups)
│   │   ├── restore_tree.py   # The restore itself: runs on its own inside `podman unshare` (stdlib only, no FrameLoad imports)
│   │   ├── installed.py      # Installed titles, read_record, pick_game, play history (play_stats)
│   │   ├── guard.py          # Freeze guard: memory limit, memory-pressure watchdog, stopping frozen pictures
│   │   ├── sessions.py       # How a game's last session ended ("What happened"), kept evidence, the report
│   │   ├── github_reports.py # Send to GitHub: the report as an issue (user's own token), one issue per signature
│   │   ├── compat_reports.py # The compatibility list (website/): fetches it, recommended settings, opt-in reports
│   │   ├── tuning.py         # Per-game settings schema -> launch env + FrameBridge conf keys; update_dep: the one way to change deployment.json
│   │   ├── quality.py        # Automatic quality: resolution and refresh rate from how the last sessions went
│   │   ├── migrate.py        # One-time upgrade of installs made by older versions (layout_version)
│   │   ├── files.py          # File browser roots and uploads from paired devices
│   │   ├── first_steps.py    # The checklist for somebody new at the top of the Library: who sees it, its steps
│   │   ├── launchlog.py      # Reads launch.log (+ dashboard.log, .last_launch) and names known failures
│   │   ├── launcher.py       # Play, Stop, Show; running containers
│   │   ├── mods.py           # Beat Saber custom songs & mod manager, auto-folder & permissions
│   │   ├── settings.py       # An older name for TuningManager.save_game_tuning (the settings of FrameLoad are in config.py)
│   │   ├── storage.py        # Drives, the Storage tab, moves (MoveJobs: in the background), repair_returned_games
│   │   ├── uninstaller.py    # Uninstalls a game, or FrameLoad itself
│   │   └── updates.py        # On-device self-updater (git pull or release tarball + deferred restart), game updates
│   ├── system/               # OS and Steam integrations
│   │   ├── protocol.py       # Deep linking handler (frameload://)
│   │   ├── shortcuts.py      # Steam shortcuts.vdf reader/writer, multi-path detection, grid artwork
│   │   ├── steam_vdf.py      # Pure Python binary VDF encoder and decoder
│   │   ├── steam_session.py  # Which shortcuts the running Steam has loaded; safe Steam restart
│   │   ├── steam_ui.py       # Hides Steam's menu over a freshly started game, Show <game> (CEF devtools on 127.0.0.1:8080)
│   │   ├── steamvr_settings.py # A game's refresh rate in SteamVR, set by launch.sh before Lepton
│   │   ├── access.py         # Pairing codes and sessions for devices other than the headset
│   │   ├── applog.py         # System > FrameLoad Log: the service's journal, or server.log without the service
│   │   ├── doctor.py         # Self-test of every assumption about the headset (`frameload doctor`)
│   │   ├── fsutil.py         # write_json, is_valid_package, game_change (one change per game), Lepton data (podman unshare), filesystems
│   │   ├── livestream.py     # Live View: the headset's picture and sound as fragmented MP4
│   │   ├── screenshot.py     # Headset screenshots
│   │   ├── perf.py           # CPU, memory, PSI, temperatures, GPU clock; a game's GPU time (DRM fdinfo)
│   │   ├── power.py          # Keep-awake via systemd-inhibit while FrameLoad is busy; notes when the headset slept all the same
│   │   ├── privacy.py        # redact(): the one function that takes personal data out of logs and reports
│   │   └── steamos.py        # Hardware telemetry (battery, storage, Lepton container, Proton status), podman keyring fix
│   └── web/                  # The dashboard
│       ├── window.py         # The native window (Qt WebEngine or WebKit2GTK), when one is installed
│       ├── static/
│       │   ├── css/
│       │   │   ├── style.css # The neon base; every colour, font and radius as a token
│       │   │   └── skins/    # One stylesheet per look (a-f), loaded only while that look is active
│       │   ├── i18n/         # One list of texts per language besides English (de.js), written by scripts/texts.py
│       │   ├── js/
│       │   │   ├── i18n.js   # The language of the page: tr``, ts(), tn(), countOf(), translatePage()
│       │   │   ├── app.js    # The dashboard
│       │   │   ├── gamepad.js # Controller, keyboard, laser drag, scroll arrows
│       │   │   └── skins/    # One view per look (a-f): how it draws the library, registered with registerSkin()
│       │   ├── fonts/        # Bundled Latin fonts of the looks (fonts.css, OFL.txt)
│       │   └── assets/       # FrameLoad's own Steam artwork, fallback cover
│       └── templates/
│           ├── index.html    # The dashboard's page
│           ├── live.html     # Live View (/live)
│           └── pair.html     # What a device that is not paired gets
├── scripts/
│   ├── build_release.py      # Builds tarballs, self-extracting installer, SHA256SUMS, and release notes
│   ├── publish_release.sh    # Gives the GitHub release of a tag its files and notes (gh), never replaces a file
│   ├── texts.py              # Finds the dashboard's texts, says which translations are missing, writes the lists
│   ├── texts_by_hand.txt     # The server's texts that texts.py cannot tell from logs and commands
│   └── sync_release_notes.py # By hand: rewrites the notes of the vX.Y.Z releases on GitHub from CHANGELOG.md
├── native/framebridge/       # FrameLoad's patches for FramePort's adapter and their build (README.md)
├── website/                  # frameload.crypto90.de: the compatibility list (README.md)
├── tests/                    # Unit tests; __init__.py gives them a home folder of their own and no network
│   ├── axml_builder.py       # Builds test APKs
│   ├── fake_frameport.py     # Stands in for FramePort's CLI
│   ├── dashboard_server.py   # The dashboard on a made-up library, for dashboard_browser.js and to look at by hand
│   ├── dashboard_browser.js  # The checks in a real browser, started by test_dashboard_browser.py
│   └── fixtures/             # Signed F-Droid test indexes (make_fixtures.py rebuilds them)
├── docs/design/              # The whole text of the long items below (docs/ is not part of a release)
├── docs/images/              # Pictures of the README
├── .github/                  # Workflows (release.yml, framebridge.yml), dependabot.yml
├── install.sh                # 1-Click on-device installer script, also the updater from a terminal
├── run.sh                    # Smart runner for Steam and command-line execution; owns the window
├── uninstall.sh              # 1-Click clean uninstaller
└── setup.py                  # For pip; reads the version from frameload/__init__.py
```

---

## 🥽 4. SteamOS & Steam Frame Gotchas & Specifics

1. **Systemd User Scope Bus (`failed to connect to user scope bus`):**
   - On Linux / SteamOS, running `systemctl --user` without a graphical session or inside a subshell/pipe often lacks `XDG_RUNTIME_DIR`.
   - **Fix:** Always ensure `XDG_RUNTIME_DIR="/run/user/$(id -u)"` and `DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"` are exported before interacting with `systemctl --user`.
   - **Autostart Fallback:** Where the user bus cannot be reached, `install.sh` writes `~/.config/autostart/frameload.desktop` and starts `run.sh --daemon`. The server takes its port before anything else and ends with status 69 when it is taken, so systemd does not try again. `run.sh --kill` ends only a process that is FrameLoad's server, whatever the pid file says. → [docs/design/install-and-update.md](docs/design/install-and-update.md)
2. **Never Run as Root / Sudo:**
   - Running `sudo bash install.sh` misplaces files into `/root`, breaks Steam user paths, and fails to connect to systemd user scope.
   - `install.sh` and `uninstall.sh` refuse to run with `sudo` and change nothing.
3. **Steam Directory Multi-Path Discovery:**
   - SteamOS and Linux distros store Steam data in different locations:
     - `~/.steam/steam/userdata` (standard SteamOS)
     - `~/.local/share/Steam/userdata` (standard Ubuntu/Debian)
     - `~/.steam/root/userdata`
     - `~/.var/app/com.valvesoftware.Steam/...` (Flatpak Steam)
   - Use `get_steam_dir()` in `frameload/config.py` and `get_steam_users()` in `frameload/system/shortcuts.py` which dynamically check all candidates.
4. **Steam Shortcut Locking:**
   - Steam keeps `shortcuts.vdf` in memory while running. If shortcuts are written while Steam is open, Steam might overwrite them on exit. Always prompt the user to restart Steam or switch to Gaming Mode to see newly added shortcuts.
5. **Steam Window Tracking (`run.sh`):**
   - SteamOS Gaming Mode (gamescope) requires a graphical window to attach to a game's PID.
   - `run.sh` ensures the background server is alive, then opens one window of its own (a native one, Chrome/Chromium with `--app=http://127.0.0.1:5050`, or Firefox, see 4a.18), and keeps running to preserve session tracking.
6. **Lepton Podman Keyring Leak:**
   - Rootless podman on SteamOS leaks a kernel keyring per container start unless configured.
   - `steamos.ensure_host_podman_fixes()` adds `keyring = false` to `~/.config/containers/containers.conf`: from `install.sh`, at every server start and from System's button, never from a GET. It writes nothing when the result is not valid TOML, because podman then starts no game at all.
7. **Standalone 7-Zip (`7za`):**
   - Standalone static `7za` binary is auto-installed to `~/.local/share/frameload/bin/7za`; it unpacks `.7z` archives. install.sh (7-Zip) and `vrsrc.RCLONE_SHA256` (rclone) carry the SHA-256 of the exact release files and run nothing else: change version and checksum together, and compute the checksum from the official file yourself.
8. **Beat Saber Custom Songs Path:**
   - Custom songs must be stored in:  
     `~/Applications/quest-frame/com.beatgames.beatsaber/lepton-data/external/Android/data/com.beatgames.beatsaber/files/CustomSongs/`
   - The container's user must be able to read and write them: `ModManager` sees to that (`mods._open_up`), also in folders the game made itself.

---

## 🧭 4a. Lepton & FrameBridge Ground Truth (read before touching installer or settings code)

Verified against Valve's Lepton source (`compat_tool/liblepton/*.sh`) and FramePort's `docs/FRAME_RUNTIME.md`. Do not add a setting unless one of these mechanisms carries it.

1. **Lepton ships with the Steam Frame.** Locate it (`lepton_status()`); never make installing it part of a normal flow.
2. **What `lepton start` reads:** `SteamAppId`, `STEAM_COMPAT_INSTALL_PATH` (folder with exactly one `*.apk` plus `obb/`), `STEAM_COMPAT_DATA_PATH`, `STEAM_COMPAT_SHADER_PATH`, `STEAM_COMPAT_LIBRARY_PATHS`, `LEPTON_ENV_<NAME>` (passed into the app as `<NAME>`), `FDM_DEBUG`, `FOVE_LEVEL`, `VK_INSTANCE_LAYERS`, `LEPTON_DUMP_LOGCAT` (undocumented: keep Android's logs in `<steamvr logs>/lepton-logcats/steamlaunch-<appid>/` after every session, not only one under 30 s; the dump is deleted at the next start and needs the container alive, so a killed game has none), and the marker file `lepton-show-flatscreen`.
3. **No per-game Android properties.** Lepton writes its own `lepton.prop` (`ro.product.model=Lepton`). Device spoofing, `local.prop`, `debug.oculus.*`, MSAA/AF and CPU/GPU levels cannot be set from a launcher. The only exceptions in use are two boot properties injected through `LEPTON_GFXRECON_*`: the navigation bar (`qemu.hw.mainkeys`) and the graphics driver's flags (`debug.mesa.tu.debug`, item 29).
4. **Launching:** Lepton starts the first real `<activity>` with `MAIN` + `LAUNCHER`. `<activity-alias>` and the Quest store's `INFO` category are ignored ("APP_ACTIVITY is empty"). Lepton is 64-bit only and installs a single APK (no splits: porting.merged() lets FramePort make one APK of them; never install a part or a base that needs its parts).
5. **FrameBridge** is FramePort's OpenXR adapter inside a ported APK (`libframe_settings.so`, `libopenxr_loader_original.so`). It reads `settings.conf` (via `LEPTON_ENV_FRAMEBRIDGE_CONFIG`) and `Android/data/<pkg>/files/framebridge.conf`. FrameLoad ships no native code of its own; the one exception is its patch set for FrameBridge (item 34). An APK without the adapter ignores those files.
6. **Hand tracking:** the Frame has no camera hand tracking. SteamVR's Android runtime exposes `XR_EXT_hand_tracking` synthesized from the controllers' finger sensors. FrameBridge `controller_fix=1` hides it and reports Touch controllers; `0` passes it through.
7. **Dashboard input** is the controller laser (pointer events) and the Gamepad API. A flat web page receives no hand joints.
8. **Porting is FramePort's job.** Never reimplement the conversion here: `installer/porting.py` calls FramePort's CLI with `FRAMEPORT_HOME` inside FrameLoad's folder. The tools are fetched by themselves, never bundled. Tests use `tests/fake_frameport.py`. → [docs/design/porting.md](docs/design/porting.md)
9. **Camera hand tracking does not exist on the Frame yet.** It needs a tracker inside SteamVR; nothing in this repo can provide it. Do not add UI or files that claim otherwise.
10. **Steam reads shortcuts.vdf only at start** and writes its own copy back on exit. Never assume a freshly written shortcut is launchable through `steam://rungameid`; ask `steam_session.is_pending()` and start the launcher directly (with `FRAMELOAD_DETACHED=1`) when it is.
11. **Lepton data is owned by subordinate user ids.** Plain `shutil.rmtree`/`copytree`/`tarfile` can silently miss files; use `system/fsutil.py` (`podman unshare`). App-private saves live in `lepton-data/internal/<pkg>`, shared files in `lepton-data/external`. A game can put links into its data, and on the headset they lead somewhere else than in its container: before FrameLoad itself writes or deletes there, ask `fsutil.leads_out()` (one path) or `fsutil.copy_leads_out()` (a copy). The folders in `fsutil.GAME_ROOTS` can be links of the player's to a card: that has to go on working. Every podman call needs a time limit; `fsutil.unshare()` first asks whether podman answers at all.
12. **Only loopback is trusted.** Every route goes through `authorized()`; any other client needs a paired session (`system/access.py`). Only the headset (`client_is_local()`) changes app sources and host names, lets devices in and out, and turns the VR game mirror on. Never add a route that writes config.json as a whole or sets `porting.frameport_command`. A POST that acts on one game belongs under `/api/installed/` or in `ONE_GAME_ROUTES`. → [docs/design/server.md](docs/design/server.md)
13. **Some apps cannot be ported** because they check their own signing certificate (`SELF_SIGNATURE_CHECK_LIBS` in `apk_analysis.py`). Mark them blocked; never add code that defeats such a check.
14. **Always offer Stop.** Games FrameLoad launches directly are invisible to Steam's exit; `GameLauncher.stop()` kills the `lepton-steamlaunch-<appid>` container.
15. **Steam's menu over a game's first frame.** `launch.sh` starts `system/steam_ui.py`, which closes that menu when the game shows its first frame; it must never close a dashboard the player opened. Any change to `LAUNCH_SCRIPT_TEMPLATE` needs `layout_version` raised in both `lepton_quest.py` and `migrate.py`, or existing games keep the old launcher. Launchers of games FramePort installed are left as they are (`TuningManager.writes_launcher()`). → [docs/design/launching.md](docs/design/launching.md)
16. **Dashboard UI rules.** Targets are at least 40 px, have a name for a screen reader and keep to WCAG AA, on a phone (390 px) too: add a new dialog to `PLACES` in `tests/dashboard_browser.js`, which measures them. No `confirm()` / `alert()`: use `confirmDialog()` and `showToast()`. Every request goes through `api()`, whatever is asked again and again through `startPolling()`, every dialog through `openDialog()` / `closeDialog()`. Every scrollable view works with the scroll arrows, and long lists stay cheap (never read `offsetParent` of every card). → [docs/design/dashboard.md](docs/design/dashboard.md)
17. **Drives are classified by bus, never by device name.** The Frame's UFS storage is `/dev/sd*` with many system partitions. `storage.classify_disk()` reads sysfs: `/usb` in the disk's device path = USB, `mmcblk*` with `device/type` SD = microSD card, `removable` = 1 = USB; everything else is internal and is not offered. Only the home drive, microSD and USB drives appear, and the folders the player put into config `storage.custom_paths` by hand. A request about the games ticked in the Storage tab names the drive its list shows (`shownDriveId()` in app.js), not the one that was asked for last, which may not have answered.
18. **One app window, owned by run.sh.** `run.sh` decides which browser is available first, then runs exactly one window as its child and waits; it never tries the next browser because a window exited non-zero (a closed Firefox does). Firefox runs with `--no-remote` and a profile inside its Flatpak folder (`~/.var/app/org.mozilla.firefox/frameload-profile`); `flatpak run --die-with-parent`; a lock file keeps a second window from opening.
19. **Steam artwork and shortcuts.** `shortcuts.change_list()` is the only writer of shortcuts.vdf, and a list that cannot be written again byte for byte stays untouched. Whatever the player changed about a tile in Steam stays. Never compute grid file names from the title, never delete `<appid>.json`, and never remove a tile only because its launcher is missing: its card may be out. Moves and removals are written down and applied while Steam is stopped (`steam_session.settle`). → [docs/design/steam-library.md](docs/design/steam-library.md)
20. **Play history** is written by launch.sh (`.last_played`, `.playtime`, `.session_end`) and read by `installed.play_stats()`. A line in `.playtime` has exactly two fields. `local rc=$?` must stay the first statement of the EXIT trap. Lepton exits 0 after a quit, a crash and a killed container alike, so the status alone tells nothing. → [docs/design/launching.md](docs/design/launching.md)
21. **Freeze guard.** Running games are found through `/proc/locks`; never probe `.launch.lock` with flock, only installs, moves and restores take it on purpose. Never put anything before the out-of-memory check in a tick, nor before the kill that follows it. A VR game without FrameBridge is only stopped when the headset is known awake and the Steam menu known closed; 2D apps are never judged. What cannot be confirmed is an error, never "stopped". → [docs/design/freeze-guard.md](docs/design/freeze-guard.md)
22. **Looks (skins).** Never write a literal colour into style.css, index.html or app.js: use a token. What starts a game is decided in `startAction()` only. Everything a look draws that can be pressed has a `data-nav-key`, so a look never restores the focus itself. Check shared markup changes in all six looks and both Daylight modes, with screenshots. → [docs/design/dashboard.md](docs/design/dashboard.md)
23. **Uninstalling.** Every way to remove FrameLoad ends in `Uninstaller.uninstall_frameload_app`; from the dashboard its own service is stopped last. FrameLoad's own Steam shortcut is found with `shortcuts.is_frameload_itself()`, never by a substring. The signing keys of ported games are copied to a safe place before any data is deleted. What could not be backed up stays and is named in `details`. → [docs/design/saves.md](docs/design/saves.md)
24. **Shell scripts are LF.** `.gitattributes` forces `*.sh` to LF (this repo is also edited on Windows with autocrlf); the release tarball packs the working tree, so a CRLF `run.sh` would break on the headset.
25. **What happened (sessions.py).** A session's record copies the evidence the next start erases, and is classified in a fixed order. Every log or report that leaves the headset goes through `system/privacy.redact`; a new pattern needs a sample in tests/test_privacy.py, and one of what must stay. Every `launchlog.RULES` entry needs a sample line in tests/test_launchlog.py. Copy Log never uses a text field: the Steam keyboard opens on focus. → [docs/design/sessions.md](docs/design/sessions.md)
26. **2D app sources.** Every source is an F-Droid repository, and an index is never parsed before `verify_index_jar` has checked its signature against the source's key. Added repositories are https and public addresses only, on every connection. Updates come only from the origin source and only with the same signer. Sources are added, removed and hidden only at the headset. → [docs/design/app-sources.md](docs/design/app-sources.md)
27. **Send to GitHub (github_reports.py).** FrameLoad ships no token and never may. The player's own lives in `DATA_DIR/github_token` (0600), never in config.json, is never returned by an API and only goes to `https://api.github.com`. Nothing is posted that the player was not shown: `prepare()` hands out the finished text under an id, with every character a screen does not show written out, and `send(id)` posts exactly that or nothing. One issue per `signature()`, which never holds a cause text. Tests never call the real API. → [docs/design/sessions.md](docs/design/sessions.md)
28. **Mirror releases and migrations.** `find_release_obb()` finds a release's data; never only look for `Android/obb` or `obb` under its root. A file the player put into a game's OBB folder stays. A migration works inside `placing.target()` and writes `layout_version` last, so one that fails is tried again at the next start. → [docs/design/installs.md](docs/design/installs.md)
29. **GPU hangs and shortcut ids.** `sessions._fix_after_gpu_hang` takes one step per hang: foveation off, then the driver workaround `sysmem`, then only advice; never claim that foveation helps once it is off. A launch uses the shortcut's own appid (`shortcuts.steam_shortcut_appid`), never deployment.json's alone. Lepton's Android is 11 (API 30): a VR app that declares more needs porting, a 2D app cannot run (`LEPTON_MAX_SDK`). → [docs/design/graphics.md](docs/design/graphics.md)
30. **Release install.txt (installer/release_script.py).** Only file pushes into the game's own storage are carried out, and `appops` / `pm grant` for the game's own package. Paths never leave the release or the storage, and APK installs are skipped. A left-behind release counts for a game only when it names the package (`migrate.release_belongs_to`), never by its version code. → [docs/design/installs.md](docs/design/installs.md)
31. **Compatibility list (website/ and compat_reports.py).** Reports are the player's opt-in and never carry names, paths, logs or Steam ids; whatever is sent or shown is also named in `datenschutz.php` (both languages), under the switch, on the home page and in the README. Nothing a single headset sends becomes public: no session, no free text, and results only from 3 headsets on and 24 hours after they were sent. `rate_report` (PHP) and `compat_reports.rating` stay the same rule. The site makes no third-party requests, and no text on it invites to download games or names a mirror. → [docs/design/compatibility-list.md](docs/design/compatibility-list.md)
32. **Headset identity and refresh rate.** A ported game learns its headset from its own APK (`apk_analysis.headset_identity()`); Lepton and native OpenXR apps cannot be told another one. Games are ported again in the background once per FramePort version, one at a time and never while a game runs. The refresh rate is set in SteamVR before Lepton starts (`system/steamvr_settings.py`), because the runtime refuses it later; never edit steamvr.vrsettings. → [docs/design/graphics.md](docs/design/graphics.md)
33. **Automatic quality, logs, backups.** Change deployment.json through `TuningManager.update_dep(pkg, change)` only: never write a record you read earlier, and never wait for a session or a `fsutil.game_change` inside it. `quality.py` never overrides a value the player chose. `backup_before_change` runs before an APK is replaced, and its failure never stops the install, except `GameBusy`. → [docs/design/graphics.md](docs/design/graphics.md)
34. **FrameLoad's FrameBridge patches (native/framebridge).** The patched adapter replaces only FramePort's own file and the original goes back only over exactly FrameLoad's, both checked by their sums; never judge an adapter by its `wait_balance:` text. Never rebase a patch onto a FramePort that has its own fix: end it in `PATCHES`. `KEEP_OLD_ADAPTER` games are never ported again without being asked. Never post issues or PRs to FramePort for these (the owner's choice). → [docs/design/porting.md](docs/design/porting.md)
35. **Headset screenshots (system/screenshot.py)** come from SteamVR's headset view, `/dev/video99`; the third frame is the picture, the first two are old. A black picture usually means that nobody wears the headset: `info=1` says so. It shows what the wearer sees, so it stays behind `authorized()`. → [docs/design/headset-view.md](docs/design/headset-view.md)
36. **Live View (system/livestream.py, templates/live.html).** The headset encodes once for every viewer. Never wait for a viewer or the encoder while holding `LiveStream.lock`. Only `&switch=1` changes the quality of a running stream, and the page ends its request on every pause. It stays behind `authorized()`, which is asked again while it streams. → [docs/design/headset-view.md](docs/design/headset-view.md)
37. **The VR game mirror is opt-in (the owner's choice).** `config.mirror_enabled()` is the one switch, and every piece of code that contacts a mirror host asks it first. Only someone at the headset turns it on; never enable it from an update, a migration, a link or a default. Turning it off always works, on a full drive too. A player's own config is the only address used: no fallback. → [docs/design/downloads.md](docs/design/downloads.md)
38. **Nothing a mirror sends decides a path.** Only `downloader.task_folder()` makes the folder of a download; call it again before every delete. Unpack mirror files with `extractor.extract_archive` only. Never pass `--no-check-certificate`. → [docs/design/downloads.md](docs/design/downloads.md)
39. **Download states.** `task.status` alone says what is queued: change it only under `Downloader._lock`, and call `_remember()` after a change the next start has to know. A new state must be added everywhere the linked file names. Mirror downloads are not tried for long nor continued, and come back `paused` after a restart (on purpose). → [docs/design/downloads.md](docs/design/downloads.md)
40. **Installs (installer/placing.py).** Every installer works inside `placing.target()`; never copy straight over an installed file, use `Target.put`. No device_id means the drive the app is on: do not fill in the default drive before the installer sees it. OBB files of an older version go only when `lepton_quest.replaced_obb` names them, after the new record is written. Whether a Windows or Linux program is the same as an installed one of that name, only the player can tell (`SameName`). → [docs/design/installs.md](docs/design/installs.md)
41. **Settings (config.py).** Change them `with Config.lock:` and save in the same block. `SettingsNotSaved` is for the player: let it pass, never catch it as success. A new section needs an entry in `DEFAULT_CONFIG`. Lock order: a module's own lock first, then `Config.lock`. → [docs/design/server.md](docs/design/server.md)
42. **Names in the dashboard's HTML.** Titles, packages, file names and catalogue texts are other people's text: `escapeHtml()` in markup, `jsArg()` in inline handlers (it writes its own quotes, never '${...}'), `escapeHtml(cssUrl())` in a style, `encodeURIComponent()` in a URL. A picture's replacement goes into `data-fallback`, never into an inline `onerror`. Looks get them as `ctx.esc`, `ctx.arg`, `ctx.cssUrl`. `tests/test_dashboard_escaping.py` draws every look with a crafted name.
43. **Saves come first.** Everything that moves, uninstalls, backs up or restores a game holds `fsutil.game_change()` and reads the record inside it, with `installed.read_record()`. Which folder is the game is decided in `installed.pick_game()` only, and nothing may ever delete a `.kept-*` folder. The original of a move goes only after the copy was compared and is on the drive (`fsutil.drive_writes`). A backup counts only once it was read back to its end, and a restore backs up the present state first. → [docs/design/saves.md](docs/design/saves.md)
44. **What the server answers (server.py).** Never let a route end without an answer and never catch only to hide. Send with `send_json`, `send_text`, `send_body`, `serve_file` or `send_checked`. Other devices have limits, the headset is never refused. `frameload` commands that change a setting ask the running server (`cli.ask_server`). → [docs/design/server.md](docs/design/server.md)
45. **Languages (static/js/i18n.js).** The code speaks English. Every text a player reads goes through ``tr`...` ``, `countOf()` or, when the server sent it, `ts()`; texts in the pages' files need nothing. Whole sentences, never glued together, and never compare a text that was translated. Whoever adds or changes a text changes `static/i18n/de.js` with it (`scripts/texts.py de`), with "du" and the words of the list in the document. Logs, reports, the terminal and names stay English. `i18n.js` has to run in Chromium 83 (Qt 5) and never compares a text with a regular expression made from the list. → [docs/design/languages.md](docs/design/languages.md)

---

## 🔄 5. In-Headset Self-Update Mechanism

FrameLoad self-updates directly inside the headset without a PC:

1. **Detection:** Checks GitHub Releases API (`/repos/Crypto90/frameload/releases/latest`). A git install gets releases too, never single commits on `main`.
2. **Notification Touchpoints:**
   - Header chip (`Update vX.Y.Z`).
   - Top dismissable banner on main dashboard.
   - System tab, FrameLoad Updates card badge.
3. **Execution Flow:**
   - **Git install:** Runs `git pull --ff-only origin refs/tags/<latest release>`, only when that release is newer than `__version__`. Never stash: when it fails, return `success: False` with git's output (local changes that block it are named from `git status --porcelain`) and skip install.sh and the restart.
   - **Tarball install:** `updates._install_release()` does what install.sh does (item 4), in the same folders, so either finishes what the other was cut off in: downloads `frameload-vX.Y.Z-standalone.tar.gz`, checks it against `SHA256SUMS` (which protects against damage only: it comes from the same release) and unpacks it into `.frameload-update.XXXXXX/new`, then swaps the top-level items, `frameload/` first; a failed step puts all of them back.
   - Runs `install.sh --no-restart` to refresh shortcuts, systemd units, and container configs without killing the active HTTP process.
   - Returns HTTP 200 JSON to the frontend.
   - Triggers `sleep 2 && systemctl --user restart frameload.service` in the background for zero-downtime service reload.
   - The page reloads when the new server answers (`waitForRestart` in app.js): another version, another start time of the service, or an answer after it was gone. Never after a fixed time.
4. **From a terminal:** `install.sh` read from a pipe, or run outside FrameLoad's folder, updates the install in `FRAMELOAD_INSTALL_DIR` first: a git checkout from `main`, anything else to the latest release. Everything new is made ready beside the old files and then moved in, and the next run finishes what was cut off. It changes no folder that is not FrameLoad's, never stashes, and never restarts FrameLoad while a game runs. It asks no questions, and ends with exit 1 and no success message when nothing was installed or the wrong version runs. → [docs/design/install-and-update.md](docs/design/install-and-update.md)

---

## 🎨 6. Steam Grid Artwork Specs

FrameLoad's own artwork is in `frameload/web/static/assets/`, with a copy for the README in `docs/images/steam/` (which also has the `*_device.png` variants):
- **Vertical Poster / Capsule:** `600x900` (`poster.png`, `capsule_device.png`)
- **Grid Banner:** `920x430` (`banner.png`)
- **Hero Background:** `1920x620` (`hero.png`, `hero_device.png`)
- **App Icon:** `512x512` (`icon.png`, `icon_device.png`)
- **Logo Overlay:** `1280x720`, transparent (`logo.png`)

---

## 🧪 7. Testing Requirements

- **Test Suite Command:** `python3 -m unittest discover tests`
- **Every test file has `import tests` above its other imports.** `tests/__init__.py` then gives it an empty temporary home folder and blocks the network, however the tests are started (`discover tests` alone does not load it). `tests/test_isolation.py` fails for a file without that line. Never let a test end a process it did not start.
- **Rule:** Before committing changes or building releases, all unit tests must pass with 0 failures or errors. GitHub runs them on Python 3.11 and 3.13 and checks every shell, PHP, JavaScript and Python file for errors (`release.yml`).
- `tests/test_dashboard_browser.py` checks the dashboard in a real browser (focus, dialogs, errors, a server that goes away) and is skipped without Node's Playwright. Run it after any change to `app.js`, `gamepad.js`, a look or `index.html`. `tests/dashboard_server.py` serves the same made-up library to look at by hand.
- Never use packages outside the Python standard library, in the tests neither.

---

## ☕ 8. Developer Support

- **Ko-fi Page:** [https://ko-fi.com/K3K314GUP](https://ko-fi.com/K3K314GUP)
- Included as an interactive support chip in the top header, in the System tab, and in the README header.
