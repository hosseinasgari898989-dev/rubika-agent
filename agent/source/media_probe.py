"""Manual evidence probe for the group downloader: what can yt-dlp and Cobalt see for each sample link?

Nothing is downloaded, sent or stored. For every link it prints ONE JSON line with only structure
(types, counts, error codes), never the link, captions or media URLs. Used to decide how to support
photos, carousels and TikTok slideshows.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from urllib.parse import urlsplit

import requests

from agent.source.media_download import classify, valid_url

MAX_URLS = 6


def parse_urls(raw: str) -> list[str]:
    return [part for part in re.split(r"[\s,]+", raw or "") if part][:MAX_URLS]


def _entry_summary(entry: dict) -> dict:
    formats = entry.get("formats") or []
    has_video = any((f.get("vcodec") or "none") != "none" for f in formats if isinstance(f, dict))
    has_audio = any((f.get("acodec") or "none") != "none" for f in formats if isinstance(f, dict))
    return {
        "ext": str(entry.get("ext") or "")[:8],
        "formats": len(formats),
        "has_video": has_video,
        "has_audio": has_audio,
        "duration": entry.get("duration"),
        "size": "%sx%s" % (entry.get("width"), entry.get("height")),
        "has_thumbnail": bool(entry.get("thumbnail") or entry.get("thumbnails")),
    }


def summarize_ytdlp(info: dict) -> dict:
    entries = info.get("entries") if isinstance(info.get("entries"), list) else None
    items = [_entry_summary(e) for e in (entries if entries is not None else [info]) if isinstance(e, dict)]
    return {
        "ok": True,
        "extractor": str(info.get("extractor_key") or "")[:30],
        "type": str(info.get("_type") or "video"),
        "items": len(items),
        "caption_chars": len(str(info.get("description") or info.get("title") or "")),
        "details": items[:10],
    }


def probe_ytdlp(url: str, runner=subprocess.run) -> dict:
    command = [sys.executable, "-m", "yt_dlp", "-J", "--no-warnings", "--socket-timeout", "20", "--retries", "1", "--", url]
    try:
        result = runner(command, capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "timeout"}
    if result.returncode != 0 or not (result.stdout or "").strip():
        stderr = result.stderr or ""
        return {"ok": False, "exit": result.returncode, "class": classify(stderr),
                "tail": stderr[-300:].replace("\n", " | ")}
    try:
        return summarize_ytdlp(json.loads(result.stdout))
    except ValueError:
        return {"ok": False, "error": "invalid_json"}


def summarize_cobalt(payload: dict) -> dict:
    status = str(payload.get("status") or "")
    out = {"status": status[:20]}
    if status == "error":
        out["error"] = str((payload.get("error") or {}).get("code") or "")[:60]
    picker = payload.get("picker")
    if isinstance(picker, list):
        out["picker_items"] = len(picker)
        out["picker_types"] = sorted({str(i.get("type") or "?")[:10] for i in picker if isinstance(i, dict)})
        out["has_audio"] = bool(payload.get("audio"))
    out["filename_ext"] = os.path.splitext(str(payload.get("filename") or ""))[1][:8]
    return out


def probe_cobalt(url: str, api_url: str, session=None) -> dict:
    if not api_url:
        return {"skipped": True}
    session = session or requests.Session()
    try:
        response = session.post(
            api_url, json={"url": url, "videoQuality": "720", "filenameStyle": "basic"},
            headers={"Accept": "application/json", "Content-Type": "application/json"}, timeout=60,
        )
    except requests.RequestException:
        return {"ok": False, "error": "unreachable"}
    try:
        payload = response.json()
    except ValueError:
        payload = None
    if not isinstance(payload, dict) or (response.status_code != 200 and payload.get("status") != "error"):
        return {"ok": False, "http": response.status_code}
    return {"ok": True, "http": response.status_code, **summarize_cobalt(payload)}


def run(env: dict, runner=subprocess.run, session=None) -> int:
    urls = parse_urls(env.get("PROBE_URLS", ""))
    if not urls:
        print("probe_no_urls")
        return 1
    cobalt_url = env.get("PROBE_COBALT_URL", "")
    for index, url in enumerate(urls, 1):
        if not valid_url(url):
            print("probe_result", json.dumps({"n": index, "valid": False}, sort_keys=True))
            continue
        row = {"n": index, "valid": True, "host": (urlsplit(url).hostname or "")[:30],
               "yt_dlp": probe_ytdlp(url, runner), "cobalt": probe_cobalt(url, cobalt_url, session)}
        print("probe_result", json.dumps(row, sort_keys=True), flush=True)
    return 0


def main() -> int:
    return run(dict(os.environ))


if __name__ == "__main__":
    sys.exit(main())
