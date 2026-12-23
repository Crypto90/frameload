#!/usr/bin/env bash
# FrameLoad: 1-Click On-Device Installer for Steam Frame
set -euo pipefail

say() { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }
ok()  { printf '\033[1;32m ✔  %s\033[0m\n' "$*"; }
err() { printf '\033[1;31m ✖  %s\033[0m\n' "$*" >&2; }
warn(){ printf '\033[1;33m ℹ  %s\033[0m\n' "$*"; }
fail() { err "$*"; exit 1; }

if [[ "$(id -u)" -eq 0 && -n "${SUDO_USER:-}" ]]; then
    fail "Run this as your normal user, not with sudo: FrameLoad lives in your own home folder. Nothing was changed."
fi

# Ensure user runtime environment variables are exported for systemd user bus
if [[ -z "${XDG_RUNTIME_DIR:-}" ]]; then
    USER_UID="$(id -u)"
    if [[ -d "/run/user/$USER_UID" ]]; then
        export XDG_RUNTIME_DIR="/run/user/$USER_UID"
    fi
fi
if [[ -z "${DBUS_SESSION_BUS_ADDRESS:-}" && -n "${XDG_RUNTIME_DIR:-}" ]]; then
    if [[ -S "$XDG_RUNTIME_DIR/bus" ]]; then
        export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
    fi
fi

REPO_URL="https://github.com/Crypto90/frameload"

# This script's folder. Empty when it comes through a pipe (curl ... | bash): that always installs or updates
# FrameLoad's own folder, whatever folder the terminal is in.
SCRIPT_DIR=""
if [[ -n "${BASH_SOURCE[0]:-}" ]]; then
    SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd || true)"
fi

# The version of the FrameLoad in a folder, empty when there is none.
version_in() {
    sed -n 's/^__version__ = "\(.*\)"$/\1/p' "$1/frameload/__init__.py" 2>/dev/null || true
}

# The same for people: a git install also names its commit, because main moves between releases.
describe() {
    local version commit=""
    version="$(version_in "$1")"
    if [[ -e "$1/.git" ]]; then commit="$(git -C "$1" rev-parse --short HEAD 2>/dev/null || true)"; fi
    printf '%s' "$version${commit:+ ($commit)}"
}

# Whether a folder holds a FrameLoad, also a broken one: without its program folder only its scripts are left.
is_frameload() {
    [[ -n "$(version_in "$1")" || -f "$1/frameload/cli.py" ]] || \
        { [[ -f "$1/run.sh" ]] && grep -qsx '# FrameLoad: 1-Click On-Device Installer for Steam Frame' "$1/install.sh"; }
}

# Puts back into $1 what an update moved out without putting the new one in its place: that may be the only copy left.
put_back() {
    local item
    for item in "$1"/.frameload-update.??????/old/*; do
        [[ -e "$item" && ! -e "$1/${item##*/}" ]] || continue
        mv "$item" "$1/" || return 1
    done
}

# Downloads the latest release into $WORK/new, checked against the release's SHA256SUMS. frameload-installer.sh brings its
# release along, in $FRAMELOAD_RELEASE_ARCHIVE.
# $1: "new" for a first install. Only then FrameLoad's main branch will do when no release can be had.
download_release() {
    local line name space="free space on the drive, then run this again."
    if [[ -n "${FRAMELOAD_RELEASE_ARCHIVE:-}" ]]; then
        tar -xzf "$FRAMELOAD_RELEASE_ARCHIVE" -C "$WORK/new" || fail "The release could not be unpacked. Nothing was changed. Check the $space"
        return
    fi
    line="$(curl -fsSL "$REPO_URL/releases/latest/download/SHA256SUMS" || true)"
    line="$(grep -m1 -E '^[0-9a-f]{64} [ *]frameload-v[^ /]+-standalone\.tar\.gz$' <<< "$line" || true)"
    name="${line:66}"
    if [[ -n "$name" ]] && say "Downloading $name..." && \
       curl -fsSL -o "$WORK/$name" "$REPO_URL/releases/latest/download/$name"; then
        (cd "$WORK" && sha256sum -c --status <<< "$line") || \
            fail "The downloaded release does not match its checksum. Nothing was changed. Run this again later."
        tar -xzf "$WORK/$name" -C "$WORK/new" || fail "The release could not be unpacked. Nothing was changed. Check the $space"
    elif [[ "$1" == "new" ]]; then
        curl -fsSL "$REPO_URL/archive/refs/heads/main.tar.gz" | tar -xzf - --strip-components=1 -C "$WORK/new" || \
            fail "FrameLoad could not be downloaded from GitHub. Check the network and the $space"
    else
        fail "The latest release could not be downloaded from GitHub. Nothing was changed. Check the network and the $space"
    fi
}

# Puts FrameLoad into $1: the latest release, or for a first install ($2: "new", else "update") a git checkout when git
# can make one. It is made ready beside the installed files; only a complete one replaces them, and other files in the
# folder stay.
install_files() {
    local target="$1" name item
    WORK="$(mktemp -d "$target/.frameload-update.XXXXXX")" && mkdir "$WORK/new" "$WORK/old" || \
        fail "FrameLoad cannot write to $target. Check the free space on the drive."
    trap 'rm -rf "$WORK"' EXIT

    if [[ "$2" != "new" || -n "${FRAMELOAD_RELEASE_ARCHIVE:-}" ]]; then
        download_release update
    elif ! which git >/dev/null 2>&1 || ! git clone --depth 1 "$REPO_URL.git" "$WORK/new" 2>/dev/null; then
        say "Fetching latest FrameLoad release archive from GitHub..."
        download_release new
    fi
    for item in frameload/__init__.py frameload/cli.py install.sh run.sh; do
        [[ -s "$WORK/new/$item" ]] || fail "The download is not complete ($item is missing). Nothing was changed."
    done

    # From here on the battery may run out at any moment, and the next run goes on from there: the new files are on the
    # drive before an old one goes, an old one stays in $WORK/old until the new one is in place, the program comes first
    # and git's own folder last.
    sync -f "$WORK" 2>/dev/null || true
    trap - EXIT
    trap '' INT TERM HUP  # no stopping half-way
    for name in frameload $(ls -A "$WORK/new" | grep -vx '\.git') .git; do
        [[ -e "$WORK/new/$name" || -L "$WORK/new/$name" ]] || continue  # -L: a link whose target went first
        if { [[ -e "$target/$name" || -L "$target/$name" ]] && ! mv "$target/$name" "$WORK/old/"; } || ! mv "$WORK/new/$name" "$target/"; then
            # shellcheck disable=SC2045  # what the release brings, no spaces
            for name in $(ls "$WORK/old"); do
                [[ ! -e "$target/$name" ]] || mv "$target/$name" "$WORK/new/" || true
            done
            put_back "$target" && [[ -z "$(ls "$WORK/old")" ]] || \
                fail "The new files could not be put into $target. The old ones are in $WORK/old."
            rm -rf "$WORK"
            fail "The new files could not be put into $target. The old ones are back in place."
        fi
    done
    trap - INT TERM HUP
    rm -rf "$WORK"
}

# 0. Self-bootstrapping: from a pipe or outside FrameLoad's folder, install FrameLoad or update it first
if [[ -z "$SCRIPT_DIR" || ! -f "$SCRIPT_DIR/frameload/cli.py" ]]; then
    APP_TARGET="${FRAMELOAD_INSTALL_DIR:-$HOME/Applications/FrameLoad}"
    mkdir -p "$APP_TARGET"
    # One at a time: the dashboard's updater (manager/updates.py) locks the folder, too. 8<&- keeps the lock from curl, git
    # and the server: it must not outlast this script.
    exec 8< "$APP_TARGET"
    flock -n 8 || fail "FrameLoad is being updated already. Wait until that is done, then run this again."
    # An update that was cut off (empty battery, kill)
    put_back "$APP_TARGET" || fail "The last update was cut off, and its files could not be put back into $APP_TARGET."
    rm -rf "$APP_TARGET"/.frameload-update.??????
    BEFORE="$(describe "$APP_TARGET")"

    if [[ -e "$APP_TARGET/.git" ]]; then
        say "Updating FrameLoad ${BEFORE:+$BEFORE }in $APP_TARGET with git${FRAMELOAD_RELEASE_ARCHIVE:+, as it was installed}..."
        # git replaces the files one by one. On a full drive it stops half-way, and then refuses every other update.
        FREE_KB="$(df -Pk "$APP_TARGET" 2>/dev/null | awk 'NR == 2 {print $4}' || true)"
        if [[ "$FREE_KB" =~ ^[0-9]+$ ]] && (( FREE_KB < 51200 )); then
            fail "The drive is almost full. Nothing was changed. Free at least 50 MB, then run this again."
        fi
        # Files changed by hand are never stashed or overwritten: git refuses, and its message says which.
        if ! OUTPUT="$(git -C "$APP_TARGET" pull --ff-only origin main 2>&1 8<&-)"; then
            printf '%s\n' "$OUTPUT" >&2
            err "FrameLoad was not updated, see git's message above."
            fail "If it names files that you have not changed yourself, delete the folder $APP_TARGET and run this again. Your games, saves and settings are not in it."
        fi
        [[ -f "$APP_TARGET/frameload/cli.py" ]] || \
            fail "Program files are missing in $APP_TARGET. 'git -C \"$APP_TARGET\" status' lists them, 'git -C \"$APP_TARGET\" checkout -- .' brings them back."
    elif is_frameload "$APP_TARGET"; then
        if [[ -n "${FRAMELOAD_RELEASE_ARCHIVE:-}" ]]; then
            say "Replacing FrameLoad ${BEFORE:+$BEFORE }in $APP_TARGET..."
        else
            say "Updating FrameLoad ${BEFORE:+$BEFORE }in $APP_TARGET to the latest release..."
        fi
        install_files "$APP_TARGET" update 8<&-
    elif [[ -n "$(ls -A "$APP_TARGET")" ]]; then
        fail "$APP_TARGET holds other files, but no FrameLoad. Nothing was changed. Move them away, or give an empty folder with FRAMELOAD_INSTALL_DIR."
    else
        say "Bootstrapping FrameLoad into $APP_TARGET..."
        install_files "$APP_TARGET" new 8<&-
    fi

    AFTER="$(describe "$APP_TARGET")"
    if [[ -z "$BEFORE" ]]; then
        ok "Downloaded FrameLoad $AFTER"
    elif [[ "$BEFORE" == "$AFTER" && -n "${FRAMELOAD_RELEASE_ARCHIVE:-}" ]]; then
        ok "FrameLoad $AFTER was installed already"
    elif [[ "$BEFORE" == "$AFTER" ]]; then
        ok "FrameLoad $AFTER is the newest version"
    else
        ok "Updated the files from FrameLoad $BEFORE to $AFTER"
    fi

    chmod +x "$APP_TARGET/install.sh" "$APP_TARGET/run.sh"
    cd "$APP_TARGET"
    export FRAMELOAD_PREVIOUS_VERSION="$BEFORE"
    unset FRAMELOAD_RELEASE_ARCHIVE
    exec 8<&-
    exec bash "$APP_TARGET/install.sh" "$@" < /dev/null  # the rest of a piped script is not its input
fi

# The installed server is always on this port; run.sh is told so in case the terminal has another one set.
export FRAMELOAD_PORT=5050
VERSION="$(version_in "$SCRIPT_DIR")"

# The version of the FrameLoad server that runs right now ("unknown": up to v1.6.0 it did not say). Fails without one.
running_version() {
    python3 -c "
import json, urllib.request
with urllib.request.urlopen('http://127.0.0.1:$FRAMELOAD_PORT/api/config', timeout=2) as resp:
    print(json.load(resp).get('version') or 'unknown')
" 2>/dev/null
}

wait_for_server() {  # the same, once a server answers (10 seconds at most)
    for _ in {1..20}; do
        if running_version; then return 0; fi
        sleep 0.5
    done
    return 1
}

# The titles of the games and apps that are open. Fails when that cannot be told.
games_being_played() {
    PYTHONPATH="$SCRIPT_DIR" python3 -c '
from frameload.manager.guard import open_apps
print(", ".join(g["title"] or g["package"] for g in open_apps()))
' 2>/dev/null | tail -n1
}

# The games that the running server is moving to another drive. Up to v1.6.1 it does not tell.
games_being_moved() {
    python3 -c "
import json, urllib.request
with urllib.request.urlopen('http://127.0.0.1:$FRAMELOAD_PORT/api/storage/moves', timeout=2) as resp:
    print(', '.join(move['title'] or 'A game' for move in json.load(resp)['moves'] if move['running']))
" 2>/dev/null || true
}

# A path in the Exec line of a desktop entry. One with special characters is quoted, with what has a meaning there escaped;
# the backslashes are double, because a desktop entry's own escapes are undone before the quotes are read. Any other stays
# as it is: outside a desktop, xdg-open (frameload:// links) does not understand the quotes.
desktop_path() {
    if [[ "$1" =~ ^[A-Za-z0-9_./+:@,-]+$ ]]; then
        printf '%s' "$1"
        return
    fi
    local path="${1//\\/\\\\\\\\}"
    path="${path//\"/\\\\\"}"
    path="${path//\`/\\\\\`}"
    path="${path//\$/\\\\\$}"
    printf '"%s"' "${path//%/%%}"
}

FRAMELOAD_DIR="$HOME/.local/share/frameload"
APPLICATIONS_DIR="$HOME/.local/share/applications"
SYSTEMD_USER_DIR="$HOME/.config/systemd/user"

say "Installing FrameLoad on $(hostname)..."

# 1. Ensure required directories
mkdir -p "$FRAMELOAD_DIR/bin" "$FRAMELOAD_DIR/cache" "$FRAMELOAD_DIR/data" "$FRAMELOAD_DIR/backups"
mkdir -p "$HOME/Applications/quest-frame"
mkdir -p "$APPLICATIONS_DIR" "$SYSTEMD_USER_DIR"

# The README's pictures, which releases up to v1.6.1 brought along: 14 MB that nothing on the headset uses
if [[ -d "$SCRIPT_DIR/docs/images" && ! -e "$SCRIPT_DIR/.git" ]]; then
    (cd "$SCRIPT_DIR/docs/images" && rm -rf features looks steam banner.jpg banner_option?_*.jpg steamframe_*.jpg screenshot_*.png)
    rmdir "$SCRIPT_DIR/docs/images" "$SCRIPT_DIR/docs" 2>/dev/null || true
fi

# 2. Configure podman for Lepton (prevent keyring quota leak)
say "Configuring rootless podman leak fix for Lepton..."
mkdir -p "$HOME/.config/containers"
CONTAINERS_CONF="$HOME/.config/containers/containers.conf"
if [[ ! -f "$CONTAINERS_CONF" ]] || ! grep -qs '^ *keyring *=' "$CONTAINERS_CONF"; then
    # FrameLoad's own fix adds the line under an existing [containers] table instead of declaring a second one.
    PYTHONPATH="$SCRIPT_DIR" python3 -c 'from frameload.system.steamos import ensure_host_podman_fixes; ensure_host_podman_fixes()' || true
    if grep -qs '^ *keyring *=' "$CONTAINERS_CONF"; then
        ok "Configured keyring = false in $CONTAINERS_CONF"
    else
        warn "Could not write $CONTAINERS_CONF; use System > Apply Podman Keyring Leak Fix in the dashboard."
    fi
else
    ok "Podman keyring configuration already optimal"
fi

# 2.5 Ensure standalone static 7-Zip binary exists
if [[ ! -x "$FRAMELOAD_DIR/bin/7za" ]] && ! which 7za 7z >/dev/null 2>&1; then
    say "Setting up standalone 7-Zip archive utility..."
    # Only this exact file of 7-Zip's release is ever run.
    case "$(uname -m)" in
        aarch64|arm64) ARCH=arm64 SHA256=45f467562911ceb817a47f47a39451faaae8f8686caca7898d46f1c78043be33 ;;
        *) ARCH=x64 SHA256=9b3a2edf0644a2b00b0a39ab6843f426128e4a6f6f98c40f8c02a668e5b5b59b ;;
    esac
    TMP_7Z="$(mktemp -d "$FRAMELOAD_DIR/bin/.7zip.XXXXXX" || true)"
    if [[ -z "$TMP_7Z" ]] || ! curl -fsSL -o "$TMP_7Z/7zip.tar.xz" "https://github.com/ip7z/7zip/releases/download/24.08/7z2408-linux-$ARCH.tar.xz"; then
        warn "7-Zip could not be downloaded. FrameLoad works without it, except for .7z archives. Run install.sh again later."
    elif ! sha256sum -c --status <<< "$SHA256  $TMP_7Z/7zip.tar.xz"; then
        warn "The downloaded 7-Zip is not the file FrameLoad expects, so it was not installed. Run install.sh again later."
    elif tar -xJf "$TMP_7Z/7zip.tar.xz" -C "$TMP_7Z" 7zzs && chmod +x "$TMP_7Z/7zzs" && mv "$TMP_7Z/7zzs" "$FRAMELOAD_DIR/bin/7za"; then
        ok "Installed standalone 7za in $FRAMELOAD_DIR/bin/7za"
    else
        warn "7-Zip could not be unpacked. Check the free space on the drive, then run install.sh again."
    fi
    [[ -z "$TMP_7Z" ]] || rm -rf "$TMP_7Z"
fi

# 2.6 Check standalone application window runtime
say "Checking standalone window runtime..."
if PYTHONPATH="$SCRIPT_DIR" python3 -m frameload.web.window --check >/dev/null 2>&1; then
    ok "Native standalone application window engine detected"
elif which chromium google-chrome >/dev/null 2>&1 || \
     (which flatpak >/dev/null 2>&1 && (flatpak info org.chromium.Chromium >/dev/null 2>&1 || flatpak info com.google.Chrome >/dev/null 2>&1)); then
    ok "Standalone App-Mode browser detected"
else
    rm -rf "$HOME/.local/share/frameload/browser_profile" 2>/dev/null || true
    ok "FrameLoad's window will open in Firefox (or the default browser)"
fi

# 3. Create Desktop Entry for SteamOS Desktop Mode
say "Creating Desktop launcher..."
cat > "$APPLICATIONS_DIR/frameload.desktop" <<EOF
[Desktop Entry]
Name=FrameLoad
Comment=On-Device VR Sideloading, Catalog Downloader & Game Manager
Exec=$(desktop_path "$SCRIPT_DIR/run.sh") %u
Icon=${SCRIPT_DIR//\\/\\\\}/frameload/web/static/assets/icon.png
Terminal=false
Type=Application
Categories=Game;VR;Utility;
Keywords=SteamFrame;VR;Sideload;Lepton;
MimeType=x-scheme-handler/frameload;
EOF
chmod +x "$APPLICATIONS_DIR/frameload.desktop"
if which xdg-mime >/dev/null 2>&1; then
    xdg-mime default frameload.desktop x-scheme-handler/frameload 2>/dev/null || true
fi
ok "Created and registered $APPLICATIONS_DIR/frameload.desktop"

# 3.5 `frameload` command for the terminal (frameload doctor, frameload port, ...)
mkdir -p "$HOME/.local/bin"
cat > "$HOME/.local/bin/frameload" <<EOF
#!/usr/bin/env bash
exec $(printf '%q' "$SCRIPT_DIR/run.sh") "\$@"
EOF
chmod +x "$HOME/.local/bin/frameload"
ok "Installed the frameload command in ~/.local/bin"

# 4. Create systemd user service (for background operation)
say "Setting up background systemd user service..."
UNIT_DIR="${SCRIPT_DIR//%/%%}"  # systemd reads % as the start of a specifier
PYTHONPATH_LINE="${UNIT_DIR//\\/\\\\}"
cat > "$SYSTEMD_USER_DIR/frameload.service" <<EOF
[Unit]
Description=FrameLoad On-Device VR Sideloading Daemon
After=network.target

[Service]
Type=simple
WorkingDirectory=$UNIT_DIR
Environment="PYTHONPATH=${PYTHONPATH_LINE//\"/\\\"}"
ExecStart=/usr/bin/python3 -m frameload.cli serve --host 0.0.0.0 --port 5050
Restart=on-failure
RestartSec=5
# Another FrameLoad server has the port (server.py): trying again every 5 seconds would not change that.
RestartPreventExitStatus=69

[Install]
WantedBy=default.target
EOF

# Reload and enable service
SYSTEMD_OK=false
if systemctl --user daemon-reload >/dev/null 2>&1; then
    SYSTEMD_OK=true
fi

if [[ "$SYSTEMD_OK" == "true" ]]; then
    systemctl --user enable frameload.service 2>/dev/null || true
    ok "FrameLoad service enabled via systemd user manager"
else
    say "Note: systemd user session bus not directly accessible in this terminal."
    say "Configuring XDG user autostart and background daemon fallback..."
    mkdir -p "$HOME/.config/autostart"
    cat > "$HOME/.config/autostart/frameload.desktop" <<EOF
[Desktop Entry]
Name=FrameLoad
Exec=$(desktop_path "$SCRIPT_DIR/run.sh") --daemon
Type=Application
Terminal=false
X-GNOME-Autostart-enabled=true
EOF
    chmod +x "$HOME/.config/autostart/frameload.desktop"
    ok "Configured user autostart in ~/.config/autostart/frameload.desktop"
fi

# A server that is running keeps the old program in memory, so it is restarted, unless that has to wait.
RUNNING="$(running_version || true)"
WAIT_REASON=""
if [[ "${1:-}" == "--no-restart" || "${1:-}" == "--update" ]]; then
    WAIT_REASON="It was not restarted because of $1."
elif ! PLAYING="$(games_being_played)"; then
    WAIT_REASON="It was not restarted because FrameLoad could not check whether a game is running."
elif [[ -n "$PLAYING" ]]; then
    WAIT_REASON="$PLAYING is running, and restarting FrameLoad can end a game it started. Close the game first."
elif MOVING="$(games_being_moved)" && [[ -n "$MOVING" ]]; then
    WAIT_REASON="$MOVING is being moved to another drive, and restarting FrameLoad would cut that off. Wait until it is done."
fi

say "Starting FrameLoad daemon..."
NOT_STOPPED=false
if [[ -z "$WAIT_REASON" ]]; then
    # Also ends a server that was started without systemd: it would keep the service off the port.
    bash "$SCRIPT_DIR/run.sh" --kill >/dev/null 2>&1 || NOT_STOPPED=true
    if [[ "$SYSTEMD_OK" == "true" ]]; then
        systemctl --user restart frameload.service 2>/dev/null || true
        wait_for_server >/dev/null || true
    fi
fi
# Does nothing while a server runs
bash "$SCRIPT_DIR/run.sh" --daemon || true

# 5. Add FrameLoad to Steam as a Non-Steam Game shortcut with full Steam Grid artwork
say "Adding FrameLoad shortcut to Steam library with full Grid artwork..."
python3 -c "
import sys
sys.path.insert(0, sys.argv[1])
from frameload.system.shortcuts import register_frameload

res = register_frameload(sys.argv[1])
if res.get('success'):
    print('✔ Successfully registered FrameLoad in Steam shortcuts.vdf!')
    for u in res.get('users', {}):
        print(f'  - Steam User ID: {u} (Artwork installed)')
else:
    print('ℹ Steam registration notice:', res.get('error'))
" "$SCRIPT_DIR" || true

if pgrep -x steam >/dev/null 2>&1; then
    printf '\n\033[1;33mℹ Steam is currently running. Please restart Steam (or switch to Gaming Mode) to see FrameLoad in your library.\033[0m\n'
fi

# 6. Verify that the server runs, and which version of it
say "Verifying FrameLoad web server..."
NOW="$(wait_for_server || true)"
if [[ -z "$NOW" ]]; then
    err "FrameLoad $VERSION is installed, but its server did not start. Recent logs (more: journalctl --user -u frameload):"
    if [[ -f "$FRAMELOAD_DIR/server.log" ]]; then
        tail -n 15 "$FRAMELOAD_DIR/server.log" | while IFS= read -r line; do
            printf '\033[0;31m  %s\033[0m\n' "$line" >&2
        done
    fi
    exit 1
elif [[ -n "$WAIT_REASON" && -n "$RUNNING" ]]; then
    ok "FrameLoad server is running (the one from before)"
elif [[ "$NOW" != "$VERSION" || "$NOT_STOPPED" == "true" ]]; then
    err "FrameLoad $VERSION is installed, but another FrameLoad server (version: $NOW) could not be stopped and still runs."
    fail "Restart the headset: then FrameLoad $VERSION runs."
else
    ok "FrameLoad $VERSION is verified RUNNING and accessible!"
fi

PREVIOUS="${FRAMELOAD_PREVIOUS_VERSION:-}"
if [[ -z "$PREVIOUS" && "$RUNNING" != "unknown" ]]; then PREVIOUS="$RUNNING"; fi

say "================================================================="
ok "FrameLoad $VERSION successfully installed!${PREVIOUS:+ (before: $PREVIOUS)}"
printf "  🌐 Dashboard URL:    \033[1;33mhttp://localhost:5050\033[0m\n"
printf "  📱 Over Local Wi-Fi: \033[1;33mhttp://$(hostname -I 2>/dev/null | awk '{print $1}' || echo '<frame-ip>'):5050\033[0m\n"
printf "  🎮 In Headset:       Launch 'FrameLoad' directly from your Steam library!\n"
if [[ -n "$WAIT_REASON" && -n "$RUNNING" ]]; then
    printf '\n'
    if [[ "$RUNNING" == "unknown" ]]; then RUNNING="$PREVIOUS"; fi
    warn "The old FrameLoad${RUNNING:+ ($RUNNING)} keeps running until FrameLoad is restarted. $WAIT_REASON"
    warn "To restart it: bash \"$SCRIPT_DIR/install.sh\" (or restart the headset)"
fi
say "================================================================="
