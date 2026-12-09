// Pure link parsing for the group media downloader: no I/O, no imports, fully unit-tested.
// A request looks like "/ <link>" (emoji / Persian text around the link is tolerated).
const URL_CHARS = /^[A-Za-z0-9\-._~:/?#[\]@!$&'()*+,;=%]+$/;
const IG_HOSTS = new Set(["instagram.com", "www.instagram.com", "m.instagram.com", "instagr.am", "www.instagr.am"]);
const TT_HOSTS = new Set(["tiktok.com", "www.tiktok.com", "m.tiktok.com", "vm.tiktok.com", "vt.tiktok.com"]);
const IG_CODE = /^[A-Za-z0-9_-]{5,30}$/;
const YT_HOSTS = new Set(["youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be", "www.youtu.be"]);
const YT_ID = /^[A-Za-z0-9_-]{11}$/;

// Cuts a token at the first character that cannot be part of a URL (emoji, Persian letters) and trims trailing punctuation.
function cleanToken(token) {
  let end = 0;
  while (end < token.length && URL_CHARS.test(token[end])) end += 1;
  return token.slice(0, end).replace(/[.,;:!?)\]'"]+$/, "");
}

export function extractLinkTokens(text) {
  const tokens = [];
  const pattern = /(?:https?:\/\/|www\.)[^\s<>"«»]+|\b(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}\/[^\s<>"«»]*/gi;
  for (const match of String(text || "").matchAll(pattern)) {
    const token = cleanToken(match[0]);
    if (token.length >= 6) tokens.push(token);
  }
  return tokens;
}

function parseOne(token) {
  let url;
  try { url = new URL(/^https?:\/\//i.test(token) ? token : "https://" + token); } catch { return { ok: false, reason: "invalid_link" }; }
  const host = url.hostname.toLowerCase();
  const parts = url.pathname.split("/").filter(Boolean);
  if (IG_HOSTS.has(host)) return parseInstagram(parts);
  if (TT_HOSTS.has(host)) return parseTikTok(host, parts);
  if (YT_HOSTS.has(host)) return parseYouTube(host, url, parts);
  return { ok: false, reason: "unsupported_platform" };
}

function parseInstagram(parts) {
  const head = parts[0] ? parts[0].toLowerCase() : "";
  if (head === "share") {
    // share/reel/CODE, share/p/CODE, share/v/CODE or share/CODE: Instagram redirects to the real post, yt-dlp resolves it
    const kind = ["reel", "p", "v"].includes((parts[1] || "").toLowerCase()) ? parts[1].toLowerCase() : "";
    const code = kind ? parts[2] : parts[1];
    if (!code || !IG_CODE.test(code)) return { ok: false, reason: "invalid_link" };
    const canonical = "https://www.instagram.com/share/" + (kind ? kind + "/" : "") + code + "/";
    return { ok: true, platform: "instagram", key: "igshare:" + code, canonical, needsResolve: true };
  }
  let kind = "";
  let code = "";
  if (["p", "reel", "reels", "tv"].includes(head)) { kind = head === "reels" ? "reel" : head; code = parts[1]; }
  else if (parts.length >= 3 && ["p", "reel", "reels", "tv"].includes((parts[1] || "").toLowerCase())) {
    // instagram.com/<username>/reel/CODE
    const second = parts[1].toLowerCase();
    kind = second === "reels" ? "reel" : second;
    code = parts[2];
  } else if (["stories", "s", "highlights"].includes(head)) return { ok: false, reason: "instagram_stories_unsupported" };
  else return { ok: false, reason: "instagram_unsupported_type" };
  if (!code || !IG_CODE.test(code)) return { ok: false, reason: "invalid_link" };
  return { ok: true, platform: "instagram", key: "ig:" + code, canonical: "https://www.instagram.com/" + kind + "/" + code + "/", needsResolve: false };
}

function parseYouTube(host, url, parts) {
  let id = "";
  if (host.endsWith("youtu.be")) id = parts[0] || "";
  else if (parts[0] === "watch") id = url.searchParams.get("v") || "";
  else if (["shorts", "embed", "live", "v"].includes(parts[0])) id = parts[1] || "";
  if (!YT_ID.test(id)) return { ok: false, reason: "invalid_link" };
  return { ok: true, platform: "youtube", key: "yt:" + id, canonical: "https://www.youtube.com/watch?v=" + id, needsResolve: false };
}

function parseTikTok(host, parts) {
  if (host === "vm.tiktok.com" || host === "vt.tiktok.com") {
    const code = parts[0];
    if (!code || !/^[A-Za-z0-9_-]{5,20}$/.test(code)) return { ok: false, reason: "invalid_link" };
    return { ok: true, platform: "tiktok", key: "ttshort:" + code, canonical: "https://" + host + "/" + code + "/", needsResolve: true };
  }
  const first = parts[0] || "";
  if (first.startsWith("@") && parts[2] && /^\d{8,25}$/.test(parts[2])) {
    const user = first.slice(1);
    if (!/^[A-Za-z0-9._]{1,40}$/.test(user)) return { ok: false, reason: "invalid_link" };
    if (parts[1] === "video") return { ok: true, platform: "tiktok", key: "tt:" + parts[2], canonical: "https://www.tiktok.com/@" + user + "/video/" + parts[2], needsResolve: false };
    if (parts[1] === "photo") return { ok: true, platform: "tiktok", key: "tt:" + parts[2], canonical: "https://www.tiktok.com/@" + user + "/photo/" + parts[2], needsResolve: false };
  }
  if (first === "t" && parts[1] && /^[A-Za-z0-9_-]{5,20}$/.test(parts[1])) {
    return { ok: true, platform: "tiktok", key: "ttshort:" + parts[1], canonical: "https://www.tiktok.com/t/" + parts[1] + "/", needsResolve: true };
  }
  if (first === "v" && parts[1] && /^\d{8,25}\.html$/.test(parts[1])) {
    const id = parts[1].replace(".html", "");
    return { ok: true, platform: "tiktok", key: "tt:" + id, canonical: "https://www.tiktok.com/@_/video/" + id, needsResolve: false };
  }
  if (first === "embed" && parts[1] === "v2" && parts[2] && /^\d{8,25}$/.test(parts[2])) {
    return { ok: true, platform: "tiktok", key: "tt:" + parts[2], canonical: "https://www.tiktok.com/@_/video/" + parts[2], needsResolve: false };
  }
  return { ok: false, reason: "tiktok_unsupported_type" };
}

const YT_QUALITIES = [360, 480, 720];
const YT_DEFAULT_QUALITY = 480;
function withQuality(body, tokens, chosen) {
  let rest = body;
  for (const token of tokens) rest = rest.split(token).join(" ");
  rest = rest.replace(/[۰-۹]/g, (d) => "۰۱۲۳۴۵۶۷۸۹".indexOf(d)).replace(/[٠-٩]/g, (d) => "٠١٢٣٤٥٦٧٨٩".indexOf(d));
  const found = /(?:^|\s)(\d{3,4})p?(?=\s|$)/i.exec(rest);
  if (!found) return { request: true, ...chosen, quality: YT_DEFAULT_QUALITY, qualityDefault: true };
  const q = Number(found[1]);
  if (!YT_QUALITIES.includes(q)) return { request: true, ok: false, reason: "bad_quality" };
  return { request: true, ...chosen, quality: q };
}

// A member's answer to the quality question: exactly 360 / 480 / 720 (optional "p", Persian or Arabic digits), nothing else.
export function parseQualityAnswer(text) {
  const t = String(text || "").trim().replace(/[۰-۹]/g, (d) => "۰۱۲۳۴۵۶۷۸۹".indexOf(d)).replace(/[٠-٩]/g, (d) => "٠١٢٣٤٥٦٧٨٩".indexOf(d));
  const m = /^(360|480|720)p?$/i.exec(t);
  return m ? Number(m[1]) : null;
}

export function parseYesNo(text) {
  const t = String(text || "").replace(/[\u200c\u200e\u200f]/g, "").replace(/ي/g, "ی").replace(/ك/g, "ک").trim().toLowerCase().replace(/[.!؟?،,]+$/g, "");
  if (["بله", "بلی", "آره", "اره", "yes", "y"].includes(t)) return true;
  if (["نه", "نخیر", "خیر", "no", "n"].includes(t)) return false;
  return null;
}

// Returns { request: false } when the message is not a downloader request (let other handlers see it),
// { request: true, silent: true } for a bare "/", or { request: true, ok, ... } with the parsed link / error reason.
export function parseDownloadRequest(text) {
  const raw = String(text || "").trim();
  if (!raw.startsWith("/")) return { request: false };
  const body = raw.slice(1).trim();
  if (!body) return { request: true, silent: true };
  const tokens = extractLinkTokens(body);
  if (!tokens.length) return { request: false };
  const parsed = tokens.map(parseOne);
  const good = parsed.filter((p) => p.ok);
  const keys = new Set(good.map((p) => p.key));
  if (keys.size > 1 || (keys.size === 1 && parsed.some((p) => !p.ok))) return { request: true, ok: false, reason: "multiple_links" };
  if (good.length) return good[0].platform === "youtube" ? withQuality(body, tokens, good[0]) : { request: true, ...good[0] };
  return { request: true, ...parsed[0] };
}
