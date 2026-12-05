"""Daily backup of operational D1 tables into the private Rubika vault channel.

Run: python -m agent.storage.d1_backup
Logs only status words, table names, counts and byte sizes.
"""

from __future__ import annotations

import gzip
import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

TABLES = (
    "agent_config",
    "sources",
    "items",
    "automation_queue",
    "ai_provider_state",
    "owner_digest_state",
    "owner_console_state",
    "panel_owner",
    "panel_links",
    "console_owners",
    "console_rules",
    "console_channels",
    "console_jobs",
    "failed_media",
    "art_members",
    "art_submissions",
    "dl_cache",
    "dl_members",
    "panel_state",
)

USER_AGENT = "rubika-agent-brain/1.0"
PAGE_LIMIT = 500
TIMEOUT_SECONDS = 30
MAX_GZIP_BYTES = 45 * 1024 * 1024
KEEP_BACKUPS = 7
MAX_INDEX_CHARS = 4000


class BackupError(Exception):
    """Carries one safe status line (no secrets, no row content)."""


def _say(line: str) -> None:
    print(line, flush=True)


def _find_provider(env):
    from agent.storage.vault_smoke import find_vault

    return find_vault(env)


class ApiClient:
    def __init__(self, session, base_url: str, token: str):
        self.session = session
        self.base_url = base_url.rstrip("/")
        self.headers = {
            "Authorization": "Bearer " + token,
            "User-Agent": USER_AGENT,
            "Content-Type": "application/json",
        }

    def post(self, path: str, payload: dict) -> dict:
        try:
            resp = self.session.post(
                self.base_url + path, json=payload, headers=self.headers, timeout=TIMEOUT_SECONDS
            )
        except Exception:
            raise BackupError("request_error") from None
        if getattr(resp, "status_code", 0) != 200:
            raise BackupError("http_" + str(getattr(resp, "status_code", 0)))
        try:
            data = resp.json()
        except Exception:
            raise BackupError("bad_response") from None
        if not isinstance(data, dict) or data.get("ok") is not True:
            raise BackupError("api_not_ok")
        return data


def fetch_table(api: ApiClient, table: str) -> dict:
    columns: list = []
    rows: list = []
    cursor = 0
    while True:
        data = api.post("/api/backup/page", {"table": table, "cursor": cursor, "limit": PAGE_LIMIT})
        page_rows = data.get("rows")
        if not isinstance(page_rows, list):
            raise BackupError("bad_rows")
        if not columns:
            page_cols = data.get("columns")
            if isinstance(page_cols, list) and all(isinstance(c, str) for c in page_cols):
                columns = list(page_cols)
        for row in page_rows:
            if not isinstance(row, dict):
                raise BackupError("bad_rows")
            if not columns:
                columns = list(row.keys())
            if set(row.keys()) - set(columns):
                raise BackupError("schema_mismatch")
            rows.append([row.get(c) for c in columns])
        next_cursor = data.get("next_cursor")
        if next_cursor is None:
            break
        if isinstance(next_cursor, bool) or not isinstance(next_cursor, int) or next_cursor <= cursor:
            raise BackupError("bad_cursor")
        cursor = next_cursor
    return {"columns": columns, "rows": rows}


def _parse_index(value) -> list:
    try:
        data = json.loads(value) if isinstance(value, str) and value.strip() else []
    except ValueError:
        return []
    if not isinstance(data, list):
        return []
    return [
        {"date": e["date"], "key": e["key"]}
        for e in data
        if isinstance(e, dict) and isinstance(e.get("date"), str) and isinstance(e.get("key"), str) and e["key"]
    ]


def plan_index(entries: list, date: str, key: str):
    """Returns (kept, removed): kept newest KEEP_BACKUPS (oldest first), removed keys to delete."""
    removed = [e["key"] for e in entries if e["date"] == date and e["key"] != key]
    others = [e for e in entries if e["date"] != date]
    merged = sorted(others + [{"date": date, "key": key}], key=lambda e: e["date"], reverse=True)
    kept = merged[:KEEP_BACKUPS]
    removed += [e["key"] for e in merged[KEEP_BACKUPS:] if e["key"] != key]
    kept.reverse()
    return kept, removed


def run(env, session=None, now=None) -> int:
    if not str(env.get("STORAGE_PROVIDERS_JSON") or "").strip():
        _say("d1_backup_vault_not_configured")
        return 0
    try:
        provider = _find_provider(env)
    except Exception:
        _say("d1_backup_vault_error")
        return 1
    if provider is None:
        _say("d1_backup_vault_not_configured")
        return 0

    base_url = str(env.get("AGENT_API_BASE_URL") or "").strip()
    token = str(env.get("AGENT_API_TOKEN") or "").strip()
    if not base_url or not token:
        _say("d1_backup_missing_env")
        return 1

    if session is None:
        import requests

        session = requests.Session()
    api = ApiClient(session, base_url, token)
    now = now or datetime.now(timezone.utc)
    date = now.strftime("%Y-%m-%d")

    tables = {}
    total_rows = 0
    for table in TABLES:
        try:
            tables[table] = fetch_table(api, table)
        except BackupError as exc:
            _say("d1_backup_table_failed " + table + " " + str(exc))
            return 1
        total_rows += len(tables[table]["rows"])

    doc = {"version": 1, "created_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "tables": tables}
    payload = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    del doc, tables

    with tempfile.TemporaryDirectory(prefix="d1_backup_") as tmp:
        path = Path(tmp) / ("d1_backup_" + date + ".json.gz")
        with gzip.open(path, "wb", compresslevel=9) as fh:
            fh.write(payload)
        del payload
        size = path.stat().st_size
        if size > MAX_GZIP_BYTES:
            _say("d1_backup_too_large bytes=" + str(size))
            return 1
        try:
            key = provider.upload(str(path), "backup")
        except Exception:
            _say("d1_backup_upload_failed")
            return 1
    if not isinstance(key, str) or not key:
        _say("d1_backup_upload_failed")
        return 1

    try:
        current = api.post("/api/backup/state", {"action": "get"})
        kept, removed = plan_index(_parse_index(current.get("value")), date, key)
        value = json.dumps(kept, ensure_ascii=False, separators=(",", ":"))
        if len(value) > MAX_INDEX_CHARS:
            raise BackupError("index_too_long")
        api.post("/api/backup/state", {"action": "set", "value": value})
    except BackupError:
        _say("d1_backup_index_failed")
        return 1

    delete_errors = 0
    for old_key in removed:
        try:
            provider.delete(old_key)
        except Exception:
            delete_errors += 1
    if removed:
        _say("d1_backup_deleted " + str(len(removed) - delete_errors) + " delete_errors " + str(delete_errors))

    _say(json.dumps({"ok": True, "tables": len(TABLES), "rows": total_rows, "bytes": size, "kept": len(kept)}))
    return 0


def main() -> int:
    try:
        return run(os.environ)
    except Exception:
        _say("d1_backup_failed")
        return 1


if __name__ == "__main__":
    sys.exit(main())
