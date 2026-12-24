"""Smart upload fallback (link-only mode) and the safe error log."""
import os
import subprocess
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from agent.common import error_log
from agent.source import dl_mega_link
from agent.source import media_download as md
from agent.source import song_download as sd

ROOT = Path(__file__).resolve().parents[1]
ENV = {"AGENT_API_BASE_URL": "https://w.example", "AGENT_API_TOKEN": "a" * 40, "RUBIKA_TOKEN": "t" * 32,
       "MEGA_DL_EMAIL": "x@example.com", "MEGA_DL_PASSWORD": "p"}
ITEM = {"id": 7, "url": "https://www.instagram.com/reel/ABCDE12345/", "chat_id": "g0X", "reply_mid": "m1"}
SONG = {"id": 9, "kind": "link", "url": "https://www.instagram.com/reel/AAA/", "chat_id": "g1", "reply_mid": "55"}


class DownloaderModeTest(unittest.TestCase):
    def process(self, item, size=5, bridge=False, upload=None):
        def download(url, workdir, env, quality=480):
            path = os.path.join(workdir, "video.mp4")
            with open(path, "wb") as handle:
                handle.truncate(size)
            return path, None, ""
        with mock.patch.object(md, "download", download), \
                mock.patch.object(md, "_api", return_value={"updated": True}), \
                mock.patch.object(md.rubika_route, "get_route", return_value={"bridge": bridge}), \
                mock.patch.object(md, "upload_video", side_effect=upload or OSError("x")) as up, \
                mock.patch.object(md, "compress_video", return_value="small.mp4"), \
                mock.patch.object(md, "send_link", return_value="sent_link") as link:
            md.process(ENV, item)
        return up, link

    def test_link_only_mode_skips_the_upload(self):
        up, link = self.process(dict(ITEM, upload_mode={"direct": "link", "bridge": "direct"}))
        up.assert_not_called()
        self.assertEqual(link.call_args.kwargs, {"reason": "link_mode"})

    def test_probe_tries_once(self):
        up, link = self.process(dict(ITEM, upload_mode={"direct": "probe"}))
        self.assertEqual(up.call_count, 1)
        self.assertEqual(link.call_args.kwargs["reason"], "upload_failed")

    def test_mode_is_per_route(self):
        up, _ = self.process(dict(ITEM, upload_mode={"direct": "link", "bridge": "direct"}), bridge=True)
        self.assertEqual(up.call_count, 2)

    def test_size_reasons_never_count_as_upload_failures(self):
        for size, bridge, reason in ((11 << 20, True, "bridge_limit"), (41 << 20, True, "over_limit"), (41 << 20, False, "over_limit")):
            up, link = self.process(ITEM, size=size, bridge=bridge)
            up.assert_not_called()
            self.assertEqual(link.call_args.kwargs, {"reason": reason})


class SongLinkTest(unittest.TestCase):
    def run_song(self, item, upload=None, send=None):
        marks, calls = [], []

        def find(source, workdir, progress, env):
            path = os.path.join(workdir, "a.mp3")
            Path(path).write_bytes(b"ID3")
            return {"ok": True, "audio_path": path, "title": "T", "artist": "A", "full": True}

        def rubika(token, method, payload):
            calls.append(method)
            if method == "sendFile" and send:
                raise send
            return {"upload_url": "https://up.example/x"}

        def api(env, path, payload):
            if path == "/api/song/mark":
                marks.append(payload)
            return {"updated": True}

        link = "https://mega.nz/file/AbCd1234#" + "k" * 32
        with mock.patch.object(sd, "_api", api), mock.patch.object(sd, "_rubika", rubika), \
                mock.patch.object(sd.song_finder, "find_song", find), \
                mock.patch.object(sd, "_upload", side_effect=upload, return_value="FID"), \
                mock.patch.object(sd.rubika_route, "get_route", return_value={"bridge": False}), \
                mock.patch.object(dl_mega_link, "ensure_megacmd", return_value=True), \
                mock.patch.object(dl_mega_link, "login", return_value=True), \
                mock.patch.object(dl_mega_link, "ensure_folders", return_value=True), \
                mock.patch.object(dl_mega_link, "logout"), \
                mock.patch.object(dl_mega_link, "make_link", return_value=(link, "/Rubika-Agent/tmp-links/sg9-0123abcd.mp3")):
            result = sd.process(ENV, item)
        return result, marks, calls

    def test_upload_failure_becomes_a_link_with_the_song_name(self):
        result, marks, _ = self.run_song(SONG, upload=OSError("boom"))
        self.assertEqual(result, "sent_link")
        self.assertEqual([m["status"] for m in marks], ["sending", "link"])
        self.assertEqual((marks[1]["reason"], marks[1]["upload_failed"], marks[1]["name"]), ("upload_failed", True, "A - T"))

    def test_explicit_rejection_becomes_a_link(self):
        result, marks, calls = self.run_song(SONG, send=RuntimeError("rubika_sendFile_INVALID_INPUT"))
        self.assertEqual(result, "sent_link")
        self.assertEqual(calls.count("sendFile"), 1)
        self.assertEqual([m["status"] for m in marks], ["sending", "link"])

    def test_unknown_send_result_never_posts_a_link(self):
        result, marks, _ = self.run_song(SONG, send=TimeoutError())
        self.assertEqual(result, "uncertain")
        self.assertEqual([m["status"] for m in marks], ["sending", "uncertain"])

    def test_link_only_mode_does_not_upload(self):
        result, marks, calls = self.run_song(dict(SONG, upload_mode={"direct": "link"}))
        self.assertEqual((result, calls), ("sent_link", []))
        self.assertEqual(marks[1]["reason"], "link_mode")
        self.assertNotIn("upload_failed", marks[1])


class RefusedLinkTest(unittest.TestCase):
    URL = "https://mega.nz/file/AbCd1234#" + "k" * 32

    def mega(self, module, remote):
        return [mock.patch.object(module.dl_mega_link, name, return_value=True)
                for name in ("configured", "ensure_megacmd", "login", "ensure_folders", "logout")] + [
            mock.patch.object(module.dl_mega_link, "make_link", return_value=(self.URL, remote))]

    def run_patched(self, patches, call):
        for patch in patches:
            patch.start()
        try:
            with mock.patch.object(dl_mega_link, "delete_if_present") as delete:
                return call(), delete
        finally:
            for patch in reversed(patches):
                patch.stop()

    def test_video_and_photo_files_are_deleted_when_the_worker_refuses_the_link(self):
        marks = lambda payload: {"updated": payload["status"] != "link"}
        for call in (lambda: md.send_link(ENV, ITEM, "v.mp4", marks),
                     lambda: md.send_photo_links(ENV, ITEM, ["a.jpg"], marks, "link_mode")):
            result, delete = self.run_patched(self.mega(md, "/r/x"), call)
            self.assertEqual(result, "job_no_longer_running")
            delete.assert_called_once_with("/r/x")

    def test_song_file_is_deleted_when_the_worker_refuses_the_link(self):
        with tempfile.TemporaryDirectory() as workdir:
            audio = os.path.join(workdir, "a.mp3")
            Path(audio).write_bytes(b"ID3")
            api = lambda env, path, payload: {"updated": payload["status"] != "link"}
            with mock.patch.object(sd, "_api", api):
                result, delete = self.run_patched(self.mega(sd, "/r/s"), lambda: sd._send_link(
                    ENV, SONG, {"audio_path": audio, "title": "T", "artist": "A"}, "c", workdir, "link_mode", "direct", False))
        self.assertEqual(result, "job_no_longer_running")
        delete.assert_called_once_with("/r/s")


class MegaNameTest(unittest.TestCase):
    def test_song_files_are_allowed_and_other_paths_are_not(self):
        self.assertTrue(dl_mega_link.REMOTE_RE.fullmatch("/Rubika-Agent/tmp-links/sg9-0123abcd.m4a"))
        self.assertTrue(dl_mega_link.REMOTE_RE.fullmatch("/Rubika-Agent/tmp-links/dl9-0123abcd.mp4"))
        self.assertIsNone(dl_mega_link.REMOTE_RE.fullmatch("/Rubika-Agent/tmp-links/sg9-0123abcd.exe"))


class ErrorLogTest(unittest.TestCase):
    def test_entry_holds_codes_only(self):
        err = urllib.error.HTTPError("https://botapi.rubika.ir/v3/SECRET/sendFile", 502, "bad", {}, None)
        entry = error_log.build("rubika", "sendFile", err, size=10, detail="see https://x/y")
        self.assertEqual((entry["error"], entry["http_status"], entry["size_bytes"]), ("HTTPError", 502, 10))
        self.assertNotIn("SECRET", str(entry))
        self.assertNotIn("detail", entry)
        entry = error_log.build("rubika", "x", RuntimeError("rubika_sendFile_INVALID_INPUT"))
        self.assertEqual(entry["rubika_status"], "rubika_sendFile_INVALID_INPUT")

    def test_without_env_nothing_is_sent_and_errors_are_swallowed(self):
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch("urllib.request.urlopen") as opened:
            error_log.report("a", "b", ValueError())
            opened.assert_not_called()
        with mock.patch.dict(os.environ, {"AGENT_API_BASE_URL": "https://w.example", "AGENT_API_TOKEN": "a" * 40}), \
                mock.patch("urllib.request.urlopen", side_effect=OSError()):
            error_log.report("a", "b", ValueError())


class NodeTest(unittest.TestCase):
    def test_worker_side(self):
        result = subprocess.run(["node", str(ROOT / "tests" / "smart_upload_check.mjs")], capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr[-3000:])


if __name__ == "__main__":
    unittest.main()
