// Worker API used by the Python downloader (GitHub Actions media-download.yml). Bearer AGENT_API_TOKEN.
// /api/dl/next  -> claims one queued job (queued -> running)
// /api/dl/mark  -> sending | done | failed | uncertain (the Worker edits/deletes the group status message)
import { ensureDlTables } from "./dl_intake.js";

const RUBIKA_API = "https://botapi.rubika.ir/v3";
const WINDOW_MS = 30 * 60 * 1000;
const KEY_RE = /^(?:ig|tt):[A-Za-z0-9_-]{5,30}$/;
const te = new TextEncoder();
const json = (body, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

const FAIL_TEXT = {
  too_large: "❌ حجم این ویدیو بیش از حد مجاز است.",
  too_long: "❌ این ویدیو بیش از حد طولانی است.",
  login_required: "❌ این ویدیو خصوصی است یا اینستاگرام اجازهٔ دانلود نداد؛ بعداً دوباره امتحان کن.",
  unavailable: "❌ ویدیو پیدا نشد (حذف شده یا خصوصی است).",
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
    if (!Number.isInteger(id) || id < 1 || !["sending", "done", "failed", "uncertain"].includes(status)) return json({ ok: false, error: "bad_request" }, 400);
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
    if (status === "failed") {
      const code = /^[a-z_]{1,40}$/.test(String(body.error || "")) ? String(body.error) : "download_failed";
      const row = await env.DB.prepare("UPDATE dl_jobs SET status = 'failed', error = ?, done_at = ? WHERE id = ? AND status = 'running' RETURNING chat_id, status_mid, sender, platform, reply_mid").bind(code, now, id).first();
      if (!row) return json({ ok: true, updated: false });
      await env.DB.prepare("UPDATE dl_members SET last_at = 0 WHERE user_guid = ?").bind(row.platform === "youtube" ? "yt|" + row.sender : row.sender).run(); // nothing was posted: the member may retry
      await editStatus(env, row, FAIL_TEXT[code] || FAIL_DEFAULT);
      return json({ ok: true, updated: true });
    }
    const row = await env.DB.prepare("UPDATE dl_jobs SET status = 'uncertain', done_at = ? WHERE id = ? AND status = 'sending' RETURNING chat_id, status_mid, reply_mid").bind(now, id).first();
    if (row) await editStatus(env, row, UNCERTAIN_TEXT);
    return json({ ok: true, updated: Boolean(row) });
  }
  return json({ ok: false, error: "not_found" }, 404);
}
