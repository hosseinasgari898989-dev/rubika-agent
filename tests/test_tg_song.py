import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent.source import tg_song as ts
from agent.source.tg_web import TgError

ENV = {"AGENT_API_BASE_URL": "https://w.example", "AGENT_API_TOKEN": "t" * 40, "RUBIKA_TOKEN": "r"}


def msg(mid, buttons=(), audio=False, text="", quote=""):
    return {"id": mid, "buttons": list(buttons), "audio": audio, "text": text, "quote": quote}


class Clock:
    def __init__(self):
        self.now = 0.0

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class AnswerTest(unittest.TestCase):
    def wait(self, scans, mode, query=""):
        clock, clicks = Clock(), []
        steps = list(scans)

        def scan(web, baseline):
            return steps.pop(0) if len(steps) > 1 else steps[0]

        with mock.patch.object(ts, "time", clock), mock.patch.object(ts, "scan", scan), \
                mock.patch.object(ts, "click_button", lambda web, mid, label: clicks.append((mid, label))):
            return ts.wait_answer(None, 0, mode, query), clicks

    def test_control_buttons_are_not_songs(self):
        m = msg(1, ["A — B", "➕ آهنگ های بیشتر", "🔍", "🔍 هنرمند", "🔤 متن ترانه", "🎵 شناسایی موسیقی 🎵", "Song without dash"])
        self.assertEqual(ts.results_of(m), ["A — B", "Song without dash"])
        self.assertTrue(ts.has_more(m))
        self.assertFalse(ts.is_list(msg(2, ["🔍 هنرمند", "🔤 متن ترانه"], audio=True)))

    def test_name_search_returns_a_stable_list(self):
        listed = msg(5, ["A — B", "C — D"], quote="H\nحمید رضا")
        (kind, message), clicks = self.wait([[], [listed]], "name", "حمید رضا")
        self.assertEqual((kind, message["id"], clicks), ("list", 5, []))

    def test_late_answer_of_another_request_is_ignored(self):
        other = msg(5, ["X — Y", "Z — W"], quote="H\nsomebody else")
        with self.assertRaisesRegex(TgError, "TIMEOUT"):
            self.wait([[other]], "name", "حمید رضا")

    def test_link_presses_identify_then_first_result(self):
        video = msg(3, ["🎵 شناسایی موسیقی 🎵", "🔍"], text="source")
        found = msg(4, ["A — B", "C — D"])
        (kind, _), clicks = self.wait([[video], [video, found], [video, found, msg(6, audio=True)]], "link")
        self.assertEqual(kind, "audio")
        self.assertEqual(clicks, [(3, "🎵 شناسایی موسیقی 🎵"), (4, "A — B")])

    def test_bot_text_answers(self):
        for text, code in (("Too many requests", "FLOOD"), ("چیزی پیدا نشد", "NOT_FOUND"), ("خطا رخ داد", "BOT_ERROR"),
                           ("ابتدا عضو کانال شوید", "NEEDS_JOIN"), ("🔍", "TIMEOUT")):
            with self.subTest(text=text), self.assertRaisesRegex(TgError, code):
                self.wait([[msg(2, text=text)]], "link")
        self.assertIsNone(ts.error_code([msg(2, ["Error — X"]), msg(3, text="🔍 my error song", quote="my error song")]))


class PickTest(unittest.TestCase):
    def test_gone_message_is_searched_again_and_missing_title_fails(self):
        item = {"tg_mid": 7, "title": "A — B", "query": "q"}
        clicks = []
        with mock.patch.object(ts, "message_by_id", return_value=None), mock.patch.object(ts.tg, "settled_last_id", return_value=20), \
                mock.patch.object(ts, "click_button", lambda web, mid, label: clicks.append((mid, label))), mock.patch.object(ts, "wait_answer"):
            with mock.patch.object(ts, "ask_name", return_value=("list", msg(15, ["A — B"]), 10)):
                self.assertEqual(ts.pick(None, item), 20)
            with mock.patch.object(ts, "ask_name", return_value=("list", msg(15, ["C — D"]), 10)):
                with self.assertRaisesRegex(TgError, "CHOICE_GONE"):
                    ts.pick(None, item)
        self.assertEqual(clicks, [(15, "A — B")])


class StaleListTest(unittest.TestCase):
    """A list older than a later search is never clicked: it is searched again."""

    def run_step(self, step, item, pages, stale=True):
        clicks, queue = [], list(pages)
        with mock.patch.object(ts, "message_by_id", return_value=msg(7, ["A — B"])), mock.patch.object(ts, "is_stale", return_value=stale), \
                mock.patch.object(ts.tg, "settled_last_id", return_value=20), mock.patch.object(ts, "wait_answer"), \
                mock.patch.object(ts, "time", Clock()), mock.patch.object(ts, "ask_name", return_value=("list", queue.pop(0), 10)) as asked, \
                mock.patch.object(ts, "next_page", side_effect=lambda web, item: queue.pop(0) if queue else None), \
                mock.patch.object(ts, "click_button", lambda web, mid, label: clicks.append((mid, label))):
            return step(None, item), clicks, asked.call_count

    def test_pick_searches_again_and_pages_to_the_title(self):
        item = {"tg_mid": 7, "title": "C — D", "query": "q", "pages": 2}
        _, clicks, asked = self.run_step(ts.pick, item, [msg(30, ["A — B"]), msg(31, ["C — D"])])
        self.assertEqual((clicks, asked), ([(31, "C — D")], 1))

    def test_a_current_list_is_clicked_directly(self):
        item = {"tg_mid": 7, "title": "A — B", "query": "q"}
        _, clicks, asked = self.run_step(ts.pick, item, [msg(30, ["X — Y"])], stale=False)
        self.assertEqual((clicks, asked), ([(7, "A — B")], 0))

    def test_more_on_a_stale_list_searches_again(self):
        item = {"tg_mid": 7, "query": "q", "pages": 2, "choices": ["A — B"]}
        (message, extra), _, asked = self.run_step(ts.more_list, item, [msg(30, ["A — B"]), msg(31, ["E — F"])])
        self.assertEqual((message["id"], extra, asked), (31, {}, 1))
        (message, extra), _, _ = self.run_step(ts.more_list, item, [msg(30, ["A — B"])])
        self.assertEqual((message["id"], extra), (30, {"choices": ["A — B"], "more": False}))


class TitleCheckTest(unittest.TestCase):
    def test_only_a_clear_mismatch_is_rejected(self):
        tags = lambda title, artist="-": {"title": title, "artist": artist}  # noqa: E731
        for info, chosen, expected in (
                (tags("Bloody Mary", "Lady Gaga"), "Bloody Mary — Lady Gaga", True),
                (tags("Blooded"), "Blood — X", True),
                (tags("-"), "Bloody Mary — Lady Gaga", True),
                (tags("Bloody Mary"), "مریم — کسی", True),
                (tags("Shape of You", "Ed Sheeran"), "Bloody Mary — Lady Gaga", False),
                (tags("دل دیوانه", "ويگن"), "دل دیوانه — ویگن", True),
                (tags("گل سنگ", "هایده"), "دریاچه — معین", False)):
            with self.subTest(chosen=chosen, info=info):
                self.assertEqual(ts.same_song(info, chosen), expected)


class DeliverTest(unittest.TestCase):
    def deliver(self, upload=None, send=None, mode=None):
        marks = []
        item = {"id": 9, "chat_id": "g", "reply_mid": "m", "title": "Song — Singer", "upload_mode": mode or {}}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "a.mp3"
            path.write_bytes(b"x" * 10)
            with mock.patch.object(ts, "_mark", lambda env, item, status, **kw: marks.append(status) or {"updated": True}), \
                    mock.patch.object(ts.sd, "_upload_audio", side_effect=upload, return_value="F1"), \
                    mock.patch.object(ts.rubika_route, "get_route", return_value={"bridge": False}), \
                    mock.patch.object(ts, "_rubika", side_effect=send) as rubika, \
                    mock.patch.object(ts.error_log, "report"), \
                    mock.patch.object(ts, "send_link", return_value="link") as link:
                out = ts.deliver(ENV, item, path, {"title": "-", "artist": "-"}, Path(folder))
        return out, marks, rubika, link

    def test_success(self):
        out, marks, rubika, link = self.deliver()
        self.assertEqual((out, marks, rubika.call_count, link.called), ("done", ["sending", "done"], 1, False))

    def test_upload_failure_and_link_mode_send_a_link(self):
        self.assertTrue(self.deliver(upload=RuntimeError("x"))[3].called)
        out, _, rubika, _ = self.deliver(mode={"direct": "link"})
        self.assertEqual((out, rubika.called), ("link", False))

    def test_refused_send_becomes_a_link(self):
        out, marks, rubika, link = self.deliver(send=RuntimeError("refused"))
        self.assertEqual((out, rubika.call_count, link.call_args.kwargs), ("link", 1, {"sending": True}))

    def test_unknown_send_is_never_resent(self):
        out, marks, rubika, link = self.deliver(send=TimeoutError())
        self.assertEqual((out, marks, rubika.call_count, link.called), ("uncertain", ["sending", "uncertain"], 1, False))


class ProbeTest(unittest.TestCase):
    def test_probe_mode_tries_music_only_and_an_ended_job_sends_nothing(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "a.mp3"
            path.write_bytes(b"x")
            item = {"id": 1, "chat_id": "g", "reply_mid": "m", "upload_mode": {"direct": "probe"}}
            with mock.patch.object(ts, "_mark", return_value={"updated": False}), \
                    mock.patch.object(ts.sd, "_upload_audio", return_value="F") as upload, \
                    mock.patch.object(ts.rubika_route, "get_route", return_value={"bridge": False}), \
                    mock.patch.object(ts, "_rubika") as rubika:
                out = ts.deliver(ENV, item, path, {"title": "t", "artist": "a"}, Path(folder))
        self.assertEqual((out, upload.call_args.args[3], rubika.called), ("job_no_longer_running", ("Music",), False))


class RunTest(unittest.TestCase):
    def run_with(self, items, process):
        marks, queue = [], list(items)

        def api(env, path, payload):
            if path == "/api/tg/next":
                return {"item": queue.pop(0) if queue else None}
            if path == "/api/tg/mark":
                marks.append((payload["id"], payload["status"], payload.get("error")))
            return {"ok": True}

        env = dict(ENV, TG_WEB_SESSION="secret")
        with mock.patch.object(ts, "_api", api), mock.patch.object(ts, "publishing_allowed", return_value=True), \
                mock.patch.object(ts, "Web"), mock.patch.object(ts, "unpack_session", return_value={}), \
                mock.patch.object(ts.tg, "open_chat", return_value="#1"), mock.patch.object(ts, "process", side_effect=process), \
                mock.patch.object(ts.time, "sleep"):
            self.assertEqual(ts.run(env), 0)
        self.assertNotIn("TG_WEB_SESSION", env)
        return marks, queue

    def test_one_failure_does_not_stop_the_queue(self):
        marks, _ = self.run_with([{"id": 1}, {"id": 2}], [TgError("TIMEOUT"), "done"])
        self.assertEqual(marks, [(1, "failed", "timeout")])

    def test_the_run_stays_alive_while_someone_is_choosing(self):
        answers = [{"item": {"id": 1}}, {"item": None, "choosing": True}, {"item": {"id": 2}}, {"item": None, "choosing": False}]
        calls, done = [], []

        def api(env, path, payload):
            calls.append(path)
            return answers.pop(0) if path == "/api/tg/next" else {"ok": True}

        with mock.patch.object(ts, "_api", api), mock.patch.object(ts, "publishing_allowed", return_value=True), \
                mock.patch.object(ts, "Web") as web, mock.patch.object(ts, "unpack_session", return_value={}), \
                mock.patch.object(ts.tg, "open_chat", return_value="#1"), \
                mock.patch.object(ts, "process", side_effect=lambda env, web, peer, item, folder: done.append(item["id"])), \
                mock.patch.object(ts.time, "sleep") as sleep:
            ts.run(dict(ENV))
        self.assertEqual((done, answers, web.call_count), ([1, 2], [], 1))
        self.assertIn(mock.call(ts.POLL_SECONDS), sleep.call_args_list)

    def test_an_empty_queue_does_not_poll(self):
        with mock.patch.object(ts, "_api", return_value={"item": None, "choosing": True}) as api, \
                mock.patch.object(ts, "publishing_allowed", return_value=True), mock.patch.object(ts, "Web") as web:
            ts.run(dict(ENV))
        self.assertEqual((api.call_count, web.called), (1, False))

    def test_flood_stops_the_run(self):
        marks, left = self.run_with([{"id": 1}, {"id": 2}], [TgError("FLOOD")])
        self.assertEqual((marks, left), ([(1, "failed", "flood")], [{"id": 2}]))


if __name__ == "__main__":
    unittest.main()
