"""Runner for the "///" pro song finder: one Telegram chat, one job at a time.

Every answer is tied to the job that asked for it: only messages newer than the job's own
request count, and a list is remembered by its Telegram message id. When unsure, nothing is sent.
Logs carry job ids and status codes only (the repository is public).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from agent.common import error_log, rubika_route
from agent.source import dl_mega_link
from agent.source import song_download as sd
from agent.source import tg_music as tg
from agent.source.art_publish import _api, _rubika, publishing_allowed
from agent.source.tg_web import TgError, Web, unpack_session

MAX_JOBS = 10  # a list, "more" and the pick are separate jobs
RUN_BUDGET_SECONDS = 900  # no new job or poll after this; the Worker dispatch of the choice then starts a new run
POLL_SECONDS = 5
ANSWER_SECONDS = 100
MAX_CHOICES = 10
STOP_CODES = {"flood", "not_logged_in", "bad_session", "no_session", "needs_join"}

NORM = "(b=>(b.innerText||'').replace(/\\s+/g,' ').trim().slice(0,150))"
MORE_RE = re.compile(r"آهنگ[\s\u200c]*های[\s\u200c]*بیشتر")
CONTROL_RE = re.compile(r"آهنگ[\s\u200c]*های[\s\u200c]*بیشتر|شناسایی موسیقی|^\W*متن ترانه\W*$|^\W*هنرمند\W*$|^[\W_]*$|^\W*(?:منو|قبلی|بعدی|برگشت|بازگشت)\W*$")
FLOOD_RE = re.compile(r"too many|flood|slow down|تعداد درخواست|صبر کنید", re.I)
NOT_FOUND_RE = re.compile(r"پیدا نشد|یافت نشد|not found|no results", re.I)
ERROR_RE = re.compile(r"خطا|\berror\b", re.I)
JOIN_RE = re.compile(r"عضو (?:شوید|کانال)|\bjoin\b|subscribe", re.I)


def results_of(message):
    return [b for b in message.get("buttons") or [] if not CONTROL_RE.search(b)]


def is_list(message):
    found = results_of(message)
    return any("—" in b for b in found) or (len(found) >= 2 and not message.get("audio"))


def has_more(message):
    return any(MORE_RE.search(b) for b in message.get("buttons") or [])


def _squash(text):
    return " ".join(str(text or "").split()).casefold()


def quotes_other_request(message, query):
    """True when a name-search answer visibly quotes some other request (a late answer)."""
    quote = _squash(message.get("quote"))
    return bool(quote) and _squash(query)[:20] not in quote


def error_code(messages):
    """Classify text-only answers (messages with no audio and no buttons)."""
    for m in messages:
        if m.get("audio") or m.get("buttons"):
            continue
        text = str(m.get("text") or "")
        if m.get("quote"):
            text = text.replace(str(m["quote"]), "")
        for code, pattern in (("FLOOD", FLOOD_RE), ("NOT_FOUND", NOT_FOUND_RE), ("BOT_ERROR", ERROR_RE)):
            if pattern.search(text):
                return code
    return None


def _fields():
    return ("({id:+e.dataset.messageId,audio:!!e.querySelector('.Audio'),text:(e.innerText||'').slice(0,300),"
            "quote:((e.querySelector('.EmbeddedMessage')||{}).innerText||''),"
            "buttons:[...e.querySelectorAll('button')].map(" + NORM + ").filter(Boolean)})")


def scan(web, baseline):
    return json.loads(web.js(
        "JSON.stringify(" + tg.MSG + ".filter(e=>!e.classList.contains('own')&&+e.dataset.messageId>%d)"
        ".map(e=>%s))" % (baseline, _fields())) or "[]")


def message_by_id(web, mid):
    return json.loads(web.js(
        "JSON.stringify(" + tg.MSG + ".filter(e=>+e.dataset.messageId===%d).map(e=>%s)[0]||null)" % (mid, _fields())) or "null")


def click_button(web, mid, label):
    if not web.click("(()=>{const m=" + tg.MSG + ".find(e=>+e.dataset.messageId===%d);return m&&[...m.querySelectorAll('button')]"
                     ".find(b=>%s(b)===%s)})()" % (mid, NORM, json.dumps(label)), sec=8):
        raise TgError("CLICK_FAILED")


def new_expr(baseline):
    return tg.MSG + ".filter(e=>!e.classList.contains('own')&&+e.dataset.messageId>%d)" % baseline


def wait_answer(web, baseline, mode, query="", seconds=ANSWER_SECONDS):
    """("audio", None) or ("list", message). mode: link, file, name or pick."""
    end = time.time() + seconds
    picked = identified = join_seen = False
    last = None
    while time.time() < end:
        time.sleep(2)
        messages = scan(web, baseline)
        if mode == "name":
            messages = [m for m in messages if not quotes_other_request(m, query)]
        if any(m["audio"] for m in messages):
            return "audio", None
        lists = [m for m in messages if is_list(m)]
        if mode == "name" and lists:
            current = (lists[-1]["id"], tuple(lists[-1]["buttons"]))
            if current == last:  # the same list twice in a row: it finished loading
                return "list", lists[-1]
            last = current
            continue
        if mode in ("link", "file"):
            identify = [(m["id"], b) for m in messages for b in m["buttons"] if "شناسایی" in b]
            if lists and not picked:
                click_button(web, lists[-1]["id"], results_of(lists[-1])[0])
                picked = True
                continue
            if identify and not identified and not picked:
                click_button(web, identify[-1][0], identify[-1][1])
                identified = True
                continue
        code = error_code(messages)
        if code:
            raise TgError(code)
        join_seen = join_seen or any(JOIN_RE.search(str(m.get("text") or "")) for m in messages if not m["audio"])
    raise TgError("NEEDS_JOIN" if join_seen else "TIMEOUT")


def ask_name(web, query):
    baseline = tg.settled_last_id(web)
    tg.send_text(web, tg.clean_query(query))
    kind, message = wait_answer(web, baseline, "name", query)
    return kind, message, baseline


def is_stale(web, mid):
    """True when something else was searched after this list (our own messages are newer than it)."""
    return bool(web.js(tg.MSG + ".some(e=>e.classList.contains('own')&&+e.dataset.messageId>%d)" % mid))


def current_list(web, item):
    """The remembered list message, or None when it is gone or stale."""
    mid = int(item.get("tg_mid") or 0)
    message = message_by_id(web, mid) if mid else None
    return None if not message or is_stale(web, mid) else message


def search_again(web, item, title=""):
    """A fresh list for the same name, paged forward to the member's page (or until the title is there)."""
    time.sleep(min(60, max(0, int(item.get("search_wait") or 0))))  # keep the gap between Telegram searches
    kind, message, _ = ask_name(web, item.get("query") or "")
    if kind != "list":
        raise TgError("CHOICE_GONE")
    reached = 1
    while reached < int(item.get("pages") or 1) and title not in message["buttons"]:
        following = next_page(web, {"tg_mid": message["id"]})
        if not following:
            break
        message, reached = following, reached + 1
    return message, reached


def pick(web, item):
    """Click the chosen title on its own list; search again when that list is gone or stale."""
    title = str(item.get("title") or "")
    if not title:
        raise TgError("CHOICE_GONE")
    message = current_list(web, item)
    if not message or title not in message["buttons"]:
        message, _ = search_again(web, item, title)
        if title not in message["buttons"]:
            raise TgError("CHOICE_GONE")
    baseline = tg.settled_last_id(web)
    click_button(web, message["id"], title)
    wait_answer(web, baseline, "pick")
    return baseline


def more_list(web, item):
    """(message, extra report fields) for "more songs"."""
    message = current_list(web, item)
    if message:
        following = next_page(web, {"tg_mid": message["id"]})
        if following:
            return following, {}
    else:
        message, reached = search_again(web, item)  # "" is never a button: pages all the way
        if reached >= int(item.get("pages") or 1):
            return message, {}
    if not item.get("choices"):
        raise TgError("CHOICE_GONE")
    return message, {"choices": item["choices"], "more": False}  # no further page: keep the member's list


def next_page(web, item):
    """Press "more songs" and return the new list message, or None."""
    mid = int(item.get("tg_mid") or 0)
    message = message_by_id(web, mid)
    button = next((b for b in (message or {}).get("buttons", []) if MORE_RE.search(b)), None)
    if not button:
        return None
    before = results_of(message)
    baseline = tg.settled_last_id(web)
    click_button(web, mid, button)
    end = time.time() + 40
    while time.time() < end:
        time.sleep(3)
        fresh = [m for m in scan(web, baseline) if is_list(m)]
        if fresh:
            return fresh[-1]
        current = message_by_id(web, mid)
        if current and results_of(current) and results_of(current) != before:
            return current
    return None


def _mark(env, item, status, **extra):
    return _api(env, "/api/tg/mark", {"id": item["id"], "status": status, **extra})


def _claim_send(env, item):
    """True only while the Worker still waits for this job; an ended job sends nothing."""
    answer = _mark(env, item, "sending")
    return isinstance(answer, dict) and bool(answer.get("updated"))


def _progress(env, item, step):
    try:
        _api(env, "/api/tg/progress", {"id": item["id"], "step": step})
    except Exception:  # a progress line must never stop a job
        pass


def probe_audio(path):
    """Length in seconds of a file that has a sound stream."""
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=codec_type:format=duration",
                              "-of", "json", str(path)], capture_output=True, text=True, timeout=60).stdout
        data = json.loads(out)
        if not data.get("streams"):
            raise TgError("NO_AUDIO_INPUT")
        return float(data.get("format", {}).get("duration") or 0)
    except TgError:
        raise
    except Exception:
        raise TgError("INPUT_FAILED") from None


def input_clip(env, item, folder):
    try:
        source = Path(sd._file_source(env, item, str(folder))["path"])
    except Exception:
        raise TgError("INPUT_FAILED") from None
    clip = folder / "clip.mp3"
    tg.make_clip(source, probe_audio(source), clip)
    return clip


def has_real_video(path):
    """True unless ffprobe proves there is no video stream apart from attached cover art."""
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type:stream_disposition=attached_pic",
                              "-of", "json", str(path)], capture_output=True, text=True, timeout=60).stdout
        streams = json.loads(out)["streams"]
        return any(s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic") for s in streams)
    except Exception:
        return True


def _digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def fetch_answer(web, baseline, folder):
    """The bot's audio, saved into a new empty folder so the member's input can never be taken as the answer."""
    given = [p for p in Path(folder).iterdir() if p.is_file()]  # input.* and clip.mp3 in file mode
    target = Path(tempfile.mkdtemp(prefix="answer_", dir=folder))
    path = tg.download(web, new_expr(baseline), target)
    if has_real_video(path) or _digest(path) in {_digest(p) for p in given}:
        raise TgError("BAD_FILE")
    return path


def _words(text):
    """Words of a name, grouped by script, so a Persian title is never compared with a Latin tag."""
    text = str(text or "").casefold().replace("ي", "ی").replace("ك", "ک")
    found = {}
    for word in re.findall(r"[^\W\d_]{3,}", text):
        found.setdefault("fa" if "\u0600" <= word[0] <= "\u06ff" else "latin" if word[0] < "\u0250" else "other", set()).add(word)
    return found


def same_song(info, chosen):
    """False only when the file tags clearly name something else than the chosen "Title — Artist" button."""
    tags = _words("%s %s" % (info.get("title", ""), info.get("artist", "")))
    wanted = _words(chosen)
    shared = [script for script in tags if script in wanted]
    if not shared:
        return True  # nothing comparable
    return any(a.startswith(b) or b.startswith(a) for s in shared for a in tags[s] for b in wanted[s])


def describe(info, title):
    """Title and artist from the file tags, else from the chosen button ("Title — Artist")."""
    name, _, artist = str(title or "").partition("—")
    return {"title": info["title"] if info["title"] != "-" else tg.safe_tag(name),
            "artist": info["artist"] if info["artist"] != "-" else tg.safe_tag(artist), "full": True}


def send_link(env, item, result, caption, folder, reason, route, sending=False):
    """Temporary MEGA link (downloader account) instead of the audio file."""
    if not sending and not _claim_send(env, item):
        return "job_no_longer_running"
    extra = {"reason": reason}
    if reason == "upload_failed":
        extra.update(upload_failed=True, upload_route=route)
    try:
        if not (dl_mega_link.configured(env) and dl_mega_link.ensure_megacmd()
                and dl_mega_link.login(env) and dl_mega_link.ensure_folders()):
            raise RuntimeError("mega_unavailable")
        ext = os.path.splitext(sd._upload_name(result))[1]
        copy = os.path.join(str(folder), "link" + ext)
        shutil.copyfile(result["audio_path"], copy)
        url, remote = dl_mega_link.make_link(copy, int(item["id"]), prefix="sg", ext=ext)
        try:
            answer = _mark(env, item, "link", url=url, remote_path=remote, caption=caption, **extra)
        except Exception:
            dl_mega_link.delete_if_present(remote)
            raise
        if isinstance(answer, dict) and answer.get("updated") is False:
            dl_mega_link.delete_if_present(remote)
            return "job_no_longer_running"
    except Exception as exc:
        error_log.report("tg", "mega_link", exc, job_id=item["id"])
        try:
            _mark(env, item, "link_failed", **extra)
        except Exception:
            pass
        return "link_failed"
    finally:
        dl_mega_link.logout()
    return "link"


def deliver(env, item, path, info, folder):
    """Rubika upload; a MEGA link when the upload fails. An unknown send result is never resent."""
    result = {**describe(info, item.get("title")), "audio_path": str(path)}
    caption = sd.build_caption(result)
    route = "bridge" if rubika_route.get_route()["bridge"] else "direct"
    mode = (item.get("upload_mode") or {}).get(route, "direct")
    body = path.read_bytes()
    if len(body) > sd.MAX_FILE:
        return send_link(env, item, result, caption, folder, "over_limit", route)
    if mode == "link":
        return send_link(env, item, result, caption, folder, "link_mode", route)
    try:
        file_id = sd._upload_audio(env, body, sd._upload_name(result), ("Music",) if mode == "probe" else ("Music", "File"))
    except Exception as exc:
        error_log.report("tg", "upload", exc, job_id=item["id"])
        return send_link(env, item, result, caption, folder, "upload_failed", route)
    if not _claim_send(env, item):
        return "job_no_longer_running"
    try:
        text, parts = sd.display_caption(caption)
        payload = {"chat_id": item["chat_id"], "file_id": file_id, "text": text,
                   "reply_to_message_id": str(item["reply_mid"])}
        if parts:
            payload["metadata"] = {"meta_data_parts": parts}
        _rubika(env["RUBIKA_TOKEN"], "sendFile", payload)
    except RuntimeError as exc:  # Rubika refused: nothing was delivered
        error_log.report("tg", "send", exc, job_id=item["id"])
        return send_link(env, item, result, caption, folder, "upload_failed", route, sending=True)
    except Exception as exc:
        error_log.report("tg", "send", exc, job_id=item["id"])
        _mark(env, item, "uncertain")
        return "uncertain"
    _mark(env, item, "done", file_id=file_id, caption=caption, upload_route=route)
    return "done"


def _report_list(env, item, message, choices=None, more=None):
    _mark(env, item, "list", choices=choices if choices is not None else results_of(message)[:MAX_CHOICES],
          more=has_more(message) if more is None else more, tg_mid=message["id"])
    return "list"


def process(env, web, peer, item, folder):
    if web.js("location.hash") != peer:
        raise TgError("CHAT_NOT_VERIFIED")
    mode = item["mode"]
    if mode == "more":
        message, extra = more_list(web, item)
        return _report_list(env, item, message, **extra)
    if mode == "pick":
        _progress(env, item, "download")
        baseline = pick(web, item)
    elif mode == "name":
        _progress(env, item, "ask")
        kind, message, baseline = ask_name(web, item["query"])
        if kind == "list":
            return _report_list(env, item, message)
    elif mode == "file":
        clip = input_clip(env, item, folder)
        _progress(env, item, "identify")
        baseline = tg.settled_last_id(web)
        tg.send_audio(web, clip)
        wait_answer(web, baseline, "file")
    elif mode == "link":
        _progress(env, item, "ask")
        baseline = tg.settled_last_id(web)
        tg.send_text(web, tg.clean_query(item["query"]))
        wait_answer(web, baseline, "link")
    else:
        raise TgError("INTERNAL")
    path = fetch_answer(web, baseline, folder)
    info = tg.inspect_audio(path)
    if mode == "pick" and not same_song(info, item.get("title")):
        raise TgError("WRONG_SONG")
    _progress(env, item, "upload")
    return deliver(env, item, path, info, folder)


def run(env=None):
    env = dict(os.environ) if env is None else env
    for name in ("AGENT_API_BASE_URL", "AGENT_API_TOKEN", "RUBIKA_TOKEN"):
        if not str(env.get(name, "")).strip():
            raise RuntimeError("Missing environment variable: " + name)
    session_text = env.pop("TG_WEB_SESSION", "")
    os.environ.pop("TG_WEB_SESSION", None)  # Chrome and ffmpeg must not inherit the Telegram session
    if not publishing_allowed(env):
        return 0
    web = peer = None
    started = time.time()
    handled = 0
    try:
        while handled < MAX_JOBS and time.time() - started <= RUN_BUDGET_SECONDS:
            try:
                answer = _api(env, "/api/tg/next", {})
            except Exception:
                if not handled:
                    raise
                break  # a lost poll is not a failed run; a later choice still dispatches a new one
            item = answer.get("item")
            if not item:
                # A member is still choosing: stay up (no new setup for the pick) and keep serving everyone else.
                if not (handled and answer.get("choosing")):
                    break
                time.sleep(POLL_SECONDS)
                continue
            handled += 1
            try:
                time.sleep(min(60, max(0, int(item.get("wait") or 0))))
                if web is None:
                    _progress(env, item, "open")
                    session = unpack_session(session_text)
                    web = Web()
                    peer = tg.open_chat(web, session)
                with tempfile.TemporaryDirectory() as folder:
                    print("tg_job", item["id"], process(env, web, peer, item, Path(folder)))
            except Exception as exc:  # the job ends here; a job already "sending" is left for the Worker to settle
                code = str(exc).lower() if isinstance(exc, TgError) else "internal"
                print("tg_job", item["id"], "failed", code, "" if isinstance(exc, TgError) else type(exc).__name__)
                _mark(env, item, "failed", error=code)
                if web is not None:
                    web.close()
                    web = None
                if code in STOP_CODES:
                    break
                if code == "timeout":
                    time.sleep(45)  # let a late answer arrive before the next job takes its baseline
    finally:
        if web is not None:
            web.close()
    return 0


if __name__ == "__main__":
    sys.exit(run())
