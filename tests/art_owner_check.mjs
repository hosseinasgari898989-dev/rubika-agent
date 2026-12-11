// Node check for the owner-side art commands in src/art_intake.js (in-memory SQLite D1 shim, mocked fetch). Run by tests/test_art_owner.py.
import { DatabaseSync } from "node:sqlite";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { handleArtEvent } from "../src/art_intake.js";
import { hookSecret } from "../src/owner_panel.js";

const OWNER_CHAT = "b0OwnerChat";
const ART_SOURCE = readFileSync(new URL("../src/art_intake.js", import.meta.url), "utf8");
function makeDB() {
  const db = new DatabaseSync(":memory:");
  db.exec("CREATE TABLE panel_state (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT); CREATE TABLE panel_events (event_key TEXT PRIMARY KEY, created_at TEXT DEFAULT CURRENT_TIMESTAMP); CREATE TABLE panel_owner (id INTEGER PRIMARY KEY, chat_id TEXT); INSERT INTO panel_owner(id, chat_id) VALUES(1, 'b0OwnerChat');");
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
globalThis.fetch = async (url, opts) => {
  const method = new URL(String(url)).pathname.split("/").pop();
  calls.push({ method, body: JSON.parse(opts.body) });
  return new Response(JSON.stringify({ status: "OK", data: { message_id: "bot-message-" + calls.length } }), { status: 200 });
};
const sent = () => calls.filter((c) => c.method === "sendMessage");
const env = { DB: makeDB(), RUBIKA_TOKEN: "x".repeat(32) };
let counter = 0;
async function ownerSays(text) {
  calls = [];
  counter += 1;
  const secret = await hookSecret(env);
  const body = { update: { type: "NewMessage", chat_id: OWNER_CHAT, new_message: { message_id: "owner-message-" + counter, text, sender_id: "u0OwnerUser" } } };
  const request = new Request("https://w.example/panel/hook/" + secret + "/ReceiveUpdate", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) });
  const pending = [];
  const consumed = await handleArtEvent(env, { waitUntil: (promise) => pending.push(promise) }, request);
  await Promise.all(pending);
  return consumed;
}
const quotaOf = (id) => env.DB.db.prepare("SELECT quota FROM art_members WHERE id = ?").get(id).quota;

// /دسترسی N without a target asks for a target and changes nothing.
assert.equal(await ownerSays("/دسترسی 2"), true);
assert.equal(sent().length, 1);
assert.equal(sent()[0].body.chat_id, OWNER_CHAT);
assert.equal(sent()[0].body.text, "با @یوزرنیم یا #شماره مشخص کن.");
assert.equal(env.DB.db.prepare("SELECT COUNT(*) AS c FROM art_members").get().c, 0);

// With a target the grant still works.
env.DB.db.prepare("INSERT INTO art_members (chat_id, user_guid, username) VALUES ('b0Member1', 'u0Member1', 'artist')").run();
assert.equal(await ownerSays("/دسترسی @artist 2"), true);
assert.equal(quotaOf(1), 2);
assert.ok(sent().some((c) => c.body.chat_id === OWNER_CHAT && c.body.text.includes("سهمیه اکنون 2")));
assert.ok(sent().some((c) => c.body.chat_id === "b0Member1" && c.body.text.includes("مالک 2 ارسال آرت")));

// Even with a "last request" timestamp present, no target means no guessing.
env.DB.db.prepare("UPDATE art_members SET last_request_at = ? WHERE id = 1").run(new Date().toISOString());
assert.equal(await ownerSays("/دسترسی 3"), true);
assert.equal(quotaOf(1), 2);
assert.equal(sent().length, 1);
assert.equal(sent()[0].body.text, "با @یوزرنیم یا #شماره مشخص کن.");

// A target that does not exist keeps the old "not found" reply.
assert.equal(await ownerSays("/دسترسی @nobody 1"), true);
assert.match(sent()[0].body.text, /عضو پیدا نشد/);

// Help text: no "last requester" wording, and the downloader line names all three platforms.
assert.equal(await ownerSays("/آرت"), true);
const help = sent()[0].body.text;
assert.equal(help.includes("آخرین درخواست"), false);
assert.ok(help.includes("اینستاگرام/تیک‌تاک/یوتیوب"));

// The dead owner-request notifier is gone.
assert.equal(ART_SOURCE.includes("notifyOwnerRequest"), false);
console.log("art_owner: all checks passed");
