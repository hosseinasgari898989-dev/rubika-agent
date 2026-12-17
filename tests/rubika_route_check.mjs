import assert from "node:assert/strict";
import fs from "node:fs";
import { isBridgeUrl, rubikaRoute, resetRubikaRouteForTests } from "../src/rubika_base.js";
import { rb as dlRb } from "../src/dl_intake.js";

const fixture = JSON.parse(fs.readFileSync(new URL("./fixtures/bridge_urls.json", import.meta.url), "utf8"));
const good = fixture.good;
const bad = fixture.bad;

if (process.argv.includes("--parity-json")) {
  console.log(JSON.stringify([...good, ...bad].map((value) => isBridgeUrl(value))));
  process.exit(0);
}

for (const value of good) assert.equal(isBridgeUrl(value), true, value);
for (const value of bad) assert.equal(isBridgeUrl(value), false, value);

function makeEnv(rows, secret = "s".repeat(32)) {
  return {
    PHONE_RELAY_SECRET: secret,
    DB: {
      prepare(sql) {
        assert.equal(sql, "SELECT key AS k, value AS v FROM panel_state WHERE key IN (?, ?)");
        return {
          bind(...args) {
            assert.deepEqual(args, ["bridge_on", "bridge_url"]);
            return {
              async all() { return { results: rows.map(([key, value]) => ({ k: key, v: value })) }; },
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
// Concurrent callers must share ONE query (D1 budget).
{
  resetRubikaRouteForTests();
  let queryCount = 0;
  const countingEnv = {
    PHONE_RELAY_SECRET: "s".repeat(32),
    DB: {
      prepare() {
        queryCount += 1;
        return {
          bind() {
            return {
              async all() {
                await new Promise((resolve) => setTimeout(resolve, 5));
                return { results: [{ k: "bridge_on", v: "true" }, { k: "bridge_url", v: "https://a.trycloudflare.com" }] };
              },
            };
          },
        };
      },
    },
  };
  const [first, second, third] = await Promise.all([
    rubikaRoute(countingEnv), rubikaRoute(countingEnv), rubikaRoute(countingEnv),
  ]);
  assert.equal(queryCount, 1, "concurrent rubikaRoute calls must run one D1 query");
  assert.equal(first.bridge, true);
  assert.deepEqual(second, first);
  assert.deepEqual(third, first);
  resetRubikaRouteForTests();
}
console.log("rubika_route: all checks passed");
