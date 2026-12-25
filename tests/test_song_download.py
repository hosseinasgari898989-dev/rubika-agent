import contextlib
import io
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent.source import song_download as sd  # noqa: E402

SECRET = "SECRET_RUBIKA_TOKEN_123"
ENV = {"AGENT_API_BASE_URL": "https://w.example", "AGENT_API_TOKEN": "a" * 40, "RUBIKA_TOKEN": SECRET}
ITEM_LINK = {"id": 7, "kind": "link", "url": "https://www.instagram.com/reel/AAA/", "chat_id": "g1", "reply_mid": "55"}
ITEM_FILE = {"id": 8, "kind": "file", "file_id": "F1", "file_name": "clip.mp4", "file_size": 1000, "chat_id": "g1", "reply_mid": "56"}
HEADER = "𝔓𝔒𝔓𝔜 𝔓𝔏𝔄𝔜𝔗ℑ𝔐𝔈 ✦ 🎧 آهنگ" + chr(10) + "✫───୨୧───✫" + chr(10)
FOOTER = "♡ 〇 ⎙ ➣  ˡⁱᵏᵉ ᶜᵒᵐᵐᵉⁿᵗ ˢᵃᵛᵉ ˢʰᵃʳᵉ"
WARNING = "⚠️ نسخهٔ کامل پیدا نشد؛ این فقط پیش‌نمایش ۳۰ ثانیه‌ای است."


class Harness:
    """Fakes for _api / _rubika / _upload / find_song; records every call."""

    def __init__(self, items=(), result=None, sending_updated=True, rubika_fail=(), upload_fail=False, send_fail=False, progress_fail=False):
        self.items = list(items)
        self.result = result
        self.sending_updated = sending_updated
        self.rubika_fail = set(rubika_fail)
        self.upload_fail = upload_fail
        self.send_fail = send_fail
        self.progress_fail = progress_fail
        self.api_calls, self.rubika_calls, self.uploads, self.finder_calls = [], [], [], []
        self.tmp = tempfile.TemporaryDirectory()
        self.audio = Path(self.tmp.name) / "out.mp3"
        self.audio.write_bytes(b"ID3AUDIO")

    def default_result(self, **kw):
        base = {"ok": True, "title": "Song T", "artist": "Artist A", "link": "https://sc.example/a/t", "audio_path": str(self.audio), "seconds": 200, "full": True, "source": "soundcloud", "identified_by": "shazam"}
        base.update(kw)
        return base

    def api(self, env, path, payload):
        self.api_calls.append((path, dict(payload)))
        if path == "/api/song/next":
            return {"ok": True, "item": self.items.pop(0) if self.items else None}
        if path == "/api/song/progress":
            if self.progress_fail:
                raise RuntimeError("boom " + SECRET)
            return {"ok": True, "updated": True}
        if path == "/api/song/mark":
            if payload.get("status") == "sending":
                return {"ok": True, "updated": self.sending_updated}
            return {"ok": True, "updated": True}
        raise AssertionError(path)

    def rubika(self, token, method, payload):
        self.rubika_calls.append((method, dict(payload)))
        if method == "requestSendFile":
            if payload["type"] in self.rubika_fail:
                raise RuntimeError("bad " + SECRET)
            return {"upload_url": "https://up.example/" + payload["type"]}
        if method == "getFile":
            return {"download_url": "https://dl.example/f"}
        if method == "sendFile":
            if self.send_fail:
                raise TimeoutError("send failed " + SECRET)  # unknown result
            return {"message_id": "m1"}
        raise AssertionError(method)

    def upload(self, url, body, filename):
        self.uploads.append((url, body, filename))
        if self.upload_fail:
            raise RuntimeError("up " + SECRET)
        return "FILE_ID_1"

    def find_song(self, source, workdir, progress, env, *a, **k):
        self.finder_calls.append(source)
        progress("acquire")
        progress("recognize", "1/4")
        return self.result if self.result is not None else self.default_result()

    def fetch(self, url, dest, limit=sd.MAX_FILE):
        Path(dest).write_bytes(b"VIDEO")
        self.fetched = (url, dest)

    def marks(self):
        return [p for path, p in self.api_calls if path == "/api/song/mark"]

    def run(self, env=None, allowed=True):
        out = io.StringIO()
        with contextlib.ExitStack() as st:
            st.enter_context(mock.patch.object(sd, "_api", self.api))
            st.enter_context(mock.patch.object(sd, "_rubika", self.rubika))
            st.enter_context(mock.patch.object(sd, "_upload", self.upload))
            st.enter_context(mock.patch.object(sd, "_fetch_file", self.fetch))
            st.enter_context(mock.patch.object(sd, "publishing_allowed", lambda e: allowed))
            st.enter_context(mock.patch.object(sd.song_finder, "find_song", self.find_song))
            st.enter_context(contextlib.redirect_stdout(out))
            code = sd.run(dict(ENV if env is None else env))
        self.out = out.getvalue()
        self.tmp.cleanup()
        return code


class RunTests(unittest.TestCase):
    def test_missing_env(self):
        for name in ("AGENT_API_BASE_URL", "AGENT_API_TOKEN", "RUBIKA_TOKEN"):
            h = Harness()
            env = dict(ENV)
            env.pop(name)
            self.assertEqual(h.run(env), 1)
            self.assertEqual(h.out.strip(), "song_missing_" + name.lower())
            self.assertEqual(h.api_calls, [])

    def test_paused_or_unknown(self):
        h = Harness(items=[ITEM_LINK])
        self.assertEqual(h.run(allowed=False), 0)
        self.assertEqual(h.out.strip(), "song_paused_or_unknown")
        self.assertEqual(h.api_calls, [])
        h = Harness(items=[ITEM_LINK])
        with mock.patch.object(sd, "publishing_allowed", side_effect=RuntimeError("x")), mock.patch.object(sd, "_api", h.api):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(sd.run(dict(ENV)), 0)
        self.assertIn("song_paused_or_unknown", out.getvalue())
        self.assertEqual(h.api_calls, [])

    def test_empty_queue(self):
        h = Harness()
        self.assertEqual(h.run(), 0)
        self.assertEqual(h.out.strip(), "song_queue_empty")
        self.assertEqual([p for p, _ in h.api_calls], ["/api/song/next"])

    def test_link_source_full_flow(self):
        h = Harness(items=[ITEM_LINK])
        self.assertEqual(h.run(), 0)
        self.assertEqual(h.finder_calls, [{"kind": "link", "url": ITEM_LINK["url"]}])
        marks = h.marks()
        self.assertEqual([m["status"] for m in marks], ["sending", "done"])
        done = marks[1]
        self.assertEqual(done["id"], 7)
        self.assertEqual(done["file_id"], "FILE_ID_1")
        self.assertEqual(done["no_cache"], False)
        self.assertTrue(re.fullmatch(r"song:[a-z0-9]{6,40}", done["song_key"]))
        self.assertEqual(done["caption"], sd.build_caption(h.default_result()))
        send = [c for c in h.rubika_calls if c[0] == "sendFile"]
        text, parts = sd.display_caption(done["caption"])
        self.assertEqual(send, [("sendFile", {"chat_id": "g1", "file_id": "FILE_ID_1", "text": text, "metadata": {"meta_data_parts": parts}, "reply_to_message_id": "55"})])
        self.assertEqual(h.uploads[0][1], b"ID3AUDIO")
        self.assertTrue(h.uploads[0][2].endswith(".mp3"))
        self.assertIn("song_job 7 done", h.out)
        self.assertEqual([p for p, _ in h.api_calls if p == "/api/song/progress"].count("/api/song/progress"), 2)

    def test_file_source(self):
        h = Harness(items=[ITEM_FILE])
        self.assertEqual(h.run(), 0)
        self.assertEqual(h.rubika_calls[0], ("getFile", {"file_id": "F1"}))
        self.assertEqual(h.fetched[0], "https://dl.example/f")
        src = h.finder_calls[0]
        self.assertEqual(src["kind"], "file")
        self.assertTrue(src["path"].endswith("input.mp4"))
        self.assertEqual(h.marks()[-1]["status"], "done")

    def test_file_source_rejections(self):
        big = dict(ITEM_FILE, file_size=sd.MAX_FILE + 1)
        h = Harness(items=[big])
        h.run()
        self.assertEqual(h.marks(), [{"id": 8, "status": "failed", "error": "file_too_large"}])
        self.assertEqual(h.finder_calls, [])
        h = Harness(items=[ITEM_FILE])
        h.rubika = lambda token, method, payload: {"download_url": "http://insecure.example/f"}
        h.run()
        self.assertEqual(h.marks(), [{"id": 8, "status": "failed", "error": "input_failed"}])
        self.assertEqual(h.finder_calls, [])

    def test_upload_type_music_then_file_fallback(self):
        h = Harness(items=[ITEM_LINK])
        h.run()
        self.assertEqual([c[1]["type"] for c in h.rubika_calls if c[0] == "requestSendFile"], ["Music"])
        h = Harness(items=[ITEM_LINK], rubika_fail={"Music"})
        h.run()
        self.assertEqual([c[1]["type"] for c in h.rubika_calls if c[0] == "requestSendFile"], ["Music", "File"])
        self.assertEqual(h.uploads[0][0], "https://up.example/File")
        self.assertEqual(h.marks()[-1]["status"], "done")
        h = Harness(items=[ITEM_LINK], rubika_fail={"Music", "File"})
        h.run()
        # both upload types failed: the link fallback (no MEGA account in this env, so it reports link_failed)
        self.assertEqual([m["status"] for m in h.marks()], ["sending", "link_failed"])
        self.assertEqual(h.marks()[-1]["reason"], "upload_failed")
        self.assertEqual(h.marks()[-1]["upload_failed"], True)
        self.assertEqual([c for c in h.rubika_calls if c[0] == "sendFile"], [])

    def test_expired_job_posts_nothing(self):
        h = Harness(items=[ITEM_LINK], sending_updated=False)
        h.run()
        self.assertEqual([c for c in h.rubika_calls if c[0] == "sendFile"], [])
        self.assertEqual([m["status"] for m in h.marks()], ["sending"])
        self.assertIn("job_no_longer_running", h.out)

    def test_send_failure_marks_uncertain_without_retry(self):
        h = Harness(items=[ITEM_LINK], send_fail=True)
        h.run()
        self.assertEqual(len([c for c in h.rubika_calls if c[0] == "sendFile"]), 1)
        self.assertEqual([m["status"] for m in h.marks()], ["sending", "uncertain"])
        self.assertIn("song_job 7 uncertain", h.out)

    def test_done_mark_failure_after_send_is_reported_not_raised(self):
        h = Harness(items=[ITEM_LINK])
        original = h.api

        def api(env, path, payload):
            if path == "/api/song/mark" and payload.get("status") == "done":
                raise RuntimeError("down " + SECRET)
            return original(env, path, payload)
        h.api = api
        self.assertEqual(h.run(), 0)
        self.assertIn("song_job 7 sent_mark_failed", h.out)
        self.assertNotIn(SECRET, h.out)

    def test_finder_failures_are_marked(self):
        for err, expected in (("not_recognized", "not_recognized"), ("song_not_found", "song_not_found"), ("Weird Code!", "download_failed"), (None, "download_failed")):
            h = Harness(items=[ITEM_LINK], result={"ok": False, "error": err})
            h.run()
            self.assertEqual(h.marks(), [{"id": 7, "status": "failed", "error": expected}])
            self.assertEqual(h.uploads, [])
        h = Harness(items=[ITEM_LINK])
        h.find_song = mock.Mock(side_effect=RuntimeError("explode " + SECRET))
        h.run()
        self.assertEqual(h.marks(), [{"id": 7, "status": "failed", "error": "download_failed"}])
        self.assertNotIn(SECRET, h.out)

    def test_progress_errors_are_ignored(self):
        h = Harness(items=[ITEM_LINK], progress_fail=True)
        self.assertEqual(h.run(), 0)
        self.assertEqual(h.marks()[-1]["status"], "done")
        self.assertNotIn(SECRET, h.out)

    def test_progress_detail_is_clipped(self):
        h = Harness()
        with mock.patch.object(sd, "_api", h.api):
            sd._make_progress(dict(ENV), 3)("identified", "x" * 200)
        self.assertEqual(h.api_calls[0][1]["detail"], "x" * 80)

    def test_max_three_jobs(self):
        h = Harness(items=[dict(ITEM_LINK, id=i) for i in range(1, 6)])
        h.run()
        self.assertEqual(len(h.finder_calls), 3)
        self.assertEqual(len(h.items), 2)

    def test_time_budget(self):
        h = Harness(items=[ITEM_LINK, dict(ITEM_LINK, id=9)])
        with mock.patch.object(sd.time, "monotonic", side_effect=[0, 1, 5000, 5000]):
            h.run()
        self.assertEqual(len(h.finder_calls), 1)

    def test_next_api_error_is_reported_without_details(self):
        h = Harness()
        h.api = mock.Mock(side_effect=RuntimeError("down " + SECRET))
        self.assertEqual(h.run(), 1)
        self.assertEqual(h.out.strip(), "song_api_error")

    def test_not_found_sends_name_only(self):
        h = Harness(items=[ITEM_LINK])
        original = h.rubika

        def rubika(token, method, payload):
            if method == "sendMessage":
                h.rubika_calls.append((method, dict(payload)))
                return {"message_id": "m2"}
            return original(token, method, payload)

        def finder(source, workdir, progress, env, *a, **k):
            progress("identified", "Artist A - Song T")
            return {"ok": False, "error": "song_not_found"}

        h.rubika, h.find_song = rubika, finder
        self.assertEqual(h.run(), 0)
        self.assertEqual([m["status"] for m in h.marks()], ["failed"])
        sent = [c for c in h.rubika_calls if c[0] == "sendMessage"]
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][1]["chat_id"], "g1")
        self.assertEqual(sent[0][1]["reply_to_message_id"], "55")
        self.assertIn("🎵 Artist A - Song T", sent[0][1]["text"])
        self.assertNotIn(SECRET, h.out)

    def test_no_name_message_without_identification(self):
        h = Harness(items=[ITEM_LINK], result={"ok": False, "error": "song_not_found"})
        h.run()
        self.assertEqual([c for c in h.rubika_calls if c[0] == "sendMessage"], [])

    def test_no_secrets_printed(self):
        for kwargs in ({}, {"send_fail": True}, {"upload_fail": True}, {"progress_fail": True}, {"rubika_fail": {"Music", "File"}}):
            h = Harness(items=[ITEM_LINK], **kwargs)
            h.run()
            self.assertNotIn(SECRET, h.out)
            self.assertNotIn(ENV["AGENT_API_TOKEN"], h.out)
            self.assertTrue(all(re.fullmatch(r"[a-z_0-9 ]+", line) for line in h.out.strip().splitlines()), h.out)


class CaptionTests(unittest.TestCase):
    base = {"title": "Song T", "artist": "Artist A", "link": "https://sc.example/a/t", "full": True}

    def test_exact_full_with_link(self):
        expected = HEADER + "🎵 Song T" + chr(10) + "🎤 Artist A" + chr(10) + "🔗 https://sc.example/a/t" + chr(10) + FOOTER
        self.assertEqual(sd.build_caption(self.base), expected)

    def test_without_link(self):
        expected = HEADER + "🎵 Song T" + chr(10) + "🎤 Artist A" + chr(10) + FOOTER
        self.assertEqual(sd.build_caption(dict(self.base, link="")), expected)
        self.assertEqual(sd.build_caption({k: v for k, v in self.base.items() if k != "link"}), expected)

    def test_preview_warning_before_link(self):
        expected = HEADER + "🎵 Song T" + chr(10) + "🎤 Artist A" + chr(10) + WARNING + chr(10) + "🔗 https://sc.example/a/t" + chr(10) + FOOTER
        self.assertEqual(sd.build_caption(dict(self.base, full=False)), expected)
        expected = HEADER + "🎵 Song T" + chr(10) + "🎤 Artist A" + chr(10) + WARNING + chr(10) + FOOTER
        self.assertEqual(sd.build_caption(dict(self.base, full=False, link="")), expected)

    def test_limits_and_cleanup(self):
        cap = sd.build_caption({"title": "T" * 5000, "artist": "A" * 5000, "link": "https://x/" + "l" * 3000, "full": False})
        self.assertLessEqual(len(cap), 1000)
        self.assertNotIn("🔗", cap)
        self.assertIn(WARNING, cap)
        cap = sd.build_caption(dict(self.base, title="Line1" + chr(10) + "Line2" + chr(0) + " " + chr(0x2028) + "x"))
        self.assertIn("🎵 Line1 Line2 x" + chr(10), cap)


class SongKeyTests(unittest.TestCase):
    def test_stable_and_normalized(self):
        a = sd.song_key({"artist": "The Weeknd", "title": "Blinding Lights"})
        self.assertEqual(a, sd.song_key({"artist": "the  weeknd!", "title": "BLINDING lights."}))
        self.assertEqual(a, sd.song_key({"artist": "The Weeknd", "title": "Blinding Lights", "link": "x", "full": False}))
        self.assertRegex(a, r"^song:[a-z0-9]{24}$")
        self.assertNotEqual(a, sd.song_key({"artist": "The Weeknd", "title": "Starboy"}))
        self.assertNotEqual(sd.song_key({"artist": "ab", "title": "c"}), sd.song_key({"artist": "a", "title": "bc"}))

    def test_persian_and_empty(self):
        self.assertRegex(sd.song_key({"artist": "محسن چاوشی", "title": "ابراهیم"}), r"^song:[a-z0-9]{24}$")
        self.assertIsNone(sd.song_key({"artist": "!!!", "title": "…"}))
        self.assertIsNone(sd.song_key({}))

    def test_no_cache_flag_for_previews(self):
        for full, expected in ((True, False), (False, True)):
            h = Harness(items=[ITEM_LINK])
            h.result = h.default_result(full=full)
            h.run()
            self.assertEqual(h.marks()[-1]["no_cache"], expected)

    def test_done_omits_song_key_when_unkeyable(self):
        h = Harness(items=[ITEM_LINK])
        h.result = h.default_result(title="…", artist="!")
        h.run()
        self.assertNotIn("song_key", h.marks()[-1])


if __name__ == "__main__":
    unittest.main()
