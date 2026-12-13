import assert from "node:assert/strict";
import { isBridgeUrl, rubikaRoute, resetRubikaRouteForTests } from "../src/rubika_base.js";
import { rb as dlRb } from "../src/dl_intake.js";

const good = ["https://a.trycloudflare.com", "https://abc-123.trycloudflare.com/", "https://-a.trycloudflare.com"];
const bad = [
  "http://a.trycloudflare.com",
  "https://trycloudflare.com",
  "https://a.trycloudflare.com.evil.com",
  "https://a.trycloudflare.com/path",
  "https://a.trycloudflare.com/?q=1",
  "https://a.b.trycloudflare.com",
  "https://a_.trycloudflare.com",
];
for (const value of good) assert.equal(isBridgeUrl(value), true, value);
for (const value of bad) assert.equal(isBridgeUrl(value), false, value);

function makeEnv(rows, secret = "s".repeat(32)) {
  return {
    PHONE_RELAY_SECRET: secret,
    DB: {
      prepare(sql) {
        assert.equal(sql, "SELECT key, value FROM panel_state WHERE key IN (?, ?)");
        return {
          bind(...args) {
            assert.deepEqual(args, ["bridge_on", "bridge_url"]);
            return {
              async all() { return { results: rows.map(([key, value]) => ({ key, value })) }; },
            };
          },
        };
      },
    },
  };
}

resetRubikaRouteForTests();
assert.deepEqual(await rubikaRoute({}), { base: "https://botapi.rubika.ir/v3", secret: "", bridge: false });
resetRubikaRouteForTests();
assert.deepEqual(
  await rubikaRoute(makeEnv([["bridge_on", "true"], ["bridge_url", "https://a.trycloudflare.com"]])),
  { base: "https://a.trycloudflare.com/v3", secret: "s".repeat(32), bridge: true },
);
for (const url of bad) {
  resetRubikaRouteForTests();
  assert.deepEqual(
    await rubikaRoute(makeEnv([["bridge_on", "true"], ["bridge_url", url]])),
    { base: "https://botapi.rubika.ir/v3", secret: "", bridge: false },
    url,
  );
}
resetRubikaRouteForTests();
assert.deepEqual(
  await rubikaRoute(makeEnv([["bridge_on", "true"], ["bridge_url", "https://a.trycloudflare.com"]], "short")),
  { base: "https://botapi.rubika.ir/v3", secret: "", bridge: false },
);
resetRubikaRouteForTests();
assert.deepEqual(
  await rubikaRoute({ PHONE_RELAY_SECRET: "s".repeat(32), DB: { prepare() { throw new Error("D1 unavailable"); } } }),
  { base: "https://botapi.rubika.ir/v3", secret: "", bridge: false },
);

resetRubikaRouteForTests();
let captured;
const oldFetch = globalThis.fetch;
globalThis.fetch = async (url, init) => {
  captured = { url: String(url), headers: new Headers(init.headers) };
  return new Response(JSON.stringify({ status: "OK" }), { status: 200 });
};
try {
  const env = {
    RUBIKA_TOKEN: " TESTTOKEN ",
    DB: { prepare() { return { bind() { return { async all() { return { results: [] }; } }; } }; } },
  };
  assert.equal((await dlRb(env, "sendMessage", { chat_id: "b0" })).ok, true);
  assert.equal(captured.url, "https://botapi.rubika.ir/v3/TESTTOKEN/sendMessage");
  assert.equal(captured.headers.has("x-relay-secret"), false);
  resetRubikaRouteForTests();
  const bridgeEnv = makeEnv([["bridge_on", "true"], ["bridge_url", "https://a.trycloudflare.com"]]);
  bridgeEnv.RUBIKA_TOKEN = "TESTTOKEN";
  await dlRb(bridgeEnv, "sendMessage", {});
  assert.equal(captured.url, "https://a.trycloudflare.com/v3/TESTTOKEN/sendMessage");
  assert.equal(captured.headers.get("x-relay-secret"), "s".repeat(32));
} finally {
  globalThis.fetch = oldFetch;
  resetRubikaRouteForTests();
}
console.log("rubika_route: all checks passed");
