import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent.source import media_download as md  # noqa: E402

YT_URL = "https://www.youtube.com/watch?v=abcdefghijk"
IG_URL = "https://www.instagram.com/reel/ABCDEFG/"


def touch(workdir, *names):
    for name in names:
        Path(workdir, name).write_bytes(b"x" * 10)


def fake_run(files, probe_stdout="video\naudio\n", probe_error=None):
    def run(cmd, **kwargs):
        if cmd[0] == "ffprobe":
            if probe_error is not None:
                raise probe_error
            return subprocess.CompletedProcess(cmd, 0, stdout=probe_stdout, stderr="")
        workdir = os.path.dirname(cmd[cmd.index("-o") + 1])
        touch(workdir, *files)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
    return run


class PickVideoTests(unittest.TestCase):
    def test_unmerged_streams_are_never_picked(self):
        with tempfile.TemporaryDirectory() as workdir:
            touch(workdir, "video.f298.mp4", "video.f140.m4a")
            self.assertIsNone(md.pick_video(workdir))

    def test_merged_file_wins_over_stream_files(self):
        with tempfile.TemporaryDirectory() as workdir:
            touch(workdir, "video.f298.mp4", "video.f140.m4a", "video.mp4")
            self.assertEqual(os.path.basename(md.pick_video(workdir)), "video.mp4")

    def test_single_file_download_is_accepted_and_partials_are_ignored(self):
        with tempfile.TemporaryDirectory() as workdir:
            touch(workdir, "video.webm", "video.mp4.part")
            self.assertEqual(os.path.basename(md.pick_video(workdir)), "video.webm")
        with tempfile.TemporaryDirectory() as workdir:
            touch(workdir, "video.mp4.part")
            self.assertIsNone(md.pick_video(workdir))


class ProbeTests(unittest.TestCase):
    def test_probe_streams(self):
        ok = subprocess.CompletedProcess([], 0, stdout="video\naudio\n", stderr="")
        with mock.patch.object(md.subprocess, "run", return_value=ok):
            self.assertEqual(md.probe_streams("x.mp4"), {"video", "audio"})
        bad = subprocess.CompletedProcess([], 1, stdout="", stderr="boom")
        with mock.patch.object(md.subprocess, "run", return_value=bad):
            self.assertIsNone(md.probe_streams("x.mp4"))
        with mock.patch.object(md.subprocess, "run", side_effect=FileNotFoundError()):
            self.assertIsNone(md.probe_streams("x.mp4"))


class DownloadAudioTests(unittest.TestCase):
    def run_download(self, url, files, **kwargs):
        with tempfile.TemporaryDirectory() as workdir:
            with mock.patch.object(md.subprocess, "run", side_effect=fake_run(files, **kwargs)):
                video, video_id, error = md.download(url, workdir, {}, 720)
            return (os.path.basename(video) if video else None), error

    def test_unmerged_youtube_streams_fail_instead_of_sending_video_only(self):
        video, error = self.run_download(YT_URL, ["video.f298.mp4", "video.f140.m4a"])
        self.assertIsNone(video)
        self.assertEqual(error, "download_failed")

    def test_youtube_without_audio_is_refused(self):
        video, error = self.run_download(YT_URL, ["video.mp4"], probe_stdout="video\n")
        self.assertIsNone(video)
        self.assertEqual(error, "no_audio")

    def test_youtube_with_audio_is_accepted(self):
        video, error = self.run_download(YT_URL, ["video.mp4"])
        self.assertEqual(video, "video.mp4")
        self.assertEqual(error, "")

    def test_silent_instagram_video_is_not_blocked(self):
        video, error = self.run_download(IG_URL, ["video.mp4"], probe_stdout="video\n")
        self.assertEqual(video, "video.mp4")
        self.assertEqual(error, "")

    def test_unknown_probe_result_does_not_block_youtube(self):
        video, error = self.run_download(YT_URL, ["video.mp4"], probe_error=FileNotFoundError())
        self.assertEqual(video, "video.mp4")
        self.assertEqual(error, "")


class ProcessAndParityTests(unittest.TestCase):
    def test_process_marks_no_audio_failed_without_sending(self):
        env = {"AGENT_API_BASE_URL": "https://w.example", "AGENT_API_TOKEN": "t" * 40, "RUBIKA_TOKEN": "r" * 32}
        item = {"id": 7, "key": "yt:abcdefghijk:720", "url": YT_URL, "chat_id": "c1", "reply_mid": "r1"}
        with (
            mock.patch.object(md, "_api", return_value={"ok": True, "updated": True}) as api,
            mock.patch.object(md, "download", return_value=(None, None, "no_audio")),
        ):
            self.assertEqual(md.process(env, item), "no_audio")
        self.assertEqual(len(api.call_args_list), 1)
        self.assertEqual(api.call_args_list[0].args[1:], ("/api/dl/mark", {"id": 7, "status": "failed", "error": "no_audio"}))

    def test_worker_knows_the_no_audio_code(self):
        source = (Path(__file__).resolve().parents[1] / "src" / "dl_api.js").read_text(encoding="utf-8")
        self.assertTrue(any(line.strip().startswith("no_audio: ") for line in source.splitlines()))


if __name__ == "__main__":
    unittest.main()
