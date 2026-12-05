// Node check for src/d1_guard.js (in-memory SQLite D1 shim). Run by tests/test_d1_guard.py.
import { DatabaseSync } from "node:sqlite";
import assert from "node:assert/strict";
import { RETENTION, d1SizeBytes, purgeOldRows, runD1Guard, usagePercent } from "../src/d1_guard.js";

function makeDB(sizeAfter) {
  const db = new DatabaseSync(":memory:");
  db.exec("CREATE TABLE panel_state (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT); CREATE TABLE panel_owner (id INTEGER PRIMARY KEY, chat_id TEXT);");
  db.exec("INSERT INTO panel_owner(id, chat_id) VALUES (1, 'b0OWNER')");
  const prepare = (sql) => {
    let bound = [];
    const st = {
      bind(...a) { bound = a; return st; },
      async first() { return db.prepare(sql).get(...bound) ?? null; },
      async run() {
        if (/^SELECT 1 AS ok/.test(sql)) return { meta: { size_after: sizeAfter } };
        const r = db.prepare(sql).run(...bound);
        return { meta: { changes: Number(r.changes) } };
      },
    };
    return st;
  };
  return { db, prepare };
}
const calls = [];
globalThis.fetch = async (url, opts) => { calls.push({ method: String(url).split("/").pop(), body: JSON.parse(opts.body) }); return new Response("{}", { status: 200 }); };
const iso = (daysAgo) => new Date(Date.now() - daysAgo * 86400000).toISOString();
const sql = (daysAgo) => new Date(Date.now() - daysAgo * 86400000).toISOString().replace("T", " ").slice(0, 19);

function seed(d) {
  d.exec("CREATE TABLE ai_provider_calls (call_id TEXT PRIMARY KEY, started_at TEXT); CREATE TABLE brain_events (id INTEGER PRIMARY KEY, created_at TEXT); CREATE TABLE owner_digest_events (id INTEGER PRIMARY KEY, occurred_at TEXT); CREATE TABLE owner_console_updates (update_id TEXT PRIMARY KEY, created_at TEXT); CREATE TABLE panel_events (event_key TEXT PRIMARY KEY, created_at TEXT); CREATE TABLE ai_usage_daily (usage_day TEXT PRIMARY KEY, request_count INTEGER); CREATE TABLE items (id INTEGER PRIMARY KEY, created_at TEXT);");
  d.prepare("INSERT INTO ai_provider_calls VALUES ('old', ?), ('new', ?), ('bad', 'not-a-date')").run(iso(40), iso(1));
  d.prepare("INSERT INTO brain_events(created_at) VALUES (?), (?)").run(iso(100), iso(2));
  d.prepare("INSERT INTO owner_digest_events(occurred_at) VALUES (?), (?)").run(iso(45), iso(3));
  d.prepare("INSERT INTO owner_console_updates VALUES ('a', ?), ('b', ?)").run(iso(35), iso(1));
  d.prepare("INSERT INTO panel_events VALUES ('x', ?), ('y', ?)").run(sql(20), sql(1));
  d.prepare("INSERT INTO ai_usage_daily VALUES (?, 5), (?, 5)").run(sql(120).slice(0, 10), sql(0).slice(0, 10));
  d.prepare("INSERT INTO items(created_at) VALUES (?)").run(iso(500));
}
const count = (d, t) => d.prepare(`SELECT COUNT(*) c FROM ${t}`).get().c;

// 1. purge deletes only old log rows, keeps new and unparsable rows, never touches items
{
  const { db, prepare } = makeDB(1000); seed(db); const env = { DB: { prepare } };
  const removed = await purgeOldRows(env);
  assert.deepEqual(removed, { ai_provider_calls: 1, brain_events: 1, owner_digest_events: 1, owner_console_updates: 1, panel_events: 1, ai_usage_daily: 1 });
  assert.equal(count(db, "ai_provider_calls"), 2);
  assert.equal(count(db, "items"), 1);
}
// 2. a missing table is skipped, not fatal
{
  const { db, prepare } = makeDB(1000); db.exec("CREATE TABLE brain_events (id INTEGER PRIMARY KEY, created_at TEXT)");
  db.prepare("INSERT INTO brain_events(created_at) VALUES (?)").run(iso(100));
  assert.deepEqual(await purgeOldRows({ DB: { prepare } }), { brain_events: 1 });
}
// 3. batches: more than one batch of old rows is purged
{
  const { db, prepare } = makeDB(1000); db.exec("CREATE TABLE brain_events (id INTEGER PRIMARY KEY, created_at TEXT)");
  const ins = db.prepare("INSERT INTO brain_events(created_at) VALUES (?)"); for (let i = 0; i < 1100; i += 1) ins.run(iso(100));
  assert.deepEqual(await purgeOldRows({ DB: { prepare } }), { brain_events: 1100 });
  assert.equal(count(db, "brain_events"), 0);
}
// 4. size and percent (default limit 500 MB, override with D1_LIMIT_MB)
{
  const { prepare } = makeDB(4198400);
  assert.equal(await d1SizeBytes({ DB: { prepare } }), 4198400);
  assert.equal(usagePercent(4198400, {}), 0.8);
  assert.equal(usagePercent(2621440, { D1_LIMIT_MB: "4" }), 62.5);
  assert.equal(usagePercent(null, {}), null);
  assert.equal(await d1SizeBytes({ DB: { prepare: makeDB(undefined).prepare } }), null);
}
// 5. daily guard: runs once per day, no warning when small
{
  const { db, prepare } = makeDB(4198400); seed(db); const env = { DB: { prepare }, RUBIKA_TOKEN: "T" };
  const first = await runD1Guard(env, new Date("2026-12-05T10:00:00Z"));
  assert.equal(first.ran, true); assert.equal(first.percent, 0.8);
  assert.equal((await runD1Guard(env, new Date("2026-12-05T20:00:00Z"))).skipped, "already_ran");
  assert.equal(calls.length, 0);
  assert.equal(db.prepare("SELECT value FROM panel_state WHERE key='d1_size_bytes'").get().value, "4198400");
}
// 6. warning at >=70%, once per day, to the owner only
{
  calls.length = 0;
  const { db, prepare } = makeDB(400 * 1048576); seed(db); const env = { DB: { prepare }, RUBIKA_TOKEN: "T" };
  await runD1Guard(env, new Date("2026-12-06T10:00:00Z"));
  assert.equal(calls.length, 1); assert.equal(calls[0].method, "sendMessage"); assert.equal(calls[0].body.chat_id, "b0OWNER");
  assert.match(calls[0].body.text, /80/);
  db.prepare("UPDATE panel_state SET value='x' WHERE key='d1_guard_day'").run();
  await runD1Guard(env, new Date("2026-12-06T22:00:00Z"));
  assert.equal(calls.length, 1);
}
// 7. kill switch and no database
{
  assert.deepEqual(await runD1Guard({}), { skipped: "no_db" });
  assert.deepEqual(await runD1Guard({ DB: {}, RUBIKA_D1_GUARD: "off" }), { skipped: "off" });
}
// 8. retention only lists log tables
assert.ok(!RETENTION.some((r) => ["items", "automation_queue", "runs", "delivery_attempts", "panel_state"].includes(r.table)));
console.log("all checks passed");
