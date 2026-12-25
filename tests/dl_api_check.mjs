// Node check for src/dl_api.js (in-memory SQLite D1 shim, mocked fetch). Run by tests/test_dl_api.py.
import { DatabaseSync } from "node:sqlite";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { handleDlApi } from "../src/dl_api.js";
import { runDlLinkCleanupDispatch } from "../src/dl_cron.js";
import { cleanupCaches, CACHE_KEEP_MS, CACHE_BATCH, LEGACY_YT_CUTOFF_MS } from "../src/cache_cleanup.js";
import { handleDlGroup, LOWER_QUALITY_CANCEL_TEXT, PENDING_EXPIRED_TEXT, PENDING_REPLACED_TEXT, lowerQualityQuestionText, resetDlTablesFlagForTests, runDlOwnerCommand, savePending, settleStuckSending } from "../src/dl_intake.js";
import { handleSongGroup, resetSongTablesForTests, ensureSongTables } from "../src/song_intake.js";

const unstyled = (b) => (b && typeof b.text === "string" ? { ...b, text: b.text.replaceAll("\n\u200c", "؛ ") } : b); // compare the words; the layout has its own check
const TOKEN = "t".repeat(40);
const DL_API_SOURCE = readFileSync(new URL("../src/dl_api.js", import.meta.url), "utf8");
const sourceObjectText = (key) => {
  const line = DL_API_SOURCE.split("\n").find((value) => value.trimStart().startsWith(key + ": "));
  assert.ok(line, "source text constant missing: " + key);
  return JSON.parse(line.slice(line.indexOf(":") + 1).trim().replace(/,$/, ""));
};
const sourceAssignmentText = (name) => {
  const prefix = "const " + name + " = ";
  const line = DL_API_SOURCE.split("\n").find((value) => value.startsWith(prefix));
  assert.ok(line, "source text constant missing: " + name);
  return JSON.parse(line.slice(prefix.length).trim().replace(/;$/, ""));
};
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
let generatedMessageId = 0;
let generatedEventId = 0;
let failedRubikaMethods = new Set();
const nextTestId = (prefix) => prefix + "-" + (++generatedEventId);
globalThis.fetch = async (url, opts) => {
  const urlText = String(url);
  const parsed = new URL(urlText);
  const method = parsed.pathname.split("/").pop();
  let data = {};
  if (parsed.hostname === "botapi.rubika.ir" && method === "sendMessage") {
    data = { message_id: "rubika-message-" + (++generatedMessageId) };
  }
  calls.push({ method, url: urlText, body: unstyled(JSON.parse(opts.body)), data });
  if (parsed.hostname === "botapi.rubika.ir" && failedRubikaMethods.has(method)) {
    return new Response(JSON.stringify({ status: "ERROR", data }), { status: 200 });
  }
  return new Response(JSON.stringify({ status: "OK", data }), { status: 200 });
};
const rubika = (m) => calls.filter((c) => c.method === m && new URL(c.url).hostname === "botapi.rubika.ir");

async function fresh() {
  resetDlTablesFlagForTests();
  resetSongTablesForTests();
  calls = [];
  generatedMessageId = 0;
  generatedEventId = 0;
  failedRubikaMethods = new Set();
  const env = { DB: makeDB(), RUBIKA_TOKEN: "x".repeat(32), AGENT_API_TOKEN: TOKEN, GITHUB_DISPATCH_TOKEN: "gh-test" };
  await handleDlApi(req("/api/dl/next", {}), env); // creates the tables
  return env;
}
const req = (path, body, auth = "Bearer " + TOKEN, method = "POST") => new Request("https://w.example" + path, { method, headers: { authorization: auth, "content-type": "application/json" }, body: method === "POST" ? JSON.stringify(body) : undefined });
const call = async (env, path, body) => { const r = await handleDlApi(req(path, body), env); return { status: r.status, body: await r.json() }; };
const addJob = (env, over = {}) => {
  const result = env.DB.db.prepare("INSERT INTO dl_jobs(key,platform,canonical,needs_resolve,chat_id,reply_mid,status_mid,sender,status,created_at,claimed_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)")
    .run(over.key || "ig:ABCDE12345", over.platform || "instagram", over.canonical || "https://www.instagram.com/reel/ABCDE12345/", over.needs ?? 0, over.chat_id || "g0X", over.reply_mid || "m1", Object.hasOwn(over, "status_mid") ? over.status_mid : "st1", over.sender || "u0A", over.status || "queued", over.created ?? Date.now(), over.claimed ?? null);
  return Number(result.lastInsertRowid);
};
const job = (env, id) => env.DB.db.prepare("SELECT * FROM dl_jobs WHERE id = ?").get(id);
const GROUP = "g0HOrsP0541eac40b98b1ac48a542eac";
const memberEvent = (sender, text, replyTo = "") => ({
  kind: "text", chat: GROUP, mid: nextTestId("answer"), sender, text, replyTo,
});
async function passThroughGroupAnswer(env, ev) {
  const pending = [];
  const ctx = { waitUntil: (promise) => pending.push(promise) };
  const songConsumed = await handleSongGroup(env, ctx, ev, null);
  const dlConsumed = await handleDlGroup(env, ctx, ev);
  await Promise.all(pending);
  return { songConsumed, dlConsumed };
}
async function makeTooLargeYoutubeQuestion(env, quality = 720) {
  const sender = nextTestId("member");
  const replyMid = nextTestId("source");
  const statusMid = nextTestId("status");
  const videoId = "abcdefghijk";
  const key = "yt:" + videoId + ":" + quality;
  const canonical = "https://www.youtube.com/watch?v=" + videoId;
  const jobId = addJob(env, { key, platform: "youtube", canonical, chat_id: GROUP, reply_mid: replyMid, status_mid: statusMid, sender });
  env.DB.db.prepare("INSERT INTO dl_members(user_guid,last_at) VALUES(?,?)").run("yt|" + sender, Date.now());
  const item = (await call(env, "/api/dl/next", {})).body.item;
  assert.equal(item.id, jobId);
  assert.equal((await call(env, "/api/dl/mark", { id: jobId, status: "failed", error: "too_large" })).body.updated, true);
  return { jobId, sender, replyMid, statusMid, videoId, key, canonical };
}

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
  const env = await fresh(); addJob(env, { status: "sending", claimed: Date.now() - 91 * 60000 });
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
  const env = await fresh(); addJob(env, { status_mid: null, reply_mid: "stuck-original", status: "sending", claimed: Date.now() - 91 * 60000 });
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

// Temporary MEGA links: strict validation, one-way job transition, and status delivery.
{
  const env = await fresh();
  const jobId = addJob(env);
  const item = (await call(env, "/api/dl/next", {})).body.item;
  await call(env, "/api/dl/mark", { id: item.id, status: "sending" });
  const url = "https://mega.nz/file/AbCd1234#" + "a".repeat(32);
  const remote = "/Rubika-Agent/tmp-links/dl" + jobId + "-12345678.mp4";
  assert.equal((await call(env, "/api/dl/mark", { id: item.id, status: "link", url: "https://evil.example/x", remote_path: remote })).status, 400);
  assert.equal((await call(env, "/api/dl/mark", { id: item.id, status: "link", url, remote_path: "/Rubika-Agent/staging/dl7-12345678.mp4" })).status, 400);
  assert.equal(job(env, item.id).status, "sending");
  assert.equal((await call(env, "/api/dl/mark", { id: item.id, status: "link", url, remote_path: remote, ttl_minutes: 60 })).body.updated, true);
  assert.equal(job(env, item.id).status, "done");
  const row = env.DB.db.prepare("SELECT job_id,remote_path,expires_at,deleted_at FROM dl_links").get();
  assert.equal(row.job_id, item.id);
  assert.equal(row.remote_path, remote);
  assert.ok(row.expires_at > Date.now());
  assert.equal(row.deleted_at, null);
  // the link is a NEW reply to the request, the status message is deleted, and the link message is remembered
  const linkSend = rubika("sendMessage").at(-1);
  assert.ok(linkSend.body.text.includes(url));
  assert.equal(linkSend.body.reply_to_message_id, job(env, item.id).reply_mid);
  assert.equal(rubika("editMessageText").filter((c) => c.body.text.includes(url)).length, 0);
  assert.ok(rubika("deleteMessage").length >= 1);
  assert.equal(job(env, item.id).status_mid, linkSend.data.message_id);
}
// A MEGA link is accepted only from sending; stale jobs cannot create rows.
{
  const env = await fresh();
  const jobId = addJob(env);
  const item = job(env, jobId);
  const url = "https://mega.nz/file/AbCd1234#" + "b".repeat(32);
  const result = await call(env, "/api/dl/mark", { id: item.id, status: "link", url, remote_path: "/Rubika-Agent/tmp-links/dl" + jobId + "-12345678.mp4" });
  assert.equal(result.body.updated, false);
  assert.equal(env.DB.db.prepare("SELECT COUNT(*) AS c FROM dl_links").get().c, 0);
}
// A rejected link reply is not sent twice: the status message is edited to show the link.
{
  const env = await fresh();
  const jobId = addJob(env);
  const item = (await call(env, "/api/dl/next", {})).body.item;
  await call(env, "/api/dl/mark", { id: item.id, status: "sending" });
  const replyMid = job(env, jobId).reply_mid;
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, opts) => {
    const method = String(url).split("/").pop();
    calls.push({ method, url: String(url), body: JSON.parse(opts.body) });
    if (method === "sendMessage") return new Response(JSON.stringify({ status: "FAIL" }), { status: 200 });
    return new Response(JSON.stringify({ status: "OK", data: {} }), { status: 200 });
  };
  try {
    const linkUrl = "https://mega.nz/file/AbCd1234#" + "c".repeat(32);
    const remote = "/Rubika-Agent/tmp-links/dl" + jobId + "-12345678.mp4";
    assert.equal((await call(env, "/api/dl/mark", { id: item.id, status: "link", url: linkUrl, remote_path: remote })).body.updated, true);
    assert.equal(rubika("sendMessage").filter((c) => c.body.text.includes(linkUrl)).length, 1);
    assert.equal(rubika("sendMessage").at(-1).body.reply_to_message_id, replyMid);
    assert.ok(rubika("editMessageText").at(-1).body.text.includes(linkUrl));
  } finally {
    globalThis.fetch = originalFetch;
  }
}
// link_failed records a bounded reason, refunds the correct counter, and edits the existing status.
{
  const env = await fresh();
  addJob(env, { key: "yt:abcdefghijk:480", platform: "youtube", sender: "u0YT" });
  env.DB.db.exec("INSERT INTO dl_members(user_guid,last_at) VALUES('yt|u0YT',999),('u0YT',777)");
  const item = (await call(env, "/api/dl/next", {})).body.item;
  await call(env, "/api/dl/mark", { id: item.id, status: "sending" });
  assert.equal((await call(env, "/api/dl/mark", { id: item.id, status: "link_failed", reason: "send_failed" })).body.updated, true);
  assert.equal(job(env, item.id).status, "failed");
  assert.equal(job(env, item.id).error, "send_failed");
  assert.equal(env.DB.db.prepare("SELECT last_at FROM dl_members WHERE user_guid='yt|u0YT'").get().last_at, 0);
  assert.equal(env.DB.db.prepare("SELECT last_at FROM dl_members WHERE user_guid='u0YT'").get().last_at, 777);
  assert.equal(rubika("editMessageText").at(-1).body.text, sourceObjectText("send_failed"));
}
// Missing/invalid reason never claims "too large".
{
  const env = await fresh(); addJob(env);
  const item = (await call(env, "/api/dl/next", {})).body.item;
  await call(env, "/api/dl/mark", { id: item.id, status: "sending" });
  await call(env, "/api/dl/mark", { id: item.id, status: "link_failed", reason: "DROP TABLE;" });
  assert.equal(job(env, item.id).error, "link_unavailable");
  assert.equal(rubika("editMessageText").at(-1).body.text, sourceObjectText("link_unavailable"));
}
// A YouTube file without audio fails with its own message, refunds the YouTube throttle, and is never cached.
{
  const env = await fresh();
  addJob(env, { key: "yt:abcdefghijk:720", platform: "youtube", canonical: "https://www.youtube.com/watch?v=abcdefghijk", sender: "u0YT" });
  env.DB.db.exec("INSERT INTO dl_members(user_guid,last_at) VALUES('yt|u0YT',222)");
  const { body: { item } } = await call(env, "/api/dl/next", {});
  assert.equal((await call(env, "/api/dl/mark", { id: item.id, status: "failed", error: "no_audio" })).body.updated, true);
  assert.equal(job(env, item.id).status, "failed");
  assert.equal(job(env, item.id).error, "no_audio");
  assert.equal(env.DB.db.prepare("SELECT last_at FROM dl_members WHERE user_guid='yt|u0YT'").get().last_at, 0);
  assert.equal(rubika("editMessageText").at(-1).body.text, sourceObjectText("no_audio"));
  assert.match(sourceObjectText("no_audio"), /بدون صدا/);
  assert.equal(env.DB.db.prepare("SELECT COUNT(*) AS c FROM dl_cache").get().c, 0);
}

// A 720p too_large YouTube job asks for 480p in the existing status and refunds its throttle.
{
  const env = await fresh();
  const created = await makeTooLargeYoutubeQuestion(env, 720);
  const pending = env.DB.db.prepare("SELECT * FROM dl_pending WHERE chat_id=? AND sender=? AND kind='lowerquality'")
    .get(GROUP, created.sender);
  assert.equal(job(env, created.jobId).status, "failed");
  assert.equal(job(env, created.jobId).error, "too_large");
  assert.equal(pending.key, "yt:" + created.videoId + ":480");
  assert.equal(pending.canonical, created.canonical);
  assert.equal(pending.req_mid, created.replyMid);
  assert.equal(pending.ask_mid, created.statusMid);
  assert.equal(env.DB.db.prepare("SELECT last_at FROM dl_members WHERE user_guid=?").get("yt|" + created.sender).last_at, 0);
  const edited = rubika("editMessageText").filter(c => c.body.message_id === created.statusMid);
  assert.equal(edited.length, 1);
  assert.equal(edited[0].body.text, lowerQualityQuestionText(720, 480));
  assert.equal(edited.some(c => c.body.text === sourceObjectText("too_large")), false);
  assert.equal(rubika("sendMessage").length, 0);
}

// A 480p job offers 360p; 360p, Instagram and TikTok keep the plain failure.
{
  const env = await fresh();
  const created = await makeTooLargeYoutubeQuestion(env, 480);
  const pending = env.DB.db.prepare("SELECT * FROM dl_pending WHERE sender=? AND kind='lowerquality'").get(created.sender);
  assert.equal(pending.key, "yt:" + created.videoId + ":360");
  assert.equal(rubika("editMessageText").at(-1).body.text, lowerQualityQuestionText(480, 360));
}
for (const [platform, key, canonical] of [
  ["youtube", "yt:abcdefghijk:360", "https://www.youtube.com/watch?v=abcdefghijk"],
  ["instagram", "ig:ABCDE12345", "https://www.instagram.com/reel/ABCDE12345/"],
  ["tiktok", "tt:7212345678901234567", "https://www.tiktok.com/@a/video/7212345678901234567"],
]) {
  const env = await fresh();
  const sender = nextTestId("member");
  const statusMid = nextTestId("status");
  const jobId = addJob(env, { key, platform, canonical, chat_id: GROUP, reply_mid: nextTestId("source"), status_mid: statusMid, sender });
  const result = await call(env, "/api/dl/next", {});
  assert.equal(result.body.item.id, jobId);
  assert.equal((await call(env, "/api/dl/mark", { id: jobId, status: "failed", error: "too_large" })).body.updated, true);
  assert.equal(env.DB.db.prepare("SELECT COUNT(*) AS c FROM dl_pending WHERE sender=? AND kind='lowerquality'").get(sender).c, 0);
  assert.equal(rubika("editMessageText").at(-1).body.text, sourceObjectText("too_large"));
}

// If editing the old status fails, send a reply question and store its generated Rubika message id.
{
  const env = await fresh();
  const sender = nextTestId("member"), replyMid = nextTestId("source"), statusMid = nextTestId("status");
  const jobId = addJob(env, { key: "yt:abcdefghijk:720", platform: "youtube", canonical: "https://www.youtube.com/watch?v=abcdefghijk", chat_id: GROUP, reply_mid: replyMid, status_mid: statusMid, sender });
  await call(env, "/api/dl/next", {});
  failedRubikaMethods = new Set(["editMessageText"]);
  assert.equal((await call(env, "/api/dl/mark", { id: jobId, status: "failed", error: "too_large" })).body.updated, true);
  failedRubikaMethods = new Set();
  const pending = env.DB.db.prepare("SELECT * FROM dl_pending WHERE sender=? AND kind='lowerquality'").get(sender);
  const question = rubika("sendMessage").at(-1);
  assert.equal(pending.ask_mid, question.data.message_id);
  assert.equal(question.body.text, lowerQualityQuestionText(720, 480));
  assert.equal(question.body.reply_to_message_id, replyMid);
  assert.notEqual(pending.ask_mid, statusMid);
}

// If both the status edit and fallback question send fail, one failed send attempt is recorded, no pending question is created, and normal failure text is shown.
{
  const env = await fresh();
  const sender = nextTestId("member"), replyMid = nextTestId("source"), statusMid = nextTestId("status");
  const jobId = addJob(env, { key: "yt:abcdefghijk:720", platform: "youtube", canonical: "https://www.youtube.com/watch?v=abcdefghijk", chat_id: GROUP, reply_mid: replyMid, status_mid: statusMid, sender });
  await call(env, "/api/dl/next", {});
  failedRubikaMethods = new Set(["editMessageText", "sendMessage"]);
  assert.equal((await call(env, "/api/dl/mark", { id: jobId, status: "failed", error: "too_large" })).body.updated, true);
  failedRubikaMethods = new Set();
  assert.equal(env.DB.db.prepare("SELECT COUNT(*) AS c FROM dl_pending WHERE sender=? AND kind='lowerquality'").get(sender).c, 0);
  assert.equal(rubika("editMessageText").at(-1).body.text, sourceObjectText("too_large"));
  const failedQuestionSend = rubika("sendMessage");
  assert.equal(failedQuestionSend.length, 1);
  assert.equal(failedQuestionSend[0].body.text, lowerQualityQuestionText(720, 480));
}

// A yes answer is accepted after the song handler declines it and queues the lower quality with original link ids.
{
  const env = await fresh();
  env.DB.db.prepare("INSERT INTO panel_state(key,value) VALUES('dl_enabled','true')").run();
  const created = await makeTooLargeYoutubeQuestion(env, 720);
  const pendingQuestion = env.DB.db.prepare("SELECT * FROM dl_pending WHERE sender=? AND kind='lowerquality'").get(created.sender);
  assert.ok(pendingQuestion);
  assert.equal(env.DB.db.prepare("SELECT last_at FROM dl_members WHERE user_guid=?").get("yt|" + created.sender).last_at, 0);
  const answer = memberEvent(created.sender, "بله", pendingQuestion.ask_mid);
  const result = await passThroughGroupAnswer(env, answer);
  assert.equal(result.songConsumed, false);
  assert.equal(result.dlConsumed, true);
  const lowerJob = env.DB.db.prepare("SELECT * FROM dl_jobs WHERE key=? AND status='queued'").get("yt:" + created.videoId + ":480");
  assert.ok(lowerJob);
  assert.equal(lowerJob.reply_mid, created.replyMid);
  assert.equal(lowerJob.status_mid, pendingQuestion.ask_mid);
  assert.equal(lowerJob.canonical, created.canonical);
  assert.ok(env.DB.db.prepare("SELECT last_at FROM dl_members WHERE user_guid=?").get("yt|" + created.sender).last_at > 0);
  assert.equal(env.DB.db.prepare("SELECT COUNT(*) AS c FROM dl_pending WHERE sender=? AND kind='lowerquality'").get(created.sender).c, 0);
  assert.ok(rubika("deleteMessage").some(c => c.body.message_id === answer.mid));
}

// A no answer edits the question to the source-defined cancel text and creates no lower-quality job.
{
  const env = await fresh();
  env.DB.db.prepare("INSERT INTO panel_state(key,value) VALUES('dl_enabled','true')").run();
  const created = await makeTooLargeYoutubeQuestion(env, 480);
  const pendingQuestion = env.DB.db.prepare("SELECT * FROM dl_pending WHERE sender=? AND kind='lowerquality'").get(created.sender);
  const answer = memberEvent(created.sender, "نه", pendingQuestion.ask_mid);
  const result = await passThroughGroupAnswer(env, answer);
  assert.equal(result.songConsumed, false);
  assert.equal(result.dlConsumed, true);
  assert.equal(env.DB.db.prepare("SELECT COUNT(*) AS c FROM dl_jobs WHERE key=?").get("yt:" + created.videoId + ":360").c, 0);
  assert.equal(env.DB.db.prepare("SELECT COUNT(*) AS c FROM dl_pending WHERE sender=? AND kind='lowerquality'").get(created.sender).c, 0);
  assert.equal(rubika("editMessageText").at(-1).body.text, LOWER_QUALITY_CANCEL_TEXT);
  assert.ok(rubika("deleteMessage").some(c => c.body.message_id === answer.mid));
}

// Other members and wrong reply targets do nothing; a late correct reply only marks the question expired.
{
  const env = await fresh();
  env.DB.db.prepare("INSERT INTO panel_state(key,value) VALUES('dl_enabled','true')").run();
  const created = await makeTooLargeYoutubeQuestion(env, 720);
  const stranger = memberEvent(nextTestId("stranger"), "بله", created.statusMid);
  const strangerResult = await passThroughGroupAnswer(env, stranger);
  assert.equal(strangerResult.songConsumed, false);
  assert.equal(strangerResult.dlConsumed, false);
  assert.equal(env.DB.db.prepare("SELECT COUNT(*) AS c FROM dl_pending WHERE sender=? AND kind='lowerquality'").get(created.sender).c, 1);
  const wrong = memberEvent(created.sender, "بله", nextTestId("not-the-question"));
  const wrongResult = await passThroughGroupAnswer(env, wrong);
  assert.equal(wrongResult.songConsumed, false);
  assert.equal(wrongResult.dlConsumed, false);
  assert.equal(env.DB.db.prepare("SELECT COUNT(*) AS c FROM dl_pending WHERE sender=? AND kind='lowerquality'").get(created.sender).c, 1);
  env.DB.db.prepare("UPDATE dl_pending SET created_at=? WHERE sender=? AND kind='lowerquality'")
    .run(Date.now() - 3 * 60 * 1000 - 1, created.sender);
  const late = memberEvent(created.sender, "بله", created.statusMid);
  const lateResult = await passThroughGroupAnswer(env, late);
  assert.equal(lateResult.dlConsumed, false);
  assert.equal(env.DB.db.prepare("SELECT COUNT(*) AS c FROM dl_pending WHERE sender=? AND kind='lowerquality'").get(created.sender).c, 0);
  assert.equal(env.DB.db.prepare("SELECT COUNT(*) AS c FROM dl_jobs WHERE key=?").get("yt:" + created.videoId + ":480").c, 0);
  const expired = rubika("editMessageText").filter(c => c.body.message_id === created.statusMid).at(-1);
  assert.equal(expired.body.text, PENDING_EXPIRED_TEXT);
}

// An unavailable MEGA link uses the dedicated source-defined error message.
{
  const env = await fresh();
  const jobId = addJob(env);
  const item = (await call(env, "/api/dl/next", {})).body.item;
  await call(env, "/api/dl/mark", { id: item.id, status: "sending" });
  assert.equal((await call(env, "/api/dl/mark", { id: item.id, status: "link_failed", reason: "link_unavailable" })).body.updated, true);
  assert.equal(job(env, jobId).error, "link_unavailable");
  assert.equal(rubika("editMessageText").at(-1).body.text, sourceObjectText("link_unavailable"));
  assert.equal(/\d/.test(sourceObjectText("too_long")), false);
}

// Expiry queries return only due, undeleted rows; acknowledgement is idempotent.
{
  const env = await fresh();
  const jobId = addJob(env);
  const now = Date.now();
  env.DB.db.prepare("INSERT INTO dl_links(job_id,remote_path,expires_at,deleted_at) VALUES(?,?,?,NULL)")
    .run(jobId, "/Rubika-Agent/tmp-links/dl" + jobId + "-11111111.mp4", now - 1);
  env.DB.db.prepare("INSERT INTO dl_links(job_id,remote_path,expires_at,deleted_at) VALUES(?,?,?,NULL)")
    .run(jobId, "/Rubika-Agent/tmp-links/dl" + jobId + "-22222222.mp4", now + 60000);
  env.DB.db.prepare("INSERT INTO dl_links(job_id,remote_path,expires_at,deleted_at) VALUES(?,?,?,?)")
    .run(jobId, "/Rubika-Agent/tmp-links/dl" + jobId + "-33333333.mp4", now - 1000, now - 500);
  const expired = await call(env, "/api/dl/expired", {});
  assert.deepEqual(expired.body.items.map((row) => row.remote_path), ["/Rubika-Agent/tmp-links/dl" + jobId + "-11111111.mp4"]);
}
// Expired-done edits the status once and does not edit on a duplicate acknowledgement.
{
  const env = await fresh();
  const jobId = addJob(env);
  const now = Date.now();
  const linkInsert = env.DB.db.prepare("INSERT INTO dl_links(job_id,remote_path,expires_at) VALUES(?,?,?)")
    .run(jobId, "/Rubika-Agent/tmp-links/dl" + jobId + "-12345678.mp4", now - 1);
  const linkId = Number(linkInsert.lastInsertRowid);
  assert.equal((await call(env, "/api/dl/expired_done", { id: linkId })).body.updated, true);
  assert.ok(env.DB.db.prepare("SELECT deleted_at FROM dl_links WHERE id=?").get(linkId).deleted_at);
  assert.equal(rubika("editMessageText").length, 1);
  assert.equal(rubika("editMessageText")[0].body.text, sourceAssignmentText("EXPIRED_TEXT"));
  assert.equal((await call(env, "/api/dl/expired_done", { id: linkId })).body.updated, false);
  assert.equal(rubika("editMessageText").length, 1);
}
// Link-expired and link_failed notices are replies to the original request when the job has no status message of its own.
{
  const env = await fresh();
  const jobId = addJob(env, { status_mid: null, reply_mid: "expired-original" });
  const linkInsert = env.DB.db.prepare("INSERT INTO dl_links(job_id,remote_path,expires_at) VALUES(?,?,?)")
    .run(jobId, "/Rubika-Agent/tmp-links/dl" + jobId + "-12345678.mp4", Date.now() - 1);
  assert.equal((await call(env, "/api/dl/expired_done", { id: Number(linkInsert.lastInsertRowid) })).body.updated, true);
  assert.equal(rubika("sendMessage").length, 1);
  assert.equal(rubika("sendMessage")[0].body.reply_to_message_id, "expired-original");
  assert.equal(rubika("sendMessage")[0].body.text, sourceAssignmentText("EXPIRED_TEXT"));
  assert.equal(rubika("editMessageText").length, 0);
}
{
  const env = await fresh();
  addJob(env, { status_mid: null, reply_mid: "link-failed-original" });
  const item = (await call(env, "/api/dl/next", {})).body.item;
  await call(env, "/api/dl/mark", { id: item.id, status: "sending" });
  assert.equal((await call(env, "/api/dl/mark", { id: item.id, status: "link_failed", reason: "link_unavailable" })).body.updated, true);
  assert.equal(rubika("sendMessage").length, 1);
  assert.equal(rubika("sendMessage")[0].body.reply_to_message_id, "link-failed-original");
  assert.equal(rubika("sendMessage")[0].body.text, sourceObjectText("link_unavailable"));
  assert.equal(rubika("editMessageText").length, 0);
}
// All new public API endpoints reject missing and invalid bearer tokens.
{
  const env = await fresh();
  for (const path of ["/api/dl/expired", "/api/dl/expired_done"]) {
    assert.equal((await handleDlApi(req(path, {}, ""), env)).status, 401);
    assert.equal((await handleDlApi(req(path, {}, "Bearer invalid"), env)).status, 401);
  }
}
// Worker cron dispatch: no due rows -> no fetch; due rows dispatch once; ten-minute cooldown suppresses repeats.
{
  const env = await fresh();
  const jobId = addJob(env);
  env.GITHUB_DISPATCH_TOKEN = "g".repeat(40);
  calls = [];
  const now = 2000000;
  assert.deepEqual(await runDlLinkCleanupDispatch(env, now), { ok: true, skipped: "nothing_due" });
  assert.equal(calls.length, 0);
  env.DB.db.prepare("INSERT INTO dl_links(job_id,remote_path,expires_at) VALUES(?,?,?)")
    .run(jobId, "/Rubika-Agent/tmp-links/dl" + jobId + "-12345678.mp4", now - 1);
  assert.deepEqual(await runDlLinkCleanupDispatch(env, now), { ok: true });
  assert.equal(calls.filter((c) => c.url.includes("/dl-link-cleanup.yml/dispatches")).length, 1);
  assert.deepEqual(await runDlLinkCleanupDispatch(env, now + 9 * 60 * 1000), { ok: true, skipped: "recent" });
  assert.equal(calls.filter((c) => c.url.includes("/dl-link-cleanup.yml/dispatches")).length, 1);
}

// Cache cleanup: 60-day TTL, one-time purge of old yt: rows, indexes, at most once an hour.
{
  const env = await fresh();
  await ensureSongTables(env);
  const now = LEGACY_YT_CUTOFF_MS + 100 * 86400000;
  const old = now - CACHE_KEEP_MS - 1000;
  const recent = now - 1000;
  const dlInsert = env.DB.db.prepare("INSERT INTO dl_cache(key,file_id,created_at) VALUES(?,?,?)");
  dlInsert.run("yt:aaaaaaaaaaa:720", "f1", LEGACY_YT_CUTOFF_MS - 1000);
  dlInsert.run("yt:bbbbbbbbbbb:480", "f2", recent);
  dlInsert.run("ig:OLD0000000", "f3", old);
  dlInsert.run("ig:NEW0000000", "f4", recent);
  const songInsert = env.DB.db.prepare("INSERT INTO song_cache(key,file_id,caption,created_at) VALUES(?,?,?,?)");
  songInsert.run("song:old", "s1", null, old);
  songInsert.run("song:new", "s2", null, recent);
  assert.deepEqual(await cleanupCaches(env, now), { legacy: 1, dl: 1, song: 1 });
  assert.deepEqual(env.DB.db.prepare("SELECT key FROM dl_cache ORDER BY key").all().map((r) => r.key), ["ig:NEW0000000", "yt:bbbbbbbbbbb:480"]);
  assert.deepEqual(env.DB.db.prepare("SELECT key FROM song_cache").all().map((r) => r.key), ["song:new"]);
  assert.equal(env.DB.db.prepare("SELECT value FROM panel_state WHERE key='dl_cache_yt_purged_v1'").get().value, "true");
  assert.deepEqual(await cleanupCaches(env, now + 60000), { skipped: "recent" });
  const indexes = env.DB.db.prepare("SELECT name FROM sqlite_master WHERE type='index'").all().map((r) => r.name);
  assert.ok(indexes.includes("idx_dl_cache_created") && indexes.includes("song_cache_created"));
  assert.deepEqual(await cleanupCaches({}, now), { skipped: "no_db" });
}
// Cleanup works in batches of at most 500 rows per run.
{
  const env = await fresh();
  await ensureSongTables(env);
  const now = LEGACY_YT_CUTOFF_MS + 100 * 86400000;
  const insert = env.DB.db.prepare("INSERT INTO dl_cache(key,file_id,created_at) VALUES(?,?,?)");
  for (let i = 0; i < CACHE_BATCH + 1; i += 1) insert.run("ig:BATCH" + String(i).padStart(6, "0"), "f", now - CACHE_KEEP_MS - 1000);
  await cleanupCaches(env, now);
  assert.equal(env.DB.db.prepare("SELECT COUNT(*) AS c FROM dl_cache").get().c, 1);
  await cleanupCaches(env, now + 61 * 60000);
  assert.equal(env.DB.db.prepare("SELECT COUNT(*) AS c FROM dl_cache").get().c, 0);
}

// A job in "sending" for 31 minutes is still working (a MEGA upload can take an hour): it is not touched.
{
  const env = await fresh(); addJob(env, { status: "sending", claimed: Date.now() - 31 * 60000 });
  await call(env, "/api/dl/next", {});
  assert.equal(job(env, 1).status, "sending"); assert.equal(rubika("editMessageText").length, 0);
}
// The Worker cron settles a stuck "sending" job even when no runner calls /api/dl/next.
{
  const env = await fresh(); addJob(env, { status: "sending", claimed: Date.now() - 91 * 60000 });
  addJob(env, { key: "ig:FRESHSEND01", status: "sending", claimed: Date.now() - 5 * 60000 });
  assert.equal(await settleStuckSending(env, Date.now()), 1);
  assert.equal(job(env, 1).status, "uncertain"); assert.ok(job(env, 1).done_at);
  assert.equal(job(env, 2).status, "sending");
  assert.match(rubika("editMessageText").pop().body.text, /نامعلوم/);
}
// A job in "sending" counts as active: the same link is a duplicate, the 3-job limit includes it, and the owner status counts it.
{
  const env = await fresh();
  env.DB.db.prepare("INSERT INTO panel_state(key,value) VALUES('dl_enabled','true')").run();
  addJob(env, { key: "ig:ABCDE12345", chat_id: GROUP, status: "sending", claimed: Date.now() - 5 * 60000 });
  const pending = []; const ctx = { waitUntil: (p) => pending.push(p) };
  const dupEvent = { kind: "text", chat: GROUP, mid: nextTestId("dup"), sender: "u0D", text: "/ https://www.instagram.com/reel/ABCDE12345/" };
  assert.equal(await handleDlGroup(env, ctx, dupEvent), true); await Promise.all(pending);
  assert.equal(env.DB.db.prepare("SELECT COUNT(*) c FROM dl_jobs").get().c, 1);
  assert.match(rubika("sendMessage").at(-1).body.text, /در حال آماده‌سازی است/);
  assert.ok((await runDlOwnerCommand(env, { action: "status" })).includes("در جریان: ۱"));
}
{
  const env = await fresh();
  env.DB.db.prepare("INSERT INTO panel_state(key,value) VALUES('dl_enabled','true')").run();
  for (const k of ["ig:SEND000001", "ig:SEND000002", "ig:SEND000003"]) addJob(env, { key: k, chat_id: GROUP, status: "sending", claimed: Date.now() - 5 * 60000 });
  const pending = []; const ctx = { waitUntil: (p) => pending.push(p) };
  const busyEvent = { kind: "text", chat: GROUP, mid: nextTestId("busy"), sender: "u0E", text: "/ https://www.instagram.com/reel/NEWLINK0001/" };
  assert.equal(await handleDlGroup(env, ctx, busyEvent), true); await Promise.all(pending);
  assert.equal(env.DB.db.prepare("SELECT COUNT(*) c FROM dl_jobs").get().c, 3);
  assert.match(rubika("sendMessage").at(-1).body.text, /چند دانلود در جریان/);
}

// A newer question from the same member replaces the older one and closes the old message; the same message id and other members are untouched.
{
  const env = await fresh();
  const ev = { chat: GROUP, mid: "req-1", sender: "u0B" };
  const request = { key: "yt:abcdefghijk", platform: "youtube", canonical: "https://www.youtube.com/watch?v=abcdefghijk", needsResolve: false };
  await savePending(env, ev, "quality", request, "ask-1");
  await savePending(env, { ...ev, mid: "req-2" }, "songvideo", request, "ask-2");
  const rows = env.DB.db.prepare("SELECT kind, ask_mid FROM dl_pending WHERE sender='u0B'").all();
  assert.equal(rows.length, 1); assert.equal(rows[0].kind, "songvideo"); assert.equal(rows[0].ask_mid, "ask-2");
  assert.equal(rubika("editMessageText").length, 1);
  assert.equal(rubika("editMessageText")[0].body.message_id, "ask-1");
  assert.equal(rubika("editMessageText")[0].body.text, PENDING_REPLACED_TEXT);
  await savePending(env, { ...ev, mid: "req-3" }, "lowerquality", request, "ask-2");
  assert.equal(rubika("editMessageText").length, 1);
  await savePending(env, { ...ev, sender: "u0C", mid: "req-4" }, "quality", request, "ask-9");
  assert.equal(env.DB.db.prepare("SELECT COUNT(*) c FROM dl_pending").get().c, 2);
  assert.equal(rubika("editMessageText").length, 1);
}

// A failed photo upload never claims that a download link was tried (photos get no link).
{
  const env = await fresh();
  const id = addJob(env, { status: "running", claimed: Date.now() });
  await call(env, "/api/dl/mark", { id, status: "failed", error: "upload_failed" });
  assert.equal(job(env, id).error, "upload_failed");
  assert.equal(rubika("editMessageText").at(-1).body.text, "❌ آپلود عکس در روبیکا انجام نشد؛ کمی بعد دوباره امتحان کن.");
}

// A refused delete is logged and the status message is edited; a delivered job never stays "preparing".
{
  const env = await fresh();
  const id = addJob(env, { status: "sending", claimed: Date.now() });
  env.DB.db.prepare("UPDATE dl_jobs SET status_mid = 'st-9' WHERE id = ?").run(id);
  failedRubikaMethods.add("deleteMessage");
  await call(env, "/api/dl/mark", { id, status: "done", file_id: "f9" });
  assert.equal(rubika("deleteMessage").length, 1);
  assert.equal(rubika("editMessageText").at(-1).body.message_id, "st-9");
  assert.equal(rubika("editMessageText").at(-1).body.text, "✅ ارسال شد.");
  assert.equal(env.DB.db.prepare("SELECT COUNT(*) AS c FROM error_log WHERE stage = 'deleteMessage'").get().c, 1);
}
// A delete with an unknown result (network error) is logged but not followed by an edit.
{
  const env = await fresh();
  const id = addJob(env, { status: "sending", claimed: Date.now() });
  env.DB.db.prepare("UPDATE dl_jobs SET status_mid = 'st-8' WHERE id = ?").run(id);
  const normal = globalThis.fetch;
  globalThis.fetch = async (url, opts) => { if (String(url).endsWith("/deleteMessage")) throw new TypeError("network"); return normal(url, opts); };
  try { await call(env, "/api/dl/mark", { id, status: "done", file_id: "f8" }); } finally { globalThis.fetch = normal; }
  assert.equal(rubika("editMessageText").length, 0);
  assert.equal(env.DB.db.prepare("SELECT error FROM error_log WHERE stage = 'deleteMessage'").get().error, "network");
}

console.log("dl_api: all checks passed");
