import contextlib
import gzip
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.storage import d1_restore  # noqa: E402
from agent.storage.d1_restore import RestoreError, build_sql, sql_literal  # noqa: E402


def doc_with(tables):
    return {"version": 1, "created_at": "2026-12-05T03:17:00Z", "tables": tables}


class SqlLiteralTest(unittest.TestCase):
    def test_quoting(self):
        self.assertEqual(sql_literal(None), "NULL")
        self.assertEqual(sql_literal(True), "1")
        self.assertEqual(sql_literal(False), "0")
        self.assertEqual(sql_literal(42), "42")
        self.assertEqual(sql_literal(-7), "-7")
        self.assertEqual(sql_literal(1.5), "1.5")
        self.assertEqual(sql_literal(""), "''")
        self.assertEqual(sql_literal("it's"), "'it''s'")
        self.assertEqual(sql_literal("a\nb"), "'a' || char(10) || 'b'")
        self.assertEqual(sql_literal("\r\n"), "char(13) || char(10)")
        self.assertEqual(sql_literal("x'); DROP TABLE items; --"), "'x''); DROP TABLE items; --'")

    def test_rejects_bad_values(self):
        for bad in (float("nan"), float("inf"), [1], {"a": 1}):
            with self.assertRaises(RestoreError):
                sql_literal(bad)


class BuildSqlTest(unittest.TestCase):
    def test_invalid_names_rejected(self):
        bad_docs = [
            doc_with({"Items": {"columns": ["id"], "rows": []}}),
            doc_with({"items; drop": {"columns": ["id"], "rows": []}}),
            doc_with({"brain_events": {"columns": ["id"], "rows": []}}),
            doc_with({"items": {"columns": ["id", "bad col"], "rows": [[1, 2]]}}),
            doc_with({"items": {"columns": ["id", "Id2"], "rows": [[1, 2]]}}),
            doc_with({"items": {"columns": ["id", "id"], "rows": [[1, 2]]}}),
            doc_with({"items": {"columns": ["id"], "rows": [[1, 2]]}}),
            {"version": 2, "tables": {}},
            [],
        ]
        for doc in bad_docs:
            with self.assertRaises(RestoreError):
                build_sql(doc)
        with self.assertRaises(RestoreError):
            build_sql(doc_with({}), ["brain_events"])
        with self.assertRaises(RestoreError):
            build_sql(doc_with({}), ["Bad-Name"])

    def test_header_and_table_filter(self):
        doc = doc_with({
            "items": {"columns": ["id", "title"], "rows": [[1, "a"], [2, "b"]]},
            "sources": {"columns": ["id"], "rows": [[9]]},
        })
        sql = build_sql(doc, ["sources"])
        self.assertIn("npx wrangler d1 execute rubika-agent-db --remote --file restore.sql", sql)
        self.assertIn("review", sql)
        self.assertIn("INSERT OR REPLACE INTO sources (id) VALUES (9);", sql)
        self.assertNotIn("INTO items", sql)
        full = build_sql(doc)
        self.assertEqual(full.count("INSERT OR REPLACE INTO items (id, title) VALUES"), 2)
        for line in full.splitlines():
            self.assertTrue(line.startswith("--") or line.startswith("INSERT OR REPLACE INTO "), line)

    def test_round_trip_into_sqlite(self):
        rows = [
            [1, "plain", None, 3, 1.25],
            [2, "it's \"quoted\"", "multi\nline\r\ntext", -5, 0.0],
            [3, "سلام دنیا", "", 0, 1e20],
            [4, "x'); DROP TABLE items; --", "a\x00b", 9007199254740991, -2.5],
        ]
        doc = doc_with({"items": {"columns": ["id", "title", "body", "n", "f"], "rows": rows}})
        sql = build_sql(doc)
        con = sqlite3.connect(":memory:")
        con.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, title TEXT, body TEXT, n INTEGER, f REAL)")
        con.execute("INSERT INTO items VALUES (1, 'old', 'old', 0, 0)")
        con.executescript(sql)
        got = [list(r) for r in con.execute("SELECT id, title, body, n, f FROM items ORDER BY id")]
        self.assertEqual(got, rows)


class MainTest(unittest.TestCase):
    def _write(self, doc):
        tmp = tempfile.NamedTemporaryFile(suffix=".json.gz", delete=False)
        tmp.close()
        with gzip.open(tmp.name, "wb") as fh:
            fh.write(json.dumps(doc).encode("utf-8"))
        self.addCleanup(Path(tmp.name).unlink)
        return tmp.name

    def test_main_writes_sql_to_stdout(self):
        path = self._write(doc_with({"items": {"columns": ["id"], "rows": [[1]]}, "sources": {"columns": ["id"], "rows": [[2]]}}))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = d1_restore.main([path, "--table", "items"])
        self.assertEqual(code, 0)
        self.assertIn("INSERT OR REPLACE INTO items (id) VALUES (1);", out.getvalue())
        self.assertNotIn("INTO sources", out.getvalue())

    def test_main_rejects_bad_input(self):
        path = self._write(doc_with({"brain_events": {"columns": ["id"], "rows": [[1]]}}))
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(d1_restore.main([path]), 1)
            self.assertEqual(d1_restore.main(["/nonexistent/file.json.gz"]), 1)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("d1_restore_error", err.getvalue())


if __name__ == "__main__":
    unittest.main()
