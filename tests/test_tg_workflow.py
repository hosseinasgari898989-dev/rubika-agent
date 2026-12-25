import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class TgWorkflowTest(unittest.TestCase):
    def test_worker_address_is_the_literal_url(self):
        text = (ROOT / ".github" / "workflows" / "tg-song.yml").read_text(encoding="utf-8")
        self.assertIn("AGENT_API_BASE_URL: https://rubika-agent.h98609294.workers.dev\n", text)
        self.assertNotIn("secrets.AGENT_API_BASE_URL", text)

    def test_bot_power_covers_the_workflow(self):
        text = (ROOT / "src" / "bot_power.js").read_text(encoding="utf-8")
        self.assertIn('"tg-song.yml",', text)


if __name__ == "__main__":
    unittest.main()
