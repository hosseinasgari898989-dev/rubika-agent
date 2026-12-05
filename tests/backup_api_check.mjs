import { DatabaseSync } from "node:sqlite";
import assert from "node:assert/strict";
import { handleBackupApi, BACKUP_TABLES } from "../src/backup_api.js";

function makeDB() { const db = new DatabaseSync(":memory:"); db.exec("CREATE TABLE panel_state (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT);"); const prepare = (sql) => { let bound = []; const st = { bind(...a) { bound = a; return st; }, async first() { return db.prepare(sql).get(...bound) ?? null; }, async all() { return { results: db.prepare(sql).all(...bound).map((r) => ({ ...r })) }; }, async run() { const r = db.prepare(sql).run(...bound); return { meta: { changes: Number(r.changes) } }; } }; return st; }; return { db, prepare }; }

const TOKEN = "t".repeat(40);
const BASE = "https://example.test";

function req(path, body, { method = "POST", auth = "Bearer " + TOKEN, raw } = {}) {
  const headers = { "content-type": "application/json" };
  if (auth !== null) headers.authorization = auth;
  const init = { method, headers };
  if (method !== "GET" && method !== "HEAD") init.body = raw !== undefined ? raw : JSON.stringify(body ?? {});
  return new Request(BASE + path, init);
}

async function call(env, path, body, opts) {
  const res = await handleBackupApi(req(path, body, opts), env);
  if (res === null) return { status: null, data: null };
  assert.match(res.headers.get("content-type") || "", /application\/json/);
  return { status: res.status, data: await res.json() };
}

let checks = 0;
async function check(name, fn) {
  await fn();
  checks += 1;
  console.log("ok - " + name);
}

const shim = makeDB();
const env = { DB: shim, AGENT_API_TOKEN: TOKEN };

shim.db.exec("CREATE TABLE items (id INTEGER PRIMARY KEY, title TEXT, n REAL);");
const ins = shim.db.prepare("INSERT INTO items (title, n) VALUES (?, ?)");
for (let i = 1; i <= 1200; i++) ins.run("item " + i, i / 2);

shim.db.exec(`INSERT INTO panel_state(key,value,updated_at) VALUES
  ('ui_lang','fa','x'),('bot_token','A','x'),('Owner_Secret','B','x'),('admin_password','C','x'),
  ('invite_code','D','x'),('pass_hash','E','x'),('d1_backup_index','[]','x'),('theme','dark','x');`);

await check("non-backup paths return null", async () => {
  const r = await call(env, "/api/dl/x", {});
  assert.equal(r.status, null);
  const r2 = await call(env, "/api/backupx", {});
  assert.equal(r2.status, null);
});

await check("auth failures -> 401", async () => {
  for (const auth of [null, "", "Bearer wrong", "Bearer " + TOKEN + "x", TOKEN]) {
    const r = await call(env, "/api/backup/page", { table: "items" }, { auth });
    assert.equal(r.status, 401);
    assert.deepEqual(r.data, { ok: false, error: "unauthorized" });
  }
  const shortEnv = { DB: shim, AGENT_API_TOKEN: "short" };
  const r = await call(shortEnv, "/api/backup/page", { table: "items" }, { auth: "Bearer short" });
  assert.equal(r.status, 401);
  const noTok = { DB: shim };
  assert.equal((await call(noTok, "/api/backup/page", { table: "items" }, { auth: "Bearer " })).status, 401);
});

await check("other methods -> 401, unknown paths -> 404", async () => {
  for (const method of ["GET", "PUT", "DELETE"]) {
    assert.equal((await call(env, "/api/backup/page", { table: "items" }, { method })).status, 401);
  }
  for (const p of ["/api/backup/", "/api/backup/other", "/api/backup/page/x"]) {
    const r = await call(env, p, {});
    assert.equal(r.status, 404);
    assert.equal(r.data.ok, false);
  }
});

await check("bad json -> 400", async () => {
  assert.equal((await call(env, "/api/backup/page", null, { raw: "{bad" })).status, 400);
  assert.equal((await call(env, "/api/backup/page", null, { raw: "[1]" })).status, 400);
});

await check("unknown or excluded table -> 400", async () => {
  for (const table of ["ai_provider_calls", "brain_events", "dl_jobs", "sqlite_master", "items; DROP TABLE items", "", 5, null]) {
    const r = await call(env, "/api/backup/page", { table });
    assert.equal(r.status, 400);
    assert.equal(r.data.error, "table_not_allowed");
  }
});

await check("bad cursor / limit -> 400", async () => {
  for (const cursor of [-1, 1.5, "0", "1 OR 1=1"]) assert.equal((await call(env, "/api/backup/page", { table: "items", cursor })).status, 400);
  for (const limit of [0, 501, 2.5, "10"]) assert.equal((await call(env, "/api/backup/page", { table: "items", limit })).status, 400);
});

await check("paging 1200 rows in 3 pages", async () => {
  let cursor = 0;
  const seen = [];
  let pages = 0;
  while (true) {
    const r = await call(env, "/api/backup/page", { table: "items", cursor });
    assert.equal(r.status, 200);
    assert.equal(r.data.ok, true);
    pages += 1;
    assert.deepEqual(r.data.columns, ["id", "title", "n"]);
    for (const row of r.data.rows) {
      assert.equal(row._rid, undefined);
      seen.push(row.id);
    }
    if (r.data.next_cursor === null) break;
    assert.equal(r.data.next_cursor, seen[seen.length - 1]);
    cursor = r.data.next_cursor;
  }
  assert.equal(pages, 3);
  assert.equal(seen.length, 1200);
  assert.deepEqual(seen, Array.from({ length: 1200 }, (_, i) => i + 1));
  const small = await call(env, "/api/backup/page", { table: "items", cursor: 10, limit: 5 });
  assert.deepEqual(small.data.rows.map((r) => r.id), [11, 12, 13, 14, 15]);
  assert.equal(small.data.next_cursor, 15);
});

await check("missing table -> ok with empty rows", async () => {
  const r = await call(env, "/api/backup/page", { table: "dl_cache" });
  assert.equal(r.status, 200);
  assert.deepEqual(r.data, { ok: true, columns: [], rows: [], next_cursor: null });
});

await check("panel_state secret-like keys and index key filtered", async () => {
  const r = await call(env, "/api/backup/page", { table: "panel_state" });
  assert.equal(r.status, 200);
  assert.deepEqual(r.data.rows.map((x) => x.key).sort(), ["theme", "ui_lang"]);
  assert.deepEqual(r.data.columns, ["key", "value", "updated_at"]);
  const paged = await call(env, "/api/backup/page", { table: "panel_state", limit: 2 });
  assert.deepEqual(paged.data.rows.map((x) => x.key), ["ui_lang"]);
  assert.equal(paged.data.next_cursor, 2);
});

await check("state get/set round trip and 4000-char limit", async () => {
  let r = await call(env, "/api/backup/state", { action: "get" });
  assert.deepEqual(r.data, { ok: true, value: "[]" });
  const v = JSON.stringify([{ date: "2026-12-05", key: "/Rubika-Agent/backup/@rb/1/2/x.json.gz" }]);
  r = await call(env, "/api/backup/state", { action: "set", value: v });
  assert.deepEqual(r.data, { ok: true, value: v });
  r = await call(env, "/api/backup/state", { action: "get" });
  assert.equal(r.data.value, v);
  const max = "x".repeat(4000);
  assert.equal((await call(env, "/api/backup/state", { action: "set", value: max })).status, 200);
  r = await call(env, "/api/backup/state", { action: "set", value: max + "y" });
  assert.equal(r.status, 400);
  assert.equal(r.data.error, "value_too_long");
  assert.equal((await call(env, "/api/backup/state", { action: "get" })).data.value, max);
  assert.equal((await call(env, "/api/backup/state", { action: "set", value: 5 })).status, 400);
  assert.equal((await call(env, "/api/backup/state", { action: "delete" })).status, 400);
  assert.equal((await call(env, "/api/backup/state", { action: "set", key: "bot_token", value: "z" })).status, 200);
  assert.equal(shim.db.prepare("SELECT value FROM panel_state WHERE key='bot_token'").get().value, "A");
  const keys = shim.db.prepare("SELECT key FROM panel_state ORDER BY key").all().map((x) => x.key);
  assert.equal(keys.length, 8);
});

await check("state get on empty DB returns empty string", async () => {
  const fresh = { DB: makeDB(), AGENT_API_TOKEN: TOKEN };
  assert.deepEqual((await call(fresh, "/api/backup/state", { action: "get" })).data, { ok: true, value: "" });
});

await check("fails soft on DB errors", async () => {
  const broken = { AGENT_API_TOKEN: TOKEN, DB: { prepare() { throw new Error("boom"); } } };
  const r = await call(broken, "/api/backup/page", { table: "items" });
  assert.equal(r.status, 500);
  assert.equal(r.data.ok, false);
  assert.equal((await call({ AGENT_API_TOKEN: TOKEN }, "/api/backup/page", { table: "items" })).status, 500);
});

await check("allowlist has 19 tables and no log tables", async () => {
  assert.equal(BACKUP_TABLES.length, 19);
  for (const t of ["ai_provider_calls", "brain_events", "owner_digest_events", "owner_console_updates", "panel_events", "ai_usage_daily", "runs", "delivery_attempts", "dl_jobs", "art_group_msgs", "console_owner_invites"]) {
    assert.ok(!BACKUP_TABLES.includes(t));
  }
});

console.log(`${checks} checks, all checks passed`);
