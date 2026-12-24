"""Delivery mark timeout, plus the Node checks for status message cleanup."""
import shutil
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from agent.source import art_publish

ROOT = Path(__file__).resolve().parents[1]
ENV = {"AGENT_API_BASE_URL": "https://worker.test", "AGENT_API_TOKEN": "t" * 40}


def _node_sqlite_ok():
    node = shutil.which("node")
    if not node:
        return False
    probe = subprocess.run([node, "--no-warnings", "-e", "require('node:sqlite')"], capture_output=True)
    return probe.returncode == 0


class MarkTimeoutTest(unittest.TestCase):
    def test_delivery_marks_wait_longer(self):
        with mock.patch.object(art_publish, "_json_call", return_value={}) as call:
            for path in ("/api/dl/mark", "/api/song/mark"):
                art_publish._api(ENV, path, {})
                self.assertEqual(call.call_args.kwargs.get("timeout"), 60)
            art_publish._api(ENV, "/api/dl/next", {})
            self.assertNotIn("timeout", call.call_args.kwargs)


@unittest.skipUnless(_node_sqlite_ok(), "node with node:sqlite is not available")
class StatusCleanupNodeTest(unittest.TestCase):
    def test_node_checks(self):
        result = subprocess.run(["node", "--no-warnings", str(ROOT / "tests" / "status_cleanup_check.mjs")], capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("all checks passed", result.stdout)


if __name__ == "__main__":
    unittest.main()
