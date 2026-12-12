import unittest
import urllib.error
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
        self.assertEqual(md.max_bytes({}), 40 * 1024 * 1024)
        self.assertEqual(md.max_bytes({"RUBIKA_DL_MAX_MB": "500"}), 100 * 1024 * 1024)
        self.assertEqual(md.max_bytes({"RUBIKA_DL_MAX_MB": "1"}), 5 * 1024 * 1024)
        self.assertEqual(md.link_bytes({}), 3000 * 1024 * 1024)
        self.assertEqual(md.link_bytes({"RUBIKA_DL_LINK_MAX_MB": "125"}), 125 * 1024 * 1024)
        self.assertEqual(md.link_bytes({"RUBIKA_DL_LINK_MAX_MB": "20"}), 40 * 1024 * 1024)
        self.assertEqual(md.link_bytes({"RUBIKA_DL_LINK_MAX_MB": "9000"}), 3000 * 1024 * 1024)
        self.assertEqual(md.link_bytes({"RUBIKA_DL_MAX_MB": "40", "RUBIKA_DL_LINK_MAX_MB": "10"}), 40 * 1024 * 1024)
        self.assertEqual(md.max_duration({}), 600)
        self.assertEqual(md.max_duration({"RUBIKA_DL_MAX_MIN": "30"}), 1800)
        self.assertEqual(md.max_duration({"RUBIKA_DL_MAX_MIN": "999"}), 10800)
        self.assertEqual(md.max_duration({"RUBIKA_DL_MAX_MIN": "0"}), 60)
        self.assertEqual(md.max_duration({"RUBIKA_DL_MAX_MIN": "x"}), 600)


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
            self.assertEqual(rubika.call_args_list[0].args[1:], ("requestSendFile", {"type": "Video"}))
            self.assertEqual(rubika.call_args_list[1].args[1:], ("sendFile", {"chat_id": "g0X", "file_id": "newfid", "reply_to_message_id": "m1"}))
        self.assertEqual([m["status"] for m in self.rec.marks], ["sending", "done"])
        self.assertEqual(self.rec.marks[1], {"id": 7, "status": "done", "file_id": "newfid", "resolved_key": "ig:ABCDE12345"})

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

    def test_too_large_download_is_failed_without_quality_retry(self):
        item = dict(ITEM, key="yt:abcdefghijk:720", url="https://www.youtube.com/watch?v=abcdefghijk")
        item["id"] = id(item)
        qualities = []
        def too_large(url, workdir, env, quality=480):
            qualities.append(quality)
            return None, None, "too_large"
        with (
            mock.patch.object(md, "download", side_effect=too_large),
            mock.patch.object(md, "send_link") as send_link,
            mock.patch.object(md, "compress_video") as compress,
        ):
            self.assertEqual(md.process(ENV, item), "too_large")
            self.assertEqual(qualities, [720])
            send_link.assert_not_called()
            compress.assert_not_called()
        self.assertEqual(self.rec.marks, [{"id": item["id"], "status": "failed", "error": "too_large"}])

    def test_upload_failure_falls_back_to_mega_link(self):
        def fake_download(url, workdir, env, quality=480):
            return self._download_ok(workdir), None, ""
        with mock.patch.object(md, "download", fake_download), \
                mock.patch.object(md, "upload_video", side_effect=RuntimeError("x")), \
                mock.patch.object(md, "compress_video", return_value=None), \
                mock.patch.object(md.dl_mega_link, "ensure_megacmd", return_value=True), \
                mock.patch.object(md.dl_mega_link, "login", return_value=True), \
                mock.patch.object(md.dl_mega_link, "ensure_folders", return_value=True), \
                mock.patch.object(md.dl_mega_link, "make_link", return_value=("https://mega.nz/file/AbCd1234#" + "a" * 32, "/Rubika-Agent/tmp-links/dl7-12345678.mp4")), \
                mock.patch.object(md.dl_mega_link, "logout") as logout:
            self.assertEqual(md.process(ENV, ITEM), "sent_link")
            logout.assert_called_once()
        self.assertEqual([m["status"] for m in self.rec.marks], ["sending", "link"])
        self.assertEqual(self.rec.marks[-1]["remote_path"], "/Rubika-Agent/tmp-links/dl7-12345678.mp4")

    def test_expired_job_is_not_posted(self):
        self.rec.sending_ok = False
        def fake_download(url, workdir, env, quality=480):
            return self._download_ok(workdir), None, ""
        rubika = mock.Mock(return_value={"upload_url": "https://up"})
        with mock.patch.object(md, "download", fake_download), mock.patch.object(md, "_rubika", rubika):
            self.assertEqual(md.process(ENV, ITEM), "job_no_longer_running")
            self.assertEqual(rubika.call_count, 1)  # only requestSendFile, never sendFile

    def test_send_failure_falls_back_to_mega_link(self):
        def fake_download(url, workdir, env, quality=480):
            return self._download_ok(workdir), None, ""
        with mock.patch.object(md, "download", fake_download), \
                mock.patch.object(md, "upload_video", return_value="newfid"), \
                mock.patch.object(md, "_rubika", side_effect=RuntimeError("timeout")), \
                mock.patch.object(md, "compress_video", return_value=None), \
                mock.patch.object(md.dl_mega_link, "ensure_megacmd", return_value=True), \
                mock.patch.object(md.dl_mega_link, "login", return_value=True), \
                mock.patch.object(md.dl_mega_link, "ensure_folders", return_value=True), \
                mock.patch.object(md.dl_mega_link, "make_link", return_value=("https://mega.nz/file/AbCd1234#" + "a" * 32, "/Rubika-Agent/tmp-links/dl7-12345678.mp4")), \
                mock.patch.object(md.dl_mega_link, "logout") as logout:
            self.assertEqual(md.process(ENV, ITEM), "sent_link")
            logout.assert_called_once()
        self.assertEqual([m["status"] for m in self.rec.marks], ["sending", "link"])
        self.assertEqual(self.rec.marks[-1]["remote_path"], "/Rubika-Agent/tmp-links/dl7-12345678.mp4")

    def test_send_timeout_or_network_error_is_uncertain_and_never_resent(self):
        def fake_download(url, workdir, env, quality=480):
            return self._download_ok(workdir), "ABCDE12345", ""
        errors = [TimeoutError("timed out"), OSError("connection reset"), urllib.error.URLError("unreachable"), ValueError("bad json")]
        for error in errors:
            with self.subTest(error=type(error).__name__):
                self.rec.marks.clear()
                with mock.patch.object(md, "download", fake_download), \
                        mock.patch.object(md, "upload_video", return_value="fid") as upload, \
                        mock.patch.object(md, "_rubika", side_effect=error) as rubika, \
                        mock.patch.object(md, "compress_video") as compress, \
                        mock.patch.object(md, "send_link") as send_link:
                    self.assertEqual(md.process(ENV, ITEM), "send_uncertain")
                    upload.assert_called_once()
                    rubika.assert_called_once()
                    compress.assert_not_called()
                    send_link.assert_not_called()
                self.assertEqual([m["status"] for m in self.rec.marks], ["sending", "uncertain"])

    def test_timeout_after_an_explicit_rejection_stops_the_ladder(self):
        def fake_download(url, workdir, env, quality=480):
            return self._download_ok(workdir), "ABCDE12345", ""
        with mock.patch.object(md, "download", fake_download), \
                mock.patch.object(md, "upload_video", side_effect=["fid1", "fid2"]) as upload, \
                mock.patch.object(md, "_rubika", side_effect=[RuntimeError("rubika_sendFile_INVALID_INPUT"), TimeoutError("timed out")]) as rubika, \
                mock.patch.object(md, "compress_video") as compress, \
                mock.patch.object(md, "send_link") as send_link:
            self.assertEqual(md.process(ENV, ITEM), "send_uncertain")
            self.assertEqual(upload.call_count, 2)
            self.assertEqual(rubika.call_count, 2)
            compress.assert_not_called()
            send_link.assert_not_called()
        self.assertEqual([m["status"] for m in self.rec.marks], ["sending", "uncertain"])

    def test_mega_failure_marks_link_failed(self):
        def fake_download(url, workdir, env, quality=480):
            path = self._download_ok(workdir)
            with open(path, "r+b") as handle:
                handle.truncate(41 * 1024 * 1024)
            return path, None, ""
        with mock.patch.object(md, "download", fake_download), \
                mock.patch.object(md.dl_mega_link, "ensure_megacmd", return_value=False), \
                mock.patch.object(md.dl_mega_link, "logout") as logout:
            self.assertTrue(md.process(ENV, ITEM).startswith("link_failed:"))
            logout.assert_called_once()
        self.assertEqual([m["status"] for m in self.rec.marks], ["sending", "link_failed"])
        self.assertEqual(self.rec.marks[-1]["reason"], "link_unavailable")

    def test_send_link_default_failure_reason_is_link_unavailable(self):
        marks = []
        def mark(payload):
            marks.append(payload)
            return {"ok": True, "updated": True}
        with (
            mock.patch.object(md.dl_mega_link, "ensure_megacmd", return_value=False),
            mock.patch.object(md.dl_mega_link, "logout"),
        ):
            result = md.send_link(ENV, ITEM, "unused-video.mp4", mark)
        self.assertTrue(result.startswith("link_failed:"))
        self.assertEqual(marks[-1], {"status": "link_failed", "reason": "link_unavailable"})


    def test_send_link_stops_when_the_temp_folder_cannot_be_prepared(self):
        marks = []

        def mark(payload):
            marks.append(payload)
            return {"ok": True, "updated": True}

        with (
            mock.patch.object(md.dl_mega_link, "ensure_megacmd", return_value=True),
            mock.patch.object(md.dl_mega_link, "login", return_value=True),
            mock.patch.object(md.dl_mega_link, "ensure_folders", return_value=False),
            mock.patch.object(md.dl_mega_link, "make_link") as make_link,
            mock.patch.object(md.dl_mega_link, "logout") as logout,
        ):
            result = md.send_link(ENV, ITEM, "unused-video.mp4", mark)
        self.assertTrue(result.startswith("link_failed:"))
        make_link.assert_not_called()
        logout.assert_called_once()
        self.assertEqual([m["status"] for m in marks], ["sending", "link_failed"])

    def test_send_link_prepares_the_folder_after_login_and_before_upload(self):
        order = []

        def step(name):
            def run(*args, **kwargs):
                order.append(name)
                return True
            return run

        def make_link(*args, **kwargs):
            order.append("make_link")
            return "https://mega.nz/file/AbCd1234#" + "a" * 32, "/Rubika-Agent/tmp-links/dl7-12345678.mp4"

        with (
            mock.patch.object(md.dl_mega_link, "ensure_megacmd", side_effect=step("ensure_megacmd")),
            mock.patch.object(md.dl_mega_link, "login", side_effect=step("login")),
            mock.patch.object(md.dl_mega_link, "ensure_folders", side_effect=step("ensure_folders")),
            mock.patch.object(md.dl_mega_link, "make_link", side_effect=make_link),
            mock.patch.object(md.dl_mega_link, "logout"),
        ):
            result = md.send_link(ENV, ITEM, "unused-video.mp4", lambda payload: {"ok": True, "updated": True})
        self.assertEqual(result, "sent_link")
        self.assertEqual(order, ["ensure_megacmd", "login", "ensure_folders", "make_link"])

    def test_video_attempt_ladder_then_link(self):
        def fake_download(url, workdir, env, quality=480):
            return self._download_ok(workdir), None, ""
        upload_paths = []
        def upload(path):
            upload_paths.append(path)
            return "fid%d" % len(upload_paths)
        send_link = mock.Mock(return_value="sent_link")
        with mock.patch.object(md, "download", fake_download), \
                mock.patch.object(md, "upload_video", side_effect=lambda token, path: upload(path)), \
                mock.patch.object(md, "compress_video", return_value="compressed.mp4") as compress, \
                mock.patch.object(md, "_rubika", side_effect=RuntimeError("send failed")) as rubika, \
                mock.patch.object(md, "send_link", send_link):
            self.assertEqual(md.process(ENV, ITEM), "sent_link")
            self.assertEqual(len(upload_paths), 4)
            self.assertEqual(upload_paths[0], upload_paths[1])
            self.assertEqual(upload_paths[2:], ["compressed.mp4", "compressed.mp4"])
            self.assertEqual(len([c for c in rubika.call_args_list if c.args[1] == "sendFile"]), 4)
            compress.assert_called_once()
            self.assertEqual(send_link.call_args.kwargs, {"sending": True, "reason": "send_failed"})
        self.assertEqual([m["status"] for m in self.rec.marks], ["sending"])

    def test_second_attempt_success_posts_again_and_marks_done(self):
        def fake_download(url, workdir, env, quality=480):
            return self._download_ok(workdir), "ABCDE12345", ""
        send_calls = {"count": 0}
        def rubika(token, method, payload):
            if method == "sendFile":
                send_calls["count"] += 1
                if send_calls["count"] == 1:
                    raise RuntimeError("first send failed")
            return {"upload_url": "https://up"}
        with mock.patch.object(md, "download", fake_download), \
                mock.patch.object(md, "upload_video", side_effect=["fid1", "fid2"]), \
                mock.patch.object(md, "_rubika", side_effect=rubika), \
                mock.patch.object(md, "compress_video") as compress, \
                mock.patch.object(md, "send_link") as send_link:
            self.assertEqual(md.process(ENV, ITEM), "sent")
            compress.assert_not_called()
            send_link.assert_not_called()
        self.assertEqual(send_calls["count"], 2)
        self.assertEqual([m["status"] for m in self.rec.marks], ["sending", "done"])
        self.assertEqual(self.rec.marks[-1]["resolved_key"], "ig:ABCDE12345")

    def test_compression_failure_skips_to_mega_link(self):
        def fake_download(url, workdir, env, quality=480):
            return self._download_ok(workdir), None, ""
        send_link = mock.Mock(return_value="sent_link")
        with mock.patch.object(md, "download", fake_download), \
                mock.patch.object(md, "upload_video", return_value="fid") as m_upload, \
                mock.patch.object(md, "_rubika", side_effect=RuntimeError("send failed")), \
                mock.patch.object(md, "compress_video", return_value=None) as compress, \
                mock.patch.object(md, "send_link", send_link):
            self.assertEqual(md.process(ENV, ITEM), "sent_link")
            self.assertEqual(m_upload.call_count, 2)
            compress.assert_called_once()
            self.assertEqual(send_link.call_args.kwargs, {"sending": True, "reason": "send_failed"})

    def test_expired_while_marking_sending_stops_without_more_calls(self):
        self.rec.sending_ok = False
        def fake_download(url, workdir, env, quality=480):
            return self._download_ok(workdir), None, ""
        with mock.patch.object(md, "download", fake_download), \
                mock.patch.object(md, "upload_video", return_value="fid") as upload, \
                mock.patch.object(md, "_rubika") as rubika, \
                mock.patch.object(md, "send_link") as send_link:
            self.assertEqual(md.process(ENV, ITEM), "job_no_longer_running")
            upload.assert_called_once()
            rubika.assert_not_called()
            send_link.assert_not_called()

    def test_videos_over_40_mb_go_directly_to_mega_for_all_platforms(self):
        cases = [
            ITEM,
            dict(ITEM, key="tt:7212345678901234567", url="https://www.tiktok.com/@a/video/7212345678901234567"),
            dict(ITEM, key="yt:abcdefghijk:480", url="https://www.youtube.com/watch?v=abcdefghijk"),
        ]
        for item in cases:
            with self.subTest(url=item["url"]):
                def fake_download(url, workdir, env, quality=480):
                    path = self._download_ok(workdir)
                    with open(path, "r+b") as handle:
                        handle.truncate(41 * 1024 * 1024)
                    return path, "ABCDE12345", ""
                with mock.patch.object(md, "download", fake_download), \
                        mock.patch.object(md, "send_link", return_value="sent_link") as send_link, \
                        mock.patch.object(md, "_rubika") as rubika:
                    self.assertEqual(md.process(ENV, item), "sent_link")
                    send_link.assert_called_once()
                    rubika.assert_not_called()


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
            result = md.process(ENV, ITEM)
            calls = list(rubika.call_args_list)
            return result, calls

    def test_photos_are_sent_one_by_one_and_never_cached(self):
        rubika = mock.Mock(side_effect=[{"upload_url": "https://up"}, {"upload_url": "https://up"}, {"message_id": "a"}, {"message_id": "b"}])
        result, calls = self._run(rubika)
        self.assertEqual(result, "sent_photos:2")
        self.assertEqual([m["status"] for m in self.rec.marks], ["sending", "done"])
        self.assertEqual(self.rec.marks[1], {"id": 7, "status": "done", "file_id": "newfid", "no_cache": True})
        methods = [c.args[1:] for c in calls]
        self.assertEqual(methods[0], ("requestSendFile", {"type": "Image"}))
        self.assertEqual(methods[2], ("sendFile", {"chat_id": "g0X", "file_id": "newfid", "reply_to_message_id": "m1"}))
        self.assertEqual(len([m for m in methods if m[0] == "sendFile"]), 2)

    def test_photo_fetch_error_marks_failed(self):
        result, _calls = self._run(mock.Mock(), fetch_error="unavailable")
        self.assertEqual(result, "unavailable")
        self.assertEqual(self.rec.marks, [{"id": 7, "status": "failed", "error": "unavailable"}])

    def test_photo_upload_failure_is_retryable(self):
        result, _calls = self._run(mock.Mock(side_effect=RuntimeError("x")))
        self.assertTrue(result.startswith("upload_failed"))
        self.assertEqual(self.rec.marks, [{"id": 7, "status": "failed", "error": "upload_failed"}])

    def test_photo_send_failure_is_uncertain(self):
        rubika = mock.Mock(side_effect=[{"upload_url": "https://up"}, {"upload_url": "https://up"}, {"message_id": "a"}, RuntimeError("t")])
        result, _calls = self._run(rubika)
        self.assertTrue(result.startswith("send_uncertain"))
        self.assertEqual([m["status"] for m in self.rec.marks], ["sending", "uncertain"])

    def test_expired_photo_job_posts_nothing(self):
        self.rec.sending_ok = False
        rubika = mock.Mock(return_value={"upload_url": "https://up"})
        result, calls = self._run(rubika)
        self.assertEqual(result, "job_no_longer_running")
        self.assertNotIn("sendFile", [c.args[1] for c in calls])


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
            self.last_kwargs = kwargs
            return mock.Mock(stderr=stderr, returncode=0)
        # download() also runs ffprobe once through subprocess.run; keep this helper about the yt-dlp command only.
        with mock.patch.object(md.subprocess, "run", fake_run), mock.patch.object(md, "probe_streams", return_value={"video", "audio"}):
            return md.download(url, workdir, env or {}), fake_run.command

    def test_ok_reads_id_and_uses_safe_argv(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            (path, vid, err), cmd = self._run(d, {"video.mp4": b"v", "id.txt": b"ABCDE12345\n"})
        self.assertEqual((vid, err), ("ABCDE12345", ""))
        self.assertTrue(path.endswith("video.mp4"))
        self.assertEqual(cmd[-2:], ["--", "https://www.instagram.com/reel/ABCDE12345/"])
        self.assertNotIn("--cookies", cmd)

    def test_download_timeout_is_1800_seconds(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            self._run(d, {"video.mp4": b"v"})
        self.assertEqual(self.last_kwargs["timeout"], 1800)

    def test_duration_filter_uses_configured_limit(self):
        import tempfile
        env = {"RUBIKA_DL_MAX_MIN": "30"}
        with tempfile.TemporaryDirectory() as d:
            (_path, _vid, _err), command = self._run(d, {"video.mp4": b"v"}, env=env)
        index = command.index("--match-filter")
        self.assertEqual(command[index + 1], "duration<=?" + str(md.max_duration(env)))

    def test_compress_video_timeout_remains_300_seconds(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            source = d + "/video.mp4"
            open(source, "wb").write(b"video")
            captured = {}
            def fake_run(command, **kwargs):
                open(command[-1], "wb").write(b"compressed")
                captured.update(kwargs)
                return mock.Mock(returncode=0)
            with mock.patch.object(md.subprocess, "run", fake_run):
                self.assertTrue(md.compress_video(source, d))
                self.assertEqual(captured["timeout"], 300)

    def test_max_filesize_uses_link_bytes(self):
        import tempfile
        env = {"RUBIKA_DL_LINK_MAX_MB": "125"}
        with tempfile.TemporaryDirectory() as d:
            (_path, _vid, _err), command = self._run(d, {"video.mp4": b"v"}, env=env)
        index = command.index("--max-filesize")
        self.assertEqual(command[index + 1], str(md.link_bytes(env)))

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
            (path, vid, err), _ = self._run(d, {"video.mp4": b"x" * (6 * 1024 * 1024)}, env={"RUBIKA_DL_MAX_MB": "5", "RUBIKA_DL_LINK_MAX_MB": "5"})
        self.assertEqual(err, "too_large")

    def test_cookies_only_for_instagram(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            _, cmd = self._run(d, {"video.mp4": b"v"}, env={"DL_INSTAGRAM_COOKIES": "c"})
            self.assertIn("--cookies", cmd)
        with tempfile.TemporaryDirectory() as d:
            _, cmd = self._run(d, {"video.mp4": b"v"}, env={"DL_INSTAGRAM_COOKIES": "c"}, url="https://www.tiktok.com/@u/video/7212345678901234567")
            self.assertNotIn("--cookies", cmd)


    def test_merge_fragments_builds_final_mp4_from_one_video_and_one_audio_stream(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            open(d + "/video.f298.mp4", "wb").write(b"v")
            open(d + "/video.f140.m4a", "wb").write(b"a")
            kinds = {"video.f298.mp4": {"video"}, "video.f140.m4a": {"audio"}, "video.mp4": {"video", "audio"}}
            captured = {}

            def fake_run(command, **kwargs):
                captured["command"] = command
                open(command[-1], "wb").write(b"merged")
                return mock.Mock(returncode=0)

            with mock.patch.object(md.subprocess, "run", fake_run), \
                    mock.patch.object(md, "probe_streams", side_effect=lambda path: kinds[path.rsplit("/", 1)[-1]]):
                result = md.merge_fragments(d)
            self.assertEqual(result, d + "/video.mp4")
            command = captured["command"]
            self.assertEqual(command[0], "ffmpeg")
            self.assertEqual(command[command.index("-c") + 1], "copy")
            inputs = [command[i + 1] for i, arg in enumerate(command) if arg == "-i"]
            self.assertEqual(inputs, [d + "/video.f298.mp4", d + "/video.f140.m4a"])

    def test_merge_fragments_skips_ambiguous_streams_and_never_runs_ffmpeg(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            open(d + "/video.f298.mp4", "wb").write(b"v")
            open(d + "/video.f299.mp4", "wb").write(b"v")
            with mock.patch.object(md.subprocess, "run") as run, \
                    mock.patch.object(md, "probe_streams", return_value={"video"}):
                self.assertIsNone(md.merge_fragments(d))
                run.assert_not_called()

    def test_merge_fragments_does_nothing_without_stream_files(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(md.subprocess, "run") as run:
                self.assertIsNone(md.merge_fragments(d))
                run.assert_not_called()

    def test_merge_fragments_rejects_a_merged_file_without_audio(self):
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            open(d + "/video.f298.mp4", "wb").write(b"v")
            open(d + "/video.f140.m4a", "wb").write(b"a")
            kinds = {"video.f298.mp4": {"video"}, "video.f140.m4a": {"audio"}, "video.mp4": {"video"}}

            def fake_run(command, **kwargs):
                open(command[-1], "wb").write(b"merged")
                return mock.Mock(returncode=0)

            with mock.patch.object(md.subprocess, "run", fake_run), \
                    mock.patch.object(md, "probe_streams", side_effect=lambda path: kinds[path.rsplit("/", 1)[-1]]):
                self.assertIsNone(md.merge_fragments(d))
            self.assertFalse(os.path.exists(d + "/video.mp4"))

    def test_download_uses_the_merge_fallback_when_yt_dlp_leaves_only_stream_files(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            def fake_run(command, **kwargs):
                open(d + "/video.f298.mp4", "wb").write(b"v")
                open(d + "/video.f140.m4a", "wb").write(b"a")
                open(d + "/id.txt", "wb").write(b"ABCDE12345\n")
                return mock.Mock(stderr="", stdout="", returncode=0)

            def fake_merge(workdir):
                open(workdir + "/video.mp4", "wb").write(b"merged")
                return workdir + "/video.mp4"

            with mock.patch.object(md.subprocess, "run", fake_run), \
                    mock.patch.object(md, "merge_fragments", side_effect=fake_merge) as merge, \
                    mock.patch.object(md, "probe_streams", return_value={"video", "audio"}):
                path, vid, err = md.download("https://www.youtube.com/watch?v=abcdefghijk", d, {})
            merge.assert_called_once()
            self.assertEqual((path, vid, err), (d + "/video.mp4", "ABCDE12345", ""))

    def test_download_still_fails_when_the_merge_fallback_gives_nothing(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            def fake_run(command, **kwargs):
                open(d + "/video.f298.mp4", "wb").write(b"v")
                open(d + "/video.f140.m4a", "wb").write(b"a")
                return mock.Mock(stderr="", stdout="", returncode=0)

            with mock.patch.object(md.subprocess, "run", fake_run), \
                    mock.patch.object(md, "merge_fragments", return_value=None):
                path, vid, err = md.download("https://www.youtube.com/watch?v=abcdefghijk", d, {})
            self.assertEqual((path, vid, err), (None, None, "download_failed"))

if __name__ == "__main__":
    unittest.main()
