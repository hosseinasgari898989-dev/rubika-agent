import { DatabaseSync } from "node:sqlite";
import { handleSongGroup, ensureSongTables, parseSongOwnerCommand, runSongOwnerCommand, dispatchSongWorkflow, resetSongTablesForTests } from "../src/song_intake.js";
import { parseSongRequest } from "../src/song_links.js";
import { ensureDlTables, resetDlTablesFlagForTests, PENDING_EXPIRED_TEXT } from "../src/dl_intake.js";
import { parseYesNo } from "../src/dl_links.js";
import { handleSongApi } from "../src/song_api.js";

let n = 0, bad = 0;
const ok = (c, m) => { n++; if (!c) { bad++; console.log("FAIL:", m); } };

function makeDB(){ const db=new DatabaseSync(":memory:"); db.exec("CREATE TABLE panel_state (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT); CREATE TABLE panel_events (event_key TEXT PRIMARY KEY, created_at TEXT DEFAULT (datetime('now'))); CREATE TABLE panel_owner (id INTEGER PRIMARY KEY, chat_id TEXT);"); const prepare=(sql)=>{ let bound=[]; const st={ bind(...a){bound=a;return st;}, async first(){return db.prepare(sql).get(...bound) ?? null;}, async all(){return {results: db.prepare(sql).all(...bound).map(r=>({...r}))};}, async run(){const r=db.prepare(sql).run(...bound);return {meta:{changes:Number(r.changes)}};} }; return st; }; return {db, prepare, batch: async (stmts)=>{ for (const s of stmts) await s.run(); return []; }}; }

const GROUP = "g0HOrsP0541eac40b98b1ac48a542eac";
const unstyled = (b) => (b && typeof b.text === "string" ? { ...b, text: b.text.replaceAll("\n\u200c", "؛ ") } : b); // compare the words; the layout has its own check
const IG1 = "https://www.instagram.com/reel/AAA111/";
const IG2 = "https://www.instagram.com/reel/BBB222/";
const IG3 = "https://www.instagram.com/reel/CCC333/";
const IG4 = "https://www.instagram.com/reel/DDD444/";

let calls, pending, gh, h, env, midSeq;
const realFetch = globalThis.fetch;

function setup(extra = {}, { enabled = true } = {}) {
  resetSongTablesForTests();
  h = makeDB();
  h.db.prepare("INSERT INTO panel_state VALUES('owner_user_guid','u_owner',datetime('now'))").run();
  if (enabled) h.db.prepare("INSERT INTO panel_state VALUES('song_enabled','true',datetime('now'))").run();
  h.db.prepare("INSERT INTO panel_owner VALUES(1,'pv_owner')").run();
  env = { DB: { prepare: h.prepare, batch: h.batch }, RUBIKA_TOKEN: "TESTTOKEN", GITHUB_DISPATCH_TOKEN: "GHTOKEN", ...extra };
  calls = []; pending = []; midSeq = 1000; gh = { status: 204 };
  globalThis.fetch = async (url, init) => {
    const body = init && init.body ? unstyled(JSON.parse(init.body)) : null;
    if (String(url).startsWith("https://botapi.rubika.ir/v3/TESTTOKEN/")) {
      const method = String(url).split("/").pop();
      const fail = method === "sendFile" && body && body.file_id === "STALE";
      const responseMessageId = "s" + (++midSeq);
      const c = { kind: "rb", method, body, responseMessageId };
      calls.push(c);
      return new Response(JSON.stringify({ status: fail ? "INVALID" : "OK", data: { message_id: responseMessageId } }), { status: 200 });
    }
    if (new URL(String(url)).hostname === "api.github.com") {
      calls.push({ kind: "gh", url: String(url), init, body });
      return new Response(null, { status: gh.status });
    }
    throw new Error("unexpected fetch " + url);
  };
}
const ctx = () => ({ waitUntil: (p) => pending.push(p) });
const flush = async () => { while (pending.length) await Promise.all(pending.splice(0)); };
const rbc = (m) => calls.filter((c) => c.kind === "rb" && c.method === m);
const ghc = () => calls.filter((c) => c.kind === "gh");
let mid = 100;
const ev = (o = {}) => ({ kind: "text", chat: GROUP, mid: String(++mid), text: "//", sender: "u1", replyTo: null, hasFile: false, types: [], botAuthored: false, ...o });
async function send(e, file = null, cx = ctx()) { const r = await handleSongGroup(env, cx, e, file); await flush(); return r; }
const rows = (sql, ...a) => h.db.prepare(sql).all(...a);
const jobs = () => rows("SELECT * FROM song_jobs ORDER BY id");

// ---- gates: everything below must return false and touch nothing
setup();
await ensureSongTables(env);
for (const [label, e2, ev2] of [
  ["intake off", { ...env, RUBIKA_SONG_INTAKE: "off" }, ev({ text: "// " + IG1 })],
  ["no DB", { ...env, DB: null }, ev({ text: "// " + IG1 })],
  ["no token", { ...env, RUBIKA_TOKEN: "" }, ev({ text: "// " + IG1 })],
  ["wrong group", env, ev({ text: "// " + IG1, chat: "g0OTHER" })],
  ["no sender", env, ev({ text: "// " + IG1, sender: "" })],
  ["no mid", env, ev({ text: "// " + IG1, mid: "" })],
  ["not text kind", env, { ...ev({ text: "// " + IG1 }), kind: "member_join" }],
  ["bot authored", env, ev({ text: "// " + IG1, botAuthored: true })],
]) {
  const r = await handleSongGroup(e2, ctx(), ev2, null); await flush();
  ok(r === false, label + " -> false");
}
ok(calls.length === 0 && jobs().length === 0, "gated events caused no calls and no jobs");
// custom group id
setup({ RUBIKA_ART_GROUP_ID: "gCUSTOM" });
ok((await send(ev({ text: "// " + IG1 }))) === false, "default group ignored when custom group set");
ok((await send(ev({ text: "// " + IG1, chat: "gCUSTOM" }))) === true, "custom group accepted");

// ---- non-song events return false
setup();
for (const t of ["hello", "/ " + IG1, "///", "", "/آهنگ روشن"]) ok((await send(ev({ text: t }))) === false, "non-song/non-owner text false: " + JSON.stringify(t));
ok(calls.length === 0, "non-song events produce no calls");

// ---- parse helpers
ok(parseYesNo("بله") === true && parseYesNo("آره") === true && parseYesNo("yes") === true, "yes parser true forms");
ok(parseYesNo("نه") === false && parseYesNo("خیر") === false && parseYesNo("no") === false, "yes parser false forms");
ok(parseYesNo("بله ممنون") === null && parseYesNo("") === null, "yes parser rejects non-exact answers");
ok(JSON.stringify(parseSongOwnerCommand("/آهنگ روشن")) === '{"action":"on"}', "cmd on fa");
ok(parseSongOwnerCommand("/آهنگ خاموش").action === "off", "cmd off fa");
ok(parseSongOwnerCommand("/آهنگ وضعیت").action === "status", "cmd status fa");
ok(parseSongOwnerCommand("/song ON").action === "on" && parseSongOwnerCommand("/song off").action === "off" && parseSongOwnerCommand("/song status").action === "status", "cmd latin");
ok(parseSongOwnerCommand("/آهنگ") === null && parseSongOwnerCommand("آهنگ روشن") === null && parseSongOwnerCommand("//") === null && parseSongOwnerCommand(null) === null, "cmd rejects others");

// ---- disabled gate + throttled notice
setup({}, { enabled: false });
ok((await send(ev({ text: "// " + IG1 }))) === true, "disabled: still consumed");
ok(rbc("sendMessage").length === 1 && rbc("sendMessage")[0].body.text.includes("غیرفعال"), "disabled notice sent once");
ok((await send(ev({ text: "// " + IG2, sender: "u2" }))) === true && rbc("sendMessage").length === 1, "disabled notice throttled");
ok(jobs().length === 0 && ghc().length === 0, "disabled: no job, no dispatch");

// ---- owner commands
ok((await send(ev({ text: "/آهنگ روشن", sender: "u1" }))) === false, "non-owner command not consumed");
ok(rows("SELECT * FROM panel_state WHERE key='song_enabled'").length === 0, "non-owner could not enable");
ok((await send(ev({ text: "/آهنگ روشن", sender: "u_owner" }))) === true, "owner command consumed");
ok(rows("SELECT value FROM panel_state WHERE key='song_enabled'")[0].value === "true", "owner enabled");
let t = rbc("sendMessage").pop().body.text;
ok(t.includes("روشن") && t.includes("۴۰") && t.includes("/آهنگ"), "status text: enabled, cap, commands");
await send(ev({ text: "/song off", sender: "u_owner" }));
ok(rows("SELECT value FROM panel_state WHERE key='song_enabled'")[0].value === "false", "owner disabled");
ok(rbc("sendMessage").pop().body.text.includes("خاموش"), "status says off");
const dupEv = ev({ text: "/آهنگ وضعیت", sender: "u_owner" });
await send(dupEv); const before = rbc("sendMessage").length; await send(dupEv);
ok(rbc("sendMessage").length === before, "owner command deduped");
await send(ev({ text: "/song on", sender: "u_owner" }));
t = await runSongOwnerCommand(env, { action: "status" });
ok(t.includes("روشن") && t.includes("۰ از ۴۰"), "runSongOwnerCommand status direct");

// ---- bot_off / publishing_paused
setup();
h.db.prepare("INSERT INTO panel_state VALUES('bot_off','true',datetime('now'))").run();
await send(ev({ text: "// " + IG1 }));
ok(rbc("sendMessage").length === 1 && rbc("sendMessage")[0].body.text.includes("⛔") && jobs().length === 0, "bot_off refuses");
setup();
h.db.prepare("INSERT INTO panel_state VALUES('publishing_paused','true',datetime('now'))").run();
await send(ev({ text: "// " + IG1 }));
ok(rbc("sendMessage")[0].body.text.includes("⛔") && jobs().length === 0 && ghc().length === 0, "publishing_paused refuses");

// ---- request errors
setup();
await send(ev({ text: "// " + IG1 + " " + IG2 }));
ok(rbc("sendMessage").length === 1 && jobs().length === 0, "two links -> one reply, no job");
await send(ev({ text: "// https://www.instagram.com/stories/x/123456/", sender: "u3" }));
ok(rbc("sendMessage").length === 2 && rbc("sendMessage")[1].body.text.includes("استوری"), "stories text");
await send(ev({ text: "// https://example.com/a", sender: "u4" }));
ok(rbc("sendMessage")[2].body.text.includes("اینستاگرام و تیک‌تاک"), "unsupported platform text");
ok(rows("SELECT * FROM song_members").length === 0, "request errors never charge the member");

// ---- files remembered (and ignored when too big), event stays visible to others
setup();
let r = await send(ev({ mid: "500", text: "", hasFile: true }), { id: "F1", name: "a.mp3", size: 1000 });
ok(r === false, "file message not consumed");
ok(rows("SELECT * FROM song_msgs WHERE chat_id=? AND message_id='500'", GROUP).length === 1, "file remembered");
await send(ev({ mid: "501", text: "", hasFile: true }), { id: "F2", name: "big.mp4", size: 60 * 1024 * 1024 });
ok(rows("SELECT * FROM song_msgs WHERE message_id='501'").length === 0, "oversized file not remembered");
await send(ev({ mid: "502", text: "", hasFile: true }), { id: "F3", name: "n.ogg", size: null });
ok(rows("SELECT * FROM song_msgs WHERE message_id='502'").length === 1, "unknown size remembered");
ok(calls.length === 0, "remembering a file sends nothing");

// ---- reply case found
const E = ev({ mid: "600", text: "//", replyTo: "500", sender: "u1" });
ok((await send(E)) === true, "reply // consumed");
let J = jobs();
ok(J.length === 1 && J[0].kind === "file" && J[0].key === "f:F1" && J[0].file_id === "F1" && J[0].file_name === "a.mp3" && J[0].file_size === 1000, "job from replied file");
ok(J[0].reply_mid === "600" && J[0].chat_id === GROUP && J[0].sender === "u1" && J[0].status === "queued", "job addressing");
const sm = rbc("sendMessage");
ok(sm.length === 1 && sm[0].body.text === "🎵 جستجوی آهنگ…" && sm[0].body.reply_to_message_id === "600" && sm[0].body.chat_id === GROUP, "status message replies to the member");
ok(J[0].status_mid === "s1001", "status_mid stored");
ok(ghc().length === 1 && ghc()[0].url.endsWith("/actions/workflows/song-download.yml/dispatches") && ghc()[0].body.ref === "main", "workflow dispatched once");
ok(ghc()[0].init.headers.Authorization === "Bearer GHTOKEN" && ghc()[0].init.headers["User-Agent"] === "rubika-agent-worker", "dispatch headers");

// ---- reply not found -> hint, not charged
setup();
await send(ev({ text: "//", replyTo: "99999", sender: "u1" }));
ok(rbc("sendMessage").length === 1 && rbc("sendMessage")[0].body.text.includes("پیام اصلی پیدا نشد") && jobs().length === 0, "reply target missing");
ok(rows("SELECT * FROM song_members").length === 0, "not-found does not charge");
await send(ev({ text: "//", sender: "u9" }));
ok(rbc("sendMessage")[1].body.text.includes("برای پیدا کردن آهنگ"), "usage hint");

// ---- own file with caption "//"
setup();
await send(ev({ mid: "700", text: "//", hasFile: true, sender: "u1" }), { id: "F7", name: "v.mp4", size: 2000 });
J = jobs();
ok(J.length === 1 && J[0].key === "f:F7" && J[0].reply_mid === "700", "own-file job");
ok(rows("SELECT * FROM song_msgs WHERE message_id='700'").length === 1, "own file also remembered");
await send(ev({ text: "//", hasFile: true, sender: "u5" }), { id: "F8", name: "huge.mp4", size: 70 * 1024 * 1024 });
ok(jobs().length === 1 && rbc("sendMessage").pop().body.text.includes("بزرگ"), "own oversized file refused");

// ---- link case
setup();
await send(ev({ text: "// " + IG1, sender: "u1" }));
const parsed = parseSongRequest("// " + IG1);
J = jobs();
ok(J.length === 1 && J[0].kind === "link" && J[0].url === parsed.canonical && J[0].key === parsed.key && J[0].file_id === null, "link job");

// ---- dedupe
setup();
const same = ev({ text: "// " + IG1 });
ok((await send(same)) === true && (await send(same)) === true, "dedupe still consumes");
ok(jobs().length === 1 && ghc().length === 1 && rbc("sendMessage").length === 1, "dedupe: one job, one dispatch, one status");

// ---- per-member limit
setup();
await send(ev({ text: "// " + IG1, sender: "u1" }));
await send(ev({ text: "// " + IG2, sender: "u1" }));
ok(jobs().length === 1, "second request within 10 minutes refused");
ok(rbc("sendMessage").pop().body.text.includes("۱۰ دقیقه"), "wait notice text");
await send(ev({ text: "// " + IG2, sender: "u1" }));
ok(rbc("sendMessage").filter((c) => c.body.text.includes("۱۰ دقیقه")).length === 1, "wait notice throttled");
h.db.prepare("UPDATE song_members SET last_at = last_at - 700000 WHERE user_guid='u1'").run();
await send(ev({ text: "// " + IG2, sender: "u1" }));
ok(jobs().length === 2, "allowed again after 10 minutes");
// owner exempt
setup();
await send(ev({ text: "// " + IG1, sender: "u_owner" }));
await send(ev({ text: "// " + IG2, sender: "u_owner" }));
ok(jobs().length === 2 && rows("SELECT * FROM song_members").length === 0, "owner exempt from member limit");

// ---- refund on later refusal (duplicate active job)
setup();
await send(ev({ text: "// " + IG1, sender: "u1" }));
await send(ev({ text: "// " + IG1, sender: "u2" }));
ok(jobs().length === 1 && rbc("sendMessage").pop().body.text.includes("همین درخواست"), "duplicate active job refused");
ok(rows("SELECT last_at FROM song_members WHERE user_guid='u2'")[0].last_at === 0, "duplicate refusal refunds the member");
await send(ev({ text: "// " + IG2, sender: "u2" }));
ok(jobs().length === 2, "refunded member can request again");

// ---- max 3 active
setup();
await send(ev({ text: "// " + IG1, sender: "a1" }));
await send(ev({ text: "// " + IG2, sender: "a2" }));
await send(ev({ text: "// " + IG3, sender: "a3" }));
await send(ev({ text: "// " + IG4, sender: "a4" }));
ok(jobs().length === 3 && rbc("sendMessage").pop().body.text.includes("چند درخواست"), "4th active job refused");
ok(rows("SELECT last_at FROM song_members WHERE user_guid='a4'")[0].last_at === 0, "busy refusal refunds");
h.db.prepare("UPDATE song_jobs SET status='done' WHERE id=1").run();
await send(ev({ text: "// " + IG4, sender: "a4" }));
ok(jobs().length === 4, "slot freed -> accepted");

// ---- daily cap (env, with bounds)
setup({ RUBIKA_SONG_DAILY_CAP: "2" });
await ensureSongTables(env);
const now = Date.now();
for (const k of ["old1", "old2"]) h.db.prepare("INSERT INTO song_jobs(key,kind,chat_id,reply_mid,sender,status,created_at) VALUES(?,?,?,?,?,?,?)").run(k, "link", GROUP, "1", "x", "done", now);
await send(ev({ text: "// " + IG1, sender: "u1" }));
ok(jobs().length === 2 && rbc("sendMessage").pop().body.text.includes("سقف"), "daily cap refuses");
ok(rows("SELECT last_at FROM song_members WHERE user_guid='u1'")[0].last_at === 0, "cap refusal refunds");
setup({ RUBIKA_SONG_DAILY_CAP: "abc" });
t = await runSongOwnerCommand(env, { action: "status" });
ok(t.includes("از ۴۰"), "invalid cap -> default 40");
setup({ RUBIKA_SONG_DAILY_CAP: "500" });
ok((await runSongOwnerCommand(env, { action: "status" })).includes("از ۴۰"), "out-of-range cap -> default 40");
setup({ RUBIKA_SONG_DAILY_CAP: "200" });
ok((await runSongOwnerCommand(env, { action: "status" })).includes("از ۲۰۰"), "cap 200 accepted");

// ---- cache hit
setup();
const key1 = parseSongRequest("// " + IG1).key;
await ensureSongTables(env);
h.db.prepare("INSERT INTO song_cache VALUES(?,?,?,?)").run(key1, "CACHED_FILE", "CAPTION TEXT", Date.now());
await send(ev({ mid: "800", text: "// " + IG1, sender: "u1" }));
let sf = rbc("sendFile");
ok(sf.length === 1 && sf[0].body.file_id === "CACHED_FILE" && sf[0].body.text === "CAPTION TEXT" && sf[0].body.reply_to_message_id === "800" && sf[0].body.chat_id === GROUP, "cache hit sends file with caption as reply");
ok(jobs().length === 0 && ghc().length === 0 && rbc("sendMessage").length === 0, "cache hit: no job, no dispatch, no status");
// stale cached file_id
h.db.prepare("UPDATE song_cache SET file_id='STALE'").run();
h.db.prepare("UPDATE song_members SET last_at=0").run();
calls.length = 0;
await send(ev({ text: "// " + IG1, sender: "u1" }));
ok(rows("SELECT * FROM song_cache").length === 0, "stale cache row deleted");
ok(jobs().length === 1 && ghc().length === 1, "stale cache falls through to a new job");

// ---- dispatch failure path
setup();
gh.status = 500;
await send(ev({ mid: "900", text: "// " + IG1, sender: "u1" }));
J = jobs();
ok(ghc().length === 2, "dispatch retried once on 5xx");
ok(J.length === 1 && J[0].status === "failed" && J[0].error === "dispatch_failed", "job marked failed");
ok(rbc("editMessageText").length === 1 && rbc("editMessageText")[0].body.text.includes("❌") && rbc("editMessageText")[0].body.message_id === "s1001", "status edited to failure");
ok(rows("SELECT last_at FROM song_members WHERE user_guid='u1'")[0].last_at === 0, "dispatch failure refunds");
let own = rbc("sendMessage").filter((c) => c.body.chat_id === "pv_owner");
ok(own.length === 1 && own[0].body.text.includes("http_500") && !JSON.stringify(calls.filter((c) => c.kind === "rb")).includes("GHTOKEN"), "owner notified once, no secrets");
await send(ev({ text: "// " + IG2, sender: "u2" }));
ok(rbc("sendMessage").filter((c) => c.body.chat_id === "pv_owner").length === 1, "owner notified at most once per hour");
// 4xx is not retried; missing token
setup(); gh.status = 403;
await send(ev({ text: "// " + IG1, sender: "u1" }));
ok(ghc().length === 1 && jobs()[0].status === "failed", "403 not retried");
setup({ GITHUB_DISPATCH_TOKEN: "" });
ok((await dispatchSongWorkflow(env)).ok === false && ghc().length === 0, "no dispatch token -> fail closed");
setup(); gh.status = 204;
ok((await dispatchSongWorkflow(env)).ok === true, "dispatch ok on 204");
globalThis.fetch = async () => { throw new Error("net"); };
ok((await dispatchSongWorkflow(env)).error === "network", "network error reported");

// ---- stale jobs do not block new ones
setup();
await ensureSongTables(env);
const old = Date.now() - 45 * 60000;
for (const [k, s] of [["s1", "queued"], ["s2", "sending"], ["s3", "running"]]) h.db.prepare("INSERT INTO song_jobs(key,kind,chat_id,reply_mid,sender,status,created_at,claimed_at,progress_at) VALUES(?,?,?,?,?,?,?,?,?)").run(k, "link", GROUP, "1", "z", s, old, old, old);
await send(ev({ text: "// " + IG1, sender: "u1" }));
ok(jobs().length === 4 && jobs().filter((j) => j.status === "queued").length === 1, "stale jobs settled, new job accepted");


 // ---- song link with companion video
const dlJobs = () => rows("SELECT * FROM dl_jobs ORDER BY id");
const prepareDownloaderTablesForSongTest = async () => {
  resetDlTablesFlagForTests();
  await ensureDlTables(env);
};
const enableDownloaderForSongTest = async () => {
  await prepareDownloaderTablesForSongTest();
  h.db.prepare("INSERT OR REPLACE INTO panel_state(key,value,updated_at) VALUES('dl_enabled','true',datetime('now'))").run();
};
const noVideoMessage = () => !rbc("sendMessage").some((c) => {
  const text = String(c.body.text || "");
  return text.includes("ویدیو") && !text.startsWith("🎬 ویدیوی این لینک هم فرستاده شود؟");
});

// Instagram link asks first. A yes reply reuses that question as the song status and creates a silent companion video job.
setup();
await enableDownloaderForSongTest();
const linkedInstagram = ev({ mid: "song-video-ig", text: "// " + IG1, sender: "u1" });
await send(linkedInstagram);
const linkedQuestion = rbc("sendMessage")[0];
const linkedAskMid = linkedQuestion.responseMessageId;
ok(jobs().length === 0 && dlJobs().length === 0 && ghc().length === 0, "Instagram link asks first and queues nothing before answer");
ok(linkedQuestion.body.text.startsWith("🎬") && linkedQuestion.body.reply_to_message_id === linkedInstagram.mid, "video question replies to source link");
const linkedAnswer = ev({ text: "بله", sender: "u1", replyTo: linkedAskMid });
ok(await send(linkedAnswer), "yes reply consumes song video question");
let DJ = dlJobs();
J = jobs();
ok(J.length === 1 && DJ.length === 1, "yes creates one song job and one downloader job");
ok(J[0].url === DJ[0].canonical && J[0].reply_mid === linkedInstagram.mid && J[0].sender === DJ[0].sender, "song and downloader jobs retain source link identity");
ok(J[0].status_mid === linkedAskMid && DJ[0].status_mid === null, "question becomes song status; video job has no separate status");
ok(rows("SELECT * FROM dl_members WHERE user_guid='u1'").length === 0, "Instagram companion video does not touch dl_members counter");
ok(rbc("sendMessage").length === 1 && rbc("editMessageText").some(c => c.body.message_id === linkedAskMid), "song progress edits existing question, no extra sendMessage");
ok(rbc("deleteMessage").some(c => c.body.message_id === linkedAnswer.mid), "member answer is deleted");
ok(ghc().length === 2 && ghc().some((c) => c.url.endsWith("/song-download.yml/dispatches")) && ghc().some((c) => c.url.endsWith("/media-download.yml/dispatches")), "song and downloader workflows both dispatched");

// A no reply choice queues only the song and still deletes the answer.
setup();
await enableDownloaderForSongTest();
const noVideoLink = ev({ text: "// " + IG2, sender: "u_no_video" });
await send(noVideoLink);
const noVideoAskMid = rbc("sendMessage")[0].responseMessageId;
const noVideoAnswer = ev({ text: "نه", sender: "u_no_video", replyTo: noVideoAskMid });
ok(await send(noVideoAnswer), "no reply consumes question");
ok(jobs().length === 1 && dlJobs().length === 0 && ghc().length === 1, "no creates song job only");
ok(jobs()[0].status_mid === noVideoAskMid && rbc("sendMessage").length === 1, "no choice reuses question as status without second message");
ok(rbc("deleteMessage").some(c => c.body.message_id === noVideoAnswer.mid), "no answer message is deleted");

// Interference: another sender, a different reply target, and an expired answer are ignored.
setup();
await enableDownloaderForSongTest();
const interferenceLink = ev({ text: "// " + IG3, sender: "u_asker" });
await send(interferenceLink);
const interferenceAskMid = rbc("sendMessage")[0].responseMessageId;
const strangerAnswer = ev({ text: "بله", sender: "u_stranger", replyTo: interferenceAskMid });
ok(await send(strangerAnswer) === false, "another sender replying to question is ignored");
const wrongTargetAnswer = ev({ text: "نه", sender: "u_asker", replyTo: "different-message" });
ok(await send(wrongTargetAnswer) === false, "asker replying to another message is ignored");
ok(h.db.prepare("SELECT COUNT(*) AS c FROM dl_pending").get().c === 1 && jobs().length === 0, "interference leaves pending row untouched");
h.db.prepare("UPDATE dl_pending SET created_at=? WHERE sender='u_asker'").run(Date.now() - 3 * 60 * 1000 - 1);
const lateAnswer = ev({ text: "بله", sender: "u_asker", replyTo: interferenceAskMid });
ok(await send(lateAnswer) === false && jobs().length === 0 && dlJobs().length === 0, "late answer is consumed as expired and queues nothing");
ok(rows("SELECT COUNT(*) AS c FROM dl_pending")[0].c === 0, "late song question row is deleted");
const expiredQuestionEdits = rbc("editMessageText").filter(c => c.body.message_id === interferenceAskMid);
ok(expiredQuestionEdits.length === 1 && expiredQuestionEdits[0].body.text === PENDING_EXPIRED_TEXT, "late song answer edits the question to the shared expired text exactly once");
ok(await send(ev({ text: "بله", sender: "u_asker", replyTo: interferenceAskMid })) === false, "second late answer is ignored");
ok(rbc("editMessageText").filter(c => c.body.message_id === interferenceAskMid).length === 1, "late question is not edited twice");
setup();
await prepareDownloaderTablesForSongTest();
ok(await send(ev({ text: "نه", sender: "u_no_pending" })) === false, "plain no without pending question is ignored");
ok(dlJobs().length === 0 && rows("SELECT COUNT(*) AS c FROM dl_pending")[0].c === 0, "plain no without pending question creates no downloader rows");

// Downloader disabled: song still works; downloader contributes no job and no extra message.
setup();
await enableDownloaderForSongTest();
h.db.prepare("UPDATE panel_state SET value='false' WHERE key='dl_enabled'").run();
await send(ev({ text: "// " + IG1, sender: "u1" }));
ok(jobs().length === 1 && dlJobs().length === 0 && ghc().length === 1, "dl_enabled=false keeps song but creates no video job");
ok(!rbc("sendMessage").some(c => String(c.body.text || "").startsWith("🎬")), "disabled downloader asks no video question");
ok(rbc("sendMessage").length === 1 && rbc("sendMessage")[0].body.text === "🎵 جستجوی آهنگ…" && noVideoMessage(), "disabled downloader sends no extra message");

// Global bot pause: song intake itself refuses, and no downloader message/job is added.
setup();
await enableDownloaderForSongTest();
h.db.prepare("INSERT INTO panel_state(key,value,updated_at) VALUES('bot_off','true',datetime('now'))").run();
await send(ev({ text: "// " + IG1, sender: "u1" }));
ok(jobs().length === 0 && dlJobs().length === 0 && ghc().length === 0, "bot pause creates no song or video job");
ok(rbc("sendMessage").length === 1 && rbc("sendMessage")[0].body.text.includes("ربات فعلاً متوقف") && noVideoMessage(), "bot pause produces no extra downloader message");

// A refused song request must never enqueue a companion video: cooldown, cap, busy, and disabled.
setup();
await ensureSongTables(env);
await enableDownloaderForSongTest();
h.db.prepare("INSERT INTO song_members(user_guid,last_at) VALUES('u1',?)").run(Date.now());
await send(ev({ text: "// " + IG1, sender: "u1" }));
ok(jobs().length === 0 && dlJobs().length === 0 && ghc().length === 0, "song cooldown refusal creates no video job");
ok(!rbc("sendMessage").some(c => String(c.body.text || "").startsWith("🎬")), "song cooldown asks no video question");

setup({ RUBIKA_SONG_DAILY_CAP: "1" });
await ensureSongTables(env);
await enableDownloaderForSongTest();
h.db.prepare("INSERT INTO song_jobs(key,kind,url,chat_id,reply_mid,sender,status,created_at) VALUES('cap-existing','link',?,?,?,'other','done',?)").run(IG1, GROUP, "old", Date.now());
await send(ev({ text: "// " + IG2, sender: "u1" }));
ok(jobs().length === 1 && dlJobs().length === 0 && ghc().length === 0, "song daily cap refusal creates no video job");

setup();
await ensureSongTables(env);
await enableDownloaderForSongTest();
for (let i = 0; i < 3; i++) h.db.prepare("INSERT INTO song_jobs(key,kind,chat_id,reply_mid,sender,status,created_at) VALUES(?,?,?,?,?,'queued',?)").run("busy-" + i, "link", GROUP, "old-" + i, "other-" + i, Date.now());
await send(ev({ text: "// " + IG4, sender: "u1" }));
ok(jobs().length === 3 && dlJobs().length === 0 && ghc().length === 0, "song busy refusal creates no video job");

setup({}, { enabled: false });
await enableDownloaderForSongTest();
await send(ev({ text: "// " + IG1, sender: "u1" }));
ok(jobs().length === 0 && dlJobs().length === 0 && ghc().length === 0, "disabled song intake creates no video job");
ok(!rbc("sendMessage").some(c => String(c.body.text || "").startsWith("🎬")), "disabled song intake asks no video question");

// Reply-to voice and video file requests are file mode, never link mode.
for (const [kind, messageId, fileId, fileName] of [
  ["voice", "voice-source", "VOICE_FILE", "voice.ogg"],
  ["video", "video-source", "VIDEO_FILE", "clip.mp4"],
]) {
  setup();
  await enableDownloaderForSongTest();
  await send(ev({ mid: messageId, text: "", hasFile: true, sender: "u1" }), { id: fileId, name: fileName, size: 1024 });
  await send(ev({ text: "//", replyTo: messageId, sender: "u1" }));
  ok(jobs().length === 1 && jobs()[0].kind === "file" && jobs()[0].file_id === fileId, kind + " reply creates the song file job");
  ok(dlJobs().length === 0 && ghc().length === 1 && noVideoMessage(), kind + " reply creates no video job or downloader message");
}

// YouTube companion download uses only its own yt|<sender> 30-minute counter.
const YT_LINK = "https://www.youtube.com/shorts/abcdefghijk";
setup();
await enableDownloaderForSongTest();
const allowedYoutube = ev({ text: "// " + YT_LINK, sender: "yt-allowed" });
await send(allowedYoutube);
const ytAskMid = rbc("sendMessage")[0].responseMessageId;
ok(jobs().length === 0 && dlJobs().length === 0, "YouTube song request waits for video answer");
await send(ev({ text: "بله", sender: "yt-allowed", replyTo: ytAskMid }));
ok(jobs().length === 0 && dlJobs().length === 0 && ghc().length === 0, "YouTube yes asks the quality first and queues nothing yet");
await send(ev({ text: "480", sender: "yt-allowed", replyTo: ytAskMid }));
DJ = dlJobs();
J = jobs();
ok(J.length === 1 && DJ.length === 1 && J[0].url === DJ[0].canonical && DJ[0].key === "yt:abcdefghijk:480", "YouTube song link creates the matching quality-480 video job");
ok(rows("SELECT last_at FROM dl_members WHERE user_guid='yt|yt-allowed'").length === 1, "allowed YouTube companion charges its separate counter");

setup();
await enableDownloaderForSongTest();
const ytLastAt = Date.now();
h.db.prepare("INSERT INTO dl_members(user_guid,last_at) VALUES('yt|yt-cooldown',?)").run(ytLastAt);
await send(ev({ text: "// " + YT_LINK, sender: "yt-cooldown" }));
ok(jobs().length === 1 && dlJobs().length === 0 && ghc().length === 1, "YouTube cooldown does not block the song or enqueue video");
ok(!rbc("sendMessage").some(c => String(c.body.text || "").startsWith("🎬")), "YouTube cooldown asks no video question");
ok(rbc("sendMessage").length === 1 && rbc("sendMessage")[0].body.text === "🎵 جستجوی آهنگ…" && noVideoMessage(), "YouTube cooldown sends no extra downloader message");
ok(rows("SELECT last_at FROM dl_members WHERE user_guid='yt|yt-cooldown'")[0].last_at === ytLastAt, "YouTube cooldown leaves its counter untouched");

// A song cache hit also returns the cached video without creating a job or dispatch.
setup();
await ensureSongTables(env);
await enableDownloaderForSongTest();
const cachedSongKey = parseSongRequest("// " + IG1).key;
h.db.prepare("INSERT INTO song_cache VALUES(?,?,?,?)").run(cachedSongKey, "CACHED_SONG", "SONG CAPTION", Date.now());
h.db.prepare("INSERT INTO dl_cache(key,file_id,created_at) VALUES(?,?,?)").run("ig:AAA111", "CACHED_VIDEO", Date.now());
const cachedEvent = ev({ mid: "song-video-cache", text: "// " + IG1, sender: "u1" });
await send(cachedEvent);
const cachedAskMid = rbc("sendMessage")[0].responseMessageId;
await send(ev({ text: "بله", sender: "u1", replyTo: cachedAskMid }));
const cachedSends = rbc("sendFile");
ok(cachedSends.length === 2 && cachedSends[0].body.file_id === "CACHED_SONG" && cachedSends[1].body.file_id === "CACHED_VIDEO", "song and cached video are both resent on song cache hit");
ok(jobs().length === 0 && dlJobs().length === 0 && ghc().length === 0, "combined cache hits create no jobs or workflow dispatches");
ok(rbc("deleteMessage").some(c => c.body.message_id === cachedAskMid), "song cache hit deletes reused question status");

// A thrown downloader-side database error is isolated from the successful song request.
setup();
await enableDownloaderForSongTest();
const originalPrepare = env.DB.prepare;
env.DB = {
  ...env.DB,
  prepare(sql) {
    if (sql === "SELECT file_id FROM dl_cache WHERE key = ?") throw new Error("simulated downloader failure");
    return originalPrepare(sql);
  },
};
const isolatedLink = ev({ text: "// " + IG1, sender: "u1" });
await send(isolatedLink);
const isolatedAskMid = rbc("sendMessage")[0].responseMessageId;
await send(ev({ text: "بله", sender: "u1", replyTo: isolatedAskMid }));
ok(jobs().length === 1 && jobs()[0].status === "queued" && ghc().length === 1, "downloader throw does not break the song job or dispatch");
ok(dlJobs().length === 0 && rbc("sendMessage").length === 1 && noVideoMessage(), "downloader throw creates no video job or extra message");

// YouTube companion video: after "yes" the member picks the quality (360/480/720) before anything starts.
const ytq = async (sender) => { setup(); await enableDownloaderForSongTest(); await send(ev({ text: "// " + YT_LINK, sender })); return rbc("sendMessage")[0].responseMessageId; };
{
  const askMid = await ytq("yq1");
  const yes = ev({ text: "بله", sender: "yq1", replyTo: askMid });
  await send(yes);
  const edits = rbc("editMessageText").filter((c) => c.body.message_id === askMid);
  ok(edits.length === 1 && edits[0].body.text.includes("۷۲۰"), "yes on a YouTube link edits the question into the quality question");
  ok(rbc("sendMessage").length === 1 && jobs().length === 0 && dlJobs().length === 0 && ghc().length === 0, "quality question: no extra message, nothing queued yet");
  const pend = rows("SELECT kind, ask_mid FROM dl_pending WHERE sender='yq1'");
  ok(pend.length === 1 && pend[0].kind === "songvideoq" && pend[0].ask_mid === askMid, "pending row is kind songvideoq on the same message");
  ok(rbc("deleteMessage").some((c) => c.body.message_id === yes.mid), "the yes answer is deleted");
  ok((await send(ev({ text: "1080", sender: "yq1", replyTo: askMid }))) === false, "invalid quality is ignored");
  ok((await send(ev({ text: "720", sender: "other", replyTo: askMid }))) === false, "another member cannot answer the quality question");
  ok((await send(ev({ text: "720", sender: "yq1", replyTo: "different" }))) === false, "reply to another message is ignored");
  ok(jobs().length === 0 && rows("SELECT COUNT(*) AS c FROM dl_pending")[0].c === 1, "ignored answers change nothing");
  const q = ev({ text: "۷۲۰", sender: "yq1", replyTo: askMid });
  ok((await send(q)) === true, "quality answer is consumed");
  ok(jobs().length === 1 && dlJobs().length === 1 && dlJobs()[0].key === "yt:abcdefghijk:720", "720 creates the song job and a 720 video job");
  ok(jobs()[0].status_mid === askMid && ghc().length === 2, "question message becomes the song status; both workflows dispatched");
  ok(rbc("deleteMessage").some((c) => c.body.message_id === q.mid) && rows("SELECT COUNT(*) AS c FROM dl_pending")[0].c === 0, "quality answer deleted and pending row cleared");
}
{
  const askMid = await ytq("yq2");
  await send(ev({ text: "نه", sender: "yq2", replyTo: askMid }));
  ok(jobs().length === 1 && dlJobs().length === 0 && rows("SELECT COUNT(*) AS c FROM dl_pending")[0].c === 0, "no on a YouTube link: song only");
  ok(!rbc("editMessageText").some((c) => String(c.body.text || "").includes("۷۲۰")), "no on a YouTube link never asks the quality");
}
{
  const askMid = await ytq("yq3");
  await send(ev({ text: "بله", sender: "yq3", replyTo: askMid }));
  h.db.prepare("UPDATE dl_pending SET created_at=? WHERE sender='yq3'").run(Date.now() - 3 * 60 * 1000 - 1);
  ok((await send(ev({ text: "480", sender: "yq3", replyTo: askMid }))) === false && jobs().length === 0 && dlJobs().length === 0, "a late quality answer queues nothing");
  const last = rbc("editMessageText").filter((c) => c.body.message_id === askMid).pop();
  ok(last && last.body.text === PENDING_EXPIRED_TEXT, "a late quality answer edits the question to the expired text");
}
{
  setup();
  await prepareDownloaderTablesForSongTest();
  ok((await send(ev({ text: "720", sender: "nobody" }))) === false && dlJobs().length === 0, "a bare quality number without a pending question is ignored");
}

// ---- YouTube: only Shorts are allowed for songs
const SHORTS = "https://www.youtube.com/shorts/abcdefghijk";
setup();
await send(ev({ text: "// https://www.youtube.com/watch?v=abcdefghijk", sender: "u1" }));
ok(jobs().length === 0 && ghc().length === 0, "normal YouTube video creates no job and no dispatch");
ok(rbc("sendMessage").length === 1 && rbc("sendMessage")[0].body.text.includes("شورتز"), "normal YouTube video gets a clear Shorts-only message");
ok(rows("SELECT * FROM song_members").length === 0, "refused normal YouTube video does not charge the member");
await send(ev({ text: "// https://youtu.be/abcdefghijk", sender: "u1" }));
ok(jobs().length === 0 && rows("SELECT * FROM song_members").length === 0, "youtu.be link is also refused before any quota is used");
setup();
await enableDownloaderForSongTest();
await send(ev({ text: "// https://www.youtube.com/watch?v=abcdefghijk", sender: "u1" }));
ok(!rbc("sendMessage").some((c) => String(c.body.text || "").startsWith("🎬")) && dlJobs().length === 0, "refused normal YouTube video asks no video question");
setup();
await send(ev({ text: "// " + SHORTS, sender: "u1" }));
J = jobs();
ok(J.length === 1 && J[0].kind === "link" && J[0].key === "yt:abcdefghijk" && J[0].url === SHORTS, "Shorts link creates a song job with the shorts url");
ok(ghc().length === 1, "Shorts job dispatches the song workflow");

// ---- failed jobs do not use the daily cap; the day starts at UTC midnight
setup({ RUBIKA_SONG_DAILY_CAP: "2" });
await ensureSongTables(env);
for (const [k, er] of [["fail1", "song_not_found"], ["fail2", "dispatch_failed"]]) h.db.prepare("INSERT INTO song_jobs(key,kind,chat_id,reply_mid,sender,status,error,created_at) VALUES(?,?,?,?,?,?,?,?)").run(k, "link", GROUP, "1", "x", "failed", er, Date.now());
ok((await runSongOwnerCommand(env, { action: "status" })).includes("۱ از ۲"), "only dispatch_failed is left out of today's count");
await send(ev({ text: "// " + IG1, sender: "u1" }));
ok(jobs().length === 3 && jobs()[2].status === "queued", "a request is accepted while only one counted job exists");
await send(ev({ text: "// " + IG2, sender: "u2" }));
ok(jobs().length === 3 && rbc("sendMessage").pop().body.text.includes("سقف"), "failed jobs other than dispatch_failed use the daily cap");
setup({ RUBIKA_SONG_DAILY_CAP: "1" });
await ensureSongTables(env);
const utcMidnight = Date.parse(new Date().toISOString().slice(0, 10) + "T00:00:00.000Z");
h.db.prepare("INSERT INTO song_jobs(key,kind,chat_id,reply_mid,sender,status,created_at) VALUES(?,?,?,?,?,?,?)").run("yesterday", "link", GROUP, "1", "x", "done", utcMidnight - 1000);
await send(ev({ text: "// " + IG1, sender: "u1" }));
ok(jobs().length === 2, "a job from before UTC midnight does not use today's cap");
await send(ev({ text: "// " + IG2, sender: "u2" }));
ok(jobs().length === 2 && rbc("sendMessage").pop().body.text.includes("سقف"), "a job created today uses today's cap");

// ---- a yes/no without a reply is ignored
setup();
await enableDownloaderForSongTest();
await send(ev({ text: "// " + IG1, sender: "u1" }));
ok((await send(ev({ text: "بله", sender: "u1" }))) === false && jobs().length === 0 && dlJobs().length === 0, "a yes without a reply queues nothing");

// ---- a runner that dies before the finder starts closes one waiting job
setup({ AGENT_API_TOKEN: "t".repeat(40) });
await send(ev({ text: "// " + IG1, sender: "u1" }));
await send(ev({ text: "// " + IG2, sender: "u2" }));
const abortRun = async () => (await handleSongApi(new Request("https://w.example/api/song/abort", { method: "POST", headers: { authorization: "Bearer " + "t".repeat(40) }, body: "{}" }), env)).json();
calls.length = 0;
ok((await abortRun()).updated === true, "abort closes a job");
ok(jobs()[0].status === "failed" && jobs()[0].error === "runner_failed" && jobs()[1].status === "queued", "only the oldest waiting job is closed");
ok(rows("SELECT last_at FROM song_members WHERE user_guid='u1'")[0].last_at === 0, "abort refunds the member");
ok(rbc("editMessageText").length === 1 && rbc("editMessageText")[0].body.text.includes("❌"), "abort tells the member");

// ---- an old cached caption is shown in the new layout
setup();
resetDlTablesFlagForTests();
await ensureSongTables(env);
h.db.prepare("INSERT INTO song_cache VALUES(?,?,?,?)").run(parseSongRequest("// " + IG1).key, "OLD_FILE", "H\n🎵 T\n🔗 https://www.shazam.com/track/1\n♡ f", Date.now());
await send(ev({ text: "// " + IG1, sender: "u1" }));
{
  const sent = rbc("sendFile")[0].body;
  ok(!sent.text.includes("🔗") && sent.text.includes("🔎 شزم:") && sent.metadata.meta_data_parts.length === 1, "old cached caption uses the new layout");
}

globalThis.fetch = realFetch;
if (bad) { console.log(`${bad} of ${n} checks failed`); process.exit(1); }
console.log(`all checks passed (${n})`);
