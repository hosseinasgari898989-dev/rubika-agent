from __future__ import annotations

import contextlib
import io
import json
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from agent.source import song_probe as sp


def completed(stdout="", stderr="", code=0):
    return subprocess.CompletedProcess([], code, stdout, stderr)


def writing_runner(size=200_000, code=101, stdout="215|Great Song", stderr=""):
    def runner(command, **kwargs):
        if "-o" in command:
            template = command[command.index("-o") + 1]
            Path(template.replace("%(id)s.%(ext)s", "abc.mp3")).write_bytes(b"x" * size)
        return completed(stdout, stderr, code)
    return runner


class ProbeTests(unittest.TestCase):
    def test_parse_queries(self):
        self.assertEqual(sp.parse_queries(" a b | c |  | d | e | f"), ["a b", "c", "d"])
        self.assertEqual(sp.parse_queries(""), [])

    def test_ytdlp_success_after_max_downloads(self):
        out = sp.try_ytdlp("ytsearch3:x", [], writing_runner())
        self.assertEqual(out, {"ok": True, "bytes": 200_000, "seconds": "215", "title": "Great Song"})

    def test_ytdlp_tiny_file_or_failure_is_not_ok(self):
        self.assertFalse(sp.try_ytdlp("t", [], writing_runner(size=500))["ok"])
        out = sp.try_ytdlp("t", [], lambda *a, **k: completed("", "ERROR: Sign in to confirm you're not a bot", 1))
        self.assertEqual((out["ok"], out["exit"]), (False, 1))
        self.assertIn("not a bot", out["tail"])

    def test_ytdlp_timeout(self):
        def boom(*a, **k):
            raise subprocess.TimeoutExpired("x", 1)
        self.assertEqual(sp.try_ytdlp("t", [], boom), {"ok": False, "error": "timeout"})

    def test_command_filters_previews_and_limits(self):
        seen = {}
        def runner(command, **kwargs):
            seen["c"] = command
            return completed("", "", 1)
        sp.try_ytdlp("scsearch3:x", ["--extractor-args", "youtube:player_client=tv"], runner)
        command = seen["c"]
        self.assertIn("duration>90 & duration<900", command)
        self.assertIn("--max-downloads", command)
        self.assertIn("--max-filesize", command)
        self.assertEqual(command[-2:], ["--", "scsearch3:x"])

    def test_first_search_url(self):
        self.assertEqual(sp.first_search_url("q", lambda *a, **k: completed("https://www.youtube.com/watch?v=1\n")), "https://www.youtube.com/watch?v=1")
        self.assertEqual(sp.first_search_url("q", lambda *a, **k: completed("", "", 1)), "")
        self.assertEqual(sp.first_search_url("q", lambda *a, **k: completed("javascript:x\n")), "")

    def test_cobalt(self):
        self.assertEqual(sp.try_cobalt("u", ""), {"skipped": True})
        self.assertEqual(sp.try_cobalt("", "http://127.0.0.1:9000/"), {"ok": False, "error": "no_url"})
        session = mock.Mock()
        session.post.return_value = mock.Mock(status_code=400, json=lambda: {"status": "error", "error": {"code": "error.api.content.video.unavailable"}})
        self.assertEqual(sp.try_cobalt("u", "http://127.0.0.1:9000/", session)["error"], "error.api.content.video.unavailable")
        reply = mock.MagicMock()
        reply.__enter__.return_value = reply
        reply.status_code = 200
        reply.iter_content.return_value = [b"a" * 150_000]
        session = mock.Mock()
        session.post.return_value = mock.Mock(status_code=200, json=lambda: {"status": "tunnel", "url": "http://127.0.0.1:9000/t"})
        session.get.return_value = reply
        self.assertEqual(sp.try_cobalt("u", "http://127.0.0.1:9000/", session), {"ok": True, "bytes": 150_000})

    def test_sample_metadata_and_shazam_stops_at_first_match(self):
        calls = []
        def runner(command, **kwargs):
            calls.append(command)
            if "-J" in command:
                return completed(json.dumps({"track": "Song A", "artist": "Artist A"}))
            if command[0] == "ffmpeg":
                Path(command[-1]).write_bytes(b"w" * 6000)
                return completed()
            if "-c" in command:
                return completed(json.dumps({"title": "Song A", "artist": "Artist A"}) + "\n")
            Path(command[command.index("-o") + 1]).write_bytes(b"m" * 9000)
            return completed()
        out = sp.probe_sample("https://www.tiktok.com/@u/video/1", runner)
        self.assertEqual(out["metadata"]["track"], "Song A")
        self.assertEqual(out["shazam"], [{"start": 0, "found": True, "title": "Song A", "artist": "Artist A"}])
        self.assertEqual(len([c for c in calls if "-c" in c]), 1)

    def test_sample_shazam_missing_library_is_reported(self):
        def runner(command, **kwargs):
            if "-J" in command:
                return completed("{}")
            if command[0] == "ffmpeg":
                Path(command[-1]).write_bytes(b"w" * 6000)
                return completed()
            if "-c" in command:
                return completed("", "ModuleNotFoundError", 1)
            Path(command[command.index("-o") + 1]).write_bytes(b"m" * 9000)
            return completed()
        out = sp.probe_sample("https://www.tiktok.com/@u/video/1", runner)
        self.assertEqual(out["shazam"], [{"start": 0, "error": "shazam_unavailable_or_crashed"}])

    def test_run_prints_rows_without_links_or_secrets(self):
        buffer = io.StringIO()
        env = {"PROBE_QUERIES": "Artist Song", "PROBE_SAMPLE_URL": "https://www.tiktok.com/@secretuser/video/1", "PROBE_COBALT_URL": ""}
        with contextlib.redirect_stdout(buffer):
            code = sp.run(env, lambda *a, **k: completed("", "ERROR: boom", 1))
        text = buffer.getvalue()
        self.assertEqual(code, 0)
        self.assertEqual(text.count("song_probe {"), len(sp.SOURCES))
        self.assertNotIn("secretuser", text)
        self.assertIn("song_probe_sample", text)

    def test_run_needs_input_and_validates_sample(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(sp.run({}), 1)
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            sp.run({"PROBE_SAMPLE_URL": "https://evil.example/x"}, lambda *a, **k: completed())
        self.assertIn('"valid": false', buffer.getvalue())


if __name__ == "__main__":
    unittest.main()
