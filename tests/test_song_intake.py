import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _has_sqlite():
    if not shutil.which("node"):
        return False
    probe = subprocess.run(["node", "--no-warnings", "-e", "require('node:sqlite')"], capture_output=True)
    return probe.returncode == 0


class SongIntakeTest(unittest.TestCase):
    @unittest.skipUnless(_has_sqlite(), "node:sqlite is not available")
    def test_node_checks(self):
        res = subprocess.run(["node", "--no-warnings", "tests/song_intake_check.mjs"], cwd=ROOT, capture_output=True, text=True, timeout=120)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("all checks passed", res.stdout)


if __name__ == "__main__":
    unittest.main()
