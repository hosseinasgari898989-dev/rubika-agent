// Safe error log for every feature (table error_log). Never stores tokens, secrets or URLs.
// Rows are deleted after 14 days by the daily D1 guard; at most DAILY_CAP rows per UTC day.
export const DAILY_CAP = 500;
const FIELDS = ["source", "feature", "stage", "route", "http_status", "rubika_status", "error", "job_id", "attempt", "size_bytes", "detail"];
const NUMERIC = new Set(["http_status", "job_id", "attempt", "size_bytes"]);
const te = new TextEncoder();
const ready = new WeakSet();

export function scrub(value, env = {}, limit = 200) {
  let text = String(value ?? "");
  for (const name of ["RUBIKA_TOKEN", "AGENT_API_TOKEN", "PHONE_RELAY_SECRET", "GITHUB_DISPATCH_TOKEN"]) {
    const secret = env?.[name];
    if (typeof secret === "string" && secret.length >= 6) text = text.split(secret).join("[redacted]");
  }
  return text
    .replace(/[a-z][a-z0-9+.-]*:\/\/\S+/gi, "[url]")
    .replace(/\b(?:[a-z0-9-]+\.)+(?:ir|com|nz|io|dev|net|org)\b\S*/gi, "[url]")
    .replace(/(?=[A-Za-z0-9_-]*\d)(?=[A-Za-z0-9_-]*[A-Za-z])[A-Za-z0-9_-]{20,}/g, "[redacted]")
    .replace(/[A-Za-z0-9]{32,}/g, "[redacted]")
    .replace(/[\u0000-\u001f\u007f\u2028\u2029]+/g, " ")
    .slice(0, limit);
}

export async function ensureErrorLog(env) {
  if (ready.has(env.DB)) return;
  await env.DB.prepare("CREATE TABLE IF NOT EXISTS error_log (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL DEFAULT (datetime('now')), source TEXT, feature TEXT, stage TEXT, route TEXT, http_status INTEGER, rubika_status TEXT, error TEXT, job_id INTEGER, attempt INTEGER, size_bytes INTEGER, detail TEXT)").run();
  await env.DB.prepare("CREATE INDEX IF NOT EXISTS idx_error_log_created ON error_log(created_at)").run();
  ready.add(env.DB);
}

// Never throws: logging must not break the thing that failed.
export async function logError(env, entry) {
  try {
    if (!env?.DB) return false;
    await ensureErrorLog(env);
    const values = FIELDS.map((field) => {
      const raw = entry?.[field];
      if (raw === undefined || raw === null || raw === "") return null;
      if (NUMERIC.has(field)) return Number.isSafeInteger(raw) && raw >= 0 ? raw : null;
      return scrub(raw, env, field === "detail" ? 200 : 80);
    });
    await env.DB.prepare("INSERT INTO error_log (" + FIELDS.join(", ") + ") SELECT " + FIELDS.map(() => "?").join(", ") +
      " WHERE (SELECT COUNT(*) FROM error_log WHERE created_at >= date('now')) < " + DAILY_CAP).bind(...values).run();
    return true;
  } catch { return false; }
}

// One Rubika call that did not return OK. deleteMessage is skipped (harmless and noisy).
export function logRubikaFailure(env, feature, method, { route, res, data, error } = {}) {
  if (method === "deleteMessage") return Promise.resolve(false);
  return logError(env, {
    source: "worker", feature, stage: method, route: route ? (route.bridge ? "bridge" : "direct") : null,
    http_status: res?.status, rubika_status: data?.status_det || data?.status, error: error?.name || (res ? "rejected" : "network"),
  });
}

function safeEqual(a, b) {
  const x = te.encode(String(a ?? ""));
  const y = te.encode(String(b ?? ""));
  let d = x.length ^ y.length;
  for (let i = 0; i < Math.max(x.length, y.length); i++) d |= (x[i] ?? 0) ^ (y[i] ?? 0);
  return d === 0;
}
const json = (body, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

// Runners (GitHub Actions) report their errors here.
export async function handleErrorLogApi(request, env) {
  if (new URL(request.url).pathname !== "/api/errlog") return null;
  const token = String(env.AGENT_API_TOKEN || "");
  if (request.method !== "POST" || token.length < 32 || !safeEqual(request.headers.get("authorization") || "", "Bearer " + token)) {
    return json({ ok: false, error: "unauthorized" }, 401);
  }
  const body = await request.json().catch(() => null);
  if (!body || typeof body !== "object" || Array.isArray(body)) return json({ ok: false, error: "bad_request" }, 400);
  return json({ ok: await logError(env, { ...body, source: "runner:" + String(body.source || "unknown") }) });
}
