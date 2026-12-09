"""Group media downloader worker: claims queued jobs from the Worker, downloads ONE Instagram/TikTok video per job
with yt-dlp, uploads it to Rubika and replies to the member's message in the group. The Worker owns every
status message and the file_id cache; this script never edits group messages itself."""
from __future__ import annotations

import glob
import os
import re
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

from agent.source import media_photos
from agent.source.art_publish import _api, _rubika, _upload, publishing_allowed

ALLOWED_HOSTS = {
    "instagram.com", "www.instagram.com", "m.instagram.com", "instagr.am", "www.instagr.am",
    "tiktok.com", "www.tiktok.com", "m.tiktok.com", "vm.tiktok.com", "vt.tiktok.com",
    "youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be", "www.youtu.be",
}
MAX_JOBS_PER_RUN = 3
RUN_BUDGET_SECONDS = 600
MAX_DURATION_SECONDS = 600
VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{5,30}$")
DEFAULT_FORMAT = "bv*[vcodec^=avc1]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b"
YT_KEY_RE = re.compile(r"^yt:[A-Za-z0-9_-]{11}:(360|480|720)$")


def yt_format(quality: int) -> str:
    h = "[height<=%d]" % quality
    return "bv*%s[vcodec^=avc1]+ba[ext=m4a]/b%s[ext=mp4]/bv*%s+ba/b%s" % (h, h, h, h)


def yt_quality(item: dict) -> int:
    match = YT_KEY_RE.fullmatch(str(item.get("key") or ""))
    return int(match.group(1)) if match else 480


YT_FORMAT = yt_format(480)  # kept for compatibility


def max_bytes(env: dict) -> int:
    raw = env.get("RUBIKA_DL_MAX_MB", "")
    mb = int(raw) if raw.isdigit() else 45
    return min(100, max(5, mb)) * 1024 * 1024


def valid_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme == "https" and (parts.hostname or "").lower() in ALLOWED_HOSTS


def is_instagram(url: str) -> bool:
    return (urlsplit(url).hostname or "").lower().endswith(("instagram.com", "instagr.am"))


def is_youtube(url: str) -> bool:
    return (urlsplit(url).hostname or "").lower().endswith(("youtube.com", "youtu.be"))


def classify(stderr: str) -> str:
    text = (stderr or "").lower()
    if "does not pass filter" in text or "does not pass the filter" in text:
        return "too_long"
    if "larger than max-filesize" in text or "file is larger" in text:
        return "too_large"
    if "no video formats found" in text or ("unsupported url" in text and "/photo/" in text):
        return "photo_post"
    if any(word in text for word in ("login required", "log in", "sign in", "cookies", "rate-limit", "rate limit", "private")):
        return "login_required"
    if any(word in text for word in ("unavailable", "not found", "404", "removed", "no video")):
        return "unavailable"
    return "download_failed"


def download(url: str, workdir: str, env: dict, quality: int = 480) -> tuple[str | None, str | None, str]:
    """Returns (video_path, video_id, error_code). error_code is '' on success."""
    command = [
        sys.executable, "-m", "yt_dlp", "--no-playlist", "--no-warnings", "--socket-timeout", "20", "--retries", "2",
        "--max-filesize", str(max_bytes(env)), "--match-filter", "duration<=?" + str(MAX_DURATION_SECONDS),
        "-f", yt_format(quality) if is_youtube(url) else DEFAULT_FORMAT, "--merge-output-format", "mp4",
        "--print-to-file", "%(id)s", os.path.join(workdir, "id.txt"),
        "--print-to-file", "%(format_id)s %(height)s %(vcodec)s", os.path.join(workdir, "fmt.txt"),
        "-o", os.path.join(workdir, "video.%(ext)s"),
    ]
    cookies = env.get("DL_INSTAGRAM_COOKIES", "")
    if cookies and is_instagram(url):
        cookie_path = os.path.join(workdir, "cookies.txt")
        with open(os.open(cookie_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as handle:
            handle.write(cookies)
        command += ["--cookies", cookie_path]
    if is_youtube(url):
        command += ["--js-runtimes", "node"]
        yt_cookies = env.get("YT_COOKIES", "")
        if yt_cookies:
            yt_path = os.path.join(workdir, "yt_cookies.txt")
            with open(os.open(yt_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as handle:
                handle.write(yt_cookies)
            command += ["--cookies", yt_path]
    command += ["--", url]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=300)
    except subprocess.TimeoutExpired:
        return None, None, "download_failed"
    videos = sorted(glob.glob(os.path.join(workdir, "video.*")))
    video = next((path for path in videos if path.endswith(".mp4")), videos[0] if videos else None)
    if not video:
        tail = (result.stderr or "")[-400:].replace("\n", " | ")
        print("yt_dlp_failed exit=%s tail=%s" % (result.returncode, tail), flush=True)
        return None, None, classify(result.stderr)
    if os.path.getsize(video) > max_bytes(env) or os.path.getsize(video) == 0:
        return None, None, "too_large"
    try:
        with open(os.path.join(workdir, "fmt.txt"), encoding="utf-8") as handle:
            print("dl_format", handle.read().strip().replace("\n", " | ")[:120], flush=True)
    except OSError:
        pass
    video_id = None
    try:
        with open(os.path.join(workdir, "id.txt"), encoding="utf-8") as handle:
            candidate = handle.read().strip().splitlines()[0]
        video_id = candidate if VIDEO_ID_RE.fullmatch(candidate) or re.fullmatch(r"\d{8,25}", candidate) else None
    except (OSError, IndexError):
        video_id = None
    return video, video_id, ""


def resolved_key(url: str, video_id: str | None) -> str | None:
    if not video_id:
        return None
    prefix = "ig:" if is_instagram(url) else "yt:" if is_youtube(url) else "tt:"
    return prefix + video_id


def send_photos(env: dict, item: dict, url: str, workdir: str, mark) -> str:
    """Photo posts: up to MAX_PHOTOS pictures as separate replies. Never cached (a cache hit would resend one picture)."""
    paths, error = media_photos.fetch_photos(url, workdir, env)
    if error or not paths:
        mark({"status": "failed", "error": error or "download_failed"})
        return error or "download_failed"
    token = env["RUBIKA_TOKEN"]
    uploaded = []
    try:
        for path in paths:
            with open(path, "rb") as handle:
                body = handle.read()
            upload_url = _rubika(token, "requestSendFile", {"type": "Image"}).get("upload_url")
            uploaded.append(_upload(str(upload_url), body, os.path.basename(path)))
    except Exception as exc:  # nothing was posted yet, so the member may retry
        mark({"status": "failed", "error": "upload_failed"})
        return "upload_failed:" + type(exc).__name__
    if not mark({"status": "sending"}).get("updated"):
        return "job_no_longer_running"
    for index, file_id in enumerate(uploaded):
        try:
            _rubika(token, "sendFile", {"chat_id": item["chat_id"], "file_id": file_id, "reply_to_message_id": item["reply_mid"]})
        except Exception as exc:  # some pictures may already be posted: never retry automatically
            mark({"status": "uncertain"})
            return "send_uncertain:" + type(exc).__name__
        if index + 1 < len(uploaded):
            time.sleep(1)
    try:
        mark({"status": "done", "file_id": uploaded[0], "no_cache": True})
    except Exception:
        return "sent_mark_failed"
    return "sent_photos:%d" % len(uploaded)


def process(env: dict, item: dict) -> str:
    job_id = int(item["id"])
    url = str(item.get("url") or "")
    mark = lambda payload: _api(env, "/api/dl/mark", {"id": job_id, **payload})  # noqa: E731
    if not valid_url(url):
        mark({"status": "failed", "error": "invalid_url"})
        return "invalid_url"
    token = env["RUBIKA_TOKEN"]
    with tempfile.TemporaryDirectory(prefix="dl") as workdir:
        quality = yt_quality(item)
        video, video_id, error = download(url, workdir, env, quality)
        if error == "too_large" and is_youtube(url) and quality > 360:
            lower = 480 if quality == 720 else 360
            print("dl_quality_fallback", quality, "->", lower, flush=True)
            for stale in glob.glob(os.path.join(workdir, "video.*")) + glob.glob(os.path.join(workdir, "*.txt")):
                try:
                    os.remove(stale)
                except OSError:
                    pass
            video, video_id, error = download(url, workdir, env, lower)
        if error == "photo_post" and not is_youtube(url):
            return send_photos(env, item, url, workdir, mark)
        if error or not video:
            mark({"status": "failed", "error": error or "download_failed"})
            return error or "download_failed"
        try:
            with open(video, "rb") as handle:
                body = handle.read()
            upload_url = _rubika(token, "requestSendFile", {"type": "Video"}).get("upload_url")
            file_id = _upload(str(upload_url), body, "video.mp4")
        except Exception as exc:  # nothing was posted yet, so the member may retry
            mark({"status": "failed", "error": "upload_failed"})
            return "upload_failed:" + type(exc).__name__
    if not mark({"status": "sending"}).get("updated"):
        return "job_no_longer_running"  # expired meanwhile: never post for an expired job
    try:
        _rubika(token, "sendFile", {"chat_id": item["chat_id"], "file_id": file_id, "reply_to_message_id": item["reply_mid"]})
    except Exception as exc:  # the post may or may not exist: never retry automatically
        mark({"status": "uncertain"})
        return "send_uncertain:" + type(exc).__name__
    payload = {"status": "done", "file_id": file_id}
    key = resolved_key(url, video_id)
    if key:
        payload["resolved_key"] = key
    try:
        mark(payload)
    except Exception:
        return "sent_mark_failed"  # the Worker turns a stuck "sending" job into "uncertain" later
    return "sent"


def run(env: dict) -> int:
    for name in ("AGENT_API_BASE_URL", "AGENT_API_TOKEN", "RUBIKA_TOKEN"):
        if not env.get(name):
            print("dl_missing_" + name.lower())
            return 1
    if not publishing_allowed(env):
        print("dl_paused_or_unknown")
        return 0
    started = time.monotonic()
    handled = 0
    while handled < MAX_JOBS_PER_RUN and time.monotonic() - started < RUN_BUDGET_SECONDS:
        item = _api(env, "/api/dl/next", {}).get("item")
        if not item:
            break
        handled += 1
        try:
            print("dl_job", item.get("id"), process(env, item))
        except Exception as exc:  # keep draining: one broken job must not block the rest
            print("dl_job_error", item.get("id"), type(exc).__name__)
    if handled == 0:
        print("dl_queue_empty")
    return 0


def main() -> int:
    return run(dict(os.environ))


if __name__ == "__main__":
    sys.exit(main())
