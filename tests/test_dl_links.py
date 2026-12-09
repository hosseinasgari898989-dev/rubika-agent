import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

CASES = [
    # (text, expected key or reason)
    ("/ https://www.instagram.com/reel/C8aBcDeFgHi/", "ig:C8aBcDeFgHi"),
    ("/https://www.instagram.com/reel/C8aBcDeFgHi/?igsh=MWxuZ2Y4", "ig:C8aBcDeFgHi"),
    ("/ instagram.com/reel/C8aBcDeFgHi", "ig:C8aBcDeFgHi"),
    ("/ https://instagram.com/reels/C8aBcDeFgHi/", "ig:C8aBcDeFgHi"),
    ("/ https://www.instagram.com/p/C8aBcDeFgHi/?utm_source=ig_web_copy_link", "ig:C8aBcDeFgHi"),
    ("/ https://www.instagram.com/tv/C8aBcDeFgHi/", "ig:C8aBcDeFgHi"),
    ("/ https://www.instagram.com/some.user_1/reel/C8aBcDeFgHi/", "ig:C8aBcDeFgHi"),
    ("/ https://www.instagram.com/some.user_1/p/C8aBcDeFgHi/", "ig:C8aBcDeFgHi"),
    ("/ https://m.instagram.com/reel/C8aBcDeFgHi/", "ig:C8aBcDeFgHi"),
    ("/ https://instagr.am/p/C8aBcDeFgHi", "ig:C8aBcDeFgHi"),
    ("/ HTTPS://WWW.INSTAGRAM.COM/Reel/C8aBcDeFgHi/", "ig:C8aBcDeFgHi"),
    ("/ https://www.instagram.com/share/reel/BAbCdEfGh/", "igshare:BAbCdEfGh"),
    ("/ https://www.instagram.com/share/p/BAbCdEfGh", "igshare:BAbCdEfGh"),
    ("/ https://www.instagram.com/share/BAbCdEfGh/", "igshare:BAbCdEfGh"),
    ("/ 🔥🔥 https://www.instagram.com/reel/C8aBcDeFgHi/ 😍", "ig:C8aBcDeFgHi"),
    ("/ https://www.instagram.com/reel/C8aBcDeFgHi/🔥", "ig:C8aBcDeFgHi"),
    ("/ این رو ببین https://www.instagram.com/reel/C8aBcDeFgHi/، عالیه", "ig:C8aBcDeFgHi"),
    ("/ (https://www.instagram.com/reel/C8aBcDeFgHi/).", "ig:C8aBcDeFgHi"),
    ("/ https://www.instagram.com/reel/C8aBcDeFgHi/ https://instagram.com/p/C8aBcDeFgHi", "ig:C8aBcDeFgHi"),
    ("/ https://www.instagram.com/stories/someone/3412345678901234567/", "instagram_stories_unsupported"),
    ("/ https://www.instagram.com/someone/", "instagram_unsupported_type"),
    ("/ https://www.instagram.com/explore/tags/cats/", "instagram_unsupported_type"),
    ("/ https://www.tiktok.com/@some.user/video/7301234567890123456", "tt:7301234567890123456"),
    ("/ https://www.tiktok.com/@some.user/video/7301234567890123456?is_from_webapp=1&sender_device=pc", "tt:7301234567890123456"),
    ("/ https://m.tiktok.com/v/7301234567890123456.html", "tt:7301234567890123456"),
    ("/ https://www.tiktok.com/embed/v2/7301234567890123456", "tt:7301234567890123456"),
    ("/ https://vm.tiktok.com/ZMabcdEfG/", "ttshort:ZMabcdEfG"),
    ("/ https://vt.tiktok.com/ZSabcdEfG", "ttshort:ZSabcdEfG"),
    ("/ https://www.tiktok.com/t/ZTabcdEfG/", "ttshort:ZTabcdEfG"),
    ("/ tiktok.com/@some.user/video/7301234567890123456", "tt:7301234567890123456"),
    ("/ https://www.tiktok.com/@some.user/photo/7301234567890123456", "tt:7301234567890123456"),
    ("/ https://www.tiktok.com/@some.user", "tiktok_unsupported_type"),
    ("/ https://www.facebook.com/watch?v=abcdefghijk", "unsupported_platform"),
    ("/ https://example.com/video.mp4", "unsupported_platform"),
    ("/ https://www.instagram.com/reel/C8aBcDeFgHi/ https://www.tiktok.com/@u/video/7301234567890123456", "multiple_links"),
    ("/ https://www.instagram.com/reel/C8aBcDeFgHi/ https://www.instagram.com/reel/D9zYxWvUtSr/", "multiple_links"),
    ("/ https://www.instagram.com/reel/C8aBcDeFgHi/ https://example.com/x", "multiple_links"),
]
NOT_REQUESTS = ["hello https://www.instagram.com/reel/C8aBcDeFgHi/", "/دسترسی 2", "/لیست", "/آیدی u0abc", "", "سلام", "/ hello"]

SCRIPT = r"""
import { parseDownloadRequest } from "%s";
const cases = %s;
const notRequests = %s;
const quality = (text) => {
  const r = parseDownloadRequest(text);
  return { hasQuality: Object.prototype.hasOwnProperty.call(r, "quality"), quality: r.quality ?? null, ok: r.ok ?? null, reason: r.reason ?? null };
};
const out = { cases: cases.map(([text]) => { const r = parseDownloadRequest(text); return r.ok ? r.key : (r.silent ? "SILENT" : r.reason || "NOT_REQUEST"); }),
  notRequests: notRequests.map((t) => parseDownloadRequest(t).request),
  silent: parseDownloadRequest("/").silent, silent2: parseDownloadRequest("/   ").silent,
  canon: [parseDownloadRequest("/ instagram.com/reels/C8aBcDeFgHi?igsh=x").canonical, parseDownloadRequest("/ https://www.tiktok.com/@a.b/video/7301234567890123456?x=1").canonical,
          parseDownloadRequest("/ https://vm.tiktok.com/ZMabcdEfG").needsResolve, parseDownloadRequest("/ https://www.instagram.com/reel/C8aBcDeFgHi/").needsResolve],
  qualities: [
    quality("/ https://www.youtube.com/watch?v=abcdefghijk 720"),
    quality("/ https://www.youtube.com/watch?v=abcdefghijk"),
    quality("/ https://www.youtube.com/watch?v=abcdefghijk 720p"),
    quality("/ https://www.youtube.com/watch?v=abcdefghijk ۷۲۰"),
    quality("/ https://www.youtube.com/watch?v=abcdefghijk 1080"),
    quality("/ https://www.instagram.com/reel/C8aBcDeFgHi/ 720"),
    quality("/ https://www.tiktok.com/@some.user/video/7301234567890123456 720")
  ] };
console.log(JSON.stringify(out));
""" % ((ROOT / "src" / "dl_links.js").as_posix(), json.dumps(CASES), json.dumps(NOT_REQUESTS))


@unittest.skipUnless(shutil.which("node"), "node is required")
class DownloadLinksTest(unittest.TestCase):
    def test_links(self):
        run = subprocess.run(["node", "--input-type=module", "-e", SCRIPT], capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, 0, run.stderr)
        out = json.loads(run.stdout)
        for (text, expected), got in zip(CASES, out["cases"]):
            self.assertEqual(got, expected, text)
        self.assertEqual(out["notRequests"], [False] * len(NOT_REQUESTS))
        self.assertTrue(out["silent"] and out["silent2"])
        self.assertEqual(out["canon"], ["https://www.instagram.com/reel/C8aBcDeFgHi/", "https://www.tiktok.com/@a.b/video/7301234567890123456", True, False])
        self.assertEqual(out["qualities"], [
            {"hasQuality": True, "quality": 720, "ok": True, "reason": None},
            {"hasQuality": True, "quality": 480, "ok": True, "reason": None},
            {"hasQuality": True, "quality": 720, "ok": True, "reason": None},
            {"hasQuality": True, "quality": 720, "ok": True, "reason": None},
            {"hasQuality": False, "quality": None, "ok": False, "reason": "bad_quality"},
            {"hasQuality": False, "quality": None, "ok": True, "reason": None},
            {"hasQuality": False, "quality": None, "ok": True, "reason": None},
        ])


if __name__ == "__main__":
    unittest.main()
