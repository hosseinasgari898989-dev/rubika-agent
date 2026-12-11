"""Runs the Node check for the owner-side art commands in src/art_intake.js (in-memory SQLite D1 shim). Skipped when Node 22+ with node:sqlite is missing."""
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _node_sqlite_ok():
    node = shutil.which("node")
    if not node:
        return False
    probe = subprocess.run([node, "--no-warnings", "-e", "require('node:sqlite')"], capture_output=True)
    return probe.returncode == 0


@unittest.skipUnless(_node_sqlite_ok(), "node with node:sqlite is not available")
class ArtOwnerTest(unittest.TestCase):
    def test_node_checks(self):
        result = subprocess.run(["node", "--no-warnings", str(ROOT / "tests" / "art_owner_check.mjs")], capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("all checks passed", result.stdout)


if __name__ == "__main__":
    unittest.main()
