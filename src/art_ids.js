import { logRubikaFailure } from "./error_log.js";
import { rubikaRoute } from "./rubika_base.js";
// Owner-PV id cards: name, username, internal number and the long user id (tap-to-copy via Mono).
// No emoji on purpose: metadata offsets stay unambiguous. Ids are shown ONLY in the owner PV.
const MAX_TEXT = 3000;
const MAX_ROWS = 100;

async function rb(env, method, payload) {
  let route;
  try {
    route = await rubikaRoute(env);
    const headers = { "content-type": "application/json", ...(route.secret ? { "x-relay-secret": route.secret } : {}) };
    const res = await fetch(route.base + "/" + env.RUBIKA_TOKEN + "/" + method, {
      method: "POST", headers,
      body: JSON.stringify(payload), signal: AbortSignal.timeout(10000),
    });
    const data = await res.json().catch(() => null);
    const ok = res.ok && data && data.status === "OK";
    if (!ok) await logRubikaFailure(env, "art", method, { route, res, data });
    return { ok, data };
  } catch (error) { await logRubikaFailure(env, "art", method, { route, error }); return { ok: false, data: null }; }
}

export function buildMono(chunks) {
  let text = "";
  const parts = [];
  for (const chunk of chunks) {
    if (typeof chunk === "string") text += chunk;
    else { parts.push({ type: "Mono", from_index: text.length, length: chunk.mono.length }); text += chunk.mono; }
  }
  return { text, parts };
}

const statusOf = (m) => (Number(m.blocked) ? (Number(m.block_until) > 0 ? "مسدود موقت" : "مسدود") : "فعال");

export function idCardChunks(member) {
  return [
    "مشخصات عضو (آرت)\nنام: ", member.display || "—",
    "\nیوزرنیم: ", member.username ? "@" + member.username : "ندارد",
    "\nشمارهٔ داخلی: #", String(member.id),
    "\nشناسه (با یک ضربه کپی می‌شود):\n", member.user_guid ? { mono: member.user_guid } : "نامشخص (هنوز پیامی ندیده‌ام)",
    "\nسهمیه: ", String(member.quota), " | وضعیت: ", statusOf(member),
  ];
}

export function idListBatches(rows) {
  const batches = [];
  let chunks = ["فهرست اعضای آرت (" + rows.length + ")\n"];
  let size = chunks[0].length;
  for (const m of rows) {
    const block = [
      "\n#", String(m.id), " | ", m.display || "—", " | ", m.username ? "@" + m.username : "بدون یوزرنیم",
      " | سهمیه ", String(m.quota), " | ", statusOf(m), "\n", m.user_guid ? { mono: m.user_guid } : "شناسه نامشخص", "\n",
    ];
    const len = block.reduce((n, c) => n + (typeof c === "string" ? c.length : c.mono.length), 0);
    if (size + len > MAX_TEXT && chunks.length > 1) { batches.push(chunks); chunks = []; size = 0; }
    chunks.push(...block);
    size += len;
  }
  batches.push(chunks);
  return batches;
}

async function sendBuilt(env, chat, chunks) {
  const { text, parts } = buildMono(chunks);
  if (parts.length) {
    const sent = await rb(env, "sendMessage", { chat_id: chat, text, metadata: { meta_data_parts: parts } });
    if (sent.ok) return sent;
  }
  return rb(env, "sendMessage", { chat_id: chat, text });
}

export async function sendIdCard(env, chat, member) {
  return sendBuilt(env, chat, idCardChunks(member));
}

export async function sendIdList(env, chat) {
  const rows = (await env.DB.prepare("SELECT id, username, display, user_guid, quota, blocked, block_until FROM art_members ORDER BY id DESC LIMIT ?").bind(MAX_ROWS).all()).results || [];
  if (!rows.length) return rb(env, "sendMessage", { chat_id: chat, text: "هنوز عضوی ثبت نشده." });
  let last = null;
  for (const batch of idListBatches(rows)) last = await sendBuilt(env, chat, batch);
  return last;
}
