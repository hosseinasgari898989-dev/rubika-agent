from __future__ import annotations

import re
import unittest
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
CONSOLE = ROOT / "docs" / "console" / "v2.html"
README = ROOT / "agent" / "relay" / "README_FA.md"
SCRIPT = ROOT / "agent" / "relay" / "start_relay.sh"
COMMAND_PREFIX = "curl -fsSLo start_relay.sh"


class ConsoleBridgeCommandTests(unittest.TestCase):
    def test_console_command_matches_readme(self):
        console_html = CONSOLE.read_text(encoding="utf-8")
        match = re.search(
            r"^const BRIDGE_START_CMD = '([^']+)';$",
            console_html,
            flags=re.MULTILINE,
        )
        self.assertIsNotNone(match, "BRIDGE_START_CMD is missing or malformed")
        assert match is not None
        console_command = match.group(1)

        readme_text = README.read_text(encoding="utf-8")
        readme_commands = [
            line.strip()
            for line in readme_text.splitlines()
            if line.strip().startswith(COMMAND_PREFIX)
        ]
        self.assertEqual(len(readme_commands), 1, "README must contain one Termux start command")
        readme_command = readme_commands[0]

        self.assertEqual(console_command, readme_command)
        parts = console_command.split()
        self.assertGreaterEqual(len(parts), 4)
        self.assertEqual(urlparse(parts[3]).hostname, "raw.githubusercontent.com")

    def test_start_script_exists(self):
        self.assertTrue(SCRIPT.is_file(), f"relay start script is missing: {SCRIPT}")


if __name__ == "__main__":
    unittest.main()
