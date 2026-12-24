import { ctEq, editStatus, ensureSongTables, rb, settleStaleSongJobs, toFa, UNCERTAIN_TEXT, FAIL_TEXT } from "./song_intake.js";
import { ensureDlTables } from "./dl_intake.js";
import { logError } from "./error_log.js";
import { recordUpload, uploadModes } from "./upload_mode.js";
import { deliverLink, removeStatus, linkText, LINK_REASONS, LINK_URL_RE, SONG_REMOTE_RE } from "./link_delivery.js";

const STAGES = ["acquire", "cut", "recognize", "identified", "search", "download", "tag", "ready"];
const THROTTLE_MS = 1500;
const CLAIM_MAX_AGE = 30 * 60000;
const SEARCH_NAMES = new Map([["soundcloud", "SoundCloud"], ["youtube", "YouTube"], ["deezer_preview", "Deezer"]]);
const FAIL_TEXTS = new Map([
  ["not_recognized", "❌ آهنگی تشخیص داده نشد؛ لینک یا ویدیوی دیگری امتحان کن."],
  ["song_not_found", "❌ آهنگ شناسایی شد ولی فایل آن پیدا نشد."],
  ["file_too_large", "❌ فایل این آهنگ بیش از حد بزرگ است."],
  ["input_failed", "❌ دریافت ویس/ویدیو از روبیکا انجام نشد؛ دوباره بفرست."],
]);

const json = (obj, status = 200) => new Response(JSON.stringify(obj), { status, headers: { "content-type": "application/json; charset=utf-8" } });

const oneLine = (v, max) => String(v ?? "").replace(/[\u0000-\u001f\u007f-\u009f\u2028\u2029]+/g, " ").trim().slice(0, max);

// The name found before delivery failed, so the member still learns which song it was.
function withName(text, name, steps) {
  let found = oneLine(name, 150);
  if (!found) {
    try { found = oneLine(JSON.parse(steps || "[]").find((s) => s.stage === "identified")?.detail, 150); } catch { /* none */ }
  }
  return found ? text + "\n🎵 آهنگ شناسایی‌شده: " + found : text;
}

function label(s) {
  const d = s && typeof s.detail === "string" ? s.detail : "";
  switch (s && s.stage) {
    case "acquire": return "دریافت صدا";
    case "cut": return "جداسازی صدا";
    case "recognize": {
      const m = /^(\d{1,2})\/(\d{1,2})$/.exec(d);
      return m ? `تشخیص آهنگ (تلاش ${toFa(m[1])} از ${toFa(m[2])})` : "تشخیص آهنگ";
    }
    case "identified": return d ? "آهنگ شناسایی شد: " + d : "آهنگ شناسایی شد";
    case "search": return SEARCH_NAMES.has(d) ? "جستجوی فایل در " + SEARCH_NAMES.get(d) : "جستجوی فایل آهنگ";
    case "download": return "دریافت فایل آهنگ";
    default: return "آماده‌سازی و ارسال";
  }
}

export function renderProgress(steps) {
  const lines = [];
  for (const s of Array.isArray(steps) ? steps : []) {
    const l = label(s);
    if (lines[lines.length - 1] !== l) lines.push(l);
  }
  return ["🎵 جستجوی آهنگ", ...lines.map((l, i) => (i === lines.length - 1 ? "⏳ " : "✅ ") + l)].join("\n");
}

async function claimNext(env, now) {
  await settleStaleSongJobs(env, now);
  const r = await env.DB.prepare("UPDATE song_jobs SET status='running', claimed_at=?, tries=tries+1 WHERE id=(SELECT id FROM song_jobs WHERE status='queued' AND created_at>? ORDER BY id LIMIT 1) AND status='queued' RETURNING id, kind, url, needs_resolve, file_id, file_name, file_size, chat_id, reply_mid").bind(now, now - CLAIM_MAX_AGE).first();
  const item = r ? { id: r.id, kind: r.kind, url: r.url, needs_resolve: !!r.needs_resolve, file_id: r.file_id, file_name: r.file_name, file_size: r.file_size, chat_id: r.chat_id, reply_mid: r.reply_mid } : null;
  if (item) item.upload_mode = await uploadModes(env, "song", now);
  return json({ ok: true, item });
}

async function progress(env, b, now) {
  if (!Number.isInteger(b.id) || b.id < 1) return json({ ok: false, error: "bad_id" }, 400);
  if (!STAGES.includes(b.stage)) return json({ ok: false, error: "bad_stage" }, 400);
  const detail = (typeof b.detail === "string" ? b.detail : "").replace(/[\u0000-\u001f\u007f-\u009f\u2028\u2029]/g, "").slice(0, 80);
  const job = await env.DB.prepare("SELECT chat_id, status_mid, status, steps, progress_at FROM song_jobs WHERE id=?").bind(b.id).first();
  if (!job) return json({ ok: false, error: "not_found" }, 404);
  if (job.status !== "running") return json({ ok: true, updated: false });
  let steps = [];
  try { const p = JSON.parse(job.steps || "[]"); if (Array.isArray(p)) steps = p; } catch { /* start fresh */ }
  const last = steps[steps.length - 1];
  if (last && last.stage === b.stage) steps[steps.length - 1] = { stage: b.stage, detail };
  else steps.push({ stage: b.stage, detail });
  steps = steps.slice(-12);
  const edit = b.stage === "identified" || now - (job.progress_at || 0) >= THROTTLE_MS;
  const r = edit
    ? await env.DB.prepare("UPDATE song_jobs SET steps=?, progress_at=? WHERE id=? AND status='running'").bind(JSON.stringify(steps), now, b.id).run()
    : await env.DB.prepare("UPDATE song_jobs SET steps=? WHERE id=? AND status='running'").bind(JSON.stringify(steps), b.id).run();
  if (r.meta.changes !== 1) return json({ ok: true, updated: false });
  if (edit) await editStatus(env, job.chat_id, job.status_mid, renderProgress(steps));
  return json({ ok: true, updated: true });
}

// The runner failed before the finder started: close the oldest waiting job (one dispatch per job).
async function abort(env, now) {
  const j = await env.DB.prepare("UPDATE song_jobs SET status='failed', error='runner_failed', done_at=? WHERE id=(SELECT id FROM song_jobs WHERE status='queued' ORDER BY id LIMIT 1) AND status='queued' RETURNING id, chat_id, status_mid, sender").bind(now).first();
  if (!j) return json({ ok: true, updated: false });
  await env.DB.prepare("UPDATE song_members SET last_at=0 WHERE user_guid=?").bind(j.sender).run();
  await logError(env, { source: "worker", feature: "song", stage: "runner_failed", error: "runner_failed", job_id: j.id });
  await editStatus(env, j.chat_id, j.status_mid, FAIL_TEXT);
  return json({ ok: true, updated: true });
}

async function mark(env, b, now) {
  if (!Number.isInteger(b.id) || b.id < 1) return json({ ok: false, error: "bad_id" }, 400);
  const db = env.DB;
  const id = b.id;
  if (b.status === "sending") {
    const r = await db.prepare("UPDATE song_jobs SET status='sending', progress_at=? WHERE id=? AND status='running'").bind(now, id).run();
    return json({ ok: true, updated: r.meta.changes === 1 });
  }
  if (b.status === "done") {
    const fid = b.file_id;
    if (typeof fid !== "string" || !fid || fid.length > 300) return json({ ok: false, error: "bad_file_id" }, 400);
    if (b.caption != null && (typeof b.caption !== "string" || b.caption.length > 1000)) return json({ ok: false, error: "bad_caption" }, 400);
    if (b.song_key != null && !(typeof b.song_key === "string" && /^song:[a-z0-9]{6,40}$/.test(b.song_key))) return json({ ok: false, error: "bad_song_key" }, 400);
    const caption = b.caption ?? null;
    const j = await db.prepare("UPDATE song_jobs SET status='done', out_file_id=?, caption=?, done_at=? WHERE id=? AND status='sending' RETURNING key, chat_id, status_mid").bind(fid, caption, now, id).first();
    if (!j) return json({ ok: true, updated: false });
    await recordUpload(env, "song", b.upload_route, true, now);
    if (b.no_cache !== true) {
      const keys = [j.key, ...(b.song_key ? [b.song_key] : [])];
      for (const k of keys) await db.prepare("INSERT OR REPLACE INTO song_cache(key,file_id,caption,created_at) VALUES(?,?,?,?)").bind(k, fid, caption, now).run();
    }
    await removeStatus(env, rb, j.chat_id, j.status_mid, "song");
    return json({ ok: true, updated: true });
  }
  if (b.status === "link") {
    const url = typeof b.url === "string" ? b.url : "";
    const remote = typeof b.remote_path === "string" ? b.remote_path : "";
    if (!LINK_URL_RE.test(url) || !SONG_REMOTE_RE.test(remote)) return json({ ok: false, error: "bad_request" }, 400);
    const j = await db.prepare("UPDATE song_jobs SET status='done', done_at=? WHERE id=? AND status='sending' RETURNING chat_id, status_mid, reply_mid").bind(now, id).first();
    if (!j) return json({ ok: true, updated: false });
    await ensureDlTables(env);
    await db.prepare("INSERT INTO dl_links (job_id, remote_path, expires_at, kind) VALUES (?, ?, ?, 'song')").bind(id, remote, now + 60 * 60000).run();
    if (b.upload_failed === true) await recordUpload(env, "song", b.upload_route, false, now);
    const reason = LINK_REASONS.includes(b.reason) ? b.reason : "upload_failed";
    const caption = typeof b.caption === "string" ? b.caption.slice(0, 1000) : "";
    const linkMid = await deliverLink(env, rb, j, linkText("song", reason, url, caption), "song");
    await db.prepare("UPDATE song_jobs SET status_mid=? WHERE id=?").bind(linkMid, id).run();
    return json({ ok: true, updated: true });
  }
  if (b.status === "link_failed") {
    const j = await db.prepare("UPDATE song_jobs SET status='failed', error='link_failed', done_at=? WHERE id=? AND status='sending' RETURNING chat_id, status_mid, sender, steps").bind(now, id).first();
    if (!j) return json({ ok: true, updated: false });
    await db.prepare("UPDATE song_members SET last_at=0 WHERE user_guid=?").bind(j.sender).run();
    if (b.upload_failed === true) await recordUpload(env, "song", b.upload_route, false, now);
    await logError(env, { source: "worker", feature: "song", stage: "link_failed", error: oneLine(b.reason, 40), job_id: id });
    const why = b.reason === "over_limit" ? "❌ فایل آهنگ از حد ارسال بزرگ‌تر است و ساخت لینک دانلود هم انجام نشد."
      : "❌ آپلود آهنگ و ساخت لینک دانلود انجام نشد؛ کمی بعد دوباره امتحان کن.";
    await editStatus(env, j.chat_id, j.status_mid, withName(why, b.name, j.steps));
    return json({ ok: true, updated: true });
  }
  if (b.status === "failed") {
    const code = typeof b.error === "string" && /^[a-z_]{1,40}$/.test(b.error) ? b.error : "download_failed";
    const j = await db.prepare("UPDATE song_jobs SET status='failed', error=?, done_at=? WHERE id=? AND status='running' RETURNING chat_id, status_mid, sender, steps").bind(code, now, id).first();
    if (!j) return json({ ok: true, updated: false });
    await db.prepare("UPDATE song_members SET last_at=0 WHERE user_guid=?").bind(j.sender).run();
    await logError(env, { source: "worker", feature: "song", stage: "job_failed", error: code, job_id: id });
    const failText = FAIL_TEXTS.has(code) ? FAIL_TEXTS.get(code) : FAIL_TEXT;
    await editStatus(env, j.chat_id, j.status_mid, code === "song_not_found" ? failText : withName(failText, "", j.steps));
    return json({ ok: true, updated: true });
  }
  if (b.status === "uncertain") {
    const j = await db.prepare("UPDATE song_jobs SET status='uncertain', done_at=? WHERE id=? AND status='sending' RETURNING chat_id, status_mid, steps").bind(now, id).first();
    if (!j) return json({ ok: true, updated: false });
    await logError(env, { source: "worker", feature: "song", stage: "send_uncertain", error: "uncertain", job_id: id });
    await editStatus(env, j.chat_id, j.status_mid, withName(UNCERTAIN_TEXT, "", j.steps));
    return json({ ok: true, updated: true });
  }
  return json({ ok: false, error: "bad_status" }, 400);
}

export async function handleSongApi(request, env) {
  const path = new URL(request.url).pathname;
  if (!path.startsWith("/api/song/")) return null;
  const tok = env && env.AGENT_API_TOKEN;
  const m = /^Bearer (.+)$/.exec(request.headers.get("authorization") || "");
  if (request.method !== "POST" || typeof tok !== "string" || tok.length < 32 || !m || !ctEq(m[1], tok)) {
    return json({ ok: false, error: "unauthorized" }, 401);
  }
  try {
    if (!env.DB) return json({ ok: false, error: "server_error" }, 500);
    await ensureSongTables(env);
    const raw = await request.json().catch(() => null);
    const body = raw && typeof raw === "object" && !Array.isArray(raw) ? raw : {};
    const now = Date.now();
    if (path === "/api/song/next") return await claimNext(env, now);
    if (path === "/api/song/abort") return await abort(env, now);
    if (path === "/api/song/progress") return await progress(env, body, now);
    if (path === "/api/song/mark") return await mark(env, body, now);
    return json({ ok: false, error: "not_found" }, 404);
  } catch {
    return json({ ok: false, error: "server_error" }, 500);
  }
}
