import { isBridgeUrl } from "./rubika_base.js";

const MAX_BODY_BYTES = 64 * 1024;
const PHONE_SEEN_WRITE_MS = 5 * 60 * 1000;
const UPSERT_STATE = "INSERT INTO panel_state(key,value,updated_at) VALUES(?,?,datetime('now')) ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at";
const STATE_KEYS = ["bridge_on", "bridge_url", "bot_kind", "phone_last_seen", "bridge_last_ok", "bridge_last_error"];
let lastPhoneSeenWriteAt = 0;

const json = (body, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" } });

function secureEqual(a, b) {
  if (typeof a !== "string" || typeof b !== "string") return false;
  const x = new TextEncoder().encode(a);
  const y = new TextEncoder().encode(b);
  let diff = x.length ^ y.length;
  const n = Math.max(x.length, y.length);
  for (let i = 0; i < n; i += 1) diff |= (x[i] || 0) ^ (y[i] || 0);
  return diff === 0;
}

function bearerMatches(request, expected) {
  const match = /^Bearer ([^\s]+)$/.exec(request.headers.get("authorization") || "");
  return typeof expected === "string" && expected.length >= 32 && Boolean(match) && secureEqual(match[1], expected);
}

function ownerMatches(request, env) {
  const expected = typeof env.OWNER_WEB_TOKEN === "string" ? env.OWNER_WEB_TOKEN : "";
  return expected.length >= 32 && expected !== env.AGENT_API_TOKEN && bearerMatches(request, expected);
}

async function readState(env) {
  const result = await env.DB.prepare(
    "SELECT key, value FROM panel_state WHERE key IN (?, ?, ?, ?, ?, ?)"
  ).bind(...STATE_KEYS).all();
  return new Map((result?.results || []).map((row) => [row.key, row.value]));
}

async function upsertState(env, key, value) {
  await env.DB.prepare(UPSERT_STATE).bind(key, String(value)).run();
}

async function touchPhoneSeen(env, now = Date.now()) {
  if (!env.DB || now - lastPhoneSeenWriteAt < PHONE_SEEN_WRITE_MS) return false;
  try {
    await upsertState(env, "phone_last_seen", new Date(now).toISOString());
    lastPhoneSeenWriteAt = now;
    return true;
  } catch {
    return false;
  }
}

function statusBody(state, env) {
  return {
    ok: true,
    relay_secret_set: typeof env.PHONE_RELAY_SECRET === "string" && env.PHONE_RELAY_SECRET.length >= 32,
    bridge_on: state.get("bridge_on") === "true",
    bridge_url: state.get("bridge_url") || "",
    phone_last_seen: state.get("phone_last_seen") || null,
    bot_kind: state.get("bot_kind") || "api",
    last_ok: state.get("bridge_last_ok") || null,
    last_error: state.get("bridge_last_error") || null,
  };
}

async function readJsonObject(request) {
  if (Number(request.headers.get("content-length") || 0) > MAX_BODY_BYTES) return null;
  let body;
  try { body = await request.json(); } catch { return null; }
  return body && typeof body === "object" && !Array.isArray(body) ? body : null;
}

export async function handleBridgeApi(request, env) {
  const url = new URL(request.url);
  const path = url.pathname;
  if (!env.DB) return json({ ok: false, error: "db_missing" }, 503);

  if (path === "/api/bridge/status") {
    if (request.method !== "GET") return json({ ok: false, error: "method_not_allowed" }, 405);
    if (!bearerMatches(request, env.AGENT_API_TOKEN)) return json({ ok: false, error: "unauthorized" }, 401);
    let state;
    try {
      state = await readState(env);
      const phoneSecret = request.headers.get("x-relay-secret") || "";
      if (
        typeof env.PHONE_RELAY_SECRET === "string" &&
        env.PHONE_RELAY_SECRET.length >= 32 &&
        secureEqual(phoneSecret, env.PHONE_RELAY_SECRET)
      ) {
        await touchPhoneSeen(env);
        state = await readState(env);
      }
    } catch {
      return json({ ok: false, error: "bridge_state_unavailable" }, 503);
    }
    return json(statusBody(state, env));
  }

  if (path === "/api/bridge/heartbeat") {
    if (request.method !== "POST") return json({ ok: false, error: "method_not_allowed" }, 405);
    const expected = typeof env.PHONE_RELAY_SECRET === "string" ? env.PHONE_RELAY_SECRET : "";
    if (expected.length < 32 || !secureEqual(request.headers.get("x-relay-secret") || "", expected)) {
      return json({ ok: false, error: "unauthorized" }, 401);
    }
    let state;
    try { state = await readState(env); }
    catch { return json({ ok: false, error: "bridge_state_unavailable" }, 503); }
    await touchPhoneSeen(env);
    return json({ ok: true, bridge_on: state.get("bridge_on") === "true" });
  }

  if (path === "/api/bridge/connection") {
    if (request.method !== "GET") return json({ ok: false, error: "method_not_allowed" }, 405);
    if (!bearerMatches(request, env.AGENT_API_TOKEN)) return json({ ok: false, error: "unauthorized" }, 401);
    const notSent = "FROM automation_queue WHERE platform = 'tiktok' AND substr(last_error_code,1,9) = 'not_sent_'";
    try {
      const row = await env.DB.prepare(
        "SELECT (SELECT COUNT(*) " + notSent + " AND status = 'queued') AS waiting, " +
        "(SELECT COUNT(*) " + notSent + " AND status = 'failed') AS stopped, " +
        "(SELECT MAX(sent_at) FROM automation_queue WHERE status = 'sent') AS last_sent_at, " +
        "(SELECT last_error_code " + notSent + " AND status IN ('queued','failed') ORDER BY updated_at DESC LIMIT 1) AS last_error, " +
        "(SELECT updated_at " + notSent + " AND status IN ('queued','failed') ORDER BY updated_at DESC LIMIT 1) AS last_error_at"
      ).first();
      return json({ ok: true, queue: {
        waiting: Number(row?.waiting || 0), stopped: Number(row?.stopped || 0),
        last_sent_at: row?.last_sent_at || null,
        last_error: row?.last_error || null, last_error_at: row?.last_error_at || null,
      } });
    } catch {
      return json({ ok: false, error: "connection_status_unavailable" }, 503);
    }
  }

  if (path === "/api/bridge/config") {
    if (request.method !== "POST") return json({ ok: false, error: "method_not_allowed" }, 405);
    if (!ownerMatches(request, env)) return json({ ok: false, error: "owner_required" }, 403);
    const body = await readJsonObject(request);
    if (!body) return json({ ok: false, error: "invalid_json" }, 400);
    if (body.on !== undefined && typeof body.on !== "boolean") return json({ ok: false, error: "invalid_bridge_state" }, 400);
    if (body.bot_kind !== undefined && body.bot_kind !== "api") {
      return json({ ok: false, error: "bot_kind_unavailable" }, 400);
    }
    let oldState;
    try { oldState = await readState(env); }
    catch { return json({ ok: false, error: "bridge_state_unavailable" }, 503); }
    const on = body.on === undefined ? oldState.get("bridge_on") === "true" : body.on;
    const bridgeUrl = body.url === undefined ? (oldState.get("bridge_url") || "") : body.url;
    if (typeof bridgeUrl !== "string" || (bridgeUrl !== "" && !isBridgeUrl(bridgeUrl)) || (on && !isBridgeUrl(bridgeUrl))) {
      return json({ ok: false, error: "invalid_bridge_url" }, 400);
    }
    if (body.url !== undefined && !isBridgeUrl(bridgeUrl)) return json({ ok: false, error: "invalid_bridge_url" }, 400);

    const details = JSON.stringify({
      bridge_on: on,
      bot_kind: "api",
      bridge_host: isBridgeUrl(bridgeUrl) ? new URL(bridgeUrl).hostname : null,
    }).slice(0, 900);
    const changed = [
      ["bridge_on", on ? "true" : "false"],
      ["bridge_url", bridgeUrl],
      ["bot_kind", "api"],
    ].filter(([key, value]) => oldState.get(key) !== value);
    try {
      if (changed.length) {
        const statements = changed.map(([key, value]) => env.DB.prepare(UPSERT_STATE).bind(key, value));
        statements.push(env.DB.prepare(
          "INSERT INTO brain_events (item_id, level, code, details_json) SELECT NULL, 'info', 'bridge_config', ? WHERE changes() > 0"
        ).bind(details));
        await env.DB.batch(statements);
      }
    } catch {
      return json({ ok: false, error: "bridge_config_write_failed" }, 500);
    }
    return json({ ok: true, bridge_on: on, bridge_url: bridgeUrl, bot_kind: "api" });
  }

  if (path === "/api/bridge/test") {
    if (request.method !== "POST") return json({ ok: false, error: "method_not_allowed" }, 405);
    if (!ownerMatches(request, env)) return json({ ok: false, error: "owner_required" }, 403);
    let state;
    try { state = await readState(env); }
    catch { return json({ ok: false, error: "bridge_state_unavailable" }, 503); }
    const bridgeUrl = state.get("bridge_url") || "";
    const secret = env.PHONE_RELAY_SECRET;
    if (!isBridgeUrl(bridgeUrl)) return json({ ok: false, error: "invalid_bridge_url" }, 400);
    if (typeof secret !== "string" || secret.length < 32) return json({ ok: false, error: "phone_relay_secret_missing" }, 503);
    const started = Date.now();
    let ok = false;
    let status = null;
    try {
      const response = await fetch(bridgeUrl.replace(/\/$/, "") + "/health", {
        method: "GET",
        headers: { "x-relay-secret": secret },
        signal: AbortSignal.timeout(8000),
      });
      status = response.status;
      ok = response.ok;
    } catch {
      status = null;
      ok = false;
    }
    const ms = Math.max(0, Date.now() - started);
    try {
      await upsertState(env, ok ? "bridge_last_ok" : "bridge_last_error", new Date().toISOString());
    } catch {
      // The health result remains useful even if the diagnostic timestamp cannot be stored.
    }
    return json({ ok, status, ms });
  }

  return json({ ok: false, error: "not_found" }, 404);
}

export async function handleBridgeIn(request, env, ctx, processUpdate) {
  if (request.method !== "POST") return json({ ok: false, error: "method_not_allowed" }, 405);
  const expected = typeof env.PHONE_RELAY_SECRET === "string" ? env.PHONE_RELAY_SECRET : "";
  const supplied = request.headers.get("x-relay-secret") || "";
  if (expected.length < 32 || !secureEqual(supplied, expected)) return json({ ok: false, error: "unauthorized" }, 401);
  if (!env.DB) return json({ ok: false, error: "db_missing" }, 503);
  if (Number(request.headers.get("content-length") || 0) > MAX_BODY_BYTES) return json({ ok: false, error: "too_large" }, 413);
  let state;
  try { state = await readState(env); }
  catch { return json({ ok: false, error: "bridge_state_unavailable" }, 503); }
  if (state.get("bridge_on") !== "true" || !isBridgeUrl(state.get("bridge_url"))) {
    return json({ ok: false, error: "bridge_off" }, 403);
  }
  const update = await readJsonObject(request);
  if (!update) return json({ ok: false, error: "invalid_update" }, 400);
  await touchPhoneSeen(env);
  ctx.waitUntil(Promise.resolve().then(() => processUpdate(update)).catch(() => {}));
  return json({ ok: true });
}

export function resetBridgeApiForTests() {
  lastPhoneSeenWriteAt = 0;
}
