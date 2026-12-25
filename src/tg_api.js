// Worker API used by agent/source/tg_song.py (workflow tg-song.yml). Bearer AGENT_API_TOKEN.
import { ensureSongTables, rb } from "./song_intake.js";
import { ensureDlTables } from "./dl_intake.js";
import { logError } from "./error_log.js";
import { recordUpload, uploadModes } from "./upload_mode.js";
import { deliverLink, removeStatus, linkText, LINK_REASONS, LINK_URL_RE, SONG_REMOTE_RE } from "./link_delivery.js";
import { ctEq, toFa, styled, note, cleanTitle, show, notifyOwner, fallbackToSong, ensureTgTables, settleTgJobs, getState, setState, botStopped, pausedUntil, QUEUE_MS, CHOOSE_MS } from "./tg_intake.js";

export const TG_GAP_MS = 60 * 1000;
const FLOOD_PAUSE_MS = 6 * 3600 * 1000;
const LOGIN_PAUSE_MS = 3600 * 1000;
const MAX_CHOICES = 10;
const LOGIN_CODES = new Set(["not_logged_in", "bad_session", "no_session", "needs_join"]);
const FALLBACK_CODES = new Set(["timeout", "bot_error", "flood", "not_found", "not_logged_in", "bad_session", "no_session", "needs_join", "chat_not_verified", "unknown_send", "download_failed", "bad_file", "browser_failed", "no_browser", "input_failed", "send_failed", "click_failed", "internal"]);
const FAIL = {
  timeout: "❌ ربات آهنگ جواب نداد",
  not_found: "❌ نتیجه‌ای پیدا نشد",
  choice_gone: "❌ آن گزینه دیگر در دسترس نیست",
  wrong_song: "❌ آهنگ دریافتی با انتخابت یکی نبود",
  input_failed: "❌ دریافت ویس/ویدیو انجام نشد",
  no_audio_input: "❌ این ویدیو صدا ندارد",
  flood: "⏸ موزیک‌یاب حرفه‌ای موقتاً استراحت می‌کند",
};
const STEPS = { open: "اتصال", ask: "جست‌وجو", identify: "شناسایی", download: "دریافت آهنگ", upload: "ارسال" };
const json = (body, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
const bad = () => json({ ok: false, error: "bad_request" }, 400);

async function fail(env, job, code, now) {
  if (code === "flood" || LOGIN_CODES.has(code)) {
    await setState(env, "tg_pause_until", now + (code === "flood" ? FLOOD_PAUSE_MS : LOGIN_PAUSE_MS));
    await notifyOwner(env, note("⚠️ موزیک‌یاب حرفه‌ای متوقف شد", code === "flood" ? "تلگرام محدودیت داد؛ ۶ ساعت استراحت." : code === "needs_join" ? "ربات تلگرام عضویت در کانال می‌خواهد؛ خودت در تلگرام بررسی کن." : "ورود تلگرام کار نمی‌کند (" + code + ")؛ باید TG_WEB_SESSION تازه ساخته شود."));
  }
  if (job.mode !== "pick" && job.mode !== "more" && FALLBACK_CODES.has(code) && (await fallbackToSong(env, job))) return;
  await show(env, job, note(FAIL[code] || "❌ پیدا کردن آهنگ انجام نشد", "کمی بعد دوباره امتحان کن."));
}

export async function handleTgApi(request, env) {
  const url = new URL(request.url);
  if (!url.pathname.startsWith("/api/tg/")) return null;
  const token = String(env.AGENT_API_TOKEN || "");
  if (request.method !== "POST" || token.length < 32 || !ctEq(request.headers.get("authorization") || "", "Bearer " + token)) return json({ ok: false, error: "unauthorized" }, 401);
  await ensureTgTables(env);
  await ensureSongTables(env);
  await ensureDlTables(env);
  const now = Date.now();
  const action = url.pathname.slice("/api/tg/".length);
  if (action === "next") {
    await settleTgJobs(env, now);
    if ((await getState(env, "tg_enabled")) !== "true" || (await botStopped(env)) || (await pausedUntil(env)) > now) return json({ ok: true, item: null, choosing: false });
    const job = await env.DB.prepare("UPDATE tg_jobs SET status = 'running', claimed_at = ? WHERE id = (SELECT id FROM tg_jobs WHERE status = 'queued' AND queued_at > ? ORDER BY mode IN ('pick','more') DESC, queued_at, id LIMIT 1) AND status = 'queued' RETURNING *")
      .bind(now, now - QUEUE_MS).first();
    if (!job) {
      // True while somebody can still pick from a list: the runner then keeps polling (read only).
      const open = await env.DB.prepare("SELECT 1 AS x FROM tg_jobs WHERE status = 'choosing' AND ask_at >= ? LIMIT 1").bind(now - CHOOSE_MS).first();
      return json({ ok: true, item: null, choosing: Boolean(open) });
    }
    const last = Number(await getState(env, "tg_last_at")) || 0;
    const gap = Math.max(0, Math.ceil((last + TG_GAP_MS - now) / 1000));
    const wait = ["pick", "more"].includes(job.mode) ? 0 : gap;
    await setState(env, "tg_last_at", now + wait * 1000);
    let choices = [];
    try { choices = JSON.parse(job.choices || "[]"); } catch { choices = []; }
    return json({ ok: true, item: { id: job.id, mode: job.mode, query: job.query, title: job.title, choices, tg_mid: job.tg_mid, pages: job.pages, search_wait: gap, file_id: job.file_id, file_name: job.file_name, file_size: job.file_size, chat_id: job.chat_id, reply_mid: job.reply_mid, wait, upload_mode: await uploadModes(env, "song", now) } });
  }
  let body;
  try { body = await request.json(); } catch { return json({ ok: false, error: "bad_json" }, 400); }
  if (action === "abort") {
    const job = await env.DB.prepare("UPDATE tg_jobs SET status = 'failed', error = 'runner_failed', done_at = ? WHERE id = (SELECT id FROM tg_jobs WHERE status = 'queued' ORDER BY queued_at, id LIMIT 1) AND status = 'queued' RETURNING *").bind(now).first();
    if (job) await fail(env, job, "internal", now);
    return json({ ok: true, updated: Boolean(job) });
  }
  const id = Number(body?.id);
  if (!Number.isInteger(id) || id < 1) return bad();
  if (action === "progress") {
    if (!STEPS[body.step]) return bad();
    const job = await env.DB.prepare("SELECT id, chat_id, status_mid, reply_mid FROM tg_jobs WHERE id = ? AND status IN ('running','sending')").bind(id).first();
    if (job?.status_mid) await show(env, job, styled([["🎧 موزیک‌یاب حرفه‌ای", "b"], "⏳ " + STEPS[body.step] + "…"]));
    return json({ ok: true, updated: Boolean(job) });
  }
  if (action !== "mark") return json({ ok: false, error: "not_found" }, 404);
  const status = body.status;
  if (status === "list") {
    const choices = Array.isArray(body.choices) ? body.choices : [];
    const tgMid = Number(body.tg_mid);
    if (!choices.length || choices.length > MAX_CHOICES || !choices.every((c) => typeof c === "string" && c && c.length <= 200) || !Number.isInteger(tgMid) || tgMid < 1) return bad();
    const more = body.more === true;
    const job = await env.DB.prepare("UPDATE tg_jobs SET status = 'choosing', choices = ?, has_more = ?, tg_mid = ?, ask_at = ? WHERE id = ? AND status = 'running' RETURNING *")
      .bind(JSON.stringify(choices), more ? 1 : 0, tgMid, now, id).first();
    if (!job) return json({ ok: true, updated: false });
    await setState(env, "tg_last_at", now);
    const lines = [["🎼 کدام آهنگ؟", "b"], ...choices.map((c, i) => toFa(i + 1) + ") " + cleanTitle(c)), "", ["روی همین پیام فقط عدد را ریپلای کن", "q"]];
    if (more && Number(job.pages) < 3) lines.push("برای آهنگ‌های بیشتر ریپلای کن: بیشتر");
    lines.push("⏱ ۳ دقیقه فرصت داری");
    if (!(await show(env, job, styled(lines)))) await env.DB.prepare("UPDATE tg_jobs SET status = 'failed', error = 'list_not_shown', done_at = ? WHERE id = ?").bind(now, id).run();
    return json({ ok: true, updated: true });
  }
  if (status === "sending") {
    const row = await env.DB.prepare("UPDATE tg_jobs SET status = 'sending', progress_at = ? WHERE id = ? AND status = 'running' RETURNING id").bind(now, id).first();
    return json({ ok: true, updated: Boolean(row) });
  }
  const caption = typeof body.caption === "string" && body.caption.length <= 1500 ? body.caption : "";
  if (status === "done") {
    const fileId = typeof body.file_id === "string" ? body.file_id : "";
    if (!fileId || fileId.length > 300 || !caption) return bad();
    const job = await env.DB.prepare("UPDATE tg_jobs SET status = 'done', done_at = ? WHERE id = ? AND status = 'sending' RETURNING *").bind(now, id).first();
    if (!job) return json({ ok: true, updated: false });
    await setState(env, "tg_last_at", now);
    await recordUpload(env, "song", body.upload_route, true, now);
    if (!job.key.startsWith("tg:q:")) await env.DB.prepare("INSERT OR REPLACE INTO song_cache (key, file_id, caption, created_at) VALUES (?, ?, ?, ?)").bind(job.key, fileId, caption, now).run();
    await removeStatus(env, rb, job.chat_id, job.status_mid, "tg");
    return json({ ok: true, updated: true });
  }
  if (status === "link") {
    const ttl = Math.min(120, Math.max(10, Number(body.ttl_minutes) || 60));
    if (typeof body.url !== "string" || !LINK_URL_RE.test(body.url) || typeof body.remote_path !== "string" || !SONG_REMOTE_RE.test(body.remote_path) || !caption) return bad();
    const job = await env.DB.prepare("UPDATE tg_jobs SET status = 'done', done_at = ? WHERE id = ? AND status = 'sending' RETURNING *").bind(now, id).first();
    if (!job) return json({ ok: true, updated: false });
    await setState(env, "tg_last_at", now);
    await env.DB.prepare("INSERT INTO dl_links (job_id, remote_path, expires_at, kind) VALUES (?, ?, ?, 'tg')").bind(id, body.remote_path, now + ttl * 60000).run();
    if (body.upload_failed === true) await recordUpload(env, "song", body.upload_route, false, now);
    const reason = LINK_REASONS.includes(body.reason) ? body.reason : "upload_failed";
    const mid = await deliverLink(env, rb, job, linkText("song", reason, body.url, caption), "tg");
    await env.DB.prepare("UPDATE tg_jobs SET status_mid = ? WHERE id = ?").bind(mid, id).run();
    return json({ ok: true, updated: true });
  }
  if (status === "link_failed") {
    const job = await env.DB.prepare("UPDATE tg_jobs SET status = 'failed', error = 'link_failed', done_at = ? WHERE id = ? AND status = 'sending' RETURNING *").bind(now, id).first();
    if (!job) return json({ ok: true, updated: false });
    if (body.upload_failed === true) await recordUpload(env, "song", body.upload_route, false, now);
    await show(env, job, note("❌ آپلود در روبیکا و ساخت لینک انجام نشد", "کمی بعد دوباره امتحان کن."));
    return json({ ok: true, updated: true });
  }
  if (status === "failed") {
    const code = /^[a-z_]{1,40}$/.test(String(body.error || "")) ? String(body.error) : "internal";
    const job = await env.DB.prepare("UPDATE tg_jobs SET status = 'failed', error = ?, done_at = ? WHERE id = ? AND status = 'running' RETURNING *").bind(code, now, id).first();
    if (!job) return json({ ok: true, updated: false });
    await setState(env, "tg_last_at", now);
    await logError(env, { source: "worker", feature: "tg", stage: "job_failed", error: code, job_id: id });
    await fail(env, job, code, now);
    return json({ ok: true, updated: true });
  }
  if (status === "uncertain") {
    const job = await env.DB.prepare("UPDATE tg_jobs SET status = 'uncertain', done_at = ? WHERE id = ? AND status = 'sending' RETURNING *").bind(now, id).first();
    if (job) {
      await setState(env, "tg_last_at", now);
      await show(env, job, note("⚠️ نتیجهٔ ارسال نامعلوم است", "اگر آهنگ نیامد، کمی بعد دوباره بفرست."));
    }
    return json({ ok: true, updated: Boolean(job) });
  }
  return bad();
}
