// Owner command "/تست ابزارها": a real upload test of the song finders and the downloader, run now on GitHub Actions
// (workflow tools-test.yml, agent/source/tools_test.py). Test files go only to the owner's private chat.
// The state is one panel_state row (no new table); a test ends by result, abort or expiry.
import { rb } from "./song_intake.js";
import { ctEq, getState, setState, botStopped } from "./tg_intake.js";
import { describeUpload, forceUpload } from "./upload_mode.js";
import { logError } from "./error_log.js";

const DEFAULT_GROUP = "g0HOrsP0541eac40b98b1ac48a542eac";
const WORKFLOW = "tools-test.yml";
const KEY = "tools_test";
export const TEST_TTL_MS = 20 * 60 * 1000;
const FEATURES = [["song", "🎵 آهنگ (// و ///)"], ["dl", "📥 دانلودر"]];
const OUTCOMES = {
  ok: "✅ موفق؛ ارسال مستقیم",
  upload_failed: "❌ آپلود نشد؛ فقط لینک MEGA",
  refused: "❌ روبیکا ارسال را رد کرد؛ فقط لینک MEGA",
  uncertain: "⚠️ نتیجه نامعلوم؛ دوباره ارسال نشد و حالت تغییر نکرد",
  setup_failed: "⚠️ فایل آزمایشی ساخته نشد؛ حالت تغییر نکرد",
};
const json = (body, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

export function parseToolsTestCommand(text) {
  const t = String(text || "").replace(/[\u200c\u200e\u200f]/g, " ").replace(/ي/g, "ی").replace(/\s+/g, " ").trim().toLowerCase();
  return /^\/(?:تست[ _]ابزارها|test[ _]tools)$/.test(t);
}

const load = async (env) => {
  const raw = await getState(env, KEY);
  try { return { raw, test: JSON.parse(raw || "null") }; } catch { return { raw, test: null }; }
};
// Compare-and-swap, so two callers never claim or finish the same test.
const swap = async (env, raw, test) => (await env.DB.prepare("UPDATE panel_state SET value = ?, updated_at = datetime('now') WHERE key = ? AND value = ?")
  .bind(JSON.stringify(test), KEY, raw).run()).meta?.changes === 1;
const ownerChat = async (env) => (await env.DB.prepare("SELECT chat_id FROM panel_owner WHERE id = 1").first())?.chat_id || null;

async function report(env, test) {
  const chat = await ownerChat(env);
  if (!chat) return;
  const route = Object.values(test.results)[0]?.route;
  const lines = ["🧪 نتیجهٔ تست ابزارها" + (route ? " (مسیر: " + (route === "bridge" ? "پل" : "بدون پل") + ")" : "")];
  for (const [feature, name] of FEATURES) lines.push(name + ": " + (OUTCOMES[test.results[feature]?.outcome] || "⚠️ تست اجرا نشد یا نتیجه نرسید؛ حالت تغییر نکرد"));
  lines.push("", "آهنگ — " + (await describeUpload(env, "song")), "دانلودر — " + (await describeUpload(env, "dl")));
  await rb(env, "sendMessage", { chat_id: chat, text: lines.join("\n") });
}

async function finish(env, raw, test) {
  if (!(await swap(env, raw, { ...test, status: "done" }))) return false;
  await report(env, test);
  return true;
}

export async function settleToolsTest(env, now = Date.now()) {
  if (!env?.DB) return false;
  const { raw, test } = await load(env);
  if (!test || test.status === "done" || test.at >= now - TEST_TTL_MS) return false;
  return finish(env, raw, test);
}

async function dispatch(env) {
  const token = typeof env?.GITHUB_DISPATCH_TOKEN === "string" ? env.GITHUB_DISPATCH_TOKEN.trim() : "";
  if (!token) return false;
  try {
    const res = await fetch("https://api.github.com/repos/hosseinasgari898989-dev/rubika-agent/actions/workflows/" + WORKFLOW + "/dispatches", {
      method: "POST",
      headers: { "User-Agent": "rubika-agent-worker", Accept: "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", Authorization: "Bearer " + token, "Content-Type": "application/json" },
      body: JSON.stringify({ ref: "main" }), signal: AbortSignal.timeout(4000),
    });
    return res.ok;
  } catch { return false; }
}

// Returns the short answer for the chat where the owner typed the command.
export async function startToolsTest(env, now = Date.now()) {
  if (!(await ownerChat(env))) return "❌ پیوی مالک ثبت نشده است.";
  if (await botStopped(env)) return "⛔ ربات خاموش است یا انتشار متوقف شده؛ تست انجام نشد.";
  await settleToolsTest(env, now);
  const { test } = await load(env);
  if (test && test.status !== "done") return "⏳ یک تست در حال اجراست؛ منتظر نتیجه‌اش بمان.";
  const next = { id: now, at: now, status: "queued", results: {} };
  await setState(env, KEY, JSON.stringify(next));
  if (await dispatch(env)) return "🧪 تست آپلود شروع شد؛ نتیجه در پیوی مالک می‌آید (چند دقیقه).";
  await setState(env, KEY, JSON.stringify({ ...next, status: "done" }));
  return "❌ شروع تست ممکن نشد؛ کمی بعد دوباره امتحان کن.";
}

export async function handleToolsGroup(env, ctx, ev) {
  if (!env.DB || !env.RUBIKA_TOKEN || ev.kind !== "text" || !ev.mid || !ev.sender || ev.botAuthored) return false;
  if (!parseToolsTestCommand(ev.text) || !ctEq(ev.chat, env.RUBIKA_ART_GROUP_ID || DEFAULT_GROUP)) return false;
  const owner = await getState(env, "owner_user_guid");
  if (owner && ctEq(owner, ev.sender)) ctx.waitUntil(runToolsCommand(env, ev));
  return true;
}

export async function runToolsCommand(env, ev) {
  try {
    const first = await env.DB.prepare("INSERT OR IGNORE INTO panel_events(event_key) VALUES(?)").bind("toolstest|" + ev.chat + "|" + ev.mid).run();
    if (first.meta?.changes !== 1) return;
    const text = await startToolsTest(env);
    await rb(env, "sendMessage", { chat_id: ev.chat, reply_to_message_id: ev.mid, text });
  } catch (error) {
    await logError(env, { source: "worker", feature: "tools", stage: "command", error: error?.name });
  }
}

export async function handleToolsApi(request, env) {
  const url = new URL(request.url);
  if (!url.pathname.startsWith("/api/tools/")) return null;
  const token = String(env.AGENT_API_TOKEN || "");
  if (request.method !== "POST" || token.length < 32 || !ctEq(request.headers.get("authorization") || "", "Bearer " + token)) return json({ ok: false, error: "unauthorized" }, 401);
  let body;
  try { body = await request.json(); } catch { return json({ ok: false, error: "bad_json" }, 400); }
  const action = url.pathname.slice("/api/tools/".length);
  const now = Date.now();
  await settleToolsTest(env, now);
  const { raw, test } = await load(env);
  if (action === "next") {
    // Claimed once: a re-run of the workflow can never send the test files again.
    if (!test || test.status !== "queued" || (await botStopped(env)) || !(await swap(env, raw, { ...test, status: "running" }))) return json({ ok: true, test: null });
    return json({ ok: true, test: { id: test.id, chat_id: await ownerChat(env) } });
  }
  if (action === "abort") return json({ ok: true, updated: Boolean(test && test.status !== "done" && (await finish(env, raw, test))) });
  if (action !== "result") return json({ ok: false, error: "not_found" }, 404);
  const { feature, outcome, route } = body || {};
  if (!FEATURES.some(([f]) => f === feature) || !Object.hasOwn(OUTCOMES, outcome) || !["direct", "bridge"].includes(route)) return json({ ok: false, error: "bad_request" }, 400);
  if (!test || test.status !== "running" || test.id !== body.id || test.results[feature]) return json({ ok: true, updated: false });
  const updated = { ...test, results: { ...test.results, [feature]: { outcome, route } } };
  if (!(await swap(env, raw, updated))) return json({ ok: true, updated: false });
  if (outcome === "ok") await forceUpload(env, feature, route, true, now);
  else if (outcome === "upload_failed" || outcome === "refused") await forceUpload(env, feature, route, false, now);
  if (FEATURES.every(([f]) => updated.results[f])) await finish(env, JSON.stringify(updated), updated);
  return json({ ok: true, updated: true });
}
