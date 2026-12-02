import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SCRIPT = r"""
import { parseOwnerCommand, isImageFile, extractFile, memberLabel, clampQuota, normDigits } from "%s";
const out = {
  grant: parseOwnerCommand("/دسترسی @Sara_art ۳"),
  grant_no_target: parseOwnerCommand("/دسترسی 2"),
  revoke: parseOwnerCommand("/حذف_دسترسی #12"),
  track: parseOwnerCommand("/پیگیری @bob 2"),
  list: parseOwnerCommand("/لیست_ارسال"),
  none: parseOwnerCommand("سلام"),
  img_ok: isImageFile("a.JPG", 1000),
  img_pdf: isImageFile("a.pdf", 1000),
  img_big: isImageFile("a.png", 99999999),
  file: extractFile({ update: { type: "NewMessage", new_message: { file: { file_id: "ab-12_3", file_name: "x.png", size: 10 } } } }),
  nofile: extractFile({ update: { new_message: { text: "hi" } } }),
  label1: memberLabel({ id: 4, username: "sara" }),
  label2: memberLabel({ id: 5, display: "Ali" }),
  clamp: [clampQuota(500), clampQuota(-3), clampQuota("x"), clampQuota(7)],
  digits: normDigits("۱۲٣"),
};
console.log(JSON.stringify(out));
""" % (ROOT / "src" / "art_logic.js").as_posix()


@unittest.skipUnless(shutil.which("node"), "node is required")
class ArtIntakeLogicTest(unittest.TestCase):
    def test_pure_helpers(self):
        run = subprocess.run(["node", "--input-type=module", "-e", SCRIPT],
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, 0, run.stderr)
        out = json.loads(run.stdout)
        self.assertEqual(out["grant"], {"cmd": "grant", "target": "@Sara_art", "n": 3})
        self.assertEqual(out["grant_no_target"], {"cmd": "grant", "target": None, "n": 2})
        self.assertEqual(out["revoke"], {"cmd": "revoke", "target": "#12", "n": None})
        self.assertEqual(out["track"], {"cmd": "track", "target": "@bob", "n": 2})
        self.assertEqual(out["list"]["cmd"], "list")
        self.assertIsNone(out["none"])
        self.assertTrue(out["img_ok"])
        self.assertFalse(out["img_pdf"])
        self.assertFalse(out["img_big"])
        self.assertEqual(out["file"], {"id": "ab-12_3", "name": "x.png", "size": 10})
        self.assertIsNone(out["nofile"])
        self.assertEqual(out["label1"], "@sara (#4)")
        self.assertEqual(out["label2"], "Ali (#5)")
        self.assertEqual(out["clamp"], [50, 0, 0, 7])
        self.assertEqual(out["digits"], "123")


if __name__ == "__main__":
    unittest.main()
