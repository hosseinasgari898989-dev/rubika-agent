"""Manual test of the Telegram song bot through Telegram Web. Not connected to the Rubika bot.

The log is public: only codes, sizes, durations and cleaned audio tags are printed.
Every request is sent once; an unclear send is never repeated.
"""
import base64
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import quote, urlsplit

from agent.source.tg_web import LOGGED, WEB, TgError, Web, unpack_session

BOT = "musicforrubikabot"
BOX = "#editable-message-text"
MODAL = "#editable-message-text-modal, .Modal [contenteditable], [role=dialog] [contenteditable]"
MSG = "[...document.querySelectorAll('.Message')]"
ANSWER_SECONDS = 90
MAX_BYTES = 50 * 1024 * 1024
LINK_HOSTS = ("tiktok.com", "youtube.com", "youtu.be", "instagram.com")


def clean_query(value):
    """One line: a TikTok/YouTube/Instagram https link, or a short song name. Never a bot command."""
    text = str(value or "").strip()
    if not text or len(text) > 300 or any(ord(c) < 32 for c in text) or text.startswith("/"):
        raise TgError("BAD_INPUT")
    if "://" in text:
        parts = urlsplit(text)
        host = (parts.hostname or "").lower()
        if parts.scheme != "https" or " " in text or not any(host == h or host.endswith("." + h) for h in LINK_HOSTS):
            raise TgError("BAD_INPUT")
    elif len(text) > 100:
        raise TgError("BAD_INPUT")
    return text


def safe_tag(value):
    text = re.sub(r"(?i)\b(?:https?://|www\.|t\.me/)\S*|@\w+", " ", str(value or ""))
    text = re.sub(r"[\x00-\x1f\x7f\u2028\u2029]+", " ", text).replace("::", ":")
    return re.sub(r"\s+", " ", text).strip()[:80] or "-"


def inspect_audio(path):
    """Returns size, duration and tags, or raises BAD_FILE."""
    size = os.path.getsize(path)
    if not 10_000 <= size <= MAX_BYTES:
        raise TgError("BAD_FILE")
    done = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
                          capture_output=True, text=True, timeout=60)
    try:
        data = json.loads(done.stdout)
        if not any(s.get("codec_type") == "audio" for s in data["streams"]):
            raise ValueError("no audio")
        seconds = float(data["format"]["duration"])
    except (KeyError, TypeError, ValueError):
        raise TgError("BAD_FILE") from None
    tags = {k.lower(): v for k, v in (data["format"].get("tags") or {}).items()}
    return {"size": size, "seconds": seconds, "title": safe_tag(tags.get("title")), "artist": safe_tag(tags.get("artist"))}


def last_id(web):
    return web.js("Math.max(0,...%s.map(e=>+e.dataset.messageId||0))" % MSG) or 0


def settled_last_id(web):
    """Waits for the old history to finish loading, so an old song is never taken as the answer."""
    seen, since = -1, time.time()
    end = time.time() + 30
    while time.time() < end:
        now = last_id(web)
        if now != seen:
            seen, since = now, time.time()
        elif now and time.time() - since >= 4:
            return now
        time.sleep(1)
    raise TgError("CHAT_NOT_VERIFIED")


def open_chat(web, session):
    origin = "%s://%s" % urlsplit(WEB)[:2]
    web.cdp("Page.enable")
    web.cdp("Page.addScriptToEvaluateOnNewDocument", source=(
        "if(location.origin===%s&&!sessionStorage.getItem('tg_in')){for(const [k,v] of Object.entries(%s))"
        "localStorage.setItem(k,v);sessionStorage.setItem('tg_in','1')}" % (json.dumps(origin), json.dumps(session))))
    web.cdp("Page.navigate", url=WEB)
    if not web.wait(LOGGED, 60):
        raise TgError("NOT_LOGGED_IN")
    # A fresh browser has no open chat, so a chat that opens now was opened by this username link.
    if web.js("/^#-?\\d/.test(location.hash)"):
        raise TgError("CHAT_NOT_VERIFIED")
    web.cdp("Page.navigate", url="about:blank")
    web.cdp("Page.navigate", url=WEB + "#?tgaddr=" + quote("tg://resolve?domain=" + BOT, safe=""))
    peer = web.wait("(()=>{const h=document.querySelector('.MiddleHeader');"
                    "return /^#\\d+$/.test(location.hash)&&h&&/\\bbot\\b|monthly users?/i.test(h.innerText)"
                    "&&document.querySelector('%s')&&location.hash})()" % BOX, 60)
    if not peer:
        raise TgError("CHAT_NOT_VERIFIED")
    return peer


def send_text(web, text):
    web.js("(()=>{const e=document.querySelector('%s');e.focus();document.execCommand('selectAll')})()" % BOX)
    web.cdp("Input.insertText", text=text)
    time.sleep(3)
    for kind in ("keyDown", "keyUp"):
        web.cdp("Input.dispatchKeyEvent", type=kind, key="Enter", code="Enter", windowsVirtualKeyCode=13,
                text="\r" if kind == "keyDown" else "")
    if not web.wait("!document.querySelector('%s').innerText.trim()" % BOX, 10):
        raise TgError("UNKNOWN_SEND")


def send_audio(web, path):
    data = base64.b64encode(Path(path).read_bytes()).decode()
    web.js("(()=>{const t=new DataTransfer();t.items.add(new File([Uint8Array.from(atob('%s'),c=>c.charCodeAt(0))],"
           "'clip.mp3',{type:'audio/mpeg'}));const e=document.querySelector('%s');e.focus();"
           "e.dispatchEvent(new ClipboardEvent('paste',{clipboardData:t,bubbles:true,cancelable:true}))})()" % (data, BOX))
    time.sleep(3)
    send_button = ("(()=>{const c=document.querySelector('%s');if(!c)return;const k=c.getBoundingClientRect(),"
                   "y=k.y+k.height/2;return [...document.querySelectorAll('button')].filter(b=>{"
                   "const r=b.getBoundingClientRect();return r.width&&Math.abs(r.y+r.height/2-y)<30&&r.x>k.x+k.width/2})"
                   ".sort((a,z)=>z.getBoundingClientRect().x-a.getBoundingClientRect().x)[0]})()" % MODAL)
    if not web.click(send_button):
        raise TgError("SEND_FAILED")
    if not web.wait("!document.querySelector('%s')" % MODAL, 20):
        raise TgError("UNKNOWN_SEND")


def wait_for_audio(web, baseline):
    """Presses at most one result button and one identify button, then returns the new-messages expression."""
    new = "%s.filter(e=>!e.classList.contains('own')&&+e.dataset.messageId>%d)" % (MSG, int(baseline))
    buttons = new + ".flatMap(m=>[...m.querySelectorAll('button')])"
    picked = asked = False
    end = time.time() + ANSWER_SECONDS
    while time.time() < end:
        time.sleep(2)
        if web.js(new + ".some(e=>e.querySelector('.Audio'))"):
            return new
        if web.js(new + ".some(e=>/خطا|\\berror\\b|too many|flood/i.test(e.innerText))"):
            raise TgError("BOT_ERROR")
        if not picked and web.js(buttons + ".some(b=>b.innerText.includes('—'))"):
            picked = web.click(buttons + ".find(b=>b.innerText.includes('—'))", sec=5)
        elif not asked and web.js(buttons + ".some(b=>/شناسایی/.test(b.innerText))"):
            asked = web.click(buttons + ".find(b=>/شناسایی/.test(b.innerText))", sec=5)
    raise TgError("TIMEOUT")


def download(web, new, folder):
    web.cdp("Page.setDownloadBehavior", behavior="allow", downloadPath=str(folder))
    if not web.click(new + ".map(m=>m.querySelector('.Audio')).filter(Boolean).pop()", button="right"):
        raise TgError("DOWNLOAD_FAILED")
    time.sleep(1)
    if not web.click("[...document.querySelectorAll('[role=menuitem], .MenuItem')]"
                     ".find(e=>/^download/i.test(e.innerText.trim()))"):
        raise TgError("DOWNLOAD_FAILED")
    for _ in range(90):
        time.sleep(1)
        got = [p for p in Path(folder).iterdir() if p.suffix != ".crdownload" and not p.name.startswith(".")]
        if got:
            return got[0]
    raise TgError("DOWNLOAD_FAILED")


def request(web, peer, send, value, folder):
    if web.js("location.hash") != peer:
        raise TgError("CHAT_NOT_VERIFIED")
    baseline = settled_last_id(web)
    started = time.time()
    send(web, value)
    new = wait_for_audio(web, baseline)
    answered = round(time.time() - started)
    folder.mkdir()
    path = download(web, new, folder)
    info = inspect_audio(path)
    info["answered"] = answered
    return path, info


def report(name, info):
    print("tg_test %s OK answer=%ss size=%.1fMB duration=%ds title=%s artist=%s" % (
        name, info["answered"], info["size"] / 1048576, info["seconds"], info["title"], info["artist"]))


def make_clip(source, seconds, target):
    start = "40" if seconds > 60 else "0"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", start, "-t", "15", "-i", str(source),
                    "-vn", "-ac", "1", "-b:a", "128k", str(target)], check=True, timeout=60)


def run(query, audio_test, session_text):
    step = "start"
    web = None
    try:
        query, session = clean_query(query), unpack_session(session_text)
        with tempfile.TemporaryDirectory(prefix="tg_") as tmp:
            web = Web()
            step = "open"
            peer = open_chat(web, session)
            step = "query"
            path, info = request(web, peer, send_text, query, Path(tmp) / "one")
            report(step, info)
            if audio_test:
                step = "audio"
                clip = Path(tmp) / "clip.mp3"
                make_clip(path, info["seconds"], clip)
                time.sleep(10)  # keep the bot and the account calm
                report(step, request(web, peer, send_audio, clip, Path(tmp) / "two")[1])
        return 0
    except TgError as exc:
        print("tg_test %s FAIL %s" % (step, exc))
        return 1
    except Exception as exc:
        print("tg_test %s FAIL INTERNAL_%s" % (step, type(exc).__name__.upper()))
        return 1
    finally:
        if web:
            web.close()


def main(env):
    # Inputs are read from the event file so that a link never shows up in the step's environment log.
    try:
        inputs = json.loads(Path(env["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))["inputs"]
    except (KeyError, TypeError, ValueError, OSError):
        print("tg_test start FAIL BAD_INPUT")
        return 1
    audio = str(inputs.get("audio_test", "true")).lower() == "true"
    return run(inputs.get("query"), audio, env.get("TG_WEB_SESSION"))


if __name__ == "__main__":
    sys.exit(main(dict(os.environ)))
