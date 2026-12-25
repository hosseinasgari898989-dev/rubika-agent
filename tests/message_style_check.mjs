import assert from "node:assert/strict";
import { withStyle, BREAK, songCaption } from "../src/message_style.js";
import { linkText } from "../src/link_delivery.js";

const e = withStyle("sendMessage", { text: "❌ دانلود انجام نشد؛ کمی بعد دوباره امتحان کن." });
assert.equal(e.text, "❌ دانلود انجام نشد" + BREAK + "کمی بعد دوباره امتحان کن.");
assert.deepEqual(e.metadata.meta_data_parts.map((p) => p.type), ["Bold", "Quote"]);
assert.equal(e.text.slice(0, e.metadata.meta_data_parts[1].length), "❌ دانلود انجام نشد");

const q = withStyle("editMessageText", { text: "🎬 ویدیو؟\nروی همین پیام ریپلای کن.\n⏱ ۳ دقیقه" });
for (const p of q.metadata.meta_data_parts) assert.ok(["🎬 ویدیو؟", "روی همین پیام ریپلای کن."].includes(q.text.slice(p.from_index, p.from_index + p.length)));

const plain = { text: "سلام" };
assert.equal(withStyle("sendMessage", plain), plain);
assert.equal(withStyle("deleteMessage", { message_id: "1" }).metadata, undefined);

const url = "https://mega.nz/file/x#y";
const caption = "H\n✫───୨୧───✫\n🎵 T\n🎤 A\n🔗 https://www.shazam.com/track/1\n♡ foot";
const song = linkText("song", "link_mode", url, caption);
assert.ok(song.indexOf(url) < song.indexOf("shazam.com"));
assert.ok(song.indexOf("shazam.com") < song.indexOf("♡ foot"));
assert.ok(!song.includes("🔗"));
assert.ok(linkText("dl", "over_limit", url).includes("📥 دانلودر"));
assert.ok(linkText("song", "upload_failed", url).includes(url));
const old = "H\n🎵 T\n🔗 https://www.deezer.com/track/2\n♡ foot";
assert.equal(songCaption(old), "H\n🎵 T\n\n🔎 لینک آهنگ:\nhttps://www.deezer.com/track/2\n♡ foot");
assert.ok(songCaption(caption).includes("🔎 شزم:"));
assert.equal(songCaption("no link"), "no link");
const w = withStyle("sendFile", { text: "H\n⚠️ نسخهٔ کامل پیدا نشد؛ این فقط پیش‌نمایش ۳۰ ثانیه‌ای است." });
assert.deepEqual(w.metadata.meta_data_parts.map((p) => p.type), ["Bold", "Quote"]);
console.log("message_style: all checks passed");
