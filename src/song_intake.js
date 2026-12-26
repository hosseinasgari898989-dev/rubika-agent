import { parseSongRequest } from "./song_links.js";
import { ensureDlTables, sendVideoAlongsideSong, takePendingAnswer, savePending, sendQuestion, videoPossible } from "./dl_intake.js";
import { parseQualityAnswer, parseYesNo } from "./dl_links.js";
import { expirePendingQuestions } from "./dl_cron.js";
import { rubikaRoute } from "./rubika_base.js";
import { withStyle, songCaption } from "./message_style.js";
import { logRubikaFailure } from "./error_log.js";
import { describeUpload } from "./upload_mode.js";
import { tgStats } from "./tg_intake.js";

const DEFAULT_GROUP = "g0HOrsP0541eac40b98b1ac48a542eac";
const MAX_FILE = 50 * 1024 * 1024;
const MIN = 60000;
const LIMIT_MS = 10 * MIN;
const STALE_MS = 30 * MIN;
const RUN_STALE_MS = 40 * MIN;
const MAX_ACTIVE = 3;
const ACTIVE = "('queued','running','sending')";
const DIGITS = "۰۱۲۳۴۵۶۷۸۹";
// "Today" = from UTC midnight (03:30 Tehran time), same as the downloader; not a rolling 24 hours.
const dayStart = (now) => Date.parse(new Date(now).toISOString().slice(0, 10) + "T00:00:00.000Z");

export const UNCERTAIN_TEXT = "⚠️ نتیجهٔ ارسال نامعلوم است؛ اگر آهنگ نیامد، چند دقیقه بعد دوباره بفرست.";
export const FAIL_TEXT = "❌ انجام نشد؛ کمی بعد دوباره امتحان کن.";
const QUALITY_TEXT = "🎞 کیفیت ویدیو؟\n۳۶۰ ┃ ۴۸۰ ┃ ۷۲۰\nروی همین پیام فقط عدد را ریپلای کن\n⏱ ۳ دقیقه فرصت داری";

export const toFa = (n) => String(n).replace(/\d/g, (d) => DIGITS[d]);

export function ctEq(a, b) {
  a = String(a ?? "");
  b = String(b ?? "");
  let d = a.length ^ b.length;
  const n = Math.max(a.length, b.length);
  for (let i = 0; i < n; i++) d |= (a.charCodeAt(i) || 0) ^ (b.charCodeAt(i) || 0);
  return d === 0;
}

export async function rb(env, method, payload) {
  let route;
  try {
    route = await rubikaRoute(env);
    const headers = { "content-type": "application/json", ...(route.secret ? { "x-relay-secret": route.secret } : {}) };
    const res = await fetch(route.base + "/" + env.RUBIKA_TOKEN + "/" + method, {
      method: "POST",
      headers,
      body: JSON.stringify(withStyle(method, payload)),
      signal: AbortSignal.timeout(10000),
    });
    const data = await res.json().catch(() => null);
    const ok = !!(res.ok && data && data.status === "OK");
    if (!ok) await logRubikaFailure(env, "song", method, { route, res, data });
    return { ok, data };
  } catch (error) {
    await logRubikaFailure(env, "song", method, { route, error });
    return { ok: false, data: null };
  }
}

export async function editStatus(env, chat, mid, text) {
  if (!mid) return;
  await rb(env, "editMessageText", { chat_id: chat, message_id: String(mid), text });
}

let ready = false;
export function resetSongTablesForTests() { ready = false; }

export async function ensureSongTables(env) {
  if (!ready) {
    const p = (s) => env.DB.prepare(s);
    await env.DB.batch([
      p("CREATE TABLE IF NOT EXISTS song_jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL, kind TEXT NOT NULL, url TEXT, needs_resolve INTEGER NOT NULL DEFAULT 0, file_id TEXT, file_name TEXT, file_size INTEGER, chat_id TEXT NOT NULL, reply_mid TEXT NOT NULL, status_mid TEXT, sender TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'queued', error TEXT, out_file_id TEXT, caption TEXT, steps TEXT, progress_at INTEGER NOT NULL DEFAULT 0, tries INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL, claimed_at INTEGER, done_at INTEGER)"),
      p("CREATE TABLE IF NOT EXISTS song_cache (key TEXT PRIMARY KEY, file_id TEXT NOT NULL, caption TEXT, created_at INTEGER NOT NULL)"),
      p("CREATE INDEX IF NOT EXISTS song_cache_created ON song_cache(created_at)"),
      p("CREATE TABLE IF NOT EXISTS song_members (user_guid TEXT PRIMARY KEY, last_at INTEGER NOT NULL)"),
      p("CREATE TABLE IF NOT EXISTS song_msgs (chat_id TEXT NOT NULL, message_id TEXT NOT NULL, file_id TEXT NOT NULL, file_name TEXT, size INTEGER, created_at INTEGER NOT NULL, PRIMARY KEY(chat_id,message_id))"),
      p("CREATE INDEX IF NOT EXISTS song_jobs_status ON song_jobs(status, id)"),
    ]);
    ready = true;
  }
  if (Math.random() < 0.02) await housekeeping(env);
}

async function housekeeping(env) {
  const now = Date.now();
  const jobs = [
    ["DELETE FROM song_msgs WHERE created_at < ?", now - 3 * 86400000],
    ["DELETE FROM song_jobs WHERE status IN ('done','failed','uncertain') AND created_at < ?", now - 7 * 86400000],
  ];
  for (const [sql, arg] of jobs) {
    try { await env.DB.prepare(sql).bind(arg).run(); } catch { /* best effort */ }
  }
  try {
    await env.DB.prepare("DELETE FROM panel_events WHERE event_key LIKE 'song|%' AND created_at < datetime('now','-3 days')").run();
  } catch { /* best effort */ }
}

async function getState(env, key) {
  const r = await env.DB.prepare("SELECT value FROM panel_state WHERE key=?").bind(key).first();
  return r ? r.value : null;
}

async function setState(env, key, value) {
  await env.DB.prepare("INSERT INTO panel_state(key,value,updated_at) VALUES(?,?,datetime('now')) ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at").bind(key, value).run();
}

async function firstSeen(env, key) {
  try {
    const r = await env.DB.prepare("INSERT OR IGNORE INTO panel_events(event_key) VALUES(?)").bind(key).run();
    return r.meta.changes === 1;
  } catch {
    return false; // fail closed: treat as already seen
  }
}

const truthy = (v) => v === "true" || v === "1";

function dailyCap(env) {
  const v = String(env.RUBIKA_SONG_DAILY_CAP ?? "").trim();
  const n = /^\d{1,4}$/.test(v) ? parseInt(v, 10) : NaN;
  return n >= 1 && n <= 200 ? n : 40;
}

async function effectiveCap(env) {
  const v = String((await getState(env, "song_daily_cap")) ?? "").trim();
  const n = /^\d{1,3}$/.test(v) ? parseInt(v, 10) : NaN;
  return n >= 1 && n <= 200 ? n : dailyCap(env);
}

export function parseSongOwnerCommand(text) {
  if (typeof text !== "string") return null;
  const t = text.replace(/[\u200c\u200e\u200f]/g, "").replace(/ي/g, "ی").replace(/ك/g, "ک").trim().toLowerCase();
  if (/^\/(?:ابزارها|tools)$/.test(t)) return { action: "tools" };
  const cap = /^\/(?:آهنگ|song)\s+(?:سقف|cap)\s+([0-9۰-۹]{1,3})$/.exec(t);
  if (cap) {
    const n = parseInt(cap[1].replace(/[۰-۹]/g, (d) => String(DIGITS.indexOf(d))), 10);
    return n >= 1 && n <= 200 ? { action: "cap", n } : null;
  }
  const m = /^\/(?:آهنگ|song)\s+(روشن|خاموش|وضعیت|on|off|status)$/.exec(t);
  if (!m) return null;
  const a = m[1];
  return { action: a === "روشن" || a === "on" ? "on" : a === "خاموش" || a === "off" ? "off" : "status" };
}

export async function runSongOwnerCommand(env, cmd) {
  await ensureSongTables(env);
  if (cmd && cmd.action === "on") await setState(env, "song_enabled", "true");
  else if (cmd && cmd.action === "off") await setState(env, "song_enabled", "false");
  else if (cmd && cmd.action === "cap") await setState(env, "song_daily_cap", String(cmd.n));
  const now = Date.now();
  const one = async (sql, ...args) => Number(((await env.DB.prepare(sql).bind(...args).first()) || {}).n || 0);
  const today = await one("SELECT COUNT(*) AS n FROM song_jobs WHERE created_at >= ? AND COALESCE(error,'') != 'dispatch_failed'", dayStart(now));
  const active = await one(`SELECT COUNT(*) AS n FROM song_jobs WHERE status IN ${ACTIVE}`);
  const cache = await one("SELECT COUNT(*) AS n FROM song_cache");
  const on = (await getState(env, "song_enabled")) === "true";
  if (cmd && cmd.action === "tools") {
    const dl = (await getState(env, "dl_enabled")) === "true";
    const paused = truthy(await getState(env, "bot_off")) || truthy(await getState(env, "publishing_paused"));
    const tg = await tgStats(env, now);
    return [
      "🧰 ابزارهای گروه",
      "🎵 تشخیص آهنگ: " + (on ? "روشن ✅" : "خاموش ⛔") + " | امروز " + toFa(today) + " از " + toFa(await effectiveCap(env)) + " | فعال " + toFa(active),
      "🎧 موزیک‌یاب حرفه‌ای (///): " + (tg.on ? "روشن ✅" : "خاموش ⛔") + " | امروز " + toFa(tg.today) + " از " + toFa(tg.cap) + " | فعال " + toFa(tg.active) + (tg.pause > now ? " | ⏸ استراحت" : ""),
      await describeUpload(env, "song") + " (آهنگ و ///)",
      "📥 دانلودر: " + (dl ? "روشن ✅" : "خاموش ⛔"),
      await describeUpload(env, "dl"),
      paused ? "⚠️ ربات خاموش است یا انتشار متوقف شده." : "✅ ربات فعال است.",
      "دستورها: /آهنگ روشن|خاموش|سقف N — /حرفه‌ای روشن|خاموش|سقف N — /دانلود روشن|خاموش — /ابزارها — /تست ابزارها",
    ].join("\n");
  }
  return [
    "🎵 تشخیص آهنگ: " + (on ? "روشن ✅" : "خاموش ⛔"),
    "📊 امروز: " + toFa(today) + " از " + toFa(await effectiveCap(env)) + " درخواست",
    "⏳ کارهای فعال: " + toFa(active),
    "💾 آهنگ‌های ذخیره‌شده: " + toFa(cache),
    await describeUpload(env, "song"),
    "⏱ محدودیت: هر عضو هر ۱۰ دقیقه ۱ درخواست؛ حداکثر " + toFa(MAX_ACTIVE) + " کار همزمان",
    "دستورها: /آهنگ روشن | /آهنگ خاموش | /آهنگ وضعیت | /آهنگ سقف ۵۰ | /ابزارها",
  ].join("\n");
}

export async function dispatchSongWorkflow(env) {
  if (!env.GITHUB_DISPATCH_TOKEN) return { ok: false, error: "no_token" };
  const url = "https://api.github.com/repos/hosseinasgari898989-dev/rubika-agent/actions/workflows/song-download.yml/dispatches";
  let error = "network";
  for (let attempt = 0; attempt < 2; attempt++) {
    try {
      const res = await fetch(url, {
        method: "POST",
        headers: {
          "User-Agent": "rubika-agent-worker",
          Accept: "application/vnd.github+json",
          "X-GitHub-Api-Version": "2022-11-28",
          Authorization: "Bearer " + env.GITHUB_DISPATCH_TOKEN,
          "Content-Type": "application/json",
        },
        body: JSON.stringify({ ref: "main" }),
        signal: AbortSignal.timeout(4000),
      });
      if (res.ok) return { ok: true };
      error = "http_" + res.status;
      if (res.status !== 429 && res.status < 500) return { ok: false, error };
    } catch {
      error = "network";
    }
  }
  return { ok: false, error };
}

// Turns stuck jobs into a final state (and tells the member) so they never block the active-job limit.
export async function settleStaleSongJobs(env, now = Date.now()) {
  const db = env.DB;
  const stuck = await db.prepare("UPDATE song_jobs SET status='uncertain', done_at=? WHERE status='sending' AND progress_at < ? RETURNING chat_id, status_mid").bind(now, now - STALE_MS).all();
  for (const j of stuck.results || []) await editStatus(env, j.chat_id, j.status_mid, UNCERTAIN_TEXT);
  const exp = await db.prepare("UPDATE song_jobs SET status='failed', error='expired', done_at=? WHERE (status='queued' AND created_at < ?) OR (status='running' AND claimed_at < ?) RETURNING chat_id, status_mid, sender").bind(now, now - STALE_MS, now - RUN_STALE_MS).all();
  for (const j of exp.results || []) {
    await db.prepare("UPDATE song_members SET last_at=0 WHERE user_guid=?").bind(j.sender).run();
    await editStatus(env, j.chat_id, j.status_mid, FAIL_TEXT);
  }
}

const REQ_TEXT = {
  invalid_link: "لینک معتبر نیست؛ لینک اینستاگرام، تیک‌تاک یا شورتز یوتیوب بفرست.",
  unsupported_platform: "فقط لینک اینستاگرام و تیک‌تاک (و شورتز یوتیوب) پشتیبانی می‌شود.",
  youtube_not_shorts: "ویدیوی معمولی یوتیوب برای تشخیص آهنگ پشتیبانی نمی‌شود؛ فقط لینک شورتز یوتیوب (youtube.com/shorts/...) را بفرست.",
  instagram_stories_unsupported: "لینک استوری پشتیبانی نمی‌شود؛ لینک ریل یا پست بفرست.",
  multiple_links: "در هر درخواست فقط یک لینک بفرست.",
};

const INSERT_JOB = `INSERT INTO song_jobs(key,kind,url,needs_resolve,file_id,file_name,file_size,chat_id,reply_mid,sender,status,created_at)
SELECT ?,?,?,?,?,?,?,?,?,?,'queued',?
WHERE (SELECT COUNT(*) FROM song_jobs WHERE status IN ${ACTIVE}) < ${MAX_ACTIVE}
AND NOT EXISTS (SELECT 1 FROM song_jobs WHERE key=? AND status IN ${ACTIVE})
AND (SELECT COUNT(*) FROM song_jobs WHERE created_at >= ? AND COALESCE(error,'') != 'dispatch_failed') < ?
RETURNING id`;

export async function processSongRequest(env, ev, file, req, opts = {}) {
  const now = Date.now();
  const chat = ev.chat;
  const send = (text, extra) => (opts.statusMid
    ? rb(env, "editMessageText", { chat_id: chat, message_id: String(opts.statusMid), text })
    : rb(env, "sendMessage", { chat_id: chat, text, reply_to_message_id: ev.mid, ...extra }));
  const notice = async (tag, text, perSender) => {
    const win = perSender ? 2 * MIN : 5 * MIN;
    if (opts.statusMid || await firstSeen(env, `song|n|${tag}|${chat}|${perSender ? ev.sender : ""}|${Math.floor(now / win)}`)) await send(text);
  };

  if ((await getState(env, "song_enabled")) !== "true") return notice("off", "🎵 تشخیص آهنگ فعلاً غیرفعال است.", false);
  if (truthy(await getState(env, "bot_off")) || truthy(await getState(env, "publishing_paused"))) return notice("paused", "⛔ ربات فعلاً متوقف است.", false);

  let job;
  if (req.mode === "link") {
    if (!req.ok || !req.key || !req.canonical) {
      const reason = req.ok ? "invalid_link" : req.reason;
      return notice("req:" + reason, Object.hasOwn(REQ_TEXT, reason) ? REQ_TEXT[reason] : REQ_TEXT.invalid_link, true);
    }
    job = { key: req.key, kind: "link", url: req.canonical, needs: req.needsResolve ? 1 : 0 };
  } else {
    let f = file && file.id ? { id: file.id, name: file.name, size: file.size } : null;
    if (!f && ev.replyTo) {
      const r = await env.DB.prepare("SELECT file_id AS id, file_name AS name, size FROM song_msgs WHERE chat_id=? AND message_id=?").bind(chat, String(ev.replyTo)).first();
      if (!r) return notice("nomsg", "پیام اصلی پیدا نشد؛ ویس را دوباره بفرست و // را روی آن ریپلای کن.", true);
      f = r;
    }
    if (!f) return notice("usage", "برای پیدا کردن آهنگ: // لینک اینستاگرام/تیک‌تاک/شورتز یوتیوب یا ریپلای // روی ویس/ویدیو", true);
    if (f.size != null && Number(f.size) > MAX_FILE) return notice("big", "❌ فایل این آهنگ بیش از حد بزرگ است.", true);
    job = { key: "f:" + f.id, kind: "file", fid: String(f.id), fname: f.name ? String(f.name).slice(0, 200) : null, fsize: f.size == null ? null : Number(f.size) };
  }

  await settleStaleSongJobs(env, now);
  const owner = await getState(env, "owner_user_guid");
  const isOwner = !!owner && ctEq(ev.sender, owner);
  let charged = false;
  const refund = async () => {
    if (!charged) return;
    charged = false;
    try { await env.DB.prepare("UPDATE song_members SET last_at=0 WHERE user_guid=?").bind(ev.sender).run(); } catch { /* best effort */ }
  };
  const refuse = async (tag, text) => { await refund(); return notice(tag, text, true); };
  // The video is a bonus for link requests only (never for voice/video replies); a failure here must never break the song.
  const alsoVideo = async () => {
    if (!opts.withVideo || req.mode !== "link" || !req.ok || !req.canonical) return;
    try {
      await sendVideoAlongsideSong(env, ev, { platform: req.platform, key: req.key, canonical: req.canonical, needsResolve: Boolean(req.needsResolve), quality: opts.videoQuality ?? undefined }, isOwner);
    } catch { /* ignore */ }
  };

  try {
    if (!isOwner) {
      const row = await env.DB.prepare("INSERT INTO song_members(user_guid,last_at) VALUES(?,?) ON CONFLICT(user_guid) DO UPDATE SET last_at=excluded.last_at WHERE song_members.last_at <= ? RETURNING last_at").bind(ev.sender, now, now - LIMIT_MS).first();
      if (!row) return notice("wait", "⏳ هر عضو هر ۱۰ دقیقه فقط یک درخواست آهنگ دارد؛ کمی صبر کن.", true);
      charged = true;
    }

    const c = await env.DB.prepare("SELECT file_id, caption FROM song_cache WHERE key=?").bind(job.key).first();
    if (c) {
      const r = await rb(env, "sendFile", { chat_id: chat, file_id: c.file_id, ...(c.caption ? { text: songCaption(c.caption) } : {}), reply_to_message_id: ev.mid });
      if (r.ok) { if (opts.statusMid) await rb(env, "deleteMessage", { chat_id: chat, message_id: String(opts.statusMid) }); await alsoVideo(); return; }
      await env.DB.prepare("DELETE FROM song_cache WHERE key=?").bind(job.key).run(); // stale file_id
    }

    const ins = await env.DB.prepare(INSERT_JOB).bind(job.key, job.kind, job.url ?? null, job.needs ?? 0, job.fid ?? null, job.fname ?? null, job.fsize ?? null, chat, String(ev.mid), ev.sender, now, job.key, dayStart(now), await effectiveCap(env)).first();
    if (!ins) {
      const dup = await env.DB.prepare(`SELECT 1 AS x FROM song_jobs WHERE key=? AND status IN ${ACTIVE}`).bind(job.key).first();
      if (dup) return refuse("dup", "⏳ همین درخواست همین الان در حال انجام است؛ کمی صبر کن.");
      const act = await env.DB.prepare(`SELECT COUNT(*) AS n FROM song_jobs WHERE status IN ${ACTIVE}`).first();
      if (Number(act && act.n) >= MAX_ACTIVE) return refuse("busy", "⏳ چند درخواست در حال انجام است؛ کمی بعد دوباره امتحان کن.");
      return refuse("cap", "📛 سقف درخواست‌های امروز تکمیل شده؛ فردا دوباره امتحان کن.");
    }

    const st = await send("🎵 جستجوی آهنگ…");
    const smid = opts.statusMid ? String(opts.statusMid) : (st.ok && st.data && st.data.data ? st.data.data.message_id : null);
    if (smid) await env.DB.prepare("UPDATE song_jobs SET status_mid=? WHERE id=?").bind(String(smid), ins.id).run();

    const d = await dispatchSongWorkflow(env);
    if (!d.ok) {
      const u = await env.DB.prepare("UPDATE song_jobs SET status='failed', error='dispatch_failed', done_at=? WHERE id=? AND status='queued'").bind(now, ins.id).run();
      if (u.meta.changes === 1) {
        await refund();
        await editStatus(env, chat, smid, FAIL_TEXT);
        if (await firstSeen(env, "song|dispatch|" + Math.floor(now / (60 * MIN)))) {
          const o = await env.DB.prepare("SELECT chat_id FROM panel_owner WHERE id = 1").first();
          if (o && o.chat_id) await rb(env, "sendMessage", { chat_id: o.chat_id, text: "⚠️ اجرای workflow آهنگ ناموفق بود (" + d.error + ")." });
        }
      }
    }
    await alsoVideo();
  } catch (e) {
    await refund();
    throw e;
  }
}

async function askVideoOrRun(env, ev, file, req) {
  await ensureDlTables(env);
  void expirePendingQuestions(env).catch(() => {});
  const owner = await getState(env, "owner_user_guid");
  const isOwner = !!owner && ctEq(ev.sender, owner);
  const open = (await getState(env, "song_enabled")) === "true" && !truthy(await getState(env, "bot_off")) && !truthy(await getState(env, "publishing_paused"));
  let free = true;
  if (!isOwner) {
    const row = await env.DB.prepare("SELECT last_at FROM song_members WHERE user_guid=?").bind(ev.sender).first();
    free = !row || Number(row.last_at) <= Date.now() - LIMIT_MS;
  }
  // Song disabled / cooldown / downloader unavailable: no question, the normal song flow shows its own message.
  if (!open || !free || !(await videoPossible(env, ev, req, isOwner))) return processSongRequest(env, ev, file, req);
  const askMid = await sendQuestion(env, ev, "🎬 ویدیوی این لینک هم فرستاده شود؟\nروی همین پیام ریپلای کن و بنویس: بله یا نه\n⏱ تا ۳ دقیقه فرصت داری.");
  if (!askMid) return processSongRequest(env, ev, file, req);
  await savePending(env, ev, "songvideo", req, askMid);
}

async function finishSongQuestion(env, ev, pending, wantVideo, videoQuality = null) {
  await rb(env, "deleteMessage", { chat_id: ev.chat, message_id: String(ev.mid) }); // the member's answer
  // YouTube + yes: nothing starts yet; the same message becomes the quality question and the member's answer starts everything.
  if (wantVideo && videoQuality === null && pending.platform === "youtube") {
    const edited = await rb(env, "editMessageText", { chat_id: ev.chat, message_id: String(pending.ask_mid), text: QUALITY_TEXT });
    if (edited.ok) {
      await savePending(env, { chat: ev.chat, sender: ev.sender, mid: pending.req_mid }, "songvideoq",
        { key: pending.key, platform: pending.platform, canonical: pending.canonical, needsResolve: Boolean(pending.needs_resolve) }, String(pending.ask_mid));
      return;
    }
    videoQuality = 480; // the question could not be shown: keep the old default instead of losing the request
  }
  const req = { request: true, mode: "link", ok: true, key: pending.key, platform: pending.platform, canonical: pending.canonical, needsResolve: Boolean(pending.needs_resolve) };
  await processSongRequest(env, { ...ev, mid: pending.req_mid }, null, req, { statusMid: pending.ask_mid, withVideo: wantVideo, videoQuality });
}

export async function handleSongGroup(env, ctx, ev, file) {
  try {
    if (!env || env.RUBIKA_SONG_INTAKE === "off" || !env.DB || !env.RUBIKA_TOKEN) return false;
    if (!ev || ev.kind !== "text" || !ev.mid || !ev.sender || ev.botAuthored) return false;
    if (!ctEq(ev.chat, env.RUBIKA_ART_GROUP_ID || DEFAULT_GROUP)) return false;
    await ensureSongTables(env);
    const wu = (p) => { const q = p.catch(() => {}); if (ctx && ctx.waitUntil) ctx.waitUntil(q); };

    if (file && file.id && (file.size == null || Number(file.size) <= MAX_FILE)) {
      wu(env.DB.prepare("INSERT OR REPLACE INTO song_msgs(chat_id,message_id,file_id,file_name,size,created_at) VALUES(?,?,?,?,?,?)")
        .bind(String(ev.chat), String(ev.mid), String(file.id), file.name ? String(file.name).slice(0, 200) : null, file.size == null ? null : Number(file.size), Date.now()).run());
    }

    const cmd = parseSongOwnerCommand(ev.text);
    if (cmd) {
      const owner = await getState(env, "owner_user_guid");
      if (!owner || !ctEq(ev.sender, owner)) return false;
      if (await firstSeen(env, "songcmd|" + ev.chat + "|" + ev.mid)) {
        wu((async () => {
          const text = await runSongOwnerCommand(env, cmd);
          await rb(env, "sendMessage", { chat_id: ev.chat, text, reply_to_message_id: ev.mid });
        })());
      }
      return true;
    }

    const req = parseSongRequest(ev.text);
    if (!req) {
      const answer = parseYesNo(ev.text);
      if (answer === null) {
        const quality = parseQualityAnswer(ev.text);
        if (quality === null) return false;
        const pendingQuality = await takePendingAnswer(env, ev, "songvideoq");
        if (!pendingQuality) return false;
        wu(finishSongQuestion(env, ev, pendingQuality, true, quality));
        return true;
      }
      const pending = await takePendingAnswer(env, ev, "songvideo");
      if (!pending) return false;
      wu(finishSongQuestion(env, ev, pending, answer));
      return true;
    }
    if (await firstSeen(env, "song|" + ev.chat + "|" + ev.mid)) wu(req.mode === "link" && req.ok ? askVideoOrRun(env, ev, file, req) : processSongRequest(env, ev, file, req));
    return true;
  } catch {
    return false;
  }
}
