import json
import shutil
import subprocess
import unittest
from pathlib import Path

from agent.source import song_finder as sf

ROOT = Path(__file__).resolve().parents[1]

ACCEPTED = [
    "https://www.instagram.com/reel/ABC123xyz/",
    "https://www.instagram.com/someone/reel/ABC123xyz/",
    "https://www.instagram.com/share/reel/ABC123xyz/",
    "https://www.tiktok.com/@someone/video/7234567890123456789",
    "https://vm.tiktok.com/ZSabc123/",
    "https://www.tiktok.com/t/ZSabc123/",
    "https://www.youtube.com/shorts/abcdefghijk",
    "https://youtube.com/shorts/abcdefghijk?si=AbC123",
    "https://m.youtube.com/shorts/abcdefghijk",
    "https://www.youtube.com/shorts/abcdefghijk/",
]

REFUSED_YOUTUBE = [
    "https://www.youtube.com/watch?v=abcdefghijk",
    "https://youtube.com/watch?v=abcdefghijk",
    "https://youtu.be/abcdefghijk",
    "https://www.youtube.com/embed/abcdefghijk",
    "https://www.youtube.com/live/abcdefghijk",
    "https://music.youtube.com/watch?v=abcdefghijk",
    "https://www.youtube.com/shorts/abcdefghijk/extra",
    "https://www.youtube.com/shorts//abcdefghijk",
    "https://www.youtube.com//shorts/abcdefghijk",
    "https://www.youtube.com/shorts/abcdefghijk//",
]


def _worker(urls):
    res = subprocess.run(["node", "--no-warnings", "tests/song_parity_probe.mjs", json.dumps(urls)],
                         cwd=ROOT, capture_output=True, text=True, timeout=60)
    if res.returncode != 0:
        raise AssertionError(res.stdout + res.stderr)
    return json.loads(res.stdout)


@unittest.skipUnless(shutil.which("node"), "node is not available")
class SongParityTest(unittest.TestCase):
    def test_everything_the_worker_accepts_is_accepted_by_python(self):
        for row in _worker(ACCEPTED):
            self.assertTrue(row["ok"], row["url"])
            self.assertTrue(sf._valid_link(row["canonical"]), row["canonical"])

    def test_normal_youtube_is_refused_by_worker_and_python(self):
        for row in _worker(REFUSED_YOUTUBE):
            self.assertFalse(row["ok"], row["url"])
            self.assertFalse(sf._valid_link(row["url"]), row["url"])


if __name__ == "__main__":
    unittest.main()
