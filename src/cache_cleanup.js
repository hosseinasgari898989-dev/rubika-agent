// Worker cron: keeps the two file_id caches small and removes old silent-YouTube cache rows once.
// Rows older than 60 days are deleted in batches of at most 500 rows per delete (dl_cache, song_cache and the one-time YouTube purge each have their own batch, so at most 1500 rows per run), and the work runs at most once an hour.
import { ensureDlTables } from "./dl_intake.js";
import { ensureSongTables } from "./song_intake.js";

export const CACHE_KEEP_MS = 60 * 24 * 3600 * 1000;
export const CACHE_BATCH = 500;
// PR #322 (silent YouTube fix) was merged 2026-12-10T22:16:39Z; +3 h margin because a download run that started before the merge may finish after it.
export const LEGACY_YT_CUTOFF_MS = Date.parse("2026-12-11T01:30:00.000Z");
const EVERY_MS = 60 * 60 * 1000;
const STATE_LAST = "cache_cleanup_at";
const STATE_LEGACY = "dl_cache_yt_purged_v1";

const getState = async (env, key) => (await env.DB.prepare("SELECT value FROM panel_state WHERE key = ?").bind(key).first())?.value ?? "";
const setState = (env, key, value) => env.DB.prepare("INSERT INTO panel_state(key,value,updated_at) VALUES(?,?,datetime('now')) ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at").bind(key, String(value)).run();

async function deleteBatch(env, table, where, ...args) {
  const result = await env.DB.prepare("DELETE FROM " + table + " WHERE rowid IN (SELECT rowid FROM " + table + " WHERE " + where + " LIMIT ?)").bind(...args, CACHE_BATCH).run();
  return Number(result?.meta?.changes || 0);
}

export async function cleanupCaches(env, now = Date.now()) {
  if (!env || !env.DB) return { skipped: "no_db" };
  const last = Number(await getState(env, STATE_LAST));
  if (last > 0 && now - last < EVERY_MS) return { skipped: "recent" };
  await setState(env, STATE_LAST, now);
  await ensureDlTables(env);
  await ensureSongTables(env);
  const done = { legacy: 0, dl: 0, song: 0 };
  if ((await getState(env, STATE_LEGACY)) !== "true") {
    done.legacy = await deleteBatch(env, "dl_cache", "key LIKE 'yt:%' AND created_at < ?", LEGACY_YT_CUTOFF_MS);
    if (done.legacy < CACHE_BATCH) await setState(env, STATE_LEGACY, "true");
  }
  done.dl = await deleteBatch(env, "dl_cache", "created_at < ?", now - CACHE_KEEP_MS);
  done.song = await deleteBatch(env, "song_cache", "created_at < ?", now - CACHE_KEEP_MS);
  return done;
}
