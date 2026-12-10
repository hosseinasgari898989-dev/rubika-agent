import { ensureDlTables, rb, PENDING_EXPIRED_TEXT } from "./dl_intake.js";

const PENDING_MS = 3 * 60 * 1000;

// Worker cron: an unanswered question becomes a short note (edited in place) and its row is dropped.
export async function expirePendingQuestions(env, now = Date.now()) {
  if (!env || !env.DB || !env.RUBIKA_TOKEN) return 0;
  await ensureDlTables(env);
  const rows = (await env.DB.prepare("DELETE FROM dl_pending WHERE created_at <= ? RETURNING ask_mid, chat_id").bind(now - PENDING_MS).all()).results || [];
  let edited = 0;
  for (const row of rows) {
    if (!row.ask_mid) continue;
    try {
      const result = await rb(env, "editMessageText", { chat_id: row.chat_id, message_id: row.ask_mid, text: PENDING_EXPIRED_TEXT });
      if (result?.ok) edited += 1;
    } catch {}
  }
  return edited;
}


export async function runDlLinkCleanupDispatch(env, now = Date.now()) {
  const token = typeof env?.GITHUB_DISPATCH_TOKEN === "string" ? env.GITHUB_DISPATCH_TOKEN.trim() : "";
  if (!token || !env.DB) return { ok: false, skipped: "no_token_or_db" };
  await ensureDlTables(env);
  const due = await env.DB.prepare("SELECT COUNT(*) AS c FROM dl_links WHERE deleted_at IS NULL AND expires_at < ?").bind(now).first();
  if (!Number(due?.c)) return { ok: true, skipped: "nothing_due" };
  const last = await env.DB.prepare("SELECT value FROM panel_state WHERE key = 'dl_cleanup_dispatched_at'").first();
  if (last && now - Number(last.value) < 10 * 60 * 1000) return { ok: true, skipped: "recent" };
  await env.DB.prepare("INSERT INTO panel_state(key,value,updated_at) VALUES('dl_cleanup_dispatched_at', ?, datetime('now')) ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at").bind(String(now)).run();
  try {
    const res = await fetch("https://api.github.com/repos/hosseinasgari898989-dev/rubika-agent/actions/workflows/dl-link-cleanup.yml/dispatches", {
      method: "POST",
      headers: { "User-Agent": "rubika-agent-worker", Accept: "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", Authorization: "Bearer " + token, "Content-Type": "application/json" },
      body: JSON.stringify({ ref: "main" }),
      signal: AbortSignal.timeout(4000),
    });
    return { ok: res.ok };
  } catch { return { ok: false, skipped: "network" }; }
}
