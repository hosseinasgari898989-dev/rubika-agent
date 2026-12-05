"""Turn a vault backup (d1_backup_YYYY-MM-DD.json.gz) into a reviewable restore.sql.

Run: python -m agent.storage.d1_restore <backup.json.gz> [--table NAME ...] > restore.sql
This tool NEVER executes SQL and never connects to anything.
"""

from __future__ import annotations

import argparse
import gzip
import json
import math
import re
import sys

from agent.storage.d1_backup import TABLES

NAME_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
_CONTROL = {"\n": "char(10)", "\r": "char(13)", "\x00": "char(0)"}


class RestoreError(Exception):
    pass


def sql_literal(value) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            raise RestoreError("non_finite_number")
        return repr(value)
    if isinstance(value, str):
        parts = []
        buf = []
        for ch in value:
            if ch in _CONTROL:
                if buf:
                    parts.append("'" + "".join(buf).replace("'", "''") + "'")
                    buf = []
                parts.append(_CONTROL[ch])
            else:
                buf.append(ch)
        if buf or not parts:
            parts.append("'" + "".join(buf).replace("'", "''") + "'")
        return " || ".join(parts)
    raise RestoreError("unsupported_value_type")


def _check_name(name, kind: str) -> str:
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise RestoreError("invalid_" + kind + "_name")
    return name


def build_sql(doc, only_tables=None) -> str:
    if not isinstance(doc, dict) or doc.get("version") != 1 or not isinstance(doc.get("tables"), dict):
        raise RestoreError("invalid_backup_document")
    tables = doc["tables"]
    for name in tables:
        _check_name(name, "table")
        if name not in TABLES:
            raise RestoreError("table_not_allowed")
    wanted = list(TABLES)
    if only_tables:
        for name in only_tables:
            _check_name(name, "table")
            if name not in TABLES:
                raise RestoreError("table_not_allowed")
        wanted = [t for t in TABLES if t in set(only_tables)]

    lines = [
        "-- RubikaAgent D1 restore script (generated, NOT executed).",
        "-- Backup created_at: " + str(doc.get("created_at", "unknown")).replace("\n", " "),
        "-- A human MUST review this file before applying it. It overwrites rows with the same primary key.",
        "-- Tables must already exist. Apply with:",
        "--   npx wrangler d1 execute rubika-agent-db --remote --file restore.sql",
    ]
    for table in wanted:
        if table not in tables:
            continue
        data = tables[table]
        if not isinstance(data, dict) or not isinstance(data.get("columns"), list) or not isinstance(data.get("rows"), list):
            raise RestoreError("invalid_table_data")
        columns = [_check_name(c, "column") for c in data["columns"]]
        if len(set(columns)) != len(columns):
            raise RestoreError("duplicate_column")
        lines.append("-- table " + table + ": " + str(len(data["rows"])) + " rows")
        if not data["rows"]:
            continue
        if not columns:
            raise RestoreError("missing_columns")
        col_sql = ", ".join(columns)
        for row in data["rows"]:
            if not isinstance(row, list) or len(row) != len(columns):
                raise RestoreError("row_width_mismatch")
            values = ", ".join(sql_literal(v) for v in row)
            lines.append("INSERT OR REPLACE INTO " + table + " (" + col_sql + ") VALUES (" + values + ");")
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m agent.storage.d1_restore")
    parser.add_argument("backup", help="path to d1_backup_YYYY-MM-DD.json.gz")
    parser.add_argument("--table", action="append", default=[], help="restore only this table (repeatable)")
    args = parser.parse_args(argv)
    try:
        with gzip.open(args.backup, "rb") as fh:
            doc = json.loads(fh.read().decode("utf-8"))
    except (OSError, ValueError, EOFError):
        print("d1_restore_error unreadable_backup", file=sys.stderr)
        return 1
    try:
        sql = build_sql(doc, args.table)
    except RestoreError as exc:
        print("d1_restore_error " + str(exc), file=sys.stderr)
        return 1
    out = sys.stdout
    if hasattr(out, "reconfigure"):
        try:
            out.reconfigure(encoding="utf-8")
        except Exception:
            pass
    out.write(sql)
    out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
