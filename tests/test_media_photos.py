from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from unittest import mock

import requests

from agent.source import media_photos as mp

API = "http://127.0.0.1:9000/"


class FakeReply:
    def __init__(self, status=200, kind="image/jpeg", chunks=(b"abc",)):
        self.status_code, self.headers, self._chunks = status, {"Content-Type": kind}, chunks

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def iter_content(self, n):
        return iter(self._chunks)


class FakeSession:
    def __init__(self, post_payload=None, replies=()):
        self.post_payload, self.replies, self.posted = post_payload, list(replies), []

    def post(self, url, **kw):
        self.posted.append((url, kw))
        return mock.Mock(json=lambda: self.post_payload)

    def get(self, url, **kw):
        return self.replies.pop(0)


class HelperTests(unittest.TestCase):
    def test_safe_media_url(self):
        self.assertTrue(mp.safe_media_url("http://127.0.0.1:9000/tunnel?id=1", API))
        self.assertTrue(mp.safe_media_url("https://cdn.example.com/a.jpg", API))
        self.assertFalse(mp.safe_media_url("http://cdn.example.com/a.jpg", API))
        self.assertFalse(mp.safe_media_url("https://127.0.0.1/a.jpg", API))
        self.assertFalse(mp.safe_media_url("https://10.0.0.5/a.jpg", API))
        self.assertFalse(mp.safe_media_url("https://user:pw@cdn.example.com/a.jpg", API))
        self.assertFalse(mp.safe_media_url("file:///etc/passwd", API))

    def test_clean_env_never_carries_secrets(self):
        env = {"PATH": "/bin", "HOME": "/h", "RUBIKA_TOKEN": "s", "AGENT_API_TOKEN": "s", "DL_INSTAGRAM_COOKIES": "s"}
        out = mp.clean_env(env, {"API_PORT": "9000"})
        self.assertEqual(out, {"PATH": "/bin", "HOME": "/h", "API_PORT": "9000"})

    def test_photo_urls(self):
        picker = {"status": "picker", "picker": [{"type": "photo", "url": "u%d" % i} for i in range(15)] + [{"type": "video", "url": "v"}]}
        self.assertEqual(len(mp.photo_urls(picker)), mp.MAX_PHOTOS)
        self.assertEqual(mp.photo_urls({"status": "tunnel", "url": "u", "filename": "a.JPG"}), ["u"])
        self.assertEqual(mp.photo_urls({"status": "tunnel", "url": "u", "filename": "a.mp4"}), [])
        self.assertEqual(mp.photo_urls({"status": "error"}), [])

    def test_error_code(self):
        self.assertEqual(mp.error_code({"error": {"code": "error.api.fetch.empty"}}), "unavailable")
        self.assertEqual(mp.error_code({"error": {"code": "error.api.content.post.private"}}), "login_required")
        self.assertEqual(mp.error_code({"error": {"code": "error.api.weird"}}), "download_failed")


class StartCobaltTests(unittest.TestCase):
    def test_already_running_starts_nothing(self):
        runner, popen = mock.Mock(), mock.Mock()
        with mock.patch.object(mp, "cobalt_ready", return_value=True):
            self.assertTrue(mp.start_cobalt({}, runner=runner, popen=popen))
        runner.assert_not_called()
        popen.assert_not_called()

    def test_missing_pnpm_or_source_returns_false(self):
        with mock.patch.object(mp, "cobalt_ready", return_value=False), mock.patch.object(mp.shutil, "which", return_value=None):
            self.assertFalse(mp.start_cobalt({}))
        with mock.patch.object(mp, "cobalt_ready", return_value=False), mock.patch.object(mp.shutil, "which", return_value="/bin/pnpm"):
            self.assertFalse(mp.start_cobalt({"COBALT_SRC_DIR": "/definitely/missing"}))

    def test_install_failure_returns_false_and_does_not_start(self):
        runner = mock.Mock(side_effect=subprocess.CalledProcessError(1, "pnpm"))
        popen = mock.Mock()
        with tempfile.TemporaryDirectory() as d, mock.patch.object(mp, "cobalt_ready", return_value=False), \
                mock.patch.object(mp.shutil, "which", return_value="/bin/pnpm"):
            self.assertFalse(mp.start_cobalt({"COBALT_SRC_DIR": d}, runner=runner, popen=popen, sleep=lambda s: None))
        popen.assert_not_called()

    def test_start_uses_clean_env_and_waits_until_ready(self):
        runner, popen = mock.Mock(), mock.Mock()
        ready = iter([False, False, False, True])
        env = {"COBALT_SRC_DIR": "", "PATH": "/bin", "RUBIKA_TOKEN": "secret", "AGENT_API_TOKEN": "secret"}
        with tempfile.TemporaryDirectory() as d, mock.patch.object(mp, "cobalt_ready", side_effect=lambda *a, **k: next(ready)), \
                mock.patch.object(mp.shutil, "which", return_value="/bin/pnpm"):
            env["COBALT_SRC_DIR"] = d
            self.assertTrue(mp.start_cobalt(env, runner=runner, popen=popen, sleep=lambda s: None))
        for call in (runner.call_args, popen.call_args):
            self.assertNotIn("RUBIKA_TOKEN", call.kwargs["env"])
            self.assertNotIn("AGENT_API_TOKEN", call.kwargs["env"])
        self.assertEqual(popen.call_args.kwargs["env"]["API_PORT"], "9000")

    def test_never_ready_returns_false(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(mp, "cobalt_ready", return_value=False), \
                mock.patch.object(mp.shutil, "which", return_value="/bin/pnpm"):
            self.assertFalse(mp.start_cobalt({"COBALT_SRC_DIR": d}, runner=mock.Mock(), popen=mock.Mock(), sleep=lambda s: None))

    def test_cobalt_ready_handles_network_errors(self):
        session = mock.Mock()
        session.get.side_effect = requests.ConnectionError("x")
        self.assertFalse(mp.cobalt_ready(API, session))


class FetchPhotosTests(unittest.TestCase):
    def fetch(self, payload, replies=(), started=True):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(mp, "start_cobalt", return_value=started):
            session = FakeSession(payload, replies)
            paths, error = mp.fetch_photos("https://www.instagram.com/p/ABC/", d, {}, session)
            sizes = [os.path.getsize(p) for p in paths]
            names = [os.path.basename(p) for p in paths]
        return paths, error, sizes, names

    def test_picker_downloads_each_photo(self):
        payload = {"status": "picker", "picker": [{"type": "photo", "url": "http://127.0.0.1:9000/t/%d" % i} for i in range(3)]}
        _paths, error, sizes, names = self.fetch(payload, [FakeReply(), FakeReply(kind="image/png"), FakeReply()])
        self.assertEqual((error, sizes, names), ("", [3, 3, 3], ["photo1.jpg", "photo2.png", "photo3.jpg"]))

    def test_unsafe_non_image_and_oversize_items_are_skipped(self):
        payload = {"status": "picker", "picker": [
            {"type": "photo", "url": "http://evil.example/a.jpg"},
            {"type": "photo", "url": "http://127.0.0.1:9000/t/2"},
            {"type": "photo", "url": "http://127.0.0.1:9000/t/3"},
            {"type": "photo", "url": "http://127.0.0.1:9000/t/4"},
        ]}
        big = FakeReply(chunks=[b"x" * (mp.MAX_PHOTO_BYTES + 1)])
        _paths, error, sizes, _names = self.fetch(payload, [FakeReply(kind="text/html"), big, FakeReply()])
        self.assertEqual((error, sizes), ("", [3]))

    def test_cobalt_error_and_empty_results(self):
        self.assertEqual(self.fetch({"status": "error", "error": {"code": "error.api.fetch.empty"}})[:2], ([], "unavailable"))
        self.assertEqual(self.fetch({"status": "picker", "picker": []})[:2], ([], "unavailable"))
        self.assertEqual(self.fetch({"status": "picker", "picker": [{"type": "photo", "url": "http://127.0.0.1:9000/t/1"}]},
                                    [FakeReply(status=500)])[:2], ([], "download_failed"))

    def test_cobalt_unavailable(self):
        self.assertEqual(self.fetch({}, started=False)[:2], ([], "photo_unavailable"))


if __name__ == "__main__":
    unittest.main()
