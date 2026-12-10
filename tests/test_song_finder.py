import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock
from urllib.parse import urlparse

from agent.source import song_finder as sf

MAX = 50 * 1024 * 1024
TIKTOK = "https://vm.tiktok.com/ZSabc123/"
SHZ = "https://www.shazam.com/track/1"
DZ_LINK = "https://www.deezer.com/track/1"
TOKEN = "SECRETTOKEN"
COOKIES = "# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\tSID\t" + TOKEN
BL = {"title": "Blinding Lights", "artist": "The Weeknd", "url": SHZ}
NONE = {"title": None, "artist": None, "url": None}
SHORTS = "https://www.youtube.com/shorts/abcdefghijk"


def dz(title, artist, link=DZ_LINK, preview="https://cdn.example/p.mp3"):
    return {"title": title, "artist": {"name": artist}, "link": link, "duration": 200, "preview": preview}


def ent(title, uploader, dur, url, media=None):
    entry = {"title": title, "uploader": uploader, "duration": dur, "url": url}
    if media:
        entry["url"], entry["webpage_url"] = media, url
    return entry


class FakeRunner:
    def __init__(self, meta=None, shazam=None, sc=None, yt=None, drm=(), sizes=None, no_ffmpeg=False, list_rc=0):
        self.meta, self.shazam = meta, list(shazam or [])
        self.sc, self.yt = sc or [], yt or []
        self.drm, self.sizes, self.no_ffmpeg, self.list_rc = set(drm), sizes or {}, no_ffmpeg, list_rc
        self.calls, self.downloads, self.prefixes, self.cookies = [], [], [], []
        self.shazam_calls = self.src_downloads = 0

    @staticmethod
    def cp(args, rc=0, out="", err=""):
        return subprocess.CompletedProcess(args, rc, out, err)

    def __call__(self, args, **kw):
        self.calls.append(list(args))
        assert isinstance(args, list) and not kw.get("shell") and 0 < kw.get("timeout", 0) <= 180
        if args[0] == "ffmpeg":
            if self.no_ffmpeg:
                raise FileNotFoundError("ffmpeg")
            if "-version" not in args and "-codec:a" not in args:
                with open(args[-1], "wb") as f:
                    f.write(b"\0" * 6000)
            return self.cp(args)
        if args[1] == "-c":
            self.shazam_calls += 1
            res = self.shazam.pop(0) if self.shazam else NONE
            return self.cp(args, 0, "noise line\n" + json.dumps(res) + "\n")
        assert args[1:3] == ["-m", "yt_dlp"]
        if "--cookies" in args:
            p = args[args.index("--cookies") + 1]
            with open(p, encoding="utf-8") as f:
                self.cookies.append((p, f.read()))
        last = args[-1]
        if "-J" in args:
            if last.startswith(("scsearch", "ytsearch")):
                self.prefixes.append(last.split(":")[0])
                return self.cp(args, self.list_rc, json.dumps({"entries": self.sc if last.startswith("scsearch") else self.yt}))
            if self.meta is None:
                return self.cp(args, 1, "", "ERROR login")
            return self.cp(args, 0, json.dumps(self.meta))
        audio = "-x" in args
        if audio:
            self.downloads.append(last)
        else:
            self.src_downloads += 1
        if last in self.drm:
            return self.cp(args, 1, "", "ERROR: DRM protected")
        path = args[args.index("-o") + 1].replace("%%", "%").replace("%(ext)s", "mp3" if audio else "m4a")
        with open(path, "wb") as f:
            f.write(b"\0" * 2000)
            f.truncate(self.sizes.get(last, 2000))
        return self.cp(args)


class Resp:
    def __init__(self, status=200, js=None, content=b""):
        self.status_code, self._js, self.content = status, js, content

    def json(self):
        return self._js


class FakeSession:
    def __init__(self, deezer=(), status=200, exc=False, preview=b"ID3" + b"\0" * 3000):
        self.deezer, self.status, self.exc, self.preview = list(deezer), status, exc, preview
        self.calls = []

    def get(self, url, params=None, timeout=None, **kw):
        self.calls.append(url)
        if urlparse(url).hostname == "api.deezer.com":
            if self.exc:
                raise RuntimeError("down")
            return Resp(self.status, {"data": self.deezer})
        return Resp(200, None, self.preview)


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.work = os.path.join(t.name, "work")
        os.makedirs(self.work)
        self.inp = os.path.join(t.name, "in.mp4")
        with open(self.inp, "wb") as f:
            f.write(b"x" * 100)
        self.events = []

    def prog(self, stage, detail=""):
        self.events.append((stage, detail))

    def go(self, runner, session=None, source="default", env=None, progress="default"):
        src = {"kind": "file", "path": self.inp} if source == "default" else source
        return sf.find_song(src, self.work,
                            self.prog if progress == "default" else progress, env or {},
                            runner=runner, session=session or FakeSession())

    def stages(self):
        return [s for s, _ in self.events]

    def details(self, stage):
        return [d for s, d in self.events if s == stage]


GOOD_SC = [ent("The Weeknd - Blinding Lights", "The Weeknd", 200, "https://sc.example/ok")]
BL_DZ = [dz("Blinding Lights", "The Weeknd")]


class TestValidation(Base):
    def test_invalid_sources(self):
        cases = [None, "x", {}, {"kind": "link"}, {"kind": "file"}, {"kind": "zip", "path": self.inp},
                 {"kind": "link", "url": "http://www.tiktok.com/x"},
                 {"kind": "link", "url": "https://evil.com/instagram.com"},
                 {"kind": "link", "url": "https://tiktok.com.evil.com/x"},
                 {"kind": "link", "url": "https://eviltiktok.com/x"},
                 {"kind": "link", "url": "https://youtube.com/watch?v=1"},
                 {"kind": "link", "url": "https://u:p@tiktok.com/x"},
                 {"kind": "file", "path": "/nonexistent/file.mp3"}]
        for c in cases:
            r = FakeRunner()
            self.assertEqual(self.go(r, source=c), {"ok": False, "error": "invalid_source"}, c)
            self.assertEqual(r.calls, [])

    def test_valid_hosts(self):
        for u in ["https://www.instagram.com/reel/a/", "https://instagram.com/p/x", "https://m.instagram.com/x",
                  "https://vm.tiktok.com/x", "https://vt.tiktok.com/x", "https://www.tiktok.com/@a/video/1"]:
            self.assertTrue(sf._valid_link(u), u)


    def test_youtube_shorts_only(self):
        for u in ["https://www.youtube.com/shorts/abcdefghijk", "https://youtube.com/shorts/abcdefghijk",
                  "https://m.youtube.com/shorts/abcdefghijk/", "https://www.youtube.com/shorts/abcdefghijk?si=x"]:
            self.assertTrue(sf._valid_link(u), u)
        for u in ["https://www.youtube.com/watch?v=abcdefghijk", "https://youtu.be/abcdefghijk",
                  "https://www.youtube.com/embed/abcdefghijk", "https://music.youtube.com/shorts/abcdefghijk",
                  "https://www.youtube.com/shorts/short", "https://www.youtube.com/shorts/abcdefghijk/extra",
                  "https://www.youtube.com.evil.com/shorts/abcdefghijk", "http://www.youtube.com/shorts/abcdefghijk",
                  "https://u:p@www.youtube.com/shorts/abcdefghijk",
                  "https://www.youtube.com/shorts//abcdefghijk",
                  "https://www.youtube.com//shorts/abcdefghijk",
                  "https://www.youtube.com/shorts/abcdefghijk//"]:
            self.assertFalse(sf._valid_link(u), u)


class TestIdentify(Base):
    def test_tiktok_metadata_shortcut(self):
        r = FakeRunner(meta={"track": "Blinding Lights", "artist": "The Weeknd"}, sc=GOOD_SC)
        res = self.go(r, FakeSession(BL_DZ), source={"kind": "link", "url": TIKTOK})
        self.assertTrue(res["ok"])
        self.assertEqual((res["identified_by"], res["link"]), ("metadata", DZ_LINK))
        self.assertEqual((r.shazam_calls, r.src_downloads), (0, 0))
        self.assertEqual(self.stages(), ["acquire", "identified", "search", "download", "tag", "ready"])

    def test_artists_list_metadata(self):
        r = FakeRunner(meta={"track": "Blinding Lights", "artists": ["The Weeknd", "X"]}, sc=GOOD_SC)
        res = self.go(r, FakeSession(BL_DZ), source={"kind": "link", "url": TIKTOK})
        self.assertEqual(res["identified_by"], "metadata")

    def test_original_sound_ignored(self):
        r = FakeRunner(meta={"track": "original sound - dj", "artist": "Original Audio x"},
                       shazam=[BL], sc=GOOD_SC)
        res = self.go(r, FakeSession(BL_DZ), source={"kind": "link", "url": TIKTOK})
        self.assertEqual(res["identified_by"], "shazam")
        self.assertEqual((r.shazam_calls, r.src_downloads), (1, 1))

    def test_shazam_second_attempt(self):
        r = FakeRunner(shazam=[NONE, BL], sc=GOOD_SC)
        res = self.go(r, FakeSession(BL_DZ))
        self.assertTrue(res["ok"])
        self.assertEqual(res["link"], SHZ)
        self.assertEqual(self.details("recognize"), ["1/4", "2/4"])
        starts = [c[c.index("-ss") + 1] for c in r.calls if c[0] == "ffmpeg" and "-ss" in c]
        self.assertEqual(starts, ["0", "20"])

    def test_not_recognized(self):
        r = FakeRunner(sc=GOOD_SC)
        self.assertEqual(self.go(r), {"ok": False, "error": "not_recognized"})
        self.assertEqual(self.details("recognize"), ["1/4", "2/4", "3/4", "4/4"])
        self.assertNotIn("search", self.stages())

    def test_deezer_canonicalization(self):
        shz = [{"title": "blinding lights", "artist": "weeknd", "url": SHZ}]
        dzr = [dz("Starboy", "The Weeknd", "https://d/1"), dz("Blinding Lights", "The Weeknd", "https://d/2")]
        res = self.go(FakeRunner(shazam=shz, sc=GOOD_SC), FakeSession(dzr))
        self.assertEqual((res["title"], res["artist"]), ("Blinding Lights", "The Weeknd"))
        self.assertEqual(os.path.basename(res["audio_path"]), "The Weeknd - Blinding Lights.mp3")

    def test_deezer_failure_keeps_strings(self):
        for sess in (FakeSession(exc=True), FakeSession(status=500), FakeSession([dz("Zzz Qqq", "Nobody")])):
            self.events = []
            shz = [{"title": "Blinding Lights", "artist": "The Weeknd", "url": SHZ}]
            res = self.go(FakeRunner(shazam=shz, sc=GOOD_SC), sess)
            self.assertTrue(res["ok"])
            self.assertEqual((res["title"], res["artist"], res["link"]), ("Blinding Lights", "The Weeknd", SHZ))

    def test_metadata_with_deezer_failure_has_empty_link(self):
        r = FakeRunner(meta={"track": "Blinding Lights", "artist": "The Weeknd"}, sc=GOOD_SC)
        res = self.go(r, FakeSession(exc=True), source={"kind": "link", "url": TIKTOK})
        self.assertEqual(res["link"], "")


    def test_shorts_acquire_uses_node_runtime_and_cookies(self):
        r = FakeRunner(meta={"track": "Blinding Lights", "artist": "The Weeknd"}, sc=GOOD_SC)
        res = self.go(r, FakeSession(BL_DZ), source={"kind": "link", "url": SHORTS}, env={"YT_COOKIES": COOKIES})
        self.assertTrue(res["ok"])
        self.assertEqual(res["identified_by"], "metadata")
        acquire = [c for c in r.calls if c[-1] == SHORTS]
        self.assertEqual(len(acquire), 1)
        self.assertEqual(acquire[0][acquire[0].index("--js-runtimes") + 1], "node")
        self.assertIn("--cookies", acquire[0])
        self.assertEqual([content for _, content in r.cookies], [COOKIES])
        self.assertFalse(os.path.exists(r.cookies[0][0]))

    def test_shorts_acquire_without_cookies_and_tiktok_unchanged(self):
        r = FakeRunner(meta={"track": "Blinding Lights", "artist": "The Weeknd"}, sc=GOOD_SC)
        self.assertTrue(self.go(r, FakeSession(BL_DZ), source={"kind": "link", "url": SHORTS}, env={})["ok"])
        call = [c for c in r.calls if c[-1] == SHORTS][0]
        self.assertEqual(call[call.index("--js-runtimes") + 1], "node")
        self.assertNotIn("--cookies", call)
        self.events = []
        r = FakeRunner(meta={"track": "Blinding Lights", "artist": "The Weeknd"}, sc=GOOD_SC)
        self.assertTrue(self.go(r, FakeSession(BL_DZ), source={"kind": "link", "url": TIKTOK}, env={"YT_COOKIES": COOKIES})["ok"])
        call = [c for c in r.calls if c[-1] == TIKTOK][0]
        self.assertNotIn("--js-runtime", " ".join(call))
        self.assertNotIn("--cookies", call)


class TestSearch(Base):
    def test_soundcloud_ranking(self):
        sc = [ent("The Weeknd - Blinding Lights (slowed + reverb)", "x", 200, "https://sc/slow"),
              ent("Blinding Lights cover by Y", "y", 200, "https://sc/cover"),
              ent("The Weeknd - Blinding Lights (Remix)", "z", 200, "https://sc/remix"),
              ent("The Weeknd - Blinding Lights", "The Weeknd", 30, "https://sc/short"),
              ent("The Weeknd - Blinding Lights (Official Audio)", "w", 200, "https://sc/ok"),
              ent("The Weeknd - Blinding Lights", "The Weeknd", 200, "https://sc/drm")]
        r = FakeRunner(shazam=[BL], sc=sc, drm=["https://sc/drm"])
        res = self.go(r, FakeSession(BL_DZ))
        self.assertTrue(res["ok"])
        self.assertEqual((res["source"], res["full"]), ("soundcloud", True))
        self.assertEqual(r.downloads, ["https://sc/drm", "https://sc/ok"])

    def test_rank_handles_bracketed_title_and_artist_list(self):
        ranked = sf._rank([ent("Justice, Tame Impala, SZA - Flower In A Hurricane", "x", 250, "https://sc/ok")],
                          "Flower In A Hurricane [From GTAVI: Original Score]",
                          "Justice, Tame Impala, SZA & King Gizzard & The Lizard Wizard")
        self.assertEqual([u for _, u, _ in ranked], ["https://sc/ok"])

    def test_listing_with_nonzero_exit_is_still_used(self):
        r = FakeRunner(shazam=[BL], sc=GOOD_SC, list_rc=1)
        res = self.go(r, FakeSession(BL_DZ))
        self.assertEqual((res["ok"], res["source"]), (True, "soundcloud"))

    def test_page_url_is_preferred_over_media_url(self):
        sc = [ent("The Weeknd - Blinding Lights", "The Weeknd", 200, "https://soundcloud.com/page", media="https://cf-media.example/stream.mp3")]
        r = FakeRunner(shazam=[BL], sc=sc)
        self.assertTrue(self.go(r, FakeSession(BL_DZ))["ok"])
        self.assertEqual(r.downloads, ["https://soundcloud.com/page"])

    def test_exclusion_word_allowed_in_canonical_title(self):
        sc = [ent("Oasis - Live Forever (cover)", "a", 200, "https://sc/cover"),
              ent("Oasis - Live Forever", "Oasis", 200, "https://sc/ok")]
        r = FakeRunner(meta={"track": "Live Forever", "artist": "Oasis"}, sc=sc)
        res = self.go(r, FakeSession([dz("Live Forever", "Oasis")]), source={"kind": "link", "url": TIKTOK})
        self.assertTrue(res["ok"])
        self.assertEqual(r.downloads, ["https://sc/ok"])

    def test_youtube_skipped_without_cookies(self):
        for env in ({}, {"YT_COOKIES": "  "}):
            self.events = []
            r = FakeRunner(shazam=[BL], yt=GOOD_SC)
            res = self.go(r, FakeSession(BL_DZ), env=env)
            self.assertEqual(res["source"], "deezer_preview")
            self.assertEqual(r.prefixes, ["scsearch10"])
            self.assertEqual(self.details("search"), ["soundcloud", "deezer_preview"])

    def test_youtube_with_cookies(self):
        r = FakeRunner(shazam=[BL], yt=[ent("The Weeknd - Blinding Lights", "The Weeknd - Topic", 200, "https://yt/ok")])
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            res = self.go(r, FakeSession(BL_DZ), env={"YT_COOKIES": COOKIES})
        self.assertEqual(res["source"], "youtube")
        self.assertEqual(r.prefixes, ["scsearch10", "ytsearch5"])
        self.assertTrue(r.cookies)
        for path, content in r.cookies:
            self.assertEqual(content, COOKIES)
            self.assertFalse(os.path.exists(path))
        self.assertEqual(os.listdir(self.work), [os.path.basename(res["audio_path"])])
        self.assertNotIn(TOKEN, buf.getvalue())

    def test_why_codes(self):
        self.assertEqual(sf._why(ent("T", "u", 30, "https://x"), "T", "A"), "duration_out")
        self.assertEqual(sf._why(ent("T remix", "u", 200, "https://x"), "T", "A"), "bad_word")
        self.assertEqual(sf._why(ent("Other", "u", 200, "https://x"), "T", "A"), "low_score")
        self.assertEqual(sf._why({"title": "T", "duration": 200}, "T", "A"), "no_url")

    def test_secs(self):
        self.assertEqual(sf._secs({"duration": 61.9}), 61)
        self.assertEqual(sf._secs({"duration": None}), 0)
        self.assertEqual(sf._secs("x"), 0)

    def test_strip_brackets(self):
        self.assertEqual(sf._strip_brackets("A (x) B [y] C"), "A  B  C")

    def test_duration_window_follows_deezer_length(self):
        shz = [{"title": "Short Song", "artist": "Band", "url": SHZ}]
        sc = [ent("Band - Short Song", "Band", 70, "https://sc/ok")]
        res = self.go(FakeRunner(shazam=shz, sc=sc), FakeSession([dict(dz("Short Song", "Band"), duration=70)]))
        self.assertTrue(res["ok"])
        self.assertEqual((res["source"], res["full"]), ("soundcloud", True))

    def test_youtube_uses_node_runtime(self):
        r = FakeRunner(shazam=[BL], yt=[ent("The Weeknd - Blinding Lights", "The Weeknd - Topic", 200, "https://yt/ok")])
        self.go(r, FakeSession(BL_DZ), env={"YT_COOKIES": COOKIES})
        yt = [c for c in r.calls if "--cookies" in c]
        self.assertTrue(yt)
        for c in yt:
            i = c.index("--js-runtimes")
            self.assertEqual(c[i + 1], "node")

    def test_preview_fallback(self):
        sess = FakeSession(BL_DZ)
        res = self.go(FakeRunner(shazam=[BL]), sess)
        self.assertTrue(res["ok"])
        self.assertEqual((res["full"], res["source"], res["seconds"]), (False, "deezer_preview", 30))
        self.assertTrue(os.path.isfile(res["audio_path"]))
        self.assertIn("https://cdn.example/p.mp3", sess.calls)

    def test_dirty_title_retries_with_simple_query(self):
        shz = [{"title": "Song (Live Mix)", "artist": "A, B", "url": SHZ}]
        r = FakeRunner(shazam=shz)
        res = self.go(r, FakeSession([]))
        self.assertEqual(res, {"ok": False, "error": "song_not_found"})
        self.assertEqual(r.prefixes, ["scsearch10", "scsearch10"])

    def test_song_not_found(self):
        self.assertEqual(self.go(FakeRunner(shazam=[BL])), {"ok": False, "error": "song_not_found"})
        d = dz("Blinding Lights", "The Weeknd", preview="")
        self.assertEqual(self.go(FakeRunner(shazam=[BL]), FakeSession([d]))["error"], "song_not_found")

    def test_file_too_large(self):
        sc = [ent("The Weeknd - Blinding Lights", "The Weeknd", 200, "https://sc/a"),
              ent("The Weeknd - Blinding Lights (Official Audio)", "w", 200, "https://sc/b")]
        sess = FakeSession(BL_DZ)
        r = FakeRunner(shazam=[BL], sc=sc, sizes={"https://sc/a": MAX + 1, "https://sc/b": MAX + 1})
        self.assertEqual(self.go(r, sess), {"ok": False, "error": "file_too_large"})
        self.assertEqual(sess.calls, ["https://api.deezer.com/search"])
        self.assertEqual(os.listdir(self.work), [])

    def test_too_large_then_next_fits(self):
        sc = [ent("The Weeknd - Blinding Lights", "The Weeknd", 200, "https://sc/a"),
              ent("The Weeknd - Blinding Lights (Official Audio)", "w", 200, "https://sc/b")]
        r = FakeRunner(shazam=[BL], sc=sc, sizes={"https://sc/a": MAX + 1})
        res = self.go(r, FakeSession(BL_DZ))
        self.assertTrue(res["ok"])
        self.assertEqual(r.downloads, ["https://sc/a", "https://sc/b"])


class TestRobustness(Base):
    def test_ffmpeg_missing(self):
        r = FakeRunner(no_ffmpeg=True)
        self.assertEqual(self.go(r), {"ok": False, "error": "ffmpeg_missing"})
        r = FakeRunner(no_ffmpeg=True)
        res = self.go(r, source={"kind": "link", "url": TIKTOK})
        self.assertEqual(res, {"ok": False, "error": "ffmpeg_missing"})
        self.assertEqual(len(r.calls), 1)

    def test_ffmpeg_missing_midway(self):
        def runner(args, **kw):
            if args[0] == "ffmpeg" and "-version" not in args:
                raise FileNotFoundError("ffmpeg")
            return FakeRunner.cp(args)
        self.assertEqual(self.go(runner)["error"], "ffmpeg_missing")

    def test_progress_order(self):
        res = self.go(FakeRunner(shazam=[BL], sc=GOOD_SC), FakeSession(BL_DZ))
        self.assertTrue(res["ok"])
        self.assertEqual(self.stages(), ["acquire", "cut", "recognize", "identified", "search",
                                         "download", "tag", "ready"])
        self.assertEqual(self.details("recognize"), ["1/4"])
        self.assertEqual(self.details("identified"), ["The Weeknd - Blinding Lights"])
        self.assertEqual(self.details("search"), ["soundcloud"])
        self.assertEqual(self.details("download"), ["soundcloud"])

    def test_raising_progress_does_not_break(self):
        def bad(*a):
            raise RuntimeError("boom")
        res = self.go(FakeRunner(shazam=[BL], sc=GOOD_SC), FakeSession(BL_DZ), progress=bad)
        self.assertTrue(res["ok"])
        self.assertTrue(self.go(FakeRunner(shazam=[BL], sc=GOOD_SC), FakeSession(BL_DZ), progress=None)["ok"])

    def test_safe_name(self):
        self.assertEqual(sf._safe_name("AC/DC", 'Back In Black: "Live"?'), "ACDC - Back In Black Live")
        self.assertEqual(sf._safe_name("", ".."), "song")
        self.assertEqual(sf._safe_name("A\x00B", "C\nD"), "AB - CD")
        self.assertLessEqual(len(sf._safe_name("a" * 300, "b")), 120)

    def test_filename_sanitized_end_to_end(self):
        shz = [{"title": "Sad? <Song>", "artist": "A/B", "url": SHZ}]
        res = self.go(FakeRunner(shazam=shz, sc=[ent("A/B - Sad? <Song>", "A/B", 200, "https://sc/ok")]))
        self.assertTrue(res["ok"])
        self.assertEqual(os.path.dirname(res["audio_path"]), self.work)
        self.assertEqual(os.path.basename(res["audio_path"]), "AB - Sad Song.mp3")

    def test_no_secret_or_url_in_output(self):
        r = FakeRunner(meta=None, shazam=[BL], sc=GOOD_SC, drm=["https://sc.example/ok"], yt=GOOD_SC)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            self.go(r, FakeSession(BL_DZ), source={"kind": "link", "url": TIKTOK}, env={"YT_COOKIES": COOKIES})
        out = buf.getvalue()
        self.assertEqual(out, "")
        for _, d in self.events:
            for bad in ("http", "ZSabc123", TOKEN, "DRM"):
                self.assertNotIn(bad, d)

    def test_diag_codes_only_when_enabled(self):
        r = FakeRunner(shazam=[BL], sc=GOOD_SC, yt=GOOD_SC, drm=["https://sc.example/ok"])
        buf = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(buf):
            self.go(r, FakeSession(BL_DZ), env={"YT_COOKIES": COOKIES, "SONG_DIAG": "1"})
        out = buf.getvalue()
        self.assertIn("song_diag youtube", out)
        self.assertNotIn(TOKEN, out)
        for line in out.splitlines():
            self.assertRegex(line, r"^song_diag [a-z_]+ [a-z_0-9]+$")

    def test_mutagen_missing_is_silent(self):
        with mock.patch.dict(sys.modules, {"mutagen": None, "mutagen.id3": None}):
            res = self.go(FakeRunner(shazam=[BL], sc=GOOD_SC), FakeSession(BL_DZ))
        self.assertTrue(res["ok"])

    def test_mutagen_tags_written(self):
        saved = {}

        class NoHeader(Exception):
            pass

        class ID3:
            def __init__(self, path=None):
                if path:
                    raise NoHeader()

            def add(self, frame):
                saved[frame[0]] = frame[1]

            def save(self, path):
                saved["path"] = path
        pkg, mod = types.ModuleType("mutagen"), types.ModuleType("mutagen.id3")
        mod.ID3, mod.ID3NoHeaderError = ID3, NoHeader
        mod.TIT2 = lambda encoding, text: ("title", text)
        mod.TPE1 = lambda encoding, text: ("artist", text)
        with mock.patch.dict(sys.modules, {"mutagen": pkg, "mutagen.id3": mod}):
            res = self.go(FakeRunner(shazam=[BL], sc=GOOD_SC), FakeSession(BL_DZ))
        self.assertTrue(res["ok"])
        self.assertEqual((saved["title"], saved["artist"]), ("Blinding Lights", "The Weeknd"))

    def test_cleanup_leaves_only_final_file(self):
        res = self.go(FakeRunner(shazam=[BL], sc=GOOD_SC), FakeSession(BL_DZ))
        self.assertEqual(os.listdir(self.work), [os.path.basename(res["audio_path"])])
        self.assertTrue(os.path.isfile(self.inp))


if __name__ == "__main__":
    unittest.main()
