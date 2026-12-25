// Worker API used by the Python downloader (GitHub Actions media-download.yml). Bearer AGENT_API_TOKEN.
// /api/dl/next  -> claims one queued job (queued -> running)
// /api/dl/mark  -> sending | done | failed | uncertain (the Worker edits/deletes the group status message)
import { askLowerQuality, ensureDlTables, settleStuckSending, UNCERTAIN_TEXT } from "./dl_intake.js";
import { rubikaRoute } from "./rubika_base.js";
import { withStyle } from "./message_style.js";
import { logError, logRubikaFailure } from "./error_log.js";
import { recordUpload, uploadModes } from "./upload_mode.js";
import { deliverLink, removeStatus, linkText, LINK_REASONS, LINK_URL_RE, DL_REMOTE_RE } from "./link_delivery.js";
import { ensureSongTables } from "./song_intake.js";
import { ensureTgTables } from "./tg_intake.js";

const WINDOW_MS = 30 * 60 * 1000;
const KEY_RE = /^(?:ig|tt):[A-Za-z0-9_-]{5,30}$/;
const EXPIRED_TEXT = "⌛ مهلت این لینک تمام شد؛ اگر هنوز لازم داری، دوباره بفرست.";
const te = new TextEncoder();
const json = (body, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

const FAIL_TEXT = {
  too_large: "❌ حجم این ویدیو بیش از حد مجاز است.",
  link_unavailable: "❌ ساخت لینک دانلود الان ممکن نیست؛ کمی بعد دوباره امتحان کن.",
  send_failed: "❌ ارسال ویدیو انجام نشد؛ کمی بعد دوباره امتحان کن.",
  too_long: "❌ این ویدیو بیش از حد طولانی است.",
  login_required: "❌ این ویدیو خصوصی است یا اینستاگرام اجازهٔ دانلود نداد؛ بعداً دوباره امتحان کن.",
  unavailable: "❌ ویدیو پیدا نشد (حذف شده یا خصوصی است).",
  no_audio: "❌ این ویدیو بدون صدا دانلود شد و ارسال نشد؛ کمی بعد دوباره امتحان کن.",
  over_limit: "❌ حجم ویدیو از حد ارسال مستقیم بیشتر است و ساخت لینک دانلود هم انجام نشد.",
  bridge_limit: "❌ حجم ویدیو از سقف ارسال از طریق پل بیشتر است و ساخت لینک دانلود هم انجام نشد.",
  upload_failed: "❌ آپلود در روبیکا و ساخت لینک دانلود هر دو انجام نشد؛ کمی بعد دوباره امتحان کن.",
  link_mode: "❌ آپلود روبیکا فعلاً مشکل دارد و ساخت لینک دانلود هم انجام نشد؛ کمی بعد دوباره امتحان کن.",
};
const FAIL_DEFAULT = "❌ دانلود انجام نشد؛ کمی بعد دوباره امتحان کن.";
// Status "failed" + upload_failed comes from photo posts, where no link is ever tried.
const PHOTO_UPLOAD_FAILED_TEXT = "❌ آپلود عکس در روبیکا انجام نشد؛ کمی بعد دوباره امتحان کن.";

function safeEqual(a, b) {
  const x = te.encode(String(a ?? ""));
  const y = te.encode(String(b ?? ""));
  let d = x.length ^ y.length;
  const n = Math.max(x.length, y.length);
  for (let i = 0; i < n; i++) d |= (x[i] ?? 0) ^ (y[i] ?? 0);
  return d === 0;
}

async function rb(env, method, payload) {
  let route;
  try {
    route = await rubikaRoute(env);
    const headers = { "content-type": "application/json", ...(route.secret ? { "x-relay-secret": route.secret } : {}) };
    const res = await fetch(route.base + "/" + env.RUBIKA_TOKEN + "/" + method, {
      method: "POST", headers,
      body: JSON.stringify(withStyle(method, payload)), signal: AbortSignal.timeout(10000),
    });
    const data = await res.json().catch(() => null);
    const ok = res.ok && data && data.status === "OK";
    if (!ok) await logRubikaFailure(env, "dl", method, { route, res, data });
    return { ok, data };
  } catch (error) { await logRubikaFailure(env, "dl", method, { route, error }); return { ok: false, data: null }; }
}
const editStatus = (env, row, text) => (row && row.status_mid
  ? rb(env, "editMessageText", { chat_id: row.chat_id, message_id: row.status_mid, text })
  : row && row.reply_mid ? rb(env, "sendMessage", { chat_id: row.chat_id, text, reply_to_message_id: row.reply_mid }) : null); // a job without its own status message answers with one reply

export async function handleDlApi(request, env) {
  const url = new URL(request.url);
  if (!url.pathname.startsWith("/api/dl/")) return null;
  const token = String(env.AGENT_API_TOKEN || "");
  if (request.method !== "POST" || token.length < 32 || !safeEqual(request.headers.get("authorization") || "", "Bearer " + token)) {
    return json({ ok: false, error: "unauthorized" }, 401);
  }
  await ensureDlTables(env);
  const now = Date.now();
  if (url.pathname === "/api/dl/next") {
    // A job stuck in "sending" (the runner died after posting started) becomes "uncertain": never re-sent automatically.
    await settleStuckSending(env, now);
    const row = await env.DB.prepare("UPDATE dl_jobs SET status = 'running', claimed_at = ?, tries = tries + 1 WHERE id = (SELECT id FROM dl_jobs WHERE status = 'queued' AND created_at > ? ORDER BY id LIMIT 1) AND status = 'queued' RETURNING id, key, platform, canonical, needs_resolve, chat_id, reply_mid")
      .bind(now, now - WINDOW_MS).first();
    if (!row) return json({ ok: true, item: null });
    return json({ ok: true, item: { upload_mode: await uploadModes(env, "dl", now), id: row.id, key: row.key, platform: row.platform, url: row.canonical, needs_resolve: Boolean(row.needs_resolve), chat_id: row.chat_id, reply_mid: row.reply_mid } });
  }
  if (url.pathname === "/api/dl/mark") {
    let body;
    try { body = await request.json(); } catch { return json({ ok: false, error: "bad_json" }, 400); }
    const id = Number(body && body.id);
    const status = body && body.status;
    if (!Number.isInteger(id) || id < 1 || !["sending", "done", "failed", "uncertain", "link", "link_failed"].includes(status)) return json({ ok: false, error: "bad_request" }, 400);
    if (status === "sending") {
      const row = await env.DB.prepare("UPDATE dl_jobs SET status = 'sending', claimed_at = ? WHERE id = ? AND status = 'running' RETURNING id").bind(now, id).first();
      return json({ ok: true, updated: Boolean(row) });
    }
    if (status === "done") {
      const fileId = typeof body.file_id === "string" ? body.file_id : "";
      if (!fileId || fileId.length > 300) return json({ ok: false, error: "bad_request" }, 400);
      const row = await env.DB.prepare("UPDATE dl_jobs SET status = 'done', file_id = ?, done_at = ? WHERE id = ? AND status = 'sending' RETURNING key, chat_id, status_mid").bind(fileId, now, id).first();
      if (!row) return json({ ok: true, updated: false });
      await recordUpload(env, "dl", body.upload_route, true, now);
      const keys = new Set([row.key]);
      if (typeof body.resolved_key === "string" && KEY_RE.test(body.resolved_key)) keys.add(body.resolved_key);
      if (body.no_cache !== true) for (const key of keys) await env.DB.prepare("INSERT OR REPLACE INTO dl_cache (key, file_id, created_at) VALUES (?, ?, ?)").bind(key, fileId, now).run();
      await removeStatus(env, rb, row.chat_id, row.status_mid, "dl");
      return json({ ok: true, updated: true });
    }
    if (status === "link") {
      // one link for a video, up to 10 for the pictures of a photo post
      const links = Array.isArray(body.links) ? body.links : [{ url: body.url, remote_path: body.remote_path }];
      const valid = (l) => typeof l?.url === "string" && typeof l?.remote_path === "string" && LINK_URL_RE.test(l.url) && DL_REMOTE_RE.test(l.remote_path);
      const ttl = Math.min(120, Math.max(10, Number(body.ttl_minutes) || 60));
      if (!links.length || links.length > 10 || !links.every(valid)) return json({ ok: false, error: "bad_request" }, 400);
      const row = await env.DB.prepare("UPDATE dl_jobs SET status = 'done', done_at = ? WHERE id = ? AND status = 'sending' RETURNING chat_id, status_mid, reply_mid").bind(now, id).first();
      if (!row) return json({ ok: true, updated: false });
      for (const link of links) {
        await env.DB.prepare("INSERT INTO dl_links (job_id, remote_path, expires_at) VALUES (?, ?, ?)").bind(id, link.remote_path, now + ttl * 60000).run();
      }
      if (body.upload_failed === true) await recordUpload(env, "dl", body.upload_route, false, now);
      const reason = LINK_REASONS.includes(body.reason) ? body.reason : "upload_failed";
      const linkMid = await deliverLink(env, rb, row, linkText("dl", reason, links.map((l) => l.url).join("\n")));
      await env.DB.prepare("UPDATE dl_jobs SET status_mid = ? WHERE id = ?").bind(linkMid, id).run();
      return json({ ok: true, updated: true });
    }
    if (status === "link_failed") {
      const code = /^[a-z_]{1,40}$/.test(String(body.reason || "")) ? String(body.reason) : "link_unavailable";
      const row = await env.DB.prepare("UPDATE dl_jobs SET status = 'failed', error = ?, done_at = ? WHERE id = ? AND status = 'sending' RETURNING chat_id, status_mid, reply_mid, sender, platform").bind(code, now, id).first();
      if (!row) return json({ ok: true, updated: false });
      await env.DB.prepare("UPDATE dl_members SET last_at = 0 WHERE user_guid = ?").bind(row.platform === "youtube" ? "yt|" + row.sender : row.sender).run();
      if (body.upload_failed === true) await recordUpload(env, "dl", body.upload_route, false, now);
      await logError(env, { source: "worker", feature: "dl", stage: "link_failed", error: code, job_id: id });
      await editStatus(env, row, FAIL_TEXT[code] || FAIL_DEFAULT);
      return json({ ok: true, updated: true });
    }
    if (status === "failed") {
      const code = /^[a-z_]{1,40}$/.test(String(body.error || "")) ? String(body.error) : "download_failed";
      const row = await env.DB.prepare("UPDATE dl_jobs SET status = 'failed', error = ?, done_at = ? WHERE id = ? AND status = 'running' RETURNING chat_id, status_mid, sender, platform, reply_mid, key, canonical").bind(code, now, id).first();
      if (!row) return json({ ok: true, updated: false });
      await env.DB.prepare("UPDATE dl_members SET last_at = 0 WHERE user_guid = ?").bind(row.platform === "youtube" ? "yt|" + row.sender : row.sender).run(); // nothing was posted: the member may retry
      await logError(env, { source: "worker", feature: "dl", stage: "job_failed", error: code, job_id: id });
      if (code === "too_large" && row.platform === "youtube") {
        let asked = false;
        try { asked = await askLowerQuality(env, row); } catch { asked = false; }
        if (asked) return json({ ok: true, updated: true });
      }
      await editStatus(env, row, code === "upload_failed" ? PHOTO_UPLOAD_FAILED_TEXT : FAIL_TEXT[code] || FAIL_DEFAULT);
      return json({ ok: true, updated: true });
    }
    const row = await env.DB.prepare("UPDATE dl_jobs SET status = 'uncertain', done_at = ? WHERE id = ? AND status = 'sending' RETURNING chat_id, status_mid, reply_mid").bind(now, id).first();
    if (row) {
      await logError(env, { source: "worker", feature: "dl", stage: "send_uncertain", error: "uncertain", job_id: id });
      await editStatus(env, row, UNCERTAIN_TEXT);
    }
    return json({ ok: true, updated: Boolean(row) });
  }
  if (url.pathname === "/api/dl/expired") {
    const rows = (await env.DB.prepare("SELECT id, remote_path FROM dl_links WHERE deleted_at IS NULL AND expires_at < ? ORDER BY id LIMIT 20").bind(now).all()).results || [];
    return json({ ok: true, items: rows });
  }
  if (url.pathname === "/api/dl/expired_done") {
    let body;
    try { body = await request.json(); } catch { return json({ ok: false, error: "bad_json" }, 400); }
    const id = Number(body && body.id);
    if (!Number.isInteger(id) || id < 1) return json({ ok: false, error: "bad_request" }, 400);
    const link = await env.DB.prepare("UPDATE dl_links SET deleted_at = ? WHERE id = ? AND deleted_at IS NULL RETURNING job_id, kind").bind(now, id).first();
    if (link) {
      if (link.kind === "song") await ensureSongTables(env);
      if (link.kind === "tg") await ensureTgTables(env);
      const table = link.kind === "song" ? "song_jobs" : link.kind === "tg" ? "tg_jobs" : "dl_jobs";
      const job = await env.DB.prepare("SELECT chat_id, status_mid, reply_mid FROM " + table + " WHERE id = ?").bind(link.job_id).first();
      // several pictures share one message: announce the expiry once, with the last link
      const left = await env.DB.prepare("SELECT COUNT(*) AS c FROM dl_links WHERE deleted_at IS NULL AND job_id = ? AND kind = ?").bind(link.job_id, link.kind).first();
      if (!left?.c) await editStatus(env, job, EXPIRED_TEXT);
    }
    return json({ ok: true, updated: Boolean(link) });
  }
  return json({ ok: false, error: "not_found" }, 404);
}
