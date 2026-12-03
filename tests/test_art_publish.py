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

    def test_to_png_converts_jpeg_and_webp(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow is not installed")
        import io

        for fmt in ("JPEG", "WEBP", "PNG"):
            buffer = io.BytesIO()
            Image.new("RGB", (64, 48), (200, 30, 90)).save(buffer, fmt)
            png = ap.to_png(buffer.getvalue())
            self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"), fmt)
            self.assertEqual(Image.open(io.BytesIO(png)).size, (64, 48))

    def test_pause_or_unreadable_state_blocks_publishing(self):
        original = ap._get_json
        try:
            for payload in ({"ok": True, "paused": True}, {"ok": False}, {"ok": True, "paused": False, "publishing_paused": True}):
                ap._get_json = lambda env, path, payload=payload: payload
                self.assertFalse(ap.publishing_allowed({}))
            ap._get_json = lambda env, path: {"ok": True, "paused": False}
            self.assertTrue(ap.publishing_allowed({}))

            def boom(env, path):
                raise OSError("network")

            ap._get_json = boom
            self.assertFalse(ap.publishing_allowed({}))
        finally:
            ap._get_json = original

    def test_closed_gate_does_nothing(self):
        self.assertEqual(ap.run({}), 0)


if __name__ == "__main__":
    unittest.main()
