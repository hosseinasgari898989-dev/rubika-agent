// Group side of the art intake: remembers who sent which group message (3 days) so the owner can
// reply to a member's message in the group with /دسترسی N, and creates a pending grant by u0 id.
import { logRubikaFailure } from "./error_log.js";
import { safeEqual } from "./owner_panel.js";
import { clampQuota, durationLabel, memberLabel, parseOwnerCommand } from "./art_logic.js";
import { ensureTables } from "./art_intake.js";
import { sendIdCard, sendIdList } from "./art_ids.js";
import { rubikaRoute } from "./rubika_base.js";

const DEFAULT_GROUP = "g0HOrsP0541eac40b98b1ac48a542eac";
const GROUP_COMMANDS = new Set(["grant", "revoke", "block", "unblock", "members", "idinfo", "idlist"]);
const KEEP_MS = 3 * 24 * 3600 * 1000;
const GUIDE_WORDS = new Set(["/راهنما", "/آرت", "/راهنمای_آرت", "/سهمیه"]);
const GROUP_GUIDE = [
  "🎨 ارسال آرت به کانال",
  "• مالک روی پیام تو ریپلای می‌کند و سهمیهٔ ارسال می‌دهد.",
  "• بعد عکس آرتت (jpg / png / webp) را در پیوی ربات بفرست.",
  "• هر آرت فقط با تأیید مالک منتشر می‌شود و نام‌کاربری تو زیرش می‌آید.",
  "• /سهمیه — سهمیهٔ باقی‌ماندهٔ من",
].join("\n");
const OWNER_GROUP_GUIDE = [
  "🎛 راهنمای مالک (آرت)",
  "روی پیام عضو ریپلای کن و بنویس:",
  "• /دسترسی ۲ — ۲ ارسال آرت به سهمیهٔ او اضافه می‌شود",
  "• /حذف دسترسی — سهمیه صفر می‌شود",
  "• /مسدود — مسدود دائمی؛ /مسدود ۲ روز یا /مسدود ۳ ساعت — موقت",
  "• /انبن — رفع مسدودیت",
  "بدون ریپلای: همین دستورها با @یوزرنیم یا #شماره (مثلاً /دسترسی @name ۲)",
  "• /لیست — فهرست اعضا با سهمیه و وضعیت",
  "• /سهمیه — سهمیهٔ خودت؛ /راهنما — این راهنما (برای بقیه راهنمای عضو)",
  "در پیوی ربات: همین دستورها + /لیست_ارسال (آرت‌های در انتظار) و /پیگیری @یوزر",
  "هر آرت در پیوی با دکمه‌های تأیید / رد / تأیید بدون نام می‌آید.",
].join("\n");
let groupTableReady = false;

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

async function ensureGroupTable(env) {
  if (groupTableReady) return;
  await env.DB.prepare("CREATE TABLE IF NOT EXISTS art_group_msgs (chat_id TEXT NOT NULL, message_id TEXT NOT NULL, sender TEXT NOT NULL, created_at INTEGER NOT NULL, PRIMARY KEY (chat_id, message_id))").run();
  groupTableReady = true;
}

async function remember(env, ev) {
  await env.DB.prepare("INSERT OR REPLACE INTO art_group_msgs (chat_id, message_id, sender, created_at) VALUES (?, ?, ?, ?)").bind(ev.chat, ev.mid, ev.sender, Date.now()).run();
  if (Math.random() < 0.02) await env.DB.prepare("DELETE FROM art_group_msgs WHERE created_at < ?").bind(Date.now() - KEEP_MS).run();
}

export async function memberByGuid(env, guid) {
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

export async function resolveByTarget(env, target) {
  if (/^u0/i.test(target || "")) return memberByGuid(env, target);
  if (target && target[0] === "#") return env.DB.prepare("SELECT * FROM art_members WHERE id = ?").bind(Number(target.slice(1)) || 0).first();
  if (target && target[0] === "@") return env.DB.prepare("SELECT * FROM art_members WHERE lower(username) = ?").bind(target.slice(1).toLowerCase()).first();
  return null;
}

export async function membersText(env) {
  const rows = (await env.DB.prepare("SELECT id, username, display, quota, blocked, block_until FROM art_members ORDER BY (quota > 0) DESC, id DESC LIMIT 20").all()).results || [];
  if (!rows.length) return "هنوز عضوی ثبت نشده.";
  return "👥 اعضای آرت (" + rows.length + " مورد آخر):\n" + rows.map((r) =>
    memberLabel(r) + " — سهمیه: " + r.quota + (Number(r.blocked) ? (Number(r.block_until) > 0 ? " ⛔ موقت" : " ⛔ مسدود") : "")).join("\n");
}

// Returns true when the event was consumed; false lets the normal panel see it.
export async function handleArtGroup(env, ctx, ev) {
  const group = env.RUBIKA_ART_GROUP_ID || DEFAULT_GROUP;
  if (ev.kind !== "text" || !ev.mid || !ev.sender || !safeEqual(ev.chat, group)) return false;
  await ensureTables(env);
  await ensureGroupTable(env);
  ctx.waitUntil(remember(env, ev).catch(() => {}));
  const replyTo = ev.replyTo || ev.mid;
  const send = (text, extra = {}) => rb(env, "sendMessage", { chat_id: ev.chat, text, reply_to_message_id: replyTo, ...extra });
  // Names the member: @username (clickable) or, without a username, the display name as a mention.
  const sayAbout = async (member, build) => {
    const tag = member.username ? "@" + member.username : (member.display || "عضو");
    const text = build(tag);
    if (!member.username && member.user_guid && /^u0/i.test(member.user_guid)) {
      const sent = await send(text, { metadata: { meta_data_parts: [{ type: "MentionText", from_index: text.indexOf(tag), length: tag.length, mention_text_object_guid: member.user_guid, mention_text_object_type: "User" }] } });
      if (sent.ok) return sent;
    }
    return send(text);
  };
  const word = ev.text.split(/\s+/)[0].toLowerCase();
  if (GUIDE_WORDS.has(word)) {
    if (word === "/سهمیه") {
      const mine = await env.DB.prepare("SELECT * FROM art_members WHERE user_guid = ? ORDER BY (chat_id LIKE 'u:%') ASC LIMIT 1").bind(ev.sender).first();
      const who = mine || { username: "", display: "", user_guid: ev.sender };
      await sayAbout(who, (tag) => "🎟️ " + tag + " سهمیهٔ ارسال آرت تو: " + Number((mine && mine.quota) || 0) + " ارسال");
      return true;
    }
    const guideOwner = (await env.DB.prepare("SELECT value FROM panel_state WHERE key = 'owner_user_guid'").first())?.value || "";
    if (guideOwner && safeEqual(guideOwner, ev.sender)) { await send(OWNER_GROUP_GUIDE); return true; }
    const first = await env.DB.prepare("INSERT OR IGNORE INTO panel_events(event_key) VALUES(?)").bind("artguide|" + ev.chat + "|" + Math.floor(Date.now() / 120000)).run();
    if (first.meta?.changes === 1) await send(GROUP_GUIDE);
    return true;
  }
  const cmd = parseOwnerCommand(ev.text);
  if (!cmd || !GROUP_COMMANDS.has(cmd.cmd)) return false;
  const ownerGuid = (await env.DB.prepare("SELECT value FROM panel_state WHERE key = 'owner_user_guid'").first())?.value || "";
  if (!ownerGuid || !safeEqual(ownerGuid, ev.sender)) return false;
  const fresh = await env.DB.prepare("INSERT OR IGNORE INTO panel_events(event_key) VALUES(?)").bind("artg|" + ev.chat + "|" + ev.mid).run();
  if (fresh.meta?.changes !== 1) return true;
  if (cmd.cmd === "members") { await send(await membersText(env), { reply_to_message_id: ev.mid }); return true; }
  const ownerChat = (await env.DB.prepare("SELECT chat_id FROM panel_owner WHERE id = 1").first())?.chat_id || null;
  if (cmd.cmd === "idlist") {
    if (ownerChat) { await sendIdList(env, ownerChat); await rb(env, "deleteMessage", { chat_id: ev.chat, message_id: ev.mid }); }
    return true;
  }
  let member = null;
  if (ev.replyTo) {
    const row = await env.DB.prepare("SELECT sender FROM art_group_msgs WHERE chat_id = ? AND message_id = ?").bind(ev.chat, ev.replyTo).first();
    if (!row) { await send("فرستندهٔ آن پیام را نمی‌شناسم (پیام قدیمی است)؛ با @یوزرنیم یا #شماره مشخص کن.", { reply_to_message_id: ev.mid }); return true; }
    member = await memberByGuid(env, row.sender);
  } else if (cmd.target) {
    member = await resolveByTarget(env, cmd.target);
  }
  if (!member) { await send("روی پیام عضو ریپلای کن و بنویس: /دسترسی 2 (یا با @یوزرنیم / #شماره).", { reply_to_message_id: ev.mid }); return true; }
  if (cmd.cmd === "idinfo") {
    if (ownerChat) { await sendIdCard(env, ownerChat, member); await rb(env, "deleteMessage", { chat_id: ev.chat, message_id: ev.mid }); }
    return true;
  }
  if (cmd.cmd === "grant") {
    const n = cmd.n || 1;
    const quota = clampQuota(Number(member.quota) + n);
    await env.DB.prepare("UPDATE art_members SET quota = ?, blocked = 0, block_until = 0, granted_total = granted_total + ?, finish_notified = 0 WHERE id = ?").bind(quota, n, member.id).run();
    await sayAbout(member, (tag) => "✅ " + tag + " سهمیهٔ ارسال آرت برایت فعال شد: " + quota + " ارسال.\nعکس آرتت را در پیوی ربات بفرست.");
    if (!String(member.chat_id).startsWith("u:")) await rb(env, "sendMessage", { chat_id: member.chat_id, text: "✅ مالک " + n + " ارسال آرت برایت فعال کرد (سهمیه: " + quota + "). حالا عکس آرتت را بفرست." });
  } else if (cmd.cmd === "revoke") {
    await env.DB.prepare("UPDATE art_members SET quota = 0 WHERE id = ?").bind(member.id).run();
    await sayAbout(member, (tag) => "سهمیهٔ " + tag + " صفر شد.");
  } else if (cmd.cmd === "block") {
    const until = cmd.durationMs ? Date.now() + cmd.durationMs : 0;
    await env.DB.prepare("UPDATE art_members SET blocked = 1, quota = 0, block_until = ? WHERE id = ?").bind(until, member.id).run();
    await sayAbout(member, (tag) => "⛔ " + tag + " مسدود شد" + (cmd.durationMs ? " (" + durationLabel(cmd.durationMs) + ")" : " (دائمی)") + ".");
  } else {
    await env.DB.prepare("UPDATE art_members SET blocked = 0, block_until = 0, mute_count = 0, muted_until = 0 WHERE id = ?").bind(member.id).run();
    await sayAbout(member, (tag) => "✅ مسدودیت " + tag + " برداشته شد.");
  }
  await rb(env, "deleteMessage", { chat_id: ev.chat, message_id: ev.mid });
  return true;
}
