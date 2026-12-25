// Temporary MEGA links (downloader and song finder): validation, texts and delivery.
import { logError } from "./error_log.js";

export const DELIVERED_TEXT = "✅ ارسال شد.";
export const LINK_URL_RE = /^https:\/\/mega\.(?:nz|io)\/file\/[A-Za-z0-9_-]{6,16}#[A-Za-z0-9_-]{20,80}$/;
import { linkLabel } from "./message_style.js";

export const DL_REMOTE_RE = /^\/Rubika-Agent\/tmp-links\/dl[0-9]{1,9}-[0-9a-f]{8}\.(?:mp4|jpg|jpeg|png|webp)$/;
export const SONG_REMOTE_RE = /^\/Rubika-Agent\/tmp-links\/sg[0-9]{1,9}-[0-9a-f]{8}\.(?:mp3|m4a|aac|ogg|opus|wav|flac)$/;
export const LINK_REASONS = ["over_limit", "bridge_limit", "upload_failed", "link_mode"];

const TAIL = "\n⌛ لینک موقت است و حدود ۱ تا ۲ ساعت بعد حذف می‌شود.";
const HEAD = {
  dl: {
    over_limit: "📥 حجم ویدیو از حد ارسال مستقیم روبیکا بیشتر است؛ از این لینک دانلود کن:",
    bridge_limit: "📥 حجم ویدیو از سقف ارسال از طریق پل (۱۰ مگابایت) بیشتر است؛ از این لینک دانلود کن:",
    upload_failed: "📥 آپلود در روبیکا انجام نشد؛ از این لینک دانلود کن:",
    link_mode: "📥 آپلود روبیکا فعلاً مشکل دارد؛ از این لینک دانلود کن:",
  },
  song: {
    over_limit: "🎵 فایل آهنگ از حد ارسال روبیکا بزرگ‌تر است؛ از این لینک دانلود کن:",
    bridge_limit: "🎵 فایل آهنگ از سقف ارسال از طریق پل بزرگ‌تر است؛ از این لینک دانلود کن:",
    upload_failed: "🎵 آپلود آهنگ در روبیکا انجام نشد؛ از این لینک دانلود کن:",
    link_mode: "🎵 آپلود روبیکا فعلاً مشکل دارد؛ از این لینک دانلود کن:",
  },
};
const TITLE = "𝔓𝔒𝔓𝔜 𝔓𝔏𝔄𝔜𝔗ℑ𝔐𝔈 ✦ ";
const LINE = "✫───୨୧───✫";
export const linkText = (kind, reason, url, caption = "") => {
  const head = HEAD[kind][LINK_REASONS.includes(reason) ? reason : "upload_failed"];
  const lines = caption ? caption.split("\n") : [TITLE + (kind === "song" ? "🎧 آهنگ" : "📥 دانلودر"), LINE];
  // the download link comes first, Shazam goes last
  const shazam = lines.find((l) => l.startsWith("🔗 "));
  const foot = lines.find((l) => l.startsWith("♡"));
  return [
    ...lines.filter((l) => l !== shazam && l !== foot), "",
    head, kind === "song" ? "⬇️ دانلود آهنگ:" : "⬇️ دانلود ویدیو:", url + TAIL,
    ...(shazam ? ["", linkLabel(shazam.slice(3)), shazam.slice(3)] : []),
    ...(foot ? [foot] : []),
  ].join("\n");
};

// Removes the "preparing" status message after delivery. A failed delete is logged; if Rubika answered and
// refused it, the message is edited instead, so it never keeps saying "preparing". No edit after a timeout.
export async function removeStatus(env, rb, chatId, messageId, feature) {
  if (!messageId) return;
  const target = { chat_id: chatId, message_id: String(messageId) };
  const removed = await rb(env, "deleteMessage", target);
  if (removed.ok) return;
  await logError(env, { source: "worker", feature, stage: "deleteMessage", rubika_status: removed.data?.status_det || removed.data?.status, error: removed.data ? "rejected" : "network" });
  if (removed.data) await rb(env, "editMessageText", { ...target, text: DELIVERED_TEXT });
}

// A NEW reply to the member's request, then the status message is removed. Returns the message id that now
// holds the link (used later for the "expired" note). If the reply fails, the status message shows the link.
export async function deliverLink(env, rb, row, text, feature = "dl") {
  const sent = await rb(env, "sendMessage", { chat_id: row.chat_id, text, reply_to_message_id: String(row.reply_mid) });
  if (sent.ok) {
    await removeStatus(env, rb, row.chat_id, row.status_mid, feature);
    const mid = sent.data?.data?.message_id;
    return mid ? String(mid) : null;
  }
  if (row.status_mid) await rb(env, "editMessageText", { chat_id: row.chat_id, message_id: String(row.status_mid), text }); // an edit, never a second send
  return row.status_mid ? String(row.status_mid) : null;
}
