// Group-art intake, phase A1-A3: members send images in the bot PV, the owner grants quotas,
// previews arrive in the owner PV with accept/reject buttons. Publishing to the channel is a later PR.
// Only tiny operational rows are stored in D1 (no images: only the Rubika file_id).
import { logRubikaFailure } from "./error_log.js";
import { normalize, isPrivateChat, hookSecret, safeEqual } from "./owner_panel.js";
import { handleArtGroup, memberByGuid, membersText } from "./art_group.js";
import { sendIdCard, sendIdList } from "./art_ids.js";
import { handleDlGroup, parseDlOwnerCommand, runDlOwnerCommand } from "./dl_intake.js";
import { handleSongGroup, parseSongOwnerCommand, runSongOwnerCommand } from "./song_intake.js";
import { handleToolsGroup, parseToolsTestCommand, runToolsCommand } from "./tools_test.js";
import { handleTgGroup, parseTgOwnerCommand, runTgOwnerCommand } from "./tg_intake.js";
import { rubikaRoute } from "./rubika_base.js";
import { MAX_QUOTA, clampQuota, durationLabel, extractFile, isImageFile, memberLabel, parseOwnerCommand } from "./art_logic.js";

const MAX_PENDING = 3;
const DAILY_CAP = 5;
const MIN_GAP_MS = 15000;
const MAX_PER_MINUTE = 8;
// Bottom keyboard for members in the bot PV (plain buttons that send a command) and the global "/" menu.
const MEMBER_KEYPAD = { rows: [{ buttons: [{ id: "am_help", type: "Simple", button_text: "📖 راهنما" }, { id: "am_quota", type: "Simple", button_text: "🎟️ سهمیه من" }] }], resize_keyboard: true, on_time_keyboard: false };
const MEMBER_BUTTONS = { am_help: "/راهنما", "📖 راهنما": "/راهنما", am_quota: "/سهمیه", "🎟️ سهمیه من": "/سهمیه" };
const MEMBER_ALIASES = { "/start": "/راهنما", "/help": "/راهنما", "/quota": "/سهمیه" };
const MEMBER_COMMANDS = [
  { command: "start", description: "شروع و راهنمای ارسال آرت" },
  { command: "help", description: "راهنمای ارسال آرت" },
  { command: "quota", description: "سهمیهٔ ارسال آرت من" },
];
const MUTE_MS = 30 * 60000;
const nowIso = () => new Date().toISOString();
const dayStartIso = () => nowIso().slice(0, 10) + "T00:00:00.000Z";
const kb = (rows) => ({ rows: rows.map((r) => ({ buttons: r.map(([t, id]) => ({ id, type: "Simple", button_text: t })) })) });

let tablesReady = false;
export async function ensureTables(env) {
  if (tablesReady) return;
  await env.DB.batch([
    env.DB.prepare("CREATE TABLE IF NOT EXISTS art_members (id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id TEXT NOT NULL UNIQUE, user_guid TEXT, username TEXT, display TEXT, quota INTEGER NOT NULL DEFAULT 0, blocked INTEGER NOT NULL DEFAULT 0, last_request_at TEXT, last_submit_at TEXT, identity_checked_at TEXT, created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')))"),
    env.DB.prepare("CREATE TABLE IF NOT EXISTS art_submissions (id INTEGER PRIMARY KEY AUTOINCREMENT, member_id INTEGER NOT NULL, chat_id TEXT NOT NULL, message_id TEXT NOT NULL, file_id TEXT NOT NULL, file_name TEXT, status TEXT NOT NULL DEFAULT 'pending', owner_mid TEXT, created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')), decided_at TEXT, UNIQUE(chat_id, message_id))"),
    env.DB.prepare("CREATE INDEX IF NOT EXISTS idx_art_sub_status ON art_submissions(status, created_at)"),
  ]);
  for (const alter of [
    "ALTER TABLE art_submissions ADD COLUMN fwd_mid TEXT",
    "ALTER TABLE art_submissions ADD COLUMN no_credit INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE art_submissions ADD COLUMN claimed_at TEXT",
    "ALTER TABLE art_submissions ADD COLUMN published_at TEXT",
    "ALTER TABLE art_submissions ADD COLUMN tries INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE art_members ADD COLUMN win_start INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE art_members ADD COLUMN win_count INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE art_members ADD COLUMN muted_until INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE art_members ADD COLUMN mute_count INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE art_members ADD COLUMN block_until INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE art_members ADD COLUMN granted_total INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE art_members ADD COLUMN finish_notified INTEGER NOT NULL DEFAULT 0",
  ]) {
    try { await env.DB.prepare(alter).run(); } catch { /* column already exists */ }
  }
  tablesReady = true;
}

// Never throws: returns { ok, data }.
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
let commandsChecked = false;
async function ensureBotCommands(env) {
  if (commandsChecked) return;
  commandsChecked = true;
  const done = await env.DB.prepare("SELECT value FROM panel_state WHERE key = 'art_bot_commands_v1'").first();
  if (done) return;
  const res = await rb(env, "setCommands", { bot_commands: MEMBER_COMMANDS });
  if (res.ok) await env.DB.prepare("INSERT OR REPLACE INTO panel_state(key, value, updated_at) VALUES('art_bot_commands_v1', '1', datetime('now'))").run();
}
const sayMember = (env, chat, text) =>
  rb(env, "sendMessage", { chat_id: chat, text, chat_keypad: MEMBER_KEYPAD, chat_keypad_type: "New" });
const say = (env, chat, text, keypad) =>
  rb(env, "sendMessage", { chat_id: chat, text, ...(keypad ? { inline_keypad: keypad } : {}) });

const MEMBER_HELP = [
  "🎨 ارسال آرت به کانال Poppy Playtime",
  "",
  "• عکس آرتت را (jpg / png / webp) همین‌جا بفرست.",
  "• برای ارسال باید مالک برایت سهمیه فعال کرده باشد.",
  "• هر آرت اول بررسی می‌شود و فقط با تأیید مالک منتشر می‌شود؛ نام تو (یوزرنیم) به‌عنوان هنرمند ثبت می‌شود.",
  "• محدودیت: حداکثر ۳ آرت در انتظار و ۵ آرت در روز.",
  "",
  "/سهمیه — سهمیهٔ باقی‌ماندهٔ من",
  "/راهنما — همین راهنما",
].join("\n");
const OWNER_HELP = [
  "🎨 دستورهای آرت (مالک)",
  "",
  "/دسترسی @یوزر یا #شماره N — N ارسال به سهمیه اضافه شود (در گروه: روی پیام عضو ریپلای کن)",
  "/حذف_دسترسی @یوزر — سهمیه صفر",
  "/مسدود @یوزر یا #شماره [مدت: ۲ روز یا ۳ ساعت] — بدون مدت یعنی دائمی",
  "/انبن @یوزر یا #شماره — رفع مسدودیت",
  "/لیست — فهرست اعضا با سهمیه و وضعیت",
  "/لیست_ارسال — آرت‌های در انتظار بررسی",
  "/پاکسازی_آزمایشی — پاک کردن همهٔ داده‌های آرت (اعضا، ارسال‌ها، صف) با دکمهٔ تأیید؛ قبل از باز کردن گیت",
  "/پیگیری @یوزر [N] — آخرین N ارسال آن عضو",
  "/دانلود روشن | خاموش | وضعیت — دانلودر گروه (اینستاگرام/تیک‌تاک/یوتیوب)",
  "/ابزارها — وضعیت ارسال دانلودر و آهنگ (آپلود مستقیم یا فقط لینک)",
  "/حرفه‌ای روشن | خاموش | وضعیت | سقف N — موزیک‌یاب حرفه‌ای (///)",
  "/تست ابزارها — تست واقعی آپلود آهنگ و دانلودر؛ نتیجه در پیوی مالک",
].join("\n");

async function firstSeen(env, key) {
  const r = await env.DB.prepare("INSERT OR IGNORE INTO panel_events(event_key) VALUES(?)").bind(key).run();
  return r.meta?.changes === 1;
}

async function getOwnerChat(env) {
  return (await env.DB.prepare("SELECT chat_id FROM panel_owner WHERE id=1").first())?.chat_id ?? null;
}
async function roleOf(env, chat, ownerChat) {
  let row = null;
  try { row = await env.DB.prepare("SELECT role, enabled FROM console_owners WHERE chat_id = ?").bind(chat).first(); } catch { /* old schema */ }
  if (row) return { isOwner: row.role === "owner" && Number(row.enabled) === 1, hasPanel: Number(row.enabled) === 1 };
  const primary = Boolean(ownerChat) && safeEqual(ownerChat, chat);
  return { isOwner: primary, hasPanel: primary };
}

async function memberFor(env, chat, sender) {
  if (sender) {
    await env.DB.prepare("UPDATE art_members SET chat_id = ? WHERE user_guid = ? AND chat_id LIKE 'u:%' AND NOT EXISTS (SELECT 1 FROM art_members WHERE chat_id = ?)").bind(chat, sender, chat).run();
  }
  await env.DB.prepare("INSERT OR IGNORE INTO art_members (chat_id, user_guid) VALUES (?, ?)").bind(chat, sender || null).run();
  const member = await env.DB.prepare("SELECT * FROM art_members WHERE chat_id = ?").bind(chat).first();
  if (member && (!member.identity_checked_at || Date.parse(member.identity_checked_at) < Date.now() - 24 * 3600 * 1000)) {
    const info = await rb(env, "getChat", { chat_id: chat });
    const c = (info.data && info.data.data && (info.data.data.chat || info.data.data)) || {};
    const username = typeof c.username === "string" ? c.username.replace(/[^A-Za-z0-9_.]/g, "").slice(0, 64) : "";
    const display = [c.first_name, c.last_name].filter((v) => typeof v === "string" && v).join(" ").slice(0, 60);
    await env.DB.prepare("UPDATE art_members SET username = ?, display = ?, user_guid = COALESCE(?, user_guid), identity_checked_at = ? WHERE id = ?")
      .bind(username || member.username || null, display || member.display || null, sender || null, nowIso(), member.id).run();
    return env.DB.prepare("SELECT * FROM art_members WHERE id = ?").bind(member.id).first();
  }
  return member;
}

async function handleMember(env, ev, file, ownerChat) {
  const member = await memberFor(env, ev.chat, ev.sender);
  if (!member) return;
  if (Number(member.blocked) === 1) {
    if (Number(member.block_until) > 0 && Date.now() > Number(member.block_until)) {
      await env.DB.prepare("UPDATE art_members SET blocked = 0, block_until = 0, mute_count = 0, muted_until = 0 WHERE id = ?").bind(member.id).run();
    } else return;
  }
  const nowMs = Date.now();
  if (Number(member.muted_until) > nowMs) return;
  const sameWindow = nowMs - Number(member.win_start) < 60000;
  const count = (sameWindow ? Number(member.win_count) : 0) + 1;
  if (count > MAX_PER_MINUTE) {
    const mutes = Number(member.mute_count) + 1;
    await env.DB.prepare("UPDATE art_members SET win_start = ?, win_count = 0, muted_until = ?, mute_count = ?, blocked = ? WHERE id = ?")
      .bind(nowMs, nowMs + MUTE_MS, mutes, mutes >= 3 ? 1 : 0, member.id).run();
    if (mutes >= 3) { if (ownerChat) await say(env, ownerChat, "⛔ " + memberLabel(member) + " به‌خاطر اسپم خودکار مسدود شد (برای برداشتن: /رفع_مسدود)."); }
    else await say(env, ev.chat, "خیلی سریع پیام دادی؛ ۳۰ دقیقه صبر کن.");
    return;
  }
  await env.DB.prepare("UPDATE art_members SET win_start = ?, win_count = ? WHERE id = ?").bind(sameWindow ? Number(member.win_start) : nowMs, count, member.id).run();
  // Access rule: only members the owner granted in the group can use the bot; when the quota is used up
  // the bot goes silent after ONE "quota finished" notice.
  if (Number(member.quota) <= 0) {
    if (Number(member.granted_total) > 0 && !Number(member.finish_notified)) {
      await env.DB.prepare("UPDATE art_members SET finish_notified = 1 WHERE id = ?").bind(member.id).run();
      await sayMember(env, ev.chat, "سهمیهٔ ارسال آرت تو تمام شده است. برای ادامه، مالک باید در گروه دوباره سهمیه بدهد.");
    }
    return;
  }
  const typed = MEMBER_BUTTONS[ev.text.trim()] || ev.text;
  const first = typed.split(/\s+/)[0].toLowerCase();
  const word = MEMBER_ALIASES[first] || first;
  if (!file) {
    if (["/راهنما", "/start", "/help", "راهنما"].includes(word)) { await sayMember(env, ev.chat, MEMBER_HELP); return; }
    if (word === "/سهمیه") { await sayMember(env, ev.chat, "🎟️ سهمیهٔ باقی‌ماندهٔ تو: " + Number(member.quota) + " ارسال"); return; }
    if (await firstSeen(env, "arthint|" + ev.chat + "|" + Math.floor(Date.now() / 600000))) await say(env, ev.chat, "برای ارسال آرت، عکس را همین‌جا بفرست. راهنما: /راهنما");
    return;
  }
  if (!isImageFile(file.name, file.size)) { await say(env, ev.chat, "فقط عکس (jpg / png / webp تا ۱۵ مگابایت) پذیرفته می‌شود."); return; }
  if (member.last_submit_at && Date.now() - Date.parse(member.last_submit_at) < MIN_GAP_MS) { await say(env, ev.chat, "کمی صبر کن و بعد عکس بعدی را بفرست."); return; }
  const pending = await env.DB.prepare("SELECT COUNT(*) AS c FROM art_submissions WHERE member_id = ? AND status = 'pending'").bind(member.id).first();
  if (Number(pending && pending.c || 0) >= MAX_PENDING) { await say(env, ev.chat, "۳ آرت‌ات هنوز در انتظار بررسی است؛ بعد از تعیین تکلیفشان دوباره بفرست."); return; }
  const today = await env.DB.prepare("SELECT COUNT(*) AS c FROM art_submissions WHERE member_id = ? AND created_at >= ?").bind(member.id, dayStartIso()).first();
  if (Number(today && today.c || 0) >= DAILY_CAP) { await say(env, ev.chat, "به سقف ۵ آرت در روز رسیدی؛ فردا دوباره بفرست."); return; }
  const taken = await env.DB.prepare("UPDATE art_members SET quota = quota - 1, last_submit_at = ? WHERE id = ? AND quota > 0 AND blocked = 0").bind(nowIso(), member.id).run();
  if (!taken?.meta?.changes) return;
  const row = await env.DB.prepare("INSERT OR IGNORE INTO art_submissions (member_id, chat_id, message_id, file_id, file_name) VALUES (?, ?, ?, ?, ?) RETURNING id")
    .bind(member.id, ev.chat, ev.mid || ("m" + Date.now()), file.id, file.name || null).first();
  if (!row) { await env.DB.prepare("UPDATE art_members SET quota = MIN(?, quota + 1) WHERE id = ?").bind(MAX_QUOTA, member.id).run(); return; }
  const left = Number(member.quota) - 1;
  if (left <= 0) await env.DB.prepare("UPDATE art_members SET finish_notified = 1 WHERE id = ?").bind(member.id).run();
  await say(env, ev.chat, "✅ آرتت دریافت شد و برای بررسی مالک رفت.\nسهمیهٔ باقی‌مانده: " + left + (left <= 0 ? "\nسهمیهٔ تو تمام شد؛ برای ارسال بیشتر، مالک باید در گروه سهمیه بدهد." : ""));
  if (!ownerChat) return;
  const caption = "🎨 آرت جدید از " + memberLabel(member) + "\nشمارهٔ ارسال: " + row.id;
  const keypad = kb([[["✅ تأیید", "art_ok_" + row.id], ["❌ رد", "art_no_" + row.id]], [["✅ تأیید بدون نام", "art_nc_" + row.id]], [["⛔ مسدود کردن عضو", "art_b_" + member.id]]]);
  // 1) try resending the received file with the buttons attached
  const sent = await rb(env, "sendFile", { chat_id: ownerChat, file_id: file.id, text: caption, inline_keypad: keypad, disable_notification: false, chat_keypad_type: "None" });
  let mid = sent.ok && sent.data && sent.data.data ? sent.data.data.message_id : null;
  // 2) fallback: forward the member's original message, then send the buttons as a separate message
  let fwd = null;
  if (!mid) {
    fwd = ev.mid ? await rb(env, "forwardMessage", { from_chat_id: ev.chat, message_id: ev.mid, to_chat_id: ownerChat, disable_notification: false }) : { ok: false, data: null };
    const ctl = await say(env, ownerChat, caption + (fwd.ok ? "" : "\n⚠️ خود عکس نرسید (" + String((sent.data && sent.data.status_det) || (fwd.data && fwd.data.status_det) || "?").slice(0, 60) + ")"), keypad);
    mid = ctl.ok && ctl.data && ctl.data.data ? ctl.data.data.message_id : null;
    if (!mid) { await say(env, ownerChat, "⚠️ پیش‌نمایش ارسال #" + row.id + " نرسید؛ با /لیست_ارسال بررسی کن."); return; }
  }
  const fwdMid = fwd && fwd.ok && fwd.data && fwd.data.data && fwd.data.data.new_message_id ? String(fwd.data.data.new_message_id) : null;
  await env.DB.prepare("UPDATE art_submissions SET owner_mid = ?, fwd_mid = ? WHERE id = ?").bind(String(mid), fwdMid, row.id).run();
}

async function resolveMember(env, target) {
  if (/^u0/i.test(target || "")) return memberByGuid(env, target);
  if (target && target[0] === "#") return env.DB.prepare("SELECT * FROM art_members WHERE id = ?").bind(Number(target.slice(1)) || 0).first();
  if (target && target[0] === "@") return env.DB.prepare("SELECT * FROM art_members WHERE lower(username) = ?").bind(target.slice(1).toLowerCase()).first();
  return null;
}

async function decide(env, ownerChat, id, approve, noCredit = false) {
  const status = approve ? "approved" : "rejected";
  const row = await env.DB.prepare("UPDATE art_submissions SET status = ?, decided_at = ?, no_credit = ? WHERE id = ? AND status = 'pending' RETURNING member_id, chat_id, owner_mid, fwd_mid")
    .bind(status, nowIso(), noCredit ? 1 : 0, id).first();
  if (!row) { await say(env, ownerChat, "این ارسال قبلاً تعیین تکلیف شده یا پیدا نشد."); return; }
  for (const old of [row.owner_mid, row.fwd_mid]) if (old) await rb(env, "deleteMessage", { chat_id: ownerChat, message_id: old });
  if (approve) {
    await say(env, ownerChat, "✅ ارسال #" + id + (noCredit ? " (بدون نام)" : "") + " تأیید شد و در صف انتشار قرار گرفت.");
    await say(env, row.chat_id, "✅ آرتت تأیید شد و به‌زودی با نام تو در کانال منتشر می‌شود.");
  } else {
    await env.DB.prepare("UPDATE art_members SET quota = MIN(?, quota + 1) WHERE id = ?").bind(MAX_QUOTA, row.member_id).run();
    await say(env, ownerChat, "❌ ارسال #" + id + " رد شد (سهمیهٔ عضو برگردانده شد).");
    await say(env, row.chat_id, "❌ این بار آرتت منتشر نشد؛ سهمیه‌ات برگردانده شد. می‌توانی آرت دیگری بفرستی.");
  }
}

async function purgeCounts(env) {
  const count = async (sql) => Number((await env.DB.prepare(sql).first())?.c || 0);
  return {
    members: await count("SELECT COUNT(*) AS c FROM art_members"),
    pending: await count("SELECT COUNT(*) AS c FROM art_submissions WHERE status = 'pending'"),
    approved: await count("SELECT COUNT(*) AS c FROM art_submissions WHERE status = 'approved'"),
    published: await count("SELECT COUNT(*) AS c FROM art_submissions WHERE status = 'published'"),
    inflight: await count("SELECT COUNT(*) AS c FROM art_submissions WHERE status IN ('publishing', 'uncertain')"),
    all: await count("SELECT COUNT(*) AS c FROM art_submissions"),
  };
}

async function askPurge(env, chat) {
  const c = await purgeCounts(env);
  await say(env, chat, "🧹 پاکسازی داده‌های آرت\nاعضا: " + c.members + " | کل ارسال‌ها: " + c.all + " (در انتظار " + c.pending + "، تأییدشدهٔ در صف انتشار " + c.approved + "، منتشرشده " + c.published + ")\nهمهٔ این‌ها برای همیشه پاک می‌شود و شمارهٔ اعضا و ارسال‌ها از ۱ شروع می‌شود. پیام‌های کانال و گروه دست نمی‌خورند. مطمئنی؟",
    kb([[["🗑 بله، پاک شود", "art_purge_yes"], ["انصراف", "art_purge_no"]]]));
}

async function doPurge(env, chat) {
  const c = await purgeCounts(env);
  if (c.inflight > 0) { await say(env, chat, "یک انتشار در جریان یا نامعلوم است؛ چند دقیقه بعد دوباره امتحان کن."); return; }
  await env.DB.batch([
    env.DB.prepare("DELETE FROM art_submissions"),
    env.DB.prepare("DELETE FROM art_members"),
    env.DB.prepare("DELETE FROM panel_events WHERE event_key LIKE 'art%'"),
  ]);
  try { await env.DB.prepare("DELETE FROM art_group_msgs").run(); } catch { /* table not created yet */ }
  try { await env.DB.prepare("DELETE FROM sqlite_sequence WHERE name IN ('art_members', 'art_submissions')").run(); } catch { /* sequence table not available */ }
  await say(env, chat, "✅ پاک شد: " + c.members + " عضو و " + c.all + " ارسال (" + c.approved + " تأییدشدهٔ در صف). شمارش از ۱ شروع می‌شود.");
}

async function handleOwner(env, ev, ownerChat) {
  const chat = ev.chat;
  const purge = /^art_purge_(yes|no)$/.exec(ev.button || "");
  if (purge) { if (purge[1] === "yes") await doPurge(env, chat); else await say(env, chat, "انصراف داده شد؛ چیزی پاک نشد."); return; }
  const m = /^art_(g|b|ok|no|nc)_(\d{1,9})(?:_(\d{1,3}))?$/.exec(ev.button || "");
  if (m) {
    if (m[1] === "ok" || m[1] === "no" || m[1] === "nc") return decide(env, chat, Number(m[2]), m[1] !== "no", m[1] === "nc");
    const member = await env.DB.prepare("SELECT * FROM art_members WHERE id = ?").bind(Number(m[2])).first();
    if (!member) { await say(env, chat, "عضو پیدا نشد."); return; }
    if (m[1] === "b") {
      await env.DB.prepare("UPDATE art_members SET blocked = 1, quota = 0, block_until = 0 WHERE id = ?").bind(member.id).run();
      await say(env, chat, "⛔ " + memberLabel(member) + " مسدود شد.");
      return;
    }
    return grant(env, chat, member, Number(m[3]) || 1);
  }
  const cmd = parseOwnerCommand(ev.text);
  if (!cmd) return;
  if (cmd.cmd === "help") { await say(env, chat, OWNER_HELP); return; }
  if (cmd.cmd === "purge") { await askPurge(env, chat); return; }
  if (cmd.cmd === "members") { await say(env, chat, await membersText(env)); return; }
  if (cmd.cmd === "idlist") { await sendIdList(env, chat); return; }
  if (cmd.cmd === "list") {
    const rows = (await env.DB.prepare("SELECT s.id, s.created_at, m.id AS mid, m.username, m.display FROM art_submissions s JOIN art_members m ON m.id = s.member_id WHERE s.status = 'pending' ORDER BY s.id ASC LIMIT 15").all()).results || [];
    await say(env, chat, rows.length ? "🕒 در انتظار بررسی (" + rows.length + "):\n" + rows.map((r) => "#" + r.id + " — " + memberLabel({ id: r.mid, username: r.username, display: r.display })).join("\n") + "\n\nپیش‌نمایش هرکدام در همین چت (بالاتر) با دکمه‌های تأیید/رد است." : "هیچ آرتی در انتظار بررسی نیست.");
    return;
  }
  if (!cmd.target) { await say(env, chat, "با @یوزرنیم یا #شماره مشخص کن."); return; }
  const member = await resolveMember(env, cmd.target);
  if (member && cmd.cmd === "idinfo") { await sendIdCard(env, chat, member); return; }
  if (!member) { await say(env, chat, "عضو پیدا نشد. با @یوزرنیم یا #شماره مشخص کن."); return; }
  if (cmd.cmd === "grant") return grant(env, chat, member, cmd.n || 1);
  if (cmd.cmd === "revoke") { await env.DB.prepare("UPDATE art_members SET quota = 0 WHERE id = ?").bind(member.id).run(); await say(env, chat, "سهمیهٔ " + memberLabel(member) + " صفر شد."); return; }
  if (cmd.cmd === "block") {
    const until = cmd.durationMs ? Date.now() + cmd.durationMs : 0;
    await env.DB.prepare("UPDATE art_members SET blocked = 1, quota = 0, block_until = ? WHERE id = ?").bind(until, member.id).run();
    await say(env, chat, "⛔ " + memberLabel(member) + " مسدود شد" + (cmd.durationMs ? " (" + durationLabel(cmd.durationMs) + ")" : " (دائمی)") + ".");
    return;
  }
  if (cmd.cmd === "unblock") { await env.DB.prepare("UPDATE art_members SET blocked = 0, block_until = 0, mute_count = 0, muted_until = 0 WHERE id = ?").bind(member.id).run(); await say(env, chat, "✅ مسدودیت " + memberLabel(member) + " برداشته شد (سهمیه صفر است)."); return; }
  if (cmd.cmd === "track") {
    const rows = (await env.DB.prepare("SELECT id, status, created_at FROM art_submissions WHERE member_id = ? ORDER BY id DESC LIMIT ?").bind(member.id, Math.min(20, cmd.n || 5)).all()).results || [];
    const fa = { pending: "در انتظار", approved: "تأییدشده", rejected: "ردشده", published: "منتشرشده" };
    await say(env, chat, memberLabel(member) + " — سهمیه: " + member.quota + (Number(member.blocked) ? " (مسدود)" : "") + "\n" +
      (rows.length ? rows.map((r) => "#" + r.id + " " + (fa[r.status] || r.status) + " — " + String(r.created_at).slice(0, 10)).join("\n") : "ارسالی ثبت نشده."));
  }
}

export async function grant(env, ownerChat, member, n, hint = "") {
  const quota = clampQuota(Number(member.quota) + n);
  await env.DB.prepare("UPDATE art_members SET quota = ?, blocked = 0, block_until = 0, granted_total = granted_total + ?, finish_notified = 0 WHERE id = ?").bind(quota, n, member.id).run();
  await say(env, ownerChat, "✅ " + memberLabel(member) + ": سهمیه اکنون " + quota + " ارسال است." + hint);
  if (!String(member.chat_id).startsWith("u:")) await say(env, member.chat_id, "✅ مالک " + n + " ارسال آرت برایت فعال کرد (سهمیه: " + quota + "). حالا عکس آرتت را بفرست.");
}

// Returns true when the event was consumed here; false means "forward to the normal owner panel".
export async function handleArtEvent(env, ctx, request) {
  if (env.RUBIKA_ART_INTAKE === "off" || !env.DB || !env.RUBIKA_TOKEN) return false;
  const url = new URL(request.url);
  const match = /^\/panel\/hook\/([a-f0-9]{40})\/(?:ReceiveUpdate|ReceiveInlineMessage|ReceiveQuery)$/.exec(url.pathname);
  if (!match || request.method !== "POST") return false;
  if (Number(request.headers.get("content-length") || 0) > 64 * 1024) return false;
  let expected;
  try { expected = await hookSecret(env); } catch { return false; }
  if (!safeEqual(match[1], expected)) return false;
  let body;
  try { body = await request.clone().json(); } catch { return false; }
  return handleArtBody(env, ctx, body);
}

// Shared by the webhook path and the phone bridge (/bridge/in).
export async function handleArtBody(env, ctx, body) {
  if (env.RUBIKA_ART_INTAKE === "off" || !env.DB || !env.RUBIKA_TOKEN) return false;
  const ev = normalize(body);
  if (!ev || ev.botAuthored) return false;
  if (!isPrivateChat(ev)) return (await handleToolsGroup(env, ctx, ev)) || (await handleTgGroup(env, ctx, ev, extractFile(body))) || (await handleSongGroup(env, ctx, ev, extractFile(body))) || (await handleDlGroup(env, ctx, ev)) || handleArtGroup(env, ctx, ev);
  const file = ev.kind === "text" ? extractFile(body) : null;
  await ensureTables(env);
  await ensureBotCommands(env);
  const ownerChat = await getOwnerChat(env);
  const role = await roleOf(env, ev.chat, ownerChat);
  if (role.isOwner) {
    if (ev.kind === "text" && parseToolsTestCommand(ev.text)) {
      ctx.waitUntil(runToolsCommand(env, ev));
      return true;
    }
    const dlCmd = ev.kind === "text" ? parseDlOwnerCommand(ev.text) : null;
    if (dlCmd) {
      if (await firstSeen(env, "dlcmd|" + ev.chat + "|" + ev.mid)) ctx.waitUntil(runDlOwnerCommand(env, dlCmd).then((out) => say(env, ev.chat, out)).catch(() => {}));
      return true;
    }
    const songCmd = ev.kind === "text" ? parseSongOwnerCommand(ev.text) : null;
    if (songCmd) {
      if (await firstSeen(env, "songcmd|" + ev.chat + "|" + ev.mid)) ctx.waitUntil(runSongOwnerCommand(env, songCmd).then((out) => say(env, ev.chat, out)).catch(() => {}));
      return true;
    }
    const tgCmd = ev.kind === "text" ? parseTgOwnerCommand(ev.text) : null;
    if (tgCmd) {
      if (await firstSeen(env, "tgcmd|" + ev.chat + "|" + ev.mid)) ctx.waitUntil(runTgOwnerCommand(env, tgCmd).then((out) => say(env, ev.chat, out)).catch(() => {}));
      return true;
    }
    const isArt = (ev.kind === "click" && /^art_/.test(ev.button || "")) || (ev.kind === "text" && parseOwnerCommand(ev.text));
    if (!isArt) return false;
    if (!(await firstSeen(env, "art|" + ev.chat + "|" + (ev.mid || ev.button) + "|" + ev.kind + "|" + (ev.kind === "click" ? Math.floor(Date.now() / 4000) : 0)))) return true;
    ctx.waitUntil(handleOwner(env, ev, ownerChat).catch(() => {}));
    return true;
  }
  if (ev.kind === "click" && MEMBER_BUTTONS[ev.button]) ev.text = MEMBER_BUTTONS[ev.button];
  else if (ev.kind !== "text") return false;
  const word = ev.text.split(/\s+/)[0].toLowerCase();
  const artWord = ["/راهنما", "/سهمیه", "/start", "/help", "راهنما"].includes(word);
  // Panel viewers keep their normal panel unless they send an image or an art command.
  if (role.hasPanel && !file && !(artWord && word === "/سهمیه")) return false;
  if (!(await firstSeen(env, "art|" + ev.chat + "|" + ev.mid))) return true;
  ctx.waitUntil(handleMember(env, ev, file, ownerChat).catch(() => {}));
  return true;
}
