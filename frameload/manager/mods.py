"""Mod and custom content injector for sideloaded VR games (Beat Saber songs, textures, mod packs)."""
from __future__ import annotations

import contextlib
import glob
import os
import shutil
import tempfile
import zipfile
from typing import Any, Dict, List

from ..config import ANCHOR_DIR
from ..system import fsutil
from .installed import InstalledManager, require_drive


LINK_OUT = "That folder is a link that leads out of the game's data folder"


def _format_size(size_bytes: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if size_bytes < 1024.0:
            return f"{size_bytes:.1f} {unit}"
        size_bytes /= 1024.0
    return f"{size_bytes:.1f} TB"


def _safe_name(name: str) -> str:
    """A single path component: mod names come from the API and become folder names."""
    name = os.path.basename(str(name).replace("\\", "/").rstrip("/"))
    if name in ("", ".", ".."):
        raise ValueError("Invalid mod name")
    return name


def _inside(base: str, relative: str) -> str:
    """base/relative, refusing anything that leaves base."""
    base = os.path.abspath(base)
    target = os.path.abspath(os.path.join(base, relative))
    if target != base and not target.startswith(base + os.sep):
        raise ValueError("Target folder is outside the game's data folder")
    if fsutil.leads_out(target, _game_folder(base)):  # base itself can be a link the game made
        raise ValueError(LINK_OUT)
    return target


def _game_folder(files_dir: str) -> str:
    return files_dir[:files_dir.rindex("/lepton-data/")]


def _content_of(folder: str) -> str:
    """The folder a song's files are in: many zips have one more folder around them."""
    for junk in ("__MACOSX", ".DS_Store"):
        with contextlib.suppress(OSError):
            fsutil.remove_tree(os.path.join(folder, junk))
    names = os.listdir(folder)
    inner = os.path.join(folder, names[0]) if len(names) == 1 else ""
    return inner if os.path.isdir(inner) else folder


def _put(source: str, dest: str) -> None:
    """Copies the content of a folder into one of a game's, and lets the game read and write it. The game's container
    owns the folders the game made itself: there it has to be done in the container's namespace."""
    try:
        shutil.copytree(source, dest, dirs_exist_ok=True)
    except (PermissionError, shutil.Error) as e:
        for args in (["mkdir", "-p", "--", dest], ["cp", "-r", "--", f"{source}/.", dest]):
            code, out = fsutil.unshare(args)
            if code:
                raise OSError(f"The files could not be put into the game's folder: {out[-300:] if fsutil.podman() else e}") from e


def _open_up(dest: str, made: List[str]) -> None:
    """Lets the container's user read and write a folder, and the ones around it that were made for it."""
    try:
        for folder in made:
            os.chmod(folder, 0o777)
        for root, dirs, files in os.walk(dest):
            for name in dirs + files:
                path = os.path.join(root, name)
                if not os.path.islink(path):
                    os.chmod(path, 0o777 if name in dirs else 0o666)
        os.chmod(dest, 0o777)
    except OSError:
        fsutil.unshare(["chmod", "a+rwx", "--", *made, dest])
        fsutil.unshare(["chmod", "-R", "a+rwX", "--", dest])


class ModManager:
    @staticmethod
    def get_game_data_dir(package_name: str) -> str:
        """Resolves the external Android data directory for an installed game."""
        dep = InstalledManager.get_game(package_name)
        if not dep:
            raise FileNotFoundError(f"Game {package_name} is not installed.")
        require_drive(dep)
        base = dep.get("base") or dep.get("anchor") or os.path.join(ANCHOR_DIR, package_name)
        return os.path.join(base, "lepton-data/external/Android/data", package_name, "files")

    @staticmethod
    def inject_mod(
        package_name: str,
        source_path: str,
        mod_name: str = "",
        target_subpath: str = ""
    ) -> Dict[str, Any]:
        """Injects a mod, custom song, or texture pack into an installed game container."""
        if not os.path.exists(source_path):
            raise FileNotFoundError(f"Source file not found: {source_path}")

        with fsutil.game_change(package_name, "given new files", wait=3.0):  # a move would leave them behind
            return ModManager._inject(package_name, source_path, mod_name, target_subpath)

    @staticmethod
    def _inject(package_name: str, source_path: str, mod_name: str, target_subpath: str) -> Dict[str, Any]:
        base_files_dir = ModManager.get_game_data_dir(package_name)
        is_zip = zipfile.is_zipfile(source_path) if os.path.isfile(source_path) else False
        is_beat_saber = "beatsaber" in package_name.lower()

        # Determine mod name
        if not mod_name:
            base_n = os.path.basename(source_path.rstrip("/"))
            mod_name = os.path.splitext(base_n)[0] if os.path.isfile(source_path) else base_n

        # Check if archive contains direct Android/data or CustomSongs structure
        is_custom_song = False
        if is_zip:
            try:
                with zipfile.ZipFile(source_path, "r") as zf:
                    namelist = [n.lower() for n in zf.namelist()]
                    if any("info.dat" in n for n in namelist) or any(n.endswith((".egg", ".ogg")) for n in namelist):
                        is_custom_song = True
            except Exception:
                pass

        mod_name = _safe_name(mod_name)

        # Determine destination directory
        if target_subpath:
            dest_dir = _inside(base_files_dir, target_subpath)
        elif is_beat_saber or is_custom_song:
            dest_dir = os.path.join(base_files_dir, "CustomSongs", mod_name)
        else:
            dest_dir = os.path.join(base_files_dir, "mods", mod_name)

        _inside(base_files_dir, dest_dir)
        made, folder = [], os.path.dirname(dest_dir)
        while folder.startswith(base_files_dir) and not os.path.lexists(folder):
            made.append(folder)
            folder = os.path.dirname(folder)

        # Put together beside the game's data first, so that a broken zip leaves nothing in it.
        game_folder = _game_folder(base_files_dir)
        for cut_off in glob.glob(os.path.join(glob.escape(game_folder), ".mod-*")):
            shutil.rmtree(cut_off, ignore_errors=True)
        with tempfile.TemporaryDirectory(prefix=".mod-", dir=game_folder, ignore_cleanup_errors=True) as staging:
            source = os.path.join(staging, "files")
            os.mkdir(source)
            if is_zip:
                with zipfile.ZipFile(source_path, "r") as zf:
                    zf.extractall(source)
                if (is_beat_saber or is_custom_song) and not target_subpath:
                    source = _content_of(source)
            elif os.path.isdir(source_path):
                source = source_path
            else:
                shutil.copy2(source_path, source)
            if fsutil.copy_leads_out(source, dest_dir, game_folder):
                raise ValueError(LINK_OUT)
            files_copied = sum(len(files) for _, _, files in os.walk(source))
            _put(source, dest_dir)
        _open_up(dest_dir, made)

        return {
            "success": True,
            "package": package_name,
            "mod_name": mod_name,
            "is_custom_song": is_custom_song,
            "files_injected": files_copied,
            "destination": dest_dir
        }

    @staticmethod
    def list_mods(package_name: str) -> List[Dict[str, Any]]:
        """Lists installed mods, custom songs, and content for a given package."""
        try:
            base_dir = ModManager.get_game_data_dir(package_name)
        except FileNotFoundError:
            return []

        mods: List[Dict[str, Any]] = []

        # 1. Check CustomSongs/
        songs_dir = os.path.join(base_dir, "CustomSongs")
        if os.path.isdir(songs_dir):
            for item in sorted(os.listdir(songs_dir)):
                p = os.path.join(songs_dir, item)
                if os.path.isdir(p):
                    sz = sum(os.path.getsize(os.path.join(r, f)) for r, _, fs in os.walk(p) for f in fs)
                    mods.append({
                        "id": f"song:{item}",
                        "name": item,
                        "type": "custom_song",
                        "size_bytes": sz,
                        "size_formatted": _format_size(sz),
                        "path": p
                    })

        # 2. Check mods/
        general_mods_dir = os.path.join(base_dir, "mods")
        if os.path.isdir(general_mods_dir):
            for item in sorted(os.listdir(general_mods_dir)):
                p = os.path.join(general_mods_dir, item)
                sz = sum(os.path.getsize(os.path.join(r, f)) for r, _, fs in os.walk(p) for f in fs) if os.path.isdir(p) else os.path.getsize(p)
                mods.append({
                    "id": f"mod:{item}",
                    "name": item,
                    "type": "mod_pack",
                    "size_bytes": sz,
                    "size_formatted": _format_size(sz),
                    "path": p
                })

        return mods

    @staticmethod
    def delete_mod(package_name: str, mod_id: str) -> bool:
        """Deletes a custom song or mod package."""
        base_dir = ModManager.get_game_data_dir(package_name)
        if ":" in mod_id:
            m_type, m_name = mod_id.split(":", 1)
        else:
            m_type, m_name = "mod", mod_id

        m_name = os.path.basename(m_name.rstrip("/"))  # a backslash is part of the name: without it this can be another mod
        if m_name in ("", ".", ".."):
            raise ValueError("Invalid mod name")
        if m_type in ("song", "custom_song"):
            target = os.path.join(base_dir, "CustomSongs", m_name)
        else:
            target = os.path.join(base_dir, "mods", m_name)

        if not os.path.lexists(target):
            return False
        _inside(base_dir, os.path.dirname(target))
        if not os.path.isdir(target) or os.path.islink(target):
            with contextlib.suppress(OSError):
                os.remove(target)
        return fsutil.remove_tree(target)  # the game owns what it made or changed itself
