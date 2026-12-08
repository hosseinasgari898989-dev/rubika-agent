import { parseSongRequest } from "../src/song_links.js";
import { parseDownloadRequest } from "../src/dl_links.js";

let n = 0, bad = 0;
const ok = (c, m) => { n++; if (!c) { bad++; console.log("FAIL:", m); } };

const IG = "https://www.instagram.com/reel/ABC123xyz/";
const TT = "https://www.tiktok.com/@someone/video/7234567890123456789";

// non-song text
for (const t of ["", "hello", "/ " + IG, "/" + IG, "///", "/// " + IG, "/ //", "x // y", null, undefined, 42]) {
  ok(parseSongRequest(t) === null, "not a song request: " + JSON.stringify(t));
}

// file mode
for (const t of ["//", "  //  ", "//\n", "\u200f//"]) {
  const r = parseSongRequest(t);
  ok(r && r.request === true && r.mode === "file", "file mode: " + JSON.stringify(t));
}

// link mode maps the existing parser one-to-one
for (const [name, text] of [
  ["instagram", "// " + IG],
  ["no space", "//" + IG],
  ["emoji + persian punctuation", "// 😍 " + IG + " 🔥،"],
  ["tiktok", "// " + TT],
  ["tiktok photo", "// https://www.tiktok.com/@someone/photo/7234567890123456789"],
]) {
  const r = parseSongRequest(text);
  const e = parseDownloadRequest("/ " + text.slice(2).trim());
  ok(r && r.request === true && r.mode === "link", name + ": shape");
  ok(r.ok === (e.ok === true), name + ": ok mirrors parser");
  ok(r.key === (e.key ?? null) && r.platform === (e.platform ?? null) && r.canonical === (e.canonical ?? null), name + ": key/platform/canonical mirror parser");
  ok(r.needsResolve === !!e.needsResolve, name + ": needsResolve mirrors parser");
  ok(r.ok === true && r.reason === null && !!r.key && !!r.canonical, name + ": accepted link has key and canonical");
}

// refusals
let r = parseSongRequest("// " + IG + " " + TT);
ok(r && r.mode === "link" && r.ok === false && r.reason === "multiple_links", "two links -> multiple_links");
r = parseSongRequest("// https://www.instagram.com/stories/someone/1234567890/");
ok(r && r.ok === false && r.reason === "instagram_stories_unsupported", "stories refused");
r = parseSongRequest("// https://example.com/video/1");
ok(r && r.ok === false && r.reason === "unsupported_platform", "other platform refused");
r = parseSongRequest("// not a link at all");
ok(r && r.mode === "link" && r.ok === false && typeof r.reason === "string" && r.reason.length > 0, "text without link refused with a reason");

if (bad) { console.log(`${bad} of ${n} checks failed`); process.exit(1); }
console.log(`all checks passed (${n})`);
