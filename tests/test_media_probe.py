from __future__ import annotations

import contextlib
import io
import json
import subprocess
import unittest
from unittest import mock

from agent.source import media_probe as probe


def completed(stdout="", stderr="", code=0):
    return subprocess.CompletedProcess([], code, stdout, stderr)


VIDEO = {"extractor_key": "TikTok", "title": "t", "description": "hello", "duration": 12, "ext": "mp4", "width": 720, "height": 1280,
         "formats": [{"vcodec": "h264", "acodec": "aac"}], "thumbnail": "x"}
CAROUSEL = {"_type": "playlist", "extractor_key": "Instagram", "title": "c", "entries": [
    {"ext": "jpg", "formats": [], "thumbnail": "x"}, {"ext": "mp4", "formats": [{"vcodec": "h264", "acodec": "none"}]}]}


class ProbeTests(unittest.TestCase):
    def test_parse_urls_limits_and_trims(self):
        self.assertEqual(probe.parse_urls(" a \n\n b\n"), ["a", "b"])
        self.assertEqual(probe.parse_urls("a b,c  d"), ["a", "b", "c", "d"])
        self.assertEqual(len(probe.parse_urls("\n".join(["x"] * 20))), probe.MAX_URLS)

    def test_ytdlp_single_video_summary_has_no_url_or_caption_text(self):
        out = probe.probe_ytdlp("https://www.tiktok.com/@a/video/1", lambda *a, **k: completed(json.dumps(VIDEO)))
        self.assertTrue(out["ok"])
        self.assertEqual((out["items"], out["caption_chars"]), (1, 5))
        self.assertTrue(out["details"][0]["has_video"])
        self.assertNotIn("hello", json.dumps(out))

    def test_ytdlp_carousel_counts_image_and_video_items(self):
        out = probe.probe_ytdlp("https://www.instagram.com/p/ABC/", lambda *a, **k: completed(json.dumps(CAROUSEL)))
        self.assertEqual(out["items"], 2)
        self.assertFalse(out["details"][0]["has_video"])
        self.assertTrue(out["details"][1]["has_video"])

    def test_ytdlp_failure_reports_class_and_tail(self):
        out = probe.probe_ytdlp("https://www.instagram.com/p/ABC/", lambda *a, **k: completed("", "ERROR: login required", 1))
        self.assertEqual((out["ok"], out["class"]), (False, "login_required"))

    def test_ytdlp_timeout_and_bad_json(self):
        def boom(*a, **k):
            raise subprocess.TimeoutExpired("x", 1)
        self.assertEqual(probe.probe_ytdlp("u", boom)["error"], "timeout")
        self.assertEqual(probe.probe_ytdlp("u", lambda *a, **k: completed("not json"))["error"], "invalid_json")

    def test_cobalt_summaries(self):
        self.assertEqual(probe.summarize_cobalt({"status": "tunnel", "filename": "a.mp4", "url": "https://secret"}),
                         {"status": "tunnel", "filename_ext": ".mp4"})
        picker = probe.summarize_cobalt({"status": "picker", "picker": [{"type": "photo"}, {"type": "photo"}, {"type": "video"}], "audio": "u"})
        self.assertEqual((picker["picker_items"], picker["picker_types"], picker["has_audio"]), (3, ["photo", "video"], True))
        self.assertEqual(probe.summarize_cobalt({"status": "error", "error": {"code": "error.api.content.post.private"}})["error"],
                         "error.api.content.post.private")

    def test_cobalt_skipped_without_url_and_handles_http_error(self):
        self.assertEqual(probe.probe_cobalt("u", ""), {"skipped": True})
        session = mock.Mock()
        session.post.return_value = mock.Mock(status_code=429)
        self.assertEqual(probe.probe_cobalt("u", "http://127.0.0.1:9000/", session), {"ok": False, "http": 429})

    def test_cobalt_error_body_with_http_400_keeps_the_error_code(self):
        session = mock.Mock()
        session.post.return_value = mock.Mock(status_code=400, json=lambda: {"status": "error", "error": {"code": "error.api.content.post.unavailable"}})
        out = probe.probe_cobalt("u", "http://127.0.0.1:9000/", session)
        self.assertEqual((out["ok"], out["http"], out["status"], out["error"]), (True, 400, "error", "error.api.content.post.unavailable"))

    def test_run_prints_one_line_per_link_without_urls(self):
        out = io.StringIO()
        env = {"PROBE_URLS": "https://www.tiktok.com/@a/video/1\nhttps://evil.example/x"}
        with contextlib.redirect_stdout(out):
            code = probe.run(env, lambda *a, **k: completed(json.dumps(VIDEO)))
        lines = out.getvalue().strip().splitlines()
        self.assertEqual((code, len(lines)), (0, 2))
        self.assertIn('"valid": false', lines[1])
        self.assertNotIn("evil.example", out.getvalue())
        self.assertNotIn("tiktok.com/@a", out.getvalue())

    def test_run_without_urls_fails(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(probe.run({}), 1)


if __name__ == "__main__":
    unittest.main()
