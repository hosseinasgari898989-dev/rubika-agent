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

from agent.common import error_log, rubika_route
from agent.source import dl_mega_link, media_photos
from agent.source.art_publish import _api, _rubika, _upload, publishing_allowed

ALLOWED_HOSTS = {
    "instagram.com", "www.instagram.com", "m.instagram.com", "instagr.am", "www.instagr.am",
    "tiktok.com", "www.tiktok.com", "m.tiktok.com", "vm.tiktok.com", "vt.tiktok.com",
    "youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be", "www.youtu.be",
}
MAX_JOBS_PER_RUN = 3
RUN_BUDGET_SECONDS = 600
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
    mb = int(raw) if raw.isdigit() else 40
    return min(100, max(5, mb)) * 1024 * 1024


BRIDGE_DIRECT_BYTES = 10 * 1024 * 1024


def direct_bytes(env: dict) -> int:
    """Direct-send limit. Through the phone bridge it is at most 10 MB (mobile data and tunnel time limits)."""
    limit = max_bytes(env)
    return min(limit, BRIDGE_DIRECT_BYTES) if rubika_route.get_route()["bridge"] else limit


def current_route() -> str:
    return "bridge" if rubika_route.get_route()["bridge"] else "direct"


def link_bytes(env: dict) -> int:
    """Files above max_bytes (Rubika limit) but up to this size are posted as a temporary MEGA link."""
    raw = env.get("RUBIKA_DL_LINK_MAX_MB", "")
    mb = int(raw) if raw.isdigit() else 3000
    return min(3000, max(max_bytes(env) // (1024 * 1024), mb)) * 1024 * 1024


def max_duration(env: dict) -> int:
    """Longest video in seconds; GitHub variable RUBIKA_DL_MAX_MIN (minutes, 1-180, default 10)."""
    raw = env.get("RUBIKA_DL_MAX_MIN", "")
    minutes = int(raw) if raw.isdigit() else 10
    return min(180, max(1, minutes)) * 60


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


FORMAT_PART_RE = re.compile(r"^video\.f[A-Za-z0-9_-]+\.[A-Za-z0-9]+$")  # unmerged yt-dlp stream, e.g. video.f298.mp4


def describe_files(workdir: str) -> str:
    """Names and sizes of the downloaded video files (for the run log)."""
    parts = []
    for path in sorted(glob.glob(os.path.join(workdir, "video.*")))[:20]:
        try:
            parts.append("%s=%d" % (os.path.basename(path), os.path.getsize(path)))
        except OSError:
            continue
    return " ".join(parts) or "none"


def pick_video(workdir: str) -> str | None:
    """The finished file only: video.mp4 (merged) or a single-file download. Never an unmerged video.fNNN.* stream."""
    merged = os.path.join(workdir, "video.mp4")
    if os.path.isfile(merged):
        return merged
    others = sorted(
        path for path in glob.glob(os.path.join(workdir, "video.*"))
        if not FORMAT_PART_RE.fullmatch(os.path.basename(path)) and not path.endswith((".part", ".ytdl"))
    )
    return others[0] if others else None


def probe_streams(path: str) -> set[str] | None:
    """Stream kinds inside the file, e.g. {"video", "audio"}; None when ffprobe is missing or fails."""
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", path],
            capture_output=True, text=True, timeout=60,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    if result.returncode != 0:
        return None
    return {line.strip().split(",")[0] for line in result.stdout.splitlines() if line.strip()}


def download(url: str, workdir: str, env: dict, quality: int = 480) -> tuple[str | None, str | None, str]:
    """Returns (video_path, video_id, error_code). error_code is '' on success."""
    command = [
        sys.executable, "-m", "yt_dlp", "--no-playlist", "--no-warnings", "--socket-timeout", "20", "--retries", "2",
        "--max-filesize", str(link_bytes(env)), "--match-filter", "duration<=?" + str(max_duration(env)),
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
        result = subprocess.run(command, capture_output=True, text=True, timeout=1800)
    except subprocess.TimeoutExpired:
        return None, None, "download_failed"
    print("dl_files", describe_files(workdir), flush=True)
    video = pick_video(workdir)
    if not video:
        tail = (result.stderr or "")[-400:].replace("\n", " | ")
        print("yt_dlp_failed exit=%s tail=%s" % (result.returncode, tail), flush=True)
        return None, None, classify(result.stderr)
    if os.path.getsize(video) == 0:
        return None, None, "download_failed"
    if os.path.getsize(video) > link_bytes(env):
        return None, None, "too_large"
    streams = probe_streams(video)
    print("dl_streams", ",".join(sorted(streams)) if streams is not None else "unknown", flush=True)
    if is_youtube(url) and streams is not None and "audio" not in streams:
        return None, None, "no_audio"  # never send a silent YouTube file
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
    route = current_route()
    mode = (item.get("upload_mode") or {}).get(route, "direct")
    if mode == "link":
        return send_photo_links(env, item, paths, mark, "link_mode")
    uploaded = []
    try:
        for path in paths:
            with open(path, "rb") as handle:
                body = handle.read()
            upload_url = _rubika(token, "requestSendFile", {"type": "Image"}).get("upload_url")
            uploaded.append(_upload(str(upload_url), body, os.path.basename(path)))
    except Exception as exc:  # nothing was posted yet: temporary MEGA links are safe
        print("dl_upload_failed", type(exc).__name__, flush=True)
        return send_photo_links(env, item, paths, mark, "upload_failed", route=route)
    if not mark({"status": "sending"}).get("updated"):
        return "job_no_longer_running"
    for index, file_id in enumerate(uploaded):
        try:
            _rubika(token, "sendFile", {"chat_id": item["chat_id"], "file_id": file_id, "reply_to_message_id": item["reply_mid"]})
        except Exception as exc:
            if index == 0 and isinstance(exc, RuntimeError):  # explicit rejection of the first picture: nothing is posted
                return send_photo_links(env, item, paths, mark, "upload_failed", sending=True, route=route)
            mark({"status": "uncertain"})  # some pictures may already be posted: never retry automatically
            return "send_uncertain:" + type(exc).__name__
        if index + 1 < len(uploaded):
            time.sleep(1)
    try:
        mark({"status": "done", "file_id": uploaded[0], "no_cache": True, "upload_route": route})
    except Exception:
        return "sent_mark_failed"
    return "sent_photos:%d" % len(uploaded)


def refused(answer) -> bool:
    """True only when the Worker explicitly did not accept the mark."""
    return isinstance(answer, dict) and answer.get("updated") is False


def send_photo_links(env: dict, item: dict, paths: list, mark, reason: str, sending: bool = False, route: str | None = None) -> str:
    """One temporary MEGA link per picture, all posted by the Worker in one new reply."""
    if not sending and not mark({"status": "sending"}).get("updated"):
        return "job_no_longer_running"
    outcome = {"upload_failed": True, "upload_route": route} if reason == "upload_failed" and route else {}
    links = []
    try:
        if not (dl_mega_link.configured(env) and dl_mega_link.ensure_megacmd()
                and dl_mega_link.login(env) and dl_mega_link.ensure_folders()):
            raise RuntimeError("mega_unavailable")
        for path in paths:
            ext = os.path.splitext(path)[1].lower()
            url, remote = dl_mega_link.make_link(path, int(item["id"]), ext=ext)
            links.append({"url": url, "remote_path": remote})
        if refused(mark({"status": "link", "links": links, "ttl_minutes": 60, "reason": reason, **outcome})):
            for link in links:
                dl_mega_link.delete_if_present(link["remote_path"])
            return "job_no_longer_running"
    except Exception as exc:
        for link in links:
            dl_mega_link.delete_if_present(link["remote_path"])
        print("dl_link_failed", type(exc).__name__, flush=True)
        error_log.report("dl", "mega_link", exc, job_id=item.get("id"))
        try:
            mark({"status": "link_failed", "reason": reason, **outcome})
        except Exception:
            pass
        return "link_failed"
    finally:
        dl_mega_link.logout()
    return "sent_link"


def upload_video(token: str, path: str) -> str:
    with open(path, "rb") as handle:
        body = handle.read()
    upload_url = _rubika(token, "requestSendFile", {"type": "Video"}).get("upload_url")
    return _upload(str(upload_url), body, "video.mp4")


def compress_video(video: str, workdir: str) -> str | None:
    out = os.path.join(workdir, "small.mp4")
    command = ["ffmpeg", "-y", "-i", video, "-vf", "scale='min(720,iw)':-2", "-c:v", "libx264", "-preset", "veryfast",
               "-crf", "30", "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", out]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=300)
    except (subprocess.TimeoutExpired, OSError):
        return None
    if result.returncode != 0 or not os.path.exists(out) or os.path.getsize(out) == 0:
        return None
    return out


def try_send(env: dict, item: dict, token: str, path: str, mark, state: dict) -> bool:
    """One full attempt: upload, then post. state: sending (job already marked), gone (job expired), uncertain (the post may exist: never resend), file_id."""
    try:
        file_id = upload_video(token, path)
    except Exception as exc:
        print("dl_upload_failed", type(exc).__name__, flush=True)
        return False
    if not state["sending"]:
        if not mark({"status": "sending"}).get("updated"):
            state["gone"] = True
            return False
        state["sending"] = True
    try:
        _rubika(token, "sendFile", {"chat_id": item["chat_id"], "file_id": file_id, "reply_to_message_id": item["reply_mid"]})
    except RuntimeError as exc:  # explicit Rubika rejection ("rubika_<method>_<status>"): nothing was posted, a retry is safe
        print("dl_send_failed", type(exc).__name__, flush=True)
        return False
    except Exception as exc:  # timeout, network error or unreadable answer: the video may already be posted, never resend
        print("dl_send_uncertain", type(exc).__name__, flush=True)
        state["uncertain"] = True
        return False
    state["file_id"] = file_id
    return True


def send_link(env: dict, item: dict, video: str, mark, sending: bool = False, reason: str = "link_unavailable", route: str | None = None) -> str:
    """MEGA upload + public link; the Worker posts it and the cleanup (started by the Worker cron) deletes the file later."""
    if not sending and not mark({"status": "sending"}).get("updated"):
        return "job_no_longer_running"
    # upload_failed tells the Worker to count this job against the direct upload (never for size or link-only jobs).
    outcome = {"upload_failed": True, "upload_route": route} if reason == "upload_failed" and route else {}
    try:
        if not (dl_mega_link.ensure_megacmd() and dl_mega_link.login(env) and dl_mega_link.ensure_folders()):
            raise RuntimeError("mega_unavailable")
        url, remote = dl_mega_link.make_link(video, int(item["id"]))
        try:
            answer = mark({"status": "link", "url": url, "remote_path": remote, "ttl_minutes": 60, "reason": reason, **outcome})
        except Exception:
            dl_mega_link.delete_if_present(remote)
            raise
        if refused(answer):  # the job already ended: nobody will get or clean this file
            dl_mega_link.delete_if_present(remote)
            return "job_no_longer_running"
    except Exception as exc:
        print("dl_link_failed", type(exc).__name__, flush=True)
        error_log.report("dl", "mega_link", exc, job_id=item.get("id"))
        try:
            mark({"status": "link_failed", "reason": reason, **outcome})
        except Exception:
            pass
        return "link_failed:" + type(exc).__name__
    finally:
        dl_mega_link.logout()
    return "sent_link"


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
        # The Worker asks the member before any lower-quality retry for an oversized YouTube video.
        if error == "photo_post" and not is_youtube(url):
            return send_photos(env, item, url, workdir, mark)
        if error or not video:
            mark({"status": "failed", "error": error or "download_failed"})
            return error or "download_failed"
        route = current_route()
        mode = (item.get("upload_mode") or {}).get(route, "direct")
        size = os.path.getsize(video)
        if size > direct_bytes(env):  # really too big to send: never counted as an upload failure
            return send_link(env, item, video, mark, reason="bridge_limit" if size <= max_bytes(env) else "over_limit")
        if mode == "link":
            return send_link(env, item, video, mark, reason="link_mode")
        state = {"sending": False, "gone": False, "uncertain": False, "file_id": None}
        # Original, then a compressed copy, then a temporary MEGA link. A probe tries the original only.
        for stage in ("original",) if mode == "probe" else ("original", "compressed"):
            path = video
            if stage == "compressed":
                path = compress_video(video, workdir)
                if not path:
                    break
            if try_send(env, item, token, path, mark, state):
                break
            if state["gone"]:
                return "job_no_longer_running"
            if state["uncertain"]:  # the post may exist: never resend and never post a MEGA link; the member is told the result is unknown
                try:
                    mark({"status": "uncertain"})
                except Exception:
                    pass  # the Worker turns a stuck "sending" job into "uncertain" later
                return "send_uncertain"
        if state["file_id"] is None:
            return send_link(env, item, video, mark, sending=state["sending"], reason="upload_failed", route=route)
    payload = {"status": "done", "file_id": state["file_id"], "upload_route": route}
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
