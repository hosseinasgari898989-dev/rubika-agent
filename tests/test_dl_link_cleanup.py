from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent.source import dl_link_cleanup as cleanup


ENV = {"AGENT_API_BASE_URL": "https://w.example", "AGENT_API_TOKEN": "t" * 40}
REMOTE = "/Rubika-Agent/tmp-links/dl7-12345678.mp4"


class LinkCleanupTests(unittest.TestCase):
    def test_missing_api_environment_returns_one(self):
        with mock.patch.object(cleanup, "_api") as api:
            self.assertEqual(cleanup.run({}, []), 1)
            api.assert_not_called()

    def test_check_writes_has_work_to_github_output_without_logging_in(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "output"
            with mock.patch.object(cleanup, "_api", return_value={"items": [{"id": 1}]}), \
                    mock.patch.object(cleanup.dl_mega_link, "ensure_megacmd") as ensure, \
                    mock.patch.object(cleanup.dl_mega_link, "login") as login:
                self.assertEqual(cleanup.run(dict(ENV, GITHUB_OUTPUT=str(output)), ["--check"]), 0)
                ensure.assert_not_called()
                login.assert_not_called()
            self.assertEqual(output.read_text(), "has_work=true\n")

    def test_check_writes_false_when_no_expired_links(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "output"
            with mock.patch.object(cleanup, "_api", return_value={"items": []}):
                self.assertEqual(cleanup.run(dict(ENV, GITHUB_OUTPUT=str(output)), ["--check"]), 0)
            self.assertEqual(output.read_text(), "has_work=false\n")

    def test_run_completes_only_valid_paths_and_always_logs_out(self):
        items = [
            {"id": 11, "remote_path": REMOTE},
            {"id": 12, "remote_path": "/Rubika-Agent/staging/not-a-temp-link.mp4"},
        ]
        api_calls = []

        def api(env, path, body):
            api_calls.append((path, body))
            if path == "/api/dl/expired":
                return {"items": items}
            if body.get("id") == 11:
                return {"ok": True}
            raise RuntimeError("cannot acknowledge second row")

        def delete(remote):
            if not cleanup.dl_mega_link.REMOTE_RE.fullmatch(remote):
                raise ValueError("remote_path_not_allowed")
            return "deleted"

        with mock.patch.object(cleanup, "_api", side_effect=api), \
                mock.patch.object(cleanup.dl_mega_link, "ensure_megacmd", return_value=True), \
                mock.patch.object(cleanup.dl_mega_link, "login", return_value=True), \
                mock.patch.object(cleanup.dl_mega_link, "ensure_folders", return_value=True), \
                mock.patch.object(cleanup.dl_mega_link, "delete_if_present", side_effect=delete) as remove, \
                mock.patch.object(cleanup.dl_mega_link, "logout") as logout:
            self.assertEqual(cleanup.run(dict(ENV), []), 0)
            self.assertEqual(remove.call_args_list, [mock.call(REMOTE), mock.call(items[1]["remote_path"])])
            logout.assert_called_once()

        self.assertEqual([p for p, _ in api_calls], ["/api/dl/expired", "/api/dl/expired_done"])
        self.assertEqual(api_calls[1][1], {"id": 11})

    def test_run_stops_and_logs_out_when_the_temp_folder_cannot_be_prepared(self):
        with mock.patch.object(cleanup, "_api", return_value={"items": [{"id": 11, "remote_path": REMOTE}]}) as api, \
                mock.patch.object(cleanup.dl_mega_link, "ensure_megacmd", return_value=True), \
                mock.patch.object(cleanup.dl_mega_link, "login", return_value=True), \
                mock.patch.object(cleanup.dl_mega_link, "ensure_folders", return_value=False), \
                mock.patch.object(cleanup.dl_mega_link, "delete_if_present") as remove, \
                mock.patch.object(cleanup.dl_mega_link, "logout") as logout:
            self.assertEqual(cleanup.run(dict(ENV), []), 1)
            remove.assert_not_called()
            logout.assert_called_once()
        self.assertEqual([c.args[1] for c in api.call_args_list], ["/api/dl/expired"])


if __name__ == "__main__":
    unittest.main()
