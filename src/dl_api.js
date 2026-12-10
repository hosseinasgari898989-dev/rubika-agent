// Worker API used by the Python downloader (GitHub Actions media-download.yml). Bearer AGENT_API_TOKEN.
// /api/dl/next  -> claims one queued job (queued -> running)
// /api/dl/mark  -> sending | done | failed | uncertain (the Worker edits/deletes the group status message)
import { askLowerQuality, ensureDlTables } from "./dl_intake.js";

const RUBIKA_API = "https://botapi.rubika.ir/v3";
const WINDOW_MS = 30 * 60 * 1000;
const KEY_RE = /^(?:ig|tt):[A-Za-z0-9_-]{5,30}$/;
const LINK_URL_RE = /^https:\/\/mega\.(?:nz|io)\/file\/[A-Za-z0-9_-]{6,16}#[A-Za-z0-9_-]{20,80}$/;
const REMOTE_RE = /^\/Rubika-Agent\/tmp-links\/dl[0-9]{1,9}-[0-9a-f]{8}\.mp4$/;
const linkText = (link) => "📥 حجم ویدیو از حد مجاز روبیکا بیشتر است؛ از این لینک دانلود کن:\n" + link + "\n⌛ لینک موقت است و حدود ۱ ساعت بعد حذف می‌شود.";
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
};
const FAIL_DEFAULT = "❌ دانلود انجام نشد؛ کمی بعد دوباره امتحان کن.";
const UNCERTAIN_TEXT = "⚠️ نتیجهٔ ارسال نامعلوم است؛ اگر ویدیو نیامد، چند دقیقه بعد دوباره بفرست.";

function safeEqual(a, b) {
  const x = te.encode(String(a ?? ""));
  const y = te.encode(String(b ?? ""));
  let d = x.length ^ y.length;
  const n = Math.max(x.length, y.length);
  for (let i = 0; i < n; i++) d |= (x[i] ?? 0) ^ (y[i] ?? 0);
  return d === 0;
}

async function rb(env, method, payload) {
  try {
    const res = await fetch(RUBIKA_API + "/" + env.RUBIKA_TOKEN + "/" + method, {
      method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify(payload), signal: AbortSignal.timeout(10000),
    });
    const data = await res.json().catch(() => null);
    return { ok: res.ok && data && data.status === "OK", data };
  } catch { return { ok: false, data: null }; }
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
    const stuck = (await env.DB.prepare("UPDATE dl_jobs SET status = 'uncertain', done_at = ? WHERE status = 'sending' AND claimed_at < ? RETURNING chat_id, status_mid, reply_mid")
      .bind(now, now - WINDOW_MS).all()).results || [];
    for (const row of stuck.slice(0, 3)) await editStatus(env, row, UNCERTAIN_TEXT);
    const row = await env.DB.prepare("UPDATE dl_jobs SET status = 'running', claimed_at = ?, tries = tries + 1 WHERE id = (SELECT id FROM dl_jobs WHERE status = 'queued' AND created_at > ? ORDER BY id LIMIT 1) AND status = 'queued' RETURNING id, key, platform, canonical, needs_resolve, chat_id, reply_mid")
      .bind(now, now - WINDOW_MS).first();
    if (!row) return json({ ok: true, item: null });
    return json({ ok: true, item: { id: row.id, key: row.key, platform: row.platform, url: row.canonical, needs_resolve: Boolean(row.needs_resolve), chat_id: row.chat_id, reply_mid: row.reply_mid } });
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
      const keys = new Set([row.key]);
      if (typeof body.resolved_key === "string" && KEY_RE.test(body.resolved_key)) keys.add(body.resolved_key);
      if (body.no_cache !== true) for (const key of keys) await env.DB.prepare("INSERT OR REPLACE INTO dl_cache (key, file_id, created_at) VALUES (?, ?, ?)").bind(key, fileId, now).run();
      if (row.status_mid) await rb(env, "deleteMessage", { chat_id: row.chat_id, message_id: row.status_mid });
      return json({ ok: true, updated: true });
    }
    if (status === "link") {
      const linkUrl = typeof body.url === "string" ? body.url : "";
      const remote = typeof body.remote_path === "string" ? body.remote_path : "";
      const ttl = Math.min(120, Math.max(10, Number(body.ttl_minutes) || 60));
      if (!LINK_URL_RE.test(linkUrl) || !REMOTE_RE.test(remote)) return json({ ok: false, error: "bad_request" }, 400);
      const row = await env.DB.prepare("UPDATE dl_jobs SET status = 'done', done_at = ? WHERE id = ? AND status = 'sending' RETURNING chat_id, status_mid, reply_mid").bind(now, id).first();
      if (!row) return json({ ok: true, updated: false });
      await env.DB.prepare("INSERT INTO dl_links (job_id, remote_path, expires_at) VALUES (?, ?, ?)").bind(id, remote, now + ttl * 60000).run();
      const shown = row.status_mid ? (await rb(env, "editMessageText", { chat_id: row.chat_id, message_id: row.status_mid, text: linkText(linkUrl) })).ok : false;
      if (!shown) await rb(env, "sendMessage", { chat_id: row.chat_id, text: linkText(linkUrl), reply_to_message_id: row.reply_mid });
      return json({ ok: true, updated: true });
    }
    if (status === "link_failed") {
      const code = /^[a-z_]{1,40}$/.test(String(body.reason || "")) ? String(body.reason) : "too_large";
      const row = await env.DB.prepare("UPDATE dl_jobs SET status = 'failed', error = ?, done_at = ? WHERE id = ? AND status = 'sending' RETURNING chat_id, status_mid, sender, platform").bind(code, now, id).first();
      if (!row) return json({ ok: true, updated: false });
      await env.DB.prepare("UPDATE dl_members SET last_at = 0 WHERE user_guid = ?").bind(row.platform === "youtube" ? "yt|" + row.sender : row.sender).run();
      await editStatus(env, row, FAIL_TEXT[code] || FAIL_DEFAULT);
      return json({ ok: true, updated: true });
    }
    if (status === "failed") {
      const code = /^[a-z_]{1,40}$/.test(String(body.error || "")) ? String(body.error) : "download_failed";
      const row = await env.DB.prepare("UPDATE dl_jobs SET status = 'failed', error = ?, done_at = ? WHERE id = ? AND status = 'running' RETURNING chat_id, status_mid, sender, platform, reply_mid, key, canonical").bind(code, now, id).first();
      if (!row) return json({ ok: true, updated: false });
      await env.DB.prepare("UPDATE dl_members SET last_at = 0 WHERE user_guid = ?").bind(row.platform === "youtube" ? "yt|" + row.sender : row.sender).run(); // nothing was posted: the member may retry
      if (code === "too_large" && row.platform === "youtube") {
        let asked = false;
        try { asked = await askLowerQuality(env, row); } catch { asked = false; }
        if (asked) return json({ ok: true, updated: true });
      }
      await editStatus(env, row, FAIL_TEXT[code] || FAIL_DEFAULT);
      return json({ ok: true, updated: true });
    }
    const row = await env.DB.prepare("UPDATE dl_jobs SET status = 'uncertain', done_at = ? WHERE id = ? AND status = 'sending' RETURNING chat_id, status_mid, reply_mid").bind(now, id).first();
    if (row) await editStatus(env, row, UNCERTAIN_TEXT);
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
    const link = await env.DB.prepare("UPDATE dl_links SET deleted_at = ? WHERE id = ? AND deleted_at IS NULL RETURNING job_id").bind(now, id).first();
    if (link) {
      const job = await env.DB.prepare("SELECT chat_id, status_mid FROM dl_jobs WHERE id = ?").bind(link.job_id).first();
      await editStatus(env, job, EXPIRED_TEXT);
    }
    return json({ ok: true, updated: Boolean(link) });
  }
  return json({ ok: false, error: "not_found" }, 404);
}
