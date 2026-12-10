import sys
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent.source import media_download as md  # noqa: E402


class YoutubeTests(unittest.TestCase):
    def test_hosts_and_keys(self):
        self.assertTrue(md.valid_url("https://www.youtube.com/watch?v=abcdefghijk"))
        self.assertTrue(md.valid_url("https://youtu.be/abcdefghijk"))
        self.assertTrue(md.is_youtube("https://youtu.be/abcdefghijk"))
        self.assertFalse(md.is_youtube("https://www.tiktok.com/@a/video/1234567890"))
        self.assertEqual(md.resolved_key("https://youtu.be/abcdefghijk", "abcdefghijk"), "yt:abcdefghijk")
        self.assertEqual(md.resolved_key("https://www.instagram.com/reel/abcdefg/", "abcdefg"), "ig:abcdefg")

    def test_quality_helpers(self):
        self.assertEqual(md.yt_quality({"key": "yt:abcdefghijk:720"}), 720)
        self.assertEqual(md.yt_quality({"key": "yt:abcdefghijk:360"}), 360)
        self.assertEqual(md.yt_quality({"key": "yt:abcdefghijk"}), 480)
        self.assertEqual(md.yt_quality({"key": "yt:abcdefghijk:1080"}), 480)
        self.assertEqual(md.yt_quality({}), 480)
        self.assertIn("[height<=360]", md.yt_format(360))

    def test_process_marks_too_large_failed_after_one_download(self):
        url = "https://www.youtube.com/watch?v=abcdefghijk"
        for start in (720, 480, 360):
            with self.subTest(start=start):
                env = {"AGENT_API_BASE_URL": "https://w.example", "AGENT_API_TOKEN": "t" * 40, "RUBIKA_TOKEN": "r" * 32}
                job_id = id(env)
                qualities = []

                def too_large(download_url, workdir, download_env, quality=480):
                    qualities.append(quality)
                    return None, None, "too_large"

                chat_id = "test-chat-" + str(job_id)
                reply_mid = "test-reply-" + str(job_id)
                item = {"id": job_id, "key": "yt:abcdefghijk:" + str(start), "url": url, "chat_id": chat_id, "reply_mid": reply_mid}
                with (
                    mock.patch.object(md, "_api", return_value={"ok": True, "updated": True}) as api,
                    mock.patch.object(md, "download", side_effect=too_large),
                ):
                    self.assertEqual(md.process(env, item), "too_large")
                    self.assertEqual(qualities, [start])
                    self.assertEqual(len(api.call_args_list), 1)
                    self.assertEqual(
                        api.call_args_list[0].args[1:],
                        ("/api/dl/mark", {"id": job_id, "status": "failed", "error": "too_large"}),
                    )

if __name__ == "__main__":
    unittest.main()
