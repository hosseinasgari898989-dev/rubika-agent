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
  "/لیست_ارسال": "list",
  "/پیگیری": "track",
  "/آرت": "help",
  "/راهنمای_آرت": "help",
};
export function parseOwnerCommand(text) {
  const parts = normDigits(text).trim().split(/\s+/).filter(Boolean);
  if (!parts.length) return null;
  const cmd = OWNER_COMMANDS[parts[0].toLowerCase()];
  if (!cmd) return null;
  let target = null;
  let n = null;
  for (const token of parts.slice(1)) {
    if (/^[@#][A-Za-z0-9_.]{1,64}$/.test(token) && target === null) target = token;
    else if (/^\d{1,3}$/.test(token) && n === null) n = Number(token);
  }
  return { cmd, target, n };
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
