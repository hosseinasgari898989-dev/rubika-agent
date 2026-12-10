import { parseSongRequest } from "../src/song_links.js";

const urls = JSON.parse(process.argv[2]);
console.log(JSON.stringify(urls.map((u) => {
  const r = parseSongRequest("// " + u);
  return { url: u, ok: r.ok === true, canonical: r.canonical ?? null };
})));
