import { parseDownloadRequest, extractLinkTokens } from "./dl_links.js";

const strip = (s) => s.replace(/^[\s\u200b\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff]+|[\s\u200b\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff]+$/g, "");

const SHORTS_HOSTS = new Set(["youtube.com", "www.youtube.com", "m.youtube.com"]);
const SHORTS_PATH = /^\/shorts\/([A-Za-z0-9_-]{11})\/?$/; // same rule as SHORTS_PATH in agent/source/song_finder.py

// Songs accept only YouTube Shorts (youtube.com/shorts/<11-char id>); returns the id or null.
function shortsId(text) {
  for (const token of extractLinkTokens(text)) {
    let url;
    try { url = new URL(/^https?:\/\//i.test(token) ? token : "https://" + token); } catch { continue; }
    if (!SHORTS_HOSTS.has(url.hostname.toLowerCase())) continue;
    const m = SHORTS_PATH.exec(url.pathname);
    if (m) return m[1];
  }
  return null;
}

export function parseSongRequest(text) {
  if (typeof text !== "string") return null;
  const t = strip(text);
  if (!t.startsWith("//")) return null;
  const rest = strip(t.slice(2));
  if (!rest) return { request: true, mode: "file" };
  if (rest.startsWith("/")) return null; // "///" is not a song request
  let r;
  try { r = parseDownloadRequest("/ " + rest); } catch { return null; }
  if (!r || !r.request) return { request: true, mode: "link", ok: false, reason: "invalid_link", key: null, platform: null, canonical: null, needsResolve: false };
  if (r.ok === true && r.platform === "youtube") {
    const id = shortsId(rest);
    if (!id || r.key !== "yt:" + id) return { request: true, mode: "link", ok: false, reason: "youtube_not_shorts", key: null, platform: "youtube", canonical: null, needsResolve: false };
    return { request: true, mode: "link", ok: true, reason: null, key: r.key, platform: "youtube", canonical: "https://www.youtube.com/shorts/" + id, needsResolve: false };
  }
  return {
    request: true,
    mode: "link",
    ok: r.ok === true,
    reason: r.ok === true ? null : (r.reason || "invalid_link"),
    key: r.key ?? null,
    platform: r.platform ?? null,
    canonical: r.canonical ?? null,
    needsResolve: !!r.needsResolve,
  };
}
