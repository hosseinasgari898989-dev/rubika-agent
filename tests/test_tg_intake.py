import shutil
import subprocess
import unittest
from pathlib import Path

from agent.source import tg_music as tg

ROOT = Path(__file__).resolve().parents[1]


def _has_sqlite():
    if not shutil.which("node"):
        return False
    probe = subprocess.run(["node", "--no-warnings", "-e", "require('node:sqlite')"], capture_output=True)
    return probe.returncode == 0


@unittest.skipUnless(_has_sqlite(), "node:sqlite is not available")
class TgIntakeTest(unittest.TestCase):
    def node(self, *args):
        res = subprocess.run(["node", "--no-warnings", *args], cwd=ROOT, capture_output=True, text=True, timeout=120)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        return res.stdout

    def test_node_checks(self):
        self.assertIn("all checks passed", self.node("tests/tg_intake_check.mjs"))

    def test_worker_and_python_accept_the_same_names(self):
        names = ["a", "حمیدرضا", "Bloody Mary — Lady Gaga", "x" * 100, "x" * 101, "ب" * 100, "😀" * 100, "/start", "a\x01b", "", "ftp://x"]
        script = ("import('./src/tg_intake.js').then(m=>{const n=JSON.parse(process.argv[1]);"
                  "console.log(JSON.stringify(n.map(m.validName)))})")
        import json
        js = json.loads(self.node("-e", script, json.dumps(names)))
        python = []
        for name in names:
            try:
                tg.clean_query(name)
                python.append(True)
            except Exception:
                python.append(False)
        self.assertEqual(js, python)


if __name__ == "__main__":
    unittest.main()
