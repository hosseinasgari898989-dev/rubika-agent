import unittest

from agent.source import art_publish as ap


class ArtPublishTest(unittest.TestCase):
    def test_caption_with_username(self):
        text = ap.build_caption("hossein829272")
        self.assertIn("🎨 آرت: @hossein829272 \n", text)
        self.assertIn("CHANEL» @poppy_play_time_HV", text)
        self.assertIn("☬ ✯ 𖠋 ✦ ☬", text)
        self.assertNotIn("والپیپر", text)

    def test_caption_without_or_bad_username_is_wallpaper_style(self):
        for value in (None, "", "ab", "bad name", "1abc", "a" * 40):
            text = ap.build_caption(value)
            self.assertTrue(text.startswith("𝔓𝔒𝔓𝔜 𝔓𝔏𝔄𝔜𝔗ℑ𝔐𝔈 ✦ 🖼 والپیپر"))
            self.assertNotIn("آرت:", text)

    def test_gate_and_cap(self):
        self.assertFalse(ap.gate_is_open({}))
        self.assertTrue(ap.gate_is_open({"RUBIKA_AGENT_ART_MAIN_CHANNEL_GATE": "open"}))
        self.assertEqual(ap.daily_cap({}), 10)
        self.assertEqual(ap.daily_cap({"RUBIKA_AGENT_ART_DAILY_CAP": "99"}), 40)
        self.assertEqual(ap.daily_cap({"RUBIKA_AGENT_ART_DAILY_CAP": "x"}), 10)

    def test_closed_gate_does_nothing(self):
        self.assertEqual(ap.run({}), 0)


if __name__ == "__main__":
    unittest.main()
