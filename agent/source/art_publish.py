"""Publish ONE owner-approved member art per run to the MAIN channel (not a forward: download + re-upload)."""
from __future__ import annotations

import argparse
import io
import json
import mimetypes
import os
import re
import sys
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone

from agent.common import error_log, rubika_route

RUBIKA_API = "https://botapi.rubika.ir/v3"
USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{2,31}$")
CHANNEL_LINE = "CHANEL» @poppy_play_time_HV"
REACT_LINE = "♡ 〇 ⎙ ➣  ˡⁱᵏᵉ ᶜᵒᵐᵐᵉⁿᵗ ˢᵃᵛᵉ ˢʰᵃʳᵉ"
MAX_IMAGE_BYTES = 15 * 1024 * 1024
MAX_PNG_BYTES = 9 * 1024 * 1024


def build_caption(username: str | None) -> str:
    """Owner-approved templates. The id has a space before it and a newline after it so Rubika underlines it."""
    if username and USERNAME_RE.fullmatch(username):
        return "\n".join([
            "𝔓𝔒𝔓𝔜 𝔓𝔏𝔄𝔜𝔗ℑ𝔐𝔈",
            "✫───୨୧───✫",
            "🎨 آرت: @" + username + " ",
            CHANNEL_LINE,
            "☬ ✯ 𖠋 ✦ ☬",
            REACT_LINE,
        ])
    return "\n".join(["𝔓𝔒𝔓𝔜 𝔓𝔏𝔄𝔜𝔗ℑ𝔐𝔈 ✦ 🖼 والپیپر", CHANNEL_LINE, REACT_LINE])


def gate_is_open(env: dict) -> bool:
    return env.get("RUBIKA_AGENT_ART_MAIN_CHANNEL_GATE", "") == "open"


def daily_cap(env: dict) -> int:
    raw = env.get("RUBIKA_AGENT_ART_DAILY_CAP", "")
    return min(40, max(1, int(raw))) if raw.isdigit() else 10


def _json_call(url: str, payload: dict, headers: dict | None = None, timeout: int = 30) -> dict:
    request = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json", "User-Agent": "rubika-agent-brain/1.0", **(headers or {})},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read(1024 * 1024).decode("utf-8"))


def _rubika(token: str, method: str, payload: dict) -> dict:
    url, extra = rubika_route.api_request(token, method)
    try:
        data = _json_call(url, payload, extra, timeout=90) if extra else _json_call(url, payload)
        if data.get("status") != "OK":
            raise RuntimeError("rubika_" + method + "_" + str(data.get("status_det") or data.get("status"))[:40])
    except Exception as exc:
        error_log.report("rubika", method, exc)
        raise
    return data.get("data") or {}


def _download(url: str) -> bytes:
    if not url.startswith("https://"):
        raise RuntimeError("download_url_not_https")
    target, extra = rubika_route.file_request(url)
    with urllib.request.urlopen(urllib.request.Request(target, headers={"User-Agent": "rubika-agent-brain/1.0", **extra}), timeout=600 if extra else 60) as response:
        body = response.read(MAX_IMAGE_BYTES + 1)
        announced = response.headers.get("Content-Length")
        encoded = response.headers.get("Content-Encoding")
    if not body or len(body) > MAX_IMAGE_BYTES:
        raise RuntimeError("image_size_invalid")
    # http.client does not raise on an early end of a read(amt): compare with the announced size.
    if isinstance(announced, str) and announced.isdigit() and not encoded and int(announced) != len(body):
        raise RuntimeError("download_incomplete")
    return body


def to_png(body: bytes) -> bytes:
    """Rubika shows PNG as an inline photo (other formats look like file attachments): always publish PNG."""
    from PIL import Image

    image = Image.open(io.BytesIO(body))
    image.load()
    if image.mode not in ("RGB", "RGBA", "L"):
        image = image.convert("RGBA" if "A" in image.getbands() else "RGB")
    side = 4096
    for _ in range(5):
        work = image.copy()
        if max(work.size) > side:
            work.thumbnail((side, side), Image.LANCZOS)
        buffer = io.BytesIO()
        work.save(buffer, "PNG", optimize=True)
        data = buffer.getvalue()
        if len(data) <= MAX_PNG_BYTES:
            return data
        side = int(side * 0.75)
    raise RuntimeError("png_too_large")


def _upload(upload_url: str, body: bytes, filename: str) -> str:
    try:
        return _upload_once(upload_url, body, filename)
    except Exception as exc:
        error_log.report("rubika", "upload_file", exc, size=len(body))
        raise


def _upload_once(upload_url: str, body: bytes, filename: str) -> str:
    boundary = "----art" + uuid.uuid4().hex
    mime = mimetypes.guess_type(filename)[0] or "image/jpeg"
    head = ("--" + boundary + '\r\nContent-Disposition: form-data; name="file"; filename="' + filename
            + '"\r\nContent-Type: ' + mime + "\r\n\r\n").encode("utf-8")
    data = head + body + ("\r\n--" + boundary + "--\r\n").encode("utf-8")
    target, extra = rubika_route.file_request(upload_url)
    request = urllib.request.Request(target, data=data, method="POST",
                                     headers={"Content-Type": "multipart/form-data; boundary=" + boundary, "User-Agent": "rubika-agent-brain/1.0", **extra})
    with urllib.request.urlopen(request, timeout=600 if extra else 120) as response:
        result = json.loads(response.read(1024 * 1024).decode("utf-8"))
    file_id = (result.get("data") or {}).get("file_id")
    if not isinstance(file_id, str) or not file_id:
        raise RuntimeError("upload_no_file_id_" + str(result.get("status_det") or result.get("status") or "")[:40])
    return file_id


# Delivery marks: the Worker may wait on three Rubika calls (10 s each), so 30 s is too tight.
SLOW_MARK_PATHS = ("/api/dl/mark", "/api/song/mark")
SLOW_MARK_TIMEOUT = 60


def _api(env: dict, path: str, payload: dict) -> dict:
    base = env["AGENT_API_BASE_URL"].rstrip("/")
    headers = {"Authorization": "Bearer " + env["AGENT_API_TOKEN"]}
    if path in SLOW_MARK_PATHS:
        return _json_call(base + path, payload, headers, timeout=SLOW_MARK_TIMEOUT)
    return _json_call(base + path, payload, headers)


def _get_json(env: dict, path: str) -> dict:
    request = urllib.request.Request(
        env["AGENT_API_BASE_URL"].rstrip("/") + path,
        headers={"Authorization": "Bearer " + env["AGENT_API_TOKEN"], "Accept": "application/json",
                 "User-Agent": "rubika-agent-brain/1.0"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read(1024 * 1024).decode("utf-8"))


def publishing_allowed(env: dict) -> bool:
    """Fail closed: emergency pause, bot power off, or an unreadable state all stop publishing."""
    try:
        control = _get_json(env, "/api/brain/publishing-control")
    except Exception:
        return False
    return control.get("ok") is True and control.get("paused") is not True and control.get("publishing_paused") is not True


def run(env: dict, *, test: bool = False) -> int:
    if not test and not gate_is_open(env):
        print("art_gate_closed")
        return 0
    channel = env.get("RUBIKA_CHANNEL_GUID" if test else "RUBIKA_MAIN_CHANNEL_GUID", "")
    if not channel or not env.get("RUBIKA_TOKEN"):
        print("art_missing_channel_or_token")
        return 1
    if not test and not publishing_allowed(env):
        print("art_publishing_paused_or_unknown")
        return 0
    if not test:
        day_key = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        sent_today = _api(env, "/api/art/stats", {"day": day_key}).get("published_today", 0)
        if int(sent_today) >= daily_cap(env):
            print("art_daily_cap_reached")
            return 0
    item = _api(env, "/api/art/next", {}).get("item")
    if not item:
        print("art_queue_empty")
        return 0
    art_id = int(item["id"])
    token = env["RUBIKA_TOKEN"]
    try:
        info = _rubika(token, "getFile", {"file_id": item["file_id"]})
        body = to_png(_download(str(info.get("download_url") or "")))
        upload_url = _rubika(token, "requestSendFile", {"type": "Image"}).get("upload_url")
        new_file_id = _upload(str(upload_url), body, "art" + str(art_id) + ".png")
    except Exception as exc:  # nothing was posted yet, so a retry is safe
        _api(env, "/api/art/mark", {"id": art_id, "status": "failed"})
        print("art_prepare_failed", type(exc).__name__, str(exc)[:80])
        return 1
    try:
        sent = _rubika(token, "sendFile", {
            "chat_id": channel, "file_id": new_file_id, "text": build_caption(item.get("username")),
        })
    except Exception as exc:  # the post may or may not exist: never retry automatically
        _api(env, "/api/art/mark", {"id": art_id, "status": "uncertain"})
        print("art_send_uncertain", type(exc).__name__, str(exc)[:80])
        return 1
    if not test:
        _api(env, "/api/art/mark", {"id": art_id, "status": "published", "message_id": str(sent.get("message_id") or "")})
    else:  # TEST run: the image went to the TEST channel only, so put it back in the queue
        _api(env, "/api/art/mark", {"id": art_id, "status": "failed"})
    print("art_published", art_id, "credit" if item.get("username") else "wallpaper_style")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--test", action="store_true")
    args = parser.parse_args(argv)
    return run(dict(os.environ), test=args.test)


if __name__ == "__main__":
    sys.exit(main())
