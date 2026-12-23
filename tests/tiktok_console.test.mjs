import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const dataModuleUrl = source => "data:text/javascript;base64," + Buffer.from(source).toString("base64");
const publishingControlSource = fs.readFileSync(path.join(root, "src/publishing_control.js"), "utf8");
const publishingControlModuleUrl = dataModuleUrl(publishingControlSource);
const consoleTikTokSource = fs.readFileSync(path.join(root, "src/console_tiktok.js"), "utf8")
  .replaceAll('"./publishing_control.js"', '"' + publishingControlModuleUrl + '"');
assert.ok(!consoleTikTokSource.includes("./publishing_control.js"), "TikTok test must resolve shared publishing control from its data URL");
const tiktokModule = await import(dataModuleUrl(consoleTikTokSource));
const failedMediaModule = await import(dataModuleUrl(fs.readFileSync(path.join(root, "src/console_failed_media.js"), "utf8")));
const { handleTikTokConsoleApi, normalizeTikTokAccount } = tiktokModule;
const { handleFailedMedia } = failedMediaModule;

const json = (body, status = 200) => new Response(JSON.stringify(body), {
  status, headers: { "content-type": "application/json" },
});
const helpers = {
  json,
  readJson: async request => {
    try { return { ok: true, value: await request.json() }; }
    catch { return { ok: false, status: 400, error: "invalid_json" }; }
  },
};

class FakeStatement {
  constructor(db, sql) { this.db = db; this.sql = sql; this.values = []; }
  bind(...values) { this.values = values; return this; }
  async first() {
    this.db.reads += 1;
    if (this.sql.includes("SELECT id, enabled FROM sources")) {
      const handle = String(this.values[0]).toLowerCase();
      const row = [...this.db.sources.values()].find(x =>
        x.platform === "tiktok" && String(x.source_key).replace(/@/g, "").toLowerCase() === handle);
      return row ? { id: row.id, enabled: row.enabled } : null;
    }
    if (this.sql.includes("COUNT(*) AS n FROM failed_media WHERE source <> 'tiktok'")) {
      return { n: [...this.db.failedMedia.values()].filter(x => x.source !== "tiktok").length };
    }
    return null;
  }
  async all() {
    this.db.reads += 1;
    if (this.sql.includes("FROM sources WHERE platform IN")) {
      return { results: [...this.db.sources.values()].map(x => ({ ...x })) };
    }
    if (this.sql.includes(" AS proof") && this.sql.includes(" AS unknown")) {
      const ids = new Set(this.values.map(String));
      const rows = [...this.db.queue.values()].filter(queue =>
        ids.has(String(queue.id)) && queue.platform === "tiktok");
      return { results: rows.map(queue => {
        const item = [...this.db.items.values()].find(candidate =>
          candidate.platform === "tiktok" && candidate.external_id === queue.external_id);
        const attempts = item ? this.db.attempts.filter(attempt => attempt.item_id === item.id) : [];
        return {
          id: queue.id,
          status: queue.status,
          last_error_code: queue.last_error_code,
          item_status: item?.status ?? null,
          sent_at: item?.sent_at ?? null,
          rubika_message_id: item?.rubika_message_id ?? null,
          proof: attempts.some(attempt => attempt.status === "sent" || attempt.rubika_message_id != null) ? 1 : 0,
          unknown: attempts.some(attempt => ["uncertain", "started"].includes(attempt.status)) ? 1 : 0,
        };
      }) };
    }
    if (this.sql.includes("FROM automation_queue q")) {
      assert.match(this.sql, /ORDER BY COALESCE\(fm\.created_at, q\.updated_at, q\.created_at\) DESC, q\.id DESC/);
      return { results: this.db.unsentRows.map(x => ({ ...x })) };
    }
    if (this.sql.includes("FROM failed_media WHERE source <> 'tiktok'")) {
      return {
        results: [...this.db.failedMedia.values()]
          .filter(x => x.source !== "tiktok")
          .sort((a,b) => String(b.created_at).localeCompare(String(a.created_at)))
          .slice(0, Number(this.values[0] || 50)),
      };
    }
    return { results: [] };
  }
  async run() {
    this.db.writes += 1;
    const v = this.values;
    if (this.sql.startsWith("INSERT INTO sources")) {
      const disabled = this.sql.includes("VALUES (?, 'tiktok', ?, 0,");
      const row = {
        id: v[0], platform: "tiktok", source_key: v[1],
        display_name: disabled ? null : v[2],
        enabled: disabled ? 0 : 1,
        created_at: "2026-11-05T20:00:00.000Z", last_checked_at: null,
        last_seen_published_at: null,
      };
      this.db.sources.set(row.id, row);
      return { meta: { changes: 1 } };
    }
    if (this.sql.startsWith("UPDATE sources SET source_key")) {
      const row = this.db.sources.get(v[2]);
      if (!row || Number(row.enabled) !== 0) return { meta: { changes: 0 } };
      Object.assign(row, { source_key: v[0], display_name: v[1], enabled: 1,
        created_at: "2026-11-05T20:00:00.000Z", last_checked_at: null,
        last_seen_published_at: null });
      return { meta: { changes: 1 } };
    }
    if (this.sql.startsWith("UPDATE sources SET enabled = 0")) {
      const row = this.db.sources.get(v[0]);
      if (!row) return { meta: { changes: 0 } };
      row.enabled = 0;
      return { meta: { changes: 1 } };
    }
    if (this.sql.startsWith("UPDATE automation_queue SET status = 'queued'") &&
        this.sql.includes("json_remove(COALESCE(metadata_json")) {
      const ids = new Set(v.map(String));
      let changes = 0;
      for (const queue of this.db.queue.values()) {
        if (!ids.has(String(queue.id)) || queue.platform !== "tiktok" ||
            !["failed", "skipped", "uncertain"].includes(queue.status)) continue;
        queue.status = "queued";
        queue.last_error_code = null;
        const metadata = typeof queue.metadata_json === "string"
          ? JSON.parse(queue.metadata_json || "{}") : { ...(queue.metadata_json || {}) };
        delete metadata.owner_release;
        queue.metadata_json = metadata;
        changes += 1;
      }
      return { meta: { changes } };
    }
    if (this.sql.startsWith("UPDATE delivery_attempts SET status = 'failed'") &&
        this.sql.includes("owner_confirmed_not_posted")) {
      const ids = new Set(v.map(String));
      let changes = 0;
      for (const attempt of this.db.attempts) {
        if (ids.has(String(attempt.item_id)) && ["uncertain", "started"].includes(attempt.status) &&
            attempt.rubika_message_id == null) {
          attempt.status = "failed";
          attempt.error_code = "owner_confirmed_not_posted";
          changes += 1;
        }
      }
      return { meta: { changes } };
    }
    if (this.sql.startsWith("UPDATE items SET status = 'ready'")) {
      const ids = new Set(v.map(String));
      let changes = 0;
      for (const item of this.db.items.values()) {
        if (ids.has(String(item.id)) && ["uncertain", "sending"].includes(item.status) &&
            item.sent_at == null && item.rubika_message_id == null) {
          item.status = "ready";
          item.last_error_code = null;
          changes += 1;
        }
      }
      return { meta: { changes } };
    }
    if (this.sql.startsWith("UPDATE automation_queue SET metadata_json = json_set")) {
      const ids = new Set(v.map(String));
      let changes = 0;
      for (const queue of this.db.queue.values()) {
        if (ids.has(String(queue.id)) && queue.platform === "tiktok") {
          const metadata = typeof queue.metadata_json === "string"
            ? JSON.parse(queue.metadata_json || "{}") : { ...(queue.metadata_json || {}) };
          metadata.owner_release = "2026-12-22T00:00:00Z";
          queue.metadata_json = metadata;
          changes += 1;
        }
      }
      return { meta: { changes } };
    }
    if (this.sql.startsWith("UPDATE automation_queue SET status = 'queued'")) {
      const queue = this.db.queue.get(v[0]);
      if (!queue || queue.platform !== "tiktok" || !["failed","skipped"].includes(queue.status)) {
        return { meta: { changes: 0 } };
      }
      const item = [...this.db.items.values()].find(x =>
        x.platform === "tiktok" && x.external_id === queue.external_id);
      const attempts = item ? this.db.attempts.filter(x => x.item_id === item.id) : [];
      const blocked = !item || ["sent","sending","uncertain"].includes(item.status) ||
        item?.sent_at || item?.rubika_message_id ||
        attempts.some(x => ["sent","uncertain","started"].includes(x.status));
      if (blocked) return { meta: { changes: 0 } };
      queue.status = "queued";
      queue.last_error_code = null;
      return { meta: { changes: 1 } };
    }
    return { meta: { changes: 0 } };
  }
}
class FakeDB {
  constructor() {
    this.sql = [];
    this.sources = new Map();
    this.failedMedia = new Map();
    this.items = new Map();
    this.queue = new Map();
    this.attempts = [];
    this.ledger = new Map();
    this.unsentRows = [];
    this.reads = 0;
    this.writes = 0;
  }
  prepare(sql) { this.sql.push(sql); return new FakeStatement(this, sql); }
  async batch(statements) { return Promise.all(statements.map(statement => statement.run())); }
}
const request = (path, method = "GET", body = undefined) => new Request(
  "https://worker.test/api/console" + path,
  { method, headers: body === undefined ? {} : { "content-type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body) },
);
const call = (db, path, method = "GET", body = undefined) => {
  const req = request(path, method, body);
  const sub = new URL(req.url).pathname.slice("/api/console".length).replace(/\/+$/, "");
  return handleTikTokConsoleApi(req, { DB: db }, helpers, sub, method);
};

assert.equal(normalizeTikTokAccount("@New_Creator.1"), "new_creator.1");
assert.equal(normalizeTikTokAccount("https://www.tiktok.com/@New_Creator.1/"), "new_creator.1");
assert.equal(
  normalizeTikTokAccount("https://www.tiktok.com/@New_Creator.1/?_r=1&_t=ZS-8xyz#share"),
  "new_creator.1",
);
assert.equal(normalizeTikTokAccount("https://youtube.com/@new_creator"), null);
assert.equal(normalizeTikTokAccount("https://tiktok.com.evil.example/@new_creator?_r=1"), null);
assert.equal(normalizeTikTokAccount("https://evil@www.tiktok.com/@new_creator?_r=1"), null);
assert.equal(normalizeTikTokAccount("http://www.tiktok.com/@new_creator?_r=1"), null);
assert.equal(normalizeTikTokAccount("https://www.tiktok.com/@new_creator/video/1234567890123456"), null);
assert.equal(normalizeTikTokAccount("new..creator"), null);

// Add accepts @handle and profile URLs, normalizes case, and rejects duplicates/bad hosts.
{
  const db = new FakeDB();
  let response = await call(db, "/sources", "POST", { platform: "tiktok", source_key: "@NewCreator" });
  assert.equal(response.status, 201);
  assert.equal((await response.json()).source_key, "newcreator");
  const insertSql = db.sql.find(sql => sql.startsWith("INSERT INTO sources"));
  assert.match(insertSql, /created_at/);
  assert.match(insertSql, /strftime\('%Y-%m-%dT%H:%M:%fZ','now'\)/);
  response = await call(db, "/sources", "POST", {
    platform: "tiktok", source_key: "https://www.tiktok.com/@newcreator/",
  });
  assert.equal(response.status, 409);
  response = await call(db, "/sources", "POST", {
    platform: "tiktok", source_key: "https://youtube.com/@another",
  });
  assert.equal(response.status, 400);
  assert.equal(db.sources.size, 1);
}

// The source list exposes legacy config profiles plus D1-managed accounts on the account page.
{
  const db = new FakeDB();
  db.sources.set("tiktok:customcreator", {
    id: "tiktok:customcreator", platform: "tiktok", source_key: "customcreator",
    enabled: 1, created_at: "2026-11-05T20:00:00Z",
  });
  const response = await call(db, "/sources?platform=tiktok");
  const rows = (await response.json()).items;
  assert.ok(rows.some(x => x.source_key === "meloaep_"), "legacy config account remains visible");
  assert.ok(rows.some(x => x.source_key === "customcreator"), "D1-managed account is visible");
}

// A legacy config account can be removed without an existing D1 row, then re-added with a fresh cutoff.
{
  const db = new FakeDB();
  let response = await call(db, "/sources/tiktok%3Ameloaep_", "DELETE");
  assert.equal(response.status, 200);
  assert.equal(db.sources.get("tiktok:meloaep_").enabled, 0);
  const disabledInsertSql = db.sql.find(sql => sql.startsWith("INSERT INTO sources"));
  assert.match(disabledInsertSql, /created_at/);
  assert.match(disabledInsertSql, /strftime\('%Y-%m-%dT%H:%M:%fZ','now'\)/);
  response = await call(db, "/sources", "POST", {
    platform: "tiktok", source_key: "https://www.tiktok.com/@meloaep_/",
  });
  assert.equal(response.status, 201);
  assert.equal(db.sources.get("tiktok:meloaep_").enabled, 1);
  assert.equal(db.sources.get("tiktok:meloaep_").created_at, "2026-11-05T20:00:00.000Z");
}

// Removing an account soft-disables the source only; historical rows and queue/ledger evidence stay.
{
  const db = new FakeDB();
  db.sources.set("tiktok:oldcreator", {
    id: "tiktok:oldcreator", platform: "tiktok", source_key: "oldcreator",
    enabled: 1, created_at: "2026-10-01T00:00:00Z",
  });
  db.items.set("tiktok:1234567890123456", { id: "tiktok:1234567890123456", status: "failed" });
  db.queue.set("tiktok:1234567890123456", { id: "tiktok:1234567890123456", status: "failed" });
  db.attempts.push({ item_id: "tiktok:1234567890123456", status: "failed" });
  db.ledger.set("tiktok:1234567890123456", { status: "failed", history: ["attempt-1"] });
  const before = {
    items: JSON.stringify([...db.items]), queue: JSON.stringify([...db.queue]),
    attempts: JSON.stringify(db.attempts), ledger: JSON.stringify([...db.ledger]),
  };
  const response = await call(db, "/sources/tiktok%3Aoldcreator", "DELETE");
  assert.equal(response.status, 200);
  assert.equal(db.sources.get("tiktok:oldcreator").enabled, 0);
  assert.deepEqual({
    items: JSON.stringify([...db.items]), queue: JSON.stringify([...db.queue]),
    attempts: JSON.stringify(db.attempts), ledger: JSON.stringify([...db.ledger]),
  }, before);
  const list = await call(db, "/sources");
  const data = await list.json();
  assert.equal(data.items.find(x => x.source_key === "oldcreator").enabled, 0);
}

// The dedicated TikTok section makes exactly one D1 read for all rows and delivery guards.
{
  const db = new FakeDB();
  db.unsentRows = [
    { id: "tiktok:7616247520657771796", account: "newcreator", created_at: "2026-11-05T20:00:00Z", can_resend: 1, already_sent: 0, failed_media_id: "fm_" + "a".repeat(24), original_share_url: "https://mega.nz/file/AbCd1234#" + "A".repeat(43), failed_media_status: "stored" },
    { id: "tiktok:7616247520657771797", account: "oldcreator", created_at: "2026-11-04T20:00:00Z", can_resend: 0, already_sent: 1 },
  ];
  const response = await call(db, "/tiktok-unsent");
  assert.equal(response.status, 200);
  const data = await response.json();
  assert.equal(data.items.length, 2);
  assert.equal(data.items[0].account, "newcreator");
  assert.ok(data.items[0].failed_media_id);
  assert.match(data.items[0].original_share_url, /^https:\/\/mega\.nz\/file\//);
  assert.equal(data.items[0].failed_media_status, "stored");
  assert.equal(db.reads, 1);
  const listSql = db.sql.find(sql => sql.includes("FROM automation_queue q"));
  assert.match(listSql, /fm\.share_url AS original_share_url/);
  assert.match(listSql, /fm\.id AS failed_media_id/);
}

// The generic list query excludes TikTok at SQL level; no row is changed.
{
  const db = new FakeDB();
  db.failedMedia.set("fm_mob", { id: "fm_mob", source: "mob_x", created_at: "2026-11-05T20:00:00Z" });
  db.failedMedia.set("fm_tiktok", { id: "fm_tiktok", source: "tiktok", created_at: "2026-11-05T21:00:00Z" });
  const response = await handleFailedMedia(request("/failed-media/list", "POST", { limit: 50 }), { DB: db }, helpers, "/failed-media/list", "POST");
  const data = await response.json();
  assert.deepEqual(data.items.map(x => x.source), ["mob_x"]);
  assert.equal(db.failedMedia.size, 2);
}

// A resend click performs one conditional write, and a second click cannot queue it twice.
{
  const db = new FakeDB(), id = "tiktok:7616247520657771796", externalId = "7616247520657771796";
  db.items.set("tiktok:" + externalId, {
    id: "tiktok:" + externalId, platform: "tiktok", external_id: externalId, status: "failed",
    sent_at: null, rubika_message_id: null,
  });
  db.queue.set("tiktok:" + externalId, {
    id: "tiktok:" + externalId, platform: "tiktok", external_id: externalId,
    status: "failed", last_error_code: "rubika_rejected_upload_failed",
  });
  db.attempts.push({ item_id: "tiktok:" + externalId, status: "failed" });
  let response = await call(db, "/tiktok-unsent/" + id + "/resend", "POST", {});
  assert.equal(response.status, 200);
  assert.equal(db.queue.get("tiktok:" + externalId).status, "queued");
  assert.equal(db.writes, 1);
  response = await call(db, "/tiktok-unsent/" + id + "/resend", "POST", {});
  assert.equal(response.status, 409);
  assert.equal(db.writes, 2);
  assert.equal(db.queue.get("tiktok:" + externalId).status, "queued");
}

// A sent receipt or a started/uncertain attempt blocks resend even if a failed-media row remains.
{
  const db = new FakeDB(), id = "tiktok:7616247520657771797", externalId = "7616247520657771797";
  db.items.set("tiktok:" + externalId, {
    id: "tiktok:" + externalId, platform: "tiktok", external_id: externalId, status: "sent",
    sent_at: "2026-11-05T20:00:00Z", rubika_message_id: "message-1",
  });
  db.queue.set("tiktok:" + externalId, {
    id: "tiktok:" + externalId, platform: "tiktok", external_id: externalId, status: "failed",
  });
  db.attempts.push({ item_id: "tiktok:" + externalId, status: "sent" });
  const response = await call(db, "/tiktok-unsent/" + id + "/resend", "POST", {});
  assert.equal(response.status, 409);
  assert.equal(db.queue.get("tiktok:" + externalId).status, "failed");
}

// Cross-request double-click race: the conditional UPDATE allows exactly one winner.
{
  const db = new FakeDB(), id = "tiktok:7616247520657771798", externalId = "7616247520657771798";
  db.items.set("tiktok:" + externalId, {
    id: "tiktok:" + externalId, platform: "tiktok", external_id: externalId, status: "failed",
    sent_at: null, rubika_message_id: null,
  });
  db.queue.set("tiktok:" + externalId, {
    id: "tiktok:" + externalId, platform: "tiktok", external_id: externalId, status: "failed",
  });
  const results = await Promise.all([
    call(db, "/tiktok-unsent/" + id + "/resend", "POST", {}),
    call(db, "/tiktok-unsent/" + id + "/resend", "POST", {}),
  ]);
  assert.deepEqual(results.map(x => x.status).sort(), [200, 409]);
  assert.equal(db.queue.get("tiktok:" + externalId).status, "queued");
}
// Owner batch retry queues definite failures without confirmation, but uncertain rows require it.
{
  const db = new FakeDB();
  const failedId = "tiktok:7616247520657771801";
  db.queue.set(failedId, {
    id: failedId, platform: "tiktok", external_id: "7616247520657771801",
    status: "failed", last_error_code: "not_sent_ConnectionError", metadata_json: {},
  });
  db.items.set(failedId, {
    id: failedId, platform: "tiktok", external_id: "7616247520657771801",
    status: "failed", sent_at: null, rubika_message_id: null,
  });
  db.attempts.push({ item_id: failedId, status: "failed" });
  const response = await call(db, "/tiktok-unsent/retry-batch", "POST", { ids: [failedId] });
  assert.equal(response.status, 200);
  const data = await response.json();
  assert.deepEqual(data.queued, [failedId]);
  assert.deepEqual(data.skipped, []);
  assert.equal(db.queue.get(failedId).status, "queued");
}

// Uncertain delivery cannot be released until the owner explicitly confirms it is not in the channel.
{
  const db = new FakeDB();
  const id = "tiktok:7616247520657771802";
  db.queue.set(id, {
    id, platform: "tiktok", external_id: "7616247520657771802",
    status: "uncertain", last_error_code: "delivery_receipt_missing", metadata_json: {},
  });
  db.items.set(id, {
    id, platform: "tiktok", external_id: "7616247520657771802",
    status: "uncertain", sent_at: null, rubika_message_id: null,
  });
  const attempt = { item_id: id, status: "uncertain", rubika_message_id: null };
  db.attempts.push(attempt);

  let response = await call(db, "/tiktok-unsent/retry-batch", "POST", { ids: [id] });
  assert.equal(response.status, 200);
  let data = await response.json();
  assert.deepEqual(data.queued, []);
  assert.deepEqual(data.skipped, [{ id, reason: "needs_confirmation" }]);
  assert.equal(db.queue.get(id).status, "uncertain");
  assert.equal(db.writes, 0);

  response = await call(db, "/tiktok-unsent/retry-batch", "POST", {
    ids: [id], confirm_not_in_channel: true,
  });
  assert.equal(response.status, 200);
  data = await response.json();
  assert.deepEqual(data.queued, [id]);
  assert.deepEqual(data.skipped, []);
  assert.equal(db.queue.get(id).status, "queued");
  assert.equal(db.items.get(id).status, "ready");
  assert.equal(attempt.status, "failed");
  assert.equal(attempt.error_code, "owner_confirmed_not_posted");
  assert.equal(db.queue.get(id).metadata_json.owner_release, "2026-12-22T00:00:00Z");
}

// An item with a Rubika receipt is never queued again.
{
  const db = new FakeDB();
  const id = "tiktok:7616247520657771803";
  db.queue.set(id, {
    id, platform: "tiktok", external_id: "7616247520657771803",
    status: "failed", last_error_code: "transport_TimeoutError", metadata_json: {},
  });
  db.items.set(id, {
    id, platform: "tiktok", external_id: "7616247520657771803",
    status: "failed", sent_at: null, rubika_message_id: "rubika-message-1",
  });
  const response = await call(db, "/tiktok-unsent/retry-batch", "POST", { ids: [id] });
  assert.equal(response.status, 200);
  const data = await response.json();
  assert.deepEqual(data.queued, []);
  assert.deepEqual(data.skipped, [{ id, reason: "already_sent" }]);
  assert.equal(db.queue.get(id).status, "failed");
}

// Owner-rejected rows remain ineligible for batch retry.
{
  const db = new FakeDB();
  const id = "tiktok:7616247520657771804";
  db.queue.set(id, {
    id, platform: "tiktok", external_id: "7616247520657771804",
    status: "failed", last_error_code: "owner_rejected", metadata_json: {},
  });
  db.items.set(id, {
    id, platform: "tiktok", external_id: "7616247520657771804",
    status: "failed", sent_at: null, rubika_message_id: null,
  });
  const response = await call(db, "/tiktok-unsent/retry-batch", "POST", { ids: [id] });
  assert.equal(response.status, 200);
  const data = await response.json();
  assert.deepEqual(data.queued, []);
  assert.deepEqual(data.skipped, [{ id, reason: "not_retryable" }]);
  assert.equal(db.queue.get(id).status, "failed");
}

// The batch limit is strictly capped at 20 IDs.
{
  const db = new FakeDB();
  const ids = Array.from({ length: 21 }, (_, index) =>
    "tiktok:" + String(7616247520657800000 + index));
  const response = await call(db, "/tiktok-unsent/retry-batch", "POST", { ids });
  assert.equal(response.status, 400);
  assert.deepEqual(await response.json(), { ok: false, error: "invalid_retry_batch" });
  assert.equal(db.reads, 0);
}

// PV resend requeues only definite not-sent failures; unknown results are never released.
{
  const { resendTikTokSendFailures } = await import("../src/console_tiktok.js");
  const db = new FakeDB();
  const safeId = "tiktok:7616247520657771901";
  const unknownId = "tiktok:7616247520657771902";
  for (const id of [safeId, unknownId]) {
    const external_id = id.split(":")[1];
    db.queue.set(id, { id, platform: "tiktok", external_id, status: "failed",
      last_error_code: "not_sent_connectionerror_try3", metadata_json: {} });
    db.items.set(id, { id, platform: "tiktok", external_id, status: "failed",
      sent_at: null, rubika_message_id: null });
  }
  db.attempts.push({ item_id: safeId, status: "failed" }, { item_id: unknownId, status: "uncertain" });
  const base = db.prepare.bind(db);
  db.prepare = sql => sql.includes("/* pv-resend */")
    ? { all: async () => ({ results: [{ id: safeId }, { id: unknownId }] }) }
    : base(sql);
  assert.deepEqual(await resendTikTokSendFailures({ DB: db }), { ok: true, queued: 1, skipped: 1 });
  assert.equal(db.queue.get(safeId).status, "queued");
  assert.equal(db.queue.get(unknownId).status, "failed");
}

// The owner PV command shows the resend screen.
{
  const { processBridgeUpdate } = await import("../src/owner_panel.js");
  const statement = sql => ({
    sql, values: [],
    bind(...values) { this.values = values; return this; },
    async first() {
      return sql.includes("RETURNING value") || this.values[0] === "panel_seq" ? { value: "1" } : null;
    },
    async run() { return { meta: { changes: 1 } }; },
    async all() {
      return { results: sql.includes("/* pv-resend */") ? [{ id: "tiktok:7616247520657771901" }] : [] };
    },
  });
  const DB = {
    prepare: statement,
    async batch(statements) {
      if (statements[0].sql.includes("primary_owner")) {
        return [{ results: [{ primary_owner: "b0owner" }] }, { results: [] }];
      }
      return statements.map(() => ({ meta: { changes: 1 } }));
    },
  };
  const sent = [];
  const realFetch = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    sent.push(JSON.parse(init.body));
    return new Response(JSON.stringify({ status: "OK", data: { message_id: "m1" } }));
  };
  try {
    await processBridgeUpdate(
      { DB, RUBIKA_TOKEN: "x".repeat(32) }, async () => new Response("{}"), "https://worker.test",
      { update: { type: "NewMessage", chat_id: "b0owner",
        new_message: { message_id: "1", text: "/ارسال_تیکتاک" } } },
    );
  } finally {
    globalThis.fetch = realFetch;
  }
  assert.ok(sent.some(body => String(body.text || "").includes("قطعاً ارسال نشده")));
}

// Connection status is authenticated and returns safe queue counters.
{
  const { handleBridgeApi } = await import("../src/bridge_api.js");
  const token = "t".repeat(40);
  const env = { AGENT_API_TOKEN: token, DB: { prepare: () => ({
    first: async () => ({ waiting: 2, stopped: 1, last_sent_at: null, last_error: "not_sent_x", last_error_at: null }),
  }) } };
  const url = "https://worker.test/api/bridge/connection";
  assert.equal((await handleBridgeApi(new Request(url), env)).status, 401);
  const response = await handleBridgeApi(new Request(url, { headers: { authorization: "Bearer " + token } }), env);
  const data = await response.json();
  assert.equal(data.queue.waiting, 2);
  assert.equal(data.queue.stopped, 1);
}

console.log("TikTok console API tests passed");
