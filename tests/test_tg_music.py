import base64
import io
import json
import pathlib
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent.source import tg_music as tg  # noqa: E402
from agent.source import tg_web  # noqa: E402

KEY = "ab" * 256


def storage(**extra):
    slot = {"dcId": 2, "userId": "7", "dc2_auth_key": KEY, "phone": "+989000000000",
            "firstName": "Name", "avatarUri": "data:x", **extra}
    return {"account1": json.dumps(slot), "other": "x"}


class SessionTest(unittest.TestCase):
    def test_keeps_only_login_fields(self):
        data = tg_web.unpack_session(tg_web.pack_session(storage()))
        self.assertEqual(list(data), ["account1"])
        self.assertEqual(json.loads(data["account1"]), {"dcId": 2, "userId": "7", "dc2_auth_key": KEY})

    def test_bad_values(self):
        for value, code in (("", "NO_SESSION"), ("%%%", "BAD_SESSION"), (base64.b64encode(b"[]").decode(), "BAD_SESSION")):
            with self.assertRaisesRegex(tg_web.TgError, code):
                tg_web.unpack_session(value)
        for broken in (storage(dc2_auth_key="zz"), storage(dcId=4)):
            with self.assertRaisesRegex(tg_web.TgError, "BAD_SESSION"):
                tg_web.pack_session(broken)


class InputTest(unittest.TestCase):
    def test_accepts_links_and_names(self):
        for good in ("https://vt.tiktok.com/abc/", "https://youtube.com/shorts/x", "Relax Phonk"):
            self.assertEqual(tg.clean_query(good), good)

    def test_rejects_the_rest(self):
        for bad in ("", "/start", "a\nb", "http://youtube.com/x", "https://evil.example/x",
                    "https://youtube.com.evil.example/x", "x" * 101):
            with self.assertRaises(tg.TgError):
                tg.clean_query(bad)

    def test_tags_are_cleaned_for_the_public_log(self):
        self.assertEqual(tg.safe_tag("Song @channel https://t.me/x\n::error::y"), "Song :error:y")
        self.assertEqual(tg.safe_tag(None), "-")


class FakeWeb:
    """Answers the JS probes of wait_for_audio."""

    def __init__(self, replies):
        self.replies, self.clicks = replies, []

    def js(self, code):
        for needle, values in self.replies:
            if needle in code:
                return values.pop(0) if values else False
        return False

    def click(self, expr, button="left", sec=20):
        self.clicks.append(expr)
        return True


class FlowTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(tg.time, "sleep")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_one_button_of_each_kind_is_pressed_once(self):
        web = FakeWeb([("'.Audio'", [False, False, False, True]), ("includes('—')", [True, True, True]),
                       ("/شناسایی/", [True, True, True])])
        self.assertIn(">5)", tg.wait_for_audio(web, 5))
        self.assertEqual(len(web.clicks), 2)

    def test_bot_error(self):
        with self.assertRaisesRegex(tg.TgError, "BOT_ERROR"):
            tg.wait_for_audio(FakeWeb([("too many", [True])]), 1)

    def test_unclear_send_is_not_repeated(self):
        web = mock.Mock()
        web.wait.return_value = False
        with self.assertRaisesRegex(tg.TgError, "UNKNOWN_SEND"):
            tg.send_text(web, "abc")
        self.assertEqual([c.args[0] for c in web.cdp.call_args_list].count("Input.insertText"), 1)

    def test_no_audio_file_is_bad_file(self):
        with tempfile.NamedTemporaryFile() as fh:
            fh.write(b"x" * 100)
            fh.flush()
            with self.assertRaisesRegex(tg.TgError, "BAD_FILE"):
                tg.inspect_audio(fh.name)

    def test_failure_log_has_no_input_or_session(self):
        out = io.StringIO()
        with mock.patch.object(tg, "Web", side_effect=RuntimeError("secret detail")), redirect_stdout(out):
            self.assertEqual(tg.run("https://youtube.com/shorts/private", False, tg_web.pack_session(storage())), 1)
        self.assertEqual(out.getvalue().strip(), "tg_test start FAIL INTERNAL_RUNTIMEERROR")


class WorkflowTest(unittest.TestCase):
    def test_manual_only_and_private(self):
        text = (ROOT / ".github" / "workflows" / "telegram-music-test.yml").read_text(encoding="utf-8")
        for required in ("workflow_dispatch:", "persist-credentials: false", "contents: read"):
            self.assertIn(required, text)
        for forbidden in ("schedule:", "push:", "pull_request", "upload-artifact", "RUBIKA_TOKEN", "inputs.query"):
            self.assertNotIn(forbidden, text)


if __name__ == "__main__":
    unittest.main()
