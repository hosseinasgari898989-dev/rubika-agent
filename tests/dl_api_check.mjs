// Node check for src/dl_api.js (in-memory SQLite D1 shim, mocked fetch). Run by tests/test_dl_api.py.
import { DatabaseSync } from "node:sqlite";
import assert from "node:assert/strict";
import { handleDlApi } from "../src/dl_api.js";
import { resetDlTablesFlagForTests } from "../src/dl_intake.js";

const TOKEN = "t".repeat(40);
function makeDB() {
  const db = new DatabaseSync(":memory:");
  db.exec("CREATE TABLE panel_state (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT); CREATE TABLE panel_events (event_key TEXT PRIMARY KEY, created_at TEXT DEFAULT CURRENT_TIMESTAMP);");
  const prepare = (sql) => {
    let bound = [];
    const st = {
      bind(...a) { bound = a; return st; },
      async first() { return db.prepare(sql).get(...bound) ?? null; },
      async all() { return { results: db.prepare(sql).all(...bound).map((r) => ({ ...r })) }; },
      async run() { const r = db.prepare(sql).run(...bound); return { meta: { changes: Number(r.changes) } }; },
      _run() { return db.prepare(sql).run(...bound); },
    };
    return st;
  };
  return { db, prepare, async batch(stmts) { for (const s of stmts) s._run(); return []; } };
}
let calls = [];
globalThis.fetch = async (url, opts) => { calls.push({ method: String(url).split("/").pop(), body: JSON.parse(opts.body) }); return new Response(JSON.stringify({ status: "OK", data: {} }), { status: 200 }); };
const rubika = (m) => calls.filter((c) => c.method === m);

async function fresh() {
  resetDlTablesFlagForTests(); calls = [];
  const env = { DB: makeDB(), RUBIKA_TOKEN: "x".repeat(32), AGENT_API_TOKEN: TOKEN };
  await handleDlApi(req("/api/dl/next", {}), env); // creates the tables
  return env;
}
const req = (path, body, auth = "Bearer " + TOKEN, method = "POST") => new Request("https://w.example" + path, { method, headers: { authorization: auth, "content-type": "application/json" }, body: method === "POST" ? JSON.stringify(body) : undefined });
const call = async (env, path, body) => { const r = await handleDlApi(req(path, body), env); return { status: r.status, body: await r.json() }; };
const addJob = (env, over = {}) => env.DB.db.prepare("INSERT INTO dl_jobs(key,platform,canonical,needs_resolve,chat_id,reply_mid,status_mid,sender,status,created_at,claimed_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)")
  .run(over.key || "ig:ABCDE12345", over.platform || "instagram", over.canonical || "https://www.instagram.com/reel/ABCDE12345/", over.needs ?? 0, "g0X", over.reply_mid || "m1", Object.hasOwn(over, "status_mid") ? over.status_mid : "st1", over.sender || "u0A", over.status || "queued", over.created ?? Date.now(), over.claimed ?? null);
const job = (env, id) => env.DB.db.prepare("SELECT * FROM dl_jobs WHERE id = ?").get(id);

// Auth and routing.
{
  const env = await fresh();
  assert.equal(await handleDlApi(new Request("https://w.example/api/art/next", { method: "POST" }), env), null);
  assert.equal((await handleDlApi(req("/api/dl/next", {}, "Bearer wrong"), env)).status, 401);
  assert.equal((await handleDlApi(req("/api/dl/next", {}, "Bearer " + TOKEN, "GET"), env)).status, 401);
  assert.equal((await handleDlApi(req("/api/dl/zzz", {}), env)).status, 404);
}
// next: claims the oldest queued job once; ignores expired ones.
{
  const env = await fresh();
  assert.equal((await call(env, "/api/dl/next", {})).body.item, null);
  addJob(env, { key: "ig:OLD1234567", created: Date.now() - 31 * 60000 });
  addJob(env, { key: "ig:AAAAA11111" }); addJob(env, { key: "ig:BBBBB22222" });
  const a = (await call(env, "/api/dl/next", {})).body.item;
  assert.equal(a.key, "ig:AAAAA11111"); assert.equal(a.url, "https://www.instagram.com/reel/ABCDE12345/"); assert.equal(a.needs_resolve, false);
  assert.equal(a.chat_id, "g0X"); assert.equal(a.reply_mid, "m1");
  assert.equal(job(env, a.id).status, "running"); assert.equal(job(env, a.id).tries, 1);
  const b = (await call(env, "/api/dl/next", {})).body.item; assert.equal(b.key, "ig:BBBBB22222");
  assert.equal((await call(env, "/api/dl/next", {})).body.item, null);
}
// Happy path: running -> sending -> done writes the cache (and resolved key), deletes the status message.
{
  const env = await fresh(); addJob(env); const { body: { item } } = await call(env, "/api/dl/next", {});
  assert.equal((await call(env, "/api/dl/mark", { id: item.id, status: "done", file_id: "f1" })).body.updated, false, "cannot finish without sending");
  assert.equal((await call(env, "/api/dl/mark", { id: item.id, status: "sending" })).body.updated, true);
  assert.equal((await call(env, "/api/dl/mark", { id: item.id, status: "sending" })).body.updated, false);
  assert.equal((await call(env, "/api/dl/mark", { id: item.id, status: "done", file_id: "f1", resolved_key: "ig:REALCODE12" })).body.updated, true);
  assert.equal(job(env, item.id).status, "done"); assert.equal(job(env, item.id).file_id, "f1");
  const keys = env.DB.db.prepare("SELECT key,file_id FROM dl_cache ORDER BY key").all().map((r) => r.key + "=" + r.file_id);
  assert.deepEqual(keys, ["ig:ABCDE12345=f1", "ig:REALCODE12=f1"]);
  assert.equal(rubika("deleteMessage").length, 1); assert.equal(rubika("deleteMessage")[0].body.message_id, "st1");
  // a bad resolved_key is ignored, a missing file_id is rejected
  addJob(env, { key: "ig:CCCCC33333" }); const c = (await call(env, "/api/dl/next", {})).body.item;
  await call(env, "/api/dl/mark", { id: c.id, status: "sending" });
  assert.equal((await call(env, "/api/dl/mark", { id: c.id, status: "done" })).status, 400);
  await call(env, "/api/dl/mark", { id: c.id, status: "done", file_id: "f2", resolved_key: "../../x" });
  assert.equal(env.DB.db.prepare("SELECT COUNT(*) c FROM dl_cache").get().c, 3);
}
// A multi-photo post is never cached (a cache hit would resend only one picture).
{
  const env = await fresh(); addJob(env, { key: "tt:7301234567890123456" }); const { body: { item } } = await call(env, "/api/dl/next", {});
  await call(env, "/api/dl/mark", { id: item.id, status: "sending" });
  assert.equal((await call(env, "/api/dl/mark", { id: item.id, status: "done", file_id: "p1", no_cache: true })).body.updated, true);
  assert.equal(job(env, item.id).status, "done");
  assert.equal(env.DB.db.prepare("SELECT COUNT(*) c FROM dl_cache").get().c, 0);
}
// failed: edits the status message, refunds the member limit, only from running.
{
  const env = await fresh(); addJob(env);
  env.DB.db.exec("INSERT INTO dl_members(user_guid,last_at) VALUES('u0A', 999)");
  const { body: { item } } = await call(env, "/api/dl/next", {});
  assert.equal((await call(env, "/api/dl/mark", { id: item.id, status: "failed", error: "login_required" })).body.updated, true);
  assert.equal(job(env, item.id).status, "failed"); assert.equal(job(env, item.id).error, "login_required");
  assert.equal(env.DB.db.prepare("SELECT last_at FROM dl_members WHERE user_guid='u0A'").get().last_at, 0);
  assert.match(rubika("editMessageText")[0].body.text, /خصوصی/);
  assert.equal((await call(env, "/api/dl/mark", { id: item.id, status: "failed", error: "x" })).body.updated, false);
  // unknown/odd error codes fall back to the generic text and a safe code
  addJob(env, { key: "ig:DDDDD44444" }); const d = (await call(env, "/api/dl/next", {})).body.item;
  await call(env, "/api/dl/mark", { id: d.id, status: "failed", error: "DROP TABLE;" });
  assert.equal(job(env, d.id).error, "download_failed");
  assert.match(rubika("editMessageText")[1].body.text, /دانلود انجام نشد/);
}
// A failed job cannot be flipped after posting started.
{
  const env = await fresh(); addJob(env); const { body: { item } } = await call(env, "/api/dl/next", {});
  await call(env, "/api/dl/mark", { id: item.id, status: "sending" });
  assert.equal((await call(env, "/api/dl/mark", { id: item.id, status: "failed", error: "x" })).body.updated, false);
  assert.equal((await call(env, "/api/dl/mark", { id: item.id, status: "uncertain" })).body.updated, true);
  assert.equal(job(env, item.id).status, "uncertain"); assert.match(rubika("editMessageText").pop().body.text, /نامعلوم/);
  assert.equal(env.DB.db.prepare("SELECT COUNT(*) c FROM dl_cache").get().c, 0);
}
// A job stuck in "sending" becomes uncertain on the next claim (never re-sent).
{
  const env = await fresh(); addJob(env, { status: "sending", claimed: Date.now() - 31 * 60000 });
  await call(env, "/api/dl/next", {});
  assert.equal(job(env, 1).status, "uncertain"); assert.equal(rubika("editMessageText").length, 1);
}
// bad requests
{
  const env = await fresh();
  assert.equal((await call(env, "/api/dl/mark", { id: "x", status: "done" })).status, 400);
  assert.equal((await call(env, "/api/dl/mark", { id: 1, status: "nope" })).status, 400);
}
// YouTube quality suffix stays the primary cache key; it survives next -> done.
{
  const env = await fresh();
  addJob(env, { key: "yt:abcdefghijk:720", platform: "youtube", canonical: "https://www.youtube.com/watch?v=abcdefghijk", sender: "u0YT" });
  const { body: { item } } = await call(env, "/api/dl/next", {});
  assert.equal(item.key, "yt:abcdefghijk:720");
  await call(env, "/api/dl/mark", { id: item.id, status: "sending" });
  assert.equal((await call(env, "/api/dl/mark", { id: item.id, status: "done", file_id: "ytfile" })).body.updated, true);
  assert.deepEqual(env.DB.db.prepare("SELECT key,file_id FROM dl_cache").all().map((row) => row.key + "=" + row.file_id), ["yt:abcdefghijk:720=ytfile"]);
}
// A failed YouTube job refunds only its independent YouTube throttle counter.
{
  const env = await fresh();
  addJob(env, { key: "yt:abcdefghijk:480", platform: "youtube", sender: "u0YT" });
  env.DB.db.exec("INSERT INTO dl_members(user_guid,last_at) VALUES('u0YT',111),('yt|u0YT',222)");
  const { body: { item } } = await call(env, "/api/dl/next", {});
  assert.equal((await call(env, "/api/dl/mark", { id: item.id, status: "failed", error: "download_failed" })).body.updated, true);
  assert.equal(env.DB.db.prepare("SELECT last_at FROM dl_members WHERE user_guid='yt|u0YT'").get().last_at, 0);
  assert.equal(env.DB.db.prepare("SELECT last_at FROM dl_members WHERE user_guid='u0YT'").get().last_at, 111);
}
// Jobs without a dedicated status message report failure with one reply to the original request.
{
  const env = await fresh(); addJob(env, { status_mid: null, reply_mid: "original-link" });
  const { body: { item } } = await call(env, "/api/dl/next", {});
  assert.equal((await call(env, "/api/dl/mark", { id: item.id, status: "failed", error: "download_failed" })).body.updated, true);
  assert.equal(rubika("sendMessage").length, 1);
  assert.equal(rubika("sendMessage")[0].body.reply_to_message_id, "original-link");
  assert.equal(rubika("editMessageText").length, 0);
}
{
  const env = await fresh(); addJob(env, { status_mid: null, reply_mid: "stuck-original", status: "sending", claimed: Date.now() - 31 * 60000 });
  await call(env, "/api/dl/next", {});
  assert.equal(rubika("sendMessage").length, 1);
  assert.equal(rubika("sendMessage")[0].body.reply_to_message_id, "stuck-original");
  assert.equal(rubika("editMessageText").length, 0);
}
{
  const env = await fresh(); addJob(env, { status_mid: null, reply_mid: "uncertain-original" });
  const { body: { item } } = await call(env, "/api/dl/next", {});
  await call(env, "/api/dl/mark", { id: item.id, status: "sending" });
  assert.equal((await call(env, "/api/dl/mark", { id: item.id, status: "uncertain" })).body.updated, true);
  assert.equal(rubika("sendMessage").length, 1);
  assert.equal(rubika("sendMessage")[0].body.reply_to_message_id, "uncertain-original");
  assert.equal(rubika("editMessageText").length, 0);
}

console.log("dl_api: all checks passed");
