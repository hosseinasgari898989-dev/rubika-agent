// Node check for upload_mode.js, error_log.js and the song link flow. Run by tests/test_smart_upload.py.
import { DatabaseSync } from "node:sqlite";
import assert from "node:assert/strict";
import { handleSongApi } from "../src/song_api.js";
import { handleDlApi } from "../src/dl_api.js";
import { runSongOwnerCommand, ensureSongTables, resetSongTablesForTests } from "../src/song_intake.js";
import { ensureDlTables, resetDlTablesFlagForTests } from "../src/dl_intake.js";
import { handleErrorLogApi, logError, scrub, DAILY_CAP } from "../src/error_log.js";
import { uploadModes, recordUpload, DELAYS_MS } from "../src/upload_mode.js";
import { RETENTION } from "../src/d1_guard.js";

const TOKEN = "t".repeat(40);
function makeDB() {
  const db = new DatabaseSync(":memory:");
  db.exec("CREATE TABLE panel_state (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT); CREATE TABLE panel_events (event_key TEXT PRIMARY KEY, created_at TEXT DEFAULT CURRENT_TIMESTAMP);");
  const prepare = (sql) => {
    let bound = [];
    const st = {
      bind(...a) { bound = a; return st; },
      async first() { return db.prepare(sql).get(...bound) ?? null; },
      async all() { return { results: db.prepare(sql).all(...bound) }; },
      async run() { return { meta: { changes: Number(db.prepare(sql).run(...bound).changes) } }; },
      _run() { return db.prepare(sql).run(...bound); },
    };
    return st;
  };
  return { db, prepare, async batch(stmts) { for (const s of stmts) s._run(); return []; } };
}
let calls = [];
globalThis.fetch = async (url, opts) => {
  const method = new URL(url).pathname.split("/").pop();
  calls.push({ method, body: JSON.parse(opts.body) });
  return new Response(JSON.stringify({ status: "OK", data: { message_id: "link-msg" } }), { status: 200 });
};
const sent = (method) => calls.filter((c) => c.method === method);
const fresh = async () => {
  resetDlTablesFlagForTests(); resetSongTablesForTests(); calls = [];
  const env = { DB: makeDB(), RUBIKA_TOKEN: "x".repeat(32), AGENT_API_TOKEN: TOKEN };
  await ensureDlTables(env); await ensureSongTables(env);
  return env;
};
const req = (path, body, auth = "Bearer " + TOKEN) => new Request("https://w.example" + path, { method: "POST", headers: { authorization: auth }, body: JSON.stringify(body) });
const song = async (env, body) => (await handleSongApi(req("/api/song/mark", body), env)).json();
const addSong = (env, status) => Number(env.DB.db.prepare("INSERT INTO song_jobs(key,kind,chat_id,reply_mid,status_mid,sender,status,steps,created_at) VALUES('k','link','g1','55','st-1','u1',?,?,?)")
  .run(status, JSON.stringify([{ stage: "identified", detail: "Artist - Title" }]), Date.now()).lastInsertRowid);
const URL_OK = "https://mega.nz/file/AbCd1234#" + "a".repeat(32);

// Two failures -> link only; probe after the wait; waits grow while flapping; success returns to direct.
{
  const env = await fresh();
  const mode = async (t) => (await uploadModes(env, "dl", t)).direct;
  await recordUpload(env, "dl", "direct", false, 0);
  assert.equal(await mode(1), "direct");
  await recordUpload(env, "dl", "direct", false, 0);
  assert.equal(await mode(1), "link");
  assert.equal((await uploadModes(env, "dl", 1)).bridge, "direct");
  assert.equal((await uploadModes(env, "song", 1)).direct, "direct");
  assert.equal(await mode(DELAYS_MS[0]), "probe");
  await recordUpload(env, "dl", "direct", false, DELAYS_MS[0]);
  assert.equal(await mode(DELAYS_MS[0] + DELAYS_MS[1] - 1), "link");
  await recordUpload(env, "dl", "direct", true, 10);
  assert.equal(await mode(10), "direct");
  await recordUpload(env, "dl", "direct", false, 10);
  await recordUpload(env, "dl", "direct", false, 10);
  assert.equal(await mode(10 + DELAYS_MS[2] - 1), "link");
}
// Song link: a new reply to the request, the status is deleted, the expiry note edits the link message.
{
  const env = await fresh();
  const id = addSong(env, "sending");
  const bad = await handleSongApi(req("/api/song/mark", { id, status: "link", url: URL_OK, remote_path: "/Rubika-Agent/staging/x.mp3" }), env);
  assert.equal(bad.status, 400);
  const body = { id, status: "link", url: URL_OK, remote_path: "/Rubika-Agent/tmp-links/sg" + id + "-0123abcd.mp3", reason: "link_mode", caption: "CAPTION" };
  assert.equal((await song(env, body)).updated, true);
  assert.equal(sent("sendMessage")[0].body.reply_to_message_id, "55");
  assert.ok(sent("sendMessage")[0].body.text.startsWith("CAPTION"));
  assert.ok(sent("sendMessage")[0].body.text.includes(URL_OK));
  assert.ok(!sent("sendMessage")[0].body.text.includes("بزرگ"));
  assert.equal(sent("deleteMessage")[0].body.message_id, "st-1");
  env.DB.db.exec("UPDATE dl_links SET expires_at = 0");
  const link = env.DB.db.prepare("SELECT id, kind FROM dl_links").get();
  assert.equal(link.kind, "song");
  await handleDlApi(req("/api/dl/expired_done", { id: link.id }), env);
  assert.equal(sent("editMessageText").at(-1).body.message_id, "link-msg");
}
// A photo post: several links in one reply, one expiry note after the last link is deleted.
{
  const env = await fresh();
  const id = Number(env.DB.db.prepare("INSERT INTO dl_jobs(key,platform,canonical,needs_resolve,chat_id,reply_mid,status_mid,sender,status,created_at) VALUES('ig:ABCDE12345','instagram','https://www.instagram.com/p/ABCDE12345/',0,'g1','55','st-1','u1','sending',?)").run(Date.now()).lastInsertRowid);
  const link = (n, ext) => ({ url: URL_OK.replace("AbCd1234", "AbCd000" + n), remote_path: "/Rubika-Agent/tmp-links/dl" + id + "-0123abc" + n + "." + ext });
  const mark = async (links) => handleDlApi(req("/api/dl/mark", { id, status: "link", links, reason: "upload_failed" }), env);
  assert.equal((await mark([])).status, 400);
  assert.equal((await mark([link(1, "jpg"), link(2, "exe")])).status, 400);
  assert.equal((await mark([link(1, "jpg"), link(2, "webp")])).status, 200);
  assert.equal(sent("sendMessage").length, 1);
  assert.ok(sent("sendMessage")[0].body.text.includes(link(1, "jpg").url) && sent("sendMessage")[0].body.text.includes(link(2, "webp").url));
  env.DB.db.exec("UPDATE dl_links SET expires_at = 0");
  const rows = env.DB.db.prepare("SELECT id FROM dl_links ORDER BY id").all();
  assert.equal(rows.length, 2);
  await handleDlApi(req("/api/dl/expired_done", { id: rows[0].id }), env);
  assert.equal(sent("editMessageText").length, 0);
  await handleDlApi(req("/api/dl/expired_done", { id: rows[1].id }), env);
  assert.equal(sent("editMessageText").length, 1);
}
// Failures after identification tell the song name; a new error code has its own text.
{
  const env = await fresh();
  let id = addSong(env, "sending");
  await song(env, { id, status: "link_failed", reason: "upload_failed", upload_failed: true, upload_route: "direct" });
  assert.ok(sent("editMessageText").at(-1).body.text.includes("Artist - Title"));
  id = addSong(env, "running");
  await song(env, { id, status: "failed", error: "input_failed" });
  assert.ok(sent("editMessageText").at(-1).body.text.includes("ویس/ویدیو"));
  assert.ok((await runSongOwnerCommand(env, { action: "tools" })).includes("ارسال"));
  assert.equal(env.DB.db.prepare("SELECT COUNT(*) AS c FROM error_log WHERE feature = 'song'").get().c, 2);
}
// The error log is scrubbed, authorised, capped per day and cleaned after 14 days.
{
  const env = await fresh();
  const secret = "x".repeat(32);
  assert.ok(!scrub("bad " + secret + " https://a.b/c botapi.rubika.ir/v3/abc", env).match(/xxxx|a\.b|rubika\.ir/));
  assert.equal((await handleErrorLogApi(req("/api/errlog", { feature: "a" }, "Bearer no"), env)).status, 401);
  assert.equal((await (await handleErrorLogApi(req("/api/errlog", { feature: "a", stage: "s", http_status: 502, detail: URL_OK, source: "wf" }), env)).json()).ok, true);
  const row = env.DB.db.prepare("SELECT * FROM error_log").get();
  assert.equal(row.http_status, 502);
  assert.equal(row.source, "runner:wf");
  assert.equal(row.detail, "[url]");
  for (let i = 0; i < DAILY_CAP + 5; i++) await logError(env, { feature: "f" });
  assert.equal(env.DB.db.prepare("SELECT COUNT(*) AS c FROM error_log").get().c, DAILY_CAP);
  assert.ok(RETENTION.some((r) => r.table === "error_log" && r.days === 14));
}
