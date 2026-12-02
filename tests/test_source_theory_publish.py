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
        self.assertFalse(tt.valid_body(GOOD_FA * 5))  # above the 450-char cap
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
        for needle in ("هیچ نتیجه‌گیری", "تعیین نکن", "حداکثر ۴۰۰", "فرنچایزهای دیگر"):
            self.assertIn(needle, tt.SYSTEM_PROMPT)

    def test_render_post_has_attribution_handle_and_label(self):
        theory = tt.render_post(items()[1], GOOD_FA)
        trivia = tt.render_post(items()[0], GOOD_FA)
        self.assertIn("تئوری", theory)
        self.assertIn("نکته", trivia)
        for text in (theory, trivia):
            self.assertIn("CC BY-SA", text)
            self.assertIn("@poppy_play_time_HV", text)
            self.assertNotIn("http", text)


class WikiTextTests(unittest.TestCase):
    INTRO = "There are multiple theories surrounding the character and why he matters in the game."
    A = ("Firstly, that he is actually the Player. This is partly because he openly expresses concern for the "
         "children and partly because his fate is not made clear.<sup>[1]</sup> He is mentioned in every chapter.")
    B = ("The second theory is the opposite: that he was the Prototype, because of his anger toward the other "
         "employees.<ul><li>This theory was disproven by the documents, which show him writing letters after the "
         "Prototype had been created, and showing care toward his fellow employees and subordinates.</li></ul>")

    def test_theory_texts_nested_items_become_separate_theories(self):
        long_tail = " Filler sentence about the factory. " * 30  # makes the top item exceed the full-text cap
        markup = f"<ul><li>{self.INTRO} Extra words so the own text is long enough to count as an item here.<ul><li>{self.A}</li><li>{self.B}</li></ul>{long_tail}</li></ul>"
        got = wt.theory_texts(markup)
        self.assertTrue(any(t.startswith("Firstly, that he is actually the Player") for t in got))
        self.assertTrue(any("disproven by the documents" in t for t in got))
        self.assertTrue(all("[1]" not in t for t in got))
        self.assertTrue(all(len(t) >= wt.MIN_CHARS for t in got))

    def test_short_parent_is_one_item_with_its_children(self):
        markup = f"<ul><li>{self.B}</li></ul>"
        got = wt.theory_texts(markup)
        self.assertEqual(len(got), 1)
        self.assertIn("disproven by the documents", got[0])

    def test_section_items_reads_theorizing_not_trivia(self):
        sections = {"parse": {"sections": [{"line": "Appearances", "index": "1"},
                                           {"line": "Trivia", "index": "2"},
                                           {"line": "<span>Theorizing</span>", "index": "3"}]}}
        bodies = {"2": {"parse": {"text": {"*": f"<ul><li>{self.A}</li></ul>"}}},
                  "3": {"parse": {"text": {"*": f"<ul><li>{self.A}</li><li>{self.A}</li><li>short</li></ul>"}}}}
        asked = []

        def fake_get(params, timeout=30):
            if params.get("prop") == "sections":
                return 200, sections
            asked.append(params["section"])
            return 200, bodies[params["section"]]
        with mock.patch.object(wt, "_get", fake_get):
            got = wt.section_items("Rich")
        self.assertEqual(asked, ["3"])  # Trivia section is never fetched
        self.assertEqual([g["kind"] for g in got], ["theory"])  # duplicate and short items dropped
        self.assertNotIn("[1]", got[0]["text"])


class LoreKindsTests(unittest.TestCase):
    P1 = "He was built in the toy factory long ago and later became one of the first experiments of the company. " * 2
    P2 = "After the experiment he was moved to the hidden labs where the staff studied his behavior every day. " * 2
    P3 = "Later he escaped during the incident and hid in the vents for many years until the player arrived. " * 2

    def html(self):
        return (f"<h2>History</h2><p>{self.P1}</p><p>{self.P2}</p>"
                f"<h3>Chapter 2: Fly in a Web</h3><p>{self.P3}</p><p>tiny</p>")

    def test_paragraph_chunks_split_on_subheadings(self):
        chunks = wt.paragraph_chunks(self.html())
        self.assertEqual([c[0] for c in chunks], ["", "Chapter 2: Fly in a Web"])
        self.assertTrue(all(len(c[1]) >= wt.MIN_CHUNK for c in chunks))
        self.assertNotIn("tiny", chunks[1][1])

    def test_long_paragraph_run_is_split_into_several_chunks(self):
        para = "A fairly long sentence about the factory and its workers and their daily routines there. " * 8
        chunks = wt.paragraph_chunks("".join(f"<p>{para}</p>" for _ in range(5)))
        self.assertGreaterEqual(len(chunks), 3)
        self.assertTrue(all(len(c[1]) <= wt.MAX_FULL_CHARS for c in chunks))

    def test_section_items_story_plot_and_levels(self):
        sections = {"parse": {"sections": [
            {"line": "History", "index": "3", "level": "2"},
            {"line": "Backstory", "index": "4", "level": "3"},
            {"line": "Plot", "index": "6", "level": "2"},
            {"line": "Walkthrough", "index": "7", "level": "2"}]}}
        asked = []

        def fake_get(params, timeout=30):
            if params.get("prop") == "sections":
                return 200, sections
            asked.append(params["section"])
            return 200, {"parse": {"text": {"*": self.html()}}}
        with mock.patch.object(wt, "_get", fake_get):
            got = wt.section_items("Bunzo Bunny")
        self.assertEqual(asked, ["3", "6"])  # sub-section Backstory and Walkthrough never fetched
        self.assertEqual({g["kind"] for g in got}, {"story", "plot"})
        self.assertTrue(any(g["part"] == "Chapter 2: Fly in a Web" for g in got))

    def test_top_level_backstory_used_only_when_no_history(self):
        sections = {"parse": {"sections": [{"line": "History", "index": "1", "level": "2"},
                                           {"line": "Backstory", "index": "2", "level": "2"}]}}
        asked = []

        def fake_get(params, timeout=30):
            if params.get("prop") == "sections":
                return 200, sections
            asked.append(params["section"])
            return 200, {"parse": {"text": {"*": self.html()}}}
        with mock.patch.object(wt, "_get", fake_get):
            wt.section_items("X")
        self.assertEqual(asked, ["1"])

    def test_load_text_items_mixes_people_and_chapters(self):
        seen = []

        def fake_items(title):
            seen.append(title)
            return [{"title": title, "url": "u", "kind": "story", "text": "t" * 200, "part": ""}]
        with mock.patch.object(wt, "category_titles", lambda limit=60: ["Bunzo Bunny", "Experiments", "DogDay"]), \
                mock.patch.object(wt, "_members", lambda cat, limit=60: (
                    ["DogDay", "Experiment Notes", "Boxy Boo"] if cat == "Experiments"
                    else ["Chapter 1: A Tight Squeeze", "Chapter 2: Fly in a Web", "Chapters", "Fan Chapter"])), \
                mock.patch.object(wt, "section_items", fake_items):
            got = wt.load_text_items("seed", sleep_seconds=0)
        self.assertEqual(len(got), len(set(seen)))
        self.assertIn("Boxy Boo", seen)
        self.assertNotIn("Experiments", seen)
        self.assertNotIn("Experiment Notes", seen)
        self.assertNotIn("Fan Chapter", seen)
        self.assertTrue(any(s.startswith("Chapter 1") for s in seen))

    def test_prompt_and_limits_per_kind(self):
        self.assertIn("تئوری", tt.PROMPTS["theory"])
        self.assertIn("حداکثر ۴۰۰", tt.PROMPTS["theory"])
        self.assertIn("تاریخچهٔ", tt.PROMPTS["story"])
        self.assertIn("خلاصهٔ داستان", tt.PROMPTS["plot"])
        for kind in tt.PROMPTS:
            self.assertIn("تعیین نکن", tt.PROMPTS[kind])
            self.assertIn("فرنچایزهای دیگر", tt.PROMPTS[kind])
        long_fa = GOOD_FA * 5  # 535 chars
        self.assertFalse(tt.valid_body(long_fa, "theory"))
        self.assertTrue(tt.valid_body(long_fa, "story"))
        self.assertFalse(tt.valid_body(GOOD_FA * 7, "plot"))

    def test_write_post_uses_kind_prompt_and_part(self):
        captured = {}

        def fake_chat(config, prompt, timeout=45, system_prompt=None):
            captured.setdefault("prompts", []).append((prompt, system_prompt))
            return GOOD_FA
        item = {"title": "Bunzo Bunny", "url": "u", "kind": "story", "text": "x" * 200, "part": "Chapter 2"}
        with mock.patch.object(tt, "_chat", fake_chat):
            self.assertEqual(tt.write_post(item, KEYS), GOOD_FA)
        prompt, system = captured["prompts"][0]
        self.assertIn("زیربخش: Chapter 2", prompt)
        self.assertEqual(system, tt.STORY_PROMPT)

    def test_render_labels_and_spoiler_tag(self):
        base = {"title": "T", "url": "u", "text": "t", "part": ""}
        story = tt.render_post({**base, "kind": "story"}, GOOD_FA)
        plot = tt.render_post({**base, "kind": "plot"}, GOOD_FA)
        theory = tt.render_post({**base, "kind": "theory"}, GOOD_FA)
        self.assertIn("📖 داستان", story)
        self.assertIn("🎬 خلاصهٔ فصل", plot)
        self.assertIn("⚠️ اسپویلر", story)
        self.assertIn("⚠️ اسپویلر", plot)
        self.assertNotIn("اسپویلر", theory)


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
