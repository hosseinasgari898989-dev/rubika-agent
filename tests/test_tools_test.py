import shutil
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from agent.source import tools_test as tt

ROOT = Path(__file__).resolve().parents[1]
ENV = {"AGENT_API_BASE_URL": "https://w.example", "AGENT_API_TOKEN": "t" * 40, "RUBIKA_TOKEN": "r"}


class RunnerTest(unittest.TestCase):
    def run_test(self, upload_song=None, send=None):
        results = []

        def api(env, path, payload):
            if path == "/api/tools/next":
                return {"test": {"id": 5, "chat_id": "owner"}}
            results.append((payload["feature"], payload["outcome"], payload["route"]))
            return {"ok": True}

        with mock.patch.object(tt, "_api", api), mock.patch.object(tt, "publishing_allowed", return_value=True), \
                mock.patch.object(tt, "make_file", lambda args, path: path.write_bytes(b"x")), \
                mock.patch.object(tt.md, "current_route", return_value="direct"), \
                mock.patch.object(tt.sd, "_upload_audio", side_effect=upload_song, return_value="S"), \
                mock.patch.object(tt.md, "upload_video", return_value="V"), \
                mock.patch.object(tt.error_log, "report"), \
                mock.patch.object(tt, "_rubika", side_effect=send) as rubika:
            self.assertEqual(tt.run(dict(ENV)), 0)
        return results, rubika

    def test_both_files_go_only_to_the_owner_chat(self):
        results, rubika = self.run_test()
        self.assertEqual(results, [("song", "ok", "direct"), ("dl", "ok", "direct")])
        self.assertEqual([(c.args[2]["chat_id"], c.args[2]["file_id"]) for c in rubika.call_args_list],
                         [("owner", "S"), ("owner", "V")])

    def test_failures_are_reported_and_never_resent(self):
        results, rubika = self.run_test(upload_song=OSError(), send=TimeoutError())
        self.assertEqual([r[1] for r in results], ["upload_failed", "uncertain"])
        self.assertEqual(rubika.call_count, 1)
        results, rubika = self.run_test(send=RuntimeError("rubika_sendFile_INVALID"))
        self.assertEqual(([r[1] for r in results], rubika.call_count), (["refused", "refused"], 2))

    def test_a_stopped_bot_sends_nothing(self):
        with mock.patch.object(tt, "_api") as api, mock.patch.object(tt, "publishing_allowed", return_value=False), \
                mock.patch.object(tt, "_rubika") as rubika:
            tt.run(dict(ENV))
        self.assertEqual((api.call_args.args[1], rubika.called), ("/api/tools/abort", False))

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg is not available")
    def test_the_real_test_files_can_be_made(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            for args, name, low in ((tt.SONG_ARGS, "a.mp3", 500_000), (tt.VIDEO_ARGS, "a.mp4", 1_000_000)):
                path = Path(folder) / name
                tt.make_file(args, path)
                self.assertTrue(low < path.stat().st_size < 8_000_000, path.stat().st_size)


@unittest.skipUnless(shutil.which("node"), "node is not available")
class WorkerTest(unittest.TestCase):
    def test_node_checks(self):
        res = subprocess.run(["node", "--no-warnings", "tests/tools_test_check.mjs"], cwd=ROOT, capture_output=True, text=True, timeout=120)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("all checks passed", res.stdout)


if __name__ == "__main__":
    unittest.main()
