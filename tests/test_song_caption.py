import json
import pathlib
import subprocess
import sys
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent.source import song_download as sd  # noqa: E402

JS = 'import {songCaption, styleText} from "./src/message_style.js"; console.log(JSON.stringify(styleText(songCaption(process.argv[1]))));'


class SongCaptionTest(unittest.TestCase):
    def test_js_and_python_match(self):
        for link in ("https://www.shazam.com/track/1/x", "https://www.deezer.com/track/2", ""):
            for full in (True, False):
                caption = sd.build_caption({"title": "T 𝔓", "artist": "A", "link": link, "full": full})
                done = subprocess.run(["node", "--input-type=module", "-e", JS, "--", caption], cwd=ROOT, capture_output=True, text=True)
                self.assertEqual(done.returncode, 0, done.stderr)
                js = json.loads(done.stdout)
                self.assertEqual(sd.display_caption(caption), (js["text"], js["parts"]))

    def test_name_only_message_has_bold_quote_title(self):
        with mock.patch.object(sd, "_rubika") as rubika:
            sd._send_name({"RUBIKA_TOKEN": "t"}, {"chat_id": "g", "reply_mid": "1"}, "Name")
        payload = rubika.call_args[0][2]
        parts = payload["metadata"]["meta_data_parts"]
        self.assertEqual([p["type"] for p in parts], ["Bold", "Quote"])
        raw = payload["text"].encode("utf-16-le")
        start = parts[0]["from_index"] * 2
        self.assertEqual(raw[start:start + parts[0]["length"] * 2].decode("utf-16-le"), sd.NAME_TITLE)


if __name__ == "__main__":
    unittest.main()
