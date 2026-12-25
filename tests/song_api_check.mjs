const _p=JSON.parse;JSON.parse=(s,r)=>{const o=_p(s,r);if(o&&typeof o.text==="string")o.text=o.text.replaceAll("\n\u200c","؛ ");return o;};
import { DatabaseSync } from "node:sqlite";
import { handleSongApi, renderProgress } from "../src/song_api.js";
import { ensureSongTables, resetSongTablesForTests } from "../src/song_intake.js";

let n = 0, bad = 0;
const ok = (c, m) => { n++; if (!c) { bad++; console.log("FAIL:", m); } };

function makeDB(){ const db=new DatabaseSync(":memory:"); db.exec("CREATE TABLE panel_state (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT); CREATE TABLE panel_events (event_key TEXT PRIMARY KEY, created_at TEXT DEFAULT (datetime('now'))); CREATE TABLE panel_owner (id INTEGER PRIMARY KEY, chat_id TEXT);"); const prepare=(sql)=>{ let bound=[]; const st={ bind(...a){bound=a;return st;}, async first(){return db.prepare(sql).get(...bound) ?? null;}, async all(){return {results: db.prepare(sql).all(...bound).map(r=>({...r}))};}, async run(){const r=db.prepare(sql).run(...bound);return {meta:{changes:Number(r.changes)}};} }; return st; }; return {db, prepare, batch: async (stmts)=>{ for (const s of stmts) await s.run(); return []; }}; }

const TOKEN = "t".repeat(40);
const GROUP = "gGROUP";
const realNow = Date.now.bind(Date);
let T = realNow();
Date.now = () => T;

let h, env, calls;
async function setup(extra = {}) {
  resetSongTablesForTests();
  h = makeDB();
  env = { DB: { prepare: h.prepare, batch: h.batch }, RUBIKA_TOKEN: "TESTTOKEN", AGENT_API_TOKEN: TOKEN, ...extra };
  calls = []; T = realNow();
  globalThis.fetch = async (url, init) => {
    const method = String(url).split("/").pop();
    calls.push({ method, body: JSON.parse(init.body), url: String(url) });
    return new Response(JSON.stringify({ status: "OK", data: { message_id: "x" } }), { status: 200 });
  };
  await ensureSongTables(env);
}
const rbc = (m) => calls.filter((c) => c.method === m);
const api = async (path, body, { token = TOKEN, method = "POST", headers = {} } = {}) => {
  const req = new Request("https://w.example" + path, { method, headers: { ...(token ? { authorization: "Bearer " + token } : {}), "content-type": "application/json", ...headers }, body: method === "POST" ? JSON.stringify(body ?? {}) : undefined });
  const res = await handleSongApi(req, env);
  return res ? { status: res.status, json: await res.json() } : null;
};
const row = (id) => h.db.prepare("SELECT * FROM song_jobs WHERE id=?").get(id);
function addJob(o = {}) {
  const j = { key: "ig:A", kind: "link", url: "https://www.instagram.com/reel/A/", chat_id: GROUP, reply_mid: "10", status_mid: "S1", sender: "u1", status: "queued", created_at: T, claimed_at: null, progress_at: 0, ...o };
  return Number(h.db.prepare("INSERT INTO song_jobs(key,kind,url,chat_id,reply_mid,status_mid,sender,status,created_at,claimed_at,progress_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)").run(j.key, j.kind, j.url, j.chat_id, j.reply_mid, j.status_mid, j.sender, j.status, j.created_at, j.claimed_at, j.progress_at).lastInsertRowid);
}

// ---- renderProgress (pure)
const steps = [{ stage: "acquire", detail: "" }, { stage: "cut", detail: "" }, { stage: "recognize", detail: "2/4" }];
ok(renderProgress(steps) === "🎵 جستجوی آهنگ\n✅ دریافت صدا\n✅ جداسازی صدا\n⏳ تشخیص آهنگ (تلاش ۲ از ۴)", "render: header, done lines, last is hourglass, Persian digits");
ok(renderProgress([{ stage: "identified", detail: "Artist - Title" }]).endsWith("⏳ آهنگ شناسایی شد: Artist - Title"), "render identified");
const sx = (d) => renderProgress([{ stage: "search", detail: d }]).split("\n")[1];
ok(sx("soundcloud") === "⏳ جستجوی فایل در SoundCloud" && sx("youtube").endsWith("YouTube") && sx("deezer_preview").endsWith("Deezer"), "render search names");
ok(sx("constructor") === "⏳ جستجوی فایل آهنگ", "render: odd detail cannot hit prototype");
ok(renderProgress([{ stage: "download" }, { stage: "tag" }, { stage: "ready" }]) === "🎵 جستجوی آهنگ\n✅ دریافت فایل آهنگ\n⏳ آماده‌سازی و ارسال", "render: tag/ready collapse into one line");
ok(renderProgress([]) === "🎵 جستجوی آهنگ" && renderProgress(null) === "🎵 جستجوی آهنگ", "render: empty");

// ---- auth
await setup();
ok((await api("/other", {})) === null, "non-song path -> null");
ok((await api("/api/song/next", {}, { token: null })).status === 401, "no header 401");
let r = await api("/api/song/next", {}, { token: "wrong".padEnd(40, "x") });
ok(r.status === 401 && r.json.error === "unauthorized" && r.json.ok === false, "wrong token 401 body");
ok((await api("/api/song/next", {}, { method: "GET" })).status === 401, "GET 401");
ok((await api("/api/song/next", {}, { headers: { authorization: "Basic " + TOKEN } })).status === 401, "non-bearer 401");
env.AGENT_API_TOKEN = "short";
ok((await api("/api/song/next", {}, { token: "short" })).status === 401, "short server token never authorizes");
env.AGENT_API_TOKEN = undefined;
ok((await api("/api/song/next", {}, { token: "undefined" })).status === 401, "missing server token 401");
env.AGENT_API_TOKEN = TOKEN;
r = await api("/api/song/next", {});
ok(r.status === 200 && r.json.ok === true && r.json.item === null, "next on empty queue");
ok((await api("/api/song/nope", {})).status === 404, "unknown route 404");

// ---- next: claim
await setup();
const a = addJob({ key: "f:F1", kind: "file", url: null });
h.db.prepare("UPDATE song_jobs SET file_id='F1', file_name='a.mp3', file_size=1000 WHERE id=?").run(a);
const b = addJob({ key: "ig:B" });
r = await api("/api/song/next", {});
ok(r.json.item && r.json.item.id === a && r.json.item.kind === "file" && r.json.item.file_id === "F1" && r.json.item.file_name === "a.mp3" && r.json.item.file_size === 1000 && r.json.item.chat_id === GROUP && r.json.item.reply_mid === "10" && r.json.item.needs_resolve === false && r.json.item.url === null, "claims oldest job with all fields");
ok(row(a).status === "running" && row(a).tries === 1 && row(a).claimed_at === T, "claimed job running, tries+1");
r = await api("/api/song/next", {});
ok(r.json.item && r.json.item.id === b && r.json.item.url.includes("instagram"), "second next claims next job");
ok((await api("/api/song/next", {})).json.item === null, "queue drained");
// too old / stale
await setup();
const old = addJob({ created_at: T - 31 * 60000, status_mid: "OLDMSG" });
ok((await api("/api/song/next", {})).json.item === null && row(old).status === "failed" && row(old).error === "expired", "queued job older than 30 min is not claimed and is expired");
ok(rbc("editMessageText").length === 1 && rbc("editMessageText")[0].body.message_id === "OLDMSG", "expired job status edited");
ok(h.db.prepare("SELECT 1 FROM song_members").all().length === 0, "refund of member without row is harmless");
// stuck sending
await setup();
const s1 = addJob({ status: "sending", progress_at: T - 31 * 60000, status_mid: "SM1" });
const s2 = addJob({ key: "ig:Z", status: "sending", progress_at: T - 5 * 60000, status_mid: "SM2" });
const q1 = addJob({ key: "ig:Q" });
r = await api("/api/song/next", {});
ok(row(s1).status === "uncertain" && row(s2).status === "sending", "only stale sending -> uncertain");
ok(rbc("editMessageText").length === 1 && rbc("editMessageText")[0].body.message_id === "SM1" && rbc("editMessageText")[0].body.text === "⚠️ نتیجهٔ ارسال نامعلوم است؛ اگر آهنگ نیامد، چند دقیقه بعد دوباره بفرست.", "uncertain text edited");
ok(r.json.item && r.json.item.id === q1, "next still claims queued job");
// abandoned running job
await setup();
const rj = addJob({ status: "running", claimed_at: T - 41 * 60000 });
h.db.prepare("INSERT INTO song_members VALUES('u1', ?)").run(T);
await api("/api/song/next", {});
ok(row(rj).status === "failed" && h.db.prepare("SELECT last_at FROM song_members WHERE user_guid='u1'").get().last_at === 0, "abandoned running job failed and member refunded");

// ---- progress
await setup();
const p = addJob({ status: "running", claimed_at: T });
r = await api("/api/song/progress", { id: p, stage: "bogus" });
ok(r.status === 400 && r.json.error === "bad_stage", "bad stage 400");
ok((await api("/api/song/progress", { id: "x", stage: "cut" })).status === 400, "bad id 400");
ok((await api("/api/song/progress", { id: 999, stage: "cut" })).status === 404, "unknown job 404");
ok(calls.length === 0, "rejected progress edits nothing");
r = await api("/api/song/progress", { id: p, stage: "acquire", detail: "" });
ok(r.json.updated === true && rbc("editMessageText").length === 1, "first progress edits");
let e = rbc("editMessageText")[0].body;
ok(e.chat_id === GROUP && e.message_id === "S1" && e.text === "🎵 جستجوی آهنگ\n⏳ دریافت صدا", "edit payload + render");
T += 500;
await api("/api/song/progress", { id: p, stage: "cut" });
ok(rbc("editMessageText").length === 1 && JSON.parse(row(p).steps).length === 2, "throttled: no edit within 1500 ms but step kept");
T += 1600;
await api("/api/song/progress", { id: p, stage: "recognize", detail: "1/4" });
ok(rbc("editMessageText").length === 2 && rbc("editMessageText")[1].body.text.includes("✅ جداسازی صدا") && rbc("editMessageText")[1].body.text.endsWith("⏳ تشخیص آهنگ (تلاش ۱ از ۴)"), "edit after throttle shows skipped step too");
await api("/api/song/progress", { id: p, stage: "recognize", detail: "2/4" });
ok(rbc("editMessageText").length === 2 && JSON.parse(row(p).steps).filter((s) => s.stage === "recognize").length === 1 && JSON.parse(row(p).steps).pop().detail === "2/4", "attempts collapse into one step");
await api("/api/song/progress", { id: p, stage: "identified", detail: "Artist - Title" });
ok(rbc("editMessageText").length === 3 && rbc("editMessageText")[2].body.text.includes("تلاش ۲ از ۴") && rbc("editMessageText")[2].body.text.endsWith("آهنگ شناسایی شد: Artist - Title"), "identified always edits");
T += 2000;
await api("/api/song/progress", { id: p, stage: "search", detail: "x".repeat(200) + "\u0000\u0007\n" });
ok(JSON.parse(row(p).steps).pop().detail === "x".repeat(80), "detail clipped to 80 and control chars removed");
// cap of 12 steps
await setup();
const p2 = addJob({ status: "running" });
for (let i = 0; i < 20; i++) { T += 2000; await api("/api/song/progress", { id: p2, stage: i % 2 ? "cut" : "acquire" }); }
ok(JSON.parse(row(p2).steps).length === 12, "steps capped at 12");
// not running -> ignored
const p3 = addJob({ key: "ig:N", status: "sending" });
calls.length = 0;
r = await api("/api/song/progress", { id: p3, stage: "cut" });
ok(r.status === 200 && r.json.updated === false && calls.length === 0 && row(p3).steps === null, "progress ignored unless running");

// ---- mark
await setup();
let m = addJob({ status: "running", key: "ig:M", claimed_at: T });
h.db.prepare("INSERT INTO song_members VALUES('u1', ?)").run(T);
ok((await api("/api/song/mark", { id: m, status: "bogus" })).status === 400, "bad status 400");
ok((await api("/api/song/mark", { id: m, status: "done", file_id: "F" })).json.updated === false, "done without sending is refused");
r = await api("/api/song/mark", { id: m, status: "sending" });
ok(r.json.ok === true && r.json.updated === true && row(m).status === "sending", "running -> sending");
ok((await api("/api/song/mark", { id: m, status: "sending" })).json.updated === false, "sending is idempotent");
ok((await api("/api/song/mark", { id: m, status: "failed", error: "not_recognized" })).json.updated === false && row(m).status === "sending", "failed only from running");
// validation
for (const [label, body] of [["no file_id", {}], ["long file_id", { file_id: "x".repeat(301) }], ["long caption", { file_id: "F", caption: "c".repeat(1001) }], ["bad song_key", { file_id: "F", song_key: "song:UPPER" }], ["short song_key", { file_id: "F", song_key: "song:abc" }], ["non-string file_id", { file_id: 5 }]]) {
  ok((await api("/api/song/mark", { id: m, status: "done", ...body })).status === 400, "done validation: " + label);
}
ok(row(m).status === "sending", "failed validation changes nothing");
r = await api("/api/song/mark", { id: m, status: "done", file_id: "OUT1", caption: "CAP", song_key: "song:abcdef123456" });
ok(r.json.updated === true && row(m).status === "done" && row(m).out_file_id === "OUT1" && row(m).caption === "CAP", "sending -> done");
let cache = h.db.prepare("SELECT * FROM song_cache ORDER BY key").all();
ok(cache.length === 2 && cache.some((c) => c.key === "ig:M" && c.file_id === "OUT1" && c.caption === "CAP") && cache.some((c) => c.key === "song:abcdef123456" && c.file_id === "OUT1"), "job key and song_key cached");
ok(rbc("deleteMessage").length === 1 && rbc("deleteMessage")[0].body.message_id === "S1" && rbc("deleteMessage")[0].body.chat_id === GROUP, "status message deleted");
calls.length = 0;
ok((await api("/api/song/mark", { id: m, status: "done", file_id: "OTHER" })).json.updated === false && calls.length === 0 && h.db.prepare("SELECT file_id FROM song_cache WHERE key='ig:M'").get().file_id === "OUT1", "done is idempotent: no second delete, cache untouched");
// no_cache
const m2 = addJob({ key: "ig:P", status: "sending" });
await api("/api/song/mark", { id: m2, status: "done", file_id: "PREV", no_cache: true, song_key: "song:abcdef999999" });
ok(row(m2).status === "done" && h.db.prepare("SELECT * FROM song_cache WHERE key IN ('ig:P','song:abcdef999999')").all().length === 0, "no_cache skips both cache rows");
// failed + refund + texts
const texts = { not_recognized: "❌ آهنگی تشخیص داده نشد؛ لینک یا ویدیوی دیگری امتحان کن.", song_not_found: "❌ آهنگ شناسایی شد ولی فایل آن پیدا نشد.", file_too_large: "❌ فایل این آهنگ بیش از حد بزرگ است.", login_required: "❌ انجام نشد؛ کمی بعد دوباره امتحان کن.", unavailable: "❌ انجام نشد؛ کمی بعد دوباره امتحان کن.", download_failed: "❌ انجام نشد؛ کمی بعد دوباره امتحان کن.", constructor: "❌ انجام نشد؛ کمی بعد دوباره امتحان کن.", "Bad Code!": "❌ انجام نشد؛ کمی بعد دوباره امتحان کن." };
for (const [code, text] of Object.entries(texts)) {
  const f = addJob({ key: "ig:F" + code.length + code, status: "running", sender: "uf" });
  h.db.prepare("INSERT OR REPLACE INTO song_members VALUES('uf', ?)").run(T);
  calls.length = 0;
  r = await api("/api/song/mark", { id: f, status: "failed", error: code });
  const stored = row(f).error;
  ok(r.json.updated === true && row(f).status === "failed" && (stored === code || (code === "Bad Code!" && stored === "download_failed")), "failed stores code: " + code);
  ok(rbc("editMessageText").length === 1 && rbc("editMessageText")[0].body.text === text, "failed text for " + code);
  ok(h.db.prepare("SELECT last_at FROM song_members WHERE user_guid='uf'").get().last_at === 0, "failed refunds member: " + code);
}
const f2 = addJob({ key: "ig:NOERR", status: "running" });
await api("/api/song/mark", { id: f2, status: "failed" });
ok(row(f2).error === "download_failed", "missing error -> download_failed");
calls.length = 0;
ok((await api("/api/song/mark", { id: f2, status: "failed", error: "not_recognized" })).json.updated === false && calls.length === 0, "failed is idempotent");
// uncertain
const u = addJob({ key: "ig:U", status: "sending" });
calls.length = 0;
r = await api("/api/song/mark", { id: u, status: "uncertain" });
ok(r.json.updated === true && row(u).status === "uncertain" && rbc("editMessageText")[0].body.text.startsWith("⚠️ نتیجهٔ ارسال نامعلوم است"), "sending -> uncertain with edit");
calls.length = 0;
ok((await api("/api/song/mark", { id: u, status: "uncertain" })).json.updated === false && calls.length === 0, "uncertain is idempotent");
ok((await api("/api/song/mark", { id: u, status: "done", file_id: "late" })).json.updated === false, "uncertain job cannot become done");
ok((await api("/api/song/mark", { id: "1", status: "sending" })).status === 400, "mark requires integer id");

// ---- no secrets in responses
ok(!JSON.stringify(r).includes("TESTTOKEN") && !JSON.stringify(r).includes(TOKEN), "responses carry no secrets");

Date.now = realNow;
if (bad) { console.log(`${bad} of ${n} checks failed`); process.exit(1); }
console.log(`all checks passed (${n})`);
