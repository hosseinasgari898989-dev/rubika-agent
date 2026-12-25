import pathlib
import subprocess
import unittest


class MessageStyleTest(unittest.TestCase):
    def test_node_check(self):
        root = pathlib.Path(__file__).resolve().parents[1]
        done = subprocess.run(["node", "tests/message_style_check.mjs"], cwd=root, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)


if __name__ == "__main__":
    unittest.main()
