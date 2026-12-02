import datetime as dt
import os
import unittest
from unittest import mock

from agent.source import theory_publish as tp
from agent.source import theory_text as tt
from agent.source import wiki_text as wt

UTC = dt.timezone.utc
NOW = dt.datetime(2026, 12, 2, 10, 0, tzinfo=UTC)
GOOD_FA = "بعضی از هواداران فکر می‌کنند که این شخصیت در فصل بعدی نقش مهم‌تری خواهد داشت و گذشتهٔ او کم‌کم روشن می‌شود."
KEYS = {"GROQ_API_KEY": "g" * 24, "OPENROUTER_API_KEY": "o" * 24}


def items():
    return [{"title": f"Char{i}", "url": f"https://x/{i}", "kind": "theory" if i % 2 else "trivia",
             "text": f"Fan theory number {i} about the factory and its hidden rooms and workers."} for i in range(6)]


class FakeLedger:
    def __init__(self, ledger=None):
        self.ledger = ledger or {"sent": []}
        self.saved = None

    def load(self):
        return tp.qp.clean_ledger(self.ledger), []

    def save(self, ledger, old, now):
        self.saved = ledger


def env():
    return {tp.GATE_ENV: "open", "RUBIKA_MAIN_CHANNEL_GUID": "c0MAINMAINMAIN", tp.CAP_ENV: "3"}


class TextTests(unittest.TestCase):
    def test_valid_body_rules(self):
        self.assertTrue(tt.valid_body(GOOD_FA))
        self.assertFalse(tt.valid_body("This is an English answer only " * 5))
        self.assertFalse(tt.valid_body(GOOD_FA + " https://evil.example"))
        self.assertFalse(tt.valid_body("کوتاه"))
        self.assertFalse(tt.valid_body(GOOD_FA * 6))
        self.assertFalse(tt.valid_body(GOOD_FA * 4))  # above the 380-char cap
        self.assertFalse(tt.valid_body(GOOD_FA + " @someone"))

    def test_write_post_falls_back_to_second_provider(self):
        calls = []

        def chat(config, prompt):
            calls.append(config.provider)
            return "" if config.provider == "groq" else GOOD_FA
        self.assertEqual(tt.write_post(items()[0], KEYS, chat), GOOD_FA)
        self.assertEqual(calls, ["groq", "openrouter"])

    def test_write_post_fails_closed(self):
        self.assertIsNone(tt.write_post(items()[0], KEYS, lambda c, p: "English only text " * 10))
        self.assertIsNone(tt.write_post(items()[0], {}, lambda c, p: GOOD_FA))

    def test_prompt_forbids_invention(self):
        for needle in ("هیچ جملهٔ اضافه", "تعیین نکن", "حداکثر ۳۰۰"):
            self.assertIn(needle, tt.SYSTEM_PROMPT)

    def test_render_post_has_attribution_handle_and_label(self):
        theory = tt.render_post(items()[1], GOOD_FA)
        trivia = tt.render_post(items()[0], GOOD_FA)
        self.assertIn("تئوری هواداران", theory)
        self.assertIn("نکته", trivia)
        for text in (theory, trivia):
            self.assertIn("CC BY-SA", text)
            self.assertIn("@poppy_play_time_HV", text)
            self.assertNotIn("http", text)


class WikiTextTests(unittest.TestCase):
    def test_section_items_reads_theories_and_trivia_only(self):
        sections = {"parse": {"sections": [{"line": "Appearances", "index": "1"},
                                           {"line": "Trivia", "index": "2"},
                                           {"line": "<span>Theories</span>", "index": "3"}]}}
        long_a = "The Prototype was first seen behind a glass wall in the factory hall.<sup>[1]</sup>"
        long_b = "Some fans believe the mark on the door means the room was sealed long ago."
        bodies = {"2": {"parse": {"text": {"*": f"<ul><li>{long_a}</li><li>short</li></ul>"}}},
                  "3": {"parse": {"text": {"*": f"<ul><li>{long_b}</li><li>{long_b}</li></ul>"}}}}

        def fake_get(params, timeout=30):
            if params.get("prop") == "sections":
                return 200, sections
            return 200, bodies[params["section"]]
        with mock.patch.object(wt, "_get", fake_get):
            got = wt.section_items("Prototype")
        self.assertEqual([g["kind"] for g in got], ["trivia", "theory"])
        self.assertNotIn("[1]", got[0]["text"])
        self.assertEqual(len(got), 2)  # duplicate and too-short bullets dropped


class PublishTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch("agent.brain.test_channel.is_test_channel_guid", lambda v: v == "c0TESTTESTTEST")
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_it(self, ledger=None, writer=None, sender=None, loader=None, environ=None, **kw):
        fake = FakeLedger(ledger)
        sent = []

        def default_sender(text, chat):
            sent.append((text, chat))
            return True
        with mock.patch.dict(os.environ, environ or env(), clear=False):
            report = tp.run(now=NOW, ledger_io=fake, items_loader=loader or (lambda seed: items()),
                            writer=writer or (lambda item: GOOD_FA), sender=sender or default_sender,
                            pause_check=lambda: None, **kw)
        return report, fake, sent

    def test_publishes_one_to_main_and_records_ledger(self):
        report, fake, sent = self.run_it()
        self.assertEqual(report["status"], "sent")
        self.assertEqual(sent[0][1], "c0MAINMAINMAIN")
        self.assertEqual(len(fake.saved["sent"]), 1)

    def test_gate_closed(self):
        e = env(); e[tp.GATE_ENV] = ""
        report, _, sent = self.run_it(environ=e)
        self.assertEqual(report["reason"], "source_theory_gate_closed")
        self.assertFalse(sent)

    def test_cap_gap_and_cooldown(self):
        mk = lambda m: {"k": "x%d" % m, "t": (NOW - dt.timedelta(minutes=m)).isoformat()}
        self.assertEqual(self.run_it(ledger={"sent": [mk(300), mk(200), mk(100)]})[0]["reason"], "daily_cap_reached")
        self.assertEqual(self.run_it(ledger={"sent": [mk(10)]})[0]["reason"], "min_gap_not_elapsed")
        old = (NOW - dt.timedelta(days=5)).isoformat()
        ledger = {"sent": [{"k": tp.item_key(i), "t": old} for i in items()]}
        report, _, sent = self.run_it(ledger=ledger)
        self.assertEqual(report["reason"], "pool_exhausted")
        self.assertFalse(sent)

    def test_ai_unavailable_skips_without_sending(self):
        report, fake, sent = self.run_it(writer=lambda item: None)
        self.assertEqual(report["reason"], "ai_unavailable")
        self.assertTrue(report["ok"])
        self.assertFalse(sent)
        self.assertIsNone(fake.saved)

    def test_at_most_three_ai_attempts(self):
        calls = []
        report, _, _ = self.run_it(writer=lambda item: calls.append(1))
        self.assertEqual(len(calls), 3)
        self.assertEqual(report["reason"], "ai_unavailable")

    def test_rejected_and_uncertain_send(self):
        report, fake, _ = self.run_it(sender=lambda t, c: False)
        self.assertEqual(report["status"], "send_rejected")
        self.assertIsNone(fake.saved)

        def boom(t, c):
            raise RuntimeError("net")
        report, fake, _ = self.run_it(sender=boom)
        self.assertEqual(report["status"], "send_uncertain")
        self.assertFalse(report["ok"])
        self.assertEqual(len(fake.saved["sent"]), 1)

    def test_test_mode_uses_test_channel_and_skips_ledger(self):
        report, fake, sent = self.run_it(environ={"RUBIKA_CHANNEL_GUID": "c0TESTTESTTEST"}, test=True)
        self.assertEqual(report["status"], "sent")
        self.assertEqual(sent[0][1], "c0TESTTESTTEST")
        self.assertIsNone(fake.saved)

    def test_main_destination_must_not_be_test(self):
        e = env(); e["RUBIKA_MAIN_CHANNEL_GUID"] = "c0TESTTESTTEST"
        self.assertEqual(self.run_it(environ=e)[0]["reason"], "main_destination_invalid")

    def test_old_ledger_entries_pruned_on_save(self):
        stale = (NOW - dt.timedelta(days=200)).isoformat()
        report, fake, _ = self.run_it(ledger={"sent": [{"k": "old", "t": stale}]})
        self.assertEqual(len(fake.saved["sent"]), 1)

    def test_cap_env_bounds(self):
        with mock.patch.dict(os.environ, {tp.CAP_ENV: "999"}):
            self.assertEqual(tp.daily_cap(), tp.MAX_CAP)
        with mock.patch.dict(os.environ, {tp.CAP_ENV: "x"}):
            self.assertEqual(tp.daily_cap(), tp.DEFAULT_CAP)


if __name__ == "__main__":
    unittest.main()
