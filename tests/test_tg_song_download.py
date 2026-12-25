import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent.source import tg_song as ts
from agent.source.tg_web import TgError


PICTURE = ("-f", "lavfi", "-i", "color=c=red:s=64x64:d=2")


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args], check=True, timeout=60)




def tone(path, hz=440):
    ffmpeg("-f", "lavfi", "-i", "sine=frequency=%d:duration=2" % hz, str(path))


class FakeWeb:
    """Telegram Web as far as tg_music.download needs it: a click saves the file into the chosen folder."""

    def __init__(self, answer):
        self.answer, self.target, self.wait = answer, None, 0

    def js(self, expr):
        return "#1" if expr == "location.hash" else None

    def cdp(self, method, **kw):
        if method == "Page.setDownloadBehavior":
            self.target = Path(kw["downloadPath"])

    def click(self, expr, **kw):
        if "menuitem" in expr and self.answer:
            self.wait = 3  # like Chrome: the file shows up only a few seconds after the click
        return True

    def sleep(self, seconds):
        if self.wait:
            self.wait -= 1
            if not self.wait:
                shutil.copyfile(self.answer, self.target / ("song" + Path(self.answer).suffix))


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg is not available")
class VoiceReplyDownloadTest(unittest.TestCase):
    """Bug of 2026-12-26: /// on a video posted that same video, because the answer was saved next to the input."""

    def process(self, answer_maker):
        sent = []
        with tempfile.TemporaryDirectory() as root:
            folder, elsewhere = Path(root) / "job", Path(root) / "bot"
            folder.mkdir()
            elsewhere.mkdir()
            source = folder / "input.mp4"
            ffmpeg(*PICTURE, "-f", "lavfi", "-i", "sine=duration=2", "-shortest", str(source))
            answer = answer_maker(elsewhere, source)

            def clip(env, item, where):
                tone(where / "clip.mp3", 300)
                return where / "clip.mp3"

            web = FakeWeb(answer)
            with mock.patch.object(ts, "input_clip", clip), mock.patch.object(ts, "_progress"), \
                    mock.patch.object(ts, "wait_answer"), mock.patch.object(ts.tg, "settled_last_id", return_value=1), \
                    mock.patch.object(ts.tg, "send_audio"), mock.patch.object(ts.tg.time, "sleep", web.sleep), \
                    mock.patch.object(ts.tg, "inspect_audio", return_value={"title": "t", "artist": "a"}), \
                    mock.patch.object(ts, "deliver", lambda env, item, path, info, where: sent.append(path.read_bytes()) or "done"):
                try:
                    ts.process({}, web, "#1", {"id": 1, "mode": "file"}, folder)
                except TgError as exc:
                    return str(exc), sent, answer and answer.read_bytes()
            return "", sent, answer and answer.read_bytes()

    def test_the_bots_song_is_delivered_not_the_input(self):
        def song(where, source):
            tone(where / "a.mp3", 880)
            return where / "a.mp3"

        error, sent, expected = self.process(song)
        self.assertEqual((error, sent), ("", [expected]))

    def test_cover_art_is_accepted(self):
        def song(where, source):
            tone(where / "plain.mp3", 880)
            ffmpeg("-f", "lavfi", "-i", "color=c=blue:s=64x64", "-frames:v", "1", str(where / "c.png"))
            ffmpeg("-i", str(where / "plain.mp3"), "-i", str(where / "c.png"), "-map", "0:a", "-map", "1:v",
                   "-c:a", "copy", "-disposition:v", "attached_pic", str(where / "cover.mp3"))
            return where / "cover.mp3"

        self.assertEqual(self.process(song)[0], "")

    def test_video_input_copy_and_missing_download_send_nothing(self):
        def video(where, source):
            ffmpeg(*PICTURE, "-f", "lavfi", "-i", "sine=frequency=700:duration=2", "-shortest", str(where / "v.mp4"))
            return where / "v.mp4"

        def echo(where, source):
            shutil.copyfile(source, where / "same.mp4")
            return where / "same.mp4"

        def nothing(where, source):
            return None

        for maker, code in ((video, "BAD_FILE"), (echo, "BAD_FILE"), (nothing, "DOWNLOAD_FAILED")):
            with self.subTest(maker=maker.__name__):
                error, sent, _ = self.process(maker)
                self.assertEqual((error, sent), (code, []))


if __name__ == "__main__":
    unittest.main()
