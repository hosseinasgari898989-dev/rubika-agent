import contextlib
import gzip
import io
import json
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.storage import d1_backup  # noqa: E402

TOKEN = "k" * 40
SECRET_ROW = "SECRET_ROW_VALUE_zz9"
NOW = datetime(2026, 12, 5, 3, 17, tzinfo=timezone.utc)
ENV = {
    "AGENT_API_BASE_URL": "https://worker.example/",
    "AGENT_API_TOKEN": TOKEN,
    "RUBIKA_TOKEN": "RUBIKA_SECRET_TOKEN_123",
    "STORAGE_PROVIDERS_JSON": '{"vault": true}',
}


class FakeResponse:
    def __init__(self, status, data):
        self.status_code = status
        self._data = data

    def json(self):
        return self._data


class FakeSession:
    """Emulates /api/backup/page and /api/backup/state of the Worker."""

    def __init__(self, tables=None, index="", fail_table=None, fail_state_set=False):
        self.tables = tables or {}
        self.index = index
        self.fail_table = fail_table
        self.fail_state_set = fail_state_set
        self.calls = []

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append((url, json, headers, timeout))
        assert headers["User-Agent"] == "rubika-agent-brain/1.0"
        assert headers["Authorization"] == "Bearer " + TOKEN
        assert timeout == 30
        if url == "https://worker.example/api/backup/page":
            table = json["table"]
            if table == self.fail_table:
                return FakeResponse(500, {"ok": False, "error": "query_failed"})
            rows = self.tables.get(table, [])
            cursor, limit = json["cursor"], json["limit"]
            page = [r for r in rows if r["id"] > cursor][:limit]
            nxt = page[-1]["id"] if len(page) == limit else None
            cols = list(page[0].keys()) if page else []
            return FakeResponse(200, {"ok": True, "columns": cols, "rows": page, "next_cursor": nxt})
        if url == "https://worker.example/api/backup/state":
            if json["action"] == "get":
                return FakeResponse(200, {"ok": True, "value": self.index})
            if self.fail_state_set:
                return FakeResponse(500, {"ok": False})
            self.index = json["value"]
            return FakeResponse(200, {"ok": True, "value": self.index})
        return FakeResponse(404, {"ok": False})


class FakeVault:
    def __init__(self, fail_delete=()):
        self.uploads = []
        self.deleted = []
        self.fail_delete = set(fail_delete)

    def upload(self, local_path, relative_dir):
        data = Path(local_path).read_bytes()
        name = Path(local_path).name
        self.uploads.append((name, relative_dir, data))
        return "/Rubika-Agent/backup/@rb/f%d/m%d/%s" % (len(self.uploads), len(self.uploads), name)

    def delete(self, key):
        if key in self.fail_delete:
            raise RuntimeError("delete failed " + key)
        self.deleted.append(key)


def run_backup(env=None, session=None, vault=None, now=NOW):
    out = io.StringIO()
    with mock.patch.object(d1_backup, "_find_provider", return_value=vault), contextlib.redirect_stdout(out):
        code = d1_backup.run(env if env is not None else ENV, session=session, now=now)
    return code, out.getvalue()


def sample_tables():
    return {
        "items": [{"id": i, "title": "t%d" % i, "body": SECRET_ROW} for i in range(1, 1101)],
        "agent_config": [{"id": 1, "name": "x", "flag": None}],
    }


class D1BackupTest(unittest.TestCase):
    def test_tables_constant_matches_worker_allowlist(self):
        js = (ROOT / "src" / "backup_api.js").read_text(encoding="utf-8")
        block = js.split("BACKUP_TABLES = Object.freeze([", 1)[1].split("]);", 1)[0]
        names = [part.strip().strip('"') for part in block.split(",") if part.strip()]
        self.assertEqual(tuple(names), d1_backup.TABLES)

    def test_full_run_produces_expected_document(self):
        session, vault = FakeSession(sample_tables()), FakeVault()
        code, out = run_backup(session=session, vault=vault)
        self.assertEqual(code, 0, out)
        self.assertEqual(len(vault.uploads), 1)
        name, rel_dir, data = vault.uploads[0]
        self.assertEqual(name, "d1_backup_2026-12-05.json.gz")
        self.assertEqual(rel_dir, "backup")
        doc = json.loads(gzip.decompress(data).decode("utf-8"))
        self.assertEqual(doc["version"], 1)
        self.assertEqual(doc["created_at"], "2026-12-05T03:17:00Z")
        self.assertEqual(list(doc["tables"]), list(d1_backup.TABLES))
        items = doc["tables"]["items"]
        self.assertEqual(items["columns"], ["id", "title", "body"])
        self.assertEqual(len(items["rows"]), 1100)
        self.assertEqual(items["rows"][0], [1, "t1", SECRET_ROW])
        self.assertEqual(doc["tables"]["agent_config"]["rows"], [[1, "x", None]])
        self.assertEqual(doc["tables"]["dl_cache"], {"columns": [], "rows": []})
        item_pages = [c for c in session.calls if c[1].get("table") == "items"]
        self.assertEqual(len(item_pages), 3)
        last = out.strip().splitlines()[-1]
        result = json.loads(last)
        self.assertEqual(result, {"ok": True, "tables": 19, "rows": 1101, "bytes": len(data), "kept": 1})
        self.assertEqual(json.loads(session.index), [{"date": "2026-12-05", "key": "/Rubika-Agent/backup/@rb/f1/m1/d1_backup_2026-12-05.json.gz"}])

    def test_missing_api_env_exits_1(self):
        for missing in ("AGENT_API_BASE_URL", "AGENT_API_TOKEN"):
            env = dict(ENV)
            env[missing] = ""
            code, out = run_backup(env=env, session=FakeSession(), vault=FakeVault())
            self.assertEqual(code, 1)
            self.assertEqual(out.strip(), "d1_backup_missing_env")

    def test_vault_not_configured_exits_0(self):
        env = dict(ENV, STORAGE_PROVIDERS_JSON="")
        code, out = run_backup(env=env, session=FakeSession(), vault=FakeVault())
        self.assertEqual((code, out.strip()), (0, "d1_backup_vault_not_configured"))
        code, out = run_backup(env=ENV, session=FakeSession(), vault=None)
        self.assertEqual((code, out.strip()), (0, "d1_backup_vault_not_configured"))

    def test_vault_lookup_error_exits_1(self):
        out = io.StringIO()
        with mock.patch.object(d1_backup, "_find_provider", side_effect=RuntimeError("RUBIKA_SECRET_TOKEN_123")), contextlib.redirect_stdout(out):
            code = d1_backup.run(ENV, session=FakeSession(), now=NOW)
        self.assertEqual(code, 1)
        self.assertEqual(out.getvalue().strip(), "d1_backup_vault_error")

    def test_table_failure_aborts_without_upload(self):
        session, vault = FakeSession(sample_tables(), fail_table="console_jobs"), FakeVault()
        code, out = run_backup(session=session, vault=vault)
        self.assertEqual(code, 1)
        self.assertEqual(vault.uploads, [])
        self.assertIn("d1_backup_table_failed console_jobs", out)
        self.assertEqual(session.index, "")

    def test_network_exception_aborts(self):
        session = FakeSession()
        session.post = mock.Mock(side_effect=ConnectionError("https://worker.example " + TOKEN))
        vault = FakeVault()
        code, out = run_backup(session=session, vault=vault)
        self.assertEqual(code, 1)
        self.assertEqual(vault.uploads, [])
        self.assertNotIn(TOKEN, out)

    def test_index_keeps_7_and_deletes_older(self):
        old = [{"date": "2026-11-%02d" % d, "key": "old-%d" % d} for d in range(20, 30)]
        old.append({"date": "2026-12-05", "key": "same-day-old"})
        session = FakeSession(sample_tables(), index=json.dumps(old))
        vault = FakeVault(fail_delete={"old-20"})
        code, out = run_backup(session=session, vault=vault)
        self.assertEqual(code, 0, out)
        index = json.loads(session.index)
        self.assertEqual(len(index), 7)
        self.assertEqual(index[-1]["date"], "2026-12-05")
        self.assertTrue(index[-1]["key"].endswith("d1_backup_2026-12-05.json.gz"))
        self.assertEqual([e["key"] for e in index[:-1]], ["old-%d" % d for d in range(24, 30)])
        self.assertEqual(sorted(vault.deleted), sorted(["same-day-old"] + ["old-%d" % d for d in range(21, 24)]))
        self.assertIn("d1_backup_deleted 4 delete_errors 1", out)
        self.assertEqual(json.loads(out.strip().splitlines()[-1])["kept"], 7)

    def test_corrupt_index_is_replaced(self):
        session = FakeSession(sample_tables(), index="not json")
        code, out = run_backup(session=session, vault=FakeVault())
        self.assertEqual(code, 0, out)
        self.assertEqual(len(json.loads(session.index)), 1)

    def test_index_write_failure_exits_1_without_deleting(self):
        old = [{"date": "2026-11-%02d" % d, "key": "old-%d" % d} for d in range(20, 30)]
        session = FakeSession(sample_tables(), index=json.dumps(old), fail_state_set=True)
        vault = FakeVault()
        code, out = run_backup(session=session, vault=vault)
        self.assertEqual(code, 1)
        self.assertEqual(len(vault.uploads), 1)
        self.assertEqual(vault.deleted, [])
        self.assertEqual(out.strip().splitlines()[-1], "d1_backup_index_failed")

    def test_upload_failure_exits_1(self):
        vault = FakeVault()
        vault.upload = mock.Mock(side_effect=RuntimeError("upload " + TOKEN))
        session = FakeSession(sample_tables())
        code, out = run_backup(session=session, vault=vault)
        self.assertEqual(code, 1)
        self.assertEqual(out.strip(), "d1_backup_upload_failed")
        self.assertEqual(session.index, "")

    def test_size_guard_blocks_upload(self):
        vault = FakeVault()
        with mock.patch.object(d1_backup, "MAX_GZIP_BYTES", 10):
            code, out = run_backup(session=FakeSession(sample_tables()), vault=vault)
        self.assertEqual(code, 1)
        self.assertEqual(vault.uploads, [])
        self.assertTrue(out.strip().startswith("d1_backup_too_large"))

    def test_bad_cursor_from_api_aborts(self):
        session = FakeSession()
        session.post = mock.Mock(return_value=FakeResponse(200, {"ok": True, "columns": [], "rows": [], "next_cursor": 0}))
        vault = FakeVault()
        code, out = run_backup(session=session, vault=vault)
        self.assertEqual(code, 1)
        self.assertEqual(vault.uploads, [])

    def test_no_secret_or_row_content_printed(self):
        captured_err = io.StringIO()
        with contextlib.redirect_stderr(captured_err):
            code, out = run_backup(session=FakeSession(sample_tables()), vault=FakeVault())
        text = out + captured_err.getvalue()
        self.assertEqual(code, 0)
        for secret in (TOKEN, "RUBIKA_SECRET_TOKEN_123", SECRET_ROW, "t1", "/Rubika-Agent/"):
            self.assertNotIn(secret, text)

    def test_main_catches_unexpected_errors(self):
        out = io.StringIO()
        with mock.patch.object(d1_backup, "run", side_effect=RuntimeError(TOKEN)), contextlib.redirect_stdout(out):
            code = d1_backup.main()
        self.assertEqual(code, 1)
        self.assertEqual(out.getvalue().strip(), "d1_backup_failed")


if __name__ == "__main__":
    unittest.main()
