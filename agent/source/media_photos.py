"""Photo posts (Instagram carousels, TikTok slideshows) through a local Cobalt API that starts on demand.

Cobalt and its install run with a CLEAN environment (no job secrets). Nothing is stored; the caller uploads
the returned files. Only used when yt-dlp reports that a post has no video.
"""
from __future__ import annotations

import ipaddress
import os
import shutil
import subprocess
import time
from urllib.parse import urlparse

import requests

COBALT_URL = "http://127.0.0.1:9000/"
COBALT_DIR = "cobalt-src"
MAX_PHOTOS = 10
MAX_PHOTO_BYTES = 10 * 1024 * 1024
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp")
CONTENT_EXT = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}
SAFE_ENV_KEYS = ("PATH", "HOME", "LANG", "TMPDIR", "RUNNER_TEMP", "NODE_OPTIONS")
UA = "rubika-agent-brain/1.0"


def safe_media_url(url: str, api_url: str) -> bool:
    """Cobalt's own tunnel, or HTTPS to a globally routable public host (no credentials, no private IPs)."""
    try:
        media, api = urlparse(url), urlparse(api_url)
        host = (media.hostname or "").lower().rstrip(".")
        if not host or media.username or media.password or media.fragment:
            return False
        if media.scheme == api.scheme and media.netloc == api.netloc:
            return True
        if media.scheme != "https":
            return False
        try:
            return ipaddress.ip_address(host).is_global
        except ValueError:
            return True
    except ValueError:
        return False


def clean_env(env: dict, extra: dict | None = None) -> dict:
    out = {key: env[key] for key in SAFE_ENV_KEYS if env.get(key)}
    out.update(extra or {})
    return out


def cobalt_ready(api_url: str, session=None) -> bool:
    try:
        return (session or requests).get(api_url, timeout=3, headers={"Accept": "application/json"}).status_code == 200
    except requests.RequestException:
        return False


def start_cobalt(env: dict, session=None, runner=subprocess.run, popen=subprocess.Popen, sleep=time.sleep) -> bool:
    api_url = env.get("COBALT_API_URL") or COBALT_URL
    if cobalt_ready(api_url, session):
        return True
    directory = env.get("COBALT_SRC_DIR") or COBALT_DIR
    pnpm = shutil.which("pnpm")
    if not pnpm or not os.path.isdir(directory):
        return False
    try:
        runner([pnpm, "install", "--frozen-lockfile"], cwd=directory, env=clean_env(env), capture_output=True,
               text=True, timeout=240, check=True)
        popen([pnpm, "--filter", "@imput/cobalt-api", "start"], cwd=directory, stdout=subprocess.DEVNULL,
              stderr=subprocess.DEVNULL, env=clean_env(env, {"API_URL": api_url, "API_PORT": "9000",
                                                              "API_LISTEN_ADDRESS": "127.0.0.1", "CORS_WILDCARD": "1"}))
    except (subprocess.SubprocessError, OSError):
        return False
    for _ in range(45):
        sleep(2)
        if cobalt_ready(api_url, session):
            return True
    return False


def photo_urls(payload: dict) -> list[str]:
    status = payload.get("status")
    if status == "picker" and isinstance(payload.get("picker"), list):
        urls = [i["url"] for i in payload["picker"] if isinstance(i, dict) and i.get("type") == "photo" and isinstance(i.get("url"), str)]
        return urls[:MAX_PHOTOS]
    if status in ("redirect", "tunnel") and isinstance(payload.get("url"), str):
        if os.path.splitext(str(payload.get("filename") or ""))[1].lower() in IMAGE_EXTS:
            return [payload["url"]]
    return []


def error_code(payload: dict) -> str:
    code = str((payload.get("error") or {}).get("code") or "").lower()
    if any(word in code for word in ("login", "private", "auth")):
        return "login_required"
    if any(word in code for word in ("empty", "unavailable", "not_found", "notfound")):
        return "unavailable"
    return "download_failed"


def fetch_photos(url: str, workdir: str, env: dict, session=None, **start_kwargs) -> tuple[list[str], str]:
    """Returns (local_paths, error_code); error_code is '' on success."""
    api_url = env.get("COBALT_API_URL") or COBALT_URL
    session = session or requests.Session()
    if not start_cobalt(env, session, **start_kwargs):
        return [], "photo_unavailable"
    try:
        response = session.post(api_url, json={"url": url, "videoQuality": "720", "filenameStyle": "basic"},
                                headers={"Accept": "application/json", "Content-Type": "application/json"}, timeout=60)
        payload = response.json()
    except (requests.RequestException, ValueError):
        return [], "download_failed"
    if not isinstance(payload, dict):
        return [], "download_failed"
    if payload.get("status") == "error":
        return [], error_code(payload)
    urls = photo_urls(payload)
    if not urls:
        return [], "unavailable"
    paths: list[str] = []
    for index, media_url in enumerate(urls, 1):
        if not safe_media_url(media_url, api_url):
            continue
        try:
            with session.get(media_url, stream=True, timeout=(15, 60), headers={"User-Agent": UA}) as reply:
                if reply.status_code != 200:
                    continue
                kind = (reply.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                if kind not in CONTENT_EXT:
                    continue
                path = os.path.join(workdir, "photo%d%s" % (index, CONTENT_EXT[kind]))
                total = 0
                with open(path, "wb") as handle:
                    for chunk in reply.iter_content(256 * 1024):
                        total += len(chunk)
                        if total > MAX_PHOTO_BYTES:
                            break
                        handle.write(chunk)
                if 0 < total <= MAX_PHOTO_BYTES:
                    paths.append(path)
                else:
                    os.remove(path)
        except (requests.RequestException, OSError):
            continue
    return (paths, "") if paths else ([], "download_failed")
