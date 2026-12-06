"""Manual evidence probe for the "//" song finder: which sources really DELIVER a song file from GitHub Actions?

For each query it tries several yt-dlp sources (and optionally a local Cobalt) and reports one JSON line per attempt:
ok, bytes, seconds, a short title, or the error class. Optionally recognises the music of one sample link (TikTok
metadata, then Shazam). Files are deleted immediately; nothing is sent anywhere; no links or tokens are printed.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import requests

from agent.source.media_download import classify, valid_url

MAX_QUERIES = 3
MAX_BYTES = 50 * 1024 * 1024
SOURCES = (
    ("youtube", "ytsearch3:{q}", []),
    ("youtube_android_vr", "ytsearch3:{q}", ["--extractor-args", "youtube:player_client=android_vr"]),
    ("youtube_web_safari", "ytsearch3:{q}", ["--extractor-args", "youtube:player_client=web_safari"]),
    ("youtube_tv", "ytsearch3:{q}", ["--extractor-args", "youtube:player_client=tv"]),
    ("ytmusic", "https://music.youtube.com/search?q={q}", ["--playlist-items", "1:3"]),
    ("soundcloud", "scsearch3:{q}", []),
)
DOWNLOAD_ARGS = ["--no-warnings", "-f", "bestaudio/best", "-x", "--audio-format", "mp3", "--audio-quality", "5",
                 "--max-filesize", "50M", "--match-filter", "duration>90 & duration<900", "--max-downloads", "1",
                 "--socket-timeout", "20", "--retries", "1"]


def parse_queries(raw: str) -> list[str]:
    return [part.strip() for part in (raw or "").split("|") if part.strip()][:MAX_QUERIES]


def _largest_file(directory: Path):
    files = [p for p in directory.iterdir() if p.is_file()]
    return max(files, key=lambda p: p.stat().st_size) if files else None


def try_ytdlp(target: str, extra: list, runner=subprocess.run) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        command = [sys.executable, "-m", "yt_dlp", *DOWNLOAD_ARGS, *extra, "-o", tmp + "/%(id)s.%(ext)s",
                   "--print", "after_move:%(duration)s|%(title).60s", "--", target]
        try:
            result = runner(command, capture_output=True, text=True, timeout=180)
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "timeout"}
        best = _largest_file(Path(tmp))
        if result.returncode in (0, 101) and best is not None and 100_000 < best.stat().st_size <= MAX_BYTES:
            line = (result.stdout or "").strip().splitlines()[-1:] or [""]
            seconds, _, title = line[0].partition("|")
            return {"ok": True, "bytes": best.stat().st_size, "seconds": seconds[:8], "title": title[:60]}
        stderr = result.stderr or ""
        return {"ok": False, "exit": result.returncode, "class": classify(stderr), "tail": stderr[-200:].replace("\n", " | ")}


def first_search_url(query: str, runner=subprocess.run) -> str:
    command = [sys.executable, "-m", "yt_dlp", "--no-warnings", "--skip-download", "--playlist-items", "1",
               "--socket-timeout", "20", "--retries", "1", "--print", "webpage_url", "--", "ytsearch1:" + query]
    try:
        result = runner(command, capture_output=True, text=True, timeout=90)
    except subprocess.TimeoutExpired:
        return ""
    lines = (result.stdout or "").strip().splitlines()
    return lines[0] if result.returncode == 0 and lines and lines[0].startswith("https://") else ""


def try_cobalt(url: str, api_url: str, session=None) -> dict:
    if not api_url:
        return {"skipped": True}
    if not url:
        return {"ok": False, "error": "no_url"}
    session = session or requests.Session()
    try:
        response = session.post(api_url, json={"url": url, "downloadMode": "audio", "audioFormat": "mp3", "filenameStyle": "basic"},
                                headers={"Accept": "application/json", "Content-Type": "application/json"}, timeout=60)
        payload = response.json()
    except (requests.RequestException, ValueError):
        return {"ok": False, "error": "unreachable_or_invalid"}
    if not isinstance(payload, dict) or payload.get("status") not in ("tunnel", "redirect") or not isinstance(payload.get("url"), str):
        code = str(((payload or {}).get("error") or {}).get("code") or (payload or {}).get("status") or "")[:60] if isinstance(payload, dict) else ""
        return {"ok": False, "http": response.status_code, "error": code}
    total = 0
    try:
        with session.get(payload["url"], stream=True, timeout=(15, 90)) as reply:
            if reply.status_code != 200:
                return {"ok": False, "error": "download_http_%s" % reply.status_code}
            for chunk in reply.iter_content(256 * 1024):
                total += len(chunk)
                if total > MAX_BYTES:
                    break
    except requests.RequestException:
        return {"ok": False, "error": "download_failed"}
    return {"ok": total > 100_000, "bytes": total}


SHAZAM_CODE = (
    "import asyncio, json, sys\n"
    "from shazamio import Shazam\n"
    "async def main():\n"
    "    async with Shazam() as s:\n"
    "        out = await s.recognize(sys.argv[1])\n"
    "    t = out.get('track') if isinstance(out, dict) else None\n"
    "    print(json.dumps({'title': (t or {}).get('title'), 'artist': (t or {}).get('subtitle')}))\n"
    "asyncio.run(main())\n"
)


def probe_sample(url: str, runner=subprocess.run) -> dict:
    """Metadata music fields + Shazam on 12-second cuts of the sample link's audio."""
    report = {"metadata": {}, "shazam": []}
    try:
        info = runner([sys.executable, "-m", "yt_dlp", "-J", "--no-warnings", "--no-playlist", "--socket-timeout", "20", "--retries", "1", "--", url],
                      capture_output=True, text=True, timeout=120)
        data = json.loads(info.stdout) if info.returncode == 0 and info.stdout.strip() else {}
        report["metadata"] = {key: bool(data.get(key)) for key in ("track", "artist", "artists", "album")}
        report["metadata"]["track"] = str(data.get("track") or "")[:60]
    except (subprocess.TimeoutExpired, ValueError):
        report["metadata"] = {"error": "info_failed"}
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / "sample.m4a"
        try:
            runner([sys.executable, "-m", "yt_dlp", "--no-warnings", "--no-playlist", "-f", "bestaudio/best", "--max-filesize", "50M",
                    "--socket-timeout", "20", "--retries", "1", "-o", str(source), "--", url], capture_output=True, text=True, timeout=180)
        except subprocess.TimeoutExpired:
            report["shazam"].append({"error": "download_timeout"})
            return report
        files = [p for p in Path(tmp).iterdir() if p.is_file()]
        if not files:
            report["shazam"].append({"error": "download_failed"})
            return report
        source = files[0]
        for start in (0, 20, 45):
            cut = Path(tmp) / ("cut%d.wav" % start)
            made = runner(["ffmpeg", "-y", "-loglevel", "error", "-ss", str(start), "-t", "12", "-i", str(source), "-ac", "1", "-ar", "44100", str(cut)],
                          capture_output=True, text=True, timeout=60)
            if made.returncode != 0 or not cut.exists() or cut.stat().st_size < 5000:
                report["shazam"].append({"start": start, "error": "cut_failed"})
                break
            try:
                result = runner([sys.executable, "-c", SHAZAM_CODE, str(cut)], capture_output=True, text=True, timeout=120)
            except subprocess.TimeoutExpired:
                report["shazam"].append({"start": start, "error": "timeout"})
                continue
            if result.returncode != 0:
                report["shazam"].append({"start": start, "error": "shazam_unavailable_or_crashed"})
                break
            try:
                found = json.loads((result.stdout or "").strip().splitlines()[-1])
            except (ValueError, IndexError):
                report["shazam"].append({"start": start, "error": "bad_output"})
                continue
            report["shazam"].append({"start": start, "found": bool(found.get("title")), "title": str(found.get("title") or "")[:60],
                                     "artist": str(found.get("artist") or "")[:60]})
            if found.get("title"):
                break
    return report


UA = {"User-Agent": "rubika-agent-brain/1.0"}
SAAVN_BASES = ("https://saavn.dev", "https://jiosaavn-api-privatecvc2.vercel.app")
PIPED_BASES = ("https://pipedapi.kavin.rocks", "https://api.piped.private.coffee", "https://pipedapi.adminforge.de")
INVIDIOUS_BASES = ("https://inv.nadeko.net", "https://invidious.nerdvpn.de", "https://yewtu.be")


def _host(base: str) -> str:
    return base.split("//", 1)[-1]


def fetch_size(session, url: str) -> dict:
    """Streams a file and only counts bytes (never stores it)."""
    total = 0
    try:
        with session.get(url, stream=True, timeout=(15, 60), headers=UA) as reply:
            if reply.status_code != 200:
                return {"ok": False, "error": "download_http_%s" % reply.status_code}
            for chunk in reply.iter_content(256 * 1024):
                total += len(chunk)
                if total > MAX_BYTES:
                    break
    except requests.RequestException:
        return {"ok": False, "error": "download_failed"}
    return {"ok": total > 100_000, "bytes": total}


def _json(session, url: str):
    try:
        reply = session.get(url, timeout=30, headers=UA)
        return reply.json() if reply.status_code == 200 else None
    except (requests.RequestException, ValueError):
        return None


def try_deezer(query: str, session) -> dict:
    data = _json(session, "https://api.deezer.com/search?limit=1&q=" + requests.utils.quote(query))
    track = ((data or {}).get("data") or [None])[0]
    if not isinstance(track, dict):
        return {"ok": False, "error": "no_result"}
    out = {"title": str(track.get("title") or "")[:60], "seconds": track.get("duration"), "preview_only": True}
    preview = track.get("preview")
    out.update(fetch_size(session, preview) if isinstance(preview, str) and preview.startswith("https://") else {"ok": False, "error": "no_preview"})
    return out


def try_saavn(base: str, query: str, session) -> dict:
    data = _json(session, base + "/api/search/songs?limit=1&query=" + requests.utils.quote(query))
    results = (((data or {}).get("data") or {}).get("results")) or []
    if not results or not isinstance(results[0], dict):
        return {"ok": False, "error": "no_result"}
    song = results[0]
    links = [item for item in (song.get("downloadUrl") or []) if isinstance(item, dict) and str(item.get("url") or "").startswith("https://")]
    if not links:
        return {"ok": False, "error": "no_download_url"}
    out = {"title": str(song.get("name") or "")[:60], "seconds": song.get("duration")}
    out.update(fetch_size(session, links[-1]["url"]))
    return out


def try_piped(base: str, query: str, session) -> dict:
    data = _json(session, base + "/search?filter=music_songs&q=" + requests.utils.quote(query))
    items = (data or {}).get("items") or []
    video = next((i.get("url") for i in items if isinstance(i, dict) and str(i.get("url") or "").startswith("/watch?v=")), "")
    if not video:
        return {"ok": False, "error": "no_result"}
    streams = _json(session, base + "/streams/" + video.split("=", 1)[1])
    audio = [a for a in ((streams or {}).get("audioStreams") or []) if isinstance(a, dict) and str(a.get("url") or "").startswith("https://")]
    if not audio:
        return {"ok": False, "error": "no_audio_stream"}
    best = max(audio, key=lambda a: int(a.get("bitrate") or 0))
    return fetch_size(session, best["url"])


def try_invidious(base: str, query: str, session) -> dict:
    data = _json(session, base + "/api/v1/search?type=video&q=" + requests.utils.quote(query))
    video_id = next((i.get("videoId") for i in (data or []) if isinstance(i, dict) and i.get("videoId")), "") if isinstance(data, list) else ""
    if not video_id:
        return {"ok": False, "error": "no_result"}
    return fetch_size(session, base + "/latest_version?local=true&itag=140&id=" + requests.utils.quote(str(video_id)))


def probe_http_sources(query: str, session=None):
    session = session or requests.Session()
    yield "deezer_preview", try_deezer(query, session)
    for base in SAAVN_BASES:
        yield "saavn:" + _host(base), try_saavn(base, query, session)
    for base in PIPED_BASES:
        yield "piped:" + _host(base), try_piped(base, query, session)
    for base in INVIDIOUS_BASES:
        yield "invidious:" + _host(base), try_invidious(base, query, session)


def run(env: dict, runner=subprocess.run, session=None) -> int:
    queries = parse_queries(env.get("PROBE_QUERIES", ""))
    sample = (env.get("PROBE_SAMPLE_URL") or "").strip()
    if not queries and not sample:
        print("song_probe_no_input")
        return 1
    cobalt_url = env.get("PROBE_COBALT_URL", "")
    for index, query in enumerate(queries, 1):
        for name, template, extra in SOURCES:
            row = {"q": index, "source": name, **try_ytdlp(template.format(q=query), extra, runner)}
            print("song_probe", json.dumps(row, sort_keys=True), flush=True)
        if cobalt_url:
            row = {"q": index, "source": "cobalt_youtube", **try_cobalt(first_search_url(query, runner), cobalt_url, session)}
            print("song_probe", json.dumps(row, sort_keys=True), flush=True)
        for name, row in probe_http_sources(query, session):
            print("song_probe", json.dumps({"q": index, "source": name, **row}, sort_keys=True), flush=True)
    if sample:
        if valid_url(sample):
            print("song_probe_sample", json.dumps(probe_sample(sample, runner), sort_keys=True), flush=True)
        else:
            print("song_probe_sample", json.dumps({"valid": False}), flush=True)
    return 0


def main() -> int:
    return run(dict(os.environ))


if __name__ == "__main__":
    sys.exit(main())
