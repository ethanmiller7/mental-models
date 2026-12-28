/**
 * src/db.js - Audited Mental Models V3.2 D1 Persistence & Self-Learning Layer
 */

import { LOCK_POLICIES, evaluateSignalLock, runUniversalLockEngine } from "./lockEngine.js";
import { DEFAULT_THETA, effectiveCost, r4 } from "./math.js";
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
    db.prepare(`CREATE TABLE IF NOT EXISTS matchups (
      game_key TEXT PRIMARY KEY, date_iso TEXT NOT NULL, sport TEXT NOT NULL,
      espn_id TEXT DEFAULT '', start_ms INTEGER NOT NULL DEFAULT 0, time_str TEXT NOT NULL DEFAULT '',
      status TEXT NOT NULL DEFAULT 'pre', away_team TEXT NOT NULL, home_team TEXT NOT NULL,
      away_abbr TEXT DEFAULT '', home_abbr TEXT DEFAULT '', away_logo TEXT DEFAULT '',
      home_logo TEXT DEFAULT '', away_record TEXT DEFAULT '', home_record TEXT DEFAULT '',
      away_score INTEGER, home_score INTEGER, venue TEXT DEFAULT '', pm_event_slug TEXT DEFAULT '',
      meta_json TEXT DEFAULT '{}', updated_at INTEGER NOT NULL
    )`),
    db.prepare("CREATE INDEX IF NOT EXISTS idx_matchups_date ON matchups(date_iso, sport, start_ms)"),
    db.prepare(`CREATE TABLE IF NOT EXISTS signals (
      sig_key TEXT PRIMARY KEY, game_key TEXT NOT NULL, date_iso TEXT NOT NULL,
      sport TEXT NOT NULL, market_cat TEXT NOT NULL, market_type TEXT NOT NULL,
      matchup TEXT NOT NULL, away_team TEXT NOT NULL, home_team TEXT NOT NULL,
      away_logo TEXT DEFAULT '', home_logo TEXT DEFAULT '', pick_label TEXT NOT NULL,
      player_name TEXT DEFAULT '', stat_type TEXT DEFAULT '', line_val REAL,
      side TEXT DEFAULT '', pm_slug TEXT DEFAULT '', model_prob REAL NOT NULL,
      pm_ask REAL, pm_bid REAL, pm_spread REAL, base_edge REAL NOT NULL DEFAULT -9,
      tier TEXT NOT NULL DEFAULT 'PASS', dist_type TEXT NOT NULL DEFAULT 'normal',
      proj_mu REAL, proj_sigma REAL, factors_json TEXT DEFAULT '[]',
      whatif_json TEXT DEFAULT 'null', shock_tag TEXT DEFAULT '',
      start_ms INTEGER NOT NULL DEFAULT 0, time_str TEXT DEFAULT '',
      is_started INTEGER NOT NULL DEFAULT 0, updated_at INTEGER NOT NULL
    )`),
    db.prepare("CREATE INDEX IF NOT EXISTS idx_signals_date ON signals(date_iso, sport, is_started)"),
    db.prepare("CREATE INDEX IF NOT EXISTS idx_signals_game ON signals(game_key)"),
    db.prepare(`CREATE TABLE IF NOT EXISTS shocks (
      shock_key TEXT PRIMARY KEY, date_iso TEXT NOT NULL, sport TEXT NOT NULL,
      game_key TEXT NOT NULL, matchup TEXT NOT NULL, team TEXT NOT NULL,
      team_logo TEXT DEFAULT '', opp_logo TEXT DEFAULT '', player_name TEXT NOT NULL,
      position TEXT DEFAULT '', status TEXT NOT NULL, severity TEXT NOT NULL DEFAULT 'MEDIUM',
      spread_delta REAL NOT NULL DEFAULT 0, ml_delta REAL NOT NULL DEFAULT 0,
      summary TEXT NOT NULL, teammates_json TEXT DEFAULT '[]',
      linked_sig_key TEXT DEFAULT '', updated_at INTEGER NOT NULL
    )`),
    db.prepare("CREATE INDEX IF NOT EXISTS idx_shocks_date ON shocks(date_iso, sport)"),
    db.prepare(`CREATE TABLE IF NOT EXISTS public_record (
      rec_key TEXT PRIMARY KEY, date_iso TEXT NOT NULL, sport TEXT NOT NULL,
      market_cat TEXT NOT NULL, market_type TEXT NOT NULL, espn_id TEXT DEFAULT '',
      pm_slug TEXT DEFAULT '', matchup TEXT NOT NULL, pick_label TEXT NOT NULL,
      player_name TEXT DEFAULT '', stat_type TEXT DEFAULT '', side TEXT DEFAULT '',
      line_val REAL, tier_at_lock TEXT NOT NULL, model_prob REAL NOT NULL,
      entry_ask REAL NOT NULL, close_ask REAL, net_edge_at_lock REAL NOT NULL,
      features_json TEXT DEFAULT '{}', generation_num INTEGER NOT NULL DEFAULT 1,
      result TEXT NOT NULL DEFAULT 'Pending', final_score TEXT DEFAULT '',
      start_ms INTEGER NOT NULL DEFAULT 0, locked_at INTEGER NOT NULL, graded_at INTEGER,
      lock_reason TEXT DEFAULT ''
    )`),
    db.prepare("CREATE INDEX IF NOT EXISTS idx_record_status ON public_record(result, date_iso)"),
    db.prepare("CREATE INDEX IF NOT EXISTS idx_record_sport ON public_record(sport, result)"),
    db.prepare(`CREATE TABLE IF NOT EXISTS model_generations (
      sport TEXT NOT NULL DEFAULT 'NBA', gen_num INTEGER NOT NULL,
      created_at INTEGER NOT NULL, settled_n INTEGER NOT NULL DEFAULT 0,
      model_brier REAL, poly_brier REAL, avg_clv REAL,
      weights_json TEXT NOT NULL, deltas_json TEXT NOT NULL DEFAULT '[]',
      summary TEXT NOT NULL DEFAULT '',
      PRIMARY KEY (sport, gen_num)
    )`)
  ]);

  // Safe runtime column migrations for existing v3.0 / v3.1 D1 databases
  for (const colDef of [
    "lock_reason TEXT DEFAULT ''",
    "player_name TEXT DEFAULT ''",
    "stat_type TEXT DEFAULT ''",
    "side TEXT DEFAULT ''"
  ]) {
    try { await db.prepare(`ALTER TABLE public_record ADD COLUMN ${colDef}`).run(); } catch {}
  }

  // One-time v3.2.0 migration:
  // 1) Rebuild model_generations with composite PRIMARY KEY (sport, gen_num) so Models #2-6 plug in cleanly.
  // 2) Clear the 2 bad pre-v3.2 Pending picks locked when standings were 0.0 / before lock-window rules.
  // 3) Reset Gen 1 baseline priors (if 0 picks settled) and force a fresh live scan on next page load.
  const migDone = await db.prepare("SELECT value FROM kv_state WHERE key = 'V3_2_0_MIGRATION_DONE'").first();
  if (!migDone) {
    try {
      const oldGens = (await db.prepare("SELECT * FROM model_generations").all()).results || [];
      await db.batch([
        db.prepare("DROP TABLE IF EXISTS model_generations_new"),
        db.prepare(`CREATE TABLE model_generations_new (
          sport TEXT NOT NULL DEFAULT 'NBA', gen_num INTEGER NOT NULL,
          created_at INTEGER NOT NULL, settled_n INTEGER NOT NULL DEFAULT 0,
          model_brier REAL, poly_brier REAL, avg_clv REAL,
          weights_json TEXT NOT NULL, deltas_json TEXT NOT NULL DEFAULT '[]',
          summary TEXT NOT NULL DEFAULT '',
          PRIMARY KEY (sport, gen_num)
        )`)
      ]);
      for (const g of oldGens) {
        await db.prepare(
          `INSERT OR IGNORE INTO model_generations_new
           (sport, gen_num, created_at, settled_n, model_brier, poly_brier, avg_clv, weights_json, deltas_json, summary)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`
        ).bind(
          g.sport || "NBA", Number(g.gen_num || 1), Number(g.created_at || Date.now()),
          Number(g.settled_n || 0), g.model_brier, g.poly_brier, g.avg_clv,
          g.weights_json || JSON.stringify(DEFAULT_NBA_WEIGHTS), g.deltas_json || "[]", g.summary || ""
        ).run();
      }
      await db.batch([
        db.prepare("DROP TABLE model_generations"),
        db.prepare("ALTER TABLE model_generations_new RENAME TO model_generations")
      ]);
    } catch {}

    await db.batch([
      db.prepare("DELETE FROM public_record WHERE result = 'Pending'"),
      db.prepare("DELETE FROM kv_state WHERE key IN ('LAST_SCAN_META', 'SIGNAL_WATCH')"),
      db.prepare("UPDATE model_generations SET weights_json = ? WHERE sport = 'NBA' AND gen_num = 1 AND settled_n = 0")
        .bind(JSON.stringify(DEFAULT_NBA_WEIGHTS)),
      db.prepare("INSERT OR REPLACE INTO kv_state (key, value, updated_at) VALUES ('V3_2_0_MIGRATION_DONE', 'true', ?)")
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
      "Audited Gen 1 calibrated priors active. Sign-aware Ridge retraining activates once 10+ locked game lines settle."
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

export async function saveTodaySlate(db, dateIso, { matchups, signals, shocks, scanMeta }) {
  const now = Date.now();
  const stmts = [];

  stmts.push(db.prepare("DELETE FROM matchups WHERE date_iso = ?").bind(dateIso));
  stmts.push(db.prepare("DELETE FROM signals WHERE date_iso = ?").bind(dateIso));
  stmts.push(db.prepare("DELETE FROM shocks WHERE date_iso = ?").bind(dateIso));

  for (const m of matchups) {
    stmts.push(db.prepare(
      `INSERT OR REPLACE INTO matchups (
        game_key, date_iso, sport, espn_id, start_ms, time_str, status,
        away_team, home_team, away_abbr, home_abbr, away_logo, home_logo,
        away_record, home_record, away_score, home_score, venue, pm_event_slug, meta_json, updated_at
      ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`
    ).bind(
      m.gameKey, dateIso, m.sport, m.espnId || "", m.startMs || 0, m.timeStr || "", m.status || "pre",
      m.awayTeam, m.homeTeam, m.awayAbbr || "", m.homeAbbr || "", m.awayLogo || "", m.homeLogo || "",
      m.awayRecord || "", m.homeRecord || "",
      m.awayScore != null ? Number(m.awayScore) : null,
      m.homeScore != null ? Number(m.homeScore) : null,
      m.venue || "", m.pmEventSlug || "", JSON.stringify(m.meta || {}), now
    ));
  }

  for (const s of signals) {
    stmts.push(db.prepare(
      `INSERT OR REPLACE INTO signals (
        sig_key, game_key, date_iso, sport, market_cat, market_type, matchup,
        away_team, home_team, away_logo, home_logo, pick_label, player_name, stat_type,
        line_val, side, pm_slug, model_prob, pm_ask, pm_bid, pm_spread, base_edge, tier,
        dist_type, proj_mu, proj_sigma, factors_json, whatif_json, shock_tag,
        start_ms, time_str, is_started, updated_at
      ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`
    ).bind(
      s.sigKey, s.gameKey, dateIso, s.sport, s.marketCat, s.marketType, s.matchup,
      s.awayTeam, s.homeTeam, s.awayLogo || "", s.homeLogo || "", s.pickLabel,
      s.playerName || "", s.statType || "",
      isFinite(Number(s.lineVal)) ? Number(s.lineVal) : null,
      s.side || "", s.pmSlug || "",
      Number(s.modelProb),
      isFinite(Number(s.pmAsk)) ? Number(s.pmAsk) : null,
      isFinite(Number(s.pmBid)) ? Number(s.pmBid) : null,
      isFinite(Number(s.pmSpread)) ? Number(s.pmSpread) : null,
      Number(s.baseEdge ?? -9), s.tier || "PASS",
      s.distType || "normal",
      isFinite(Number(s.projMu)) ? Number(s.projMu) : null,
      isFinite(Number(s.projSigma)) ? Number(s.projSigma) : null,
      JSON.stringify(s.factors || []),
      JSON.stringify(s.whatIf || null),
      s.shockTag || "",
      s.startMs || 0, s.timeStr || "", s.isStarted ? 1 : 0, now
    ));
  }

  for (const sh of shocks) {
    stmts.push(db.prepare(
      `INSERT OR REPLACE INTO shocks (
        shock_key, date_iso, sport, game_key, matchup, team, team_logo, opp_logo,
        player_name, position, status, severity, spread_delta, ml_delta, summary,
        teammates_json, linked_sig_key, updated_at
      ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`
    ).bind(
      sh.shockKey, dateIso, sh.sport, sh.gameKey, sh.matchup, sh.team, sh.teamLogo || "", sh.oppLogo || "",
      sh.playerName, sh.position || "", sh.status, sh.severity || "MEDIUM",
      Number(sh.spreadDelta || 0), Number(sh.mlDelta || 0), sh.summary || "",
      JSON.stringify(sh.teammates || []), sh.linkedSigKey || "", now
    ));
  }

  for (let i = 0; i < stmts.length; i += 60) {
    await db.batch(stmts.slice(i, i + 60));
  }

  await kvSetJson(db, "LAST_SCAN_META", { ...scanMeta, updatedAtMs: now });
}

export async function lockSignalsAndTrackClose(db, dateIso, signals, shocks, genNum, nowMs) {
  return runUniversalLockEngine(db, {
    dateIso, signals, shocks, genNum, nowMs, kvGetJson, kvSetJson
  });
}

export async function getTodayScheduleForCadence(db, dateIso) {
  const [mRes, shRes] = await Promise.all([
    db.prepare("SELECT game_key, sport, start_ms, status FROM matchups WHERE date_iso = ?").bind(dateIso).all(),
    db.prepare("SELECT game_key, sport, status, severity FROM shocks WHERE date_iso = ?").bind(dateIso).all()
  ]);
  return { matchups: mRes.results || [], shocks: shRes.results || [] };
}

export async function getBoardPayload(db, dateIso) {
  const [matchupsRes, signalsRes, shocksRes, lockedRes, watchRaw, meta, gen] = await Promise.all([
    db.prepare("SELECT * FROM matchups WHERE date_iso = ? ORDER BY start_ms ASC, game_key ASC").bind(dateIso).all(),
    db.prepare("SELECT * FROM signals WHERE date_iso = ? ORDER BY base_edge DESC, start_ms ASC").bind(dateIso).all(),
    db.prepare("SELECT * FROM shocks WHERE date_iso = ? ORDER BY ABS(spread_delta) DESC").bind(dateIso).all(),
    db.prepare("SELECT rec_key, lock_reason FROM public_record WHERE date_iso = ?").bind(dateIso).all(),
    kvGetJson(db, "SIGNAL_WATCH", null),
    kvGetJson(db, "LAST_SCAN_META", null),
    getActiveGeneration(db, "NBA")
  ]);

  const lockedMap = new Map((lockedRes.results || []).map((r) => [r.rec_key, r.lock_reason || "LINEUP_WINDOW"]));
  const watchItems = (watchRaw && watchRaw.dateIso === dateIso && watchRaw.items) ? watchRaw.items : {};
  const nowMs = Date.now();
  const safeJson = (s, fb) => { try { return JSON.parse(s); } catch { return fb; } };

  const matchups = (matchupsRes.results || []).map((r) => ({
    gameKey: r.game_key,
    dateIso: r.date_iso,
    sport: r.sport,
    espnId: r.espn_id,
    startMs: Number(r.start_ms || 0),
    timeStr: r.time_str,
    status: r.status,
    awayTeam: r.away_team,
    homeTeam: r.home_team,
    awayAbbr: r.away_abbr,
    homeAbbr: r.home_abbr,
    awayLogo: r.away_logo,
    homeLogo: r.home_logo,
    awayRecord: r.away_record,
    homeRecord: r.home_record,
    awayScore: r.away_score,
    homeScore: r.home_score,
    venue: r.venue,
    pmEventSlug: r.pm_event_slug,
    meta: safeJson(r.meta_json, {})
  }));

  const shocksByGame = new Map();
  for (const r of (shocksRes.results || [])) {
    if (!shocksByGame.has(r.game_key)) shocksByGame.set(r.game_key, []);
    shocksByGame.get(r.game_key).push({ status: r.status, severity: r.severity });
  }

  const signals = (signalsRes.results || []).map((r) => {
    const s = {
      sigKey: r.sig_key,
      gameKey: r.game_key,
      dateIso: r.date_iso,
      sport: r.sport,
      marketCat: r.market_cat,
      marketType: r.market_type,
      matchup: r.matchup,
      awayTeam: r.away_team,
      homeTeam: r.home_team,
      awayLogo: r.away_logo,
      homeLogo: r.home_logo,
      pickLabel: r.pick_label,
      playerName: r.player_name,
      statType: r.stat_type,
      lineVal: r.line_val,
      side: r.side,
      pmSlug: r.pm_slug,
      modelProb: Number(r.model_prob),
      pmAsk: r.pm_ask != null ? Number(r.pm_ask) : null,
      pmBid: r.pm_bid != null ? Number(r.pm_bid) : null,
      pmSpread: r.pm_spread != null ? Number(r.pm_spread) : null,
      baseEdge: Number(r.base_edge),
      tier: r.tier,
      distType: r.dist_type,
      projMu: r.proj_mu != null ? Number(r.proj_mu) : null,
      projSigma: r.proj_sigma != null ? Number(r.proj_sigma) : null,
      factors: safeJson(r.factors_json, []),
      whatIf: safeJson(r.whatif_json, null),
      shockTag: r.shock_tag,
      startMs: Number(r.start_ms || 0),
      timeStr: r.time_str,
      isStarted: Number(r.is_started || 0) === 1
    };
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
    return s;
  });

  const shocks = (shocksRes.results || []).map((r) => ({
    shockKey: r.shock_key,
    dateIso: r.date_iso,
    sport: r.sport,
    gameKey: r.game_key,
    matchup: r.matchup,
    team: r.team,
    teamLogo: r.team_logo,
    oppLogo: r.opp_logo,
    playerName: r.player_name,
    position: r.position,
    status: r.status,
    severity: r.severity,
    spreadDelta: Number(r.spread_delta),
    mlDelta: Number(r.ml_delta),
    summary: r.summary,
    teammates: safeJson(r.teammates_json, []),
    linkedSigKey: r.linked_sig_key
  }));

  return {
    ready: Boolean(meta),
    dateIso,
    updatedAtMs: meta ? meta.updatedAtMs : null,
    pTime: meta ? meta.pTime : null,
    maintenance: meta ? Boolean(meta.maintenance) : false,
    pmSummary: meta ? (meta.pmSummary || "") : "",
    subrequests: meta ? (meta.subrequests || "") : "",
    activeGeneration: gen.genNum,
    sports: SPORT_REGISTRY,
    lockPolicies: LOCK_POLICIES,
    matchups,
    signals,
    shocks
  };
}

export async function getRecordAndLabPayload(db, theta = DEFAULT_THETA) {
  const [recRes, gensRes] = await Promise.all([
    db.prepare("SELECT * FROM public_record ORDER BY locked_at DESC LIMIT 400").all(),
    db.prepare("SELECT * FROM model_generations ORDER BY sport ASC, gen_num ASC LIMIT 60").all()
  ]);

  const rows = recRes.results || [];
  let wins = 0, losses = 0, voids = 0, pending = 0;
  let flatRoiSum = 0, modelBrierSum = 0, polyBrierSum = 0, clvSum = 0, clvCnt = 0;
  const bySport = {}, byTier = {};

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
    if (tr) {
      if (isWin) tr.wins++; else tr.losses++;
      tr.roiSum += playRoi;
    }
  }

  const settled = wins + losses;
  const sportSummary = Object.entries(bySport).map(([id, d]) => {
    const n = d.wins + d.losses;
    return {
      sport: id,
      active: d.active,
      wins: d.wins,
      losses: d.losses,
      pending: d.pending,
      winPct: n ? r4(d.wins / n) : null,
      flatRoi: n ? r4(d.roiSum / n) : null,
      avgClv: d.clvCnt ? r4(d.clvSum / d.clvCnt) : null
    };
  });

  const tierSummary = tierOrder.map((t) => {
    const d = byTier[t];
    const n = d.wins + d.losses;
    return {
      tier: t,
      wins: d.wins,
      losses: d.losses,
      winPct: n ? r4(d.wins / n) : null,
      flatRoi: n ? r4(d.roiSum / n) : null
    };
  });

  const safeJson = (s, fb) => { try { return JSON.parse(s); } catch { return fb; } };
  const generations = (gensRes.results || []).map((g) => ({
    genNum: Number(g.gen_num),
    sport: g.sport,
    createdAt: Number(g.created_at),
    settledN: Number(g.settled_n || 0),
    modelBrier: g.model_brier != null ? Number(g.model_brier) : null,
    polyBrier: g.poly_brier != null ? Number(g.poly_brier) : null,
    avgClv: g.avg_clv != null ? Number(g.avg_clv) : null,
    weights: safeJson(g.weights_json, DEFAULT_NBA_WEIGHTS),
    deltas: safeJson(g.deltas_json, []),
    summary: g.summary || ""
  }));

  const recentPicks = rows.slice(0, 80).map((r) => ({
    recKey: r.rec_key,
    date: r.date_iso,
    sport: r.sport,
    marketCat: r.market_cat,
    marketType: r.market_type,
    matchup: r.matchup,
    pickLabel: r.pick_label,
    tier: r.tier_at_lock,
    modelProb: Number(r.model_prob),
    entryAsk: Number(r.entry_ask),
    closeAsk: r.close_ask != null ? Number(r.close_ask) : null,
    clv: r.close_ask != null ? r4(Number(r.close_ask) - Number(r.entry_ask)) : null,
    netEdge: Number(r.net_edge_at_lock),
    generation: Number(r.generation_num || 1),
    lockReason: r.lock_reason || "LINEUP_WINDOW",
    result: r.result,
    finalScore: r.final_score || ""
  }));

  return {
    wins,
    losses,
    voids,
    pending,
    settled,
    winPct: settled ? r4(wins / settled) : null,
    flatRoi: settled ? r4(flatRoiSum / settled) : null,
    avgClv: clvCnt ? r4(clvSum / clvCnt) : null,
    modelBrier: settled ? r4(modelBrierSum / settled) : null,
    polyBrier: settled ? r4(polyBrierSum / settled) : null,
    sportSummary,
    tierSummary,
    generations,
    recentPicks
  };
}
