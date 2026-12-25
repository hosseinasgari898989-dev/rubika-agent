"""Owner command "/تست ابزارها": upload one small song and one small video to the owner's private chat, through
the same calls as a real delivery and on the current route. Each file is sent once; an unknown result is never resent.
Logs carry feature names and result codes only (the repository is public)."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

from agent.common import error_log
from agent.source import media_download as md
from agent.source import song_download as sd
from agent.source.art_publish import _api, _rubika, publishing_allowed

# About 1 MB of audio and 3 MB of video: the size of an ordinary request, made locally (no media is fetched).
SONG_ARGS = ["-f", "lavfi", "-i", "sine=frequency=440:duration=40", "-b:a", "192k"]
VIDEO_ARGS = ["-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=12", "-f", "lavfi", "-i", "sine=duration=12",
              "-c:v", "libx264", "-pix_fmt", "yuv420p", "-b:v", "2M", "-c:a", "aac", "-shortest"]


def make_file(args, path):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args, str(path)], check=True, timeout=120)


def test_song(env, chat_id, folder):
    path = Path(folder) / "tools-test.mp3"
    make_file(SONG_ARGS, path)
    result = {"title": "تست ابزارها", "artist": "Rubika-Agent", "full": True, "audio_path": str(path)}

    def upload():
        return sd._upload_audio(env, path.read_bytes(), sd._upload_name(result))

    text, parts = sd.display_caption(sd.build_caption(result))
    payload = {"chat_id": chat_id, "text": text}
    if parts:
        payload["metadata"] = {"meta_data_parts": parts}
    return upload, payload


def test_video(env, chat_id, folder):
    path = Path(folder) / "tools-test.mp4"
    make_file(VIDEO_ARGS, path)
    return (lambda: md.upload_video(env["RUBIKA_TOKEN"], str(path))), {"chat_id": chat_id}


def attempt(env, chat_id, feature, folder):
    """ok | upload_failed | refused | uncertain | setup_failed"""
    try:
        upload, payload = (test_song if feature == "song" else test_video)(env, chat_id, folder)
    except Exception as exc:
        error_log.report("tools", "make_file", exc)
        return "setup_failed"
    try:
        file_id = upload()
    except Exception as exc:
        error_log.report("tools", "upload", exc)
        return "upload_failed"
    try:
        _rubika(env["RUBIKA_TOKEN"], "sendFile", {**payload, "file_id": file_id})
    except RuntimeError as exc:  # explicit Rubika rejection: nothing was delivered
        error_log.report("tools", "send", exc)
        return "refused"
    except Exception as exc:  # the file may have arrived: never send it again
        error_log.report("tools", "send", exc)
        return "uncertain"
    return "ok"


def run(env=None):
    env = dict(os.environ) if env is None else env
    for name in ("AGENT_API_BASE_URL", "AGENT_API_TOKEN", "RUBIKA_TOKEN"):
        if not str(env.get(name, "")).strip():
            raise RuntimeError("Missing environment variable: " + name)
    if not publishing_allowed(env):
        _api(env, "/api/tools/abort", {})
        return 0
    test = _api(env, "/api/tools/next", {}).get("test")
    if not test:
        print("tools_test nothing_queued")
        return 0
    for feature in ("song", "dl"):
        with tempfile.TemporaryDirectory(prefix="tools") as folder:
            route = md.current_route()
            outcome = attempt(env, test["chat_id"], feature, folder)
        print("tools_test", feature, route, outcome, flush=True)
        _api(env, "/api/tools/result", {"id": test["id"], "feature": feature, "outcome": outcome, "route": route})
    return 0


if __name__ == "__main__":
    sys.exit(run())
