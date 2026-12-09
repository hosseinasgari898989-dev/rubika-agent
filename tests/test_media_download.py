import unittest
from unittest import mock

from agent.source import media_download as md

ENV = {"AGENT_API_BASE_URL": "https://w.example", "AGENT_API_TOKEN": "t" * 40, "RUBIKA_TOKEN": "r" * 32}
ITEM = {"id": 7, "url": "https://www.instagram.com/reel/ABCDE12345/", "chat_id": "g0X", "reply_mid": "m1", "key": "ig:ABCDE12345"}


class Recorder:
    def __init__(self, sending_ok=True):
        self.marks = []
        self.sending_ok = sending_ok

    def api(self, env, path, payload):
        if path == "/api/dl/mark":
            self.marks.append(payload)
            return {"ok": True, "updated": self.sending_ok if payload["status"] == "sending" else True}
        raise AssertionError(path)


class HelpersTest(unittest.TestCase):
    def test_valid_url(self):
        self.assertTrue(md.valid_url("https://www.instagram.com/reel/ABCDE12345/"))
        self.assertTrue(md.valid_url("https://vm.tiktok.com/ZMabcdef/"))
        self.assertFalse(md.valid_url("http://www.instagram.com/reel/ABCDE12345/"))
        self.assertFalse(md.valid_url("https://evil.example/instagram.com/reel/ABCDE12345/"))
        self.assertFalse(md.valid_url("https://instagram.com.evil.example/reel/ABCDE12345/"))
        self.assertFalse(md.valid_url("file:///etc/passwd"))

    def test_classify(self):
        self.assertEqual(md.classify("ERROR: Video does not pass filter (duration<=?600)"), "too_long")
        self.assertEqual(md.classify("File is larger than max-filesize"), "too_large")
        self.assertEqual(md.classify("ERROR: login required"), "login_required")
        self.assertEqual(md.classify("ERROR: Video unavailable"), "unavailable")
        self.assertEqual(md.classify("boom"), "download_failed")
        self.assertEqual(md.classify("ERROR: [Instagram] X: No video formats found!; please report this issue"), "photo_post")
        self.assertEqual(md.classify("ERROR: Unsupported URL: https://www.tiktok.com/@u/photo/7615995596096163090"), "photo_post")
        self.assertEqual(md.classify("ERROR: Unsupported URL: https://example.com/x"), "download_failed")

    def test_resolved_key_and_limits(self):
        self.assertEqual(md.resolved_key("https://www.instagram.com/reel/A/", "ABCDE12345"), "ig:ABCDE12345")
        self.assertEqual(md.resolved_key("https://vm.tiktok.com/x/", "7212345678901234567"), "tt:7212345678901234567")
        self.assertIsNone(md.resolved_key("https://vm.tiktok.com/x/", None))
        self.assertEqual(md.max_bytes({}), 45 * 1024 * 1024)
        self.assertEqual(md.max_bytes({"RUBIKA_DL_MAX_MB": "500"}), 100 * 1024 * 1024)
        self.assertEqual(md.max_bytes({"RUBIKA_DL_MAX_MB": "1"}), 5 * 1024 * 1024)


class ProcessTest(unittest.TestCase):
    def setUp(self):
        self.rec = Recorder()
        self.patches = [
            mock.patch.object(md, "_api", self.rec.api),
            mock.patch.object(md, "_upload", return_value="newfid"),
        ]
        for p in self.patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in self.patches])

    def _download_ok(self, workdir, name="video.mp4"):
        path = workdir + "/" + name
        open(path, "wb").write(b"video")
        return path

    def test_success(self):
        def fake_download(url, workdir, env, quality=480):
            return self._download_ok(workdir), "ABCDE12345", ""
        rubika = mock.Mock(side_effect=[{"upload_url": "https://up"}, {"message_id": "x"}])
        with mock.patch.object(md, "download", fake_download), mock.patch.object(md, "_rubika", rubika):
            self.assertEqual(md.process(ENV, ITEM), "sent")
        self.assertEqual([m["status"] for m in self.rec.marks], ["sending", "done"])
        self.assertEqual(self.rec.marks[1], {"id": 7, "status": "done", "file_id": "newfid", "resolved_key": "ig:ABCDE12345"})
        self.assertEqual(rubika.call_args_list[0].args[1:], ("requestSendFile", {"type": "Video"}))
        self.assertEqual(rubika.call_args_list[1].args[1:], ("sendFile", {"chat_id": "g0X", "file_id": "newfid", "reply_to_message_id": "m1"}))

    def test_invalid_url_never_downloads(self):
        bad = dict(ITEM, url="https://evil.example/x")
        with mock.patch.object(md, "download") as dl:
            self.assertEqual(md.process(ENV, bad), "invalid_url")
            dl.assert_not_called()
        self.assertEqual(self.rec.marks, [{"id": 7, "status": "failed", "error": "invalid_url"}])

    def test_download_failure_marks_failed_with_code(self):
        with mock.patch.object(md, "download", return_value=(None, None, "login_required")):
            self.assertEqual(md.process(ENV, ITEM), "login_required")
        self.assertEqual(self.rec.marks, [{"id": 7, "status": "failed", "error": "login_required"}])

    def test_upload_failure_is_retryable_failure(self):
        def fake_download(url, workdir, env, quality=480):
            return self._download_ok(workdir), None, ""
        with mock.patch.object(md, "download", fake_download), mock.patch.object(md, "_rubika", side_effect=RuntimeError("x")):
            self.assertTrue(md.process(ENV, ITEM).startswith("upload_failed"))
        self.assertEqual(self.rec.marks, [{"id": 7, "status": "failed", "error": "upload_failed"}])

    def test_expired_job_is_not_posted(self):
        self.rec.sending_ok = False
        def fake_download(url, workdir, env, quality=480):
            return self._download_ok(workdir), None, ""
        rubika = mock.Mock(return_value={"upload_url": "https://up"})
        with mock.patch.object(md, "download", fake_download), mock.patch.object(md, "_rubika", rubika):
            self.assertEqual(md.process(ENV, ITEM), "job_no_longer_running")
        self.assertEqual(rubika.call_count, 1)  # only requestSendFile, never sendFile

    def test_send_failure_is_uncertain_not_retried(self):
        def fake_download(url, workdir, env, quality=480):
            return self._download_ok(workdir), None, ""
        rubika = mock.Mock(side_effect=[{"upload_url": "https://up"}, RuntimeError("timeout")])
        with mock.patch.object(md, "download", fake_download), mock.patch.object(md, "_rubika", rubika):
            self.assertTrue(md.process(ENV, ITEM).startswith("send_uncertain"))
        self.assertEqual([m["status"] for m in self.rec.marks], ["sending", "uncertain"])


class PhotoProcessTest(unittest.TestCase):
    def setUp(self):
        self.rec = Recorder()
        self.patches = [
            mock.patch.object(md, "_api", self.rec.api),
            mock.patch.object(md, "_upload", return_value="newfid"),
        ]
        for p in self.patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in self.patches])

    def _photos(self, workdir, count=2):
        paths = []
        for index in range(count):
            path = "%s/photo%d.jpg" % (workdir, index + 1)
            open(path, "wb").write(b"img")
            paths.append(path)
        return paths

    def _run(self, rubika, fetch_error=""):
        def fake_fetch(url, workdir, env):
            return ([] if fetch_error else self._photos(workdir)), fetch_error
        with mock.patch.object(md, "download", return_value=(None, None, "photo_post")), \
                mock.patch.object(md.media_photos, "fetch_photos", fake_fetch), \
                mock.patch.object(md, "_rubika", rubika), mock.patch.object(md.time, "sleep"):
            return md.process(ENV, ITEM)

    def test_photos_are_sent_one_by_one_and_never_cached(self):
        rubika = mock.Mock(side_effect=[{"upload_url": "https://up"}, {"upload_url": "https://up"}, {"message_id": "a"}, {"message_id": "b"}])
        self.assertEqual(self._run(rubika), "sent_photos:2")
        self.assertEqual([m["status"] for m in self.rec.marks], ["sending", "done"])
        self.assertEqual(self.rec.marks[1], {"id": 7, "status": "done", "file_id": "newfid", "no_cache": True})
        methods = [c.args[1:] for c in rubika.call_args_list]
        self.assertEqual(methods[0], ("requestSendFile", {"type": "Image"}))
        self.assertEqual(methods[2], ("sendFile", {"chat_id": "g0X", "file_id": "newfid", "reply_to_message_id": "m1"}))
        self.assertEqual(len([m for m in methods if m[0] == "sendFile"]), 2)

    def test_photo_fetch_error_marks_failed(self):
        self.assertEqual(self._run(mock.Mock(), fetch_error="unavailable"), "unavailable")
        self.assertEqual(self.rec.marks, [{"id": 7, "status": "failed", "error": "unavailable"}])

    def test_photo_upload_failure_is_retryable(self):
        self.assertTrue(self._run(mock.Mock(side_effect=RuntimeError("x"))).startswith("upload_failed"))
        self.assertEqual(self.rec.marks, [{"id": 7, "status": "failed", "error": "upload_failed"}])

    def test_photo_send_failure_is_uncertain(self):
        rubika = mock.Mock(side_effect=[{"upload_url": "https://up"}, {"upload_url": "https://up"}, {"message_id": "a"}, RuntimeError("t")])
        self.assertTrue(self._run(rubika).startswith("send_uncertain"))
        self.assertEqual([m["status"] for m in self.rec.marks], ["sending", "uncertain"])

    def test_expired_photo_job_posts_nothing(self):
        self.rec.sending_ok = False
        rubika = mock.Mock(return_value={"upload_url": "https://up"})
        self.assertEqual(self._run(rubika), "job_no_longer_running")
        self.assertNotIn("sendFile", [c.args[1] for c in rubika.call_args_list])


class RunTest(unittest.TestCase):
    def test_missing_env(self):
        self.assertEqual(md.run({}), 1)

    def test_paused_does_not_claim(self):
        with mock.patch.object(md, "publishing_allowed", return_value=False), mock.patch.object(md, "_api") as api:
            self.assertEqual(md.run(dict(ENV)), 0)
            api.assert_not_called()

    def test_drains_at_most_three_jobs(self):
        calls = {"n": 0}
        def api(env, path, payload):
            calls["n"] += 1
            return {"ok": True, "item": dict(ITEM, id=calls["n"])}
        with mock.patch.object(md, "publishing_allowed", return_value=True), mock.patch.object(md, "_api", api), \
                mock.patch.object(md, "process", return_value="sent") as proc:
            self.assertEqual(md.run(dict(ENV)), 0)
            self.assertEqual(proc.call_count, 3)

    def test_one_broken_job_does_not_stop_the_rest(self):
        items = [dict(ITEM, id=1), dict(ITEM, id=2), None]
        def api(env, path, payload):
            return {"ok": True, "item": items.pop(0)}
        with mock.patch.object(md, "publishing_allowed", return_value=True), mock.patch.object(md, "_api", api), \
                mock.patch.object(md, "process", side_effect=[RuntimeError("x"), "sent"]) as proc:
            self.assertEqual(md.run(dict(ENV)), 0)
            self.assertEqual(proc.call_count, 2)


class DownloadTest(unittest.TestCase):
    def _run(self, workdir, files, stderr="", url="https://www.instagram.com/reel/ABCDE12345/", env=None):
        def fake_run(command, **kwargs):
            for name, data in files.items():
                open(workdir + "/" + name, "wb").write(data)
            fake_run.command = command
            return mock.Mock(stderr=stderr, returncode=0)
        with mock.patch.object(md.subprocess, "run", fake_run):
            return md.download(url, workdir, env or {}), fake_run.command

    def test_ok_reads_id_and_uses_safe_argv(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            (path, vid, err), cmd = self._run(d, {"video.mp4": b"v", "id.txt": b"ABCDE12345\n"})
        self.assertEqual((vid, err), ("ABCDE12345", ""))
        self.assertTrue(path.endswith("video.mp4"))
        self.assertEqual(cmd[-2:], ["--", "https://www.instagram.com/reel/ABCDE12345/"])
        self.assertNotIn("--cookies", cmd)

    def test_no_file_uses_stderr_class(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            (path, vid, err), _ = self._run(d, {}, stderr="ERROR: login required")
        self.assertEqual((path, err), (None, "login_required"))

    def test_failure_prints_a_short_stderr_tail_for_the_actions_log(self):
        import contextlib
        import io
        import tempfile
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(out):
            (_path, _vid, err), _ = self._run(d, {}, stderr="ERROR: Unable to extract\nsecond line")
        self.assertEqual(err, "download_failed")
        self.assertIn("yt_dlp_failed exit=0 tail=ERROR: Unable to extract | second line", out.getvalue())

    def test_oversize_rejected(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            (path, vid, err), _ = self._run(d, {"video.mp4": b"x" * (6 * 1024 * 1024)}, env={"RUBIKA_DL_MAX_MB": "5"})
        self.assertEqual(err, "too_large")

    def test_cookies_only_for_instagram(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            _, cmd = self._run(d, {"video.mp4": b"v"}, env={"DL_INSTAGRAM_COOKIES": "c"})
            self.assertIn("--cookies", cmd)
        with tempfile.TemporaryDirectory() as d:
            _, cmd = self._run(d, {"video.mp4": b"v"}, env={"DL_INSTAGRAM_COOKIES": "c"}, url="https://www.tiktok.com/@u/video/7212345678901234567")
            self.assertNotIn("--cookies", cmd)


if __name__ == "__main__":
    unittest.main()
