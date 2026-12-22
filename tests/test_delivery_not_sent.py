import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent.brain import e2e_from_report

from agent.brain.delivery import deliver_with_retry
from agent.brain.rubika_publisher import RubikaPublisher


class FakeBot:
    def __init__(self, fail_upload):
        self.fail_upload = fail_upload
        self.posts = 0

    def get_upload_url(self, kind):
        return "https://upload.example.test/x"

    def upload_media_file(self, url, name, path):
        if self.fail_upload:
            raise ConnectionError("down")
        return "file-1"

    def _post(self, method, payload):
        self.posts += 1
        raise TimeoutError("no receipt")


class NotSentTests(unittest.TestCase):
    def deliver(self, fail_upload):
        bot = FakeBot(fail_upload)
        attempts = []
        env = {
            "RUBIKA_AGENT_TIKTOK_EDIT_QUEUE_PRODUCTION_GATE": "open",
            "RUBIKA_MAIN_CHANNEL_GUID": "c0mainfixture",
        }
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, env):
            media = Path(folder) / "v.mp4"
            media.write_bytes(b"data")
            publisher = RubikaPublisher("token", "c0mainfixture", bot_factory=lambda **kw: bot)
            result = deliver_with_retry(
                item_id="tiktok:1",
                send=lambda: publisher.send_media(media, "video"),
                record_attempt=lambda n, status, code: attempts.append((status, code)),
                delete_local=lambda: None,
                sleeper=lambda s: None,
            )
        return result, attempts, bot.posts

    def test_upload_failure_is_failed_not_uncertain(self):
        result, attempts, posts = self.deliver(True)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error"], "not_sent_ConnectionError")
        self.assertNotIn("uncertain", [status for status, _ in attempts])
        self.assertEqual(posts, 0)

    def test_send_timeout_stays_uncertain_and_is_not_resent(self):
        result, _, posts = self.deliver(False)
        self.assertEqual(result["status"], "uncertain")
        self.assertEqual(posts, 1)


    def test_not_sent_media_is_not_archived(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(
            e2e_from_report, "preserve_failed_media"
        ) as preserve:
            original = Path(folder) / "v.mp4"
            original.write_bytes(b"data")
            result = e2e_from_report._preserve_failed_tiktok_original(
                object(), object(), original, "tiktok:1", "caption",
                {"status": "failed", "error": "not_sent_ConnectionError"},
            )
        preserve.assert_not_called()
        self.assertEqual(result["reason"], "not_sent_kept_in_queue")


if __name__ == "__main__":
    unittest.main()
