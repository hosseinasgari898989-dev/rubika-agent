// Bold and Quote for downloader and song finder messages (Rubika metadata; offsets are UTF-16, like JS strings).
const METHODS = new Set(["sendMessage", "editMessageText", "sendFile"]);
const ERROR_START = /^(?:❌|⏳|⌛|⚠️|📛|⛔|لینک معتبر نیست|فقط لینک|ویدیوی معمولی|در هر درخواست|پیام اصلی|برای پیدا کردن|هر عضو)/u;
const BOLD_START = /^(?:🎬|🎞|🎵 جستجوی آهنگ|⬇️|🔎)/u;
// "title؛ rest" is shown on two lines; the invisible mark keeps the original text recoverable.
export const BREAK = "\n\u200c";

export function styleText(text) {
  const lines = [];
  const parts = [];
  let offset = 0;
  const add = (line, types) => {
    for (const type of types) parts.push({ type, from_index: offset, length: line.length });
    lines.push(line);
    offset += line.length + 1;
  };
  String(text).split("\n").forEach((line, i) => {
    const linkHead = line.includes("از این لینک دانلود کن:");
    if (linkHead || (i === 0 && (ERROR_START.test(line) || line.endsWith("غیرفعال است.")))) {
      const at = line.indexOf("؛ ");
      if (at < 0) return add(line, ["Bold", "Quote"]);
      add(line.slice(0, at), ["Bold", "Quote"]);
      return add("\u200c" + line.slice(at + 2), []);
    }
    if (line.startsWith("روی همین پیام") || line.startsWith("⚠️ نسخهٔ کامل")) return add(line, ["Bold", "Quote"]);
    add(line, BOLD_START.test(line) ? ["Bold"] : []);
  });
  return { text: lines.join("\n"), parts };
}

export function withStyle(method, payload) {
  if (!METHODS.has(method) || typeof payload?.text !== "string" || payload.metadata) return payload;
  const { text, parts } = styleText(payload.text);
  return parts.length ? { ...payload, text, metadata: { meta_data_parts: parts } } : payload;
}

// Only a real Shazam link is called Shazam (the finder can also return a Deezer link).
export const linkLabel = (url) => (/^https:\/\/(?:www\.)?shazam\.com\//i.test(url) ? "🔎 شزم:" : "🔎 لینک آهنگ:");

// Stored captions keep "🔗 url"; when shown, the link moves below the text under a bold heading.
export function songCaption(caption) {
  const lines = String(caption).split("\n");
  const link = lines.find((l) => l.startsWith("🔗 "));
  if (!link) return String(caption);
  const foot = lines.find((l) => l.startsWith("♡"));
  const url = link.slice(3);
  return [...lines.filter((l) => l !== link && l !== foot), "", linkLabel(url), url, ...(foot ? [foot] : [])].join("\n");
}
