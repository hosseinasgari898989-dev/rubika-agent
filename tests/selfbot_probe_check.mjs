import assert from "node:assert/strict";
import { probeSelfbot, safeApiUrl } from "../src/selfbot_probe.js";

assert.equal(new URL(safeApiUrl("https://a.iranlms.ir/")).hostname, "a.iranlms.ir");
for (const bad of ["http://a.iranlms.ir/", "https://iranlms.ir.evil.com/", "https://u:p@a.iranlms.ir/", "x"]) {
  assert.equal(safeApiUrl(bad), null);
}

const dc = () => new Response(JSON.stringify({ data: { API: { 1: "https://a.iranlms.ir" }, default_api: "1" } }));
const calls = [];
const good = await probeSelfbot(async (url) => {
  calls.push(url);
  return calls.length === 1 ? dc() : new Response("{}");
});
assert.equal(good.ok, true);
assert.equal(calls.length, 2);

const down = await probeSelfbot(async () => { throw new TypeError("network"); });
assert.equal(down.ok, false);
assert.equal(down.dc.error, "TypeError");

const evil = await probeSelfbot(async () =>
  new Response(JSON.stringify({ data: { API: { 1: "https://evil.com/" }, default_api: "1" } })));
assert.equal(evil.api.error, "no_api_url");
console.log("selfbot probe checks passed");
