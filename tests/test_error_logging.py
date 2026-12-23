import contextlib
import io
import unittest
from pathlib import Path
from unittest import mock

from agent.brain.vision_moderator import CloudflareVideoModerator, VisionModeratorError
from agent.source import song_download


class ErrorLoggingTests(unittest.TestCase):
    def test_song_error_is_logged_without_message(self):
        out = io.StringIO()
        error = ValueError("https://secret.example/token")
        with mock.patch.object(song_download.song_finder, "find_song", side_effect=error), \
                mock.patch.object(song_download, "_mark", return_value={}), \
                contextlib.redirect_stdout(out):
            status = song_download.process({}, {"id": 7, "kind": "link", "url": "u"})
        self.assertEqual(status, "failed")
        self.assertIn("song_error 7 find ValueError", out.getvalue())
        self.assertNotIn("secret", out.getvalue())

    def test_transcode_failure_logs_fixed_reason(self):
        completed = mock.Mock(returncode=1, stderr="/private/x.mp4: Stream map '0:a:0' matches no streams.")
        out = io.StringIO()
        with mock.patch("agent.brain.vision_moderator.subprocess.run", return_value=completed), \
                contextlib.redirect_stdout(out), \
                self.assertRaises(VisionModeratorError):
            CloudflareVideoModerator(None)._prepare_audio(Path("in.mp4"), Path("missing.mp3"))
        self.assertIn("music_transcode_failed exit 1 reason no_audio_stream", out.getvalue())
        self.assertNotIn("private", out.getvalue())


if __name__ == "__main__":
    unittest.main()
