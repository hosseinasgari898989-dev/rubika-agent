// Node check: phone-bridge updates (/bridge/in) reach the group downloader and owner commands. Run by tests/test_bridge_in.py.
import { DatabaseSync } from "node:sqlite";
import assert from "node:assert/strict";
import worker from "../src/worker_entry.js";

Math.random = () => 0.99;
const GROUP = "g0HOrsP0541eac40b98b1ac48a542eac";
const OWNER = "u0OWNER";
const OWNER_PV = "b0OWNERPV";
const SECRET = "s".repeat(40);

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
  return { db, prepare, async exec(sql) { db.exec(sql); return {}; }, async batch(stmts) { for (const s of stmts) s._run(); return []; } };
}

const isGithub = (u) => new URL(u).hostname === "api.github.com";
let calls = [];
let counter = 0;
globalThis.fetch = async (url, opts) => {
  const u = String(url);
  const body = opts && opts.body ? JSON.parse(opts.body) : {};
  calls.push({ url: u, body });
  if (isGithub(u)) return new Response(null, { status: 204 });
  counter += 1;
  return new Response(JSON.stringify({ status: "OK", data: { message_id: "sm" + counter } }), { status: 200 });
};
const github = () => calls.filter((c) => isGithub(c.url));
const sentTo = (chat) => calls.filter((c) => c.url.includes("/sendMessage") && c.body.chat_id === chat);

const env = { DB: makeDB(), RUBIKA_TOKEN: "x".repeat(32), GITHUB_DISPATCH_TOKEN: "ghp_test", PHONE_RELAY_SECRET: SECRET };
const state = (k, v) => env.DB.db.prepare("INSERT OR REPLACE INTO panel_state(key,value) VALUES(?,?)").run(k, v);
state("owner_user_guid", OWNER);
state("dl_enabled", "true");
state("bridge_on", "true");
state("bridge_url", "https://phone-123.trycloudflare.com/");
env.DB.db.prepare("INSERT INTO panel_owner(id,chat_id) VALUES(1,?)").run(OWNER_PV);
const jobs = () => env.DB.db.prepare("SELECT * FROM dl_jobs ORDER BY id").all();

let n = 0;
const groupMsg = (text, sender = "u0A", mid) => ({
  type: "NewMessage", chat_id: GROUP, chat_type: "Group",
  new_message: { message_id: mid || "bm" + (++n), text, sender_id: sender, sender_type: "User", time: Math.floor(Date.now() / 1000) },
});
const pvMsg = (text, sender = OWNER, chat = OWNER_PV) => ({
  type: "NewMessage", chat_id: chat, chat_type: "User",
  new_message: { message_id: "bm" + (++n), text, sender_id: sender, sender_type: "User", time: Math.floor(Date.now() / 1000) },
});

async function bridge(update, secret = SECRET) {
  const pending = [];
  const ctx = { waitUntil: (p) => pending.push(p) };
  const res = await worker.fetch(new Request("https://worker.test/bridge/in", {
    method: "POST",
    headers: { "content-type": "application/json", "x-relay-secret": secret },
    body: JSON.stringify(update),
  }), env, ctx);
  for (let i = 0; i < pending.length; i += 1) await pending[i];
  return res;
}

// A. Wrong secret: 401 and nothing happens.
{
  calls = [];
  const res = await bridge(groupMsg("/ https://www.instagram.com/reel/AAAAA11111/"), "wrong".repeat(10));
  assert.equal(res.status, 401);
  assert.equal(calls.length, 0);
}

// B. A real group message "/ <instagram link>" through the bridge makes exactly one dl_jobs row and one dispatch.
const first = groupMsg("/ https://www.instagram.com/reel/BBBBB22222/", "u0A", "bm-fixed-1");
{
  calls = [];
  const res = await bridge(first);
  assert.equal(res.status, 200);
  const j = jobs();
  assert.equal(j.length, 1);
  assert.equal(j[0].key, "ig:BBBBB22222");
  assert.equal(j[0].status, "queued");
  assert.equal(j[0].reply_mid, "bm-fixed-1");
  assert.equal(github().length, 1);
}

// C. The relay re-sends the SAME update after an error or timeout: still one job, still one dispatch.
{
  const res = await bridge(first);
  assert.equal(res.status, 200);
  assert.equal(jobs().length, 1);
  assert.equal(github().length, 1);
}

// D. Owner PV status reply uses the real downloader status text and processes duplicates once.
{
  calls = [];
  const statusUpdate = pvMsg("/دانلود وضعیت");
  const before = sentTo(OWNER_PV).length;
  const res = await bridge(statusUpdate);
  assert.equal(res.status, 200);
  const ownerReplies = sentTo(OWNER_PV);
  assert.ok(ownerReplies.length >= 1, "owner PV got a reply");
  const statusReply = ownerReplies.at(-1)?.body?.text || "";
  assert.ok(statusReply.includes("📥 دانلودر گروه:"), "owner PV got the downloader status reply");
  assert.ok(!statusReply.includes("برای شروع"), "owner PV did not get the old panel reply");
  const duplicate = await bridge(statusUpdate);
  assert.equal(duplicate.status, 200);
  assert.equal(sentTo(OWNER_PV).length - before, 1, "the duplicate owner command is processed once");
}

// D2. Owner PV can disable and re-enable the downloader through the bridge.
{
  calls = [];
  const off = await bridge(pvMsg("/دانلود خاموش"));
  assert.equal(off.status, 200);
  assert.equal(env.DB.db.prepare("SELECT value FROM panel_state WHERE key='dl_enabled'").get()?.value, "false");
  const on = await bridge(pvMsg("/دانلود روشن"));
  assert.equal(on.status, 200);
  assert.equal(env.DB.db.prepare("SELECT value FROM panel_state WHERE key='dl_enabled'").get()?.value, "true");
}

// E. A normal panel command still falls through to the old bridge path: 200, no download job, no dispatch.
{
  calls = [];
  const before = jobs().length;
  const res = await bridge(pvMsg("/menu"));
  assert.equal(res.status, 200);
  assert.ok(sentTo(OWNER_PV).length >= 1, "owner PV got the menu reply");
  assert.equal(jobs().length, before);
  assert.equal(github().length, 0);
}

// F. Bridge off: 403 and no processing at all.
{
  state("bridge_on", "false");
  calls = [];
  const before = jobs().length;
  const res = await bridge(groupMsg("/ https://www.instagram.com/reel/CCCCC33333/", "u0B"));
  assert.equal(res.status, 403);
  assert.equal(jobs().length, before);
  assert.equal(calls.length, 0);
}

console.log("all checks passed");
