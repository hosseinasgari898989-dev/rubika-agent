from __future__ import annotations

import unittest
from pathlib import Path


class FfmpegInstallStepTests(unittest.TestCase):
    def test_download_workflows_retry_after_a_failed_update_and_fail_loudly(self):
        root = Path(__file__).resolve().parents[1]
        for name in ("media-download.yml", "song-download.yml", "tg-song.yml", "tools-test.yml"):
            with self.subTest(workflow=name):
                text = (root / ".github" / "workflows" / name).read_text(encoding="utf-8")
                self.assertIn("set -o pipefail", text)
                self.assertIn("apt-get -o Acquire::Retries=3 update || true", text)
                self.assertIn("{ echo ffmpeg_missing; exit 1; }", text)
                self.assertNotIn("update && sudo apt-get", text)


if __name__ == "__main__":
    unittest.main()
