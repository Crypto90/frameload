# FrameLoad 🚀

![FrameLoad Banner](docs/images/banner.jpg)

**Install, port, play and manage Android VR games and apps on the Steam Frame, from inside the headset.**

[![Steam Frame](https://img.shields.io/badge/Steam%20Frame-Supported-1b2838?logo=steam&logoColor=white)](https://github.com/Crypto90/frameload)
[![GitHub Release](https://img.shields.io/github/v/release/Crypto90/frameload?color=00f2fe&logo=github&logoColor=white)](https://github.com/Crypto90/frameload/releases)
[![CI/CD](https://img.shields.io/github/actions/workflow/status/Crypto90/frameload/release.yml?logo=githubactions&logoColor=white)](https://github.com/Crypto90/frameload/actions)
[![Platform](https://img.shields.io/badge/Platform-SteamOS%20%7C%20Linux%20ARM64-blue)](#)
[![License](https://img.shields.io/badge/License-GPL--3.0-green.svg)](LICENSE)
[![Compatibility list](https://img.shields.io/badge/Compatibility%20list-frameload.crypto90.de-00f2fe)](https://frameload.crypto90.de/#compatibility)
[![ko-fi](https://img.shields.io/badge/Support-Ko--Fi-ff5e5b?logo=kofi&logoColor=white)](https://ko-fi.com/K3K314GUP?ref=frameload_readme)

---

FrameLoad runs on the Steam Frame itself (SteamOS on ARM64), so no PC is needed. It:
- installs Android apps into Valve's Lepton container, the Frame's own Android runtime;
- ports games built for Meta's Quest runtime with [FramePort](https://github.com/spoopyghosty0/frameport);
- adds everything to your Steam library with artwork;
- watches storage, memory and play time.

Its dashboard is built for the controller's laser pointer in the headset. You can also open it from a phone or PC on the same Wi-Fi.

**Which games work?** See the **[compatibility list at frameload.crypto90.de](https://frameload.crypto90.de/#compatibility)**: every tested game with its status, notes and best settings.

**Contents:** [Looks](#-six-looks) · [Compatibility list](#-compatibility-list) · [Features](#-features) · [Install](#-install) · [Opening FrameLoad](#-opening-frameload) · [Updating](#-updating) · [Uninstalling](#-uninstalling) · [Guide](#-guide) · [Controls](#-controls) · [Command line](#-command-line) · [Files and folders](#-files-and-folders) · [Configuration](#-configuration) · [Support](#-support-the-project)

---

## 🎨 Six Looks

FrameLoad comes in six looks. Pick one under **System → Appearance**. It changes at once and is remembered on the headset. **Big Picture** is the default. Each look arranges the library its own way, and every other screen follows its colours and type. Every look has a layout for a phone.

The dashboard speaks **English and German**. It takes the language your browser asks for; **System → Appearance** has the choice.

| A · Big Picture (default) | B · Spatial |
|:---:|:---:|
| [![Big Picture](docs/images/looks/look-a.jpg)](docs/images/looks/look-a.jpg) | [![Spatial](docs/images/looks/look-b.jpg)](docs/images/looks/look-b.jpg) |
| *Looks like SteamOS: tabs on top, Steam covers, the controller's buttons along the bottom* | *A floating glass window with the navigation beside it; the largest targets* |

| C · Showcase | D · Neon |
|:---:|:---:|
| [![Showcase](docs/images/looks/look-c.jpg)](docs/images/looks/look-c.jpg) | [![Neon](docs/images/looks/look-d.jpg)](docs/images/looks/look-d.jpg) |
| *Your last game fills the screen with one big Play button; the library sits in one row* | *The original FrameLoad look, refined* |

| E · Command Center | F · Daylight |
|:---:|:---:|
| [![Command Center](docs/images/looks/look-e.jpg)](docs/images/looks/look-e.jpg) | [![Daylight](docs/images/looks/look-f.jpg)](docs/images/looks/look-f.jpg) |
| *A sortable list beside a detail panel, for big libraries and managing them* | *Calm and very legible, in a light and a [dark](docs/images/looks/look-f-dark.jpg) version* |

The fonts of the looks are bundled with FrameLoad (SIL Open Font License, see `frameload/web/static/fonts/OFL.txt`), so they work without a network. Game titles and covers in these pictures are examples.

---

## ✅ Compatibility list

**[frameload.crypto90.de](https://frameload.crypto90.de/#compatibility)** lists which games and apps work on the Steam Frame: **Working**, **Partial**, **Not working** or **Untested**, each with notes and the settings that work best. It starts with the FrameLoad team's own tests on the headset and grows from players' reports.

Three switches under **System → Compatibility List**:
- **Show each game's status in the library** (on): on its card and on its page, with a link to its entry. FrameLoad fetches the whole list every few hours and never says which games you have.
- **Use recommended settings** (on): a game gets the settings the list knows it needs, see [Which value counts](#which-value-counts).
- **Share compatibility reports** (off): after a session that says something about the game, your headset sends the game (name, version, engine), when it ended and how long it ran, whether it showed its picture, its frame rate, how it ended, a fix FrameLoad made, its settings, whether it contains FrameBridge, and the versions of FrameLoad, SteamOS and Lepton, with a random id made on the headset. The game's icon goes along while the list has none. It sends no name, account or log.

The site keeps your headset's random id and your address only as one-way hashes. It publishes only results per game, from three headsets on, never single sessions. A report counts 24 hours after it was sent, and a new game appears once three headsets have reported it. Anyone can read the list through its [API](https://frameload.crypto90.de/api.php). The site's source is in [`website/`](website/).

## ⚡ Features

### 📚 Library
- All your games and apps in one place, the ones you played last first, with when you last played and for how long. Games started from Steam count too. Sort by last played, name, install date or size; search filters as you type.
- On a new headset, **First Steps** at the top of the Library shows what is ready and what comes next. It goes away when you are through or press **Hide**; **System → Self-Test → Show First Steps** brings it back.
- **Play** opens the running game's screen with **Resume**, **Stop**, **Restart** and **Settings**, and its frame rate, graphics and processor load, memory, temperature and battery. The chip with the game's name in the header brings it back.
- A game's page has **Launch in VR** (**Open** for a 2D app), **Settings**, **Launch Log**, **Backup Saves** and **Uninstall**, and **What Happened** when its last session ended in a crash or a stop.
- When a game has an update, **Update** stands beside Play: you decide when. Saves are kept.
- A Quest game that still needs porting shows **Port & Play**. A game that cannot run on the Frame shows **Why?** instead of Play.

### 📥 Installing apps
- **Install File:** install an APK, an XAPK, APKS or ZIP bundle, or an extracted game folder. An app that comes in several parts (split APKs) is made into one APK with the porting tools, which takes a few minutes.
  - The built-in file browser covers Home, Downloads, the microSD card and USB drives, so you never type a path on a VR keyboard.
  - OBB files beside the APK are installed with it: loose `main.` / `patch.<version>.<package>.obb` files, or a folder named after the package.
- **Upload from a phone or PC:** open the dashboard on a paired device and choose the APK and its OBB files. They are sent to the headset and inspected, and **Install and Add to Steam Library** installs them.
- **Compatibility check before you install:** FrameLoad reads the APK's binary manifest and its native libraries and gives one of four verdicts (or *Could not be checked* when it cannot read the manifest):

  | Verdict | When |
  | :--- | :--- |
  | *Ready for Steam Frame* | Ported with FramePort, or a 2D app |
  | *Should run* | Native OpenXR |
  | *Needs porting first* | Built for Meta's runtime, no launcher activity, or a VR app that declares a newer Android than Lepton's (Android 11, API 30) |
  | *Cannot run* | 32-bit only, a 2D app that needs a newer Android than Lepton's, only one part of an app that comes as split APKs, or [checks its own signature](#apps-that-cannot-run) |
- **Browse** has two catalogs:
  - **2D apps** from F-Droid, IzzyOnDroid, Guardian Project and repositories you add, see below.
  - **VR games from a mirror.** It is **off until you turn it on** at the headset, under System → Mirror Manager, and FrameLoad contacts no mirror while it is off. The mirror is run by third parties, not by FrameLoad: you are responsible for having the right to download what it offers. Turned on without a mirror config of your own, FrameLoad uses its default mirror, and it also asks `vrpirates.wiki` for covers of apps that bring none (the request names the app). A config of your own needs an https address on the internet and is applied at the headset too.
- **Downloads** can be paused and install by themselves when they finish; an update that finishes while its game runs is installed when you close the game. The list survives a restart of FrameLoad (games from the mirror come back paused). When the connection is lost, downloads from the app sources and from install links go on by themselves once it is back.
- **Install links:** `frameload://install?url=…` (an https link to an `.apk`), `frameload://sideload?path=…` and `frameload://launch?package=…`. A link never installs anything by itself: the dashboard shows where it comes from and waits for you to press **Install**. A launch link does what Play does, but ports a game first only while automatic porting is on (start it again when the port is done).

### 📦 2D apps
- **Sources:** F-Droid (the default), IzzyOnDroid (apps as their developers release them) and Guardian Project (Orbot, Tor Browser and other privacy apps). Choose one in Browse, or **All sources**, where an app listed by several sources appears once and its page shows the others. Nothing is downloaded until you press **Sync Catalog**.
- **Your own repositories:** **Sources** → **Add a Repository** takes any F-Droid repository address (`https://…` or `fdroidrepos://…`, with or without `?fingerprint=`). FrameLoad downloads its app list, checks its signature and shows its signing key before you add it. Only public https addresses are accepted. Sources are added, removed or hidden on the headset itself; a paired phone or PC sees the list only.
- **Signed app lists:** each source's list is used only when it is signed by that source's key, and an older list never replaces a newer one. When a source does not answer, the mirrors its last list named are tried. Every download is checked against the list's SHA-256.
- Only apps Lepton can run are listed: 64-bit ARM apps that install on Android 11. Google's own services (microG's packages) and Xposed modules are left out.
- **Update N Apps** appears when installed apps have newer versions. An app is updated only from the source it was installed from, and only when the new version is signed by the same key. Installing it from another source needs the same key as well; otherwise uninstall it first, after backing up its saves. Apps installed from a file get no updates.
- Apps open as a flat window with Android's navigation bar hidden.

### 🔧 Quest games, ported on the headset
- Games built for Meta's Quest runtime are converted for the Frame on the headset with [FramePort](https://github.com/spoopyghosty0/frameport): OVRPort conversion, the FrameBridge adapter, and signing.
- FrameLoad downloads FramePort and its tools by itself, keeps them current and ports a game right after it is installed. It keeps the original APK, so the game can be ported again. See [Porting a Quest game](#porting-a-quest-game).

### 🥽 Per-game settings
- Foveated rendering, refresh rate, resolution, hand input and more, with the presets *Sharper*, *120 Hz* and *Battery saver*. Only settings the headset actually reads are offered. See [Per-game settings](#per-game-settings).
- **Automatic quality** gives a ported game more resolution when it runs with power to spare, and less when it cannot keep up. See [Automatic quality](#automatic-quality).
- **Recommended settings** from the compatibility list: a game known to hang starts with its fix from the first start on.

### 🎮 Steam library
- **Artwork:** every install becomes a non-Steam game with a poster, banner, hero image, logo and icon. The icon is the app's own from its APK. For the poster FrameLoad looks for a cover on GitHub, at an address that holds the game's package name; **System → Game Covers** switches that off. Whatever is missing is drawn from the icon and the title.
- **New games:** Steam loads new shortcuts only when it starts. FrameLoad starts such games itself in the meantime and offers **Restart Steam Now**, see [When a new game is missing from Steam](#when-a-new-game-is-missing-from-steam). A moved game keeps its tile with its play time, pictures and launch options.
- **Your changes stay:** a name, picture, icon, category or launch option you set for a game's tile in Steam, and hiding it, survive updates, ports, moves and Restart Steam Now.
- **Steam's menu** opens over a game that has just started. When a ported game shows its first frame, its launcher closes that menu; for any other VR game press **Show**. See [Steam's menu over a game that just started](#steams-menu-over-a-game-that-just-started).

### 💾 Storage: internal, microSD and USB
- **Only real drives are listed:** the internal storage, a microSD card and USB drives. Cards with FAT, exFAT or NTFS are shown but cannot hold games: Lepton needs a Linux filesystem such as ext4.
- **Choosing a drive:** with more than one drive that can hold games, installing from Browse asks where to put the game, like Steam does. It can remember your choice as the default. An app you already have stays on its drive when it is updated; to change the drive, move it.
- **Moving games:** **Move Drive** on a game's page shows each drive's free space against the game's size. A running game is stopped first and cannot be started until the move is done. The Storage tab shows how far it is, also when you closed FrameLoad in between, and can cancel it; the headset stays awake meanwhile. The original is removed only once the copy is completely on the drive and holds every file, private saves included. Games that FramePort keeps in its own folder on a card are moved with FramePort.
- **The Storage tab** shows what fills each drive and how much each game takes. There you can move or uninstall several games at once, clean the download cache, reset the shader caches, and restore or delete [save backups](#save-backups). A second folder of a game, such as a copy you made on another drive, is marked **(copy)**; uninstalling it there leaves the game itself alone.

### 🧊 Freeze Guard, Keep Awake and Performance
- **Freeze Guard:** a game that uses up the headset's memory, or whose picture freezes, can leave the whole headset unresponsive, even the Steam button. FrameLoad ends such a game before that happens. See [When a game freezes](#when-a-game-freezes).
- **What happened:** when a game crashes, freezes or does not start, FrameLoad opens a window with the cause in plain words and a report you can copy. See [When a game crashes or is stopped](#when-a-game-crashes-or-is-stopped).
- **Keep Awake:** FrameLoad holds SteamOS's sleep inhibitor while it downloads, installs, ports or moves a game, or backs up or restores saves. You can also keep the headset awake for an hour, or until you switch it off. Whether Steam's own sleep timer on the Frame honours the inhibitor is not confirmed yet; **System → Self-Test** tells you when your headset slept all the same.
- **Performance:** System → Performance shows CPU, memory, swap, GPU clock and temperatures live. Every look keeps free space, CPU and memory in view; pressing one opens Storage or Performance.

### 📱 Phone & PC access
- Open `http://<headset-ip>:5050` on another device on the same network and pair it once with a six-digit code shown in the headset. It can then browse, install and upload like the headset can. See [Opening the dashboard from another device](#opening-the-dashboard-from-another-device).
- **Live View** shows and plays what the person in the headset sees and hears. See [Live View and headset screenshots](#live-view-and-headset-screenshots).

### 🧩 Saves, mods and logs
- **Save backups** hold everything an app has saved. FrameLoad also makes them by itself, before it updates, ports or uninstalls a game. See [Save backups](#save-backups).
- **Mods and Beat Saber custom songs** go into the game's shared storage. See [Mods and custom songs](#mods-and-custom-songs).
- **Launch Log** and **Self-Test** say in plain words why something does not work. The self-test runs by itself when the dashboard opens and only speaks up when something is wrong. See [When a game does not start](#when-a-game-does-not-start).

### 🪟 Windows and 🐧 Linux apps (experimental)
- A Windows program (its folder, a `.zip` or the `.exe`) or a Linux one (AppImage, ELF binary, script, folder or `.zip`) gets a launcher and a Steam shortcut.
  - Install File shows which program will start and lets you choose another one. An `.exe` that needs the files around it is installed with its folder.
  - When an app of the same name is installed, FrameLoad asks whether this is a new version of it or another program.
  - Linux programs have to be built for ARM64. An `.exe` runs with a Proton from your Steam libraries, or Wine; the Launch Log shows which one and how the program ended.
- These launchers have not been verified on a Steam Frame yet. Per-game settings, the Freeze Guard, Stop and save backups do not cover them. Close such an app yourself before you move or uninstall it.

| Porting on the headset | Choosing the drive |
|:---:|:---:|
| [![Porting](docs/images/features/porting.jpg)](docs/images/features/porting.jpg) | [![Install location](docs/images/features/install-drive.jpg)](docs/images/features/install-drive.jpg) |
| **Per-game settings** | **Downloads** |
| [![Settings](docs/images/features/settings.jpg)](docs/images/features/settings.jpg) | [![Downloads](docs/images/features/downloads.jpg)](docs/images/features/downloads.jpg) |

*Big Picture look with example games and drives.*

> [!NOTE]
> Only install games and apps you own or are otherwise allowed to use.

---

## 🚀 Install

On the Steam Frame, open a terminal (Konsole in Desktop Mode, or SSH) and run this as your normal user, not with `sudo`:

```bash
curl -fsSL https://raw.githubusercontent.com/Crypto90/frameload/main/install.sh | bash
```

This puts FrameLoad in `~/Applications/FrameLoad` and sets it up. It makes a git checkout when git is available, and otherwise downloads the latest release. Run it again to update or repair FrameLoad (see [Updating](#-updating)).

**Or with the release installer.** It needs no git (a FrameLoad that was installed with git it updates with git). Run it as a file, not through a pipe:

```bash
curl -fsSLO https://github.com/Crypto90/frameload/releases/latest/download/frameload-installer.sh
bash frameload-installer.sh
```

**Or from a git clone:**

```bash
git clone https://github.com/Crypto90/frameload.git ~/Applications/FrameLoad
bash ~/Applications/FrameLoad/install.sh
```

To install somewhere else, give the folder to `bash`: `curl -fsSL https://raw.githubusercontent.com/Crypto90/frameload/main/install.sh | FRAMELOAD_INSTALL_DIR=<folder> bash`, or `FRAMELOAD_INSTALL_DIR=<folder> bash frameload-installer.sh`. See [Uninstalling](#-uninstalling) for removing such an install.

### What the installer sets up

1. `keyring = false` in `~/.config/containers/containers.conf`. Without it, rootless podman runs out of kernel keyrings after about 200 game starts.
2. A static 7-Zip in `~/.local/share/frameload/bin/` when none is installed. It is only needed for `.7z` archives.
3. The desktop entry, which also opens `frameload://` links, and the `frameload` command in `~/.local/bin`.
4. The background service `frameload.service` (a systemd user service on port 5050). Where the user's systemd cannot be reached, an autostart entry starts the server instead.
5. **FrameLoad** in your Steam library, with its artwork. If Steam was running, restart it (or switch to Gaming Mode) to see it.

Lepton comes with the Steam Frame; FrameLoad only looks for it. FrameLoad downloads the porting tools by itself later (see [Porting a Quest game](#porting-a-quest-game)).

---

## 🥽 Opening FrameLoad

- **In the headset or Gaming Mode:** select **FrameLoad** in your Steam library.
- **In Desktop Mode:** application launcher → Games → **FrameLoad**, or run `frameload` in a terminal.
- **In a browser on the headset:** `http://localhost:5050`.
- **From a phone, tablet or PC** on the same network: `http://<headset-ip>:5050` (System → Phone & PC Access shows the address). The first time, that device shows a pairing page. In the headset, open **System → Phone & PC Access → Show Pairing Code** and type the six digits on the device.

FrameLoad opens exactly one window, and closing that window closes it. The service keeps running in the background. The window is the first of these that is available:
1. a native window, if Qt WebEngine or WebKit2GTK is installed
2. Chrome or Chromium in app mode
3. Firefox with a profile of its own (full screen in Gaming Mode)
4. the default browser (closing it does not end FrameLoad in Steam; use Steam's Exit)

---

## 🔄 Updating

FrameLoad checks GitHub at most every six hours; **Check for Updates** under System → FrameLoad Updates checks right away. When a new version is out, an **Update** chip appears in the header and a banner on top.

To install it, press **Review & Update** in the banner (or the **Update** chip) and then **Update and Restart**, or press **Update Now** under System → FrameLoad Updates. The page opens the new version as soon as it answers. While a game or app runs, or a game is being moved to another drive, FrameLoad does not update, because that restarts it. Your games, settings and save backups are not touched.

- **A git install** pulls the new release's tag with `git pull`. It needs 50 MB of free space. If files you changed in the FrameLoad folder are in the way, the update stops and names them; nothing is stashed or overwritten. If it names files you never changed, delete the folder `~/Applications/FrameLoad` and install again: your games, saves and settings are not in it.
- **A release install** downloads the new release, checks it against the release's `SHA256SUMS` and puts it together beside the installed files. Only a complete one takes their place; if anything fails, the installed version stays as it was. Your own files in the FrameLoad folder stay.

**From a terminal**, run the command from [Install](#-install) again. It updates a git install with `git pull` from `main`, which can be ahead of the latest release, and any other with the latest release. `frameload-installer.sh`, or `git pull` followed by `bash ~/Applications/FrameLoad/install.sh`, do the same. If a game or app is running, or a game is being moved to another drive, the new version is installed but the old one keeps running until that is done and you run `bash ~/Applications/FrameLoad/install.sh`, or restart the headset.

---

## 🧹 Uninstalling

**In the headset:** go to System → **Clean Uninstallation** → **Uninstall FrameLoad...**.
1. Choose whether to delete the installed games too (off by default) and whether to keep the save backups (on by default).
2. Type `UNINSTALL` and confirm.

**From a terminal**, it asks the same questions:

```bash
curl -fsSL https://raw.githubusercontent.com/Crypto90/frameload/main/uninstall.sh | bash
```

To answer them on the command line instead, pass options like this: `curl -fsSL https://raw.githubusercontent.com/Crypto90/frameload/main/uninstall.sh | bash -s -- --yes`.

| Option | Effect |
| :--- | :--- |
| `-y`, `--yes` | Do not ask; keep games and save backups unless the options below say otherwise |
| `--purge-games` | Also delete every installed game (internal storage, microSD card, USB drives) |
| `--purge-backups` | Also delete the save backups |
| `--purge-all` | Same as `--yes --purge-games --purge-backups` |

`bash uninstall.sh` in the FrameLoad folder does the same. `frameload uninstall-app [--yes] [--purge-games] [--purge-backups]` asks only one y/N question (none with `--yes`): games and save backups are kept unless you pass the options.

If you installed into another folder, run `curl -fsSL https://raw.githubusercontent.com/Crypto90/frameload/main/uninstall.sh | FRAMELOAD_INSTALL_DIR=<folder> bash`, then delete that folder yourself.

**What is removed:**
- the service, the desktop entry and the `frameload` command
- FrameLoad's own Steam shortcut and its artwork
- `~/.local/share/frameload` (except the save backups, when kept)
- the browser profile of FrameLoad's window
- `~/Applications/FrameLoad`

**What stays:**
- Installed games and their Steam shortcuts, unless you choose to delete the games. When you delete them and keep the save backups, a game whose saves cannot be backed up stays installed, and so does a folder in the library that is not named like a game; the uninstaller names it at the end. Update a FrameLoad older than v1.3.7 before you delete games with `uninstall.sh`.
- The signing keys of ported games. They are copied to `~/Documents/FrameLoad-signing-keys` first: an update of a ported game must be signed with the same key, and FrameLoad's next porting setup imports the keys again.

While Steam is running it keeps its own copy of the shortcut list and can write FrameLoad's entry back when it exits. If FrameLoad is still in your library after a Steam restart, remove it there (Manage → Remove non-Steam game).

---

## 📖 Guide

### Per-game settings

Open a game in the **Library** and press **Settings**. Every control maps to something the headset reads. A change applies the next time the game starts. **System → Default Game Settings → Edit Defaults** sets the values every game starts from.

**For every Android app (Lepton)**

| Setting | What it does | How |
| :--- | :--- | :--- |
| Foveated rendering (VR) | *Follow gaze* (default), *Fixed* (cures one-eye jitter in some games) or *Off* | `FDM_DEBUG=disable_offsets` / `VK_INSTANCE_LAYERS=""` for `lepton start` |
| Refresh rate (VR) | *Game's choice* (default), 72, 80, 90, 96, 108, 120 or 144 Hz | SteamVR's refresh rate for this game, set before it starts, and FrameBridge's `refresh_rate` |
| Graphics driver workaround (VR) | For games that hang the graphics processor: *Direct to memory* (costs some speed), *No concurrent binning*, *No depth pre-pass (LRZ)*, *No compressed images*, *Flush after every pass (slow)* | `debug.mesa.tu.debug` boot property (Mesa Turnip) |
| Allow typing (VR) | Shows the app's Android window behind its VR view, so Steam's keyboard reaches it | `lepton-show-flatscreen` marker |
| Hide Android navigation bar (2D, on by default) | Removes Android's back / home / recents bar | `qemu.hw.mainkeys=1` boot property |

**For games ported with FramePort (FrameBridge adapter)**

| Setting | Values | FrameBridge key |
| :--- | :--- | :--- |
| Hand input | Automatic, Controllers, Hands | `controller_fix` |
| Resolution scale | 0.5x - 2.0x | `scale` |
| Vibration strength | 0 - 1 | `haptic_scale` |
| Turn off space warp | on / off; for a picture that flickers or smears | `hide_space_warp` |
| Clear OpenGL errors | on / off; for OpenGL ES games whose memory keeps growing | `gl_error_clear` |
| Keep the play space still | on / off; for menus that jump to where you look | `stable_local` |

FrameLoad writes only the keys whose value differs from the adapter's default into `settings.conf` and `framebridge.conf`, and leaves every other line of those files alone. For an APK without the adapter these controls are greyed out, because nothing would read them. A game that FramePort installed keeps FramePort's launcher: there only the settings in this second table work, and the others are changed in FramePort.

**Presets:** *Game defaults*, *Sharper* (1.3x), *120 Hz* and *Battery saver* (0.85x at 72 Hz). A preset sets only its own values, so *Sharper* and *120 Hz* can be on together. Pressing a lit one turns it off.

**What is deliberately not here:** Lepton offers no way to change Android's system properties per game. So a launcher cannot spoof a Quest model, force MSAA or anisotropic filtering, or set CPU/GPU levels.

#### Which value counts

For each setting, the first of these that has a value:
1. **Your own** setting for the game. A game keeps as its own only what you set differently from the values below; everything else goes on following them.
2. What [automatic quality](#automatic-quality) learnt for this game.
3. What the [compatibility list](#-compatibility-list) **recommends** for the installed version, else for the newest. These are only settings that make a game run (foveated rendering, the graphics driver workaround, space warp, play space), never resolution or refresh rate. They apply from the install on, so a game known to hang starts with its fix. A game's settings show which values are **Recommended**. System → Compatibility List → **Use recommended settings** turns them off.
4. Your defaults under **System**.

The refresh rate has one more rule: unless you set one for the game, it gets the higher of your default and the rate it asks for. FrameLoad learns what a ported game asks for while it runs, so this works from its second start on.

After a hang of the graphics processor FrameLoad changes the game's settings by itself: first it turns foveated rendering off, and if the game hangs again, it sets the graphics driver workaround to *Direct to memory*.

**Restore recommended settings** in a game's settings drops your own values for it, and automatic quality begins again.

#### Automatic quality

After each session FrameLoad looks at how a game it ported did, and adjusts it for the next start:
- It held its frame rate and left the graphics processor idle almost half of the time: a step more resolution (0.1x), up to 1.3x.
- It could not keep up: the extra resolution goes first. When it was too slow twice in a row, it runs at 72 Hz, and then below 1.0x (0.8x at least) if the graphics processor is what holds it up. It gets its own refresh rate back once it runs well again.
- It hung, crashed or froze with extra resolution: back to 1.0x. FrameLoad does not go back to a step that went wrong.

It needs at least a minute and a half of play to judge. A game's own settings always win, and a resolution you set for all games under System switches this off for the resolution. The game's settings say what was changed and why. An update or a new port of the game begins again. **System → Default Game Settings → Edit Defaults → Automatic quality** turns it off.

### Porting a Quest game

There is no setup step. Shortly after FrameLoad starts on a Steam Frame, it downloads the porting tools in the background, once (about 310 MB on disk in total):
- FramePort's command line, into `~/.local/share/frameload/frameport-venv`
- a Java runtime, OVRPort and apksigner, into `~/.local/share/frameload/frameport-home`

It checks weekly for a newer FramePort, because that is where per-game fixes arrive.

1. **Start a port.** Install a Quest game, or press **Port & Play** on one that is already in your library. If it was built for Meta's runtime, it is ported right after it is installed, or before it starts.
2. **Follow it, or don't.** The dialog shows a progress bar and the step the port is on, with FramePort's own output behind **Show Details**. A big game takes several minutes.
   - You can close the dialog with **Run in Background**: the port keeps going, and its progress stays on screen (a chip in the header, or the look's status area).
   - A game you pressed Port & Play on starts by itself when the port is done, as long as FrameLoad's window stays open.
   - If the tools are not there yet (in the first minutes after installing FrameLoad, or without a network), they are fetched first and the game is ported as soon as they are ready.
3. **If a port fails,** the game shows **Port Again**. FrameLoad does not retry it by itself until FramePort has been updated.
4. **The original APK is kept** as `unported.apk` next to the game. `frameload port <package>` ports it again by hand.

**Ported again by itself:** while no game runs and automatic porting is on, FrameLoad ports a game again when a newer FramePort helps it: one that is still told it runs on a Quest 2 instead of a Quest 3 and so picks lower quality, or one that never showed a picture or crashes with an older fix. A game an older FrameLoad ported with its own fix for loading screens shows **Port Again** on its page: press it if the game crashes while it loads. Your saves stay.

Two switches on the **Quest Game Porting** card in System turn off the automatic port and the automatic download of the tools (useful on a metered connection). With them off, nothing is ported or downloaded until you press **Port & Play** on a game or **Set Up Now** on the card; games installed before you switched it off wait until you ask for them too.

Whether a given game runs after porting is decided by FramePort's patches for it, so game-specific fixes belong in FramePort's catalog. Only its "Unity: turn off MSAA" fix is not available on the Frame: it needs a C compiler, which SteamOS does not ship.

Command line: `frameload port --setup`, `frameload port <package>`, `frameload port --status`. To use an existing FramePort install instead, set `porting.frameport_command` in `config.json`.

### Steam's menu over a game that just started

FrameLoad's window lives in SteamVR's dashboard, the same layer as Steam's menu. A VR game appears behind it, so until that layer is closed you stay in FrameLoad and only hear the game.

**Show &lt;game&gt;** closes Steam's menu the way Steam's own Resume does, then checks after one and after three seconds that it stayed closed. While a VR game runs you find it
- as **Resume** on the running game's screen, which the chip with the game's name in FrameLoad's header opens;
- on the game's page, and where each look shows the running game.

If the headset shows black after Show, the game itself is not drawing. When Show does not help:
- If Steam's menu cannot be closed, or comes back right away, FrameLoad offers to **close FrameLoad's window**. The game keeps running alone in front; open FrameLoad again from your Steam library to stop it.
- If the menu closed but you still only hear the game, press **Show** again within two minutes: FrameLoad offers the same.
- If FrameLoad cannot reach Steam's interface at all (127.0.0.1:8080), it says so.

**Automatically.** When a ported game shows its first frame, its launcher closes Steam's menu by itself. It stops as soon as you open the menu yourself with the controller's Steam button (presses made while the game was still loading do not count), and gives up when the menu comes back ten times within 15 seconds. The game's **Launch Log** says what became of the menu. A game that was not ported does not report its first frame, so for it only Show helps.

**Close FrameLoad's window when a VR game shows its first picture** (System → Starting Games, off by default) also does so when Steam's menu keeps coming back. Then nothing of FrameLoad stays in front of the game. Open FrameLoad again from your Steam library: downloads, installs and ports keep running in the background, and Stop still works.

To switch the automatic closing of Steam's menu off for one game, put `FRAMELOAD_KEEP_DASHBOARD=1 %command%` in its launch options in Steam (game → Properties).

### Hand tracking

The Frame does not track bare hands with its cameras. Its runtime exposes `XR_EXT_hand_tracking` with a skeleton driven by the controllers' finger sensors, so hand-tracking games are played holding the controllers. For a game ported with FramePort, the *Hand input* setting decides what the game sees:
- *Hands* passes that skeleton through.
- *Controllers* reports Touch controllers instead.
- *Automatic* chooses Hands only for games whose manifest requires hand tracking.

System → **Hand Tracking in Games** lists the games that use hands.

Playing with bare hands is not possible today: it needs a tracker that reads the headset's cameras and feeds SteamVR, which neither Valve nor FrameLoad ships. Once there is one, a game set to *Hands* should pick it up without changes here.

### When a new game is missing from Steam

Steam reads its shortcut list only when it starts. After an install or a move, a banner shows which games are waiting; after an uninstall, which ones Steam still shows.
- You can start them right away with **Play** in FrameLoad's library.
- Or press **Restart Steam Now**, which appears when FrameLoad can restart Steam safely. It closes FrameLoad's window and any running game, rewrites the shortcuts while Steam is stopped, and starts Steam again.

### Stopping a game

A running game has a **Stop** button on its card, on its page and on the running game's screen, and there is a **Stop** chip in FrameLoad's header. Use it for any game FrameLoad started itself: Steam's "Exit game" does not end a game whose shortcut Steam had not loaded yet, because it was installed or moved to another drive while Steam was running. From a terminal: `frameload stop` stops all running games, `frameload stop <package>` stops one.

### When a game freezes

The **Freeze Guard** (System tab) has three switches that work on their own, all on by default:
- **Stop a game before it runs the headset out of memory:** FrameLoad watches memory pressure while a game runs and ends the game when the headset is about to run out.
- **Limit each game's memory** so SteamVR keeps 2.5 GB.
- **Stop a game whose picture freezes** for 30 seconds (choose 15 seconds, 1 or 2 minutes). With the switch off, FrameLoad still tells you when a picture has frozen.

It covers games started through FrameLoad's launcher, from FrameLoad or from Steam. How FrameLoad tells that a picture froze:
- A game ported with FramePort reports its frames about every 5 seconds. When the reports stop, FrameLoad waits while the headset is asleep, while the Steam menu is open and while the game keeps the graphics processor busy. It waits up to 2 minutes while the game is in the background, or while it still loads (reads its files or computes).
- Other VR games are judged by their graphics work. FrameLoad only stops one when it can tell that the headset is in use and the Steam menu is closed; otherwise it tells you, and you decide whether to press **Stop**.
- 2D apps are never judged by their picture.

### When a game crashes or is stopped

FrameLoad opens a **What happened** window when a game:
- crashed, hung the graphics processor or ran out of memory
- was stopped by the Freeze Guard
- could not start, or closed within a minute without showing a VR picture
- was running when the headset restarted

It names the cause in plain words (for example "It crashed (SIGSEGV) in thread RenderThread, inside the headset's graphics driver (libgallium_dri.so)") and shows the log lines that say so. The window waits until no other dialog is open and no game is running, and it comes back later if FrameLoad was closed at the time. Normal quits, Steam's Exit game and your own **Stop** are recorded without a window.

- **Copy Log** copies a report for a bug report or a forum post: what happened, the game and FrameLoad versions, SteamOS, Lepton, memory, the crash backtrace and the end of the log. What FrameLoad recognises as personal is removed: your home folder, user and host name, network, hardware and e-mail addresses, account names, Steam and other account ids, serial numbers, Wi-Fi names, tokens and passwords. It knows patterns, so something a game writes in a form of its own can remain: look through the text before you post it.
- **Save Log** saves the full report: on the headset to `~/Downloads`, on a phone or PC as a download.
- **Open Launch Log** shows the log of that session. FrameLoad keeps a copy, because the next start erases it.
- **Send to GitHub** (only once a token is set, see below) shows you the whole text and turns it into a GitHub issue when you press **Send**.
- **Don't Show for This Game** stops the window from opening by itself for that game. For all games, untick "Show what happened when a game crashes or is stopped" under **System → Freeze Guard**.

### Sending crash reports to GitHub

For testing many games: **Send to GitHub** in the What happened window (or the Launch Log) files the game's report as an issue in FrameLoad's repository, to be worked through later.
- **You see everything first.** A window shows the repository and whether anybody can read it, whether the report becomes a new issue or a comment, and the title and the whole text exactly as they will be posted. Nothing is sent before you press **Send**. Look through the text: FrameLoad has taken out what it recognises as personal, but something a game writes in a form of its own can remain.
- The report is the one Copy Log gives. It also has how the game was started, Steam's menu at the start (`dashboard.log`), your presses of Show and SteamVR's log of the game's OpenXR client.
- If the same problem of the same game version already has an open issue, the report is added to it as a comment. Sending the same session twice does nothing.
- If that issue was closed and the problem comes back, a new issue names the old one.
- FrameLoad keeps the text you saw for 15 minutes. If it is older by the time you press Send, or the issue was closed meanwhile, nothing is sent and you see the new text first.

GitHub needs a token for this, and FrameLoad comes with none. Create your own:
1. On GitHub, open **Settings → Developer settings → Fine-grained tokens**.
2. Give it access to the repository only, with the permission **Issues: Read and write**.
3. Paste it under **System → Crash Reports to GitHub** (from a paired PC is easiest) and press **Test**.

The token is kept in `~/.local/share/frameload/data/github_token`, readable by your user only, and is sent nowhere but GitHub. The dashboard never shows it again (only its last four characters). **Remove Token** deletes it from the headset; delete it on GitHub too if you no longer need it.

Issues in a public repository can be read by anyone. Another repository (`owner/name`) can be set on the same card.

### When a game does not start

Open the game and press **Launch Log**. FrameLoad reads the log of the last start and names the cause when it recognises one; the raw log is shown below it, and **Copy Log** and **Save Log** hand it out as a report. Recognised causes include:
- no launcher activity
- a rejected APK
- a game that asks for OpenXR 1.1 or for Meta's runtime
- a crash, or a hung graphics processor
- missing data files, a missing microSD card, or Lepton not found
- podman running out of kernel keyrings

For everything around the game, run **System → Self-Test**, or `frameload doctor` in a terminal. It checks Lepton, podman and its keyring fix, the tools the launcher needs, your Steam library and its interface on 127.0.0.1:8080 (which Show uses), SteamVR's refresh rate and headset view, every installed game and the porting setup. Include its output when you report a problem: `frameload doctor` leaves out your host name, home folder and the like (`--full` prints them). **FrameLoad Log** on the same card shows FrameLoad's own log and why it last stopped.

### Apps that cannot run

Some apps verify their own signing certificate when they start. Porting has to re-sign the APK, so such an app stops at its loading screen (SteamVR shows "Waiting"). FrameLoad marks the ones it knows (currently SKYBOX VR Player) as **Cannot run** and does not start them. Working around this would mean defeating the app's tamper check, which FrameLoad does not do. The same label marks the other apps in the table under [Installing apps](#-installing-apps) that cannot run.

### Opening the dashboard from another device

Requests from the headset itself are trusted. Every other device must be paired once:
- Open the address that **System → Phone & PC Access** shows in the headset, or `http://<name of the headset>.local:5050` where it shows that too. Press **Show Pairing Code** in the headset and type the six digits on the device: it connects with the last one. The headset then says which device came in.
- A code is valid for five minutes and works once. A device that enters five wrong codes has to wait for the next one, while other devices can still use it; after 50 wrong codes from all devices together the code is withdrawn. The headset shows which addresses they came from.
- **Pair only devices you trust:** a paired device has full control of FrameLoad, installing and starting programs included. Only someone at the headset can create codes, remove paired devices, change app sources, allow host names, and turn on the VR game mirror or give it a config (every paired device can turn it off).
- The connection is not encrypted (plain http). Use it only on a network you trust, such as your Wi-Fi at home.
- The list shows when each device was last used, and from which address. A device that was not used for 90 days has to be paired again.

The dashboard answers under an IP address, `localhost` and the headset's own name. To use another host name, run `frameload allow-host <name>` on the Frame; `--remove` undoes it.

### Live View and headset screenshots

**Live View** plays what the person in the headset sees and hears in the browser of a paired phone or PC, about a third of a second behind. Open it with **Live View** in the header or on the running game's screen, or go to `http://<headset-ip>:5050/live`.
- A browser may allow no sound at first: press **Turn sound on**. Space pauses, M mutes, F goes fullscreen, and **LIVE** jumps back to now.
- 480p, 720p (default) or 1080p. Picking another quality changes it for everyone who watches.
- The headset encodes the picture once for all viewers and stops a few seconds after the last one leaves. It uses the Frame's hardware encoder when the porting tools are installed, else the processor at low priority.

**System → Self-Test → Headset Screenshot** takes a picture of what the headset shows right now. FrameLoad keeps the newest 20 in `~/.local/share/frameload/data/screenshots`.

Both show the headset's own view, so the picture is black while nobody wears the headset.

### Mods and custom songs

On a game's page press **Add Mod Files** (for Beat Saber, and for a game that has mods already, **Mods** is open), type the path of a zip, folder or file and press **Inject**, or use `frameload inject-mod <package> <path>`. Everything goes into the game's shared storage, `lepton-data/external/Android/data/<package>/files/`:
- For Beat Saber, everything goes to `CustomSongs/<name>`. One more folder around the song inside the zip is left out.
- For other games, a zip with an `info.dat` or `.ogg`/`.egg` files goes to `CustomSongs/<name>`, anything else to `mods/<name>`.
- On the command line, `--subpath <folder>` picks another folder under `files/`.

The folders are made writable for the container. Whether a game loads them is up to the game or its mod loader.

### Save backups

**Backup Saves** on a game's page writes `~/.local/share/frameload/backups/<package>_save_<date>_<time>.tar.gz`. It holds the app's private storage (`internal/`), where most games save, and its shared storage (`external/`, without OBB files).
- **Every backup is read back to its end** before it counts. One that could not be finished, for example on a full drive, is deleted and reported. One that lacks files is kept, and the message names the first of them.
- **Before uninstalling:** the dashboard makes a backup first; the Storage tab's batch uninstall asks whether to make one. A game whose backup fails, or whose save folder is missing (its card is out, say), stays installed until you choose to uninstall it without a backup. A game that has not saved anything yet is uninstalled without one. Windows and Linux apps keep their data in their own folder, which backups do not cover, so they are only uninstalled after that question.
- **Before an update, a port or a restore** FrameLoad makes one by itself, without the app's caches. It keeps the newest three of each kind per game and all of the last 7 days, and deletes the oldest when all of them take more than 10 GB (the newest of each game stays). When less than 1 GB would stay free on the internal storage, it skips the one before an update, unless the saves are small, and says so in the Storage tab. Backups you made, and the ones from uninstalling, stay until you delete them.
- **Storage → Save backups → Restore** puts the game's own folders back to exactly the state of the backup: files made since then are gone, songs and mods included. Other shared folders only get back what the backup has. The game must be closed and installed. The present state is backed up first; when that or anything else fails, nothing changes. When some of the present files cannot be read (a worn card, say), the restore goes on, the old files stay in `lepton-data/old-saves~<id>`, and FrameLoad says so. A backup made by FrameLoad v1.3.1 or older only has the shared storage: the private saves stay as they are then, and FrameLoad says so.
- **To restore by hand,** make sure the game is stopped, move its present private saves aside (a newer file left beside an older one can spoil a save) and unpack the backup (one from v1.3.1 or older has no `internal/` folder: skip the first command then):

```bash
podman unshare mv <game folder>/lepton-data/internal/<package> <game folder>/lepton-data/old-saves
podman unshare tar -xzf ~/.local/share/frameload/backups/<file>.tar.gz -C <game folder>/lepton-data
```

The game folder is `~/Applications/quest-frame/<package>`, or `<drive>/quest-frame/<package>` for a game on a microSD card or USB drive.

---

## 🎮 Controls

| Control | Action |
| :--- | :--- |
| **Laser + trigger** | Click |
| **Laser drag** | Drag a list, page or dialog to scroll it; a flick keeps it moving |
| **Scroll arrows (right edge)** | Appear whenever a page or dialog is longer than the window: **back to top**, **up**, **down**. Tap for a step, hold to keep scrolling. On a phone you swipe instead, so they are not shown there |
| **A** | Select (on a drop-down: the next option; on a text field: start typing) |
| **B** | Back: closes the top dialog or leaves a text field |
| **X** | On a card with an action button (Browse in every look, the library in Neon and Daylight) it presses that button: Play, Open, Download, Install, Update, Port & Play, Stop, or Why? on a game that cannot run. Elsewhere it acts like A |
| **Y** | Search (not while a dialog is open) |
| **LB / RB** | Previous / next tab (not while a dialog is open) |
| **LT / RT** | Page up / page down |
| **Stick click** | Back to the top |
| **D-pad / left stick** | Move the focus. The first press starts at whatever the laser points at. On a slider, left and right change its value |
| **Right stick** | Scroll whatever the laser points at, else the open dialog or the page. The stick of a right-hand controller only scrolls |
| **The tab you are on** | Press it again to return to its top |
| **Keyboard** | Arrow keys and Tab move, Enter or Space selects and opens a drop-down, Esc goes back, Page Up / Page Down / Home / End scroll. On a drop-down you reached with Tab, up and down change it; left, right or Esc leave it |

Big Picture shows the controller's buttons along the bottom. The other looks show a short button guide after you use the controller. The keyboard button next to the search box opens Steam's keyboard (Steam + X). It also opens by itself when you select a text field; System → Steam Frame Virtual Keyboard switches that off.

If a stick or button does nothing, open **System → Controller Test**. It shows live what the controllers send to FrameLoad: gamepad axes and buttons, scroll events, and pointer presses. A browser only reports a gamepad after its first button press. Until then, the scroll arrows work with the laser alone.

---

## 💻 Command line

The installer puts a `frameload` command in `~/.local/bin`. If your shell does not find it, use the full path `~/.local/bin/frameload`.

```bash
frameload                      # open the dashboard window (starts the service if needed)
frameload --daemon             # start the background server only
frameload --kill               # stop the background server
frameload doctor [--full]      # self-test of Lepton, podman, Steam, games and porting (--full: with names and addresses)
frameload info                 # device, Lepton, battery and storage as JSON

# Games
frameload list
frameload install <file-or-folder> [--title "Name"] [--obb <file-or-folder>] [--device <drive-id>] [--flat]
                 [--program <file inside it>] [--exe-only] [--replace <package> | --beside]   # Windows and Linux programs
frameload launch <package>
frameload stop [<package>]                       # all running games without a package
frameload uninstall <package> [--keep-saves]     # --keep-saves: write a save backup first (stops with exit code 1 if it fails)
frameload storage                                # drives and their ids, as JSON
frameload move <package> <internal|drive-id|drive folder>   # internal also goes on with a copy there when the card with the game is gone
frameload sync-shortcuts                         # rewrite every game's Steam shortcut, add FrameLoad's if missing (while Steam is stopped)

# Porting (FramePort)
frameload port --status
frameload port --setup
frameload port <package>

# Per-game settings
frameload tune --list                            # presets and every setting
frameload tune <package>                         # show a game's settings
frameload tune <package> --preset sharp          # default, sharp, smooth (120 Hz), battery
frameload tune <package> --scale 1.3 --refresh 90 --hands controllers --set foveation=fixed
frameload tune --batch battery                   # one preset for every installed Quest game

# Mods, links, access
frameload inject-mod <package> <zip-or-folder> [--name "Song"] [--subpath <folder>]
frameload handle-url "frameload://launch?package=<package>"
frameload allow-host <name> [--remove]

# VR game mirror (only while it is on: System > Mirror Manager)
frameload sync
frameload search "<name>"

# Rarely needed (a command that did not work ends with an exit code above 0)
frameload serve [--host 0.0.0.0] [--port 5050]   # run the server in the foreground
frameload window [--url <url>] [--fullscreen]    # native window only (Qt WebEngine or WebKit2GTK)
frameload uninstall-app [--yes] [--purge-games] [--purge-backups]
```

`frameload --help` lists the commands (all of them except `--daemon` and `--kill`), and `frameload <command> --help` shows a command's options. Drive ids are `internal` or `ext_<name>`, as listed by `frameload storage`.

---

## 📁 Files and folders

**Program and system integration**

| Path | What is there |
| :--- | :--- |
| `~/Applications/FrameLoad/` | The program (a git checkout, or the release files) |
| `~/.config/systemd/user/frameload.service` | Background service on port 5050 |
| `~/.config/autostart/frameload.desktop` | Starts the server instead, where systemd's user bus is not available |
| `~/.local/share/applications/frameload.desktop` | Desktop entry and `frameload://` handler |
| `~/.local/bin/frameload` | The `frameload` command |
| `~/.config/containers/containers.conf` | `keyring = false` for rootless podman |
| `~/.steam/steam/userdata/<id>/config/` | Steam's `shortcuts.vdf` (before it changes the list, FrameLoad keeps the last 5 versions somebody else wrote as `shortcuts.vdf.backup-*` and the first of each of the last 7 days as `shortcuts.vdf.daily-*`) and `grid/` artwork, named by each shortcut's id |
| `~/Documents/FrameLoad-signing-keys/` | Signing keys of ported games, saved when FrameLoad is uninstalled |
| `~/.var/app/<flatpak-id>/frameload-profile/` | Profile of FrameLoad's window in the Firefox, Chromium or Chrome Flatpak |

**FrameLoad's data: `~/.local/share/frameload/`**

| Path | What is there |
| :--- | :--- |
| `config.json` | Settings (see [Configuration](#-configuration)); `config.json.bak` is the last good copy, used when `config.json` is damaged, and `config.json.broken` is a damaged one FrameLoad set aside |
| `paired_devices.json` | Paired phones and PCs (only hashes of their session tokens) |
| `backups/` | Save backups |
| `cache/` | Downloads in progress, bundles being unpacked for an install, porting work folders |
| `data/` | Catalog data, cover thumbnails, and in `releases/` the unpacked copy of a VR game while it is being installed (deleted after a successful install unless `download.delete_cache_after_install` is off) |
| `data/downloads.json` | Downloads that are not finished, so that they are still listed after a restart |
| `data/sessions/` | How each game's last session ended (`<package>.json`) and the logs kept from it (`<package>/`, at most about 7 MB per game; removed when the game is uninstalled) |
| `data/screenshots/` | The newest 20 headset screenshots |
| `data/compat_list.json`, `data/compat_unsent.json` | The compatibility list, and reports that did not get through, sent after the next one (only while sharing is on) |
| `data/keep_awake.json` | How long FrameLoad kept the headset awake, and whether it slept all the same (for the self-test) |
| `data/github_token`, `data/github_reports.json` | Your GitHub token for Send to GitHub (readable by your user only), and which sessions and problems were sent to which issue |
| `data/fdroid_cache.json`, `data/app_sources/` | The downloaded app lists of F-Droid and of the other 2D app sources (one file per source) |
| `uploads/` | Files received from a phone or PC; removed after install, and unused ones when FrameLoad starts and they are older than 24 hours |
| `frameport-venv/`, `frameport-home/` | FramePort and its tools (Java, OVRPort, apksigner, signing keys) |
| `bin/` | 7-Zip and, once the VR game mirror was used, rclone: only the exact files of their releases (checked with a SHA-256 that FrameLoad carries) |
| `chromium-profile/`, `firefox-profile/` | Window profiles for a Chrome, Chromium or Firefox that is not a Flatpak |
| `window.lock`, `window.pid` | Held and written by `run.sh` while FrameLoad's window is open (one window at a time; a game's launcher closes it when System → Starting Games asks for that) |
| `server.log`, `server.log.1` | Server output when it runs without systemd, over several starts (with systemd: `journalctl --user -u frameload`) |

**One game: `~/Applications/quest-frame/<package>/`** (on a microSD card or USB drive: `<drive>/quest-frame/<package>/`)

| Path | What is there |
| :--- | :--- |
| `launch.sh` | The launcher Steam starts |
| `deployment.json` | What FrameLoad knows about the game |
| `settings.conf` | FrameBridge settings |
| `artwork/` | Steam artwork, the APK's own icon and `artwork.json` |
| `launch.log`, `dashboard.log` | Output of the last start; `dashboard.log` ends with what became of Steam's menu over the game |
| `.last_launch` | How FrameLoad started the game last: through Steam, or directly because Steam had not loaded it |
| `show.log` | Each press of Show: what Steam's menu did, and how the game had been started |
| `.last_played`, `.playtime` | Play history |
| `.session_end`, `.launch_error` | How the last session ended (start, end, exit status), and why the launcher could not start Lepton |
| `unported.apk` | The original APK of a ported game |
| `lepton-app/` | `game.apk` and `obb/` |
| `lepton-data/` | The container's storage: `internal/<package>` (private data, most saves) and `external/` (shared storage, `Android/data/<package>/files/`) |
| `lepton-shaders/` | Shader cache |

---

## 🔧 Configuration

Almost everything is set in the dashboard. FrameLoad keeps its settings in `~/.local/share/frameload/config.json`. The running server writes this file back whenever a setting changes, so stop it before editing by hand (`frameload --kill`) and start it again afterwards (`frameload --daemon`). A key that is not in the file has its default. Keys that are not listed here are FrameLoad's own.

| Key | Default | Meaning |
| :--- | :--- | :--- |
| `ui.skin` / `ui.daylight` | `"a"` / `"light"` | The look (`a`-`f`) and Daylight's mode (System → Appearance) |
| `ui.language` | not set | The dashboard's language: `auto` or not set (what the browser asks for), `en`, `de` (System → Appearance) |
| `ui.close_on_vr_start` | `false` | Close FrameLoad's window when a VR game shows its first picture (System → Starting Games) |
| `ui.first_steps` | not set | Whether the Library shows First Steps: `open` or `done`. Not set until you open the dashboard for the first time |
| `keyboard.auto_trigger` | `true` | Open Steam's keyboard when a text field is selected (System → Steam Frame Virtual Keyboard) |
| `mirrors.enabled` | `null` | Use the VR game mirror (System → Mirror Manager). `null` means you have not chosen: off, unless you had applied a mirror config of your own before this setting existed |
| `app_sources.disabled` | `[]` | 2D app sources hidden from Browse (Browse → Sources → Show in Browse) |
| `app_sources.custom` | `[]` | Repositories you added: `id`, `name`, `url`, `fingerprint` (the SHA-256 of the key their app list must be signed with) and `added` |
| `app_sources.order` | `["fdroid", "izzyondroid", "guardian"]` | Order of the sources; an app listed by several sources is shown from the first one in **All sources** unless it is installed from another |
| `download.auto_install_on_download` | `true` | Install a download when it is complete. Only set here, by hand |
| `download.delete_cache_after_install` | `true` | Delete a download once it is installed. Only set here, by hand |
| `artwork.look_online` | `true` | Look for missing game covers on GitHub (System → Game Covers) |
| `game_defaults` | `{}` | Default per-game settings (System → Default Game Settings) |
| `auto_quality.enabled` | `true` | [Automatic quality](#automatic-quality) (System → Default Game Settings → Edit Defaults) |
| `compat.show` | `true` | Show the compatibility list's status in the library (System → Compatibility List) |
| `compat.recommended` | `true` | Use the settings the list recommends |
| `compat.share` | `false` | Share compatibility reports |
| `porting.auto` | `true` | Port Quest games automatically after installing them |
| `porting.auto_setup` | `true` | Download and update the porting tools automatically |
| `porting.frameport_command` | `null` | Use this FramePort executable instead of FrameLoad's own copy (a path, or a list such as `["python3", "-m", "frameport"]`). Only set here, by hand. Up to v1.6.0 it was called `porting.frameport_cli`; that name is no longer used |
| `guard.enabled`, `guard.memory_limit` | `true` | Freeze Guard's memory watchdog and its memory limit |
| `guard.stop_frozen`, `guard.frozen_seconds` | `true`, `30` | Stop a game whose picture froze, and after how long (15, 30, 60 or 120 s) |
| `guard.report_crashes` | `true` | Open "What happened" when a game crashes or is stopped |
| `reports.github_repo` | `"Crypto90/frameload"` | Where Send to GitHub files issues (the token is not in this file) |
| `power.keep_awake_busy` | `true` | Stay awake while FrameLoad downloads, installs, ports, moves or backs up |
| `storage.default_device_id` | `"internal"` | Drive new games go to |
| `storage.custom_paths` | `[]` | Folders FrameLoad offers as drives of their own. Only set here, by hand |
| `server.allowed_hosts` | `[]` | Extra host names (`frameload allow-host`) |

**Environment variables**

| Variable | Effect |
| :--- | :--- |
| `FRAMELOAD_INSTALL_DIR` | Where the installers put FrameLoad, and where `uninstall.sh` looks for it |
| `FRAMELOAD_PORT` | Port the `frameload` command uses to start, open and reach the server (default 5050; the service itself always uses 5050) |
| `FRAMELOAD_WINDOW` | `kiosk` or `normal`, for a Firefox window |
| `FRAMELOAD_KEEP_DASHBOARD=1 %command%` | As a game's Steam launch options: leave Steam's menu open when the game starts |

---

## 🖼️ FrameLoad in your Steam library

FrameLoad adds itself to Steam with its own artwork:

| Poster (`600x900`) | Banner (`920x430`) | Icon (`512x512`) |
|:---:|:---:|:---:|
| ![Poster](docs/images/steam/poster.png) | ![Banner](docs/images/steam/banner.png) | ![Icon](docs/images/steam/icon.png) |

![Hero](docs/images/steam/hero.png)

If FrameLoad is missing from your Steam library, **Restart Steam Now** in the dashboard (shown while new games are waiting) adds its shortcut back together with the games'. So does `frameload sync-shortcuts` run while Steam is stopped, or running `bash ~/Applications/FrameLoad/install.sh` again. A FrameLoad tile you renamed or gave other pictures in Steam is left as it is.

If the dashboard says that Steam's list of an account is damaged, FrameLoad leaves that list alone and goes on with the other accounts. Restarting Steam usually writes a new one; older copies are beside it (`shortcuts.vdf.backup-*`).

---

## ☕ Support the Project

If you love using **FrameLoad** on your Steam Frame and want to support ongoing development, new features, and maintenance, you can support me on Ko-fi:

<p align="left">
  <a href="https://ko-fi.com/K3K314GUP?ref=frameload_readme" target="_blank" rel="noopener noreferrer">
    <img src="https://storage.ko-fi.com/cdn/kofi2.png?v=3" alt="Buy Me a Coffee at ko-fi.com" height="42">
  </a>
</p>

[![Support on Ko-fi](https://img.shields.io/badge/Support-Ko--Fi-ff5e5b?style=for-the-badge&logo=kofi&logoColor=white)](https://ko-fi.com/K3K314GUP?ref=frameload_readme)

---

## 📜 License

GPL-3.0, see [LICENSE](LICENSE). On-headset porting runs [FramePort](https://github.com/spoopyghosty0/frameport) (GPL-3.0), which FrameLoad downloads by itself; the game folder layout follows FramePort's, so both tools can manage the same library. Not affiliated with Valve or Meta.
