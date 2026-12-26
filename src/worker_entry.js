// Worker entry: lets the group-art intake see PV webhook events first and forwards everything else
// to the unchanged worker in index.js. Any failure here falls back to the normal behaviour.
import base from "./index.js";
import { handleArtEvent, handleArtBody } from "./art_intake.js";
import { handleArtApi } from "./art_api.js";
import { handleDlApi } from "./dl_api.js";
import { handleBackupApi } from "./backup_api.js";
import { handleSongApi } from "./song_api.js";
import { handleTgApi } from "./tg_api.js";
import { settleTgJobs } from "./tg_intake.js";
import { handleToolsApi, settleToolsTest } from "./tools_test.js";
import { runD1Guard } from "./d1_guard.js";
import { expirePendingQuestions, runDlLinkCleanupDispatch } from "./dl_cron.js";
import { settleStuckSending } from "./dl_intake.js";
import { cleanupCaches } from "./cache_cleanup.js";
import { handleBridgeIn } from "./bridge_api.js";
import { processBridgeUpdate } from "./owner_panel.js";
import { handleErrorLogApi, logError } from "./error_log.js";

export default {
  async fetch(request, env, ctx) {
    try {
      const pathname = new URL(request.url).pathname;
      if (pathname === "/api/errlog") {
        const logResponse = await handleErrorLogApi(request, env);
        if (logResponse) return logResponse;
      }
      if (pathname.startsWith("/api/dl/")) {
        const dlResponse = await handleDlApi(request, env);
        if (dlResponse) return dlResponse;
      }
      if (pathname.startsWith("/api/backup/")) {
        const backupResponse = await handleBackupApi(request, env);
        if (backupResponse) return backupResponse;
      }
      if (pathname.startsWith("/api/song/")) {
        const songResponse = await handleSongApi(request, env);
        if (songResponse) return songResponse;
      }
      if (pathname.startsWith("/api/tg/")) {
        const tgResponse = await handleTgApi(request, env);
        if (tgResponse) return tgResponse;
      }
      if (pathname.startsWith("/api/tools/")) {
        const toolsResponse = await handleToolsApi(request, env);
        if (toolsResponse) return toolsResponse;
      }
      if (pathname.startsWith("/api/art/")) {
        const apiResponse = await handleArtApi(request, env);
        if (apiResponse) return apiResponse;
      }
      if (pathname === "/bridge/in") {
        const origin = new URL(request.url).origin;
        return await handleBridgeIn(request.clone(), env, ctx, async (update) => {
          let consumed = false;
          try { consumed = await handleArtBody(env, ctx, update); } catch { consumed = false; }
          if (!consumed) await processBridgeUpdate(env, (r) => base.fetch(r, env, ctx), origin, update);
        });
      }
      if (request.method === "POST" && pathname.startsWith("/panel/hook/")) {
        if (await handleArtEvent(env, ctx, request)) {
          return new Response(JSON.stringify({ ok: true }), { status: 200, headers: { "content-type": "application/json" } });
        }
      }
    } catch (error) { /* never block the normal panel */
      await logError(env, { source: "worker", feature: "worker", stage: "request", error: error?.name });
    }
    return base.fetch(request, env, ctx);
  },
  scheduled: async (controller, env, ctx) => {
    try {
      return await base.scheduled(controller, env, ctx);
    } finally {
      const failed = (stage) => (error) => logError(env, { source: "worker", feature: "cron", stage, error: error?.name, detail: error?.message });
      const guard = runD1Guard(env).catch(failed("d1_guard"));
      if (ctx && typeof ctx.waitUntil === "function") ctx.waitUntil(guard); else await guard;
      const questions = expirePendingQuestions(env).catch(failed("questions"));
      if (ctx && typeof ctx.waitUntil === "function") ctx.waitUntil(questions); else await questions;
      const stuckSending = settleStuckSending(env).catch(failed("stuck_sending"));
      if (ctx && typeof ctx.waitUntil === "function") ctx.waitUntil(stuckSending); else await stuckSending;
      const tgJobs = settleTgJobs(env).catch(failed("tg_jobs"));
      if (ctx && typeof ctx.waitUntil === "function") ctx.waitUntil(tgJobs); else await tgJobs;
      const toolsTest = settleToolsTest(env).catch(failed("tools_test"));
      if (ctx && typeof ctx.waitUntil === "function") ctx.waitUntil(toolsTest); else await toolsTest;
      const cleanup = runDlLinkCleanupDispatch(env).catch(failed("link_cleanup"));
      if (ctx && typeof ctx.waitUntil === "function") ctx.waitUntil(cleanup); else await cleanup;
      const caches = cleanupCaches(env).catch(failed("caches"));
      if (ctx && typeof ctx.waitUntil === "function") ctx.waitUntil(caches); else await caches;
    }
  },
};
