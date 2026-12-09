import sys
import unittest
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


if __name__ == "__main__":
    unittest.main()
