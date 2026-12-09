import { ensureDlTables, rb } from "./dl_intake.js";

const PENDING_MS = 3 * 60 * 1000;

// Worker cron: an unanswered question becomes a short note (edited in place) and its row is dropped.
export async function expirePendingQuestions(env, now = Date.now()) {
  if (!env || !env.DB || !env.RUBIKA_TOKEN) return 0;
  await ensureDlTables(env);
  const rows = (await env.DB.prepare("DELETE FROM dl_pending WHERE created_at < ? RETURNING ask_mid, chat_id").bind(now - PENDING_MS - 5000).all()).results || [];
  let edited = 0;
  for (const row of rows.slice(0, 10)) {
    if (!row.ask_mid) continue;
    await rb(env, "editMessageText", { chat_id: row.chat_id, message_id: row.ask_mid, text: "⌛ جوابی نیامد؛ اگر هنوز لازم داری دوباره بفرست." });
    edited += 1;
  }
  return edited;
}
