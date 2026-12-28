/**
 * src/index.js - Mental Models V3 Cloudflare Worker (Zero-API + Self-Learning)
 */

import {
  ensureSchema, getActiveGeneration, getBoardPayload, getRecordAndLabPayload,
  getTodayScheduleForCadence, kvGetJson, lockSignalsAndTrackClose, saveTodaySlate
} from "./db.js";
import { runGradingAndLearning } from "./grading.js";
import { isHotWindowActive } from "./lockEngine.js";
import { DEFAULT_THETA, SubrequestBudget, getCstParts, prevYmd } from "./math.js";
import { runNbaModel } from "./models/nba.js";
import { SPORT_REGISTRY } from "./models/registry.js";

const VERSION = "3.1.0";

function jsonResp(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store"
    }
  });
}

async function runSlateScan(db) {
  await ensureSchema(db);
  const cst = getCstParts();
  const prev = prevYmd(cst.ymd);
  const budget = new SubrequestBudget(42);
  const gen = await getActiveGeneration(db, "NBA");

  const nbaRes = await runNbaModel(cst.dateIso, cst.ymd, prev, gen.weights, budget);

  await saveTodaySlate(db, cst.dateIso, {
    matchups: nbaRes.matchups,
    signals: nbaRes.signals,
    shocks: nbaRes.shocks,
    scanMeta: {
      dateIso: cst.dateIso,
      pTime: cst.timeStr,
      maintenance: nbaRes.maintenance,
      pmSummary: nbaRes.pmSummary,
      subrequests: budget.summary(),
      matchupCount: nbaRes.matchups.length,
      signalCount: nbaRes.signals.length,
      shockCount: nbaRes.shocks.length
    }
  });

  const lockStats = await lockSignalsAndTrackClose(db, cst.dateIso, nbaRes.signals, nbaRes.shocks, gen.genNum, Date.now());

  return {
    ok: true,
    version: VERSION,
    dateIso: cst.dateIso,
    pTime: cst.timeStr,
    matchups: nbaRes.matchups.length,
    signals: nbaRes.signals.length,
    shocks: nbaRes.shocks.length,
    pmSummary: nbaRes.pmSummary,
    lockStats,
    subrequests: budget.summary()
  };
}

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    const path = url.pathname;

    if (path.startsWith("/api/")) {
      try {
        await ensureSchema(env.DB);
        const cst = getCstParts();

        if (path === "/api/board" && request.method === "GET") {
          let payload = await getBoardPayload(env.DB, cst.dateIso);
          if (!payload.ready) {
            await runSlateScan(env.DB);
            payload = await getBoardPayload(env.DB, cst.dateIso);
          }
          return jsonResp(payload);
        }

        if (path === "/api/record" && request.method === "GET") {
          const thetaParam = Number(url.searchParams.get("theta"));
          const theta = (isFinite(thetaParam) && thetaParam >= 0 && thetaParam <= 0.25) ? thetaParam : DEFAULT_THETA;
          const payload = await getRecordAndLabPayload(env.DB, theta);
          return jsonResp(payload);
        }

        if (path === "/api/refresh" && request.method === "POST") {
          const scan = await runSlateScan(env.DB);
          const grade = await runGradingAndLearning(env.DB, cst.ymd);
          return jsonResp({ ok: true, scan, grade });
        }

        if (path === "/api/health" && request.method === "GET") {
          const meta = await kvGetJson(env.DB, "LAST_SCAN_META", null);
          const gen = await getActiveGeneration(env.DB, "NBA");
          return jsonResp({
            ok: true,
            version: VERSION,
            cstDate: cst.dateIso,
            cstTime: cst.timeStr,
            activeGeneration: gen.genNum,
            activeSports: SPORT_REGISTRY.filter((s) => s.active).map((s) => s.id),
            lastScan: meta
          });
        }

        return jsonResp({ error: "Not found" }, 404);
      } catch (err) {
        return jsonResp({ error: String(err?.message || err) }, 500);
      }
    }

    if (env.ASSETS) {
      return env.ASSETS.fetch(request);
    }
    return new Response("Mental Models V3 Worker Online", { status: 200 });
  },

  async scheduled(event, env, ctx) {
    ctx.waitUntil((async () => {
      await ensureSchema(env.DB);
      const cst = getCstParts();
      if (event.cron === "10 * * * *") {
        await runGradingAndLearning(env.DB, cst.ymd);
        return;
      }

      // Adaptive Cron Cadence:
      // - 5-minute precision whenever any game is inside its pre-tip lineup/lock hot window
      // - 15-minute idle cadence (:00, :15, :30, :45) when all games are hours away
      const sched = await getTodayScheduleForCadence(env.DB, cst.dateIso);
      const hot = isHotWindowActive(sched.matchups, sched.shocks, Date.now());
      const isQuarterHour = (cst.min % 15) === 0;
      const noGamesCachedYet = sched.matchups.length === 0;

      if (hot || isQuarterHour || noGamesCachedYet) {
        await runSlateScan(env.DB);
      }
    })());
  }
};
