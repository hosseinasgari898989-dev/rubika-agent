// Worker API used by the Python art publisher (GitHub Actions). Bearer AGENT_API_TOKEN.
import { logRubikaFailure } from "./error_log.js";
import { safeEqual } from "./owner_panel.js";
import { ensureTables } from "./art_intake.js";
import { rubikaRoute } from "./rubika_base.js";

const USERNAME_RE = /^[A-Za-z][A-Za-z0-9_]{2,31}$/;
const MAX_TRIES = 3;
const json = (body, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

async function rb(env, method, payload) {
  let route;
  try {
    route = await rubikaRoute(env);
    const headers = { "content-type": "application/json", ...(route.secret ? { "x-relay-secret": route.secret } : {}) };
    const res = await fetch(route.base + "/" + env.RUBIKA_TOKEN + "/" + method, {
      method: "POST", headers,
      body: JSON.stringify(payload), signal: AbortSignal.timeout(10000),
    });
    const data = await res.json().catch(() => null);
    const ok = res.ok && data && data.status === "OK";
    if (!ok) await logRubikaFailure(env, "art", method, { route, res, data });
    return { ok, data };
  } catch (error) { await logRubikaFailure(env, "art", method, { route, error }); return { ok: false, data: null }; }
}
const say = (env, chat, text) => (chat ? rb(env, "sendMessage", { chat_id: chat, text }) : null);

export async function handleArtApi(request, env) {
  const url = new URL(request.url);
  if (!url.pathname.startsWith("/api/art/")) return null;
  const token = String(env.AGENT_API_TOKEN || "");
  if (request.method !== "POST" || token.length < 32 || !safeEqual(request.headers.get("authorization") || "", "Bearer " + token)) {
    return json({ ok: false, error: "unauthorized" }, 401);
  }
  await ensureTables(env);
  if (url.pathname === "/api/art/next") {
    const now = Date.now();
    await env.DB.prepare("UPDATE art_submissions SET status = 'uncertain' WHERE status = 'publishing' AND claimed_at < ?").bind(new Date(now - 30 * 60000).toISOString()).run();
    const row = await env.DB.prepare("UPDATE art_submissions SET status = 'publishing', claimed_at = ?, tries = tries + 1 WHERE id = (SELECT id FROM art_submissions WHERE status = 'approved' AND tries < ? ORDER BY id LIMIT 1) AND status = 'approved' RETURNING id, member_id, chat_id, file_id, no_credit")
      .bind(new Date(now).toISOString(), MAX_TRIES).first();
    if (!row) return json({ ok: true, item: null });
    let username = null;
    if (!row.no_credit) {
      const info = await rb(env, "getChat", { chat_id: row.chat_id });
      let name = "";
      if (info.ok) {
        const c = (info.data && info.data.data && (info.data.data.chat || info.data.data)) || {};
        name = typeof c.username === "string" ? c.username.replace(/^@/, "") : "";
      } else {
        const m = await env.DB.prepare("SELECT username FROM art_members WHERE id = ?").bind(row.member_id).first();
        name = (m && m.username) || "";
      }
      if (USERNAME_RE.test(name)) username = name;
    }
    return json({ ok: true, item: { id: row.id, file_id: row.file_id, username } });
  }
  if (url.pathname === "/api/art/stats") {
    const day = new Date().toISOString().slice(0, 10) + "T00:00:00.000Z";
    const stat = await env.DB.prepare("SELECT COUNT(*) AS c FROM art_submissions WHERE status = 'published' AND published_at >= ?").bind(day).first();
    return json({ ok: true, published_today: Number((stat && stat.c) || 0) });
  }
  if (url.pathname === "/api/art/mark") {
    let body;
    try { body = await request.json(); } catch { return json({ ok: false, error: "bad_json" }, 400); }
    const id = Number(body && body.id);
    const status = body && body.status;
    if (!Number.isInteger(id) || id < 1 || !["published", "failed", "uncertain"].includes(status)) return json({ ok: false, error: "bad_request" }, 400);
    const owner = (await env.DB.prepare("SELECT chat_id FROM panel_owner WHERE id = 1").first())?.chat_id ?? null;
    if (status === "published") {
      const row = await env.DB.prepare("UPDATE art_submissions SET status = 'published', published_at = ? WHERE id = ? AND status = 'publishing' RETURNING chat_id").bind(new Date().toISOString(), id).first();
      if (row) await say(env, row.chat_id, "🎉 آرتت در کانال Poppy Playtime منتشر شد. ممنون که آرتت را فرستادی!");
      return json({ ok: true, updated: Boolean(row) });
    }
    if (status === "failed") {
      const row = await env.DB.prepare("UPDATE art_submissions SET status = 'approved' WHERE id = ? AND status = 'publishing' RETURNING tries").bind(id).first();
      if (row && Number(row.tries) >= MAX_TRIES) await say(env, owner, "⚠️ انتشار آرت #" + id + " " + MAX_TRIES + " بار ناموفق بود و دیگر خودکار تلاش نمی‌شود.");
      return json({ ok: true, updated: Boolean(row) });
    }
    const row = await env.DB.prepare("UPDATE art_submissions SET status = 'uncertain' WHERE id = ? AND status = 'publishing' RETURNING id").bind(id).first();
    if (row) await say(env, owner, "⚠️ نتیجهٔ انتشار آرت #" + id + " نامعلوم است؛ کانال را بررسی کن (تکراری منتشر نمی‌شود).");
    return json({ ok: true, updated: Boolean(row) });
  }
  return json({ ok: false, error: "not_found" }, 404);
}
