import datetime as dt
import os
import unittest
from unittest import mock

from agent.source import quiz_publish as qp

UTC = dt.timezone.utc
NOW = dt.datetime(2026, 12, 2, 10, 0, tzinfo=UTC)


def characters():
    rows = []
    for i, (species, voice, scent) in enumerate([
        ("Bear", "Ann", "Honey"), ("Cat", "Bob", "Fish"), ("Dog", "Cy", "Bone"),
        ("Bird", "Di", "Seed"), ("Fox", "Ed", "Pine"),
    ]):
        rows.append({"title": f"Char{i}", "url": f"https://x/{i}", "fields": {
            "Species": species, "Voiced by": voice, "Scent": scent, "Debut": f"Chapter {i % 3 + 1}"}})
    return rows


class FakeLedger:
    def __init__(self, ledger=None):
        self.ledger = ledger or {"sent": []}
        self.saved = None

    def load(self):
        return qp.clean_ledger(self.ledger), []

    def save(self, ledger, old, now):
        self.saved = ledger


def base_env():
    return {qp.GATE_ENV: "open", "RUBIKA_MAIN_CHANNEL_GUID": "c0MAINMAINMAIN", qp.CAP_ENV: "3"}


class QuizPublishTests(unittest.TestCase):
    def setUp(self):
        # The real pinned TEST guid is a secret hash; use a fake test guid for these unit tests.
        patcher = mock.patch(
            "agent.brain.test_channel.is_test_channel_guid",
            lambda value: value == "c0TESTTESTTEST",
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_it(self, ledger=None, sender=None, loader=None, pause=None, env=None, **kw):
        fake = FakeLedger(ledger)
        sent = []

        def default_sender(draft, chat):
            sent.append((draft, chat))
            return True

        with mock.patch.dict(os.environ, env or base_env(), clear=False):
            report = qp.run(now=NOW, ledger_io=fake, characters_loader=loader or characters,
                            sender=sender or default_sender, pause_check=pause or (lambda: None), **kw)
        return report, fake, sent

    def test_drafts_have_three_distinct_options_and_valid_answer(self):
        drafts = qp.all_drafts(characters(), "seed")
        self.assertGreaterEqual(len(drafts), 10)
        for d in drafts:
            self.assertEqual(len(set(d["options"])), 3)
            self.assertTrue(0 <= d["answer_index"] < 3)

    def test_publishes_one_to_main_and_records_ledger(self):
        report, fake, sent = self.run_it()
        self.assertEqual(report["status"], "sent")
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][1], "c0MAINMAINMAIN")
        self.assertEqual(len(fake.saved["sent"]), 1)

    def test_gate_closed_does_nothing(self):
        env = base_env(); env[qp.GATE_ENV] = ""
        report, fake, sent = self.run_it(env=env)
        self.assertEqual(report["reason"], "source_quiz_gate_closed")
        self.assertFalse(sent)

    def test_paused_blocks_without_failure(self):
        class Paused(Exception):
            code = "publishing_paused"

        def pause():
            raise Paused()
        report, fake, sent = self.run_it(pause=pause)
        self.assertEqual(report["status"], "blocked")
        self.assertTrue(report["ok"])
        self.assertFalse(sent)

    def test_daily_cap_and_gap(self):
        mk = lambda minutes: {"k": "x%d" % minutes, "t": (NOW - dt.timedelta(minutes=minutes)).isoformat()}
        report, _, sent = self.run_it(ledger={"sent": [mk(300), mk(200), mk(100)]})
        self.assertEqual(report["reason"], "daily_cap_reached")
        report, _, sent = self.run_it(ledger={"sent": [mk(10)]})
        self.assertEqual(report["reason"], "min_gap_not_elapsed")
        self.assertFalse(sent)

    def test_cooldown_blocks_repeat_and_exhaustion(self):
        drafts = qp.all_drafts(characters(), NOW.strftime("%Y%m%d%H"))
        old = (NOW - dt.timedelta(days=2)).isoformat()
        ledger = {"sent": [{"k": qp.draft_key(d), "t": old} for d in drafts]}
        report, _, sent = self.run_it(ledger=ledger)
        self.assertEqual(report["reason"], "pool_exhausted")
        self.assertFalse(sent)
        very_old = (NOW - dt.timedelta(days=60)).isoformat()
        ledger = {"sent": [{"k": qp.draft_key(d), "t": very_old} for d in drafts]}
        report, _, sent = self.run_it(ledger=ledger)
        self.assertEqual(report["status"], "sent")

    def test_rejected_send_is_not_recorded(self):
        report, fake, _ = self.run_it(sender=lambda d, c: False)
        self.assertEqual(report["status"], "send_rejected")
        self.assertFalse(report["ok"])
        self.assertIsNone(fake.saved)

    def test_uncertain_send_is_recorded_and_fails(self):
        def boom(d, c):
            raise RuntimeError("net")
        report, fake, _ = self.run_it(sender=boom)
        self.assertEqual(report["status"], "send_uncertain")
        self.assertFalse(report["ok"])
        self.assertEqual(len(fake.saved["sent"]), 1)

    def test_wiki_down_skips(self):
        report, _, sent = self.run_it(loader=lambda: [])
        self.assertEqual(report["reason"], "wiki_unavailable")
        self.assertFalse(sent)

    def test_main_destination_must_not_be_test(self):
        env = base_env(); env["RUBIKA_MAIN_CHANNEL_GUID"] = "c0TESTTESTTEST"
        report, _, sent = self.run_it(env=env)
        self.assertEqual(report["reason"], "main_destination_invalid")
        self.assertFalse(sent)

    def test_test_mode_uses_test_channel_and_skips_ledger(self):
        env = {"RUBIKA_CHANNEL_GUID": "c0TESTTESTTEST", qp.GATE_ENV: ""}
        report, fake, sent = self.run_it(env=env, test=True)
        self.assertEqual(report["status"], "sent")
        self.assertEqual(sent[0][1], "c0TESTTESTTEST")
        self.assertIsNone(fake.saved)

    def test_cap_env_bounds(self):
        with mock.patch.dict(os.environ, {qp.CAP_ENV: "999"}):
            self.assertEqual(qp.daily_cap(), qp.MAX_CAP)
        with mock.patch.dict(os.environ, {qp.CAP_ENV: "abc"}):
            self.assertEqual(qp.daily_cap(), qp.DEFAULT_CAP)


if __name__ == "__main__":
    unittest.main()
