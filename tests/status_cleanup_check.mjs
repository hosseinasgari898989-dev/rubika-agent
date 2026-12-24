// Status message cleanup: numeric / missing message_id (downloader) and rejected delete (song).
import { DatabaseSync } from "node:sqlite";
import assert from "node:assert/strict";
import { handleDlGroup, resetDlTablesFlagForTests } from "../src/dl_intake.js";
import { handleSongApi } from "../src/song_api.js";
import { ensureSongTables, resetSongTablesForTests } from "../src/song_intake.js";

Math.random = () => 0.99;
const GROUP = "g0HOrsP0541eac40b98b1ac48a542eac";
const TOKEN = "t".repeat(40);

function makeDB() {
  const db = new DatabaseSync(":memory:");
  db.exec("CREATE TABLE panel_state (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT); CREATE TABLE panel_events (event_key TEXT PRIMARY KEY, created_at TEXT DEFAULT CURRENT_TIMESTAMP); CREATE TABLE panel_owner (id INTEGER PRIMARY KEY, chat_id TEXT);");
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
let sendData = { message_id: "sm1" };
let rejectDelete = false;
globalThis.fetch = async (url, opts) => {
  const u = new URL(String(url));
  if (u.hostname === "api.github.com") return new Response(null, { status: 204 });
  const method = u.pathname.split("/").at(-1);
  calls.push({ method, body: JSON.parse(opts.body) });
  if (method === "deleteMessage" && rejectDelete) return new Response(JSON.stringify({ status: "ERROR" }), { status: 200 });
  return new Response(JSON.stringify({ status: "OK", data: method === "sendMessage" ? sendData : {} }), { status: 200 });
};

function fresh() {
  resetDlTablesFlagForTests();
  resetSongTablesForTests();
  calls = []; sendData = { message_id: "sm1" }; rejectDelete = false;
  return { DB: makeDB(), RUBIKA_TOKEN: "x".repeat(32), GITHUB_DISPATCH_TOKEN: "ghp_test", AGENT_API_TOKEN: TOKEN };
}

async function request(env) {
  env.DB.db.prepare("INSERT OR REPLACE INTO panel_state(key,value) VALUES('dl_enabled','true')").run();
  const pending = [];
  await handleDlGroup(env, { waitUntil: (p) => pending.push(p) },
    { kind: "text", chat: GROUP, mid: "m1", sender: "u0A", text: "/ https://www.instagram.com/reel/ABCDE12345/", replyTo: "" });
  await Promise.all(pending);
}

// A numeric message_id is saved.
{
  const env = fresh(); sendData = { message_id: 12345 };
  await request(env);
  assert.equal(env.DB.db.prepare("SELECT status_mid FROM dl_jobs").get().status_mid, "12345");
}
// An accepted message without an id is logged.
{
  const env = fresh(); sendData = {};
  await request(env);
  assert.equal(env.DB.db.prepare("SELECT status_mid FROM dl_jobs").get().status_mid, null);
  assert.equal(env.DB.db.prepare("SELECT COUNT(*) AS c FROM error_log WHERE stage = 'status_mid_missing'").get().c, 1);
}
// Song "done" and "link": a rejected delete edits the status message and is logged.
for (const extra of [
  { status: "done", file_id: "f1" },
  { status: "link", url: "https://mega.nz/file/AbCd1234#" + "k".repeat(32), remote_path: "/Rubika-Agent/tmp-links/sg1-0123abcd.mp3" },
]) {
  const env = fresh(); rejectDelete = true;
  await ensureSongTables(env);
  env.DB.db.prepare("INSERT INTO song_jobs(key,kind,chat_id,reply_mid,status_mid,sender,status,created_at) VALUES('k','link',?,'m1','st-1','u0A','sending',?)").run(GROUP, Date.now());
  const res = await handleSongApi(new Request("https://worker.test/api/song/mark", {
    method: "POST", headers: { authorization: "Bearer " + TOKEN, "content-type": "application/json" },
    body: JSON.stringify({ id: 1, ...extra }),
  }), env);
  assert.equal((await res.json()).updated, true);
  const edit = calls.filter((c) => c.method === "editMessageText").at(-1);
  assert.equal(edit.body.message_id, "st-1");
  assert.equal(edit.body.text, "✅ ارسال شد.");
  assert.equal(env.DB.db.prepare("SELECT COUNT(*) AS c FROM error_log WHERE stage = 'deleteMessage' AND feature = 'song'").get().c, 1);
}

console.log("status_cleanup: all checks passed");
