import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import { handleToolsApi, handleToolsGroup, parseToolsTestCommand, settleToolsTest, startToolsTest, TEST_TTL_MS } from "../src/tools_test.js";
import { uploadModes, recordUpload } from "../src/upload_mode.js";

const GROUP = "g0HOrsP0541eac40b98b1ac48a542eac";
const TOKEN = "t".repeat(40);
let sql, calls, env, dispatchOk;
const statement = (text, args = []) => ({
  bind: (...next) => statement(text, next),
  first: async () => sql.prepare(text).get(...args) ?? null,
  all: async () => ({ results: sql.prepare(text).all(...args) }),
  run: async () => { const r = sql.prepare(text).run(...args); return { meta: { changes: Number(r.changes) } }; },
});
globalThis.fetch = async (url, init) => {
  if (new URL(url).hostname === "api.github.com") { calls.push({ method: "dispatch", url: String(url) }); return new Response(null, { status: dispatchOk ? 204 : 500 }); }
  calls.push({ method: new URL(url).pathname.split("/").pop(), body: JSON.parse(init.body) });
  return new Response(JSON.stringify({ status: "OK", data: { message_id: "b1" } }), { status: 200 });
};
function fresh() {
  sql = new DatabaseSync(":memory:");
  sql.exec("CREATE TABLE panel_state(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT); CREATE TABLE panel_events(event_key TEXT PRIMARY KEY, created_at TEXT DEFAULT (datetime('now'))); CREATE TABLE panel_owner(id INTEGER PRIMARY KEY, chat_id TEXT)");
  sql.exec("INSERT INTO panel_owner VALUES(1,'ownerchat'); INSERT INTO panel_state(key,value) VALUES('owner_user_guid','boss')");
  env = { DB: { prepare: (t) => statement(t), batch: async (list) => { for (const s of list) await s.run(); return []; } }, RUBIKA_TOKEN: "r", AGENT_API_TOKEN: TOKEN, GITHUB_DISPATCH_TOKEN: "d" };
  calls = []; dispatchOk = true;
}
const api = async (action, body = {}, token = TOKEN) => handleToolsApi(new Request("https://w.example/api/tools/" + action, { method: "POST", headers: { authorization: "Bearer " + token }, body: JSON.stringify(body) }), env);
const call = async (action, body) => (await api(action, body)).json();
const messages = () => calls.filter((c) => c.method === "sendMessage");

assert.ok(parseToolsTestCommand("/تست ابزارها"));
assert.ok(parseToolsTestCommand(" /تست‌ابزارها "));
assert.ok(!parseToolsTestCommand("/ابزارها"));
assert.ok(!parseToolsTestCommand("/ تست ابزارها"));

// only the owner starts it, once per message, from the group
fresh();
const waits = [];
const group = (sender, mid) => handleToolsGroup(env, { waitUntil: (p) => waits.push(p) }, { kind: "text", mid, sender, chat: GROUP, text: "/تست ابزارها" });
assert.equal(await group("u1", "m1"), true); await Promise.all(waits); assert.equal(calls.length, 0);
await group("boss", "m2"); await group("boss", "m2"); await Promise.all(waits);
assert.equal(calls.filter((c) => c.method === "dispatch").length, 1);
assert.match(calls.find((c) => c.method === "dispatch").url, /tools-test\.yml/);
assert.match(await startToolsTest(env), /در حال اجراست/);

// claimed once; ok returns to direct upload at once, a failure switches to link-only at once
await recordUpload(env, "song", "direct", false); await recordUpload(env, "song", "direct", false);
assert.equal((await uploadModes(env, "song")).direct, "link");
assert.equal((await api("next", {}, "wrong")).status, 401);
const { test } = await call("next");
assert.equal(test.chat_id, "ownerchat");
assert.equal((await call("next")).test, null);
assert.equal((await api("result", { id: test.id, feature: "x", outcome: "ok", route: "direct" })).status, 400);
calls = [];
assert.equal((await call("result", { id: test.id, feature: "song", outcome: "ok", route: "direct" })).updated, true);
assert.equal((await uploadModes(env, "song")).direct, "direct");
assert.equal((await call("result", { id: test.id, feature: "song", outcome: "upload_failed", route: "direct" })).updated, false);
assert.equal(messages().length, 0);
await call("result", { id: test.id, feature: "dl", outcome: "upload_failed", route: "direct" });
assert.equal((await uploadModes(env, "dl")).direct, "link");
assert.equal(messages().length, 1);
assert.equal(messages()[0].body.chat_id, "ownerchat");
assert.match(messages()[0].body.text, /✅ موفق[\s\S]*فقط لینک MEGA/);

// an unknown result changes nothing; an aborted or expired test reports once and frees the command
fresh(); await startToolsTest(env);
let next = (await call("next")).test;
await call("result", { id: next.id, feature: "song", outcome: "uncertain", route: "bridge" });
assert.deepEqual(await uploadModes(env, "song"), { direct: "direct", bridge: "direct" });
calls = []; assert.equal((await call("abort")).updated, true); assert.equal((await call("abort")).updated, false);
assert.equal(messages().length, 1); assert.match(messages()[0].body.text, /نامعلوم[\s\S]*نتیجه نرسید/);
await startToolsTest(env); calls = [];
assert.equal(await settleToolsTest(env, Date.now() + TEST_TTL_MS + 1000), true);
assert.equal(await settleToolsTest(env, Date.now() + TEST_TTL_MS + 1000), false);
assert.equal(messages().length, 1);

// dispatch failure and a stopped bot
fresh(); dispatchOk = false; assert.match(await startToolsTest(env), /ممکن نشد/);
dispatchOk = true; assert.match(await startToolsTest(env), /شروع شد/);
fresh(); sql.exec("INSERT INTO panel_state(key,value) VALUES('bot_off','true')");
assert.match(await startToolsTest(env), /خاموش/); assert.equal(calls.length, 0);
console.log("all checks passed");
