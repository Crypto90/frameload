"""Archive decompression utilities for 7z and zip files on Steam Frame."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import zipfile
from typing import Callable, Optional

from ..config import FRAMELOAD_DIR

STATIC_7ZA_DIR = os.path.join(FRAMELOAD_DIR, "bin")


def is_7z_name(name: str) -> bool:
    """Whether a file is a 7z archive or a part of one (.7z, .7z.001 and so on), going by its name."""
    return re.search(r"\.7z(\.\d{3})?$", name) is not None


def is_inside(path: str, root: str) -> bool:
    """Whether path really lies below root, links followed. Root itself does not count."""
    return os.path.realpath(path).startswith(os.path.realpath(root).rstrip(os.sep) + os.sep)


def drop_links(folder: str) -> int:
    """Deletes every link in an unpacked folder: Android packages need none, and one could lead out of it."""
    count = 0
    for root, dirs, files in os.walk(folder):
        for name in dirs + files:
            path = os.path.join(root, name)
            if os.path.islink(path):
                os.unlink(path)
                count += 1
    return count


def find_7z_binary() -> Optional[str]:
    """Finds available 7z / 7za binary in FrameLoad bin (preferred) or PATH."""
    candidates = [
        os.path.join(STATIC_7ZA_DIR, "7za"),
        os.path.join(STATIC_7ZA_DIR, "7z"),
        shutil.which("7za"),
        shutil.which("7z"),
        shutil.which("p7zip"),
        "/usr/bin/7za",
        "/usr/bin/7z",
        "/usr/local/bin/7za",
        "/usr/local/bin/7z",
    ]
    for c in candidates:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return None


def _holds_plain_files_only(bin_7z: str, archive_path: str, kind: str, password: Optional[str]) -> bool:
    """Whether a 7z archive can be read and holds nothing but files and folders. Older 7-Zip versions
    write links that lead out of the folder, so an archive with links is not unpacked at all."""
    cmd = [bin_7z, "l", "-slt", kind, archive_path] + ([f"-p{password}"] if password else [])
    listing = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=300)
    if listing.returncode != 0:
        return False
    # "Attributes = A -rw-r--r--": the DOS letters (L: a link), then the Unix mode if there is one.
    for line in listing.stdout.splitlines():
        if line.startswith("Attributes = "):
            for part in line.split()[2:]:
                unix = len(part) == 10
                if (part[0] not in "-d") if unix else ("L" in part):
                    return False
    return True


def _report_extract_progress(callback: Optional[Callable], pct: float, msg: str) -> None:
    if not callback:
        return
    try:
        import inspect
        sig = inspect.signature(callback)
        if len(sig.parameters) >= 2:
            callback(pct, msg)
        else:
            callback(msg)
    except Exception:
        try:
            callback(msg)
        except Exception:
            pass


def extract_archive(
    archive_path: str,
    output_dir: str,
    password: Optional[str] = None,
    progress_callback: Optional[Callable] = None,
    cancel_check: Optional[Callable[[], bool]] = None
) -> bool:
    """Extracts an archive (7z, zip) to output_dir with live percentage progress. The result holds no links.
    A 7z archive is given up (False) as soon as cancel_check says so."""
    os.makedirs(output_dir, exist_ok=True)
    ext = os.path.splitext(archive_path)[1].lower()
    base_name = os.path.basename(archive_path)

    _report_extract_progress(progress_callback, 0.05, f"Preparing to extract {base_name}...")

    # Check for zipfile
    if ext == ".zip":
        try:
            with zipfile.ZipFile(archive_path, "r") as zf:
                if password:
                    zf.setpassword(password.encode("utf-8"))
                members = zf.infolist()
                total = len(members) or 1
                for i, member in enumerate(members):
                    zf.extract(member, output_dir)
                    if i % 10 == 0 or i == total - 1:
                        pct = round((i + 1) / total, 2)
                        _report_extract_progress(progress_callback, pct, f"Extracting {os.path.basename(member.filename)} ({int(pct*100)}%)")
            _report_extract_progress(progress_callback, 1.0, f"Extracted {base_name} (100%)")
            return True
        except Exception as e:
            _report_extract_progress(progress_callback, 0.0, f"Zip extraction error: {e}")
            return False

    if not is_7z_name(base_name):
        _report_extract_progress(progress_callback, 0.0, f"{base_name} is not a 7z archive")
        return False

    # 7z or multi-part 7z (e.g. .7z.001)
    bin_7z = find_7z_binary()
    if not bin_7z:
        err = "7za / 7z binary not found. Please install p7zip via package manager or place 7za in ~/.local/share/frameload/bin"
        _report_extract_progress(progress_callback, 0.0, err)
        print(f"[FrameLoad] {err}")
        return False

    # The type is named, or 7-Zip would also open a tar or a disk image that is only called .7z.
    kind = "-t7z" if base_name.endswith(".7z") else "-t7z.split"
    cmd = [
        bin_7z,
        "x",
        kind,
        archive_path,
        f"-o{output_dir}",
        "-aoa",  # overwrite all existing files
        "-y",    # assume yes on all queries
        "-bsp1"  # live progress stream to stdout
    ]
    if password:
        cmd.append(f"-p{password}")

    try:
        if not _holds_plain_files_only(bin_7z, archive_path, kind, password):
            _report_extract_progress(progress_callback, 0.0, f"{base_name} is damaged or holds links")
            return False
        pct_regex = re.compile(r"(\d{1,3})%")
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,  # an encrypted archive without a password fails instead of waiting for one
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            bufsize=1
        )
        last_pct = 0.05

        if proc.stdout:
            while True:
                chunk = proc.stdout.read(48)
                if not chunk and proc.poll() is not None:
                    break
                if cancel_check and cancel_check():
                    proc.terminate()
                    proc.communicate()
                    return False
                matches = pct_regex.findall(chunk)
                if matches:
                    val = min(100, max(0, int(matches[-1]))) / 100.0
                    if abs(val - last_pct) >= 0.02 or val >= 0.99:
                        last_pct = val
                        _report_extract_progress(progress_callback, val, f"Extracting archive... {int(val*100)}%")

        proc.wait()
        if proc.returncode != 0:
            err_output = proc.stderr.read() if proc.stderr else "Decompression error"
            _report_extract_progress(progress_callback, 0.0, f"7z error: {err_output[:200]}")
            return False

        _report_extract_progress(progress_callback, 1.0, "Extracted {0} (100%)".format(base_name))
        return True
    except Exception as e:
        _report_extract_progress(progress_callback, 0.0, f"Decompression process error: {e}")
        return False
    finally:
        drop_links(output_dir)
