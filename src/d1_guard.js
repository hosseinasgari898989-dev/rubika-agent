import { rubikaRoute } from "./rubika_base.js";
// R1: D1 capacity guard. Once a day (from the Worker cron): purge old LOG rows, measure the database size and
// warn the owner in the PV at 70% of the limit. Only pure log tables are purged; items, automation_queue, runs and
// delivery_attempts are history used for dedupe and stats and are never touched. Everything here fails soft.
const DEFAULT_LIMIT_MB = 500;
const WARN_PERCENT = 70;
const BATCH = 500;
const MAX_BATCHES = 4;

export const RETENTION = [
  { table: "ai_provider_calls", column: "started_at", days: 30 },
  { table: "brain_events", column: "created_at", days: 60 },
  { table: "owner_digest_events", column: "occurred_at", days: 30 },
  { table: "owner_console_updates", column: "created_at", days: 30 },
  { table: "panel_events", column: "created_at", days: 14 },
  { table: "ai_usage_daily", column: "usage_day", days: 90 },
  { table: "error_log", column: "created_at", days: 14 },
];

const getState = async (env, key) => (await env.DB.prepare("SELECT value FROM panel_state WHERE key = ?").bind(key).first())?.value ?? "";
const setState = (env, key, value) => env.DB.prepare("INSERT INTO panel_state(key,value,updated_at) VALUES(?,?,datetime('now')) ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at").bind(key, String(value)).run();

export async function d1SizeBytes(env) {
  try {
    const result = await env.DB.prepare("SELECT 1 AS ok").run();
    const size = Number(result?.meta?.size_after);
    return Number.isFinite(size) && size > 0 ? size : null;
  } catch { return null; }
}

export async function purgeOldRows(env) {
  const removed = {};
  for (const { table, column, days } of RETENTION) {
    let total = 0;
    for (let i = 0; i < MAX_BATCHES; i += 1) {
      try {
        const sql = `DELETE FROM ${table} WHERE rowid IN (SELECT rowid FROM ${table} WHERE datetime(${column}) < datetime('now', ?) LIMIT ${BATCH})`;
        const r = await env.DB.prepare(sql).bind(`-${days} days`).run();
        const n = Number(r?.meta?.changes ?? 0);
        total += n;
        if (n < BATCH) break;
      } catch { break; }
    }
    if (total) removed[table] = total;
  }
  return removed;
}

export function limitBytes(env) {
  const mb = Number(env.D1_LIMIT_MB);
  return (Number.isFinite(mb) && mb > 0 ? mb : DEFAULT_LIMIT_MB) * 1024 * 1024;
}

export function usagePercent(bytes, env) {
  return bytes === null ? null : Math.round((bytes / limitBytes(env)) * 1000) / 10;
}

async function notifyOwner(env, text) {
  try {
    if (!env.RUBIKA_TOKEN) return false;
    const owner = (await env.DB.prepare("SELECT chat_id FROM panel_owner WHERE id = 1").first())?.chat_id;
    if (!owner) return false;
    const route = await rubikaRoute(env);
    const headers = { "Content-Type": "application/json", "User-Agent": "rubika-agent-worker/1.0", ...(route.secret ? { "x-relay-secret": route.secret } : {}) };
    const res = await fetch(`${route.base}/${env.RUBIKA_TOKEN}/sendMessage`, {
      method: "POST",
      headers,
      body: JSON.stringify({ chat_id: owner, text, disable_notification: false }),
    });
    return res.ok;
  } catch { return false; }
}

export async function runD1Guard(env, now = new Date()) {
  if (!env.DB) return { skipped: "no_db" };
  if (env.RUBIKA_D1_GUARD === "off") return { skipped: "off" };
  const day = now.toISOString().slice(0, 10);
  try {
    if ((await getState(env, "d1_guard_day")) === day) return { skipped: "already_ran" };
    await setState(env, "d1_guard_day", day);
  } catch { return { skipped: "state_unavailable" }; }
  const removed = await purgeOldRows(env);
  const bytes = await d1SizeBytes(env);
  const percent = usagePercent(bytes, env);
  try {
    if (bytes !== null) await setState(env, "d1_size_bytes", bytes);
    if (percent !== null && percent >= WARN_PERCENT && (await getState(env, "d1_warn_day")) !== day) {
      await setState(env, "d1_warn_day", day);
      await notifyOwner(env, `⚠️ فضای دیتابیس D1 به ${percent}٪ رسیده است (حد فرضی ${Math.round(limitBytes(env) / 1048576)} مگابایت). ردیف‌های لاگ قدیمی پاک شده‌اند؛ اگر باز هم بالا ماند، بگو تا بررسی کنیم.`);
    }
  } catch { /* the guard must never break the cron */ }
  return { ran: true, removed, bytes, percent };
}
