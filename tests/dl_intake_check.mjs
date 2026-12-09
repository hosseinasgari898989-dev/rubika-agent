// Node check for src/dl_intake.js with an in-memory SQLite D1 shim and a mocked fetch. Run by tests/test_dl_intake.py.
import { DatabaseSync } from "node:sqlite";
import assert from "node:assert/strict";
import { handleDlGroup, parseDlOwnerCommand, runDlOwnerCommand, resetDlTablesFlagForTests } from "../src/dl_intake.js";

Math.random = () => 0.99; // keep the 2% random cleanup in dl_intake.js out of the checks (it made this test flaky)
const GROUP = "g0HOrsP0541eac40b98b1ac48a542eac";
const OWNER = "u0OWNER";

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

const isGithub = (u) => new URL(u).hostname === "api.github.com";
let calls = [];
let dispatchStatus = 204;
let sendFileOk = true;
let counter = 0;
globalThis.fetch = async (url, opts) => {
  const u = String(url);
  const body = opts && opts.body ? JSON.parse(opts.body) : {};
  calls.push({ url: u, body, headers: opts && opts.headers });
  if (isGithub(u)) return new Response(dispatchStatus === 204 ? null : "{}", { status: dispatchStatus });
  if (u.includes("/sendFile") && !sendFileOk) return new Response(JSON.stringify({ status: "ERROR" }), { status: 200 });
  counter += 1;
  return new Response(JSON.stringify({ status: "OK", data: { message_id: "sm" + counter } }), { status: 200 });
};
const rubika = (m) => calls.filter((c) => c.url.includes("/" + m));
const github = () => calls.filter((c) => isGithub(c.url));
const texts = () => rubika("sendMessage").map((c) => c.body.text);

async function fresh(extraEnv = {}) {
  resetDlTablesFlagForTests();
  calls = []; dispatchStatus = 204; sendFileOk = true;
  const DB = makeDB();
  DB.db.prepare("INSERT INTO panel_state(key,value) VALUES('owner_user_guid',?)").run(OWNER);
  DB.db.prepare("INSERT INTO panel_owner(id,chat_id) VALUES(1,'b0OWNERPV')").run();
  return { DB, RUBIKA_TOKEN: "x".repeat(32), GITHUB_DISPATCH_TOKEN: "ghp_test", ...extraEnv };
}
let n = 0;
const ev = (text, sender = "u0A", chat = GROUP) => ({ kind: "text", chat, mid: "m" + (++n), sender, text, replyTo: "" });
async function send(env, e) {
  const pending = [];
  const consumed = await handleDlGroup(env, { waitUntil: (p) => pending.push(p) }, e);
  await Promise.all(pending);
  return consumed;
}
const on = (env) => env.DB.db.prepare("INSERT OR REPLACE INTO panel_state(key,value) VALUES('dl_enabled','true')").run();
const IG = (code) => "/ https://www.instagram.com/reel/" + code + "/";
const jobs = (env) => env.DB.db.prepare("SELECT * FROM dl_jobs ORDER BY id").all();

// 1. Messages that are not downloader requests are left to art / the normal panel.
{
  const env = await fresh();
  assert.equal(await send(env, ev("/ https://www.instagram.com/reel/ABCDE12345/", "u0A", "g0OTHER")), false);
  assert.equal(await send(env, ev("سلام")), false);
  assert.equal(await send(env, ev("/راهنما")), false);
  assert.equal(await send(env, ev("/دسترسی 2")), false);
  assert.equal(await send(env, ev("/مسدود @x 2 روز")), false);
  assert.equal(await send(env, ev("/https://www.instagram.com/reel/ABCDE12345/")), false, "no space after slash");
  assert.equal(await send(env, ev("/ سلام بدون لینک")), false);
  assert.equal(calls.length, 0);
}
// 2. Bare "/" is consumed silently.
{
  const env = await fresh(); await on(env);
  assert.equal(await send(env, ev("/")), true);
  assert.equal(calls.length, 0);
}
// 3. Gate closed: one polite notice per 10 minutes, no job, no dispatch.
{
  const env = await fresh();
  assert.equal(await send(env, ev(IG("ABCDE12345"))), true);
  assert.equal(await send(env, ev(IG("ABCDE12346"), "u0B")), true);
  assert.equal(texts().length, 1); assert.match(texts()[0], /غیرفعال/);
  assert.equal(jobs(env).length, 0); assert.equal(github().length, 0);
}
// 4. Owner command toggles the gate; non-owner is ignored (falls through).
{
  const env = await fresh();
  assert.deepEqual(parseDlOwnerCommand("/دانلود روشن"), { action: "on" });
  assert.deepEqual(parseDlOwnerCommand("/dl off"), { action: "off" });
  assert.deepEqual(parseDlOwnerCommand("/دانلود"), { action: "status" });
  assert.equal(parseDlOwnerCommand("/دانلود چیزی"), null);
  assert.equal(await send(env, ev("/دانلود روشن", "u0A")), false);
  assert.equal(env.DB.db.prepare("SELECT value FROM panel_state WHERE key='dl_enabled'").get(), undefined);
  assert.equal(await send(env, ev("/دانلود روشن", OWNER)), true);
  assert.equal(env.DB.db.prepare("SELECT value FROM panel_state WHERE key='dl_enabled'").get().value, "true");
  assert.match(texts().pop(), /روشن/);
  assert.equal(await send(env, ev("/دانلود خاموش", OWNER)), true);
  assert.equal(env.DB.db.prepare("SELECT value FROM panel_state WHERE key='dl_enabled'").get().value, "false");
}
// 5. Valid request: job + reply status message + one dispatch; remembered for art.
{
  const env = await fresh(); await on(env);
  const e = ev(IG("ABCDE12345"));
  assert.equal(await send(env, e), true);
  const j = jobs(env); assert.equal(j.length, 1);
  assert.equal(j[0].key, "ig:ABCDE12345"); assert.equal(j[0].status, "queued"); assert.equal(j[0].reply_mid, e.mid);
  assert.equal(j[0].canonical, "https://www.instagram.com/reel/ABCDE12345/"); assert.ok(j[0].status_mid);
  const sm = rubika("sendMessage"); assert.equal(sm.length, 1); assert.equal(sm[0].body.reply_to_message_id, e.mid);
  assert.equal(github().length, 1);
  assert.match(github()[0].url, /workflows\/media-download\.yml\/dispatches$/);
  assert.equal(github()[0].headers.Authorization, "Bearer ghp_test");
  assert.deepEqual(github()[0].body, { ref: "main" });
  assert.ok(env.DB.db.prepare("SELECT 1 FROM art_group_msgs WHERE message_id = ?").get(e.mid));
  // Redelivery of the same event does nothing.
  assert.equal(await send(env, e), true); assert.equal(jobs(env).length, 1); assert.equal(github().length, 1);
  // 6. Same member again within 10 minutes: waiting notice, no new job.
  assert.equal(await send(env, ev(IG("ZZZZZ12345"))), true);
  assert.equal(jobs(env).length, 1); assert.match(texts().pop(), /۱۰ دقیقه/);
  // 7. Another member, same link while active: duplicate notice and the limit is refunded.
  assert.equal(await send(env, ev(IG("ABCDE12345"), "u0B")), true);
  assert.equal(jobs(env).length, 1); assert.match(texts().pop(), /در حال آماده‌سازی/);
  assert.equal(env.DB.db.prepare("SELECT last_at FROM dl_members WHERE user_guid='u0B'").get().last_at, 0);
}
// 8. Cache hit: file resent as a reply, no job, no dispatch.
{
  const env = await fresh(); await on(env);
  await send(env, ev("/")); // create tables
  env.DB.db.prepare("INSERT INTO dl_cache(key,file_id,created_at) VALUES('ig:CACHE12345','fid1',1)").run();
  const e = ev(IG("CACHE12345"));
  assert.equal(await send(env, e), true);
  const sf = rubika("sendFile"); assert.equal(sf.length, 1);
  assert.equal(sf[0].body.file_id, "fid1"); assert.equal(sf[0].body.reply_to_message_id, e.mid);
  assert.equal(jobs(env).length, 0); assert.equal(github().length, 0);
}
// 9. Stale cache entry: removed and a normal job is created.
{
  const env = await fresh(); await on(env);
  await send(env, ev("/"));
  env.DB.db.prepare("INSERT INTO dl_cache(key,file_id,created_at) VALUES('ig:STALE12345','old',1)").run();
  sendFileOk = false;
  assert.equal(await send(env, ev(IG("STALE12345"))), true);
  assert.equal(env.DB.db.prepare("SELECT COUNT(*) c FROM dl_cache").get().c, 0);
  assert.equal(jobs(env).length, 1); assert.equal(github().length, 1);
}
// 10-11. Invalid / unsupported / multiple links: explained, no job, limit not consumed.
{
  const env = await fresh(); await on(env);
  const cases = [
    ["/ https://example.com/video/1", /❌ فقط لینک اینستاگرام، تیک‌تاک و یوتیوب پشتیبانی می‌شود\./],
    ["/ https://www.instagram.com/stories/user/123456/", /استوری/],
    ["/ " + "https://www.instagram.com/reel/AAAAA11111/ https://www.instagram.com/reel/BBBBB22222/", /فقط یک لینک/],
  ];
  let i = 0;
  for (const [text, re] of cases) { await send(env, ev(text, "u0E" + (i++))); assert.match(texts().pop(), re); }
  assert.equal(jobs(env).length, 0); assert.equal(github().length, 0);
  assert.equal(env.DB.db.prepare("SELECT COUNT(*) c FROM dl_members").get().c, 0);
}
// 12. Dispatch failure: job failed, limit refunded, status edited, owner told once.
{
  const env = await fresh(); await on(env); dispatchStatus = 404;
  assert.equal(await send(env, ev(IG("FAIL123456"))), true);
  assert.equal(jobs(env)[0].status, "failed"); assert.equal(jobs(env)[0].error, "github_dispatch_http_404");
  assert.equal(env.DB.db.prepare("SELECT last_at FROM dl_members WHERE user_guid='u0A'").get().last_at, 0);
  assert.equal(rubika("editMessageText").length, 1);
  assert.ok(rubika("sendMessage").some((c) => c.body.chat_id === "b0OWNERPV" && /media-download/.test(c.body.text)));
  assert.equal(github().length, 1, "4xx is not retried");
}
// 13. Bot off / paused blocks downloads.
{
  const env = await fresh(); await on(env);
  env.DB.db.prepare("INSERT INTO panel_state(key,value) VALUES('publishing_paused','true')").run();
  assert.equal(await send(env, ev(IG("PAUSE12345"))), true);
  assert.match(texts().pop(), /متوقف/); assert.equal(jobs(env).length, 0);
}
// 14-16. Owner exempt from the member limit; max 3 active; daily cap.
{
  const env = await fresh({ RUBIKA_DL_DAILY_CAP: "4" }); await on(env);
  await send(env, ev(IG("OWN1111111"), OWNER)); await send(env, ev(IG("OWN2222222"), OWNER)); await send(env, ev(IG("OWN3333333"), OWNER));
  assert.equal(jobs(env).length, 3);
  await send(env, ev(IG("OWN4444444"), OWNER));
  assert.equal(jobs(env).length, 3); assert.match(texts().pop(), /چند دانلود در جریان/);
  env.DB.db.prepare("UPDATE dl_jobs SET status='done', done_at=1").run();
  await send(env, ev(IG("OWN5555555"), OWNER));
  assert.equal(jobs(env).length, 4);
  env.DB.db.prepare("UPDATE dl_jobs SET status='done', done_at=1").run();
  await send(env, ev(IG("OWN6666666"), OWNER));
  assert.equal(jobs(env).length, 4); assert.match(texts().pop(), /سقف دانلود امروز/);
}
// 17. Stale active jobs expire and their status message is edited.
{
  const env = await fresh(); await on(env);
  await send(env, ev("/"));
  env.DB.db.prepare("INSERT INTO dl_jobs(key,platform,canonical,chat_id,reply_mid,sender,status,status_mid,created_at) VALUES('ig:OLD1234567','instagram','c',?, 'm0','u0Z','running','st0',?)").run(GROUP, Date.now() - 31 * 60000);
  await send(env, ev(IG("NEW1234567")));
  assert.equal(env.DB.db.prepare("SELECT status FROM dl_jobs WHERE key='ig:OLD1234567'").get().status, "expired");
  assert.ok(rubika("editMessageText").some((c) => c.body.message_id === "st0"));
  assert.equal(jobs(env).length, 2);
}
// 18. Status text.
{
  const env = await fresh(); await on(env);
  const out = await runDlOwnerCommand(env, { action: "status" });
  assert.match(out, /روشن/); assert.match(out, /۴۰/); assert.match(out, /یوتیوب هر ۳۰ دقیقه یک بار/);
}
// 19. Kill switch.
{
  const env = await fresh({ RUBIKA_DL_INTAKE: "off" }); await on(env);
  assert.equal(await send(env, ev(IG("KILL123456"))), false); assert.equal(calls.length, 0);
}
// 20. YouTube quality is part of the stored job/cache key.
{
  const env = await fresh(); await on(env);
  const yt = "/ https://www.youtube.com/watch?v=abcdefghijk 720";
  await send(env, ev(yt, "u0YTKEY"));
  assert.equal(jobs(env).length, 1);
  assert.equal(jobs(env)[0].platform, "youtube");
  assert.equal(jobs(env)[0].key, "yt:abcdefghijk:720");
  env.DB.db.prepare("INSERT INTO dl_cache(key,file_id,created_at) VALUES(?,?,?)").run("yt:abcdefghijk:720", "ytfid", 1);
  await send(env, ev(yt, "u0YTCACHE"));
  assert.equal(rubika("sendFile").at(-1).body.file_id, "ytfid");
  assert.equal(jobs(env).length, 1);
}
// 21. YouTube has its own 30-minute member counter; Instagram remains independently available.
{
  const env = await fresh(); await on(env);
  await send(env, ev("/ https://www.youtube.com/watch?v=abcdefghijk 480", "u0A"));
  assert.equal(env.DB.db.prepare("SELECT last_at FROM dl_members WHERE user_guid='yt|u0A'").get().last_at > 0, true);
  await send(env, ev("/ https://www.youtube.com/watch?v=lmnopqrstuv 360", "u0A"));
  assert.equal(jobs(env).length, 1);
  assert.match(texts().pop(), /۳۰ دقیقهٔ دیگر/);
  await send(env, ev(IG("ABCDE12345"), "u0A"));
  assert.equal(jobs(env).length, 2);
  assert.equal(jobs(env)[1].platform, "instagram");
  assert.ok(env.DB.db.prepare("SELECT 1 FROM dl_members WHERE user_guid='u0A'").get());
}
// 22. Owner is exempt from the YouTube counter.
{
  const env = await fresh(); await on(env);
  await send(env, ev("/ https://www.youtube.com/watch?v=abcdefghijk 360", OWNER));
  await send(env, ev("/ https://www.youtube.com/watch?v=lmnopqrstuv 720", OWNER));
  assert.equal(jobs(env).length, 2);
  assert.equal(env.DB.db.prepare("SELECT COUNT(*) c FROM dl_members WHERE user_guid='yt|" + OWNER + "'").get().c, 0);
}
// 23. Invalid YouTube quality is explained and never queued.
{
  const env = await fresh(); await on(env);
  await send(env, ev("/ https://www.youtube.com/watch?v=abcdefghijk 1080", "u0BADQ"));
  assert.match(texts().pop(), /کیفیت یوتیوب فقط می‌تواند ۳۶۰، ۴۸۰ یا ۷۲۰ باشد/);
  assert.equal(jobs(env).length, 0);
  assert.equal(env.DB.db.prepare("SELECT COUNT(*) c FROM dl_members").get().c, 0);
}
console.log("dl_intake: all checks passed");
