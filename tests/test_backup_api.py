import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHECK = ROOT / "tests" / "backup_api_check.mjs"


def _node_sqlite_available() -> bool:
    if not shutil.which("node"):
        return False
    try:
        result = subprocess.run(
            ["node", "--no-warnings", "-e", "import('node:sqlite').then(()=>process.exit(0),()=>process.exit(1))"],
            capture_output=True,
            timeout=30,
        )
    except Exception:
        return False
    return result.returncode == 0


@unittest.skipUnless(_node_sqlite_available(), "node:sqlite not available")
class BackupApiTest(unittest.TestCase):
    def test_backup_api_checks(self):
        result = subprocess.run(
            ["node", "--no-warnings", str(CHECK)],
            capture_output=True,
            text=True,
            timeout=120,
            cwd=str(ROOT),
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("all checks passed", result.stdout)


if __name__ == "__main__":
    unittest.main()
