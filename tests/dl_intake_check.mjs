// Node check for src/dl_intake.js with an in-memory SQLite D1 shim and a mocked fetch. Run by tests/test_dl_intake.py.
import { DatabaseSync } from "node:sqlite";
import assert from "node:assert/strict";
import { handleDlGroup, parseDlOwnerCommand, runDlOwnerCommand, resetDlTablesFlagForTests, ensureDlTables, PENDING_EXPIRED_TEXT } from "../src/dl_intake.js";
import { parseDownloadRequest, parseQualityAnswer, parseYesNo } from "../src/dl_links.js";
import { expirePendingQuestions } from "../src/dl_cron.js";

Math.random = () => 0.99; // keep the 2% random cleanup in dl_intake.js out of the checks (it made this test flaky)
const GROUP = "g0HOrsP0541eac40b98b1ac48a542eac";
const unstyled = (b) => (b && typeof b.text === "string" ? { ...b, text: b.text.replaceAll("\n\u200c", "؛ ") } : b); // compare the words; the layout has its own check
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
  const body = opts && opts.body ? unstyled(JSON.parse(opts.body)) : {};
  calls.push({ url: u, body, headers: opts && opts.headers });
  if (isGithub(u)) return new Response(dispatchStatus === 204 ? null : "{}", { status: dispatchStatus });
  if (u.includes("/sendFile") && !sendFileOk) return new Response(JSON.stringify({ status: "ERROR" }), { status: 200 });
  counter += 1;
  calls[calls.length - 1].responseMessageId = "sm" + counter;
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
// 17. Queued jobs expire after 30 minutes; running jobs use claim age and survive up to 110 minutes.
{
  const env = await fresh(); await on(env); await ensureDlTables(env);
  const now = Date.now();
  const addAgeJob = (status, createdAgeMs, claimedAgeMs) => {
    const source = ev("/");
    const key = "expiry-" + status + "-" + source.mid;
    const statusMid = "status-" + source.mid;
    env.DB.db.prepare("INSERT INTO dl_jobs(key,platform,canonical,chat_id,reply_mid,sender,status,status_mid,created_at,claimed_at) VALUES(?,?,?,?,?,?,?,?,?,?)")
      .run(key, "instagram", "https://www.instagram.com/reel/ABCDE12345/", GROUP, source.mid, source.sender, status, statusMid,
        now - createdAgeMs, claimedAgeMs == null ? null : now - claimedAgeMs);
    return { key, statusMid };
  };
  const runningClaimed40m = addAgeJob("running", 3 * 60 * 60 * 1000, 40 * 60 * 1000);
  const runningClaimed111m = addAgeJob("running", 3 * 60 * 60 * 1000, 111 * 60 * 1000);
  const queuedCreated31m = addAgeJob("queued", 31 * 60 * 1000, null);

  await send(env, ev(IG("NEW1234567")));

  const jobStatus = (key) => env.DB.db.prepare("SELECT status FROM dl_jobs WHERE key=?").get(key).status;
  assert.equal(jobStatus(runningClaimed40m.key), "running");
  assert.equal(jobStatus(runningClaimed111m.key), "expired");
  assert.equal(jobStatus(queuedCreated31m.key), "expired");
  const editedIds = rubika("editMessageText").map((c) => c.body.message_id).sort();
  assert.deepEqual(editedIds, [runningClaimed111m.statusMid, queuedCreated31m.statusMid].sort());
  assert.equal(editedIds.includes(runningClaimed40m.statusMid), false);
  assert.equal(jobs(env).length, 4);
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
// 24. Quality answer parser and the default-quality marker.
{
  for (const [value, expected] of [["720", 720], ["۷۲۰", 720], ["720p", 720], ["480", 480]]) {
    assert.equal(parseQualityAnswer(value), expected);
  }
  for (const [value, expected] of [["بله", true], ["آره", true], ["yes", true], ["نه", false], ["خیر", false], ["no", false]]) {
    assert.equal(parseYesNo(value), expected);
  }
  for (const value of ["بله ممنون", ""]) assert.equal(parseYesNo(value), null);
  for (const value of ["1080", "hello", "720 please", ""]) assert.equal(parseQualityAnswer(value), null);
  const defaultYt = parseDownloadRequest("/ https://www.youtube.com/watch?v=abcdefghijk");
  assert.equal(defaultYt.quality, 480);
  assert.equal(defaultYt.qualityDefault, true);
  const chosenYt = parseDownloadRequest("/ https://www.youtube.com/watch?v=abcdefghijk 720");
  assert.equal(chosenYt.quality, 720);
  assert.equal(Object.hasOwn(chosenYt, "qualityDefault"), false);
  assert.equal(Object.hasOwn(parseDownloadRequest(IG("ABCDE12345")), "qualityDefault"), false);
  assert.equal(Object.hasOwn(parseDownloadRequest("/ https://www.tiktok.com/@some.user/video/7301234567890123456"), "qualityDefault"), false);
}

async function freshWithDlTables(extraEnv = {}) {
  const env = await fresh(extraEnv);
  resetDlTablesFlagForTests();
  await ensureDlTables(env);
  return env;
}

// 25. An unqualified YouTube link asks in the group and stores one pending request.
{
  const env = await freshWithDlTables(); await on(env);
  const linkEvent = ev("/ https://www.youtube.com/watch?v=abcdefghijk", "u0ASK");
  assert.equal(await send(env, linkEvent), true);
  const rows = env.DB.db.prepare("SELECT * FROM dl_pending").all();
  assert.equal(rows.length, 1);
  assert.equal(rows[0].chat_id, GROUP);
  assert.equal(rows[0].sender, "u0ASK");
  assert.equal(rows[0].key, "yt:abcdefghijk");
  assert.equal(rows[0].canonical, "https://www.youtube.com/watch?v=abcdefghijk");
  assert.equal(rows[0].req_mid, linkEvent.mid);
  assert.equal(rows[0].kind, "quality");
  assert.equal(rows[0].ask_mid, rubika("sendMessage")[0].responseMessageId);
  assert.equal(jobs(env).length, 0);
  assert.equal(texts().length, 1);
  assert.equal(texts()[0], "🎞 کیفیت ویدیو را بنویس (فقط عدد): ۳۶۰ یا ۴۸۰ یا ۷۲۰\nروی همین پیام ریپلای کن.\n⏱ تا ۳ دقیقه فرصت داری.");
  assert.equal(rubika("sendMessage")[0].body.reply_to_message_id, linkEvent.mid);
  assert.equal(github().length, 0);
}

// 26. The same sender's plain-number answer consumes the pending request, deletes both messages and queues the chosen quality.
{
  const env = await freshWithDlTables(); await on(env);
  const linkEvent = ev("/ https://www.youtube.com/watch?v=abcdefghijk", "u0ANSWER");
  await send(env, linkEvent);
  const askMid = env.DB.db.prepare("SELECT ask_mid FROM dl_pending WHERE sender='u0ANSWER'").get().ask_mid;
  assert.equal(await send(env, ev("720", "u0ANSWER")), false, "a number without a reply is not an answer");
  assert.equal(env.DB.db.prepare("SELECT COUNT(*) AS c FROM dl_pending").get().c, 1);
  assert.equal(jobs(env).length, 0);
  const answerEvent = ev("720", "u0ANSWER"); answerEvent.replyTo = askMid;
  assert.equal(await send(env, answerEvent), true);
  const videoJobs = jobs(env);
  assert.equal(videoJobs.length, 1);
  assert.equal(videoJobs[0].key, "yt:abcdefghijk:720");
  assert.equal(videoJobs[0].reply_mid, linkEvent.mid);
  assert.equal(videoJobs[0].sender, "u0ANSWER");
  assert.equal(videoJobs[0].status_mid, askMid);
  assert.equal(env.DB.db.prepare("SELECT COUNT(*) AS c FROM dl_pending").get().c, 0);
  const deleted = rubika("deleteMessage");
  assert.equal(deleted.length, 1);
  assert.ok(deleted.some(c => c.body.message_id === answerEvent.mid));
  assert.equal(deleted.some(c => c.body.message_id === askMid), false);
  assert.equal(rubika("editMessageText").length, 1);
  assert.equal(rubika("editMessageText")[0].body.message_id, askMid);
  assert.equal(rubika("sendMessage").length, 1, "no second status message is sent");
  assert.equal(github().length, 1);
}

// 27. Answers from another sender, answers after three minutes and numbers without a pending request are ignored.
{
  const env = await freshWithDlTables(); await on(env);
  await send(env, ev("/ https://www.youtube.com/watch?v=abcdefghijk", "u0PENDING"));
  const askMid = env.DB.db.prepare("SELECT ask_mid FROM dl_pending WHERE sender='u0PENDING'").get().ask_mid;
  const otherReply = ev("720", "u0OTHER"); otherReply.replyTo = askMid;
  assert.equal(await send(env, otherReply), false);
  assert.equal(jobs(env).length, 0);
  assert.equal(env.DB.db.prepare("SELECT COUNT(*) AS c FROM dl_pending").get().c, 1);
  const wrongReply = ev("480", "u0PENDING"); wrongReply.replyTo = "some-other-message";
  assert.equal(await send(env, wrongReply), false);
  assert.equal(env.DB.db.prepare("SELECT COUNT(*) AS c FROM dl_pending").get().c, 1);
  const noPending = await freshWithDlTables();
  assert.equal(await send(noPending, ev("نه", "u0NONE")), false);
  assert.equal(jobs(noPending).length, 0);
  assert.equal(noPending.DB.db.prepare("SELECT COUNT(*) AS c FROM dl_pending").get().c, 0);
  assert.equal(rubika("sendMessage").length, 0);
}
{
  const env = await freshWithDlTables(); await on(env);
  await send(env, ev("/ https://www.youtube.com/watch?v=abcdefghijk", "u0EXPIRED"));
  env.DB.db.prepare("UPDATE dl_pending SET created_at=? WHERE sender='u0EXPIRED'").run(Date.now() - 3 * 60 * 1000 - 1);
  const askMid = env.DB.db.prepare("SELECT ask_mid FROM dl_pending WHERE sender='u0EXPIRED'").get().ask_mid;
  const before = rubika("sendMessage").length;
  const expiredAnswer = ev("720", "u0EXPIRED"); expiredAnswer.replyTo = askMid;
  assert.equal(await send(env, expiredAnswer), false);
  assert.equal(jobs(env).length, 0);
  assert.equal(env.DB.db.prepare("SELECT COUNT(*) AS c FROM dl_pending").get().c, 0);
  assert.equal(rubika("sendMessage").length, before);
  const expiredEdits = rubika("editMessageText").filter(c => c.body.message_id === askMid);
  assert.equal(expiredEdits.length, 1);
  assert.equal(expiredEdits[0].body.text, PENDING_EXPIRED_TEXT);
  assert.equal(await send(env, ev("720", "u0EXPIRED")), false);
  assert.equal(rubika("editMessageText").filter(c => c.body.message_id === askMid).length, 1);
}

// 28. Explicit YouTube quality and Instagram/TikTok links never ask a quality question.
{
  const env = await freshWithDlTables(); await on(env);
  await send(env, ev("/ https://www.youtube.com/watch?v=abcdefghijk 720", "u0EXPLICIT"));
  assert.equal(jobs(env).length, 1);
  assert.equal(jobs(env)[0].key, "yt:abcdefghijk:720");
  assert.equal(env.DB.db.prepare("SELECT COUNT(*) AS c FROM dl_pending").get().c, 0);
  assert.equal(texts().some(t => t.startsWith("🎞")), false);

  const other = await freshWithDlTables(); await on(other);
  await send(other, ev(IG("ABCDE12345"), "u0IG"));
  await send(other, ev("/ https://www.tiktok.com/@some.user/video/7301234567890123456", "u0TT"));
  assert.equal(jobs(other).length, 2);
  assert.equal(other.DB.db.prepare("SELECT COUNT(*) AS c FROM dl_pending").get().c, 0);
  assert.equal(texts().some(t => t.startsWith("🎞")), false);
}

// 29. Disabled, paused and YouTube cooldown cases show the normal refusal, never the quality question.
{
  const disabled = await freshWithDlTables();
  await send(disabled, ev("/ https://www.youtube.com/watch?v=abcdefghijk", "u0OFF"));
  assert.equal(jobs(disabled).length, 0);
  assert.equal(disabled.DB.db.prepare("SELECT COUNT(*) AS c FROM dl_pending").get().c, 0);
  assert.match(texts().pop(), /دانلودر گروه فعلاً غیرفعال است/);
  assert.equal(texts().some(t => t.startsWith("🎞")), false);

  const paused = await freshWithDlTables(); await on(paused);
  paused.DB.db.prepare("INSERT INTO panel_state(key,value) VALUES('bot_off','true')").run();
  await send(paused, ev("/ https://www.youtube.com/watch?v=abcdefghijk", "u0PAUSED"));
  assert.equal(jobs(paused).length, 0);
  assert.equal(paused.DB.db.prepare("SELECT COUNT(*) AS c FROM dl_pending").get().c, 0);
  assert.match(texts().pop(), /ربات فعلاً متوقف است/);
  assert.equal(texts().some(t => t.startsWith("🎞")), false);

  const cooldown = await freshWithDlTables(); await on(cooldown);
  const lastAt = Date.now();
  cooldown.DB.db.prepare("INSERT INTO dl_members(user_guid,last_at) VALUES('yt|u0COOLDOWN',?)").run(lastAt);
  await send(cooldown, ev("/ https://www.youtube.com/watch?v=abcdefghijk", "u0COOLDOWN"));
  assert.equal(jobs(cooldown).length, 0);
  assert.equal(cooldown.DB.db.prepare("SELECT COUNT(*) AS c FROM dl_pending").get().c, 0);
  assert.match(texts().pop(), /۳۰ دقیقهٔ دیگر/);
  assert.equal(texts().some(t => t.startsWith("🎞")), false);
  assert.equal(cooldown.DB.db.prepare("SELECT last_at FROM dl_members WHERE user_guid='yt|u0COOLDOWN'").get().last_at, lastAt);
}

// A refusal after the answer edits the question message and does not send a second status.
{
  const env = await freshWithDlTables(); await on(env);
  await send(env, ev("/ https://www.youtube.com/watch?v=abcdefghijk", "u0LATECOOLDOWN"));
  const askMid = env.DB.db.prepare("SELECT ask_mid FROM dl_pending WHERE sender='u0LATECOOLDOWN'").get().ask_mid;
  env.DB.db.prepare("INSERT INTO dl_members(user_guid,last_at) VALUES('yt|u0LATECOOLDOWN',?)").run(Date.now());
  const answer = ev("720", "u0LATECOOLDOWN"); answer.replyTo = askMid;
  await send(env, answer);
  assert.equal(jobs(env).length, 0);
  assert.match(rubika("editMessageText").at(-1).body.text, /۳۰ دقیقهٔ دیگر/);
  assert.equal(rubika("editMessageText").at(-1).body.message_id, askMid);
  assert.equal(rubika("sendMessage").length, 1);
  assert.equal(rubika("deleteMessage").some(c => c.body.message_id === askMid), false);
}

// A downloader cache hit sends the cached file and deletes the reused question.
{
  const env = await freshWithDlTables(); await on(env);
  env.DB.db.prepare("INSERT INTO dl_cache(key,file_id,created_at) VALUES('yt:abcdefghijk:480','cached-video',?)").run(Date.now());
  await send(env, ev("/ https://www.youtube.com/watch?v=abcdefghijk", "u0CACHED"));
  const askMid = env.DB.db.prepare("SELECT ask_mid FROM dl_pending WHERE sender='u0CACHED'").get().ask_mid;
  const answer = ev("480", "u0CACHED"); answer.replyTo = askMid;
  await send(env, answer);
  assert.equal(jobs(env).length, 0);
  assert.equal(rubika("sendFile").at(-1).body.file_id, "cached-video");
  assert.ok(rubika("deleteMessage").some(c => c.body.message_id === askMid));
  assert.equal(rubika("sendMessage").length, 1);
}

// Scheduled expiry edits every stale question, retains a fresh row and uses the source constant.
{
  const env = await freshWithDlTables();
  const now = Date.now();
  const oldQuestionIds = [];
  for (let i = 0; i < 12; i += 1) {
    const source = ev("/", "u0OLD" + i);
    const askMid = "question-" + source.mid;
    oldQuestionIds.push(askMid);
    env.DB.db.prepare("INSERT INTO dl_pending(chat_id,sender,kind,key,platform,canonical,req_mid,ask_mid,created_at) VALUES(?,?,?,?,?,?,?,?,?)")
      .run(GROUP, source.sender, i % 2 ? "songvideo" : "quality", "old:" + i, i % 2 ? "instagram" : "youtube", "https://example.test/" + i, source.mid, askMid, now - 3 * 60 * 1000 - 1);
  }
  const freshSource = ev("/", "u0FRESH");
  const freshAskMid = "question-" + freshSource.mid;
  env.DB.db.prepare("INSERT INTO dl_pending(chat_id,sender,kind,key,platform,canonical,req_mid,ask_mid,created_at) VALUES(?,?,?,?,?,?,?,?,?)")
    .run(GROUP, freshSource.sender, "quality", "yt:fresh", "youtube", "https://example.test/fresh", freshSource.mid, freshAskMid, now - 3 * 60 * 1000 + 1000);
  assert.equal(await expirePendingQuestions(env, now), oldQuestionIds.length);
  assert.equal(env.DB.db.prepare("SELECT COUNT(*) AS c FROM dl_pending").get().c, 1);
  assert.equal(env.DB.db.prepare("SELECT ask_mid FROM dl_pending").get().ask_mid, freshAskMid);
  const edited = rubika("editMessageText");
  assert.deepEqual(edited.map(c => c.body.message_id).sort(), [...oldQuestionIds].sort());
  assert.equal(edited.every(c => c.body.text === PENDING_EXPIRED_TEXT), true);
  assert.equal(edited.some(c => c.body.message_id === freshAskMid), false);
}

// A Rubika API error does not throw and the expired row remains deleted.
{
  const env = await freshWithDlTables();
  const now = Date.now();
  const source = ev("/", "u0RUBIKAFAIL");
  const askMid = "question-" + source.mid;
  env.DB.db.prepare("INSERT INTO dl_pending(chat_id,sender,kind,key,platform,canonical,req_mid,ask_mid,created_at) VALUES(?,?,?,?,?,?,?,?,?)")
    .run(GROUP, source.sender, "quality", "yt:failed-edit", "youtube", "https://example.test/failed-edit", source.mid, askMid, now - 3 * 60 * 1000 - 1);
  const originalFetch = globalThis.fetch;
  let attemptedEdits = 0;
  let result = null;
  let thrown = null;
  globalThis.fetch = async (url, options) => {
    if (String(url).endsWith("/editMessageText")) {
      attemptedEdits += 1;
      return new Response(JSON.stringify({ status: "ERROR" }), { status: 200 });
    }
    return originalFetch(url, options);
  };
  try {
    result = await expirePendingQuestions(env, now);
  } catch (error) {
    thrown = error;
  } finally {
    globalThis.fetch = originalFetch;
  }
  assert.equal(thrown, null);
  assert.equal(result, 0);
  assert.equal(attemptedEdits, 1);
  assert.equal(env.DB.db.prepare("SELECT COUNT(*) AS c FROM dl_pending").get().c, 0);
}

// 30. A second unqualified YouTube link from the same member replaces the pending row.
{
  const env = await freshWithDlTables(); await on(env);
  const first = ev("/ https://www.youtube.com/watch?v=abcdefghijk", "u0REPLACE");
  const second = ev("/ https://www.youtube.com/watch?v=lmnopqrstuv", "u0REPLACE");
  await send(env, first);
  await send(env, second);
  const rows = env.DB.db.prepare("SELECT * FROM dl_pending").all();
  assert.equal(rows.length, 1);
  assert.equal(rows[0].key, "yt:lmnopqrstuv");
  assert.equal(rows[0].canonical, "https://www.youtube.com/watch?v=lmnopqrstuv");
  assert.equal(rows[0].req_mid, second.mid);
  assert.equal(jobs(env).length, 0);
  assert.equal(texts().filter(t => t.startsWith("🎞")).length, 2);
}

console.log("dl_intake: all checks passed");
