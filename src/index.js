/**
 * src/index.js - Mental Models V3.6 Multi-Sport $0-Hardened Cloudflare Worker
 * Round-Robin Sport Scheduler:
 *  - Scans 1 active sport per 5-minute cron tick (prioritizing whichever sport is inside its pre-tip lock window),
 *    guaranteeing every invocation stays well inside Cloudflare Free's 50-subrequest & 10ms CPU limits!
 */

import {
  ensureSchema, getActiveGeneration, getBoardPayload, getCategoryCalibrationMap,
  getRecordAndLabPayload, getTodayScheduleForCadence, kvGetJson, kvSetJson,
  lockSignalsAndTrackClose, saveSportSlateSnapshot, trackDailyQuota
} from "./db.js";
import { runGradingAndLearning } from "./grading.js";
import { isHotWindowActive } from "./lockEngine.js";
import { DEFAULT_THETA, SubrequestBudget, getCstParts, prevYmd } from "./math.js";
import { runMcbbModel } from "./models/mcbb.js";
import { runNbaModel } from "./models/nba.js";
import { runNhlModel } from "./models/nhl.js";
import { runCfbModel } from "./models/cfb.js";
import { runNflModel } from "./models/nfl.js";
import { runTennisModel } from "./models/tennis.js";
import { SPORT_REGISTRY } from "./models/registry.js";

const VERSION = "4.8.0";
const ACTIVE_SPORTS = SPORT_REGISTRY.filter((s) => s.active).map((s) => s.id);

function jsonResp(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" }
  });
}

async function loadBundledBrain(env, filename) {
  if (!env || !env.ASSETS) return null;
  try {
    const resp = await env.ASSETS.fetch(new Request(`https://assets.local/data/${filename}`));
    if (!resp.ok) return null;
    const j = await resp.json();
    return (j && typeof j === "object") ? j : null;
  } catch {
    return null;
  }
}

function summarizeBrain(brain, sport) {
  if (!brain || !brain.gamesAnalyzed) {
    return { sport, active: false, gamesAnalyzed: 0, generatedAt: null, teamCount: 0, playerCount: 0, backtest: null };
  }
  return {
    sport,
    active: true,
    version: brain.version || VERSION,
    generatedAt: brain.generatedAt || null,
    dateIso: brain.dateIso || null,
    gamesAnalyzed: Number(brain.gamesAnalyzed || 0),
    teamCount: Number(brain.teamCount || 0),
    playerCount: Number(brain.playerCount || 0),
    empHca: brain.empHca ?? null,
    backtest: brain.backtest || null
  };
}

async function runSportScan(env, sportId = "NBA") {
  const sp = String(sportId || "NBA").toUpperCase();
  const db = env.DB;
  const t0 = Date.now();
  await ensureSchema(db);
  const cst = getCstParts();
  const prev = prevYmd(cst.ymd);
  const budget = new SubrequestBudget(44);

  const [gen, catCalMap, brainAsset] = await Promise.all([
    getActiveGeneration(db, sp),
    getCategoryCalibrationMap(db, sp),
    loadBundledBrain(env, `${sp.toLowerCase()}_brain.json`)
  ]);

  let res;
  if (sp === "MCBB") {
    res = await runMcbbModel(db, cst.dateIso, cst.ymd, prev, gen.weights, budget, brainAsset, catCalMap);
  } else if (sp === "NHL") {
    res = await runNhlModel(db, cst.dateIso, cst.ymd, prev, gen.weights, budget, brainAsset, catCalMap);
  } else if (sp === "CFB") {
    res = await runCfbModel(db, cst.dateIso, cst.ymd, prev, gen.weights, budget, brainAsset, catCalMap);
  } else if (sp === "NFL") {
    res = await runNflModel(db, cst.dateIso, cst.ymd, prev, gen.weights, budget, brainAsset, catCalMap);
  } else if (sp === "TENNIS") {
    res = await runTennisModel(db, cst.dateIso, cst.ymd, prev, gen.weights, budget, brainAsset, catCalMap);
  } else {
    res = await runNbaModel(db, cst.dateIso, cst.ymd, prev, gen.weights, budget, brainAsset, catCalMap);
  }

  const saveStats = await saveSportSlateSnapshot(db, sp, cst.dateIso, {
    matchups: res.matchups,
    signals: res.signals,
    shocks: res.shocks,
    perfectForm: res.perfectForm || [],
    trainingGames: res.trainingGames,
    scanMeta: {
      sport: sp,
      dateIso: cst.dateIso,
      pTime: cst.timeStr,
      maintenance: res.maintenance,
      pmSummary: res.pmSummary,
      subrequests: budget.summary(),
      matchupCount: res.matchups.length,
      signalCount: res.signals.length,
      shockCount: res.shocks.length
    }
  });

  const lockStats = await lockSignalsAndTrackClose(db, sp, cst.dateIso, res.signals, res.shocks, gen.genNum, Date.now(), env.ALERT_WEBHOOK_URL || "");
  const durationMs = Date.now() - t0;
  const quota = await trackDailyQuota(db, cst.dateIso, {
    writesAdded: (saveStats.writesUsed || 0) + (lockStats.writesUsed || 0),
    subrequestsUsed: budget.used,
    durationMs,
    sport: sp
  });

  return {
    ok: true,
    version: VERSION,
    sport: sp,
    dateIso: cst.dateIso,
    pTime: cst.timeStr,
    matchups: res.matchups.length,
    signals: res.signals.length,
    shocks: res.shocks.length,
    pmSummary: res.pmSummary,
    lockStats,
    quota,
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
          // Populate at most 1 missing sport synchronously per request to stay safely within 50 subrequests
          if (payload.missingSports && payload.missingSports.length > 0) {
            await runSportScan(env, payload.missingSports[0]);
            payload = await getBoardPayload(env.DB, cst.dateIso);
          }
          return jsonResp(payload);
        }

        if (path === "/api/record" && request.method === "GET") {
          const thetaParam = Number(url.searchParams.get("theta"));
          const theta = (isFinite(thetaParam) && thetaParam >= 0 && thetaParam <= 0.25) ? thetaParam : DEFAULT_THETA;
          const [payload, nbaBrain, mcbbBrain, nhlBrain, cfbBrain, nflBrain, tennisBrain] = await Promise.all([
            getRecordAndLabPayload(env.DB, theta),
            loadBundledBrain(env, "nba_brain.json"),
            loadBundledBrain(env, "mcbb_brain.json"),
            loadBundledBrain(env, "nhl_brain.json"),
            loadBundledBrain(env, "cfb_brain.json"),
            loadBundledBrain(env, "nfl_brain.json"),
            loadBundledBrain(env, "tennis_brain.json")
          ]);
          payload.quantBrain = summarizeBrain(nbaBrain, "NBA");
          payload.quantBrains = {
            NBA: summarizeBrain(nbaBrain, "NBA"),
            MCBB: summarizeBrain(mcbbBrain, "MCBB"),
            NHL: summarizeBrain(nhlBrain, "NHL"),
            CFB: summarizeBrain(cfbBrain, "CFB"),
            NFL: summarizeBrain(nflBrain, "NFL"),
            TENNIS: summarizeBrain(tennisBrain, "TENNIS")
          };
          return jsonResp(payload);
        }

        if (path === "/api/refresh" && request.method === "POST") {
          // Optional SYNC_SECRET guard (if configured in Cloudflare Worker secrets)
          if (env.SYNC_SECRET) {
            const provided = request.headers.get("x-sync-secret") || url.searchParams.get("key") || "";
            if (provided !== env.SYNC_SECRET) {
              return jsonResp({ ok: false, error: "Unauthorized refresh request" }, 401);
            }
          }
          const nowMs = Date.now();
          const COOLDOWN_MS = 45000;
          const forceSync = url.searchParams.get("force") === "1";

          if (url.searchParams.get("gradeOnly") === "1") {
            const lastGr = await kvGetJson(env.DB, "LAST_GRADE_TS", 0);
            if (!forceSync && (nowMs - Number(lastGr || 0)) < COOLDOWN_MS) {
              return jsonResp({ ok: true, cached: true, cooldownSec: Math.ceil((COOLDOWN_MS - (nowMs - Number(lastGr))) / 1000) });
            }
            const grade = await runGradingAndLearning(env.DB, cst.ymd);
            await kvSetJson(env.DB, "LAST_GRADE_TS", nowMs);
            return jsonResp({ ok: true, grade });
          }
          const reqSport = String(url.searchParams.get("sport") || "NBA").toUpperCase();
          const sp = ACTIVE_SPORTS.includes(reqSport) ? reqSport : "NBA";
          const metaPrev = await kvGetJson(env.DB, "LAST_SCAN_META", null);
          const lastSpMs = Number(metaPrev?.bySport?.[sp]?.updatedAtMs || 0);
          if (!forceSync && lastSpMs > 0 && (nowMs - lastSpMs) < COOLDOWN_MS) {
            return jsonResp({
              ok: true, cached: true, sport: sp,
              cooldownSec: Math.ceil((COOLDOWN_MS - (nowMs - lastSpMs)) / 1000)
            });
          }
          const scan = await runSportScan(env, sp);
          const runGrade = url.searchParams.get("grade") === "1";
          const grade = runGrade ? await runGradingAndLearning(env.DB, cst.ymd) : null;
          return jsonResp({ ok: true, scan, grade });
        }

        if (path === "/api/health" && request.method === "GET") {
          const [meta, genNba, genMcbb, genNhl, genCfb, genNfl, genTen, quota, nbaBrain, mcbbBrain, nhlBrain, cfbBrain, nflBrain, tennisBrain] = await Promise.all([
            kvGetJson(env.DB, "LAST_SCAN_META", null),
            getActiveGeneration(env.DB, "NBA"),
            getActiveGeneration(env.DB, "MCBB"),
            getActiveGeneration(env.DB, "NHL"),
            getActiveGeneration(env.DB, "CFB"),
            getActiveGeneration(env.DB, "NFL"),
            getActiveGeneration(env.DB, "TENNIS"),
            kvGetJson(env.DB, "D1_QUOTA_DAY", null),
            loadBundledBrain(env, "nba_brain.json"),
            loadBundledBrain(env, "mcbb_brain.json"),
            loadBundledBrain(env, "nhl_brain.json"),
            loadBundledBrain(env, "cfb_brain.json"),
            loadBundledBrain(env, "nfl_brain.json"),
            loadBundledBrain(env, "tennis_brain.json")
          ]);
          return jsonResp({
            ok: true,
            version: VERSION,
            cstDate: cst.dateIso,
            cstTime: cst.timeStr,
            activeGeneration: genNba.genNum,
            generationsBySport: {
              NBA: genNba.genNum, MCBB: genMcbb.genNum, NHL: genNhl.genNum,
              CFB: genCfb.genNum, NFL: genNfl.genNum, TENNIS: genTen.genNum
            },
            activeSports: ACTIVE_SPORTS,
            quantBrains: {
              NBA: summarizeBrain(nbaBrain, "NBA"),
              MCBB: summarizeBrain(mcbbBrain, "MCBB"),
              NHL: summarizeBrain(nhlBrain, "NHL"),
              CFB: summarizeBrain(cfbBrain, "CFB"),
              NFL: summarizeBrain(nflBrain, "NFL"),
              TENNIS: summarizeBrain(tennisBrain, "TENNIS")
            },
            quota,
            lastScan: meta
          });
        }

        return jsonResp({ error: "Not found" }, 404);
      } catch (err) {
        return jsonResp({ error: String(err?.message || err) }, 500);
      }
    }

    if (env.ASSETS) {
      const resp = await env.ASSETS.fetch(request);
      const isHtml = path === "/" || path.endsWith(".html") || (resp.headers.get("content-type") || "").includes("text/html");
      if (isHtml) {
        const headers = new Headers(resp.headers);
        headers.set("Cache-Control", "no-cache, no-store, must-revalidate");
        return new Response(resp.body, { status: resp.status, statusText: resp.statusText, headers });
      }
      return resp;
    }
    return new Response("Mental Models V4.8.0 6-Sport Worker Online", { status: 200 });
  },

  async scheduled(event, env, ctx) {
    ctx.waitUntil((async () => {
      await ensureSchema(env.DB);
      const cst = getCstParts();
      if (event.cron === "10 * * * *") {
        await runGradingAndLearning(env.DB, cst.ymd);
        return;
      }

      // Multi-Sport $0 Round-Robin Scheduler:
      // Scans 1 sport per 5-minute tick so each Worker run uses <= 35 subrequests and < 5ms CPU.
      const schedBySport = await getTodayScheduleForCadence(env.DB, cst.dateIso);
      const nowMs = Date.now();

      // 1) Any active sport with no snapshot yet today gets scanned immediately
      const uncached = ACTIVE_SPORTS.find((sp) => !schedBySport[sp]?.hasToday);
      if (uncached) {
        await runSportScan(env, uncached);
        return;
      }

      // 2) Hot-window sports (pre-tip lock window active) get top priority, picking stalest hot sport first
      const hotSports = ACTIVE_SPORTS
        .filter((sp) => isHotWindowActive(schedBySport[sp].matchups, schedBySport[sp].shocks, nowMs))
        .sort((a, b) => (schedBySport[a].updatedAtMs || 0) - (schedBySport[b].updatedAtMs || 0));

      if (hotSports.length > 0) {
        await runSportScan(env, hotSports[0]);
        return;
      }

      // 3) Dynamic Round-Robin Idle Cadence: 1 sport per 5-minute slot (scales cleanly to all 6 sports!)
      const cycleSlots = Math.max(3, ACTIVE_SPORTS.length);
      const slotIdx = Math.floor(cst.min / 5) % cycleSlots;
      if (slotIdx < ACTIVE_SPORTS.length) {
        await runSportScan(env, ACTIVE_SPORTS[slotIdx]);
      }
    })());
  }
};
