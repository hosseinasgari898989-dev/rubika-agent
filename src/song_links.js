import { parseDownloadRequest } from "./dl_links.js";

const strip = (s) => s.replace(/^[\s\u200b\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff]+|[\s\u200b\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff]+$/g, "");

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
