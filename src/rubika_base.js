const DEFAULT_BASE = "https://botapi.rubika.ir/v3";
const CACHE_MS = 30_000;
const CACHE_KEY = Symbol.for("rubika-agent.rubikaRouteCache");
const getCache = () => globalThis[CACHE_KEY] || null;
const setCache = (value) => { globalThis[CACHE_KEY] = value; };

export function isBridgeUrl(u) {
  return /^https:\/\/[a-z0-9-]{1,63}\.trycloudflare\.com\/?$/.test(String(u || ""));
}

async function loadRoute(db, secretValue) {
  let value = { base: DEFAULT_BASE, secret: "", bridge: false };
  if (db) {
    try {
      const result = await db.prepare(
        "SELECT key AS k, value AS v FROM panel_state WHERE key IN (?, ?)"
      ).bind("bridge_on", "bridge_url").all();
      const state = new Map((result?.results || []).map((row) => [row.k, row.v]));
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
  return value;
}

export async function rubikaRoute(env) {
  const db = env?.DB;
  const secretValue = env?.PHONE_RELAY_SECRET;
  const now = Date.now();
  const cached = getCache();

  if (cached && cached.db === db && cached.secretValue === secretValue && now < cached.expiresAt) {
    return cached.promise;
  }

  const promise = loadRoute(db, secretValue);
  setCache({ db, secretValue, expiresAt: now + CACHE_MS, promise });
  return promise;
}

export function resetRubikaRouteForTests() {
  setCache(null);
}
