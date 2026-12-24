// Group media downloader, STEP 2: Worker intake. A member sends "/ <link>" in the Poppy group; this module
// validates it, applies the gates and limits, answers from the file_id cache at zero cost, or creates a job,
// replies with a status message and dispatches the GitHub Actions workflow media-download.yml (step 3 builds it).
// Only tiny operational rows live in D1 (jobs, cache of Rubika file_ids, per-member limit). No media is stored.
import { parseDownloadRequest, parseQualityAnswer, parseYesNo } from "./dl_links.js";
import { expirePendingQuestions } from "./dl_cron.js";
import { rubikaRoute } from "./rubika_base.js";
import { withStyle } from "./message_style.js";
import { logError, logRubikaFailure } from "./error_log.js";
import { removeStatus } from "./link_delivery.js";
import { describeUpload } from "./upload_mode.js";

const DEFAULT_GROUP = "g0HOrsP0541eac40b98b1ac48a542eac";
const WORKFLOW = "media-download.yml";
const LIMIT_MS = 10 * 60 * 1000;
const YT_LIMIT_MS = 30 * 60 * 1000;
const PENDING_MS = 3 * 60 * 1000;
export const PENDING_EXPIRED_TEXT = "⌛ این درخواست منقضی شد؛ اگر هنوز لازم داری دوباره بفرست.";
export const PENDING_REPLACED_TEXT = "↪️ این سؤال با درخواست جدیدت جایگزین شد.";
const WINDOW_MS = 30 * 60 * 1000;
const RUNNING_WINDOW_MS = 110 * 60 * 1000;
const SENDING_WINDOW_MS = 90 * 60 * 1000;
// queued, running and sending all count as active; every query below binds (now - WINDOW_MS, now - RUNNING_WINDOW_MS, now - SENDING_WINDOW_MS) in this order.
const ACTIVE_JOB_SQL = "((status = 'queued' AND created_at > ?) OR (status = 'running' AND claimed_at > ?) OR (status = 'sending' AND claimed_at > ?))";
export const UNCERTAIN_TEXT = "⚠️ نتیجهٔ ارسال نامعلوم است؛ اگر ویدیو نیامد، چند دقیقه بعد دوباره بفرست.";
const MAX_ACTIVE = 3;
const DEFAULT_DAILY_CAP = 40;
const KEEP_MS = 3 * 24 * 3600 * 1000;
const te = new TextEncoder();

const ERRORS = {
  invalid_link: "❌ لینک معتبر نیست.",
  unsupported_platform: "❌ فقط لینک اینستاگرام، تیک‌تاک و یوتیوب پشتیبانی می‌شود.",
  instagram_stories_unsupported: "❌ استوری و هایلایت اینستاگرام پشتیبانی نمی‌شود.",
  instagram_unsupported_type: "❌ این نوع لینک اینستاگرام پشتیبانی نمی‌شود؛ لینک پست، ریل یا IGTV بفرست.",
  tiktok_photo_unsupported: "❌ پست عکس تیک‌تاک پشتیبانی نمی‌شود؛ فقط ویدیو.",
  tiktok_unsupported_type: "❌ این نوع لینک تیک‌تاک پشتیبانی نمی‌شود؛ لینک ویدیو بفرست.",
  multiple_links: "❌ در هر پیام فقط یک لینک بفرست.",
  bad_quality: "❌ کیفیت یوتیوب فقط می‌تواند ۳۶۰، ۴۸۰ یا ۷۲۰ باشد؛ مثلاً: / لینک 720",
};
const faNum = (n) => String(n).replace(/[0-9]/g, (d) => "۰۱۲۳۴۵۶۷۸۹"[Number(d)]);

function safeEqual(a, b) {
  const x = te.encode(String(a ?? ""));
  const y = te.encode(String(b ?? ""));
  let d = x.length ^ y.length;
  const n = Math.max(x.length, y.length);
  for (let i = 0; i < n; i++) d |= (x[i] ?? 0) ^ (y[i] ?? 0);
  return d === 0;
}

// Never throws: returns { ok, data }.
export async function rb(env, method, payload) {
  const token = typeof env?.RUBIKA_TOKEN === "string" ? env.RUBIKA_TOKEN.trim() : "";
  if (!token) return { ok: false, data: null };
  let route;
  try {
    route = await rubikaRoute(env);
    const headers = { "content-type": "application/json", ...(route.secret ? { "x-relay-secret": route.secret } : {}) };
    const res = await fetch(route.base + "/" + token + "/" + method, {
      method: "POST", headers,
      body: JSON.stringify(withStyle(method, payload)), signal: AbortSignal.timeout(10000),
    });
    const data = await res.json().catch(() => null);
    const ok = res.ok && data && data.status === "OK";
    if (!ok) await logRubikaFailure(env, "dl", method, { route, res, data });
    return { ok, data };
  } catch (error) { await logRubikaFailure(env, "dl", method, { route, error }); return { ok: false, data: null }; }
}

let tablesReady = false;
export async function ensureDlTables(env) {
  if (tablesReady) return;
  await env.DB.batch([
    env.DB.prepare("CREATE TABLE IF NOT EXISTS dl_jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL, platform TEXT, canonical TEXT NOT NULL, needs_resolve INTEGER NOT NULL DEFAULT 0, chat_id TEXT NOT NULL, reply_mid TEXT NOT NULL, status_mid TEXT, sender TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'queued', error TEXT, file_id TEXT, tries INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL, claimed_at INTEGER, done_at INTEGER)"),
    env.DB.prepare("CREATE INDEX IF NOT EXISTS idx_dl_jobs_status ON dl_jobs(status, created_at)"),
    env.DB.prepare("CREATE TABLE IF NOT EXISTS dl_links (id INTEGER PRIMARY KEY AUTOINCREMENT, job_id INTEGER NOT NULL, remote_path TEXT NOT NULL, expires_at INTEGER NOT NULL, deleted_at INTEGER, kind TEXT NOT NULL DEFAULT 'dl')"),
    env.DB.prepare("CREATE INDEX IF NOT EXISTS idx_dl_links_expiry ON dl_links(deleted_at, expires_at)"),
    env.DB.prepare("CREATE TABLE IF NOT EXISTS dl_cache (key TEXT PRIMARY KEY, file_id TEXT NOT NULL, created_at INTEGER NOT NULL)"),
    env.DB.prepare("CREATE INDEX IF NOT EXISTS idx_dl_cache_created ON dl_cache(created_at)"),
    env.DB.prepare("CREATE TABLE IF NOT EXISTS dl_members (user_guid TEXT PRIMARY KEY, last_at INTEGER NOT NULL)"),
    env.DB.prepare("CREATE TABLE IF NOT EXISTS dl_pending (chat_id TEXT NOT NULL, sender TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'quality', key TEXT NOT NULL, platform TEXT, canonical TEXT NOT NULL, needs_resolve INTEGER NOT NULL DEFAULT 0, req_mid TEXT NOT NULL, ask_mid TEXT, created_at INTEGER NOT NULL, PRIMARY KEY (chat_id, sender))"),
    env.DB.prepare("CREATE TABLE IF NOT EXISTS art_group_msgs (chat_id TEXT NOT NULL, message_id TEXT NOT NULL, sender TEXT NOT NULL, created_at INTEGER NOT NULL, PRIMARY KEY (chat_id, message_id))"),
  ]);
  try { await env.DB.prepare("ALTER TABLE dl_links ADD COLUMN kind TEXT NOT NULL DEFAULT 'dl'").run(); } catch { /* the column already exists */ }
  tablesReady = true;
}
export function resetDlTablesFlagForTests() { tablesReady = false; }

const getState = async (env, key) => (await env.DB.prepare("SELECT value FROM panel_state WHERE key = ?").bind(key).first())?.value ?? "";
const setState = (env, key, value) => env.DB.prepare("INSERT INTO panel_state(key,value,updated_at) VALUES(?,?,datetime('now')) ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at").bind(key, String(value)).run();
async function firstSeen(env, key) {
  const r = await env.DB.prepare("INSERT OR IGNORE INTO panel_events(event_key) VALUES(?)").bind(key).run();
  return r.meta?.changes === 1;
}

// ---------- owner command: /دانلود روشن | خاموش | وضعیت   (also /dl on|off|status)
export function parseDlOwnerCommand(text) {
  const m = /^\/(?:دانلود|dl)(?:\s+(\S+))?\s*$/i.exec(String(text || "").trim());
  if (!m) return null;
  const arg = (m[1] || "وضعیت").toLowerCase();
  if (["روشن", "on"].includes(arg)) return { action: "on" };
  if (["خاموش", "off"].includes(arg)) return { action: "off" };
  if (["وضعیت", "status"].includes(arg)) return { action: "status" };
  return null;
}

export async function runDlOwnerCommand(env, cmd) {
  await ensureDlTables(env);
  if (cmd.action === "on" || cmd.action === "off") await setState(env, "dl_enabled", cmd.action === "on" ? "true" : "false");
  const on = (await getState(env, "dl_enabled")) === "true";
  const off = (await getState(env, "bot_off")) === "true" || (await getState(env, "publishing_paused")) === "true";
  const day = new Date().toISOString().slice(0, 10) + "T00:00:00.000Z";
  const count = async (sql, ...args) => Number((await env.DB.prepare(sql).bind(...args).first())?.c || 0);
  const today = await count("SELECT COUNT(*) AS c FROM dl_jobs WHERE created_at >= ?", Date.parse(day));
  const activeNow = Date.now();
  const active = await count("SELECT COUNT(*) AS c FROM dl_jobs WHERE " + ACTIVE_JOB_SQL, activeNow - WINDOW_MS, activeNow - RUNNING_WINDOW_MS, activeNow - SENDING_WINDOW_MS);
  const cached = await count("SELECT COUNT(*) AS c FROM dl_cache");
  return [
    "📥 دانلودر گروه: " + (on ? "✅ روشن" : "⛔ خاموش"),
    off ? "⚠️ ربات خاموش است یا انتشار متوقف شده؛ تا برداشتن آن، دانلود انجام نمی‌شود." : null,
    "• امروز: " + faNum(today) + " از سقف " + faNum(dailyCap(env)) + " | در جریان: " + faNum(active) + " | کش: " + faNum(cached),
    await describeUpload(env, "dl"),
    "• محدودیت: هر عضو هر ۱۰ دقیقه یک دانلود، یوتیوب هر ۳۰ دقیقه یک بار (مالک معاف)",
    "• دستورها: /دانلود روشن — /دانلود خاموش — /دانلود وضعیت",
  ].filter(Boolean).join("\n");
}

function dailyCap(env) {
  const n = Number(env.RUBIKA_DL_DAILY_CAP);
  return Number.isInteger(n) && n >= 1 && n <= 200 ? n : DEFAULT_DAILY_CAP;
}

// ---------- GitHub Actions dispatch (same token/endpoint pattern as dispatchMobXWorkflow in owner_panel.js)
export async function dispatchDlWorkflow(env) {
  const token = typeof env?.GITHUB_DISPATCH_TOKEN === "string" ? env.GITHUB_DISPATCH_TOKEN.trim() : "";
  if (!token) return { ok: false, error: "github_dispatch_not_configured" };
  const endpoint = "https://api.github.com/repos/hosseinasgari898989-dev/rubika-agent/actions/workflows/" + WORKFLOW + "/dispatches";
  let error = "github_dispatch_network";
  for (let attempt = 1; attempt <= 2; attempt += 1) {
    try {
      const res = await fetch(endpoint, {
        method: "POST",
        headers: {
          "User-Agent": "rubika-agent-worker", Accept: "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
          Authorization: "Bearer " + token, "Content-Type": "application/json",
        },
        body: JSON.stringify({ ref: "main" }),
        signal: AbortSignal.timeout(4000),
      });
      if (res.ok) return { ok: true };
      const status = Number(res.status) || 0;
      error = "github_dispatch_http_" + (status || "unknown");
      if (status !== 429 && status < 500) break;
    } catch (e) {
      error = e && (e.name === "TimeoutError" || e.name === "AbortError") ? "github_dispatch_timeout" : "github_dispatch_network";
    }
    if (attempt < 2) await new Promise((resolve) => setTimeout(resolve, 150));
  }
  return { ok: false, error };
}

async function remember(env, ev) {
  await env.DB.prepare("INSERT OR REPLACE INTO art_group_msgs (chat_id, message_id, sender, created_at) VALUES (?, ?, ?, ?)").bind(ev.chat, ev.mid, ev.sender, Date.now()).run();
}

async function expireStale(env, now) {
  const rows = (await env.DB.prepare("UPDATE dl_jobs SET status = 'expired', done_at = ? WHERE (status = 'queued' AND created_at < ?) OR (status = 'running' AND claimed_at < ?) RETURNING chat_id, status_mid")
    .bind(now, now - WINDOW_MS, now - RUNNING_WINDOW_MS).all()).results || [];
  for (const r of rows.slice(0, 5)) {
    if (r.status_mid) await rb(env, "editMessageText", { chat_id: r.chat_id, message_id: r.status_mid, text: "❌ زمان آماده‌سازی تمام شد؛ دوباره امتحان کن." });
  }
  if (Math.random() < 0.02) {
    await env.DB.prepare("DELETE FROM dl_jobs WHERE done_at IS NOT NULL AND done_at < ?").bind(now - 7 * 24 * 3600 * 1000).run();
    await env.DB.prepare("DELETE FROM art_group_msgs WHERE created_at < ?").bind(now - KEEP_MS).run();
    await env.DB.prepare("DELETE FROM dl_pending WHERE created_at < ?").bind(now - KEEP_MS).run();
  }
}

// A job stuck in "sending" (the runner died after posting started) becomes "uncertain": never re-sent automatically.
// Called from /api/dl/next and from the Worker cron. Returns how many jobs were settled.
export async function settleStuckSending(env, now = Date.now()) {
  if (!env || !env.DB) return 0;
  await ensureDlTables(env);
  const rows = (await env.DB.prepare("UPDATE dl_jobs SET status = 'uncertain', done_at = ? WHERE status = 'sending' AND claimed_at < ? RETURNING chat_id, status_mid, reply_mid")
    .bind(now, now - SENDING_WINDOW_MS).all()).results || [];
  for (const row of rows.slice(0, 3)) {
    if (row.status_mid) await rb(env, "editMessageText", { chat_id: row.chat_id, message_id: row.status_mid, text: UNCERTAIN_TEXT });
    else if (row.reply_mid) await rb(env, "sendMessage", { chat_id: row.chat_id, text: UNCERTAIN_TEXT, reply_to_message_id: row.reply_mid });
  }
  return rows.length;
}

async function processRequest(env, ev, req, isOwner, opts = {}) {
  await ensureDlTables(env);
  const reply = (text) => (opts.statusMid
    ? rb(env, "editMessageText", { chat_id: ev.chat, message_id: String(opts.statusMid), text })
    : rb(env, "sendMessage", { chat_id: ev.chat, text, reply_to_message_id: ev.mid }));
  const throttled = async (bucket, text) => { if (opts.alongsideSong) return; if (opts.statusMid || await firstSeen(env, bucket)) await reply(text); };
  const now = Date.now();
  const minute = Math.floor(now / 60000);
  // Gates (fail-closed: a D1 error throws and nothing happens).
  if ((await getState(env, "dl_enabled")) !== "true") { await throttled("dloff|" + ev.chat + "|" + Math.floor(now / 600000), "📥 دانلودر گروه فعلاً غیرفعال است."); return; }
  if ((await getState(env, "bot_off")) === "true" || (await getState(env, "publishing_paused")) === "true") {
    await throttled("dlpause|" + ev.chat + "|" + Math.floor(now / 600000), "⛔ ربات فعلاً متوقف است؛ دانلود انجام نمی‌شود.");
    return;
  }
  if (!req.ok) { await throttled("dlerr|" + ev.sender + "|" + minute, ERRORS[req.reason] || ERRORS.invalid_link); return; }
  await expireStale(env, now);
  const isYt = req.platform === "youtube";
  const jobKey = isYt ? req.key + ":" + (req.quality || 480) : req.key;
  const limitUser = isYt ? "yt|" + ev.sender : ev.sender;
  const limitMs = isYt ? YT_LIMIT_MS : LIMIT_MS;
  const skipLimit = Boolean(opts.alongsideSong) && !isYt; // the song request already paid the member's cooldown; YouTube keeps its own 30-minute limit
  // Per-member limit: 1 download per 10 minutes, YouTube 1 per 30 minutes with its own counter (owner exempt). The UPSERT is atomic.
  if (!isOwner && !skipLimit) {
    const got = await env.DB.prepare("INSERT INTO dl_members(user_guid, last_at) VALUES(?, ?) ON CONFLICT(user_guid) DO UPDATE SET last_at = excluded.last_at WHERE dl_members.last_at <= ? RETURNING last_at")
      .bind(limitUser, now, now - limitMs).first();
    if (!got) {
      const row = await env.DB.prepare("SELECT last_at FROM dl_members WHERE user_guid = ?").bind(limitUser).first();
      const mins = Math.max(1, Math.ceil((Number(row?.last_at || now) + limitMs - now) / 60000));
      await throttled("dlwait|" + limitUser + "|" + minute, "⏳ هر عضو هر " + faNum(isYt ? 30 : 10) + " دقیقه یک دانلود" + (isYt ? " یوتیوب" : "") + " می‌تواند بگیرد؛ " + faNum(mins) + " دقیقهٔ دیگر دوباره امتحان کن.");
      return;
    }
  }
  const refund = async () => { if (!isOwner && !skipLimit) await env.DB.prepare("UPDATE dl_members SET last_at = 0 WHERE user_guid = ?").bind(limitUser).run(); };
  // Cache: the video was already uploaded to Rubika once, so resending its file_id costs nothing.
  const hit = await env.DB.prepare("SELECT file_id FROM dl_cache WHERE key = ?").bind(jobKey).first();
  if (hit) {
    const sent = await rb(env, "sendFile", { chat_id: ev.chat, file_id: hit.file_id, reply_to_message_id: ev.mid });
    if (sent.ok) { await removeStatus(env, rb, ev.chat, opts.statusMid, "dl"); return; }
    await env.DB.prepare("DELETE FROM dl_cache WHERE key = ?").bind(jobKey).run(); // stale file_id: fall through to a fresh download
  }
  const dup = await env.DB.prepare("SELECT id FROM dl_jobs WHERE key = ? AND " + ACTIVE_JOB_SQL).bind(jobKey, now - WINDOW_MS, now - RUNNING_WINDOW_MS, now - SENDING_WINDOW_MS).first();
  if (dup) { await refund(); await throttled("dldup|" + jobKey + "|" + minute, "⏳ این لینک همین حالا در حال آماده‌سازی است؛ چند دقیقهٔ دیگر دوباره بفرست."); return; }
  const active = Number((await env.DB.prepare("SELECT COUNT(*) AS c FROM dl_jobs WHERE " + ACTIVE_JOB_SQL).bind(now - WINDOW_MS, now - RUNNING_WINDOW_MS, now - SENDING_WINDOW_MS).first())?.c || 0);
  if (active >= MAX_ACTIVE) { await refund(); await throttled("dlbusy|" + ev.chat + "|" + minute, "⏳ الان چند دانلود در جریان است؛ چند دقیقهٔ دیگر دوباره امتحان کن."); return; }
  const dayStart = Date.parse(new Date(now).toISOString().slice(0, 10) + "T00:00:00.000Z");
  const today = Number((await env.DB.prepare("SELECT COUNT(*) AS c FROM dl_jobs WHERE created_at >= ?").bind(dayStart).first())?.c || 0);
  if (today >= dailyCap(env)) { await refund(); await throttled("dlcap|" + ev.chat + "|" + Math.floor(now / 3600000), "📥 سقف دانلود امروز پر شده؛ فردا دوباره امتحان کن."); return; }
  const job = await env.DB.prepare("INSERT INTO dl_jobs (key, platform, canonical, needs_resolve, chat_id, reply_mid, sender, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'queued', ?) RETURNING id")
    .bind(jobKey, req.platform, req.canonical, req.needsResolve ? 1 : 0, ev.chat, ev.mid, ev.sender, now).first();
  if (!job) { await refund(); return; }
  const progressText = opts.alongsideSong ? "🎬 ویدیو هم در حال آماده‌سازی است…" : "⏳ در حال آماده‌سازی… (چند دقیقه طول می‌کشد)";
  let statusMid = "";
  if (opts.statusMid) { await reply(progressText); statusMid = String(opts.statusMid); }
  else if (!opts.silentStatus) {
    const status = await reply(progressText);
    const mid = status.ok ? status.data?.data?.message_id : null;
    statusMid = typeof mid === "string" || typeof mid === "number" ? String(mid) : "";
    // Sent but without an id: it can never be removed later, so record it.
    if (status.ok && !statusMid) await logError(env, { source: "worker", feature: "dl", stage: "status_mid_missing", job_id: job.id });
  }
  if (statusMid) await env.DB.prepare("UPDATE dl_jobs SET status_mid = ? WHERE id = ?").bind(statusMid, job.id).run();
  const dispatched = await dispatchDlWorkflow(env);
  if (dispatched.ok) return;
  await env.DB.prepare("UPDATE dl_jobs SET status = 'failed', error = ?, done_at = ? WHERE id = ? AND status = 'queued'").bind(dispatched.error, Date.now(), job.id).run();
  await refund();
  if (statusMid) await rb(env, "editMessageText", { chat_id: ev.chat, message_id: statusMid, text: "❌ شروع دانلود ممکن نشد؛ کمی بعد دوباره امتحان کن." });
  const ownerChat = (await env.DB.prepare("SELECT chat_id FROM panel_owner WHERE id = 1").first())?.chat_id || null;
  if (ownerChat && (await firstSeen(env, "dldispfail|" + Math.floor(now / 3600000)))) {
    await rb(env, "sendMessage", { chat_id: ownerChat, text: "⚠️ دانلودر: اجرای workflow شروع نشد (" + dispatched.error + "). اگر media-download.yml هنوز ساخته نشده، طبیعی است." });
  }
}

// Used by the "//" song request: sends the video of the same link, silently (no refusal messages) when the downloader is off, limited, busy or capped.
export async function sendVideoAlongsideSong(env, ev, req, isOwner) {
  if (env.RUBIKA_DL_INTAKE === "off" || !env.DB || !env.RUBIKA_TOKEN) return;
  await processRequest(env, ev, { ...req, ok: true, request: true }, Boolean(isOwner), { alongsideSong: true, silentStatus: true });
}

// ---------- Questions to the member (YouTube quality, "send the video too?"). ONE message: the question is edited into the status, never a second message.
// Only the member who triggered a question can answer it; a reply to any other message is ignored.
export async function savePending(env, ev, kind, req, askMid) {
  // One open question per member (primary key chat_id + sender): close the older question message before the new row replaces it.
  const older = await env.DB.prepare("DELETE FROM dl_pending WHERE chat_id = ? AND sender = ? RETURNING ask_mid").bind(ev.chat, ev.sender).first();
  if (older && older.ask_mid && String(older.ask_mid) !== String(askMid)) {
    try { await rb(env, "editMessageText", { chat_id: ev.chat, message_id: String(older.ask_mid), text: PENDING_REPLACED_TEXT }); } catch {}
  }
  await env.DB.prepare("INSERT OR REPLACE INTO dl_pending (chat_id, sender, kind, key, platform, canonical, needs_resolve, req_mid, ask_mid, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)")
    .bind(ev.chat, ev.sender, kind, req.key, req.platform, req.canonical, req.needsResolve ? 1 : 0, ev.mid, askMid, Date.now()).run();
}

export async function takePendingAnswer(env, ev, kind, now = Date.now()) {
  await ensureDlTables(env);
  const row = await env.DB.prepare("SELECT ask_mid, chat_id, created_at FROM dl_pending WHERE chat_id = ? AND sender = ? AND kind = ?").bind(ev.chat, ev.sender, kind).first();
  if (!row) return null;
  if (Number(row.created_at) <= now - PENDING_MS) {
    const expired = await env.DB.prepare("DELETE FROM dl_pending WHERE chat_id = ? AND sender = ? AND kind = ? AND ask_mid IS ? AND created_at = ? RETURNING chat_id, ask_mid")
      .bind(ev.chat, ev.sender, kind, row.ask_mid, row.created_at).first();
    if (expired?.ask_mid) {
      try {
        await rb(env, "editMessageText", { chat_id: expired.chat_id, message_id: expired.ask_mid, text: PENDING_EXPIRED_TEXT });
      } catch {}
    }
    return null;
  }
  if (!ev.replyTo || String(ev.replyTo) !== String(row.ask_mid)) return null; // only a reply to the question itself is an answer
  return env.DB.prepare("DELETE FROM dl_pending WHERE chat_id = ? AND sender = ? AND kind = ? RETURNING key, platform, canonical, needs_resolve, req_mid, ask_mid").bind(ev.chat, ev.sender, kind).first();
}

export async function sendQuestion(env, ev, text) {
  const ask = await rb(env, "sendMessage", { chat_id: ev.chat, text, reply_to_message_id: ev.mid });
  return ask.ok && ask.data && ask.data.data && typeof ask.data.data.message_id === "string" ? ask.data.data.message_id : "";
}

// True when a video could be downloaded for this member right now (downloader on, bot running, YouTube cooldown free).
export async function videoPossible(env, ev, req, isOwner) {
  await ensureDlTables(env);
  if (env.RUBIKA_DL_INTAKE === "off" || (await getState(env, "dl_enabled")) !== "true") return false;
  if ((await getState(env, "bot_off")) === "true" || (await getState(env, "publishing_paused")) === "true") return false;
  if (!isOwner && req.platform === "youtube") {
    const row = await env.DB.prepare("SELECT last_at FROM dl_members WHERE user_guid = ?").bind("yt|" + ev.sender).first();
    if (row && Number(row.last_at) > Date.now() - YT_LIMIT_MS) return false;
  }
  return true;
}

async function askQuality(env, ev, req, isOwner) {
  await ensureDlTables(env);
  void expirePendingQuestions(env).catch(() => {});
  if (!(await videoPossible(env, ev, req, isOwner))) return processRequest(env, ev, { ...req, quality: 480 }, isOwner); // shows the right refusal
  const askMid = await sendQuestion(env, ev, "🎞 کیفیت ویدیو را بنویس (فقط عدد): ۳۶۰ یا ۴۸۰ یا ۷۲۰\nروی همین پیام ریپلای کن.\n⏱ تا ۳ دقیقه فرصت داری.");
  if (!askMid) return processRequest(env, ev, { ...req, quality: 480 }, isOwner);
  await savePending(env, ev, "quality", req, askMid);
}

async function finishPending(env, ev, pending, quality) {
  const ownerGuid = await getState(env, "owner_user_guid");
  const isOwner = Boolean(ownerGuid) && safeEqual(ownerGuid, ev.sender);
  await rb(env, "deleteMessage", { chat_id: ev.chat, message_id: ev.mid }); // the member's answer
  const req = { request: true, ok: true, platform: pending.platform, key: pending.key, canonical: pending.canonical, needsResolve: Boolean(pending.needs_resolve), quality };
  await processRequest(env, { ...ev, mid: pending.req_mid }, req, isOwner, { statusMid: pending.ask_mid });
}

export const LOWER_QUALITY_CANCEL_TEXT = "❌ دانلود لغو شد.";

export function lowerQualityQuestionText(currentQuality, lowerQuality) {
  return "⚠️ حجم این ویدیو در کیفیت " + faNum(currentQuality) + " بیش از حد مجاز دانلود است (حداکثر ۳ گیگابایت).\nمی‌خواهی با کیفیت پایین‌تر (" + faNum(lowerQuality) + ") دانلود کنم؟\nروی همین پیام ریپلای کن: بله یا نه\n⏱ تا ۳ دقیقه فرصت داری.";
}

// A YouTube job whose file is above the size cap: the status message becomes a question and the member answers بله / نه.
export async function askLowerQuality(env, row) {
  const m = /^(yt:[A-Za-z0-9_-]{11}):(480|720)$/.exec(String(row.key || ""));
  if (!m) return false;
  const lower = m[2] === "720" ? 480 : 360;
  const text = lowerQualityQuestionText(m[2], lower);
  let askMid = "";
  if (row.status_mid) {
    const edited = await rb(env, "editMessageText", { chat_id: row.chat_id, message_id: String(row.status_mid), text });
    if (edited.ok) askMid = String(row.status_mid);
  }
  if (!askMid) askMid = await sendQuestion(env, { chat: row.chat_id, mid: row.reply_mid }, text);
  if (!askMid) return false;
  await savePending(env, { chat: row.chat_id, sender: row.sender, mid: row.reply_mid }, "lowerquality",
    { key: m[1] + ":" + lower, platform: "youtube", canonical: row.canonical, needsResolve: false }, askMid);
  return true;
}

async function finishLower(env, ev, pending, yes) {
  await rb(env, "deleteMessage", { chat_id: ev.chat, message_id: String(ev.mid) }); // the member's answer
  if (!yes) {
    if (pending.ask_mid) await rb(env, "editMessageText", { chat_id: ev.chat, message_id: String(pending.ask_mid), text: LOWER_QUALITY_CANCEL_TEXT });
    return;
  }
  const m = /^(yt:[A-Za-z0-9_-]{11}):(360|480)$/.exec(String(pending.key));
  if (!m) return;
  const ownerGuid = await getState(env, "owner_user_guid");
  const isOwner = Boolean(ownerGuid) && safeEqual(ownerGuid, ev.sender);
  const req = { request: true, ok: true, platform: "youtube", key: m[1], canonical: pending.canonical, needsResolve: false, quality: Number(m[2]) };
  await processRequest(env, { ...ev, mid: pending.req_mid }, req, isOwner, { statusMid: pending.ask_mid });
}

// Returns true when the event was consumed (a downloader request or an owner command); false lets art see it.
export async function handleDlGroup(env, ctx, ev) {
  if (env.RUBIKA_DL_INTAKE === "off" || !env.DB || !env.RUBIKA_TOKEN) return false;
  const group = env.RUBIKA_ART_GROUP_ID || DEFAULT_GROUP;
  if (ev.kind !== "text" || !ev.mid || !ev.sender || !safeEqual(ev.chat, group)) return false;
  const text = String(ev.text || "").trim();
  if (!text.startsWith("/")) {
    const yes = parseYesNo(text);
    if (yes !== null) {
      await ensureDlTables(env);
      const pendingLower = await takePendingAnswer(env, ev, "lowerquality");
      if (!pendingLower) return false;
      ctx.waitUntil(finishLower(env, ev, pendingLower, yes).catch(() => {}));
      return true;
    }
    const answer = parseQualityAnswer(text);
    if (answer === null) return false;
    await ensureDlTables(env);
    const pending = await takePendingAnswer(env, ev, "quality");
    if (!pending) return false;
    ctx.waitUntil(finishPending(env, ev, pending, answer).catch(() => {}));
    return true;
  }
  const ownerCmd = parseDlOwnerCommand(text);
  const requestShape = text === "/" || /^\/\s/.test(text);
  if (!ownerCmd && !requestShape) return false;
  await ensureDlTables(env);
  const ownerGuid = await getState(env, "owner_user_guid");
  const isOwner = Boolean(ownerGuid) && safeEqual(ownerGuid, ev.sender);
  if (ownerCmd) {
    if (!isOwner) return false;
    if (await firstSeen(env, "dlcmd|" + ev.chat + "|" + ev.mid)) {
      ctx.waitUntil(runDlOwnerCommand(env, ownerCmd)
        .then((out) => rb(env, "sendMessage", { chat_id: ev.chat, text: out, reply_to_message_id: ev.mid }))
        .catch(() => {}));
    }
    return true;
  }
  const req = parseDownloadRequest(text);
  if (!req.request) return false;
  ctx.waitUntil(remember(env, ev).catch(() => {}));
  if (req.silent) return true;
  if (!(await firstSeen(env, "dl|" + ev.chat + "|" + ev.mid))) return true;
  if (req.ok && req.platform === "youtube" && req.qualityDefault) {
    ctx.waitUntil(askQuality(env, ev, req, isOwner).catch(() => {}));
    return true;
  }
  ctx.waitUntil(processRequest(env, ev, req, isOwner).catch(() => {}));
  return true;
}
