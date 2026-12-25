// Pro song finder "///": the member's request is searched in a Telegram music bot (through Telegram Web on
// GitHub Actions, workflow tg-song.yml). This module takes group requests, limits and number replies.
// Only tiny rows live in D1 (table tg_jobs, cleaned after 7 days). No media is stored.
import { ensureSongTables, processSongRequest, rb } from "./song_intake.js";
import { ensureDlTables } from "./dl_intake.js";
import { extractLinkTokens } from "./dl_links.js";
import { parseSongRequest } from "./song_links.js";
import { songCaption } from "./message_style.js";
import { removeStatus } from "./link_delivery.js";
import { describeUpload } from "./upload_mode.js";
import { logError } from "./error_log.js";

const DEFAULT_GROUP = "g0HOrsP0541eac40b98b1ac48a542eac";
const WORKFLOW = "tg-song.yml";
export const MEMBER_GAP_MS = 30 * 60 * 1000;
export const MEMBER_DAY = 3;
export const GROUP_DAY = 20; // default; the owner changes it with "/حرفه‌ای سقف N"
export const MAX_GROUP_DAY = 100;
export const MAX_ACTIVE = 3;
export const QUEUE_MS = 30 * 60 * 1000;
export const RUN_MS = 20 * 60 * 1000;
export const CHOOSE_MS = 3 * 60 * 1000;
export const SEND_MS = 30 * 60 * 1000;
export const MAX_PAGES = 3;
export const MAX_NAME = 100;
const KEEP_MS = 7 * 24 * 3600 * 1000;
const MAX_FILE = 50 * 1024 * 1024;
export const STATUSES = ["queued", "running", "choosing", "sending", "done", "failed", "uncertain", "expired"];
export const ACTIVE_SQL = "status IN ('queued','running','sending')";
export const TERMINAL_SQL = "status IN ('done','failed','uncertain','expired')";
// Requests that never reached Telegram do not count against any limit.
const COUNTED_SQL = "COALESCE(error,'') NOT IN ('dispatch_failed','not_started','runner_failed')";
const te = new TextEncoder();

export function ctEq(a, b) {
  const x = te.encode(String(a ?? ""));
  const y = te.encode(String(b ?? ""));
  let d = x.length ^ y.length;
  for (let i = 0; i < Math.max(x.length, y.length); i++) d |= (x[i] ?? 0) ^ (y[i] ?? 0);
  return d === 0;
}
export const toFa = (n) => String(n).replace(/[0-9]/g, (d) => "۰۱۲۳۴۵۶۷۸۹"[Number(d)]);
const fromFa = (s) => String(s).replace(/[۰-۹]/g, (d) => String("۰۱۲۳۴۵۶۷۸۹".indexOf(d))).replace(/[٠-٩]/g, (d) => String("٠١٢٣٤٥٦٧٨٩".indexOf(d)));
export const dayStart = (now) => Date.parse(new Date(now).toISOString().slice(0, 10) + "T00:00:00.000Z");
export const normTitle = (t) => String(t || "").toLowerCase().replace(/\s+/g, " ").trim().slice(0, 100);

// A message from lines; ["text","q"] is bold + quote, ["text","b"] is bold.
export function styled(lines) {
  const out = [];
  const parts = [];
  let offset = 0;
  for (const item of lines) {
    const [line, kind] = Array.isArray(item) ? item : [item, ""];
    const types = kind === "q" ? ["Bold", "Quote"] : kind === "b" ? ["Bold"] : [];
    for (const type of types) parts.push({ type, from_index: offset, length: line.length });
    out.push(line);
    offset += line.length + 1;
  }
  const text = out.join("\n");
  return parts.length ? { text, metadata: { meta_data_parts: parts } } : { text };
}
export const note = (title, ...rest) => styled([[title, "q"], ...rest]);

export const HELP_DL = () => styled([
  ["📥 راهنمای دانلودر", "b"],
  "ویدیو و عکس از اینستاگرام، تیک‌تاک و یوتیوب.",
  ["بنویس: / و بعد لینک", "q"],
  "• یوتیوب کیفیت را می‌پرسد: ۳۶۰ ┃ ۴۸۰ ┃ ۷۲۰",
  "• هر عضو: هر ۱۰ دقیقه ۱ دانلود (یوتیوب هر ۳۰ دقیقه)",
  "",
  "آهنگ‌یاب: //",
  "موزیک‌یاب حرفه‌ای: ///",
]);
export const HELP_SONG = () => styled([
  ["🎵 راهنمای آهنگ‌یاب", "b"],
  ["// و بعد لینک اینستاگرام، تیک‌تاک یا شورتز یوتیوب", "q"],
  ["یا روی ویس/ویدیو ریپلای کن و بنویس //", "q"],
  "• برای لینک می‌پرسد ویدیو هم بفرستد یا نه.",
  "• هر عضو: هر ۱۰ دقیقه ۱ درخواست",
  "",
  "جست‌وجو با اسم آهنگ: ///",
]);
export const HELP_TG = () => styled([
  ["🎧 موزیک‌یاب حرفه‌ای", "b"],
  ["/// اسم آهنگ یا خواننده", "q"],
  ["/// لینک اینستاگرام، تیک‌تاک یا شورتز یوتیوب", "q"],
  ["یا ریپلای /// روی ویس/ویدیو", "q"],
  "• برای اسم، لیست می‌آید؛ روی لیست ریپلای کن و فقط عدد بفرست.",
  "• هر عضو: هر ۳۰ دقیقه ۱ درخواست، روزی ۳ تا",
]);

const BAD = {
  invalid_link: "لینک معتبر نیست.",
  unsupported_platform: "فقط لینک اینستاگرام، تیک‌تاک و شورتز یوتیوب.",
  youtube_not_shorts: "ویدیوی معمولی یوتیوب پشتیبانی نمی‌شود؛ فقط Shorts.",
  instagram_stories_unsupported: "استوری و هایلایت اینستاگرام پشتیبانی نمی‌شود.",
  multiple_links: "در هر درخواست فقط یک لینک بفرست.",
  bad_name: "اسم آهنگ باید حداکثر ۱۰۰ حرف باشد و با / شروع نشود.",
};

const strip = (s) => String(s).replace(/^[\s\u200c-\u200f\u2066-\u2069\ufeff]+|[\s\u200c-\u200f\u2066-\u2069\ufeff]+$/g, "");

// The name rule must accept only what agent/source/tg_music.py clean_query accepts (parity test).
export function validName(name) {
  return name.length > 0 && [...name].length <= MAX_NAME && !name.startsWith("/") && !name.includes("://") && !/[\u0000-\u001f]/.test(name);
}

export function parseTgRequest(text) {
  if (typeof text !== "string") return null;
  const t = strip(text);
  if (!t.startsWith("///")) return null;
  const rest = strip(t.slice(3));
  if (!rest) return { mode: "empty" };
  if (rest.startsWith("/")) return { mode: "bad", reason: "bad_name" };
  if (rest.includes("://") || extractLinkTokens(rest).length) {
    const song = parseSongRequest("//" + rest);
    if (!song || !song.request || !song.ok) return { mode: "bad", reason: song?.reason || "invalid_link" };
    return { mode: "link", key: song.key, query: song.canonical };
  }
  const name = strip(rest.replace(/\s+/g, " "));
  return validName(name) ? { mode: "name", query: name } : { mode: "bad", reason: "bad_name" };
}

export function parseTgOwnerCommand(text) {
  const t = String(text || "").replace(/[\u200c-\u200f]/g, "").replace(/ي/g, "ی").replace(/ك/g, "ک").trim().toLowerCase();
  const cap = /^\/(?:حرفه[ _]?ای|tg)\s+(?:سقف|cap)\s+([0-9۰-۹٠-٩]{1,3})$/.exec(t);
  if (cap) {
    const n = Number(fromFa(cap[1]));
    return n >= 1 && n <= MAX_GROUP_DAY ? { action: "cap", n } : null;
  }
  const m = /^\/(?:حرفه[ _]?ای|tg)(?:\s+(روشن|خاموش|وضعیت|on|off|status))?$/.exec(t);
  if (!m) return null;
  const arg = m[1] || "status";
  return { action: ["روشن", "on"].includes(arg) ? "on" : ["خاموش", "off"].includes(arg) ? "off" : "status" };
}

let ready = new WeakSet();
export async function ensureTgTables(env) {
  if (ready.has(env.DB)) return;
  await env.DB.batch([
    env.DB.prepare("CREATE TABLE IF NOT EXISTS tg_jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, orig TEXT NOT NULL, mode TEXT NOT NULL, key TEXT NOT NULL, query TEXT, title TEXT, file_id TEXT, file_name TEXT, file_size INTEGER NOT NULL DEFAULT 0, choices TEXT, has_more INTEGER NOT NULL DEFAULT 0, pages INTEGER NOT NULL DEFAULT 1, tg_mid INTEGER, chat_id TEXT NOT NULL, reply_mid TEXT NOT NULL, status_mid TEXT, sender TEXT NOT NULL, is_owner INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'queued', error TEXT, created_at INTEGER NOT NULL, queued_at INTEGER NOT NULL, claimed_at INTEGER, ask_at INTEGER, progress_at INTEGER, done_at INTEGER)"),
    env.DB.prepare("CREATE INDEX IF NOT EXISTS idx_tg_jobs_status ON tg_jobs(status, queued_at)"),
    env.DB.prepare("CREATE INDEX IF NOT EXISTS idx_tg_jobs_sender ON tg_jobs(sender, created_at)"),
    env.DB.prepare("CREATE INDEX IF NOT EXISTS idx_tg_jobs_list ON tg_jobs(chat_id, status_mid)"),
    env.DB.prepare("CREATE INDEX IF NOT EXISTS idx_tg_jobs_created ON tg_jobs(created_at)"),
  ]);
  ready.add(env.DB);
}

export const getState = async (env, key) => (await env.DB.prepare("SELECT value FROM panel_state WHERE key = ?").bind(key).first())?.value ?? "";
export const setState = (env, key, value) => env.DB.prepare("INSERT INTO panel_state(key,value,updated_at) VALUES(?,?,datetime('now')) ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at").bind(key, String(value)).run();
async function firstSeen(env, key) {
  const r = await env.DB.prepare("INSERT OR IGNORE INTO panel_events(event_key) VALUES(?)").bind(key).run();
  return r.meta?.changes === 1;
}
export const botStopped = async (env) => (await getState(env, "bot_off")) === "true" || (await getState(env, "publishing_paused")) === "true";
export const pausedUntil = async (env) => Number(await getState(env, "tg_pause_until")) || 0;
async function isOwnerGuid(env, sender) {
  const guid = await getState(env, "owner_user_guid");
  return Boolean(guid) && ctEq(guid, sender);
}

// Edits the job's status message; without one, answers the request with a new message.
export async function show(env, job, content) {
  if (job.status_mid) {
    const edited = await rb(env, "editMessageText", { chat_id: job.chat_id, message_id: String(job.status_mid), ...content });
    if (edited.ok) return String(job.status_mid);
    if (!edited.data) return String(job.status_mid); // unknown result: never send a second copy
  }
  const sent = await rb(env, "sendMessage", { chat_id: job.chat_id, reply_to_message_id: String(job.reply_mid), ...content });
  const mid = sent.ok ? sent.data?.data?.message_id : null;
  if (!mid) return null;
  await env.DB.prepare("UPDATE tg_jobs SET status_mid = ? WHERE id = ?").bind(String(mid), job.id).run();
  return String(mid);
}

export async function notifyOwner(env, content) {
  const owner = (await env.DB.prepare("SELECT chat_id FROM panel_owner WHERE id = 1").first())?.chat_id;
  if (owner) await rb(env, "sendMessage", { chat_id: owner, ...content });
}

// The Telegram side failed: a link or file is handed to the normal "//" finder.
export async function fallbackToSong(env, job) {
  if (job.orig !== "link" && job.orig !== "file") return false;
  const req = job.orig === "file" ? { request: true, mode: "file" } : parseSongRequest("//" + job.query);
  if (!req?.request) return false;
  const file = job.orig === "file" ? { id: job.file_id, name: job.file_name || "", size: Number(job.file_size || 0) } : null;
  try {
    await ensureSongTables(env);
    await processSongRequest(env, { chat: job.chat_id, mid: String(job.reply_mid), sender: job.sender }, file, req, job.status_mid ? { statusMid: job.status_mid } : {});
    return true;
  } catch (error) {
    await logError(env, { source: "worker", feature: "tg", stage: "fallback", error: error?.name, job_id: job.id });
    return false;
  }
}

// "sent" | "rejected" (stale file_id, dropped) | "unknown" (never resent)
export async function sendCached(env, chat, replyMid, key) {
  const hit = await env.DB.prepare("SELECT file_id, caption FROM song_cache WHERE key = ?").bind(key).first();
  if (!hit) return "miss";
  const res = await rb(env, "sendFile", { chat_id: chat, file_id: hit.file_id, text: songCaption(hit.caption), reply_to_message_id: String(replyMid) });
  if (res.ok) return "sent";
  if (!res.data) return "unknown";
  await env.DB.prepare("DELETE FROM song_cache WHERE key = ?").bind(key).run();
  return "rejected";
}
const UNKNOWN_NOTE = () => note("⚠️ نتیجهٔ ارسال نامعلوم است", "اگر آهنگ نیامد، کمی بعد دوباره بفرست.");

export async function dispatchTgWorkflow(env) {
  const token = typeof env?.GITHUB_DISPATCH_TOKEN === "string" ? env.GITHUB_DISPATCH_TOKEN.trim() : "";
  if (!token) return false;
  try {
    const res = await fetch("https://api.github.com/repos/hosseinasgari898989-dev/rubika-agent/actions/workflows/" + WORKFLOW + "/dispatches", {
      method: "POST",
      headers: { "User-Agent": "rubika-agent-worker", Accept: "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", Authorization: "Bearer " + token, "Content-Type": "application/json" },
      body: JSON.stringify({ ref: "main" }), signal: AbortSignal.timeout(4000),
    });
    return res.ok;
  } catch { return false; }
}

// One-time: until 2026-12-26 a voice/video reply could cache the member's own file under "tg:f:<file_id>".
export const PURGE_FLAG = "tg_file_cache_purged_v1";
async function purgeFileCache(env) {
  if (await getState(env, PURGE_FLAG)) return;
  await ensureSongTables(env);
  await env.DB.prepare("DELETE FROM song_cache WHERE key >= 'tg:f:' AND key < 'tg:f;'").run(); // range on the primary key
  await setState(env, PURGE_FLAG, "1");
}

// Every job reaches a terminal state. Called on each request, by the runner API and by the Worker cron.
export async function settleTgJobs(env, now = Date.now()) {
  if (!env?.DB) return 0;
  await ensureTgTables(env);
  await purgeFileCache(env);
  const back = "RETURNING id, chat_id, status_mid, reply_mid";
  const run = async (sql, args, content) => {
    const rows = (await env.DB.prepare(sql + " " + back).bind(...args).all()).results || [];
    for (const row of rows.slice(0, 3)) await show(env, row, content);
    return rows.length;
  };
  let n = 0;
  n += await run("UPDATE tg_jobs SET status = 'expired', error = 'no_choice', done_at = ? WHERE status = 'choosing' AND ask_at < ?", [now, now - CHOOSE_MS], note("⌛ مهلت انتخاب تمام شد", "اگر هنوز لازم داری دوباره /// بفرست."));
  n += await run("UPDATE tg_jobs SET status = 'failed', error = CASE WHEN mode IN ('pick','more') THEN 'expired_late' ELSE 'not_started' END, done_at = ? WHERE status = 'queued' AND queued_at < ?", [now, now - QUEUE_MS], note("❌ نوبت درخواست نرسید", "کمی بعد دوباره امتحان کن."));
  n += await run("UPDATE tg_jobs SET status = 'failed', error = 'run_expired', done_at = ? WHERE status = 'running' AND claimed_at < ?", [now, now - RUN_MS], note("❌ زمان جست‌وجو تمام شد", "کمی بعد دوباره امتحان کن."));
  n += await run("UPDATE tg_jobs SET status = 'uncertain', done_at = ? WHERE status = 'sending' AND progress_at < ?", [now, now - SEND_MS], UNKNOWN_NOTE());
  if (Math.random() < 0.05) {
    await env.DB.prepare("DELETE FROM tg_jobs WHERE " + TERMINAL_SQL + " AND created_at < ?").bind(now - KEEP_MS).run();
    await env.DB.prepare("DELETE FROM panel_events WHERE event_key LIKE 'tg|%' AND created_at < datetime('now','-3 days')").run();
  }
  return n;
}

export async function groupDayCap(env) {
  const n = Number(await getState(env, "tg_daily_cap"));
  return Number.isInteger(n) && n >= 1 && n <= MAX_GROUP_DAY ? n : GROUP_DAY;
}

// Numbers shown by "/حرفه‌ای وضعیت" and "/ابزارها".
export async function tgStats(env, now = Date.now()) {
  await ensureTgTables(env);
  const count = async (sql, ...args) => Number((await env.DB.prepare(sql).bind(...args).first())?.c || 0);
  return {
    on: (await getState(env, "tg_enabled")) === "true",
    today: await count("SELECT COUNT(*) AS c FROM tg_jobs WHERE created_at >= ? AND is_owner = 0 AND " + COUNTED_SQL, dayStart(now)),
    cap: await groupDayCap(env),
    active: await count("SELECT COUNT(*) AS c FROM tg_jobs WHERE " + ACTIVE_SQL),
    cached: await count("SELECT COUNT(*) AS c FROM song_cache WHERE key >= 'tg:' AND key < 'tg;'"),
    pause: await pausedUntil(env),
  };
}

export async function runTgOwnerCommand(env, cmd, now = Date.now()) {
  await ensureTgTables(env);
  await ensureSongTables(env);
  if (cmd.action === "cap") await setState(env, "tg_daily_cap", String(cmd.n));
  if (cmd.action === "on" || cmd.action === "off") {
    await setState(env, "tg_enabled", cmd.action === "on" ? "true" : "false");
    if (cmd.action === "on") await setState(env, "tg_pause_until", "0");
  }
  const s = await tgStats(env, now);
  return [
    "🎧 موزیک‌یاب حرفه‌ای (///): " + (s.on ? "✅ روشن" : "⛔ خاموش"),
    (await botStopped(env)) ? "⚠️ ربات خاموش است یا انتشار متوقف شده." : null,
    s.pause > now ? "⏸ توقف خودکار برای حفظ اکانت: " + toFa(Math.ceil((s.pause - now) / 60000)) + " دقیقهٔ دیگر (با «/حرفه‌ای روشن» برداشته می‌شود)" : null,
    "📊 امروز: " + toFa(s.today) + " از " + toFa(s.cap) + " درخواست",
    "⏳ کارهای فعال: " + toFa(s.active),
    "💾 آهنگ‌های ذخیره‌شده: " + toFa(s.cached),
    await describeUpload(env, "song"),
    "⏱ محدودیت: هر عضو هر ۳۰ دقیقه ۱ درخواست، روزی " + toFa(MEMBER_DAY) + " تا (مالک معاف)",
    "دستورها: /حرفه‌ای روشن | /حرفه‌ای خاموش | /حرفه‌ای وضعیت | /حرفه‌ای سقف ۲۰",
  ].filter(Boolean).join("\n");
}

async function processTgRequest(env, ev, file, req) {
  await ensureTgTables(env);
  await ensureSongTables(env);
  await ensureDlTables(env);
  const now = Date.now();
  const say = (content) => rb(env, "sendMessage", { chat_id: ev.chat, reply_to_message_id: ev.mid, ...content });
  const once = async (tag, content) => { if (await firstSeen(env, "tg|" + tag + "|" + ev.sender + "|" + Math.floor(now / 60000))) await say(content); };
  if ((await getState(env, "tg_enabled")) !== "true") return once("off", note("🎧 موزیک‌یاب حرفه‌ای خاموش است", "فعلاً از // استفاده کن."));
  if (await botStopped(env)) return once("stop", note("⛔ ربات فعلاً متوقف است"));

  const job = { orig: req.mode, query: req.query || "", key: "", file: null };
  if (req.mode === "bad") return once("bad", note("❌ " + (BAD[req.reason] || "این لینک پشتیبانی نمی‌شود.")));
  if (req.mode === "empty") {
    let f = file?.id ? file : null;
    if (!f && ev.replyTo) {
      const row = await env.DB.prepare("SELECT file_id, file_name, size FROM song_msgs WHERE chat_id = ? AND message_id = ?").bind(ev.chat, ev.replyTo).first();
      if (row) f = { id: row.file_id, name: row.file_name || "", size: Number(row.size || 0) };
    }
    if (!f) return once("nofile", note("❌ پیام اصلی پیدا نشد", "ویس یا ویدیو را دوباره بفرست و روی آن ریپلای کن: ///"));
    if (f.size > MAX_FILE) return once("big", note("❌ فایل خیلی بزرگ است", "حداکثر ۵۰ مگابایت."));
    job.orig = "file"; job.file = f; job.key = "tg:f:" + f.id;
  } else if (req.mode === "link") job.key = "tg:" + req.key;
  else job.key = "tg:q:" + normTitle(req.query);

  await settleTgJobs(env, now);
  const owner = await isOwnerGuid(env, ev.sender);
  if (job.orig !== "name") {
    const cached = await sendCached(env, ev.chat, ev.mid, job.key);
    if (cached === "sent") return;
    if (cached === "unknown") return say(UNKNOWN_NOTE());
  }
  if ((await pausedUntil(env)) > now) {
    if (await fallbackToSong(env, { orig: job.orig, query: job.query, file_id: job.file?.id, file_name: job.file?.name, file_size: job.file?.size, chat_id: ev.chat, reply_mid: ev.mid, sender: ev.sender })) return;
    return once("pause", note("⏸ موزیک‌یاب حرفه‌ای کمی استراحت می‌کند", "بعداً دوباره امتحان کن."));
  }

  // One atomic insert: all limits are checked in the same statement (the owner skips the limits).
  const today = dayStart(now);
  const groupCap = await groupDayCap(env);
  const inserted = await env.DB.prepare(
    "INSERT INTO tg_jobs (orig, mode, key, query, file_id, file_name, file_size, chat_id, reply_mid, sender, is_owner, created_at, queued_at) " +
    "SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ? WHERE NOT EXISTS (SELECT 1 FROM tg_jobs WHERE key = ? AND " + ACTIVE_SQL + ") AND (? = 1 OR (" +
    "(SELECT COUNT(*) FROM tg_jobs WHERE " + ACTIVE_SQL + ") < ? " +
    "AND (SELECT COUNT(*) FROM tg_jobs WHERE created_at >= ? AND is_owner = 0 AND " + COUNTED_SQL + ") < ? " +
    "AND (SELECT COUNT(*) FROM tg_jobs WHERE sender = ? AND created_at >= ? AND " + COUNTED_SQL + ") < ? " +
    "AND NOT EXISTS (SELECT 1 FROM tg_jobs WHERE sender = ? AND created_at > ? AND " + COUNTED_SQL + "))) RETURNING id")
    .bind(job.orig, job.orig, job.key, job.query, job.file?.id ?? null, job.file?.name ?? null, job.file?.size ?? 0, ev.chat, ev.mid, ev.sender, owner ? 1 : 0, now, now,
      job.key, owner ? 1 : 0, MAX_ACTIVE, today, groupCap, ev.sender, today, MEMBER_DAY, ev.sender, now - MEMBER_GAP_MS).first();
  if (!inserted) {
    const first = (sql, ...args) => env.DB.prepare(sql).bind(...args).first();
    if (await first("SELECT 1 AS x FROM tg_jobs WHERE key = ? AND " + ACTIVE_SQL, job.key)) return once("dup", note("⏳ همین درخواست در حال انجام است"));
    const mine = await first("SELECT COUNT(*) AS c, MAX(created_at) AS last FROM tg_jobs WHERE sender = ? AND created_at >= ? AND " + COUNTED_SQL, ev.sender, today);
    if (Number(mine?.c) >= MEMBER_DAY) return once("day", note("⏳ سهمیهٔ امروزت تمام شد", "روزی " + toFa(MEMBER_DAY) + " درخواست. فردا دوباره امتحان کن."));
    const recent = await first("SELECT MAX(created_at) AS last FROM tg_jobs WHERE sender = ? AND created_at > ? AND " + COUNTED_SQL, ev.sender, now - MEMBER_GAP_MS);
    if (recent?.last) return once("gap", note("⏳ کمی صبر کن", toFa(Math.max(1, Math.ceil((Number(recent.last) + MEMBER_GAP_MS - now) / 60000))) + " دقیقهٔ دیگر دوباره امتحان کن."));
    const total = await first("SELECT COUNT(*) AS c FROM tg_jobs WHERE created_at >= ? AND is_owner = 0 AND " + COUNTED_SQL, today);
    if (Number(total?.c) >= groupCap) return once("cap", note("⏳ سقف امروز گروه پر شده", "فردا دوباره امتحان کن."));
    return once("busy", note("⏳ صف شلوغ است", "چند دقیقهٔ دیگر دوباره امتحان کن."));
  }
  const row = { id: inserted.id, chat_id: ev.chat, reply_mid: ev.mid, status_mid: null };
  row.status_mid = await show(env, row, styled([["🎧 موزیک‌یاب حرفه‌ای", "b"], "⏳ در صف است… (چند دقیقه طول می‌کشد)"]));
  if (await dispatchTgWorkflow(env)) return;
  await env.DB.prepare("UPDATE tg_jobs SET status = 'failed', error = 'dispatch_failed', done_at = ? WHERE id = ? AND status = 'queued'").bind(Date.now(), row.id).run();
  await show(env, row, note("❌ شروع جست‌وجو ممکن نشد", "کمی بعد دوباره امتحان کن."));
}

// A number (or "بیشتر") replied to a list message.
async function handleChoice(env, ev, job, text) {
  const now = Date.now();
  if (job.sender !== ev.sender) return; // only the member who asked may choose
  if (Number(job.ask_at) < now - CHOOSE_MS) return void (await settleTgJobs(env, now));
  if ((await getState(env, "tg_enabled")) !== "true" || (await botStopped(env))) return;
  let choices = [];
  try { choices = JSON.parse(job.choices || "[]"); } catch { /* broken row: the range message below */ }
  const reply = (content) => rb(env, "sendMessage", { chat_id: ev.chat, reply_to_message_id: ev.mid, ...content });
  // One click wins: "sending" holds the list while the cache is checked and the progress line is written.
  const claim = async () => {
    const r = await env.DB.prepare("UPDATE tg_jobs SET status = 'sending', progress_at = ? WHERE id = ? AND status = 'choosing'").bind(now, job.id).run();
    return r.meta?.changes === 1;
  };
  const go = async (content, sql, ...args) => {
    await show(env, job, content);
    const r = await env.DB.prepare("UPDATE tg_jobs SET status = 'queued', queued_at = ?, " + sql + " WHERE id = ? AND status = 'sending'").bind(now, ...args, job.id).run();
    if (r.meta?.changes !== 1) return;
    await rb(env, "deleteMessage", { chat_id: ev.chat, message_id: ev.mid });
    if (await dispatchTgWorkflow(env)) return;
    await env.DB.prepare("UPDATE tg_jobs SET status = 'failed', error = 'dispatch_late', done_at = ? WHERE id = ? AND status = 'queued'").bind(Date.now(), job.id).run();
    await show(env, job, note("❌ شروع دانلود ممکن نشد", "کمی بعد دوباره امتحان کن."));
  };
  if (text === "بیشتر") {
    if (!job.has_more || Number(job.pages) >= MAX_PAGES) return void (await reply(note("❌ آهنگ بیشتری نیست", "یکی از عددهای همین لیست را ریپلای کن.")));
    if (await claim()) await go(styled(["⏳ آهنگ‌های بیشتر…"]), "mode = 'more', pages = pages + 1");
    return;
  }
  const n = Number(fromFa(text));
  if (!Number.isInteger(n) || n < 1 || n > choices.length) return void (await reply(note("❌ عدد باید بین ۱ تا " + toFa(choices.length) + " باشد")));
  const title = String(choices[n - 1]);
  const key = "tg:t:" + normTitle(title);
  if (!(await claim())) return;
  const cached = await sendCached(env, ev.chat, job.reply_mid, key);
  if (cached === "sent" || cached === "unknown") {
    await env.DB.prepare("UPDATE tg_jobs SET status = ?, done_at = ? WHERE id = ?").bind(cached === "sent" ? "done" : "uncertain", now, job.id).run();
    await rb(env, "deleteMessage", { chat_id: ev.chat, message_id: ev.mid });
    if (cached === "sent") await removeStatus(env, rb, job.chat_id, job.status_mid, "tg");
    else await show(env, job, UNKNOWN_NOTE());
    return;
  }
  await go(styled([["🎵 " + cleanTitle(title), "b"], "⏳ در حال گرفتن آهنگ…"]), "mode = 'pick', title = ?, key = ?", title, key);
}

export function cleanTitle(title) {
  return String(title).replace(/(?:https?:\/\/|www\.)\S+|t\.me\/\S+|@[A-Za-z0-9_]+/g, "").replace(/[\u0000-\u001f\u2028\u2029]+/g, " ").replace(/\s+/g, " ").trim().slice(0, 90) || "بدون نام";
}

// Returns true when the event was consumed; false lets "//", "/" and art see it.
export async function handleTgGroup(env, ctx, ev, file) {
  if (env.RUBIKA_TG_INTAKE === "off" || !env.DB || !env.RUBIKA_TOKEN) return false;
  const group = env.RUBIKA_ART_GROUP_ID || DEFAULT_GROUP;
  if (ev.kind !== "text" || !ev.mid || !ev.sender || ev.botAuthored || !ctEq(ev.chat, group)) return false;
  const text = strip(ev.text || "");
  const bg = (promise) => ctx.waitUntil(promise.catch((error) => logError(env, { source: "worker", feature: "tg", stage: "intake", error: error?.name, detail: error?.message })));
  const help = async (kind, content) => {
    if (await botStopped(env)) return; // a switched-off bot stays silent
    if (await firstSeen(env, "tg|help|" + kind + "|" + ev.chat + "|" + Math.floor(Date.now() / 60000))) await rb(env, "sendMessage", { chat_id: ev.chat, reply_to_message_id: ev.mid, ...content });
  };
  if (text === "/") { bg(help("dl", HELP_DL())); return false; } // the downloader keeps its own silent handling
  if (text === "//" && !ev.replyTo && !file?.id) { bg(help("song", HELP_SONG())); return true; }
  const cmd = parseTgOwnerCommand(text);
  if (cmd) {
    if (!(await isOwnerGuid(env, ev.sender))) return true;
    if (await firstSeen(env, "tg|cmd|" + ev.chat + "|" + ev.mid)) bg(runTgOwnerCommand(env, cmd).then((out) => rb(env, "sendMessage", { chat_id: ev.chat, text: out, reply_to_message_id: ev.mid })));
    return true;
  }
  if (ev.replyTo && /^(?:[0-9۰-۹٠-٩]{1,2}|بیشتر)$/.test(text)) {
    await ensureTgTables(env);
    const job = await env.DB.prepare("SELECT * FROM tg_jobs WHERE chat_id = ? AND status_mid = ? AND status = 'choosing'").bind(ev.chat, String(ev.replyTo)).first();
    if (!job) return false;
    if (await firstSeen(env, "tg|pick|" + ev.chat + "|" + ev.mid)) bg(handleChoice(env, ev, job, text));
    return true;
  }
  const req = parseTgRequest(ev.text);
  if (!req) return false;
  if (req.mode === "empty" && !ev.replyTo && !file?.id) { bg(help("tg", HELP_TG())); return true; }
  if (await firstSeen(env, "tg|req|" + ev.chat + "|" + ev.mid)) bg(processTgRequest(env, ev, file, req));
  return true;
}
