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
class BridgeInTest(unittest.TestCase):
    def test_node_checks(self):
        result = subprocess.run(["node", "--no-warnings", str(ROOT / "tests" / "bridge_in_check.mjs")], capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("all checks passed", result.stdout)


if __name__ == "__main__":
    unittest.main()
