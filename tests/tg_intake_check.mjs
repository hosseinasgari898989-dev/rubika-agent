import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import * as intake from "../src/tg_intake.js";
import { handleTgApi } from "../src/tg_api.js";
import { handleDlApi } from "../src/dl_api.js";
import { runSongOwnerCommand } from "../src/song_intake.js";

const { handleTgGroup, parseTgRequest, parseTgOwnerCommand, runTgOwnerCommand, settleTgJobs, styled } = intake;
const GROUP = "g0HOrsP0541eac40b98b1ac48a542eac";
const TOKEN = "t".repeat(40);

let sql, calls, waits, dispatchOk, sendFail, mid, env;
const statement = (text, args = []) => ({
  bind: (...next) => statement(text, next),
  first: async () => sql.prepare(text).get(...args) ?? null,
  all: async () => ({ results: sql.prepare(text).all(...args) }),
  run: async () => { const r = sql.prepare(text).run(...args); return { meta: { changes: Number(r.changes), last_row_id: Number(r.lastInsertRowid) } }; },
});
globalThis.fetch = async (url, init) => {
  if (new URL(url).hostname === "api.github.com") { calls.push({ method: "dispatch" }); return new Response(null, { status: dispatchOk ? 204 : 500 }); }
  const method = new URL(url).pathname.split("/").pop();
  const body = JSON.parse(init.body);
  calls.push({ method, body });
  if (method === sendFail) throw new Error("network");
  return new Response(JSON.stringify({ status: "OK", data: { message_id: "bot" + ++mid } }), { status: 200 });
};
function fresh(on = true) {
  // One database for the whole file: the existing modules create their tables once per process.
  if (sql) for (const t of sql.prepare("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").all()) sql.exec("DELETE FROM " + t.name);
  else sql = new DatabaseSync(":memory:");
  sql.exec("CREATE TABLE IF NOT EXISTS panel_state(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT); CREATE TABLE IF NOT EXISTS panel_events(event_key TEXT PRIMARY KEY, created_at TEXT DEFAULT (datetime('now'))); CREATE TABLE IF NOT EXISTS panel_owner(id INTEGER PRIMARY KEY, chat_id TEXT)");
  sql.exec("INSERT INTO panel_owner VALUES(1,'ownerchat'); INSERT INTO panel_state(key,value) VALUES('owner_user_guid','boss')");
  if (on) sql.exec("INSERT INTO panel_state(key,value) VALUES('tg_enabled','true')");
  env = { DB: { prepare: (t) => statement(t), batch: async (list) => { const out = []; for (const s of list) out.push(await s.run()); return out; } }, RUBIKA_TOKEN: "r", AGENT_API_TOKEN: TOKEN, GITHUB_DISPATCH_TOKEN: "d" };
  calls = []; waits = []; dispatchOk = true; sendFail = ""; mid = 0;
}
let n = 0;
async function say(text, { sender = "u1", replyTo = null, file = null, id = "m" + ++n } = {}) {
  const used = await handleTgGroup(env, { waitUntil: (p) => waits.push(p) }, { kind: "text", mid: id, sender, chat: GROUP, text, replyTo, botAuthored: false }, file);
  while (waits.length) await waits.shift();
  return used;
}
async function api(action, body = {}) {
  const res = await handleTgApi(new Request("https://w.example/api/tg/" + action, { method: "POST", headers: { authorization: "Bearer " + TOKEN }, body: JSON.stringify(body) }), env);
  return res.json();
}
const jobs = () => sql.prepare("SELECT * FROM tg_jobs ORDER BY id").all();
const texts = () => calls.map((c) => c.body?.text || "").join("\n");
const sent = (method) => calls.filter((c) => c.method === method);
const link = "https://www.tiktok.com/@a/video/7123456789012345678";

// parsing and styles
assert.equal(parseTgRequest("// x"), null);
assert.equal(parseTgRequest("///").mode, "empty");
assert.equal(parseTgRequest("////x").reason, "bad_name");
assert.equal(parseTgRequest("/// حمیدرضا").mode, "name");
assert.equal(parseTgRequest("///Mr.Kitty").mode, "name");
assert.equal(parseTgRequest("/// " + link).mode, "link");
assert.equal(parseTgRequest("/// https://youtu.be/dQw4w9WgXcQ").reason, "youtube_not_shorts");
assert.equal(parseTgRequest("/// " + link + " " + link + "1").reason, "multiple_links");
assert.equal(parseTgRequest("/// https://example.com/x").mode, "bad");
assert.deepEqual(parseTgOwnerCommand("/حرفه‌ای روشن"), { action: "on" });
assert.deepEqual(parseTgOwnerCommand("/حرفه ای خاموش"), { action: "off" });
assert.equal(parseTgOwnerCommand("/آهنگ روشن"), null);
for (const p of styled([["a", "q"], "b", ["ج", "b"]]).metadata.meta_data_parts) assert.ok(p.from_index >= 0 && p.length > 0);

// help, and messages that belong to other features
fresh();
assert.equal(await say("/"), false); assert.match(texts(), /راهنمای دانلودر/);
assert.equal(await say("//"), true); assert.match(texts(), /راهنمای آهنگ‌یاب/);
assert.equal(await say("///"), true); assert.match(texts(), /موزیک‌یاب حرفه‌ای/);
for (const other of ["//", "/ " + link, "// " + link]) assert.equal(await say(other, other === "//" ? { replyTo: "x" } : {}), false);
assert.equal(await say("3"), false);
assert.equal(await say("3", { replyTo: "nothing" }), false);

// off by default; only the owner switches it
fresh(false);
await say("/// song");
assert.equal(jobs().length, 0); assert.match(texts(), /خاموش است/);
await say("/حرفه‌ای روشن");
assert.equal(sql.prepare("SELECT value FROM panel_state WHERE key='tg_enabled'").get(), undefined);
await say("/حرفه‌ای روشن", { sender: "boss" });
assert.match(texts(), /✅ روشن/);

// one request, even when delivered twice; member limits; owner is free
fresh();
await say("/// " + link, { id: "same" }); await say("/// " + link, { id: "same" });
assert.equal(jobs().length, 1); assert.equal(sent("dispatch").length, 1);
await say("/// other"); assert.equal(jobs().length, 1); assert.match(texts(), /کمی صبر کن/);
await say("/// " + link, { sender: "u2" }); assert.equal(jobs().length, 1);
for (let i = 0; i < 5; i++) await say("/// boss" + i, { sender: "boss" });
assert.equal(jobs().length, 6);
await say("/// third", { sender: "u3" }); assert.equal(jobs().length, 6); assert.match(texts(), /صف شلوغ/);

// daily limits
fresh();
const add = (sender, count, at) => { for (let i = 0; i < count; i++) sql.prepare("INSERT INTO tg_jobs(orig,mode,key,chat_id,reply_mid,sender,status,created_at,queued_at) VALUES('name','name',?,?,'r',?,'done',?,?)").run("k" + Math.random(), GROUP, sender, at, at); };
await intake.ensureTgTables(env);
add("u1", 3, intake.dayStart(Date.now())); await say("/// a"); assert.equal(jobs().length, 3); assert.match(texts(), /سهمیهٔ امروزت|کمی صبر/);
add("x", 17, intake.dayStart(Date.now())); await say("/// a", { sender: "u9" }); assert.equal(jobs().length, 20); assert.match(texts(), /سقف امروز/);

// dispatch failure does not count
fresh(); dispatchOk = false; await say("/// a"); assert.equal(jobs()[0].error, "dispatch_failed");
dispatchOk = true; await say("/// b"); assert.equal(jobs()[1].status, "queued");

// reply to a voice; unknown original; too large
fresh();
await say("///", { replyTo: "gone" }); assert.match(texts(), /پیام اصلی پیدا نشد/);
await say("///", { sender: "u2", file: { id: "f9", name: "a.mp4", size: 60 * 1024 * 1024 } }); assert.match(texts(), /خیلی بزرگ/);
await say("///", { sender: "u3", file: { id: "f1", name: "a.ogg", size: 100 } }); assert.equal(jobs()[0].orig, "file");

// name list: two members never mix, only the asker chooses, "more", pick
fresh();
await say("/// hamid", { sender: "u1" }); await say("/// gaga", { sender: "u2" });
let a = (await api("next")).item; assert.equal(a.query, "hamid"); assert.equal(a.wait, 0);
let b = (await api("next")).item; assert.equal(b.query, "gaga"); assert.ok(b.wait > 0);
await api("mark", { id: a.id, status: "list", choices: ["A1 — x", "A2 — y @spam"], more: true, tg_mid: 10 });
await api("mark", { id: b.id, status: "list", choices: ["B1 — z"], more: false, tg_mid: 12 });
assert.doesNotMatch(texts(), /@spam/);
const [ja, jb] = jobs();
assert.equal(await say("2", { sender: "u2", replyTo: ja.status_mid }), true); assert.equal(jobs()[0].status, "choosing");
await say("9", { sender: "u1", replyTo: ja.status_mid }); assert.match(texts(), /بین ۱ تا ۲/);
await say("بیشتر", { sender: "u1", replyTo: ja.status_mid }); assert.equal(jobs()[0].mode, "more");
a = (await api("next")).item; assert.equal(a.tg_mid, 10); assert.equal(a.wait, 0);
await api("mark", { id: a.id, status: "list", choices: ["A3 — q"], more: false, tg_mid: 10 });
await say("۱", { sender: "u2", replyTo: jb.status_mid });
await say("1", { sender: "u1", replyTo: ja.status_mid });
assert.deepEqual(jobs().map((j) => [j.title, j.status, j.mode]), [["A3 — q", "queued", "pick"], ["B1 — z", "queued", "pick"]]);

// done caches the song; the next member gets it without Telegram
a = (await api("next")).item;
await api("mark", { id: a.id, status: "sending" });
await api("mark", { id: a.id, status: "done", file_id: "F", caption: "cap", upload_route: "direct" });
fresh(); await say("/// " + link); a = (await api("next")).item;
await api("mark", { id: a.id, status: "sending" }); await api("mark", { id: a.id, status: "done", file_id: "F", caption: "cap", upload_route: "direct" });
calls = []; await say("/// " + link, { sender: "u2" });
assert.equal(jobs().length, 1); assert.equal(sent("sendFile").length, 1); assert.equal(sent("dispatch").length, 0);
calls = []; sendFail = "sendFile"; await say("/// " + link, { sender: "u3" });
assert.equal(sent("sendFile").length, 1); assert.equal(jobs().length, 1); assert.match(texts(), /نامعلوم/);

// the runner is told to keep polling only while a list can still be answered; a choice goes before a new search
fresh(); await say("/// x"); a = (await api("next")).item;
await api("mark", { id: a.id, status: "list", choices: ["A — b"], tg_mid: 3 });
let next = await api("next"); assert.deepEqual([next.item, next.choosing], [null, true]);
sql.exec("UPDATE tg_jobs SET ask_at = ask_at - 200000");
assert.equal((await api("next")).choosing, false);
fresh(); await say("/// x"); a = (await api("next")).item;
await api("mark", { id: a.id, status: "list", choices: ["A — b"], tg_mid: 3 });
await say("/// y", { sender: "u2" }); await say("1", { replyTo: jobs()[0].status_mid });
next = (await api("next")).item;
assert.deepEqual([next.id, next.mode, next.tg_mid, next.pages, next.wait], [a.id, "pick", 3, 1, 0]); assert.ok(next.search_wait > 0);
await api("mark", { id: a.id, status: "failed", error: "wrong_song" }); assert.match(texts(), /با انتخابت یکی نبود/);

// expiry of a list
fresh(); await say("/// x"); a = (await api("next")).item;
await api("mark", { id: a.id, status: "list", choices: ["A — b"], tg_mid: 3 });
await settleTgJobs(env, Date.now() + 4 * 60 * 1000);
assert.equal(jobs()[0].status, "expired"); assert.match(texts(), /مهلت انتخاب/);

// stuck jobs end; sending becomes uncertain
fresh(); await say("/// x"); a = (await api("next")).item;
await api("mark", { id: a.id, status: "sending" });
await settleTgJobs(env, Date.now() + 40 * 60 * 1000); assert.equal(jobs()[0].status, "uncertain");

// flood: pause, tell the owner, hand the link to "//"
fresh(); sql.exec("INSERT INTO panel_state(key,value) VALUES('song_enabled','true')");
await say("/// " + link); a = (await api("next")).item; calls = [];
await api("mark", { id: a.id, status: "failed", error: "flood" });
assert.equal(jobs()[0].status, "failed");
assert.ok(calls.some((c) => c.body?.chat_id === "ownerchat"));
assert.ok(Number(sql.prepare("SELECT value FROM panel_state WHERE key='tg_pause_until'").get().value) > Date.now());
assert.equal(sql.prepare("SELECT COUNT(*) AS c FROM song_jobs").get().c, 1);
assert.equal((await api("next")).item, null);
await runTgOwnerCommand(env, { action: "on" });
assert.equal(sql.prepare("SELECT value FROM panel_state WHERE key='tg_pause_until'").get().value, "0");

// MEGA link and its expiry
fresh(); await say("/// x"); a = (await api("next")).item;
await api("mark", { id: a.id, status: "sending" });
const out = await api("mark", { id: a.id, status: "link", url: "https://mega.nz/file/abcdEFGH#0123456789abcdefghijkl", remote_path: "/Rubika-Agent/tmp-links/sg1-0123abcd.mp3", caption: "cap", reason: "upload_failed", upload_failed: true, upload_route: "direct", ttl_minutes: 60 });
assert.equal(out.updated, true);
assert.equal(sql.prepare("SELECT kind FROM dl_links").get().kind, "tg");
const done = await handleDlApi(new Request("https://w.example/api/dl/expired_done", { method: "POST", headers: { authorization: "Bearer " + TOKEN }, body: JSON.stringify({ id: sql.prepare("SELECT id FROM dl_links").get().id }) }), env);
assert.equal(done.status, 200);

// a switched-off bot sends no help
fresh(); sql.exec("INSERT INTO panel_state(key,value) VALUES('bot_off','true')");
await say("/"); await say("//"); await say("///");
assert.equal(calls.length, 0);

// one-time purge of voice/video answers cached before the download fix; other keys stay, and it runs only once
fresh(); await intake.ensureTgTables(env); await say("/// x"); // creates song_cache
sql.exec("DELETE FROM panel_state WHERE key='tg_file_cache_purged_v1'");
const cache = (key) => sql.prepare("INSERT OR REPLACE INTO song_cache(key,file_id,caption,created_at) VALUES(?,?,?,?)").run(key, "F", "c", Date.now());
for (const key of ["tg:f:abc", "tg:t:a - b", "tg:tt:1", "f:abc"]) cache(key);
await settleTgJobs(env);
assert.deepEqual(sql.prepare("SELECT key FROM song_cache ORDER BY key").all().map((r) => r.key), ["f:abc", "tg:t:a - b", "tg:tt:1"]);
cache("tg:f:new"); await settleTgJobs(env);
assert.equal(sql.prepare("SELECT COUNT(*) AS c FROM song_cache WHERE key='tg:f:new'").get().c, 1);

// status, group cap command, and /ابزارها show the same numbers
fresh();
assert.deepEqual(parseTgOwnerCommand("/حرفه‌ای سقف ۵"), { action: "cap", n: 5 });
for (const wrong of ["/حرفه‌ای سقف 0", "/حرفه‌ای سقف 101", "/حرفه‌ای سقف"]) assert.equal(parseTgOwnerCommand(wrong), null);
let status = await runTgOwnerCommand(env, { action: "cap", n: 1 });
assert.match(status, /امروز: ۰ از ۱ درخواست/); assert.match(status, /• ارسال — بدون پل: آپلود ✅/);
await say("/// a"); await say("/// b", { sender: "u2" }); assert.equal(jobs().length, 1); assert.match(texts(), /سقف امروز/);
const tools = await runSongOwnerCommand(env, { action: "tools" });
assert.match(tools, /\/\/\/\): روشن ✅ \| امروز ۱ از ۱ \| فعال ۱/);

// auth
assert.equal((await handleTgApi(new Request("https://w.example/api/tg/next", { method: "POST" }), env)).status, 401);
console.log("all checks passed");
