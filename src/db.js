/**
 * src/db.js - Mental Models V3.3 $0-Hardened D1 Layer
 * Key Scaling Architecture:
 *  - Stores each sport's live daily slate as 1 JSON row (`SLATE_<SPORT>` in `kv_state`) instead of
 *    deleting/inserting hundreds of indexed rows every 5 minutes (~95% reduction in D1 daily writes!).
 *  - Maintains permanent relational tables strictly for `public_record`, `training_games`, and `model_generations`.
 *  - Runs one-time `V3_3_0_FRESH_START` reset to wipe old pre-v3.3 settled & pending picks cleanly to 0-0.
 */

import { LOCK_POLICIES, evaluateSignalLock, runUniversalLockEngine } from "./lockEngine.js";
import { DEFAULT_THETA, effectiveCost, isPreGame, r4 } from "./math.js";
import { SPORT_REGISTRY } from "./models/registry.js";

export const DEFAULT_NBA_WEIGHTS = {
  w_net_rating: 0.72,
  w_home_court: 2.20,
  w_recent_form: 0.30,
  w_rest_fatigue: 1.40,
  w_injury_shock: 1.00,
  w_total_pace: 1.00,
  sigma_margin: 12.2,
  sigma_total: 14.8
};

let _schemaReady = false;

export async function ensureSchema(db) {
  if (_schemaReady) return;
  await db.batch([
    db.prepare(`CREATE TABLE IF NOT EXISTS kv_state (
      key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at INTEGER NOT NULL
    )`),
    db.prepare(`CREATE TABLE IF NOT EXISTS public_record (
      rec_key TEXT PRIMARY KEY, date_iso TEXT NOT NULL, sport TEXT NOT NULL,
      market_cat TEXT NOT NULL, market_type TEXT NOT NULL, espn_id TEXT DEFAULT '',
      pm_slug TEXT DEFAULT '', matchup TEXT NOT NULL, pick_label TEXT NOT NULL,
      player_name TEXT DEFAULT '', stat_type TEXT DEFAULT '', side TEXT DEFAULT '',
      line_val REAL, tier_at_lock TEXT NOT NULL, signal_category TEXT DEFAULT 'FAVORITE_EDGE',
      model_prob REAL NOT NULL, entry_ask REAL NOT NULL, close_ask REAL,
      net_edge_at_lock REAL NOT NULL, features_json TEXT DEFAULT '{}',
      generation_num INTEGER NOT NULL DEFAULT 1, result TEXT NOT NULL DEFAULT 'Pending',
      final_score TEXT DEFAULT '', start_ms INTEGER NOT NULL DEFAULT 0,
      locked_at INTEGER NOT NULL, graded_at INTEGER, lock_reason TEXT DEFAULT ''
    )`),
    db.prepare("CREATE INDEX IF NOT EXISTS idx_record_status ON public_record(result, date_iso)"),
    db.prepare("CREATE INDEX IF NOT EXISTS idx_record_sport ON public_record(sport, result)"),
    db.prepare(`CREATE TABLE IF NOT EXISTS training_games (
      train_key TEXT PRIMARY KEY, date_iso TEXT NOT NULL, sport TEXT NOT NULL,
      espn_id TEXT DEFAULT '', matchup TEXT NOT NULL, home_team TEXT NOT NULL, away_team TEXT NOT NULL,
      raw_home_prob REAL NOT NULL, cal_home_prob REAL NOT NULL, proj_home_margin REAL NOT NULL,
      pm_home_close REAL, features_json TEXT NOT NULL DEFAULT '{}',
      home_won INTEGER, actual_home_margin INTEGER,
      start_ms INTEGER NOT NULL DEFAULT 0, updated_at INTEGER NOT NULL, graded_at INTEGER
    )`),
    db.prepare("CREATE INDEX IF NOT EXISTS idx_train_sport_graded ON training_games(sport, graded_at)"),
    db.prepare(`CREATE TABLE IF NOT EXISTS model_generations (
      sport TEXT NOT NULL DEFAULT 'NBA', gen_num INTEGER NOT NULL,
      created_at INTEGER NOT NULL, settled_n INTEGER NOT NULL DEFAULT 0,
      model_brier REAL, poly_brier REAL, avg_clv REAL,
      weights_json TEXT NOT NULL, deltas_json TEXT NOT NULL DEFAULT '[]',
      summary TEXT NOT NULL DEFAULT '',
      PRIMARY KEY (sport, gen_num)
    )`)
  ]);

  // Safe column additions for existing D1 tables
  for (const colDef of [
    "lock_reason TEXT DEFAULT ''",
    "player_name TEXT DEFAULT ''",
    "stat_type TEXT DEFAULT ''",
    "side TEXT DEFAULT ''",
    "signal_category TEXT DEFAULT 'FAVORITE_EDGE'"
  ]) {
    try { await db.prepare(`ALTER TABLE public_record ADD COLUMN ${colDef}`).run(); } catch {}
  }

  // One-time V3.3.0 Fresh Start Reset (Option A):
  // Clears all pre-v3.3 settled + pending picks back to 0-0, removes legacy heavy tables,
  // and resets Gen 1 baseline priors cleanly.
  const resetDone = await db.prepare("SELECT value FROM kv_state WHERE key = 'V3_3_0_FRESH_START'").first();
  if (!resetDone) {
    // Drop legacy high-write daily tables if they existed from v3.0-v3.2
    for (const oldTbl of ["matchups", "signals", "shocks"]) {
      try { await db.prepare(`DROP TABLE IF EXISTS ${oldTbl}`).run(); } catch {}
    }
    await db.batch([
      db.prepare("DELETE FROM public_record"),
      db.prepare("DELETE FROM training_games"),
      db.prepare("DELETE FROM model_generations"),
      db.prepare("DELETE FROM kv_state WHERE key IN ('LAST_SCAN_META', 'SIGNAL_WATCH', 'SLATE_NBA', 'D1_QUOTA_DAY')"),
      db.prepare("INSERT OR REPLACE INTO kv_state (key, value, updated_at) VALUES ('V3_3_0_FRESH_START', 'true', ?)")
        .bind(Date.now())
    ]);
  }

  const g1 = await db.prepare("SELECT gen_num FROM model_generations WHERE sport = 'NBA' AND gen_num = 1").first();
  if (!g1) {
    await db.prepare(
      `INSERT OR IGNORE INTO model_generations
       (sport, gen_num, created_at, settled_n, model_brier, poly_brier, avg_clv, weights_json, deltas_json, summary)
       VALUES ('NBA', 1, ?, 0, NULL, NULL, NULL, ?, '[]', ?)`
    ).bind(
      Date.now(),
      JSON.stringify(DEFAULT_NBA_WEIGHTS),
      "V3.3 Fresh Start · Gen 1 calibrated priors active. Unbiased full-slate Ridge retraining runs every 15 settled NBA games."
    ).run();
  }
  _schemaReady = true;
}

export async function kvGetJson(db, key, fallback = null) {
  const row = await db.prepare("SELECT value FROM kv_state WHERE key = ?").bind(key).first();
  if (!row) return fallback;
  try { return JSON.parse(row.value); } catch { return fallback; }
}

export async function kvSetJson(db, key, val) {
  await db.prepare(
    "INSERT INTO kv_state (key, value, updated_at) VALUES (?, ?, ?) " +
    "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at"
  ).bind(key, JSON.stringify(val), Date.now()).run();
}

export async function trackDailyQuota(db, dateIso, { writesAdded = 0, subrequestsUsed = 0, durationMs = 0 }) {
  const cur = await kvGetJson(db, "D1_QUOTA_DAY", { dateIso, scans: 0, estWrites: 0, lastSubreqs: 0, lastDurationMs: 0 });
  const sameDay = cur && cur.dateIso === dateIso;
  const next = {
    dateIso,
    scans: (sameDay ? Number(cur.scans || 0) : 0) + 1,
    estWrites: (sameDay ? Number(cur.estWrites || 0) : 0) + Number(writesAdded || 0) + 1,
    lastSubreqs: Number(subrequestsUsed || 0),
    lastDurationMs: Number(durationMs || 0),
    updatedAt: Date.now()
  };
  await kvSetJson(db, "D1_QUOTA_DAY", next);
  return next;
}

export async function getActiveGeneration(db, sport = "NBA") {
  const row = await db.prepare(
    "SELECT * FROM model_generations WHERE sport = ? ORDER BY gen_num DESC LIMIT 1"
  ).bind(sport).first();
  if (!row) {
    return { genNum: 1, weights: { ...DEFAULT_NBA_WEIGHTS }, settledN: 0, summary: "Baseline Gen 1" };
  }
  let weights = { ...DEFAULT_NBA_WEIGHTS };
  try { weights = { ...DEFAULT_NBA_WEIGHTS, ...JSON.parse(row.weights_json) }; } catch {}
  return {
    genNum: Number(row.gen_num || 1),
    weights,
    settledN: Number(row.settled_n || 0),
    modelBrier: row.model_brier,
    polyBrier: row.poly_brier,
    summary: row.summary || ""
  };
}

/**
 * Zero-Waste Slate Persistence:
 * Writes the ENTIRE sport's daily matchups, signals, and shocks in 1 SINGLE D1 row write!
 * Also upserts pre-tip games into `training_games` for unbiased full-slate learning.
 */
export async function saveSportSlateSnapshot(db, sport, dateIso, { matchups, signals, shocks, trainingGames, scanMeta }) {
  const now = Date.now();
  const snapshot = { sport, dateIso, updatedAtMs: now, matchups, signals, shocks };
  const stmts = [
    db.prepare(
      "INSERT INTO kv_state (key, value, updated_at) VALUES (?, ?, ?) " +
      "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at"
    ).bind(`SLATE_${sport}`, JSON.stringify(snapshot), now),
    db.prepare(
      "INSERT INTO kv_state (key, value, updated_at) VALUES ('LAST_SCAN_META', ?, ?) " +
      "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at"
    ).bind(JSON.stringify({ ...scanMeta, updatedAtMs: now }), now)
  ];

  // Upsert every pre-tip game into unbiased full-slate training_games ledger (keeps closing PM price fresh)
  for (const tg of (trainingGames || [])) {
    stmts.push(db.prepare(
      `INSERT INTO training_games (
        train_key, date_iso, sport, espn_id, matchup, home_team, away_team,
        raw_home_prob, cal_home_prob, proj_home_margin, pm_home_close,
        features_json, start_ms, updated_at
      ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
      ON CONFLICT(train_key) DO UPDATE SET
        raw_home_prob = excluded.raw_home_prob,
        cal_home_prob = excluded.cal_home_prob,
        proj_home_margin = excluded.proj_home_margin,
        pm_home_close = COALESCE(excluded.pm_home_close, training_games.pm_home_close),
        features_json = excluded.features_json,
        updated_at = excluded.updated_at
      WHERE training_games.graded_at IS NULL`
    ).bind(
      tg.trainKey, dateIso, tg.sport, tg.espnId || "", tg.matchup, tg.homeTeam, tg.awayTeam,
      Number(tg.rawHomeProb), Number(tg.calHomeProb), Number(tg.projHomeMargin),
      tg.pmHomeClose != null && isFinite(Number(tg.pmHomeClose)) ? Number(tg.pmHomeClose) : null,
      JSON.stringify(tg.features || {}), Number(tg.startMs || 0), now
    ));
  }

  for (let i = 0; i < stmts.length; i += 40) {
    await db.batch(stmts.slice(i, i + 40));
  }
  return { writesUsed: stmts.length };
}

export async function lockSignalsAndTrackClose(db, dateIso, signals, shocks, genNum, nowMs) {
  return runUniversalLockEngine(db, {
    dateIso, signals, shocks, genNum, nowMs, kvGetJson, kvSetJson
  });
}

export async function getTodayScheduleForCadence(db, dateIso) {
  const activeSports = SPORT_REGISTRY.filter((s) => s.active).map((s) => s.id);
  const matchups = [];
  const shocks = [];
  for (const sp of activeSports) {
    const snap = await kvGetJson(db, `SLATE_${sp}`, null);
    if (snap && snap.dateIso === dateIso) {
      matchups.push(...(snap.matchups || []));
      shocks.push(...(snap.shocks || []));
    }
  }
  return { matchups, shocks };
}

export async function getBoardPayload(db, dateIso) {
  const activeSports = SPORT_REGISTRY.filter((s) => s.active).map((s) => s.id);
  const [lockedRes, watchRaw, meta, gen, quota, ...snaps] = await Promise.all([
    db.prepare("SELECT rec_key, lock_reason FROM public_record WHERE date_iso = ?").bind(dateIso).all(),
    kvGetJson(db, "SIGNAL_WATCH", null),
    kvGetJson(db, "LAST_SCAN_META", null),
    getActiveGeneration(db, "NBA"),
    kvGetJson(db, "D1_QUOTA_DAY", null),
    ...activeSports.map((sp) => kvGetJson(db, `SLATE_${sp}`, null))
  ]);

  const nowMs = Date.now();
  const matchups = [];
  const rawSignals = [];
  const rawShocks = [];
  let hasTodaySnap = false;

  for (const snap of snaps) {
    if (snap && snap.dateIso === dateIso) {
      hasTodaySnap = true;
      for (const m of (snap.matchups || [])) {
        // STRICT PRE-GAME ONLY: drop any game the instant tip-off arrives (even between cron scans!)
        if (isPreGame(m.startMs, m.status, nowMs)) matchups.push(m);
      }
      rawSignals.push(...(snap.signals || []));
      rawShocks.push(...(snap.shocks || []));
    }
  }

  const preGameKeys = new Set(matchups.map((m) => m.gameKey));
  const signals = rawSignals.filter((s) => !s.isStarted && isPreGame(s.startMs, "pre", nowMs) && preGameKeys.has(s.gameKey));
  const shocks = rawShocks.filter((sh) => preGameKeys.has(sh.gameKey));

  const lockedMap = new Map((lockedRes.results || []).map((r) => [r.rec_key, r.lock_reason || "LINEUP_WINDOW"]));
  const watchItems = (watchRaw && watchRaw.dateIso === dateIso && watchRaw.items) ? watchRaw.items : {};

  const shocksByGame = new Map();
  for (const sh of shocks) {
    if (!shocksByGame.has(sh.gameKey)) shocksByGame.set(sh.gameKey, []);
    shocksByGame.get(sh.gameKey).push({ status: sh.status, severity: sh.severity });
  }

  for (const s of signals) {
    const recKey = `${dateIso}|${s.sigKey}`;
    const hasOutShock = (shocksByGame.get(s.gameKey) || []).some((x) => String(x.status || "").toUpperCase() === "OUT");
    const lInfo = evaluateSignalLock(s, {
      nowMs,
      watchEntry: watchItems[s.sigKey] || null,
      alreadyLockedReason: lockedMap.get(recKey) || "",
      hasOutShock,
      theta: DEFAULT_THETA
    });
    s.lockState = lInfo.state;
    s.lockLabel = lInfo.label;
    s.lockDetail = lInfo.detail;
    s.lockReason = lInfo.lockReason;
  }

  matchups.sort((a, b) => (a.startMs || 0) - (b.startMs || 0));

  return {
    ready: Boolean(meta && hasTodaySnap),
    dateIso,
    updatedAtMs: meta ? meta.updatedAtMs : null,
    pTime: meta ? meta.pTime : null,
    maintenance: meta ? Boolean(meta.maintenance) : false,
    pmSummary: meta ? (meta.pmSummary || "") : "",
    subrequests: meta ? (meta.subrequests || "") : "",
    activeGeneration: gen.genNum,
    quota,
    sports: SPORT_REGISTRY,
    lockPolicies: LOCK_POLICIES,
    matchups,
    signals,
    shocks
  };
}

export async function getRecordAndLabPayload(db, theta = DEFAULT_THETA) {
  const [recRes, gensRes, trainStatsRes, quota] = await Promise.all([
    db.prepare("SELECT * FROM public_record ORDER BY locked_at DESC LIMIT 400").all(),
    db.prepare("SELECT * FROM model_generations ORDER BY sport ASC, gen_num ASC LIMIT 60").all(),
    db.prepare(
      `SELECT COUNT(*) AS total,
              SUM(CASE WHEN graded_at IS NOT NULL THEN 1 ELSE 0 END) AS graded,
              AVG(CASE WHEN graded_at IS NOT NULL THEN (cal_home_prob - home_won)*(cal_home_prob - home_won) END) AS m_brier,
              AVG(CASE WHEN graded_at IS NOT NULL AND pm_home_close IS NOT NULL THEN (pm_home_close - home_won)*(pm_home_close - home_won) END) AS p_brier
       FROM training_games WHERE sport = 'NBA'`
    ).first(),
    kvGetJson(db, "D1_QUOTA_DAY", null)
  ]);

  const rows = recRes.results || [];
  let wins = 0, losses = 0, voids = 0, pending = 0;
  let flatRoiSum = 0, modelBrierSum = 0, polyBrierSum = 0, clvSum = 0, clvCnt = 0;
  const bySport = {}, byTier = {};
  const bySplit = {
    FAVORITES: { label: "Favorites (≥ 50%)", wins: 0, losses: 0, roiSum: 0 },
    UNDERDOGS: { label: "Underdog Value (< 50%)", wins: 0, losses: 0, roiSum: 0 },
    GAME_LINE: { label: "Game Lines (ML / Spread / Total)", wins: 0, losses: 0, roiSum: 0 },
    PROP:      { label: "Player Props", wins: 0, losses: 0, roiSum: 0 }
  };

  const tierOrder = ["ABSOLUTELY MENTAL", "MENTAL", "REASONABLE EDGE", "SMALL EDGE"];
  for (const t of tierOrder) byTier[t] = { wins: 0, losses: 0, roiSum: 0 };
  for (const sp of SPORT_REGISTRY) bySport[sp.id] = { wins: 0, losses: 0, pending: 0, roiSum: 0, clvSum: 0, clvCnt: 0, active: sp.active };

  for (const r of rows) {
    const sp = bySport[r.sport] || (bySport[r.sport] = { wins: 0, losses: 0, pending: 0, roiSum: 0, clvSum: 0, clvCnt: 0, active: true });
    if (r.result === "Pending") { pending++; sp.pending++; continue; }
    if (r.result === "Void") { voids++; continue; }
    if (r.result !== "Win" && r.result !== "Loss") continue;

    const isWin = r.result === "Win";
    const y = isWin ? 1 : 0;
    if (isWin) { wins++; sp.wins++; } else { losses++; sp.losses++; }

    const p = Number(r.model_prob || 0.5);
    const ask = Number(r.entry_ask || 0.5);
    const effC = effectiveCost(ask, theta);
    const playRoi = isWin ? (effC > 0 ? (1 / effC) - 1 : 0) : -1;
    flatRoiSum += playRoi;
    sp.roiSum += playRoi;

    modelBrierSum += Math.pow(p - y, 2);
    polyBrierSum += Math.pow(ask - y, 2);

    if (r.close_ask != null && isFinite(Number(r.close_ask))) {
      const clv = Number(r.close_ask) - ask;
      clvSum += clv; clvCnt++;
      sp.clvSum += clv; sp.clvCnt++;
    }

    const tr = byTier[r.tier_at_lock];
    if (tr) { if (isWin) tr.wins++; else tr.losses++; tr.roiSum += playRoi; }

    const favBucket = p >= 0.50 ? bySplit.FAVORITES : bySplit.UNDERDOGS;
    if (isWin) favBucket.wins++; else favBucket.losses++;
    favBucket.roiSum += playRoi;

    const catBucket = r.market_cat === "PROP" ? bySplit.PROP : bySplit.GAME_LINE;
    if (isWin) catBucket.wins++; else catBucket.losses++;
    catBucket.roiSum += playRoi;
  }

  const settled = wins + losses;
  const sportSummary = Object.entries(bySport).map(([id, d]) => {
    const n = d.wins + d.losses;
    return {
      sport: id, active: d.active, wins: d.wins, losses: d.losses, pending: d.pending,
      winPct: n ? r4(d.wins / n) : null, flatRoi: n ? r4(d.roiSum / n) : null,
      avgClv: d.clvCnt ? r4(d.clvSum / d.clvCnt) : null
    };
  });

  const tierSummary = tierOrder.map((t) => {
    const d = byTier[t];
    const n = d.wins + d.losses;
    return { tier: t, wins: d.wins, losses: d.losses, winPct: n ? r4(d.wins / n) : null, flatRoi: n ? r4(d.roiSum / n) : null };
  });

  const splitSummary = Object.entries(bySplit).map(([key, d]) => {
    const n = d.wins + d.losses;
    return { key, label: d.label, wins: d.wins, losses: d.losses, winPct: n ? r4(d.wins / n) : null, flatRoi: n ? r4(d.roiSum / n) : null };
  });

  const safeJson = (s, fb) => { try { return JSON.parse(s); } catch { return fb; } };
  const generations = (gensRes.results || []).map((g) => ({
    genNum: Number(g.gen_num), sport: g.sport, createdAt: Number(g.created_at),
    settledN: Number(g.settled_n || 0),
    modelBrier: g.model_brier != null ? Number(g.model_brier) : null,
    polyBrier: g.poly_brier != null ? Number(g.poly_brier) : null,
    avgClv: g.avg_clv != null ? Number(g.avg_clv) : null,
    weights: safeJson(g.weights_json, DEFAULT_NBA_WEIGHTS),
    deltas: safeJson(g.deltas_json, []),
    summary: g.summary || ""
  }));

  const recentPicks = rows.slice(0, 80).map((r) => ({
    recKey: r.rec_key, date: r.date_iso, sport: r.sport,
    marketCat: r.market_cat, marketType: r.market_type,
    matchup: r.matchup, pickLabel: r.pick_label,
    tier: r.tier_at_lock, signalCategory: r.signal_category || "FAVORITE_EDGE",
    modelProb: Number(r.model_prob), entryAsk: Number(r.entry_ask),
    closeAsk: r.close_ask != null ? Number(r.close_ask) : null,
    clv: r.close_ask != null ? r4(Number(r.close_ask) - Number(r.entry_ask)) : null,
    netEdge: Number(r.net_edge_at_lock),
    generation: Number(r.generation_num || 1),
    lockReason: r.lock_reason || "LINEUP_WINDOW",
    result: r.result, finalScore: r.final_score || ""
  }));

  const fullSlateTraining = {
    totalTracked: Number(trainStatsRes?.total || 0),
    gradedGames: Number(trainStatsRes?.graded || 0),
    modelBrier: trainStatsRes?.m_brier != null ? r4(Number(trainStatsRes.m_brier)) : null,
    polyBrier: trainStatsRes?.p_brier != null ? r4(Number(trainStatsRes.p_brier)) : null
  };

  return {
    wins, losses, voids, pending, settled,
    winPct: settled ? r4(wins / settled) : null,
    flatRoi: settled ? r4(flatRoiSum / settled) : null,
    avgClv: clvCnt ? r4(clvSum / clvCnt) : null,
    modelBrier: settled ? r4(modelBrierSum / settled) : null,
    polyBrier: settled ? r4(polyBrierSum / settled) : null,
    sportSummary, tierSummary, splitSummary, fullSlateTraining, quota,
    generations, recentPicks
  };
}
