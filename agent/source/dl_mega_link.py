"""Temporary MEGA links for downloader files that are too big for Rubika.
The Worker posts the link; the cleanup workflow deletes the file after it expires."""
from __future__ import annotations

import os
import re
import secrets
import shutil
import subprocess
import tempfile
from pathlib import Path

from agent.storage.mega import MegaStorage

ROOT = "/Rubika-Agent"
TMP_DIR = "tmp-links"
REMOTE_RE = re.compile(
    r"^/Rubika-Agent/tmp-links/(?:dl[0-9]{1,9}-[0-9a-f]{8}\.(?:mp4|jpg|jpeg|png|webp)|sg[0-9]{1,9}-[0-9a-f]{8}\.(?:mp3|m4a|aac|ogg|opus|wav|flac))$")
DEB_URL = "https://mega.nz/linux/repo/xUbuntu_24.04/amd64/megacmd-xUbuntu_24.04_amd64.deb"


def ensure_megacmd(runner=subprocess.run, which=shutil.which) -> bool:
    """Installs the official MEGAcmd package only when a big file needs it (never for normal downloads)."""
    if which("mega-login") and which("mega-put"):
        return True
    package = os.path.join(tempfile.gettempdir(), "megacmd-xUbuntu_24.04_amd64.deb")
    steps = [
        ["curl", "--fail", "--silent", "--show-error", "--location", DEB_URL, "--output", package],
        ["sudo", "apt-get", "update"],
        ["sudo", "apt-get", "install", "--yes", package],
    ]
    try:
        for step in steps:
            if runner(step, capture_output=True, text=True, timeout=300, check=False).returncode != 0:
                return False
    except (OSError, subprocess.SubprocessError):
        return False
    return bool(which("mega-login") and which("mega-put"))


def configured(env: dict) -> bool:
    return bool(env.get("MEGA_DL_EMAIL") and env.get("MEGA_DL_PASSWORD"))


def login(env: dict, runner=subprocess.run) -> bool:
    # Temporary download links live on their OWN MEGA account (not the Vault account MEGA_EMAIL). No fallback to the Vault account.
    email = env.get("MEGA_DL_EMAIL", "")
    password = env.get("MEGA_DL_PASSWORD", "")
    if not email or not password:
        return False
    try:
        if runner(["mega-login", email, password], capture_output=True, text=True, timeout=120, check=False).returncode != 0:
            return False
        return runner(["mega-whoami"], capture_output=True, text=True, timeout=60, check=False).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def logout(runner=subprocess.run) -> None:
    for command in (["mega-logout"], ["mega-quit"]):
        try:
            runner(command, capture_output=True, text=True, timeout=60, check=False)
        except (OSError, subprocess.SubprocessError):
            pass


def ensure_folders(runner=subprocess.run) -> bool:
    """Creates /Rubika-Agent/tmp-links on the download account when it is missing (a brand new account has no folders). True when the folder exists afterwards."""
    path = ROOT + "/" + TMP_DIR
    try:
        if runner(["mega-ls", path], capture_output=True, text=True, timeout=60, check=False).returncode == 0:
            return True
        runner(["mega-mkdir", "-p", path], capture_output=True, text=True, timeout=60, check=False)
        return runner(["mega-ls", path], capture_output=True, text=True, timeout=60, check=False).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False

def make_link(local_path: str | Path, job_id: int, storage=None, prefix: str = "dl", ext: str = ".mp4") -> tuple[str, str]:
    """Uploads the file under a unique name to /Rubika-Agent/tmp-links and returns (public_url, remote_path)."""
    storage = storage or MegaStorage(root=ROOT)
    source = Path(local_path)
    unique = source.with_name("%s%d-%s%s" % (prefix, int(job_id), secrets.token_hex(4), ext))
    source.replace(unique)
    remote = storage.upload(unique, TMP_DIR)
    try:
        url = storage.export_link(remote)
    except Exception:
        try:
            storage.delete(remote)
        except Exception:
            pass
        raise
    return url, remote


def delete_if_present(remote_path: str, storage=None) -> str:
    """Returns 'deleted' or 'missing'. Only files this module created (tmp-links/dl<job>-<hex>.mp4, sg<job>-<hex>.<audio>) are ever touched."""
    if not REMOTE_RE.fullmatch(remote_path):
        raise ValueError("remote_path_not_allowed")
    storage = storage or MegaStorage(root=ROOT)
    if remote_path.rsplit("/", 1)[-1] not in storage.list_directory(TMP_DIR):
        return "missing"
    storage.delete(remote_path)
    return "deleted"
