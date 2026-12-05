// Read-only paging API over operational D1 tables, used by the daily vault backup job.
// The only D1 write is the panel_state key "d1_backup_index".

export const BACKUP_TABLES = Object.freeze([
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
]);

const INDEX_KEY = "d1_backup_index";
const SECRET_KEY_RE = /token|secret|password|invite|hash/i;
const MAX_LIMIT = 500;
const MAX_STATE_CHARS = 4000;

function json(obj, status = 200) {
  return new Response(JSON.stringify(obj), {
    status,
    headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" },
  });
}

function safeEqual(a, b) {
  const x = String(a);
  const y = String(b);
  let diff = x.length ^ y.length;
  const n = Math.max(x.length, y.length);
  for (let i = 0; i < n; i++) {
    diff |= (x.charCodeAt(i) || 0) ^ (y.charCodeAt(i) || 0);
  }
  return diff === 0;
}

function isMissingTable(err) {
  return /no such table/i.test(String((err && err.message) || err || ""));
}

async function handlePage(body, env) {
  const tableIndex = BACKUP_TABLES.indexOf(typeof body.table === "string" ? body.table : "");
  if (tableIndex < 0) return json({ ok: false, error: "table_not_allowed" }, 400);
  const table = BACKUP_TABLES[tableIndex];

  const cursor = body.cursor === undefined || body.cursor === null ? 0 : body.cursor;
  if (!Number.isSafeInteger(cursor) || cursor < 0) return json({ ok: false, error: "bad_cursor" }, 400);
  const limit = body.limit === undefined || body.limit === null ? MAX_LIMIT : body.limit;
  if (!Number.isSafeInteger(limit) || limit < 1 || limit > MAX_LIMIT) return json({ ok: false, error: "bad_limit" }, 400);

  let results;
  try {
    const res = await env.DB
      .prepare(`SELECT rowid AS _rid, * FROM ${table} WHERE rowid > ? ORDER BY rowid LIMIT ?`)
      .bind(cursor, limit)
      .all();
    results = (res && res.results) || [];
  } catch (err) {
    if (isMissingTable(err)) return json({ ok: true, columns: [], rows: [], next_cursor: null });
    return json({ ok: false, error: "query_failed" }, 500);
  }

  let columns = [];
  const rows = [];
  for (const raw of results) {
    const row = {};
    for (const [k, v] of Object.entries(raw)) {
      if (k !== "_rid") row[k] = v;
    }
    if (columns.length === 0) columns = Object.keys(row);
    if (table === "panel_state") {
      const key = String(row.key ?? "");
      if (key === INDEX_KEY || SECRET_KEY_RE.test(key)) continue;
    }
    rows.push(row);
  }
  const last = results.length ? results[results.length - 1]._rid : null;
  const nextCursor = results.length === limit && Number.isSafeInteger(last) ? last : null;
  return json({ ok: true, columns, rows, next_cursor: nextCursor });
}

async function handleState(body, env) {
  if (body.action === "get") {
    try {
      const row = await env.DB.prepare("SELECT value FROM panel_state WHERE key = ?").bind(INDEX_KEY).first();
      return json({ ok: true, value: row && typeof row.value === "string" ? row.value : "" });
    } catch (err) {
      if (isMissingTable(err)) return json({ ok: true, value: "" });
      return json({ ok: false, error: "state_failed" }, 500);
    }
  }
  if (body.action === "set") {
    if (typeof body.value !== "string") return json({ ok: false, error: "bad_value" }, 400);
    if (body.value.length > MAX_STATE_CHARS) return json({ ok: false, error: "value_too_long" }, 400);
    try {
      await env.DB
        .prepare(
          "INSERT INTO panel_state(key,value,updated_at) VALUES(?,?,datetime('now')) ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at"
        )
        .bind(INDEX_KEY, body.value)
        .run();
      return json({ ok: true, value: body.value });
    } catch (err) {
      return json({ ok: false, error: "state_failed" }, 500);
    }
  }
  return json({ ok: false, error: "bad_action" }, 400);
}

export async function handleBackupApi(request, env) {
  let pathname;
  try {
    pathname = new URL(request.url).pathname;
  } catch (err) {
    return null;
  }
  if (!pathname.startsWith("/api/backup/")) return null;
  try {
    const token = String(env.AGENT_API_TOKEN || "");
    if (request.method !== "POST" || token.length < 32 || !safeEqual(request.headers.get("authorization") || "", "Bearer " + token)) {
      return json({ ok: false, error: "unauthorized" }, 401);
    }
    if (pathname !== "/api/backup/page" && pathname !== "/api/backup/state") {
      return json({ ok: false, error: "not_found" }, 404);
    }
    if (!env.DB) return json({ ok: false, error: "db_unavailable" }, 500);
    let body;
    try {
      body = await request.json();
    } catch (err) {
      return json({ ok: false, error: "bad_json" }, 400);
    }
    if (!body || typeof body !== "object" || Array.isArray(body)) return json({ ok: false, error: "bad_json" }, 400);
    if (pathname === "/api/backup/page") return await handlePage(body, env);
    return await handleState(body, env);
  } catch (err) {
    return json({ ok: false, error: "internal_error" }, 500);
  }
}
