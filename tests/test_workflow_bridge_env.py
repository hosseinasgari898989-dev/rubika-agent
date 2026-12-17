from __future__ import annotations

import unittest
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
NEEDED = ("secrets.PHONE_RELAY_SECRET", "secrets.AGENT_API_TOKEN", "AGENT_API_BASE_URL")
# ci.yml only runs read-only checks and must stay direct (it never needs the phone bridge).
SKIP = {"ci.yml"}


def indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def env_block(lines: list[str], index: int) -> str:
    """The neighbouring lines that share the indentation of lines[index] (one env: mapping)."""
    level = indent(lines[index])
    start = index
    while start > 0 and lines[start - 1].strip() and indent(lines[start - 1]) >= level:
        start -= 1
    end = index
    while end + 1 < len(lines) and lines[end + 1].strip() and indent(lines[end + 1]) >= level:
        end += 1
    return "\n".join(lines[start:end + 1])


class WorkflowBridgeEnvTests(unittest.TestCase):
    def test_every_rubika_token_env_block_can_use_the_bridge(self):
        checked = 0
        for path in sorted(WORKFLOWS.glob("*.yml")):
            if path.name in SKIP:
                continue
            lines = path.read_text(encoding="utf-8").splitlines()
            for number, line in enumerate(lines):
                if "secrets.RUBIKA_TOKEN" not in line:
                    continue
                checked += 1
                block = env_block(lines, number)
                for needed in NEEDED:
                    self.assertIn(needed, block, f"{path.name}:{number + 1} is missing {needed}")
        self.assertGreater(checked, 0)


if __name__ == "__main__":
    unittest.main()
