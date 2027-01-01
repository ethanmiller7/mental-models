/**
 * src/db.js - Mental Models V3.6 Multi-Sport $0-Hardened D1 Layer
 * Upgrades:
 *  - Zero data wipe! Preserves existing NBA public_record & training_games while adding MCBB Gen 1
 *    and `category_calibration` table cleanly.
 *  - Supports per-sport 1-row daily snapshots (`SLATE_NBA`, `SLATE_MCBB`, etc.) for <1% D1 write usage.
 *  - Builds complete per-sport `sportBreakdown` with Game Line subcategories (`ML`, `Spread`, `Total`)
 *    and individual Player Prop subcategories (`PTS`, `REB`, `AST`, `3PM`, `PRA`, `DD`, `TD`, etc.)
 *    paired with live Category Self-Learning status.
 */

import { LOCK_POLICIES, canonicalMarketSlot, evaluateSignalLock, runUniversalLockEngine } from "./lockEngine.js";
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

export const DEFAULT_MCBB_WEIGHTS = {
  w_net_rating: 1.00,
  w_home_court: 3.10,
  w_recent_form: 0.25,
  w_rest_fatigue: 1.25,
  w_injury_shock: 0.00,
  w_total_pace: 1.00,
  sigma_margin: 11.4,
  sigma_total: 14.5
};

export const DEFAULT_NHL_WEIGHTS = {
  w_net_rating: 0.92,
  w_home_court: 0.22,
  w_recent_form: 0.25,
  w_rest_fatigue: 0.14,
  w_injury_shock: 1.00,
  w_total_pace: 1.00,
  sigma_margin: 2.35,
  sigma_total: 2.45
};

export const DEFAULT_CFB_WEIGHTS = {
  w_net_rating: 1.00,
  w_home_court: 2.40,
  w_recent_form: 0.25,
  w_rest_fatigue: 0.00,
  w_injury_shock: 0.00,
  w_total_pace: 1.00,
  sigma_margin: 13.8,
  sigma_total: 14.2
};

export const DEFAULT_NFL_WEIGHTS = {
  w_net_rating: 0.96,
  w_home_court: 1.90,
  w_recent_form: 0.25,
  w_rest_fatigue: 1.00,
  w_injury_shock: 1.00,
  w_total_pace: 1.00,
  sigma_margin: 13.4,
  sigma_total: 13.6
};

export const DEFAULT_TENNIS_WEIGHTS = {
  w_net_rating: 1.00,
  w_home_court: 0.40,
  w_recent_form: 25.0,
  w_rest_fatigue: 0.00,
  w_injury_shock: 0.00,
  w_total_pace: 1.00,
  sigma_margin: 4.0,
  sigma_total: 2.0
};

export function getDefaultWeights(sport = "NBA") {
  const sp = String(sport || "NBA").toUpperCase();
  if (sp === "MCBB") return { ...DEFAULT_MCBB_WEIGHTS };
  if (sp === "NHL") return { ...DEFAULT_NHL_WEIGHTS };
  if (sp === "CFB") return { ...DEFAULT_CFB_WEIGHTS };
  if (sp === "NFL") return { ...DEFAULT_NFL_WEIGHTS };
  if (sp === "TENNIS") return { ...DEFAULT_TENNIS_WEIGHTS };
  return { ...DEFAULT_NBA_WEIGHTS };
}

let _schemaReady = false;
const SCHEMA_VER = "4.9.0";

export async function ensureSchema(db) {
  if (_schemaReady) return;
  try {
    const verRow = await db.prepare("SELECT value FROM kv_state WHERE key = 'SCHEMA_VER'").first();
    if (verRow && String(verRow.value || "").replace(/^"|"$/g, "") === SCHEMA_VER) {
      _schemaReady = true;
      return;
    }
  } catch {}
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
    db.prepare("CREATE INDEX IF NOT EXISTS idx_record_date_sport ON public_record(date_iso, sport)"),
    db.prepare("CREATE INDEX IF NOT EXISTS idx_record_locked_at ON public_record(locked_at DESC)"),
    db.prepare(`CREATE TABLE IF NOT EXISTS training_games (
      train_key TEXT PRIMARY KEY, date_iso TEXT NOT NULL, sport TEXT NOT NULL,
      espn_id TEXT DEFAULT '', matchup TEXT NOT NULL, home_team TEXT NOT NULL, away_team TEXT NOT NULL,
      raw_home_prob REAL NOT NULL, cal_home_prob REAL NOT NULL, proj_home_margin REAL NOT NULL,
      pm_home_close REAL, features_json TEXT NOT NULL DEFAULT '{}',
      home_won INTEGER, actual_home_margin INTEGER,
      proj_away_score REAL, proj_home_score REAL, proj_total REAL,
      actual_away_score INTEGER, actual_home_score INTEGER, actual_total INTEGER,
      start_ms INTEGER NOT NULL DEFAULT 0, updated_at INTEGER NOT NULL, graded_at INTEGER
    )`),
    db.prepare("CREATE INDEX IF NOT EXISTS idx_train_sport_graded ON training_games(sport, graded_at)"),
    db.prepare("CREATE INDEX IF NOT EXISTS idx_train_graded_at ON training_games(graded_at DESC)"),
    db.prepare(`CREATE TABLE IF NOT EXISTS model_generations (
      sport TEXT NOT NULL DEFAULT 'NBA', gen_num INTEGER NOT NULL,
      created_at INTEGER NOT NULL, settled_n INTEGER NOT NULL DEFAULT 0,
      model_brier REAL, poly_brier REAL, avg_clv REAL,
      weights_json TEXT NOT NULL, deltas_json TEXT NOT NULL DEFAULT '[]',
      summary TEXT NOT NULL DEFAULT '',
      PRIMARY KEY (sport, gen_num)
    )`),
    db.prepare(`CREATE TABLE IF NOT EXISTS category_calibration (
      cal_key TEXT PRIMARY KEY, sport TEXT NOT NULL, market_cat TEXT NOT NULL, sub_type TEXT NOT NULL,
      settled_n INTEGER NOT NULL DEFAULT 0, wins INTEGER NOT NULL DEFAULT 0, losses INTEGER NOT NULL DEFAULT 0,
      model_brier REAL, poly_brier REAL, avg_clv REAL,
      mkt_anchor_delta REAL NOT NULL DEFAULT 0, prob_bias REAL NOT NULL DEFAULT 0,
      status TEXT NOT NULL DEFAULT 'LEARNING', updated_at INTEGER NOT NULL
    )`),
    db.prepare("CREATE INDEX IF NOT EXISTS idx_cat_cal_sport ON category_calibration(sport, market_cat)")
  ]);

  for (const colDef of [
    "lock_reason TEXT DEFAULT ''",
    "player_name TEXT DEFAULT ''",
    "stat_type TEXT DEFAULT ''",
    "side TEXT DEFAULT ''",
    "signal_category TEXT DEFAULT 'FAVORITE_EDGE'",
    "proj_mu REAL",
    "proj_score TEXT DEFAULT ''",
    "actual_val REAL"
  ]) {
    try { await db.prepare(`ALTER TABLE public_record ADD COLUMN ${colDef}`).run(); } catch {}
  }
  for (const colDef of [
    "proj_away_score REAL",
    "proj_home_score REAL",
    "proj_total REAL",
    "actual_away_score INTEGER",
    "actual_home_score INTEGER",
    "actual_total INTEGER"
  ]) {
    try { await db.prepare(`ALTER TABLE training_games ADD COLUMN ${colDef}`).run(); } catch {}
  }

  // Seed Gen 1 baselines for every active sport (NBA & MCBB) without touching existing records
  const activeSeeds = [
    ["NBA", DEFAULT_NBA_WEIGHTS, "NBA Gen 1 calibrated priors active. Full-slate Ridge retraining runs every 15 settled games."],
    ["MCBB", DEFAULT_MCBB_WEIGHTS, "MCBB Gen 1 D1 SOS priors active. Full-slate Ridge retraining runs every 25 settled games."],
    ["NHL", DEFAULT_NHL_WEIGHTS, "NHL Gen 1 Poisson SOS & Goalie priors active. Full-slate retraining runs every 15 settled games."],
    ["CFB", DEFAULT_CFB_WEIGHTS, "CFB Gen 1 full-season FBS SOS bowl/CFP priors active. Full-slate retraining runs every 12 settled games."],
    ["NFL", DEFAULT_NFL_WEIGHTS, "NFL Gen 1 SOS Ridge & key-number spread priors active. Full-slate retraining runs every 12 settled games."],
    ["TENNIS", DEFAULT_TENNIS_WEIGHTS, "Tennis Gen 1 ATP/WTA Surface Elo & Bo5 Markov priors active. Full-slate retraining runs every 20 settled matches."]
  ];
  for (const [sp, wObj, msg] of activeSeeds) {
    const exists = await db.prepare("SELECT gen_num FROM model_generations WHERE sport = ? AND gen_num = 1").bind(sp).first();
    if (!exists) {
      await db.prepare(
        `INSERT OR IGNORE INTO model_generations
         (sport, gen_num, created_at, settled_n, model_brier, poly_brier, avg_clv, weights_json, deltas_json, summary)
         VALUES (?, 1, ?, 0, NULL, NULL, NULL, ?, '[]', ?)`
      ).bind(sp, Date.now(), JSON.stringify(wObj), msg).run();
    }
  }
  // Auto-heal Gen 1 weights cleanly when 0 games have settled yet (repairs v3.8.0 CFB seed with zero data wipe!)
  try {
    await db.batch([
      db.prepare("UPDATE model_generations SET weights_json = ? WHERE sport = 'MCBB' AND gen_num = 1 AND settled_n = 0")
        .bind(JSON.stringify(DEFAULT_MCBB_WEIGHTS)),
      db.prepare("UPDATE model_generations SET weights_json = ?, summary = ? WHERE sport = 'CFB' AND gen_num = 1 AND settled_n = 0")
        .bind(JSON.stringify(DEFAULT_CFB_WEIGHTS), "CFB Gen 1 full-season FBS SOS bowl/CFP priors active. Full-slate retraining runs every 12 settled games.")
    ]);
  } catch {}
  try {
    await db.prepare(
      "INSERT INTO kv_state (key, value, updated_at) VALUES ('SCHEMA_VER', ?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at"
    ).bind(JSON.stringify(SCHEMA_VER), Date.now()).run();
  } catch {}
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

export async function kvGetManyJson(db, keys = []) {
  const uniq = Array.from(new Set((keys || []).filter(Boolean)));
  const out = {};
  if (!uniq.length) return out;
  const ph = uniq.map(() => "?").join(",");
  const res = await db.prepare(`SELECT key, value FROM kv_state WHERE key IN (${ph})`).bind(...uniq).all();
  for (const row of (res?.results || [])) {
    try { out[row.key] = JSON.parse(row.value); } catch { out[row.key] = null; }
  }
  return out;
}

export async function getAllActiveGenerations(db) {
  const res = await db.prepare(
    "SELECT sport, MAX(gen_num) AS gen_num FROM model_generations GROUP BY sport"
  ).all();
  const map = { NBA: 1, MCBB: 1, NHL: 1, CFB: 1, NFL: 1, TENNIS: 1 };
  for (const r of (res?.results || [])) {
    if (r && r.sport) map[String(r.sport).toUpperCase()] = Number(r.gen_num || 1);
  }
  return map;
}

export async function trackDailyQuota(db, dateIso, { writesAdded = 0, subrequestsUsed = 0, durationMs = 0, sport = "NBA" }) {
  const cur = await kvGetJson(db, "D1_QUOTA_DAY", { dateIso, scans: 0, estWrites: 0, lastSubreqs: 0, lastDurationMs: 0, lastSport: sport });
  const sameDay = cur && cur.dateIso === dateIso;
  const next = {
    dateIso,
    scans: (sameDay ? Number(cur.scans || 0) : 0) + 1,
    estWrites: (sameDay ? Number(cur.estWrites || 0) : 0) + Number(writesAdded || 0) + 1,
    lastSubreqs: Number(subrequestsUsed || 0),
    lastDurationMs: Number(durationMs || 0),
    lastSport: sport,
    updatedAt: Date.now()
  };
  await kvSetJson(db, "D1_QUOTA_DAY", next);
  return next;
}

export async function getActiveGeneration(db, sport = "NBA") {
  const sp = String(sport || "NBA").toUpperCase();
  const defaults = getDefaultWeights(sp);
  const row = await db.prepare(
    "SELECT * FROM model_generations WHERE sport = ? ORDER BY gen_num DESC LIMIT 1"
  ).bind(sp).first();
  if (!row) {
    return { genNum: 1, sport: sp, weights: defaults, settledN: 0, summary: `${sp} Gen 1` };
  }
  let weights = { ...defaults };
  try { weights = { ...defaults, ...JSON.parse(row.weights_json) }; } catch {}
  return {
    genNum: Number(row.gen_num || 1),
    sport: sp,
    weights,
    settledN: Number(row.settled_n || 0),
    modelBrier: row.model_brier,
    polyBrier: row.poly_brier,
    summary: row.summary || ""
  };
}

export async function getCategoryCalibrationMap(db, sport = null) {
  const q = sport
    ? db.prepare("SELECT * FROM category_calibration WHERE sport = ?").bind(String(sport).toUpperCase())
    : db.prepare("SELECT * FROM category_calibration");
  const rows = (await q.all()).results || [];
  const map = {};
  for (const r of rows) {
    map[r.cal_key] = {
      calKey: r.cal_key,
      sport: r.sport,
      marketCat: r.market_cat,
      subType: r.sub_type,
      settledN: Number(r.settled_n || 0),
      wins: Number(r.wins || 0),
      losses: Number(r.losses || 0),
      modelBrier: r.model_brier != null ? Number(r.model_brier) : null,
      polyBrier: r.poly_brier != null ? Number(r.poly_brier) : null,
      avgClv: r.avg_clv != null ? Number(r.avg_clv) : null,
      mktAnchorDelta: Number(r.mkt_anchor_delta || 0),
      probBias: Number(r.prob_bias || 0),
      status: r.status || "LEARNING",
      updatedAt: Number(r.updated_at || 0)
    };
  }
  return map;
}

/**
 * Zero-Waste 1-Row-Per-Sport Slate Persistence + Unbiased Full-Slate `training_games` Upsert.
 */
export async function saveSportSlateSnapshot(db, sport, dateIso, { matchups, signals, shocks, perfectForm = [], trainingGames, scanMeta }) {
  const sp = String(sport || "NBA").toUpperCase();
  const now = Date.now();
  const snapshot = { sport: sp, dateIso, updatedAtMs: now, matchups, signals, shocks, perfectForm, scanMeta };
  const prevMeta = await kvGetJson(db, "LAST_SCAN_META", {});
  const bySport = { ...(prevMeta?.bySport || {}), [sp]: { ...scanMeta, updatedAtMs: now } };
  const combinedMeta = {
    dateIso,
    pTime: scanMeta.pTime,
    maintenance: Boolean(scanMeta.maintenance),
    lastSport: sp,
    pmSummary: Object.entries(bySport)
      .filter(([, v]) => v && v.dateIso === dateIso)
      .map(([k, v]) => `${k} (${v.matchupCount || 0}g)`)
      .join(" · "),
    subrequests: scanMeta.subrequests,
    bySport,
    updatedAtMs: now
  };

  const stmts = [
    db.prepare(
      "INSERT INTO kv_state (key, value, updated_at) VALUES (?, ?, ?) " +
      "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at"
    ).bind(`SLATE_${sp}`, JSON.stringify(snapshot), now),
    db.prepare(
      "INSERT INTO kv_state (key, value, updated_at) VALUES ('LAST_SCAN_META', ?, ?) " +
      "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at"
    ).bind(JSON.stringify(combinedMeta), now)
  ];

  for (const tg of (trainingGames || [])) {
    const pAway = tg.projAwayScore != null && isFinite(Number(tg.projAwayScore)) ? Number(tg.projAwayScore) : null;
    const pHome = tg.projHomeScore != null && isFinite(Number(tg.projHomeScore)) ? Number(tg.projHomeScore) : null;
    const pTot = tg.projTotal != null && isFinite(Number(tg.projTotal)) ? Number(tg.projTotal) : null;
    stmts.push(db.prepare(
      `INSERT INTO training_games (
        train_key, date_iso, sport, espn_id, matchup, home_team, away_team,
        raw_home_prob, cal_home_prob, proj_home_margin, pm_home_close,
        proj_away_score, proj_home_score, proj_total,
        features_json, start_ms, updated_at
      ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
      ON CONFLICT(train_key) DO UPDATE SET
        raw_home_prob = excluded.raw_home_prob,
        cal_home_prob = excluded.cal_home_prob,
        proj_home_margin = excluded.proj_home_margin,
        pm_home_close = COALESCE(excluded.pm_home_close, training_games.pm_home_close),
        proj_away_score = COALESCE(excluded.proj_away_score, training_games.proj_away_score),
        proj_home_score = COALESCE(excluded.proj_home_score, training_games.proj_home_score),
        proj_total = COALESCE(excluded.proj_total, training_games.proj_total),
        features_json = excluded.features_json,
        updated_at = excluded.updated_at
      WHERE training_games.graded_at IS NULL`
    ).bind(
      tg.trainKey, dateIso, tg.sport, tg.espnId || "", tg.matchup, tg.homeTeam, tg.awayTeam,
      Number(tg.rawHomeProb), Number(tg.calHomeProb), Number(tg.projHomeMargin),
      tg.pmHomeClose != null && isFinite(Number(tg.pmHomeClose)) ? Number(tg.pmHomeClose) : null,
      pAway, pHome, pTot,
      JSON.stringify(tg.features || {}), Number(tg.startMs || 0), now
    ));
  }

  for (let i = 0; i < stmts.length; i += 40) {
    await db.batch(stmts.slice(i, i + 40));
  }
  return { writesUsed: stmts.length };
}

export async function lockSignalsAndTrackClose(db, sport, dateIso, signals, shocks, genNum, nowMs, alertWebhookUrl = "") {
  return runUniversalLockEngine(db, {
    sport, dateIso, signals, shocks, genNum, nowMs, kvGetJson, kvSetJson, alertWebhookUrl
  });
}

export async function getTodayScheduleForCadence(db, dateIso) {
  const activeSports = SPORT_REGISTRY.filter((s) => s.active).map((s) => s.id);
  const bySport = {};
  for (const sp of activeSports) {
    const snap = await kvGetJson(db, `SLATE_${sp}`, null);
    bySport[sp] = (snap && snap.dateIso === dateIso)
      ? { matchups: snap.matchups || [], shocks: snap.shocks || [], updatedAtMs: snap.updatedAtMs || 0, hasToday: true }
      : { matchups: [], shocks: [], updatedAtMs: 0, hasToday: false };
  }
  return bySport;
}

export async function getBoardPayload(db, dateIso) {
  const activeSports = SPORT_REGISTRY.filter((s) => s.active).map((s) => s.id);
  const kvKeys = [
    "LAST_SCAN_META",
    "D1_QUOTA_DAY",
    ...activeSports.map((sp) => `SLATE_${sp}`),
    ...activeSports.map((sp) => `SIGNAL_WATCH_${sp}`)
  ];
  // Strictly <= 3 simultaneous D1 calls (comfortably inside Cloudflare D1's 6-connection cap!)
  const [lockedRes, kvMap, genNba] = await Promise.all([
    db.prepare("SELECT rec_key, lock_reason, sport, espn_id, matchup, market_cat, market_type, player_name, stat_type, side, line_val, pick_label FROM public_record WHERE date_iso = ?").bind(dateIso).all(),
    kvGetManyJson(db, kvKeys),
    getActiveGeneration(db, "NBA")
  ]);
  const meta = kvMap["LAST_SCAN_META"] || null;
  const quota = kvMap["D1_QUOTA_DAY"] || null;
  const snaps = activeSports.map((sp) => kvMap[`SLATE_${sp}`] || null);
  const watchList = activeSports.map((sp) => kvMap[`SIGNAL_WATCH_${sp}`] || null);

  const nowMs = Date.now();
  const matchups = [];
  const rawSignals = [];
  const rawShocks = [];
  const rawPerfectForm = [];
  const missingSports = [];

  for (let i = 0; i < activeSports.length; i++) {
    const sp = activeSports[i];
    const snap = snaps[i];
    if (snap && snap.dateIso === dateIso) {
      for (const m of (snap.matchups || [])) {
        if (isPreGame(m.startMs, m.status, nowMs)) matchups.push(m);
      }
      rawSignals.push(...(snap.signals || []));
      rawShocks.push(...(snap.shocks || []));
      rawPerfectForm.push(...(snap.perfectForm || []));
    } else {
      missingSports.push(sp);
    }
  }

  const preGameKeys = new Set(matchups.map((m) => m.gameKey));
  const signals = rawSignals.filter((s) => !s.isStarted && isPreGame(s.startMs, "pre", nowMs) && preGameKeys.has(s.gameKey));
  const shocks = rawShocks.filter((sh) => preGameKeys.has(sh.gameKey));
  const perfectForm = rawPerfectForm.filter((pf) => !pf.isStarted && isPreGame(pf.startMs, "pre", nowMs) && preGameKeys.has(pf.gameKey));

  const lockedMap = new Map();
  const lockedSlotMap = new Map();
  for (const r of (lockedRes.results || [])) {
    lockedMap.set(r.rec_key, r.lock_reason || "LINEUP_WINDOW");
    const slot = canonicalMarketSlot(r, dateIso);
    if (!lockedSlotMap.has(slot)) {
      lockedSlotMap.set(slot, {
        recKey: r.rec_key,
        lockReason: r.lock_reason || "LINEUP_WINDOW",
        pickLabel: r.pick_label || "",
        side: r.side || "",
        lineVal: r.line_val != null ? Number(r.line_val) : null
      });
    }
  }
  const watchItems = {};
  const openPrices = {};
  for (const w of watchList) {
    if (w && w.dateIso === dateIso) {
      if (w.items) Object.assign(watchItems, w.items);
      if (w.openPrices) Object.assign(openPrices, w.openPrices);
    }
  }

  const shocksByGame = new Map();
  for (const sh of shocks) {
    if (!shocksByGame.has(sh.gameKey)) shocksByGame.set(sh.gameKey, []);
    shocksByGame.get(sh.gameKey).push({ status: sh.status, severity: sh.severity, isFreshShock: sh.isFreshShock });
  }

  const applyLockAndSteam = (item) => {
    const recKey = `${dateIso}|${item.sigKey}`;
    const slot = canonicalMarketSlot(item, dateIso);
    const hasOutShock = (shocksByGame.get(item.gameKey) || []).some((x) => String(x.status || "").toUpperCase() === "OUT" && x.isFreshShock !== false);
    const lInfo = evaluateSignalLock(item, {
      nowMs,
      watchEntry: watchItems[slot] || watchItems[item.sigKey] || null,
      alreadyLockedReason: lockedMap.get(recKey) || "",
      lockedSlotInfo: lockedMap.has(recKey) ? null : (lockedSlotMap.get(slot) || null),
      hasOutShock,
      theta: DEFAULT_THETA
    });
    item.lockState = lInfo.state;
    item.lockLabel = lInfo.label;
    item.lockDetail = lInfo.detail;
    item.lockReason = lInfo.lockReason;
    item.isSlotDuplicate = Boolean(lInfo.isSlotDuplicate);
    item.lockedLineVal = lInfo.lockedLineVal ?? null;
    item.lockSlotSideMismatch = Boolean(lInfo.lockSlotSideMismatch);
    const oKey = item.pmSlug ? `${item.pmSlug}|${item.side || ""}` : item.sigKey;
    const oAsk = openPrices[oKey];
    if (oAsk != null && isFinite(Number(oAsk)) && item.pmAsk != null && isFinite(Number(item.pmAsk))) {
      item.openAsk = Number(oAsk);
      item.steamDelta = r4(Number(item.pmAsk) - Number(oAsk));
    }
  };

  for (const s of signals) applyLockAndSteam(s);
  for (const pf of perfectForm) applyLockAndSteam(pf);

  matchups.sort((a, b) => (a.startMs || 0) - (b.startMs || 0));

  return {
    ready: Boolean(meta && missingSports.length === 0),
    missingSports,
    dateIso,
    updatedAtMs: meta ? meta.updatedAtMs : null,
    pTime: meta ? meta.pTime : null,
    maintenance: meta ? Boolean(meta.maintenance) : false,
    pmSummary: meta ? (meta.pmSummary || "") : "",
    subrequests: meta ? (meta.subrequests || "") : "",
    activeGeneration: genNba.genNum,
    quota,
    sports: SPORT_REGISTRY,
    lockPolicies: LOCK_POLICIES,
    matchups,
    signals,
    shocks,
    perfectForm
  };
}

function emptyBucket(label) {
  return { label, wins: 0, losses: 0, pending: 0, roiSum: 0, clvSum: 0, clvCnt: 0 };
}

function finalizeBucket(b, cal = null) {
  const n = b.wins + b.losses;
  return {
    label: b.label,
    wins: b.wins,
    losses: b.losses,
    pending: b.pending,
    winPct: n ? r4(b.wins / n) : null,
    flatRoi: n ? r4(b.roiSum / n) : null,
    avgClv: b.clvCnt ? r4(b.clvSum / b.clvCnt) : null,
    cal: cal ? {
      status: cal.status,
      settledN: cal.settledN,
      mktAnchorDelta: cal.mktAnchorDelta,
      probBias: cal.probBias,
      modelBrier: cal.modelBrier,
      polyBrier: cal.polyBrier
    } : { status: "LEARNING", settledN: n, mktAnchorDelta: 0, probBias: 0, modelBrier: null, polyBrier: null }
  };
}

export async function getRecordAndLabPayload(db, theta = DEFAULT_THETA) {
  // Split into 2 crisp batches of 4 concurrent D1 queries (strictly <= 4 connections!) + exact lossless all-time ROI in SQL
  const thVal = isFinite(Number(theta)) && Number(theta) >= 0 ? Number(theta) : DEFAULT_THETA;
  const [recRes, allTimeAgg, slateSizesRes, gradedGamesRes] = await Promise.all([
    db.prepare("SELECT * FROM public_record ORDER BY locked_at DESC LIMIT 1500").all(),
    db.prepare(
      `SELECT
         COUNT(*) AS total_rows,
         SUM(CASE WHEN result = 'Win' THEN 1 ELSE 0 END) AS wins,
         SUM(CASE WHEN result = 'Loss' THEN 1 ELSE 0 END) AS losses,
         SUM(CASE WHEN result = 'Void' THEN 1 ELSE 0 END) AS voids,
         SUM(CASE WHEN result = 'Pending' THEN 1 ELSE 0 END) AS pending,
         AVG(CASE WHEN result IN ('Win','Loss') AND close_ask IS NOT NULL THEN (close_ask - entry_ask) END) AS avg_clv,
         AVG(CASE WHEN result IN ('Win','Loss') THEN (model_prob - CASE WHEN result = 'Win' THEN 1.0 ELSE 0.0 END) * (model_prob - CASE WHEN result = 'Win' THEN 1.0 ELSE 0.0 END) END) AS m_brier,
         AVG(CASE WHEN result IN ('Win','Loss') THEN (entry_ask - CASE WHEN result = 'Win' THEN 1.0 ELSE 0.0 END) * (entry_ask - CASE WHEN result = 'Win' THEN 1.0 ELSE 0.0 END) END) AS p_brier,
         AVG(CASE WHEN result = 'Win' AND entry_ask > 0.01 AND entry_ask < 0.99
             THEN (1.0 / (entry_ask + (? * entry_ask * (1.0 - entry_ask)))) - 1.0
             WHEN result = 'Loss' THEN -1.0 END) AS all_roi
       FROM public_record`
    ).bind(thVal).first(),
    db.prepare("SELECT key, LENGTH(value) AS bytes, updated_at FROM kv_state WHERE key LIKE 'SLATE_%'").all(),
    db.prepare("SELECT train_key, date_iso, sport, matchup, home_team, away_team, cal_home_prob, proj_home_margin, proj_away_score, proj_home_score, proj_total, pm_home_close, home_won, actual_home_margin, actual_away_score, actual_home_score, actual_total, graded_at FROM training_games WHERE graded_at IS NOT NULL AND home_won IS NOT NULL ORDER BY graded_at DESC LIMIT 600").all()
  ]);

  const [gensRes, trainBySportRes, catCalMap, quota] = await Promise.all([
    db.prepare("SELECT * FROM model_generations ORDER BY sport ASC, gen_num ASC LIMIT 80").all(),
    db.prepare(
      `SELECT sport,
              COUNT(*) AS total,
              SUM(CASE WHEN graded_at IS NOT NULL THEN 1 ELSE 0 END) AS graded,
              AVG(CASE WHEN graded_at IS NOT NULL THEN (cal_home_prob - home_won)*(cal_home_prob - home_won) END) AS m_brier,
              AVG(CASE WHEN graded_at IS NOT NULL AND pm_home_close IS NOT NULL THEN (pm_home_close - home_won)*(pm_home_close - home_won) END) AS p_brier
       FROM training_games GROUP BY sport`
    ).all(),
    getCategoryCalibrationMap(db),
    kvGetJson(db, "D1_QUOTA_DAY", null)
  ]);

  const rows = recRes.results || [];
  let wins = 0, losses = 0, voids = 0, pending = 0;
  let flatRoiSum = 0, modelBrierSum = 0, polyBrierSum = 0, clvSum = 0, clvCnt = 0;
  const bySport = {}, byTier = {};

  const tierOrder = ["ABSOLUTELY MENTAL", "MENTAL", "REASONABLE EDGE", "SMALL EDGE"];
  for (const t of tierOrder) byTier[t] = { wins: 0, losses: 0, roiSum: 0 };

  // Pre-seed per-sport granular breakdown for ALL 6 sports (strictly separated!)
  const rawBreak = {};
  for (const sp of SPORT_REGISTRY) {
    bySport[sp.id] = { wins: 0, losses: 0, pending: 0, roiSum: 0, clvSum: 0, clvCnt: 0, active: sp.active };
    const lineSubs = {};
    for (const ln of (sp.subcats?.lines || ["ML"])) lineSubs[ln] = emptyBucket(ln);
    const propSubs = {};
    for (const pr of (sp.subcats?.props || [])) propSubs[pr] = emptyBucket(pr);

    rawBreak[sp.id] = {
      sport: sp.id,
      name: sp.name,
      active: sp.active,
      hasProps: (sp.subcats?.props || []).length > 0,
      favorites: emptyBucket("Favorites (≥ 50%)"),
      underdogs: emptyBucket("Underdog Value (< 50%)"),
      gameLines: emptyBucket("Game Lines (All)"),
      lineSubs,
      playerProps: emptyBucket("Player Props (All)"),
      propSubs
    };
  }

  for (const r of rows) {
    const spId = String(r.sport || "NBA").toUpperCase();
    const sp = bySport[spId] || (bySport[spId] = { wins: 0, losses: 0, pending: 0, roiSum: 0, clvSum: 0, clvCnt: 0, active: true });
    const sb = rawBreak[spId];
    const isProp = r.market_cat === "PROP";
    const subKey = isProp ? String(r.stat_type || r.market_type || "Other") : String(r.market_type || "ML");

    if (r.result === "Pending") {
      pending++; sp.pending++;
      if (sb) {
        if (isProp) {
          sb.playerProps.pending++;
          if (!sb.propSubs[subKey]) sb.propSubs[subKey] = emptyBucket(subKey);
          sb.propSubs[subKey].pending++;
        } else {
          sb.gameLines.pending++;
          if (!sb.lineSubs[subKey]) sb.lineSubs[subKey] = emptyBucket(subKey);
          sb.lineSubs[subKey].pending++;
        }
      }
      continue;
    }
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

    let clv = null;
    if (r.close_ask != null && isFinite(Number(r.close_ask))) {
      clv = Number(r.close_ask) - ask;
      clvSum += clv; clvCnt++;
      sp.clvSum += clv; sp.clvCnt++;
    }

    const tr = byTier[r.tier_at_lock];
    if (tr) { if (isWin) tr.wins++; else tr.losses++; tr.roiSum += playRoi; }

    if (sb) {
      const addTo = (b) => {
        if (isWin) b.wins++; else b.losses++;
        b.roiSum += playRoi;
        if (clv != null) { b.clvSum += clv; b.clvCnt++; }
      };
      addTo(p >= 0.50 ? sb.favorites : sb.underdogs);
      if (isProp) {
        addTo(sb.playerProps);
        if (!sb.propSubs[subKey]) sb.propSubs[subKey] = emptyBucket(subKey);
        addTo(sb.propSubs[subKey]);
      } else {
        addTo(sb.gameLines);
        if (!sb.lineSubs[subKey]) sb.lineSubs[subKey] = emptyBucket(subKey);
        addTo(sb.lineSubs[subKey]);
      }
    }
  }

  // Finalize per-sport breakdown attaching live category self-learning calibration to every subcategory
  const sportBreakdown = {};
  for (const [spId, sb] of Object.entries(rawBreak)) {
    sportBreakdown[spId] = {
      sport: sb.sport,
      name: sb.name,
      active: sb.active,
      hasProps: sb.hasProps,
      favorites: finalizeBucket(sb.favorites),
      underdogs: finalizeBucket(sb.underdogs),
      gameLines: finalizeBucket(sb.gameLines),
      lineSubs: Object.entries(sb.lineSubs).map(([k, b]) => ({
        key: k,
        ...finalizeBucket(b, catCalMap[`${spId}|GAME_LINE|${k}`] || null)
      })),
      playerProps: sb.hasProps ? finalizeBucket(sb.playerProps) : null,
      propSubs: sb.hasProps
        ? Object.entries(sb.propSubs).map(([k, b]) => ({
            key: k,
            ...finalizeBucket(b, catCalMap[`${spId}|PROP|${k}`] || null)
          }))
        : []
    };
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

  const safeJson = (s, fb) => { try { return JSON.parse(s); } catch { return fb; } };
  const generations = (gensRes.results || []).map((g) => ({
    genNum: Number(g.gen_num), sport: g.sport, createdAt: Number(g.created_at),
    settledN: Number(g.settled_n || 0),
    modelBrier: g.model_brier != null ? Number(g.model_brier) : null,
    polyBrier: g.poly_brier != null ? Number(g.poly_brier) : null,
    avgClv: g.avg_clv != null ? Number(g.avg_clv) : null,
    weights: safeJson(g.weights_json, getDefaultWeights(g.sport)),
    deltas: safeJson(g.deltas_json, []),
    summary: g.summary || ""
  }));

  const recentPicks = rows.map((r) => ({
    recKey: r.rec_key, date: r.date_iso, sport: String(r.sport || "NBA").toUpperCase(),
    marketCat: r.market_cat, marketType: r.market_type, statType: r.stat_type || "",
    playerName: r.player_name || "", lineVal: r.line_val != null ? Number(r.line_val) : null,
    side: r.side || "", matchup: r.matchup, pickLabel: r.pick_label,
    tier: r.tier_at_lock, signalCategory: r.signal_category || "FAVORITE_EDGE",
    modelProb: Number(r.model_prob), entryAsk: Number(r.entry_ask),
    closeAsk: r.close_ask != null ? Number(r.close_ask) : null,
    clv: r.close_ask != null ? r4(Number(r.close_ask) - Number(r.entry_ask)) : null,
    netEdge: Number(r.net_edge_at_lock),
    generation: Number(r.generation_num || 1),
    lockReason: r.lock_reason || "LINEUP_WINDOW",
    lockedAt: Number(r.locked_at || 0),
    gradedAt: r.graded_at != null ? Number(r.graded_at) : null,
    projMu: r.proj_mu != null && isFinite(Number(r.proj_mu)) ? Number(r.proj_mu) : null,
    projScore: r.proj_score || "",
    actualVal: r.actual_val != null && isFinite(Number(r.actual_val)) ? Number(r.actual_val) : null,
    result: r.result, finalScore: r.final_score || ""
  }));

  const gradedGames = (gradedGamesRes?.results || []).map((g) => ({
    trainKey: g.train_key,
    date: g.date_iso,
    sport: String(g.sport || "NBA").toUpperCase(),
    matchup: g.matchup,
    homeTeam: g.home_team,
    awayTeam: g.away_team,
    calHomeProb: Number(g.cal_home_prob || 0.5),
    projHomeMargin: g.proj_home_margin != null ? Number(g.proj_home_margin) : null,
    projAwayScore: g.proj_away_score != null ? Number(g.proj_away_score) : null,
    projHomeScore: g.proj_home_score != null ? Number(g.proj_home_score) : null,
    projTotal: g.proj_total != null ? Number(g.proj_total) : null,
    pmHomeClose: g.pm_home_close != null ? Number(g.pm_home_close) : null,
    homeWon: g.home_won != null ? Number(g.home_won) : null,
    actualHomeMargin: g.actual_home_margin != null ? Number(g.actual_home_margin) : null,
    actualAwayScore: g.actual_away_score != null ? Number(g.actual_away_score) : null,
    actualHomeScore: g.actual_home_score != null ? Number(g.actual_home_score) : null,
    actualTotal: g.actual_total != null ? Number(g.actual_total) : null,
    gradedAt: g.graded_at != null ? Number(g.graded_at) : null
  }));

  const fullSlateBySport = {};
  let totalTrackedAll = 0, gradedGamesAll = 0;
  for (const row of (trainBySportRes.results || [])) {
    const sp = String(row.sport || "NBA").toUpperCase();
    totalTrackedAll += Number(row.total || 0);
    gradedGamesAll += Number(row.graded || 0);
    fullSlateBySport[sp] = {
      totalTracked: Number(row.total || 0),
      gradedGames: Number(row.graded || 0),
      modelBrier: row.m_brier != null ? r4(Number(row.m_brier)) : null,
      polyBrier: row.p_brier != null ? r4(Number(row.p_brier)) : null
    };
  }

  // Use exact all-time SQL aggregates (never silently truncates past 1,500 rows!)
  const totalRows = Number(allTimeAgg?.total_rows || rows.length);
  const allWins = totalRows > rows.length ? Number(allTimeAgg?.wins || wins) : wins;
  const allLosses = totalRows > rows.length ? Number(allTimeAgg?.losses || losses) : losses;
  const allVoids = totalRows > rows.length ? Number(allTimeAgg?.voids || voids) : voids;
  const allPending = totalRows > rows.length ? Number(allTimeAgg?.pending || pending) : pending;
  const allSettled = allWins + allLosses;
  const allClv = (totalRows > rows.length && allTimeAgg?.avg_clv != null) ? r4(Number(allTimeAgg.avg_clv)) : (clvCnt ? r4(clvSum / clvCnt) : null);
  const allMBrier = (totalRows > rows.length && allTimeAgg?.m_brier != null) ? r4(Number(allTimeAgg.m_brier)) : (settled ? r4(modelBrierSum / settled) : null);
  const allPBrier = (totalRows > rows.length && allTimeAgg?.p_brier != null) ? r4(Number(allTimeAgg.p_brier)) : (settled ? r4(polyBrierSum / settled) : null);
  const brierSkillScore = (allMBrier != null && allPBrier != null && allPBrier > 0.001)
    ? r4(1 - (allMBrier / allPBrier))
    : null;

  const slateBytes = {};
  for (const row of (slateSizesRes?.results || [])) {
    const sp = String(row.key || "").replace(/^SLATE_/, "");
    slateBytes[sp] = { bytes: Number(row.bytes || 0), kb: Math.round((Number(row.bytes || 0) / 1024) * 10) / 10, updatedAt: Number(row.updated_at || 0) };
  }

  return {
    wins: allWins, losses: allLosses, voids: allVoids, pending: allPending, settled: allSettled, totalRows,
    winPct: allSettled ? r4(allWins / allSettled) : null,
    flatRoi: (totalRows > rows.length && allTimeAgg?.all_roi != null) ? r4(Number(allTimeAgg.all_roi)) : (settled ? r4(flatRoiSum / settled) : null),
    avgClv: allClv,
    modelBrier: allMBrier,
    polyBrier: allPBrier,
    brierSkillScore,
    telemetry: { slateBytes, rowCapKb: 2000 },
    sportSummary, tierSummary, sportBreakdown,
    fullSlateBySport,
    fullSlateTraining: {
      totalTracked: totalTrackedAll,
      gradedGames: gradedGamesAll,
      modelBrier: fullSlateBySport.NBA?.modelBrier ?? null,
      polyBrier: fullSlateBySport.NBA?.polyBrier ?? null
    },
    quota, generations, recentPicks, gradedGames
  };
}
