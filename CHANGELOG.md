# Changelog

All notable changes to **FrameLoad** are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html) using 0.0.1 increments.

---

## [v1.6.4] - 2026-12-28

### Added
- **FrameLoad speaks German.** The dashboard, Live View and the pairing page are in German when your browser or your headset is set to German, with every message, hint and setting. System > Appearance has the choice: Automatic, English or Deutsch. The terminal, the logs and the reports sent to GitHub stay English.

### Changed
- The button that picks a file under Install File is called "Browse..." now, so that it is not mistaken for the Browse tab. Live View calls the people watching "Viewers".

### Fixed
- Live View on a phone no longer grows wider than the screen when the running game has a long name.
- In the Showcase look, the scroll arrows no longer lie over "Update All Games".

---

## [v1.6.3] - 2026-12-27

### Added
- **First Steps for a new headset.** A checklist at the top of the Library shows what is ready and what comes next: a first install, the porting tools, the Steam restart, the first start, and pairing a phone or PC. It goes away when you are through or press Hide. **System > Show First Steps** brings it back. If you already have games, you do not see it by itself.
- **Send to GitHub shows you everything first.** A window shows where the report goes and whether anybody can read it there, whether it becomes a new issue or a comment, and the title and the whole text exactly as they will be posted. Nothing is sent before you press Send. If the issue was closed meanwhile, or you looked more than 15 minutes ago, nothing is sent and you see the new text first.

### Changed
- **Connecting a phone or PC takes less typing.** The page on the device has the field for the code at the top and connects with the sixth digit. The headset shows the code in two halves (123 456) and says which device came in. The list names it as iPhone, Android phone or Windows PC instead of "Linux armv81". Where your headset answers to its name, System > Phone & PC Access also shows an address like `http://steamframe.local:5050`.

### Fixed
- **Send to GitHub** works again when the repository was renamed or moved, and no longer adds a report to a different issue when the one about your problem was moved away.
- When the connection breaks while a report is sent to GitHub, FrameLoad says that the report may be there all the same, and sending it again does not post it twice. It also says when GitHub was asked too often, instead of blaming your token.
- The headset's name works as an address (`http://steamframe.local:5050`) also when your router adds a domain to it, and right after you renamed the headset.

---

## [v1.6.2] - 2026-12-23

### Security
- **Only the headset turns the VR game mirror on.** The switch and a mirror config of your own work only at the headset itself now; every paired device can still turn the mirror off. A new config needs an https address on the internet. One you applied before keeps working.
- **Pairing is harder to disturb.** A device that enters five wrong codes has to wait for the next one, while others can still use this one, and the headset shows where wrong codes came from. The list of paired devices shows when and from where each was last used. A device that was not used for 90 days has to be paired again. Both pairing screens say that the connection is not encrypted: use it only on a network you trust.
- A device you remove loses its Live View and an upload that is still running within seconds. Other web pages can no longer show the dashboard inside them, load its pictures or call any part of it. Install links show the host that is really contacted.
- **A game stays inside its own data.** FrameLoad no longer follows a link that a game put there, which could lead to your other files when you added a mod or changed a setting.
- 7-Zip and rclone are run only when they are exactly the files of their official releases.
- **Reports leave out more personal data:** user and account names, all kinds of addresses, account ids, serial numbers, Wi-Fi names, sign-in tokens, cookies and passwords. This is for Copy Log, Send to GitHub and `frameload doctor` (`--full` prints everything).

### Added
- **Save backups you can restore.** Storage lists all of them with their size, to restore or delete. Restoring gives exactly the state of the backup, after the present saves were backed up; if anything goes wrong, nothing changes. Backups from v1.3.1 and older hold no private saves, so the present ones stay. Automatic backups of the last 7 days all stay, so trying out several backups does not cost the state from before; together they take at most 10 GB, and the Storage tab says when there was no room for one.
- **Apps that come in several parts** (.xapk, .apks, split APKs) are put together on the headset with the porting tools. Without the tools FrameLoad says so, instead of installing half an app and calling it ready.
- **Moving a game shows how far it is** and can be canceled. It goes on when you close FrameLoad, keeps the headset awake and has no time limit any more.
- Windows and Linux apps have a Launch Log, which says which Proton was used and how the program ended, and a play time. Install an app again to get this.
- **System > Game Covers** says that FrameLoad looks for covers on GitHub, and can switch that off.
- System > Self-Test tells you when the headset slept although FrameLoad kept it awake.

### Changed
- **Downloads survive a restart of FrameLoad.** Apps go on where they were, paused and failed ones stay in the list. An install that was cut off waits for you to press Resume. Games from the VR game mirror come back paused, and not at all while the mirror is off.
- **FrameLoad's own update is all or nothing.** It is made ready beside the installed version and replaces it only when it is complete. This is true for `frameload-installer.sh` as well, which could break FrameLoad on a full drive. Updates are also much smaller (4 MB instead of 18), and they wait for running Windows and Linux apps too.
- **A FrameLoad installed with git is offered releases only**, no longer every change on the way to one. The install command in a terminal still brings the newest state. An update needs 50 MB of free space, so it is no longer left half done on a full drive.
- **What you set for a game in Steam stays:** its name, pictures, icon, categories, launch options and hiding it survive updates, ports, moves and Restart Steam Now. A moved game keeps its tile with its play time, and uninstalled games do not come back as dead tiles.
- **After an update, the OBB files of the version before are deleted**, once the new version is completely in place. Games you have are cleaned once, where it is certain which files are old.
- **Freeze Guard ends a game at once when the headset runs out of memory**; it used to copy the game's logs first, and did not look while it waited for podman. A game that loads a big level for a long time gets up to two minutes instead of being taken for a frozen one.
- **Automatic quality learns from its mistakes.** It does not go back to a resolution at which a game hung, crashed or was too slow, one slow evening no longer holds a game at 72 Hz, it settles when it has to go below 1.0x, and a resolution you set for all games under System is left alone.
- **Games that FramePort installed keep FramePort's launcher** when you change settings in FrameLoad. Their settings say which of them work.
- **Unreal games that crash with FrameLoad's older loading-screen fix are ported again by themselves** with FramePort's newer one. Other games ported with it have a Port Again button on their page.
- The dashboard opens faster, also with a large library, and asks the headset far less often when nobody uses it or a VR game runs.
- A game that cannot run on the Steam Frame shows **Why?** instead of Play. Move Selected asks before it moves. The game page shows only what is known about a game.
- **Compatibility list:** starting a game for less than two minutes no longer replaces what your headset reported before. The newest version decides a game's status once a fifth of its headsets have played it. 2D apps can count as working. Sessions that say nothing about the game are not reported, and a report that did not get through is sent after the next one. The website speaks of games you own; unofficial ports and changed copies of commercial games are no longer listed.
- `frameload://sync` links do nothing any more: press Sync Catalog in Browse. `frameload` commands end with exit code 1 when they did not work. The installer changes nothing when it is started with `sudo`.

### Fixed
- **A ported game no longer falls back to its old version.** After an update, porting took the APK of the version before. If a game kept coming back with its old version, update it once more. A game you update while it is being ported keeps its new version, too.
- **Windows and Linux programs install completely.** A ZIP is unpacked, an .exe brings the folder it needs, and the game starts instead of a runtime installer beside it. The form shows which program will start and lets you choose. Another program of the same name no longer replaces the installed one: FrameLoad asks whether it is a new version, also when the first one is on a card that is not connected.
- **A game cannot be started while it is being moved**, and the original is deleted only once the copy is completely on the drive and holds every file, private saves included.
- **Stop is honest.** It no longer says that a game was stopped, or was not running, when FrameLoad could not find out, and a running game keeps its Stop button when podman does not answer. When podman hangs, the library still appears after a few seconds, and updates, save backups and uninstalls no longer wait for ever.
- A port that hangs ends at its time limit, so that other games can be ported again.
- **Freeze Guard no longer stops a game shortly after you put the headset back on**, or one that sets up its graphics anew while it runs.
- **Storage: Uninstall Selected and Move Selected always act on the drive whose games are shown**, also while another drive is still being read or does not answer.
- Update All never installs an older version, or another app with the same title.
- Several changes to the Steam library at the same time no longer overwrite each other or your own shortcuts. A damaged list of one Steam account no longer stops the others, and FrameLoad keeps a copy of the list for each of the last 7 days it changed it.
- **With a controller or keyboard**, dialogs take the focus and give it back, the chosen game or drive stays chosen when the page is redrawn, and every drive, link, text field and System setting can be reached, in all six looks. The stick of a right-hand controller only scrolls.
- **When something fails, FrameLoad says so.** It no longer reports a success or an empty library. A bar tells you when FrameLoad does not answer, and after an update the page waits until the new version runs.
- **On a phone** every look fits the screen, no button is covered, and Live View has its controls below the picture. Badges and notes are easier to read, and every control is at least 40 pixels high.
- Live View no longer stands still when the browser does not allow sound, starts anew when the headset's picture got stuck, and two people can watch with different saved qualities.
- Port & Play starts the game also when the connection to FrameLoad was lost for a moment, and a port that ended with a restart of FrameLoad is no longer shown as running for ever.
- Install File forgets the last file: another one gets its own name and 2D setting. Files that are not Android apps are refused, and an APK that cannot be checked is no longer called ready.
- Storage lists what an interrupted install or uninstall left behind. An uninstall that was cut off is finished at the next start. What a move that was cut off had copied is deleted at the next start instead of filling the drive unseen, unless the game itself is not there. Clean Cache no longer deletes a bundle that is just being installed.
- A graphics hang of another program is no longer blamed on your game. An Unreal game that reached its memory limit now says so in What Happened.
- Games installed by v1.2 and v1.3 show their real version again. A game that could not be brought up to date for a new FrameLoad is tried again at the next start.
- Mods can be added to and deleted from folders the game made itself.
- An update you just installed is no longer offered again, and an install link is asked about again when the answer did not reach FrameLoad.
- Browse shows all titles on a large window. It could stop after the first 40 when the headset was busy.
- Uploads keep their names in every language and their file type.
- Opening FrameLoad right after the headset has started no longer starts a second server beside its service. FrameLoad works from a folder with spaces in its name. System > FrameLoad Log works without systemd.
- Other devices with many open connections can no longer make the dashboard unreachable on the headset.
- A wrong clock no longer holds back the porting tools, covers or What Happened, or makes a session of years.

---

## [v1.6.1] - 2026-12-22

### Security
- **If you use the VR game mirror, update.** What a mirror sends is handled much more strictly now: each game is unpacked in a folder of its own (`data/releases/`), a sync keeps only the game list, covers and notes, only 7z archives without links are unpacked, and the mirror's certificate is checked.
- Names that come from a game, a memory card, a song or a catalog are always shown as plain text, in every look. Mods and songs with an apostrophe in their name can be deleted again.
- A damaged or incomplete request to FrameLoad's server is refused and changes nothing, and a request about one game has to name that game.
- Settings can no longer be written as a whole over the network; each one has its own checked route. **`porting.frameport_cli` in `config.json` is now `porting.frameport_command`**; a value under the old name is no longer used, and System > Quest Game Porting tells you when there is one.
- **FrameLoad says what pairing means.** System > Phone & PC Access and the pairing page tell you that a paired device has full control of FrameLoad and can also install and start programs on the headset. Pair only devices you trust.

### Changed
- **The VR game mirror is off until you turn it on.** The switch is under System > Mirror Manager. While it is off, FrameLoad contacts no mirror: Browse lists no VR games, downloads and update checks skip it, and cover art is no longer looked up there. Turning it off cancels downloads still coming from it, paused ones included, and stops a running sync. This works on a full drive too; FrameLoad then tells you that it is on again after a restart until there is free space. **After this update it is off for everyone who had not applied a mirror config of their own**; turn it on once to keep using it. 2D apps, Install File, uploads and porting work as before.
- **Remove My Config** (was Reset to Built-in) turns the mirror off. It used to bring FrameLoad's default mirror back at the next start.
- **A mirror config of your own is the only mirror used.** FrameLoad could fall back to its default mirror when the config's password was plain text or its file was missing, and asked `vrpirates.wiki` for covers although you had chosen another mirror.
- **A game that is running is never updated under you.** A download that finishes while its game runs shows **Ready: Installs when you close** it, and installs by itself a few seconds after you do. Other downloads go on meanwhile. If you uninstall the game before that, its update is canceled. Install File and porting ask you to close the game first, and Play says so while a game is being updated.
- **Install File knows where an app already is.** Inspect chooses the drive the app is on. A second copy on another drive, which would start without your saves, is refused; to change the drive, move the app in the Storage tab.
- **One change to a game at a time.** While a game is being moved, updated, uninstalled or backed up, a second request for it says so, also between the dashboard, a paired phone and `frameload` in a terminal.
- **Games that FramePort keeps in a folder of its own on a card are not moved by FrameLoad.** Such a move lost the way to their files and saves. Move them with FramePort.
- **Installs named after their APK file (FrameLoad v1.3.1 and older) get their package's name** when FrameLoad starts, so their buttons work again. Saves and the Steam shortcut stay.
- **The one-line installer updates an existing FrameLoad.** Run it again to get the newest version, or to repair an install that is broken or was cut off halfway. It never replaces files that are not FrameLoad's. It names the old and the new version, restarts FrameLoad and checks which version answers. While a game runs it does not restart FrameLoad, and tells you how to do that later.
- **Compatibility list:** the team's tested settings always stand. A report counts only once the site has had it for 24 hours, so many made-up ones at once change nothing at first and the site's owner sees them before they do. For other games, settings are recommended only after five headsets played well with them, and a tested game's status changes only after five headsets reported another result. A new game appears once three headsets have reported it or the site's owner approved it. It goes by its package name until three headsets sent the same title or the owner approved one, and its icon appears only after approval.
- **The website no longer shows single sessions**, only results per game and version, and only from three headsets on. Until then a game shows the team's test or Untested, and FrameLoad no longer writes "team test" beside Untested. The privacy policy and the text under **Share compatibility reports** name everything a report contains.

### Fixed
- **Moving a game can no longer lose it.** The copy becomes the game only after it was checked, a failed move removes nothing but its own copy, and a move that was cut off is finished or cleaned up later.
- **With a second folder of a game on another drive, the one you play stays the game.** A copy you made yourself, or what a move by v1.6.0 that was cut off left behind, is no longer started, backed up, updated or moved in its place. The library shows the game once. The Storage tab marks the other folder as **(copy)** and can uninstall it on its own, and uninstalling a game says what is left on other drives. A folder that only looks like such a leftover is set aside, never deleted. While the card with the game is out, FrameLoad asks for the card instead of using the copy.
- **A save backup counts only when it can be read back to its end.** On a full drive, Backup Saves said "Backup saved" for a file that could not be opened. It now says that it failed and why. A backup that lacks files is kept, with a warning. Automatic backups replace an older complete one only once a new complete one is there; of the ones that lack files the newest three stay. A damaged backup is refused before the present saves change.
- **A failed update no longer breaks the game.** FrameLoad checks the free space first and tells you how much is missing. New files replace the old ones only when all of them have been copied.
- **Updates stay on the drive the app is on.** Update All and updates from links installed apps from a microSD card a second time on the default drive, without their data.
- **A microSD card that comes back under another path** keeps its games working: FrameLoad corrects their launcher and Steam shortcut. Uninstalling such a game with **keep saves** backs its saves up again, and updating it leaves one Steam tile that works.
- **Uninstalling with saves kept stops when a game's save folder is missing**, for example because its card is out, instead of taking that for "nothing saved yet". Removing FrameLoad with its games leaves every folder whose saves it could not back up, and names it.
- **Settings are no longer lost when the drive is full.** FrameLoad keeps the old settings, says that the drive is full, and keeps a good copy as `config.json.bak` that takes over when `config.json` is damaged. A wrong value in the file no longer keeps FrameLoad from working. A setting changed while another page loads no longer jumps back, and the install dialog tells you when the drive you picked could not be made the default.
- **A download goes on by itself after the connection was lost**, also after a short sleep or a change of Wi-Fi. It used to give up after about three seconds. The Downloads tab shows it as **Interrupted** with the reason, and other downloads go ahead in the meantime. This is for apps from the app sources and install links.
- **A download that ended early is continued** instead of thrown away or installed half. This too is for apps from the app sources and install links. A file that is gone and a connection that is not secure say what to do.
- Pause and Resume in quick succession, a double Retry or a second Install no longer download and install an app twice. Cancel works until the install begins, and tells you when it is too late.
- **Games that need Meta's runtime get their What Happened window.** For a Quest game that was not ported, the Launch Log, Copy Log, Save Log and Send to GitHub failed and its last session was not recorded.
- **An hour of play is no longer "could not start"** because of one log line about something optional. What Happened names the real ending, and the compatibility list no longer gets a "broken" vote for it. A game that hangs or crashes within minutes of its first picture is named for that as well, and gets the automatic fix after a GPU hang.
- **The fix after a GPU hang stays.** FrameLoad could turn foveated rendering off after a hang and lose that again in the same moment. Settings you save while FrameLoad records a session, or updates, ports or moves the game, stay as well.
- **Live View goes on when a viewer's computer goes to sleep.** A closed laptop lid, a locked phone or lost Wi-Fi could stop it for everyone until FrameLoad was restarted.
- **A FramePort update no longer brings an old adapter back into your games.** If that happened on your headset, the next port installs FramePort again first. A connection that is cut meanwhile no longer makes a port fail. Games ported in between can be ported again with `frameload port <package>`.
- The installer said "successfully installed" although nothing was installed, or although FrameLoad's server had not started. `frameload-installer.sh` notices when it was not downloaded completely.
- `frameload --kill` stops only FrameLoad's own server. After a restart of the headset it could end another program. `frameload uninstall` refuses anything that is not a package name, and exits with an error when nothing was uninstalled.
- Clean Cache also removes unpacked releases whose install failed. Pictures that cannot be loaded show the plain cover in every look. Windows and Linux apps can be installed on the internal storage when another drive is the default.

---

## [v1.6.0] - 2026-10-29

### Changed
- **An update no longer takes Play's place.** A game with an update keeps Play as its main button, with Update beside it (every look), so you can play the version you have first and update when it suits you. The game's page has its own **Update to <version>** button, and hovering Update names the new version and its size.
- **The refresh rate under System is a floor for every game.** A game that asks for more (FrameBridge's "app asked for N Hz") gets more, and a rate set for one game wins over both. Automatic quality's 72 Hz step-back now also lowers a rate that came from the default or from the game's own request. With the default at 90 Hz, games measured on the headset run at 90 fps.

### Fixed
- **Apps that need a newer Android than Lepton's are judged correctly.** Lepton's Android is 11 (API 30), not 14: CineVoid (API 32) was shown as "Should run" and then failed to install with `INSTALL_FAILED_OLDER_SDK`. A VR app that declares more than API 30 now shows **Needs porting first** (porting lowers the declaration), and a 2D app shows **Cannot run** with the reason. Installed games are judged again after the update. Apps built for Android 13 or newer get a warning that they may stop at start even once installed.
- The 2D app catalogs list only apps that install on Android 11.
- **Now Playing and the Freeze Guard show the frame rate again when Lepton's copy of the game's log dies.** FrameLoad then reads the game's container, whose lines look different (`I/FrameBridge( 1234): pacing: …`): the guard saw that the game still drew, but never its fps. In the 90 Hz test, 10 of 18 games showed no fps for that reason.

---

## [v1.5.9] - 2026-10-29

### Added
- **The Freeze Guard measures each game's memory**: what it holds in RAM, its GPU buffers and how many GPU buffers it has mapped, with the peak and how fast they grow (`/api/guard`, kept with every session). A game that runs the headset out of memory now shows why. SWORDS of GARGANTUA: SteamVR's OpenGL bridge inside the game maps about six new GPU buffers a frame, about 25 MB a second, until the headset runs short after about five minutes.
- **Clear OpenGL errors**, a per-game setting for OpenGL ES games whose memory keeps growing because errors the game leaves behind make SteamVR take new memory every frame (FrameBridge clears them before each frame; FramePort's fix for Vader Immortal). It does not help Gargantua, whose leak has another trigger.
- FrameLoad's "Share compatibility reports" links the website's privacy policy.

### Fixed
- **Unreal games' GPU share and memory are read.** Unreal renames its main thread, and with it the process, so FrameLoad never found SWORDS of GARGANTUA's process: its GPU time was never counted and the Freeze Guard judged it blind.

---

## [v1.5.8] - 2026-10-29

### Added
- **Live View is one click away on a paired PC or phone**: a pulsing **Live View** button in the header (every look) and on the Now Playing screen next to Settings. The headset itself never shows them (the server marks pages for paired devices), and System > Self-Test keeps its Live View button.

---

## [v1.5.7] - 2026-10-28

### Added
- **Live View: watch and hear what the person in the headset sees**, on a paired PC or phone. System > Self-Test > **Live View** (or `http://<frame-ip>:5050/live`) plays the headset's picture with its sound in the browser, about a third of a second behind, in FrameLoad's look you picked (all six, Daylight light and dark). Play and pause, sound on and off, volume, a LIVE button that jumps back to now, 480p/720p/1080p and fullscreen (Space, M, F), the game being played in the header, and the delay, encoder and data in tiles below. The headset encodes it once for every viewer with its hardware video encoder (FramePort's fp_venc, which FrameLoad's FramePort install brings along; about 3 % of a core), else in software at low priority, and stops a few seconds after the last viewer leaves. Steam has no such view for the Frame.

---

## [v1.5.6] - 2026-10-28

### Fixed
- **Headset screenshots show the present.** The headset view keeps its last two pictures, so a screenshot could show something already gone (a closed game's title screen); FrameLoad now takes the third. When SteamVR's headset view goes black while the headset is awake (it did while a game ran, until SteamVR reconnected it), FrameLoad restarts it once and takes the screenshot again. Tested in the headset: SWORDS of GARGANTUA's title screen while it ran at 72 fps. `?info=1` also names the state of the service behind the headset view.

---

## [v1.5.5] - 2026-10-28

### Added
- **Headset screenshots.** System > Self-Test > **Headset Screenshot** takes a picture of what the headset shows right now, and `/api/system/screenshot?take=1` does the same for tools (a paired browser or an agent checking a game). FrameLoad reads one frame of SteamVR's own headset view (the "SteamVR" webcam the Frame keeps at /dev/video99) and keeps the last 20. The picture is black while the headset sleeps; `?info=1` says whether it does. The self-test shows whether the headset view is there.

---

## [v1.5.4] - 2026-10-28

### Fixed
- **SWORDS of GARGANTUA no longer hangs on its loading screen.** It deadlocked in SteamVR: Unreal's render thread waited for a new frame without having begun the previous one, while holding a lock the game thread needed. Meta's runtime lets that through, SteamVR's waits for ever. FrameLoad now ports games with its own fix in FrameBridge (FramePort's adapter): when a game waits for a frame again without beginning the last one, it gives the game half a second, then begins and ends that frame itself. Games that never showed a picture are ported again with the fix by themselves. Tested on the headset: the fix stepped in once, then the game ran at a steady 72 fps.

### Added
- **FrameLoad's fixes follow every FramePort release by themselves.** The fixes are source patches in FrameLoad's repository (native/framebridge). GitHub builds them every day for FramePort's newest release with FramePort's own build script and publishes the result; FrameLoad looks up the build for the FramePort on your headset, checks it, and uses it only in place of that exact FramePort's own adapter. Until a FramePort release has a build (usually within a day), games port with FramePort's own adapter, exactly as before.
- Self-test: whether FramePort ports with FrameLoad's fixes.
- **A game whose log copy goes quiet still shows its frame rate.** Lepton's copy of a game's log sometimes ends silently right after the install. The Freeze Guard and the Now Playing screen now ask the game's container itself when a FrameBridge game has shown no frames 20 seconds into its session (SWORDS of GARGANTUA ran at a steady 72 fps while FrameLoad still said "Loading").

---

## [v1.5.3] - 2026-10-28

### Added
- **Automatic quality.** After each session FrameLoad looks at how a ported VR game did: its frame rate against the rate it ran at (FrameBridge's pacing) and how busy it kept the graphics processor. A game that held its rate with power to spare gets one step more resolution next time (up to 1.3x); one that could not keep up steps back, first its extra resolution, then to 72 Hz, then below 1.0x. A hang or crash after a raise undoes it. Your own settings for a game always win, its settings say what automatic quality did and why, and System > Default settings turns it off.
- **Now Playing shows what the game runs with**: its refresh rate, resolution and the headset it is told it runs on, and the frame rate against that rate. **Restart** stops and starts the game (settings apply at a start) and **Settings** opens its settings.
- **FrameLoad Log** (System > Self-Test): FrameLoad's own log, when systemd started and stopped it and why, and any out-of-memory kills, redacted like a session report.
- **Saves are backed up before a game changes.** An update, port or reinstall of a game with saves first makes a backup; FrameLoad keeps the newest three of these per game (backups you make yourself are never removed).
- **Where a stuck game waits.** Stop now records every thread of the game before stopping it: their states, Android's own stack trace and, where it works, debuggerd's. A game that loads forever leaves no crash; this shows where it hangs, and the session's report carries it.
- **Self-test**: whether every ported game sees a Meta Quest 3, and whether SteamVR's per-game settings (the refresh rate) answer.

---

## [v1.5.2] - 2026-10-28

### Added
- **Games see a Meta Quest 3.** Games ported before FramePort 1.4.0 told the game it runs on an Oculus Quest 2, so they picked Quest 2 quality presets and refresh rates. FrameLoad now finds those games (it reads the headset name inside the game's OpenXR loader) and ports them again in the background with the current FramePort, which reports a Meta Quest 3: one game at a time, never while you play, and each only once per FramePort version. A game whose new port fails keeps its working build. Epic Roller Coasters now logs `HeadsetType: Meta_Quest_3` instead of `Oculus_Quest_2`.

### Fixed
- **Games get the refresh rate they ask for.** The Frame only offers the rate its panel already runs at, so a game asking for 90 or 120 Hz (as many do on a Quest 3) was refused and stayed at 72 Hz, and so was FrameLoad's own Refresh rate setting. FrameLoad now sets the rate in SteamVR before the game starts: your Refresh rate for the game, or with Game's choice the rate the game asked for last time, so a game that wants 90 Hz gets it from its second start on. Tested on the headset: Epic Roller Coasters asked for 90 Hz, and its next start ran at a steady 90.2 fps instead of 72. (The rate is learnt from Android's own log, since Lepton's copy of the game's log sometimes stops early.)
- **Background ports never compete with a game.** FramePort's tools (OVRPort, the signing tools) now run at the lowest CPU and disk priority, and a port cut off by a restart is tried again. Epic Roller Coasters hung the graphics processor once while a background port was running.
- The game list says which headset each ported game is told it runs on (`headset`) and the rate it asked for (`game_refresh_rate`).

---

## [v1.5.1] - 2026-10-28

### Added
- **Working or not, per game version.** The compatibility list now keeps a status for each version of a game, each headset's latest session of that version counting once. Once three headsets have played the newest version, its own reports decide the game's status, so an update that breaks a game (or fixes one) shows up instead of hiding behind older versions' results. FrameLoad's library shows the installed version's own status once three headsets played it, and the game's page names the version ("Compatibility list: Not working for version 80").

### Changed
- **A learnt recommendation needs two headsets.** Settings replace the team's tested ones only after at least two headsets played well with them; one odd report decides nothing.

---

## [v1.5.0] - 2026-10-28

### Added
- **Epic Roller Coasters runs.** Its picture froze after the boot animation because the graphics processor hung as the main menu loaded, sometimes even with foveated rendering off. A new per-game setting, **Graphics driver workaround**, changes how the headset's graphics driver (Mesa Turnip) draws: **Direct to memory** skips the tile memory. With it the game passed the main menu at a steady 72 fps in three starts out of three. The other choices (No concurrent binning, No depth pre-pass, No compressed images, Flush after every pass) are there for the next game that hangs.
- **Recommended settings from the compatibility list, learnt from reports.** The list at frameload.crypto90.de now works out which settings a game needs from the players' session reports, for each version of the game: it groups the reports by the foveation and graphics driver settings they ran with and recommends what went best (a hang, crash or freeze counts against the settings it happened with; each headset counts once). Until headsets have reported, the team's own test stands (for Epic Roller Coasters: Foveated rendering Off and Graphics driver Direct to memory). FrameLoad applies the recommendation for the installed version, else the game's newest, from the install on, so a game with a known fix never has to hang first. They sit under your own settings: anything you change for a game wins, and its settings show which values are **Recommended** and which are **Your own**. **Restore recommended settings** in a game's settings drops your own changes again. System → Compatibility List → **Use recommended settings** turns it off. Only settings that make a game run are taken from the list, never taste such as resolution or refresh rate.
- Session reports carry the graphics driver workaround, and the site shows it in each game's sessions. A report now names the settings the session ran with: before, a GPU hang's report carried the fix FrameLoad applied afterwards, as if those settings had hung.

### Changed
- Now Playing no longer flashes Ended when the game blinks out of one poll; the GPU clock shows MHz.
- **Each GPU hang takes the next step.** After a hang FrameLoad turns foveated rendering off; if the game hangs again with it off, it switches the graphics driver to Direct to memory. When both are already set, What happened says so and points to the other driver workarounds and to FramePort.

---

## [v1.4.9] - 2026-10-28

### Added
- **Now Playing screen.** Pressing Play covers the dashboard with the game's own screen: its art and icon, what it is doing (starting Android, loading, running, paused, picture frozen, ended), and three big buttons: **Resume** (closes Steam's menu so the VR game is in front), **Stop**, and **Back to Library** (the game keeps running). Live numbers update every 2 seconds: the game's frame rate, its share of the GPU and the GPU clock, CPU, memory, the hottest of CPU and GPU temperature, and battery, turning amber or red when something runs hot or low.
- The screen also opens by itself when you come back to FrameLoad while a game runs, unless you went Back to the Library from it. A **Now Playing** chip in the header brings it back. When the game ends it says so and closes after a few seconds; if the session ended badly, What happened follows. A game that cannot start says why on the same screen instead of in a toast.

---

## [v1.4.8] - 2026-10-28

### Fixed
- **What happened no longer blames foveation for every GPU hang.** When a VR game hangs the graphics processor although Foveated rendering is already off, the window now says so: Valve's foveation layer did not cause it, the hang most likely comes from one of the game's own shaders at that point, and only a fix for that game in FramePort helps (copy the log and report it there). Before, it gave the same general advice as any hang. Epic Roller Coasters hung this way when its main menu loaded, with foveation off.
- **The compatibility list is honest about Epic Roller Coasters:** Partial instead of Working. Turning foveation off stopped its early crashes, but its picture can still freeze after the boot animation.
- The website applies the maintainers' list again whenever it changes, not only when its database is created.

---

## [v1.4.7] - 2026-10-28

### Added
- **Every look shows the compatibility list's verdict in the library.** Working, Partial or Not working from frameload.crypto90.de now appears on each game in all six looks, not only on its page: Big Picture puts a small pill on the poster, Spatial a coloured dot on the icon (and in what a screen reader says), Showcase a badge on the shelf tile and a line under the big title, Neon a badge on the card, Command Center a chip in the Status column, and Daylight a pill on the card in light and dark. A game that cannot run, needs porting or has an update keeps showing that first.

### Fixed
- The library badge added in v1.4.4 showed in none of the looks: each look draws its own cards.

---

## [v1.4.6] - 2026-10-28

### Added
- **The compatibility list is linked.** System → Compatibility List has an **Open the Compatibility List** button, and a game's page links to its own entry on frameload.crypto90.de. The README has it at the top and in a section of its own.

---

## [v1.4.5] - 2026-10-28

### Added
- **Game icons on the compatibility list.** frameload.crypto90.de shows each game's icon in the list and on its page. With **Share compatibility reports** on, a report carries the game's launcher icon while the list has none for it: the icon FrameLoad took from the APK or downloaded, never a placeholder it drew. The site keeps the first icon of a listed game, re-drawn as a plain 128 × 128 PNG.

---

## [v1.4.4] - 2026-10-28

### Added
- **Compatibility list.** FrameLoad's own website, **frameload.crypto90.de**, lists which games work on the Steam Frame: Working, Partial, Not working, with notes and the best settings, from the team's tests and players' reports. Its source is in `website/` (PHP and SQLite).
  - The library shows each game's status on its card, and the game's page shows the notes and best settings. FrameLoad fetches the whole public list every few hours, never which games you have. Switch it off under **System → Compatibility List**.
  - **Share compatibility reports** (off until you turn it on): after each session the headset sends the game, how long it ran, whether it showed its picture, how it ended and its settings, with a random id made once on the headset. No name, account or log.

---

## [v1.4.3] - 2026-10-28

### Added
- **Releases with an install.txt are installed completely.** Some catalog releases carry their own install steps (Rookie's install.txt), with their data packed in `_bin.7z`: PortalVR's Source engine files go to `/sdcard/source`. FrameLoad now carries out those steps on the game's own storage: it unpacks the release's `_bin` archive, copies what `adb push` names, makes the folders `adb shell mkdir` names, and leaves installing the APK to itself. Permissions such as `appops set` and `pm grant` for the game's own package are set in its container at each start, and nothing else from a release ever runs there. Games already installed get this on the first start after the update when their release is still on the headset.
- **Install File shows what an install would leave out.** Inspecting a folder lists the files neither the APK nor the OBB data would take, and the release's own instructions (install.txt, release.manifest), so data in an unexpected place no longer goes missing silently.

### Changed
- **Presets combine.** Sharper and 120 Hz can now be on together: each preset sets only its own values, every preset that matches the settings is lit, and pressing a lit one turns it off. Presets no longer switch foveated rendering back on for games where FrameLoad turned it off.

### Fixed
- **A stopped or frozen game's report had no Android log.** Lepton saves the log only after the game's container is gone, which fails when Stop or Freeze Guard ended it. FrameLoad now copies the log before stopping the game.
- 7-Zip no longer waits forever for the password of an encrypted archive.

### Known issues
- PortalVR installs completely now but still stops at its start: it needs "all files access", which Lepton's Android cannot grant from outside (it has no `appops` service).

---

## [v1.4.2] - 2026-10-28

### Fixed
- **Games that hang the graphics processor get foveated rendering turned off.** Valve's foveation layer makes the Steam Frame's graphics processor hang in some games: Red Matter 2 hung after about 40 seconds and Epic Roller Coasters crashed in the graphics driver after 30, and both ran at a steady 72 fps for minutes once Foveated rendering was Off. When a VR game's session ends with the graphics processor hung, FrameLoad now sets that game to Foveated rendering: Off and says so in the What happened window. Games already set to Off, and games FramePort installed, are left alone.
- **Games whose Steam shortcut was lost or kept an older id did not start from Play.** FrameLoad asked Steam to start the id in its own records, which Steam ignored when its shortcut had an older id (the game was renamed), or when Steam had written its older list back on exit and dropped the shortcut (TriptoVR never started). Play now uses the id of the shortcut Steam actually has; a game whose shortcut is gone is started directly and its shortcut is written again (it is back in the library after Restart Steam).
- **"The game asks for OpenXR 1.1" was reported for games that do not.** Unity asks for OpenXR 1.1 first and continues with 1.0; the loader's line about that was taken as the failure, so Epic Roller Coasters and Rick and Morty were reported as needing OpenXR 1.1 when their data was missing.
- **New explanations in the What happened window:** "The game's data files are missing" (Unity's "RuntimeData is null" and missing OBB data), and "The app needs an Android service that Lepton does not have" (Vision Player Pro asks for NsdManager, which Lepton's Android lacks, and stops at start).
- The GPU use of a game read up to 1,900 % for a moment when FrameLoad found another of its graphics devices; that reading could keep a frozen game from being stopped for one check.

---

## [v1.4.1] - 2026-10-28

### Fixed
- **Games from the catalog were installed without their data.** Mirror releases keep a game's OBB folder beside its APK (`<release>/<package>/`), but the installer only looked for `Android/obb` and `obb`, so only the APK was installed. Games that need their data then quit at start or ran without it: Red Matter, Red Matter 2, Marvel's Iron Man VR, SWORDS of GARGANTUA, Space Pirate Trainer DX, Vampire Survivors VR, Walkabout Mini Golf, Epic Roller Coasters ("RuntimeData is null"), Rick and Morty Virtual Rick-ality and others.
  - New downloads install the whole folder, including OBB files with other names (`Audio_<lang>.obb`, `overflow1.<package>.obb`) and folders without OBB files (`files/`).
  - Games already installed get their data on the first start after the update: the left-behind folder of the installed version is moved in from FrameLoad's download folder. Nothing has to be downloaded again.
- **Extracted downloads were never deleted** and kept a second copy of every catalog game in `~/.local/share/frameload/data`. They are now removed once the game is installed (when "delete cache after install" is on, the default).
- **The Freeze Guard's memory limit never applied** on SteamOS's podman ("healthcheck-timeout must be at least 1 second"). FrameLoad now writes the limit into the game container's own cgroup when `podman update` refuses.
- A failed install after a mirror download no longer shows "Installed & Ready to Play" under the error.

---

## [v1.4.0] - 2026-10-15

### Changed
- **Free space, CPU and memory in every look.** Big Picture (the default) and Showcase showed none of them, and no look showed memory.
  - Big Picture: in the bottom bar, between the activity and the button hints. On windows narrower than 1400 px only the A and B hints stay, so nothing overlaps.
  - Showcase: in the top bar. The tabs get a row of their own below 1440 px, so they are no longer cut off.
  - Spatial: RAM joins its status dock.
  - Neon: shows RAM beside CPU. On windows narrower than 1720 px free space, CPU and RAM show as short figures and Stop drops the game's name (it stays in the tooltip, as on Show), so battery, Show, Stop, Porting and an update still share one row.
  - Command Center and Daylight: each gets a RAM figure next to CPU.
  - Pressing free space opens Storage; pressing CPU or RAM opens Performance.

### Fixed
- Neon and Daylight drew the keyboard button of the search field twice.

---

## [v1.3.9] - 2026-10-15

### Added
- **Send to GitHub.** One press in the What happened window or the Launch Log turns the game's report into a GitHub issue, so crashes found while testing games can be worked through later.
  - If the same problem of the same game version already has an open issue, the report is added to it as a comment. The same session is never sent twice.
  - If that issue was closed and the problem comes back, a new issue names the old one.
  - It needs your own GitHub token (fine-grained, Issues: read and write), pasted under **System → Crash Reports to GitHub**; FrameLoad comes with none. The token stays on the headset (readable by your user only), is sent only to GitHub and is never shown again. The buttons appear only once a token is set.
- **Reports say more about how a game started:** whether FrameLoad started it through Steam or directly, what became of Steam's menu at the start, each press of Show, and SteamVR's log of the game's OpenXR client. These are now kept with each session, because the next start overwrites them.
- `frameload doctor` (System → Self-Test) checks that Steam's interface answers on 127.0.0.1:8080, which Show and the automatic closing of Steam's menu need.

### Changed
- **Show** checks Steam's menu before and after closing it, and again three seconds later, because Steam can open it again right away.
  - When the menu cannot be closed, or comes back, FrameLoad offers to close its own window instead: the game keeps running alone in front, and FrameLoad opens again from the Steam library.
  - Pressing Show again within two minutes, when the game still cannot be seen, offers the same.
  - When Steam's interface does not answer at all, FrameLoad says so instead of the general message.
  - Every press is written to `show.log` in the game's folder.

---

## [v1.3.8] - 2026-10-15

### Added
- **"What happened" window.** When a game crashes, hangs the graphics processor, runs out of memory, cannot start, closes right after starting, or is stopped by the Freeze Guard, FrameLoad says why in plain words, for example "It crashed (SIGSEGV) in thread RenderThread, inside the headset's graphics driver". It also opens later, when you come back to FrameLoad, until you close it.
  - **Copy Log** puts a report on the clipboard: the game, its version and compatibility, the cause, the crash backtrace and the end of its log, with your home folder, network addresses and account ids removed. **Save Log** saves it to Downloads.
  - A normal quit, Steam's Exit and your own Stop open nothing. "Don't Show for This Game" and a switch on the Freeze Guard card turn the window off.
  - The game launcher now records how each session ended, and asks Lepton to keep Android's crash logs after every session (before, only after sessions under 30 seconds). Games installed earlier get the new launcher automatically.
  - The Launch Log can be copied and saved as well, and a game's page has **What Happened** after an abnormal end.
  - If the headset restarted while a game ran, FrameLoad says so the next time it opens.
- **Show <game>.** When a VR game started from FrameLoad can only be heard, FrameLoad's window (which lives in Steam's menu layer) is in front of it. A **Show** button next to Stop, and in each look's running-game area, closes Steam's menu so the game is in front.
- **Close FrameLoad's window when a VR game starts** (System → Starting Games, off by default), for when Steam keeps its menu in front.
- **More sources for 2D apps:** Browse → 2D Apps now offers F-Droid, IzzyOnDroid (about 900 apps that are not in F-Droid) and Guardian Project, all sources together, and repositories you add yourself (from the headset only, with a warning). Every app list's signature is checked against the source's key; updates come only from the source an app was installed from and only with the same signing key.
- **Phone & PC Access shows the headset's address** on your network, so it no longer has to be looked up.

### Changed
- **Freeze Guard stops a frozen game by default, after 30 seconds** (choices 15 s, 30 s, 1 min, 2 min; before: off, 90 s). Settings saved by v1.3.5-1.3.7 move to the new default once; turning it off afterwards sticks. It does not stop a game while the headset is asleep, the Steam menu is open or the game is still busy drawing (for example on a loading screen), and it now also watches VR games without FrameBridge through their graphics work (stopping those only when it knows the headset is awake and the menu closed).
- The three Freeze Guard switches work independently and say what they do, and the card shows each running game's frames, graphics load and memory limit.
- Steam's menu is closed more reliably when a ported game shows its first picture: FrameLoad also asks the game's container when Lepton stops copying the game's log, and pressing the Steam button while a game loads no longer stops it.
- The Launch Log names more causes: Lepton no longer copying the game's log, a hung graphics processor, Steam's Exit, how the game was started, and why Steam's menu was left open.
- **Updating FrameLoad waits while a game runs**: the update restarts FrameLoad's service, which could end a game FrameLoad started itself.
- When Lepton stops copying a game's log, the Freeze Guard reads its frames from the game's container, and never stops a game on missing log lines alone.

### Fixed
- **A game with a busy log looked frozen**: the Freeze Guard read old lines when more than 1 MB had piled up.
- FrameBridge's frame lines ("72.0 fps") were never recognised in the Launch Log.

---

## [v1.3.7] - 2026-10-15

### Fixed
- **Uninstalling from a terminal damaged the Steam library.** `uninstall.sh` removed every non-Steam shortcut up to FrameLoad's own, all FrameLoad games included, never removed FrameLoad's artwork, and deleted the signing keys of ported games without saving them. Piped from curl it cancelled itself at the first question. It now asks its questions on the terminal (also through a pipe) and leaves the work to FrameLoad's own uninstaller, which removes only FrameLoad's shortcut, saves the keys first and keeps them in place if that fails. Games on a drive whose name contains "FrameLoad" keep their shortcuts, also when an older FrameLoad is uninstalled this way.
- **Uninstalling in the headset (System > Clean Uninstallation) did nothing.** It stopped FrameLoad's service first, which ended the uninstall itself. The service is now disabled first and stopped last.
- **A game could be uninstalled although its save backup failed**, after the dialog had said its save data is kept. The game now stays when the backup fails or is incomplete, and its page offers "Uninstall anyway" with the reason. A game that never saved anything still uninstalls normally; Windows and Linux apps, whose data backups do not cover, are only removed after that question. The Storage tab's batch uninstall reports removed and kept games separately, keeps the kept ones selected, and counts the space of games on a microSD card or USB drive.
- **A failed self-update on a git install was reported as done**: it stashed local changes, pulled again without checking the result, and restarted on the old version. It now stops, names the local files that block the update, and leaves everything as it was.
- `frameload uninstall-app` crashed (it now has `--yes` and `--purge-backups`, and keeps save backups by default), and `frameload window` exited with an argument error.
- **Port & Play did nothing with automatic porting switched off**; it now ports the game you pressed it on (fetching the tools first if needed), and only that game: games queued while the switch was on wait until it is on again. A failed port showed as finished in the porting dialog, and one that failed right after the tool download left the dialog waiting without a word.
- **Install links went around the dashboard's checks:** `frameload://launch` started apps that cannot run and games that still need porting; it now refuses the first and ports the second first, as far as the automatic porting switches allow. A confirmed `frameload://sideload` is ported like any other install and keeps the headset awake while it copies.
- **Saving a game's Settings froze every value**, so later changes under System > Default Game Settings never reached it. A game now keeps only the values that differ from the defaults; settings saved by older versions still apply.
- **Games ported or updated while Steam was running were treated as new to Steam**: FrameLoad started them itself (so Steam's Exit could not end them) and listed them as waiting for a Steam restart. Only games Steam really does not know yet count now, and FrameLoad itself is never listed.
- **Only one of a game's OBB files was installed** when a main and a patch OBB lay next to the APK; both are installed now, and an OBB of another app in the same folder is left out.
- **The Steam icon of a game with a downloaded cover was the cover**, not the app's own icon, and the shortcut could point at an icon file that did not exist. The icon now comes from the APK when it has a complete one (an adaptive icon's foreground layer alone is drawn over the app's colours); games installed earlier are redrawn by the dashboard, and WebP icons Steam cannot show are converted.
- **FrameLoad could vanish from the Steam library for good**: Steam writes back the list it read at its start, and only the installer ever wrote FrameLoad's shortcut. Restart Steam Now and `frameload sync-shortcuts` now add it back when it is missing. Neither they nor an update rename a FrameLoad tile you renamed or replace pictures you picked for it any more.
- Launch options you set for a game in Steam (such as `FRAMELOAD_KEEP_DASHBOARD=1 %command%`) are kept when FrameLoad rewrites its shortcut.
- **Installs from the Install File tab or a phone did not keep the headset awake**; they do now, like downloads and ports.
- **Reset Lepton Shader Caches only reached games on internal storage**; it now covers every drive.
- **Move Drive always moved a game to the first other drive**, even one that cannot hold games. It now asks which drive, shows each drive's free space against the game's size, and explains drives that cannot take it.
- **Moving a game left a dead tile in Steam**: a second shortcut was added for the new place and the old one stayed, with the id FrameLoad kept using. The shortcut now moves with the game and keeps its id, pictures and launch options.
- Storage cards called USB drives "SSD"; they show Internal, microSD or USB now.
- Windows and Linux apps were shown as "Lepton (Android VR)" on their page, and the System card promised Windows VR games through WineOpenXR, which FrameLoad never set up. Both now say what really happens: experimental, started with Proton or Wine.
- `install.sh` could add a second `[containers]` table to podman's `containers.conf`, which stops every container from starting; it now adds the keyring line to the existing table.
- `install.sh` installed pywebview where no app-mode browser was found; on Linux it opens no window and kept Firefox from being used. It is no longer installed or counted as a native window.

### Changed
- **README rewritten** for what FrameLoad does today, checked against the code: features, install, opening, updating, uninstalling, a guide, controller bindings, every command, files and settings.
- Messages no longer point to buttons and tabs that do not exist ("Port for Steam Frame", "Sideload", "System & Diagnostics", porting "on a PC"); the Storage menu's keyring item has the same name as the System button, and Big Picture's hint bar says what X does.
- The Storage batch bar's backup checkbox, which nothing read, is gone; the uninstall confirmation asks about the backup.
- The uninstaller also removes the autostart entry and the browser profile of FrameLoad's window, and stops a FrameLoad server that runs without systemd. The in-headset uninstall says what it removes (only FrameLoad's own Steam shortcut) and writes what it kept to the service's log; its end page is readable in every look.
- Release archives include `uninstall.sh`; `frameload --help` prints the command list.

---

## [v1.3.6] - 2026-10-14

### Added
- **Six looks for the whole dashboard**, chosen under System → Appearance and remembered on the headset:
  - **Big Picture** (the new default): looks like SteamOS, with tabs on top, Steam covers, a wide card for the game you are playing and the controller's buttons along the bottom.
  - **Spatial**: a floating glass window with the navigation beside it, the largest targets and a status bar underneath.
  - **Showcase**: the game you played last fills the screen with one big Play or Resume button; the library sits in one row below it.
  - **Neon**: the original FrameLoad look, refined.
  - **Command Center**: a sortable list of everything installed beside a detail panel, with recent games, activity and device status in a side bar.
  - **Daylight**: light and very legible, with a dark version.
  Each look arranges the library its own way; Browse, Install File, Downloads, Storage, System and every dialog follow its colours and type. The page opens directly in the saved look.
- **Fonts are bundled** with FrameLoad (about 400 KB, SIL Open Font License), so the looks work without a network.
- The storage menu (clean the download cache, reset shader caches, repair the keyring) can now be reached with the controller.

### Changed
- An installed game's page shows its wide artwork at the top, and downloads of an installed game show its own icon.
- Plain wording instead of emoji in buttons and messages (they clashed with the new looks).
- The storage sort control has one label, "Sort", and plain option names.

### Fixed
- The web server queues up to 64 waiting connections instead of 5, so a browser opening the page with a dozen parallel requests is not turned away.
- The drawn Steam artwork kept working: its canvas colours are now literal values (canvas cannot read the page's colour variables).

---

## [v1.3.5] - 2026-10-14

### Added
- **Choose where a game goes.** With more than one drive that can hold games, installing from Browse asks where to install, like Steam does: each drive with its free space, drives that cannot hold games greyed out with the reason, and "Always install here" to make it the default. Updates stay on the drive the game is on.
- **Recently Played.** The library starts with the last three games you played, with when and for how long, and can be sorted by recently played, name, install date or size. Each game's launcher records its sessions, so games started from Steam count too.
- **Freeze Guard.** When a game uses up the headset's memory everything stops responding, even the Steam button. FrameLoad now limits each game's memory (SteamVR keeps 2.5 GB), watches memory pressure while a game runs and ends the game before the headset locks up, with a notice saying which game it was. A game that stops drawing frames is reported after 90 seconds; stopping it automatically is a switch, off by default.
- **Keep Awake.** The headset is kept awake while FrameLoad downloads, installs or ports, and on request for an hour or until switched off.
- **CPU and memory in the header**, and a live Performance card (CPU, memory, swap, GPU clock, temperatures, memory pressure).
- **Store pages with screenshots and trailers** for F-Droid apps, from the apps' own metadata; a screenshot opens large.
- **Thumbnails in Downloads**, and a clear state for each download (Downloading, Unpacking, Installing, Installed, Failed) with time left.

### Changed
- **Steam artwork is drawn properly.** FrameLoad takes the app's own launcher icon from its APK (the sharpest version; for adaptive icons the foreground layer), and the dashboard draws poster, banner (now 920x430), hero, logo and icon from the icon, any downloaded cover and the title, replacing the plain colour placeholders. Games installed earlier are redrawn too.
- **Only real drives are listed:** internal storage, the microSD card and USB drives. The Frame's own system partitions no longer show up as storage.
- The Lepton chip in the header appears only when Lepton is missing.

### Fixed
- **Scrolling far down the catalog got slower and slower.** Every page load made FrameLoad check thousands of buttons in a way that laid out the whole page each time (12 s at 2,000 cards, now 4 ms), and the cards were one huge grid. The catalog now renders each loaded page as its own block that the browser skips while off screen, closed dialogs are no longer rendered, and the page background no longer repaints on every scrolled frame.
- **Opening a game's page reflowed the list behind it**: the scroll arrows' gutter disappeared while the dialog was open and the grid changed its column count.
- **FrameLoad's window could leave Firefox running, or open it a second time.** When the window closed, the launcher tried the next way of opening it. It now opens exactly one window with a Firefox profile of its own, closes it when Steam ends FrameLoad, ends when the window is closed, and does not open a second window while one is up.
- **Steam showed no artwork for a game whose shortcut was made under an older title:** grid files were named after the new title's id instead of the id the shortcut has.
- A refused request (for example an upload from a device that is not paired) reached the client as a reset connection instead of the error message.
- An outdated message after sideloading pointed to a "Set Up Porting" button that no longer exists.

---

## [v1.3.4] - 2026-10-08

### Added
- **Scroll arrows.** Whenever a page or dialog is longer than the window, three buttons appear at the right edge: back to top, up and down. A tap moves a step, holding keeps scrolling and speeds up. They need nothing but the laser pointer.
- **More ways to scroll:** the triggers page up and down, a stick click jumps to the top, the D-pad and a single stick scroll when nothing can be focused, Page Up / Page Down / Home / End work everywhere, and pressing the tab you are on returns to its top.
- **Porting shows progress.** The dialog has a progress bar, the elapsed time and the steps (reading, converting, signing, installing) instead of console output; FramePort's output is behind "Show Details" and opens by itself when something fails. A finished port offers "Play Now".
- **Porting in the background is visible:** a chip in the header shows a running job and its percentage and reopens the dialog. Jobs FrameLoad starts by itself (after an install, the first tool download) appear the same way.
- **Steam's menu no longer covers a game that just started.** When a ported game shows its first frame, the launcher closes Steam's Resume / Exit menu through Steam's own interface. A menu you open yourself is never closed; `FRAMELOAD_KEEP_DASHBOARD=1` turns it off. Existing games get the new launcher automatically.
- **Controller Test** (System tab): shows live which gamepads, sticks, buttons, scroll and pointer events reach FrameLoad.
- **Search works on the Library**, and offers to search Browse when nothing matches.

### Changed
- **Library is the first tab** and the one FrameLoad opens with. Tabs are named Library, Browse, Install File, Downloads, Storage and System; the Downloads tab shows how many are running.
- **The tab bar stays on screen** under the header while a page scrolls, and a tab always opens at its top. Reloading stays on the tab you were on.
- **Sized for a headset:** larger text, buttons and checkboxes at least 40 px tall, larger close buttons, a wider scrollbar.
- **Questions are asked inside the page** (uninstall, move, delete, reset shader caches, restart Steam) with large buttons, instead of the browser's own small dialog. Back answers "no".
- **Notifications** are larger, stay longer when they report a problem, do not stack the same message twice and close when pressed.
- **Empty lists say what to do next:** an empty library offers Browse and Install a File.
- **System tab** is ordered by how often a card is needed: Self-Test, Lepton, Porting, Hand Tracking, Phone & PC Access first.
- The header wraps onto a second line when a running game, a porting job and an update all add a chip, instead of squeezing the search box.
- Closing the porting dialog no longer stops FrameLoad from following the job, so a game queued with Port & Play still starts when its port is done.

### Fixed
- **Analog stick scrolling** only worked while the laser pointed at one particular kind of container; it now scrolls whatever is under the pointer, then the open dialog, then the page.
- **Broken cover in a game's page:** placeholders that older versions saved as `poster.png` but were really SVG are skipped, artwork is served as the type its content has, and the cover falls back correctly every time the page is opened.
- With one dialog on top of another, Back, focus and scrolling now belong to the top one.

---

## [v1.3.3] - 2026-10-08

### Changed
- **Porting needs no setup step.** On a Steam Frame, FrameLoad downloads the porting tools (FramePort, a Java runtime, OVRPort, apksigner; about 310 MB on disk) in the background shortly after it starts, and again on demand if a Quest game needs them first. A game sideloaded before the tools are ready is ported as soon as they are.
- **FramePort is kept current:** a weekly check installs a newer FramePort release, which is where per-game fixes arrive.
- **Failed downloads are retried** after six hours instead of at every start, and the porting card shows what went wrong.
- **New switch:** "Download and update the porting tools automatically" (on by default) for metered connections; "Set Up Now" fetches them on request.
- pip's download cache is no longer kept on the headset (44 MB saved).
- **Launch ports first.** Pressing Launch (now "Port & Play") on a game that needs porting ports it and then starts it. Games already in the library, and games that arrive through a download, are ported in the background as well, not only freshly sideloaded ones.
- **A failed port is remembered** and not repeated on every start or every press of Launch; "Port Again" retries, and a FramePort update retries by itself.
- **A game's buttons are at the top of its page**, above the details, so nothing has to be scrolled to in the headset.

### Added
- **Stop.** A running game gets a Stop button on its card and page, and a red "Stop <game>" chip stays in the header. A game FrameLoad starts itself (because Steam has not loaded its shortcut yet) has no exit in Steam, and a hung one could not be closed at all. `frameload stop [package]` does the same from a terminal.
- **Apps that check their own signature are recognised** (SKYBOX VR Player): they are marked "Cannot run" before any time is spent porting them, and are not started. A ported copy is signed with a different key, and such an app stays on its loading screen; getting past that would mean defeating its tamper check, which FrameLoad does not do.
- **Launch log:** names the case where a game started but never showed a VR frame.

### Fixed
- **A game that cannot run could still be launched** and then hang with SteamVR showing "Waiting".

---

## [v1.3.2] - 2026-10-08

### Added
- **Real APK inspection:** A binary `AndroidManifest.xml` / `resources.arsc` reader replaces the byte-pattern guess, so package name, version, app label, launcher activity, VR and hand-tracking declarations are read correctly.
- **Steam Frame compatibility verdict:** Every APK is classed as ready, should run, needs porting first, or cannot run, with the reasons shown in the Sideload preview, the library and the settings dialog.
- **Hand input setting:** Automatic / Controllers / Hands per game, mapped to FrameBridge's `controller_fix`. Games that require hand tracking get hands automatically.
- **F-Droid store:** Categories, summaries and descriptions, version names, installed and update markers, and SHA-256 verification of every download before install.
- **Gamepad control of dropdowns and sliders** in dialogs.
- **On-headset porting of Quest games (experimental):** "Port for Steam Frame" runs FramePort's command line on the headset (OVRPort conversion, FrameBridge adapter, signing) and replaces the game's APK, keeping saves, OBB files and settings. Once set up, a sideloaded game that needs porting is ported automatically after install (switchable); games installed earlier are ported when setup finishes. One-time setup under System & Diagnostics; `frameload port` on the command line.
- **Self-test:** `frameload doctor` and a System & Diagnostics card check Lepton, podman, launcher tools, the Steam library, installed games and the porting setup.
- **Automatic migration of older installs:** on start, games installed by earlier versions get the current launcher, their OBB files moved to where Lepton reads them, and unused files removed. Running games and games installed by FramePort are left alone.
- **`frameload allow-host <name>`** to open the dashboard under an extra host name, with an on-page notice when an address is refused.
- **LICENSE** file (GPL-3.0), matching what the README has always stated.
- **Upload from a phone or PC, and a file browser:** send an APK (with its OBB files) from another device straight to the headset, or pick files in the headset from Home, Downloads and removable drives.
- **Device pairing:** another device on the network is let in once with a six-digit code shown on the headset; paired devices are listed and can be removed.
- **Steam library state:** FrameLoad shows which new games Steam has not loaded yet, starts those itself, and offers a safe Steam restart that rewrites the shortcuts while Steam is stopped.
- **Launch log with diagnosis** for every Android app.
- **F-Droid updates:** "Update N Apps" for installed apps with a newer version in the catalog.
- **Install links ask first:** `frameload://install` and `frameload://sideload` now wait for confirmation in the dashboard.

### Changed
- **Per-game settings rebuilt** on what Lepton and FrameBridge read: foveated rendering, typing window, navigation bar, resolution scale, refresh rate, vibration strength, space warp, play space. The dialog is generated from the server's schema.
- **Launcher (`launch.sh`)** now carries only variables Lepton honours, refuses a second concurrent launch, ends the game when Steam's launcher process is gone, and finds Lepton at start time.
- **OBB files** are placed directly in `lepton-app/obb/`, where Lepton links them from.
- **2D detection:** an unticked "2D window" box means "decide from the APK" instead of forcing VR.
- **Lepton** is treated as part of the Steam Frame; the dashboard no longer prompts to install it.
- **Save backups** now include the app's private storage (`lepton-data/internal`), where most games save, and are made and restored inside podman's user namespace so files owned by the container are included.
- **Self-update** verifies the package against the release's `SHA256SUMS`, refuses unsafe archive entries, checks GitHub every six hours instead of every minute, and restarts FrameLoad even when it does not run as a systemd service.
- **Releases** are published from version tags only, not from every push to `main`.
- **Steam artwork:** real PNG/JPEG files for every slot (the app's icon for F-Droid apps, a generated image otherwise) instead of one cover copied five times or an SVG Steam does not show.
- **Storage:** FAT/exFAT/NTFS drives are refused for games, a missing drive is an error instead of a silent install to internal storage, and a move verifies the copy and never overwrites the destination.
- **Windows and Linux launchers** use the Frame's OpenXR runtime file when present and set `SteamGameId`; both are marked experimental.

### Removed
- **Controls that had no effect:** Quest hardware spoofing, MSAA, anisotropic filtering, CPU/GPU levels, controller model choice, 2D window size presets, and the `local.prop`, `lepton-window.json`, `hand_tracking.json` and `framebridge_hands.conf` files. Lepton reads none of them. Stored values from older versions are discarded.
- **"Synthetic" and "optical" hand tracking modes and the dashboard's WebXR hand engine / input switcher.** They were never connected to an XR session, and the Frame has no camera hand tracking.
- **APK "shim injection":** no shim binaries were ever shipped, so APKs were copied unchanged. Use FramePort to port a Quest game.

### Fixed
- **Security:** any device on the same network could control FrameLoad without a login; other devices now need pairing.
- **Security:** the unauthenticated API answered any website (`Access-Control-Allow-Origin: *`); another site open in a browser could install, uninstall or reconfigure. Requests are now accepted only from the dashboard's own origin, with DNS-rebinding and path-traversal checks on hosts and package names.
- **Cross-site scripting:** catalog names and titles are escaped before they are inserted into the page.
- **Installed Library crash** after the update check returned, and an **endless request loop** for a missing fallback image in the Storage tab.
- **F-Droid:** wrong icon URLs, the newest release offered instead of the suggested one, 32-bit-only apps listed, the catalog re-read from disk on every HTTP request, and completed downloads left in the cache.
- **Settings dialog** stopped filling in after a JavaScript error (`msaVal`).
- **Config defaults** were shared and mutated between instances.
- **Uninstalling a game** could leave files owned by Lepton's container behind and still report success.
- **Uninstalling FrameLoad** deleted the signing keys of ported games; they are now saved to `~/Documents/FrameLoad-signing-keys` and restored by the next porting setup.
- **`frameload://install` links** ignored their address and never reached the running server.
- **Cover lookups** retried three slow addresses on every page load for apps without artwork.
- **Clearing the download cache** could delete a download or port in progress.
- **Moving a game to another drive** replaced Windows and Linux launchers with an Android one and dropped a game's settings.
- **Mod injection and deletion** accepted names and target folders that pointed outside the game's data folder.
- **`run.sh`** passed only some commands through to the command line; `install.sh` now also installs a `frameload` command in `~/.local/bin`.
- **Uninstalling FrameLoad with "delete games"** never cleaned games on a microSD card (it called a function that does not exist).
- **Self-test notice:** the dashboard runs the self-test by itself and shows a notice only when something is wrong.

---

## [v1.3.1] - 2026-10-08

### Added
- **Dynamic Release Notes Engine:** `scripts/build_release.py` and `scripts/github_release.py` now parse `CHANGELOG.md` dynamically per release tag, ensuring every release displays its authentic, version-specific features and fixes.
- **Git Commit History Fallback:** Automatic dynamic extraction from git logs if a release tag does not yet have an entry in `CHANGELOG.md`.
- **Repository-Wide `CHANGELOG.md`:** Comprehensive version history tracking from v1.0.0 through v1.3.1 following the Keep a Changelog standard.
- **Automated Changelog Testing:** Added unit tests in `tests/test_release_notes.py` validating changelog parsing and dynamic release notes generation.

### Fixed
- **Static Release Highlights Bug:** Resolved issue where GitHub release notes repeatedly outputted static boilerplate highlights from v1.0.1 across subsequent releases.

---

## [v1.3.0] - 2026-10-08

### Added
- **Steam Frame Virtual Keyboard Auto-Trigger:** Automatically triggers the SteamOS On-Screen Keyboard (`steam://open/keyboard` and `qdbus` virtualkeyboard) when focusing input/search fields inside VR and Desktop mode.
- **Header Virtual Keyboard Quick Button:** Added quick `⌨️` button in top navigation bar for 1-click manual keyboard activation.
- **`/api/system/keyboard` REST Endpoint:** Dedicated API endpoint to trigger or dismiss the SteamOS on-screen keyboard programmatically.
- **Multi-Word Search Tokenizer:** Token-based fuzzy search across VR and F-Droid catalogs, enabling multi-word queries (e.g. "beat saber", "half life") regardless of word order.
- **Resilient Download Auto-Retry with Backoff:** Network glitches, mirror rate limits, or transient connection drops are automatically retried up to 3 times with exponential backoff before failing.
- **Proton Discovery Expansion:** Added standard SteamOS Proton installation paths (`/usr/share/steam/compatibilitytools.d/`, `~/.steam/root/compatibilitytools.d/`, and Proton-GE custom runtimes).

### Fixed
- **Quest Save Backup Permissions:** Safe recursive permission handling when creating or restoring Quest game saves under rootless container environments.
- **Input Blur Handling:** Keyboard blur events cleanly disconnect to prevent infinite OSK trigger loops.

---

## [v1.2.9] - 2026-10-08

### Added
- **Progressive Fuzzy Catalog Infinite Loading:** Replaced pagination next/previous buttons with smooth, progressive infinite scrolling (36 items per batch) with fuzzy keyword filtering.
- **Live Extraction Progress Tracking:** Real-time percentage indicator and status stream during 7-Zip (`7za`) extraction and package deployment.
- **Interactive Download Pause & Resume:** Full support for pausing, resuming, and cancelling active downloads from both the download queue and bottom HUD bar.

### Fixed
- **Installed Library Fault Recovery:** Solved "Failed to load installed library" error caused by corrupt deployment JSON or missing manifest files with graceful fallback.
- **Update Check Resilience:** Auto-recovers update checker when catalog or library state is partially initialized.

---

## [v1.2.8] - 2026-10-08

### Added
- **VR Input Mode Switcher:** Dedicated VR input selector with 3 configurable modes:
  - `auto`: Automatically falls back to optical hand tracking whenever controllers are turned off or set down.
  - `controllers`: Locks input to Steam Frame Knuckles / physical controllers.
  - `hands`: Locks input to optical hand tracking.
- **VR HUD Input Badge:** Bottom HUD displays active controller status (`🎮 Controllers` vs `✋ Hands`).
- **WebXR Input Mode Listeners:** Automatically reacts to controller connect and disconnect events.

---

## [v1.2.7] - 2026-10-08

### Added
- **1:1 Square Game Card Artwork:** Render all game covers as authentic 1:1 squares with smooth image containment, matching modern VR catalog artwork standards.
- **Enhanced Cover Placeholders:** Clean typographic SVG fallback covers when cover artwork is loading or unavailable.

---

## [v1.2.6] - 2026-10-08

### Added
- **Advanced Catalog Sorting:** Sort games by "Most Downloads", "Least Downloads", "Highest Rating", and "Alphabetical (A-Z)".
- **Sort Selector in Catalog Bar:** Direct UI dropdown for instant re-ordering of thousands of titles.

---

## [v1.2.5] - 2026-10-08

### Fixed
- **Game Card Drag-to-Scroll:** Fixed mouse and VR laser drag scrolling being blocked when initiating a drag on top of game cards.
- **Analog Stick & Thumbstick Scrolling:** Enabled smooth analog stick/joystick scrolling (up/down and left/right) on VR gamepads and Knuckles controllers.
- **Mirror Source Resolution:** Resolved "NetworkError when attempting to fetch sources" by improving mirror failover and request spoofing.

---

## [v1.2.4] - 2026-10-08

### Fixed
- **Steam Frame Firefox Flatpak Sandbox Profile Error:** Fixed "Your Firefox profile cannot be loaded. It may be missing or inaccessible" by launching with dedicated profile paths and environment configurations.

---

## [v1.2.3] - 2026-10-08

### Added
- **26-Joint Meta Quest Skeletal Hand Tracking Bridge:** Full skeletal hand mapping for Valve Roy capacitive sensors and optical camera tracking.
- **WebXR Pinch Navigation:** Pinch-to-click gesture recognition and spatial raycasting.

---

## [v1.2.2] - 2026-10-08

### Added
- **Steam Frame VR Optimizer & Hardware Spoofing Engine:** Hardware ID spoofing (Quest 2/Quest 3/Quest Pro) for Lepton Android runtime compatibility.
- **Dynamic Foveated Rendering (DFR) & Supersampling Controls:** In-headset resolution scaling and refresh rate configuration (72/80/90/120Hz).

---

## [v1.2.1] - 2026-10-08

### Added
- **Chromeless Kiosk Window Runner:** Dedicated SteamOS Gaming Mode (gamescope) runner with session tracking and window PID attachment.

---

## [v1.2.0] - 2026-10-08

### Added
- **Laser-Aim Targeted Scrolling:** Precision VR laser pointer tracking with contextual spatial scrolling.

---

## [v1.1.9] - 2026-10-08

### Added
- **vrSrc Cloudflare Bypass:** Request header spoofing to prevent Cloudflare 403 blocks on mirror downloads.
- **VR Laser Momentum Drag:** Smooth velocity-based momentum scrolling for VR pointers.

---

## [v1.1.8] - 2026-10-08

### Added
- **Mirror Diagnostics Endpoint:** Integrated `/api/mirror/test` endpoint to diagnose connection latency, HTTP mirror headers, and reachability.

---

## [v1.1.7] - 2026-10-08

### Fixed
- **Cloudflare 403 Block Mitigation:** Normalized rclone User-Agent and headers to prevent automated Cloudflare anti-bot blocks on mirror sync.

---

## [v1.1.6] - 2026-10-08

### Fixed
- **Pure Python Downloader Headers:** Added custom browser User-Agent headers to the Python streaming downloader for HTTP mirror compatibility.

---

## [v1.1.5] - 2026-10-08

### Changed
- **Mirror Download Headers:** Configured spoofed User-Agent headers for background rclone jobs.

---

## [v1.1.4] - 2026-10-08

### Added
- **VR & 2D Catalog Selector:** Dedicated UI dropdown selector to switch between Quest VR games and 2D flat Android apps.

---

## [v1.1.3] - 2026-10-08

### Fixed
- **vrSrc Authentication:** Restored API key authentication headers for vrSrc public mirror endpoints.

---

## [v1.1.2] - 2026-10-08

### Changed
- **Catalog Synchronization:** Improved error handling and resilience during catalog index fetch.

---

## [v1.1.1] - 2026-10-08

### Added
- **F-Droid 2D Android Flat App Catalog:** Integration for browsing and sideloading flat 2D Android applications alongside VR titles.

---

## [v1.1.0] - 2026-10-08

### Fixed
- **Mirror UI & Cache Invalidation:** Resolved caching issues and Cloudflare 403 blocks in the Mirror Manager UI.

---

## [v1.0.9] - 2026-10-08

### Changed
- **Mirror Configuration Persistence:** Enhanced local mirror config caching and recovery.

---

## [v1.0.8] - 2026-10-08

### Added
- **Default Mirror Configuration:** Baked-in default mirror settings for instant zero-config catalog access.

---

## [v1.0.7] - 2026-10-08

### Added
- **Dynamic SVG Artwork Placeholders:** Responsive fallback SVG posters when game covers are loading or unavailable.
### Fixed
- **Rclone Auth Validation:** Fixed rclone credentials validation routine.

---

## [v1.0.6] - 2026-10-08

### Fixed
- **Mirror Manager Modal:** Resolved modal UI interaction bug and ensured spoofed mirror is selected by default.

---

## [v1.0.5] - 2026-10-08

### Added
- **Mirror Manager:** Comprehensive UI to manage, switch, and test custom community mirrors and vrSrc integration.

---

## [v1.0.4] - 2026-10-08

### Added
- **Offline VR Catalog Bundling:** Pre-packaged local VR catalog allowing game discovery without active internet connection.

---

## [v1.0.3] - 2026-10-08

### Fixed
- **CLI Import Path:** Fixed relative import error when running the CLI directly and formatted error messages in terminal red.

---

## [v1.0.2] - 2026-10-05

### Fixed
- **Systemd User Scope Bus Connection:** Resolved `failed to connect to user scope bus` error on SteamOS with automatic XDG runtime environment fallback.
- **Multi-Path Steam User Discovery:** Dynamic detection of Steam userdata across SteamOS, Flatpak, and Linux distributions.

---

## [v1.0.1] - 2026-10-05

### Added
- **Steam-Style Storage Manager:** Multi-drive visualizer for NVMe SSD and MicroSD card with 1-click drive migrator.
- **Universal Sideloading Hub:** Sideload Quest APKs/XAPKs, Windows PCVR via Proton ARM64 / FEX-Emu, and Linux native binaries.
- **Beat Saber Mod & Song Manager:** Custom song injector with automated permissions unlocking.
- **On-Device Self-Updating Daemon:** Header alert chip and zero-downtime service reload.

---

## [v1.0.0] - 2026-10-05

### Added
- Initial release of FrameLoad for Valve Steam Frame standalone VR headset.
