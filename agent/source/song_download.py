"""Song finder runner: claims queued jobs from the Worker and delivers the song to Rubika."""
import hashlib
import os
import re
import shutil
import sys
import tempfile
import time

from agent.common import error_log, rubika_route
from agent.source import dl_mega_link, song_finder
from agent.source.art_publish import _api, _rubika, _upload, publishing_allowed

MAX_FILE = 50 * 1024 * 1024
MAX_JOBS = 3
MAX_SECONDS = 900
WARNING = "⚠️ نسخهٔ کامل پیدا نشد؛ این فقط پیش‌نمایش ۳۰ ثانیه‌ای است."
AUDIO_EXTS = (".mp3", ".m4a", ".aac", ".ogg", ".opus", ".wav", ".flac")


class _TooLarge(Exception):
    pass


def _clean(value, limit):
    text = re.sub(r"[\x00-\x1f\x7f\u2028\u2029]+", " ", str(value or ""))
    return re.sub(r"\s+", " ", text).strip()[:limit]


NAME_TITLE = "ℹ️ فایل آهنگ پیدا نشد"
NAME_NOTE = NAME_TITLE + "\nفقط نام آهنگ شناسایی شد."


def _name_only_caption(name):
    lines = ["𝔓𝔒𝔓𝔜 𝔓𝔏𝔄𝔜𝔗ℑ𝔐𝔈 ✦ 🎧 آهنگ", "✫───୨୧───✫", "🎵 " + (_clean(name, 250) or "—"), NAME_NOTE, "♡ 〇 ⎙ ➣  ˡⁱᵏᵉ ᶜᵒᵐᵐᵉⁿᵗ ˢᵃᵛᵉ ˢʰᵃʳᵉ"]
    return chr(10).join(lines)[:1000]


def display_caption(caption):
    """Same layout and Bold/Quote parts as songCaption + styleText in src/message_style.js (UTF-16 offsets)."""
    lines = caption.split("\n")
    link = next((line for line in lines if line.startswith("🔗 ")), None)
    if link:
        foot = next((line for line in lines if line.startswith("♡")), None)
        url = link[2:]
        label = "🔎 شزم:" if re.match(r"https://(?:www\.)?shazam\.com/", url, re.I) else "🔎 لینک آهنگ:"
        lines = [line for line in lines if line not in (link, foot)] + ["", label, url] + ([foot] if foot else [])
    return "\n".join(lines), _style_parts(lines)


def _style_parts(lines):
    parts, offset = [], 0
    for line in lines:
        size = len(line.encode("utf-16-le")) // 2
        if line == WARNING or line == NAME_TITLE:
            kinds = ("Bold", "Quote")
        elif line.startswith("🔎"):
            kinds = ("Bold",)
        else:
            kinds = ()
        parts += [{"type": kind, "from_index": offset, "length": size} for kind in kinds]
        offset += size + 1
    return parts


def _send_name(env, item, name):
    try:
        text = _name_only_caption(name)
        _rubika(env["RUBIKA_TOKEN"], "sendMessage", {
            "chat_id": item.get("chat_id"),
            "text": text,
            "metadata": {"meta_data_parts": _style_parts(text.split("\n"))},
            "reply_to_message_id": item.get("reply_mid"),
        })
    except Exception:
        pass



def build_caption(result):
    title = _clean(result.get("title"), 200) or "—"
    artist = _clean(result.get("artist"), 150) or "—"
    link = _clean(result.get("link"), 1000)
    if len(link) > 400:
        link = ""
    lines = ["𝔓𝔒𝔓𝔜 𝔓𝔏𝔄𝔜𝔗ℑ𝔐𝔈 ✦ 🎧 آهنگ", "✫───୨୧───✫", "🎵 " + title, "🎤 " + artist]
    if not result.get("full"):
        lines.append(WARNING)
    if link:
        lines.append("🔗 " + link)
    lines.append("♡ 〇 ⎙ ➣  ˡⁱᵏᵉ ᶜᵒᵐᵐᵉⁿᵗ ˢᵃᵛᵉ ˢʰᵃʳᵉ")
    return "\n".join(lines)[:1000]


def song_key(result):
    norm = lambda s: "".join(ch for ch in str(s or "").lower() if ch.isalnum())
    artist, title = norm(result.get("artist")), norm(result.get("title"))
    if not artist and not title:
        return None  # nothing stable to key on: never share a cache row
    return "song:" + hashlib.sha1((artist + "|" + title).encode("utf-8")).hexdigest()[:24]


def _fetch_file(url, dest, limit=MAX_FILE):
    import requests

    target, extra = rubika_route.file_request(url)
    with requests.get(target, stream=True, timeout=(10, 60), **({"headers": extra} if extra else {})) as r:
        r.raise_for_status()
        if not str(r.url).startswith("https://"):
            raise ValueError("insecure_redirect")
        if int(r.headers.get("Content-Length") or 0) > limit:
            raise _TooLarge()
        size = 0
        with open(dest, "wb") as f:
            for chunk in r.iter_content(chunk_size=262144):
                size += len(chunk)
                if size > limit:
                    raise _TooLarge()
                f.write(chunk)
        announced = r.headers.get("Content-Length")
        if isinstance(announced, str) and announced.isdigit() and not r.headers.get("Content-Encoding") and int(announced) != size:
            try:
                os.remove(dest)
            except OSError:
                pass
            raise ValueError("download_incomplete")


def _make_progress(env, job_id, seen=None):
    def progress(stage, detail=""):
        if stage == "identified" and seen is not None:
            seen["name"] = str(detail or "")
        try:
            _api(env, "/api/song/progress", {"id": job_id, "stage": stage, "detail": str(detail or "")[:80]})
        except Exception:
            pass

    return progress


def _file_source(env, item, workdir):
    size = item.get("file_size")
    if isinstance(size, int) and size > MAX_FILE:
        raise _TooLarge()
    data = _rubika(env["RUBIKA_TOKEN"], "getFile", {"file_id": item.get("file_id")})
    url = str((data or {}).get("download_url") or "")
    if not url.startswith("https://"):
        raise ValueError("bad_download_url")
    ext = os.path.splitext(str(item.get("file_name") or ""))[1]
    if not re.fullmatch(r"\.[A-Za-z0-9]{1,5}", ext):
        ext = ""
    path = os.path.join(workdir, "input" + ext)
    _fetch_file(url, path)
    return {"kind": "file", "path": path}


def _upload_audio(env, body, filename, types=("Music", "File")):
    last = None
    for ftype in types:
        try:
            data = _rubika(env["RUBIKA_TOKEN"], "requestSendFile", {"type": ftype})
            return _upload(data["upload_url"], body, filename)
        except Exception as exc:
            last = exc
    raise last


def _upload_name(result):
    ext = os.path.splitext(str(result.get("audio_path") or ""))[1].lower()
    ext = ext if ext in AUDIO_EXTS else ".mp3"
    base = re.sub(r"[^\w\- ]+", "", f"{result.get('artist') or ''} - {result.get('title') or ''}").strip()[:80].strip()
    return (base if re.search(r"\w", base) else "song") + ext


def _mark(env, payload):
    return _api(env, "/api/song/mark", payload)


def _log_error(job_id, stage, reason):
    """Safe diagnostics only: exception type or short code, never messages, URLs or tokens."""
    name = reason if isinstance(reason, str) else type(reason).__name__
    print("song_error", job_id, stage, name.lower())
    error_log.report("song", stage, None if isinstance(reason, str) else reason,
                     detail=reason if isinstance(reason, str) else None, job_id=job_id)


def _send_link(env, item, result, caption, workdir, reason, route, sending):
    """Temporary MEGA link instead of the audio file. The Worker posts it as a new reply."""
    job_id = item.get("id")
    if not sending:
        marked = _mark(env, {"id": job_id, "status": "sending"})
        if not (isinstance(marked, dict) and marked.get("updated")):
            return "job_no_longer_running"
    name = " - ".join(p for p in (_clean(result.get("artist"), 70), _clean(result.get("title"), 70)) if p)
    extra = {"reason": reason, "name": name}
    if reason == "upload_failed":
        extra.update(upload_failed=True, upload_route=route)
    try:
        if not (dl_mega_link.configured(env) and dl_mega_link.ensure_megacmd()
                and dl_mega_link.login(env) and dl_mega_link.ensure_folders()):
            raise RuntimeError("mega_unavailable")
        ext = os.path.splitext(_upload_name(result))[1]
        copy = os.path.join(workdir, "link" + ext)
        shutil.copyfile(result["audio_path"], copy)
        url, remote = dl_mega_link.make_link(copy, int(job_id), prefix="sg", ext=ext)
        try:
            answer = _mark(env, {"id": job_id, "status": "link", "url": url, "remote_path": remote, "caption": caption, **extra})
        except Exception:
            dl_mega_link.delete_if_present(remote)
            raise
        if isinstance(answer, dict) and answer.get("updated") is False:  # the job already ended
            dl_mega_link.delete_if_present(remote)
            return "job_no_longer_running"
    except Exception as exc:
        _log_error(job_id, "mega_link", exc)
        try:
            _mark(env, {"id": job_id, "status": "link_failed", **extra})
        except Exception:
            pass
        return "link_failed"
    finally:
        dl_mega_link.logout()
    return "sent_link"


def process(env, item):
    job_id = item.get("id")
    seen = {}
    progress = _make_progress(env, job_id, seen)
    with tempfile.TemporaryDirectory(prefix="song_") as workdir:
        try:
            if item.get("kind") == "file":
                source = _file_source(env, item, workdir)
            else:
                source = {"kind": "link", "url": item.get("url")}
        except _TooLarge:
            _mark(env, {"id": job_id, "status": "failed", "error": "file_too_large"})
            return "failed"
        except Exception as exc:
            _log_error(job_id, "source", exc)
            code = "input_failed" if item.get("kind") == "file" else "download_failed"
            _mark(env, {"id": job_id, "status": "failed", "error": code})
            return "failed"

        try:
            result = song_finder.find_song(source, workdir, progress, env)
        except Exception as exc:
            _log_error(job_id, "find", exc)
            result = {"ok": False, "error": "download_failed"}
        if not isinstance(result, dict) or not result.get("ok"):
            err = result.get("error") if isinstance(result, dict) else None
            code = err if isinstance(err, str) and re.fullmatch(r"[a-z_]{1,40}", err) else "download_failed"
            _log_error(job_id, "result", code)
            marked = _mark(env, {"id": job_id, "status": "failed", "error": code})
            if code == "song_not_found" and seen.get("name") and isinstance(marked, dict) and marked.get("updated"):
                _send_name(env, item, seen["name"])
            return "failed"

        try:
            with open(result["audio_path"], "rb") as fh:
                body = fh.read()
            if not body:
                raise ValueError("empty_audio")
        except Exception as exc:
            _log_error(job_id, "read", exc)
            _mark(env, {"id": job_id, "status": "failed", "error": "download_failed"})
            return "failed"
        caption = build_caption(result)
        route = "bridge" if rubika_route.get_route()["bridge"] else "direct"
        mode = (item.get("upload_mode") or {}).get(route, "direct")
        if len(body) > MAX_FILE:  # really too big: never counted as an upload failure
            return _send_link(env, item, result, caption, workdir, "over_limit", route, False)
        if mode == "link":
            return _send_link(env, item, result, caption, workdir, "link_mode", route, False)
        try:
            file_id = _upload_audio(env, body, _upload_name(result), ("Music",) if mode == "probe" else ("Music", "File"))
        except Exception as exc:
            _log_error(job_id, "upload", exc)
            return _send_link(env, item, result, caption, workdir, "upload_failed", route, False)

        sending = _mark(env, {"id": job_id, "status": "sending"})
        if not (isinstance(sending, dict) and sending.get("updated")):
            return "job_no_longer_running"
        text, parts = display_caption(caption)  # the raw caption is what gets stored and cached
        try:
            _rubika(env["RUBIKA_TOKEN"], "sendFile", {
                "chat_id": item.get("chat_id"),
                "file_id": file_id,
                "text": text,
                **({"metadata": {"meta_data_parts": parts}} if parts else {}),
                "reply_to_message_id": item.get("reply_mid"),
            })
        except RuntimeError as exc:  # explicit Rubika rejection: nothing was posted, a link is safe
            _log_error(job_id, "send", exc)
            return _send_link(env, item, result, caption, workdir, "upload_failed", route, True)
        except Exception as exc:  # unknown result: never resend and never post a link
            _log_error(job_id, "send", exc)
            try:
                _mark(env, {"id": job_id, "status": "uncertain"})
            except Exception:
                pass
            return "uncertain"
        done = {"id": job_id, "status": "done", "file_id": file_id, "caption": caption, "no_cache": not result.get("full"), "upload_route": route}
        key = song_key(result)
        if key:
            done["song_key"] = key
        try:
            _mark(env, done)
        except Exception:
            return "sent_mark_failed"
        return "done"


def run(env):
    for name in ("AGENT_API_BASE_URL", "AGENT_API_TOKEN", "RUBIKA_TOKEN"):
        if not env.get(name):
            print("song_missing_" + name.lower())
            return 1
    try:
        allowed = publishing_allowed(env)
    except Exception:
        allowed = False
    if not allowed:
        print("song_paused_or_unknown")
        return 0
    started = time.monotonic()
    handled = 0
    while handled < MAX_JOBS and time.monotonic() - started < MAX_SECONDS:
        try:
            item = (_api(env, "/api/song/next", {}) or {}).get("item")
        except Exception:
            print("song_api_error")
            return 1
        if not item:
            print("song_queue_empty")
            return 0
        handled += 1
        try:
            status = process(env, item)
        except Exception:
            status = "error"
        print("song_job", item.get("id"), status)
    return 0


if __name__ == "__main__":
    sys.exit(run(dict(os.environ)))
