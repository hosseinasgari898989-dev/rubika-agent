// Group side of the art intake: remembers who sent which group message (3 days) so the owner can
// reply to a member's message in the group with /دسترسی N, and creates a pending grant by u0 id.
import { safeEqual } from "./owner_panel.js";
import { memberLabel, parseOwnerCommand } from "./art_logic.js";
import { ensureTables, grant } from "./art_intake.js";

const RUBIKA_API = "https://botapi.rubika.ir/v3";
const DEFAULT_GROUP = "g0HOrsP0541eac40b98b1ac48a542eac";
const GROUP_COMMANDS = new Set(["grant", "revoke", "block", "unblock"]);
const KEEP_MS = 3 * 24 * 3600 * 1000;
let groupTableReady = false;

async function rb(env, method, payload) {
  try {
    const res = await fetch(RUBIKA_API + "/" + env.RUBIKA_TOKEN + "/" + method, {
      method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify(payload), signal: AbortSignal.timeout(10000),
    });
    const data = await res.json().catch(() => null);
    return { ok: res.ok && data && data.status === "OK", data };
  } catch { return { ok: false, data: null }; }
}

async function ensureGroupTable(env) {
  if (groupTableReady) return;
  await env.DB.prepare("CREATE TABLE IF NOT EXISTS art_group_msgs (chat_id TEXT NOT NULL, message_id TEXT NOT NULL, sender TEXT NOT NULL, created_at INTEGER NOT NULL, PRIMARY KEY (chat_id, message_id))").run();
  groupTableReady = true;
}

async function remember(env, ev) {
  await env.DB.prepare("INSERT OR REPLACE INTO art_group_msgs (chat_id, message_id, sender, created_at) VALUES (?, ?, ?, ?)").bind(ev.chat, ev.mid, ev.sender, Date.now()).run();
  if (Math.random() < 0.02) await env.DB.prepare("DELETE FROM art_group_msgs WHERE created_at < ?").bind(Date.now() - KEEP_MS).run();
}

async function memberByGuid(env, guid) {
  let member = await env.DB.prepare("SELECT * FROM art_members WHERE user_guid = ? ORDER BY (chat_id LIKE 'u:%') ASC, id ASC LIMIT 1").bind(guid).first();
  if (!member) {
    await env.DB.prepare("INSERT OR IGNORE INTO art_members (chat_id, user_guid) VALUES (?, ?)").bind("u:" + guid, guid).run();
    member = await env.DB.prepare("SELECT * FROM art_members WHERE chat_id = ?").bind("u:" + guid).first();
  }
  if (member && !member.username) {
    const info = await rb(env, "getChat", { chat_id: guid });
    const c = (info.data && info.data.data && (info.data.data.chat || info.data.data)) || {};
    const username = typeof c.username === "string" ? c.username.replace(/[^A-Za-z0-9_.]/g, "").slice(0, 64) : "";
    const display = [c.first_name, c.last_name].filter((v) => typeof v === "string" && v).join(" ").slice(0, 60);
    if (username || display) {
      await env.DB.prepare("UPDATE art_members SET username = COALESCE(?, username), display = COALESCE(?, display) WHERE id = ?").bind(username || null, display || null, member.id).run();
      member = await env.DB.prepare("SELECT * FROM art_members WHERE id = ?").bind(member.id).first();
    }
  }
  return member;
}

async function resolveByTarget(env, target) {
  if (target && target[0] === "#") return env.DB.prepare("SELECT * FROM art_members WHERE id = ?").bind(Number(target.slice(1)) || 0).first();
  if (target && target[0] === "@") return env.DB.prepare("SELECT * FROM art_members WHERE lower(username) = ?").bind(target.slice(1).toLowerCase()).first();
  return null;
}

// Returns true when the event was consumed; false lets the normal panel see it.
export async function handleArtGroup(env, ctx, ev) {
  const group = env.RUBIKA_ART_GROUP_ID || DEFAULT_GROUP;
  if (ev.kind !== "text" || !ev.mid || !ev.sender || !safeEqual(ev.chat, group)) return false;
  await ensureTables(env);
  await ensureGroupTable(env);
  ctx.waitUntil(remember(env, ev).catch(() => {}));
  const cmd = parseOwnerCommand(ev.text);
  if (!cmd || !GROUP_COMMANDS.has(cmd.cmd)) return false;
  const ownerGuid = (await env.DB.prepare("SELECT value FROM panel_state WHERE key = 'owner_user_guid'").first())?.value || "";
  if (!ownerGuid || !safeEqual(ownerGuid, ev.sender)) return false;
  const fresh = await env.DB.prepare("INSERT OR IGNORE INTO panel_events(event_key) VALUES(?)").bind("artg|" + ev.chat + "|" + ev.mid).run();
  if (fresh.meta?.changes !== 1) return true;
  const say = (text) => rb(env, "sendMessage", { chat_id: ev.chat, text, ...(ev.mid ? { reply_to_message_id: ev.mid } : {}) });
  let member = null;
  if (ev.replyTo) {
    const row = await env.DB.prepare("SELECT sender FROM art_group_msgs WHERE chat_id = ? AND message_id = ?").bind(ev.chat, ev.replyTo).first();
    if (!row) { await say("فرستندهٔ آن پیام را نمی‌شناسم (پیام قدیمی است)؛ با @یوزرنیم یا #شماره مشخص کن."); return true; }
    member = await memberByGuid(env, row.sender);
  } else if (cmd.target) {
    member = await resolveByTarget(env, cmd.target);
  }
  if (!member) { await say("روی پیام عضو ریپلای کن و بنویس: /دسترسی 2 (یا با @یوزرنیم / #شماره)."); return true; }
  if (cmd.cmd === "grant") await grant(env, ev.chat, member, cmd.n || 1, "\nبرای ارسال، عکس را در پیوی ربات بفرست.");
  else if (cmd.cmd === "revoke") { await env.DB.prepare("UPDATE art_members SET quota = 0 WHERE id = ?").bind(member.id).run(); await say("سهمیهٔ " + memberLabel(member) + " صفر شد."); }
  else if (cmd.cmd === "block") { await env.DB.prepare("UPDATE art_members SET blocked = 1, quota = 0 WHERE id = ?").bind(member.id).run(); await say("⛔ " + memberLabel(member) + " مسدود شد."); }
  else { await env.DB.prepare("UPDATE art_members SET blocked = 0, mute_count = 0, muted_until = 0 WHERE id = ?").bind(member.id).run(); await say("✅ مسدودیت " + memberLabel(member) + " برداشته شد."); }
  await rb(env, "deleteMessage", { chat_id: ev.chat, message_id: ev.mid });
  return true;
}
