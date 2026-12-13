const DEFAULT_BASE = "https://botapi.rubika.ir/v3";
const CACHE_MS = 30_000;

let routeCache = null;

export function isBridgeUrl(u) {
  return /^https:\/\/[a-z0-9-]{1,63}\.trycloudflare\.com\/?$/.test(String(u || ""));
}

export async function rubikaRoute(env) {
  const db = env?.DB;
  const secretValue = env?.PHONE_RELAY_SECRET;
  const now = Date.now();

  if (
    routeCache &&
    routeCache.db === db &&
    routeCache.secretValue === secretValue &&
    now < routeCache.expiresAt
  ) {
    return routeCache.value;
  }

  let value = { base: DEFAULT_BASE, secret: "", bridge: false };
  if (db) {
    try {
      const result = await db.prepare(
        "SELECT key, value FROM panel_state WHERE key IN (?, ?)"
      ).bind("bridge_on", "bridge_url").all();
      const state = new Map((result?.results || []).map((row) => [row.key, row.value]));
      const bridgeUrl = state.get("bridge_url");
      if (
        state.get("bridge_on") === "true" &&
        isBridgeUrl(bridgeUrl) &&
        typeof secretValue === "string" &&
        secretValue.length >= 32
      ) {
        value = {
          base: String(bridgeUrl).replace(/\/$/, "") + "/v3",
          secret: secretValue,
          bridge: true,
        };
      }
    } catch {
      value = { base: DEFAULT_BASE, secret: "", bridge: false };
    }
  }

  routeCache = { db, secretValue, expiresAt: now + CACHE_MS, value };
  return value;
}

export function resetRubikaRouteForTests() {
  routeCache = null;
}
