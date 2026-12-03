// Pure helpers for the group-art intake (no imports, no I/O, fully unit-testable).
export const MAX_QUOTA = 50;
export const MAX_FILE_BYTES = 15 * 1024 * 1024;
const IMAGE_EXT = /\.(jpe?g|png|webp)$/i;

export function normDigits(value) {
  return String(value ?? "")
    .replace(/[۰-۹]/g, (d) => String("۰۱۲۳۴۵۶۷۸۹".indexOf(d)))
    .replace(/[٠-٩]/g, (d) => String("٠١٢٣٤٥٦٧٨٩".indexOf(d)));
}

export function isImageFile(name, size) {
  if (typeof name !== "string" || !IMAGE_EXT.test(name.trim())) return false;
  if (size != null && (!Number.isFinite(size) || size <= 0 || size > MAX_FILE_BYTES)) return false;
  return true;
}

// Pulls the file object out of a raw Rubika webhook body (normalize() in owner_panel.js drops it).
export function extractFile(body) {
  if (!body || typeof body !== "object") return null;
  const u = body.update && typeof body.update === "object" ? body.update : body;
  const im = body.inline_message ?? u.inline_message;
  const m = u.new_message && typeof u.new_message === "object" ? u.new_message
    : im && typeof im === "object" ? im : null;
  if (!m || !m.file || typeof m.file !== "object") return null;
  const id = typeof m.file.file_id === "string" ? m.file.file_id.replace(/[^A-Za-z0-9._-]/g, "").slice(0, 200) : "";
  if (!id) return null;
  const name = typeof m.file.file_name === "string" ? m.file.file_name.trim().slice(0, 120) : "";
  const size = typeof m.file.size === "number" ? m.file.size : Number(m.file.size) || null;
  return { id, name, size };
}

const OWNER_COMMANDS = {
  "/دسترسی": "grant",
  "/حذف_دسترسی": "revoke",
  "/مسدود": "block",
  "/رفع_مسدود": "unblock",
  "/انبن": "unblock",
  "/آنبن": "unblock",
  "/unban": "unblock",
  "/لیست_ارسال": "list",
  "/لیست": "members",
  "/آیدی": "idinfo",
  "/پاکسازی_آزمایشی": "purge",
  "/لیست_آیدی": "idlist",
  "/پیگیری": "track",
  "/آرت": "help",
  "/راهنمای_آرت": "help",
};
const UNIT_MS = { "روز": 86400000, "ساعت": 3600000, "دقیقه": 60000 };
const MAX_BLOCK_MS = 365 * 86400000;
export function parseOwnerCommand(text) {
  const normalized = normDigits(text).trim()
    .replace(/^(\/حذف)\s+(دسترسی)/, "$1_$2")
    .replace(/^(\/رفع)\s+(مسدود)/, "$1_$2")
    .replace(/^(\/لیست)\s+(ارسال)/, "$1_$2")
    .replace(/^(\/لیست)\s+(آیدی)/, "$1_$2")
    .replace(/^(\/پاکسازی)\s+(آزمایشی)/, "$1_$2");
  const parts = normalized.split(/\s+/).filter(Boolean);
  if (!parts.length) return null;
  const cmd = OWNER_COMMANDS[parts[0].toLowerCase()];
  if (!cmd) return null;
  let target = null;
  let n = null;
  let unit = null;
  for (const token of parts.slice(1)) {
    if (/^(?:[@#][A-Za-z0-9_.]{1,64}|u0[A-Za-z0-9]{20,40})$/.test(token) && target === null) target = token;
    else if (/^\d{1,3}$/.test(token) && n === null) n = Number(token);
    else if (UNIT_MS[token] && unit === null) unit = token;
  }
  const result = { cmd, target, n };
  if (cmd === "block" && n) result.durationMs = Math.min(MAX_BLOCK_MS, n * UNIT_MS[unit || "روز"]);
  return result;
}

const toFa = (value) => String(value).replace(/[0-9]/g, (d) => "۰۱۲۳۴۵۶۷۸۹"[Number(d)]);
export function durationLabel(ms) {
  if (ms % 86400000 === 0) return toFa(ms / 86400000) + " روز";
  if (ms % 3600000 === 0) return toFa(ms / 3600000) + " ساعت";
  return toFa(Math.max(1, Math.round(ms / 60000))) + " دقیقه";
}

export function memberLabel(member) {
  const id = member && member.id != null ? " (#" + member.id + ")" : "";
  if (member && member.username) return "@" + member.username + id;
  if (member && member.display) return member.display + id;
  return "عضو" + id;
}

export function clampQuota(value) {
  const number = Number(value);
  if (!Number.isFinite(number) || number < 0) return 0;
  return Math.min(MAX_QUOTA, Math.floor(number));
}
