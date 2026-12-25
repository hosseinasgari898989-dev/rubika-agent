// Smart upload fallback. Per feature (dl, song) and per route (direct, bridge):
// after FAILS_TO_LINK failed jobs in a row only links are sent; one real request probes the direct upload again
// after a growing wait. State lives in panel_state (no new table).
export const FAILS_TO_LINK = 2;
export const DELAYS_MS = [30, 60, 120, 240, 360].map((m) => m * 60000);
export const STABLE_SUCCESSES = 3;
const ROUTES = ["direct", "bridge"];
const keyOf = (feature, route) => "upload_mode|" + feature + "|" + route;
const fresh = () => ({ fails: 0, link: false, next: 0, level: -1, ok: 0 });

async function load(env, feature) {
  const rows = (await env.DB.prepare("SELECT key AS k, value AS v FROM panel_state WHERE key IN (?, ?)")
    .bind(keyOf(feature, "direct"), keyOf(feature, "bridge")).all()).results || [];
  const map = new Map(rows.map((r) => [r.k, r.v]));
  const out = {};
  for (const route of ROUTES) {
    let state = fresh();
    try { state = { ...state, ...JSON.parse(map.get(keyOf(feature, route)) || "{}") }; } catch { /* start fresh */ }
    out[route] = state;
  }
  return out;
}

export function nextState(state, ok, now) {
  const s = { ...fresh(), ...state };
  if (ok) {
    s.fails = 0; s.link = false; s.next = 0; s.ok += 1;
    if (s.ok >= STABLE_SUCCESSES) s.level = -1; // stable again: the next outage starts at the shortest wait
    return s;
  }
  s.ok = 0; s.fails += 1;
  // A failed probe, or FAILS_TO_LINK failures in a row. The wait grows while the upload keeps flapping.
  if (s.link || s.fails >= FAILS_TO_LINK) {
    s.link = true;
    s.level = Math.min(s.level + 1, DELAYS_MS.length - 1);
    s.next = now + DELAYS_MS[s.level];
  }
  return s;
}

const modeOf = (state, now) => (!state.link ? "direct" : now >= state.next ? "probe" : "link");

export async function uploadModes(env, feature, now = Date.now()) {
  try {
    const states = await load(env, feature);
    return { direct: modeOf(states.direct, now), bridge: modeOf(states.bridge, now) };
  } catch { return { direct: "direct", bridge: "direct" }; }
}

export async function recordUpload(env, feature, route, ok, now = Date.now()) {
  if (!ROUTES.includes(route)) return;
  try {
    const states = await load(env, feature);
    const before = states[route];
    if (ok && !before.link && !before.fails && before.level === -1) return; // healthy stays healthy: no write
    await env.DB.prepare("INSERT INTO panel_state(key,value,updated_at) VALUES(?,?,datetime('now')) ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at")
      .bind(keyOf(feature, route), JSON.stringify(nextState(before, ok, now))).run();
  } catch { /* mode tracking must never break a delivery */ }
}

// The owner's live upload test ("/تست ابزارها") decides the mode at once, without waiting for the retry timer.
export async function forceUpload(env, feature, route, ok, now = Date.now()) {
  if (!ROUTES.includes(route)) return;
  const before = (await load(env, feature))[route];
  // A failed test switches to link-only immediately; a good one returns to direct upload.
  const after = ok ? { ...fresh(), ok: 1 } : nextState({ ...before, fails: Math.max(before.fails, FAILS_TO_LINK - 1) }, false, now);
  await env.DB.prepare("INSERT INTO panel_state(key,value,updated_at) VALUES(?,?,datetime('now')) ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at")
    .bind(keyOf(feature, route), JSON.stringify(after)).run();
}

// One status line for /ابزارها and the status commands.
export async function describeUpload(env, feature, now = Date.now()) {
  let states;
  try { states = await load(env, feature); } catch { return "• ارسال: نامعلوم"; }
  const part = (route, name) => {
    const s = states[route];
    if (!s.link) return name + ": آپلود ✅";
    const wait = Math.max(0, Math.ceil((s.next - now) / 60000));
    return name + ": فقط لینک 🔗 (" + (wait ? "تست دوباره تا " + wait + " دقیقهٔ دیگر" : "درخواست بعدی تست می‌شود") + ")";
  };
  return "• ارسال — " + part("direct", "بدون پل") + " | " + part("bridge", "پل");
}
