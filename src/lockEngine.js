/**
 * src/lockEngine.js - Universal 6-Sport Adaptive Lock-In Engine (V3.3)
 * - Uses classifySignalFull() so ONLY playable FAVORITE_EDGE (>=50%, +1.5%+) and
 *   UNDERDOG_VALUE (22%–49.9%, +2.5%+) signals lock into public_record.
 * - LONGSHOT_WATCH (<22%), LIKELY_WINNER_OVERPRICED, COIN_FLIP_PASS, and PASS_NO_EDGE NEVER lock.
 * - Requires verified live BBO spread, >=4m scan persistence gap, and pre-tip shock check.
 */

import { DEFAULT_THETA, classifySignalFull, isPreGame, r4 } from "./math.js";

export const LOCK_POLICIES = {
  NBA: {
    sport: "NBA", mode: "LINEUP_GATED",
    officialDeadlineMin: 30, windowOpenMin: 26, windowCloseMin: 2, lastCallMin: 11,
    minConfirmScans: 2, minConfirmGapMs: 4 * 60000,
    maxSpreadLine: 0.05, maxSpreadProp: 0.06,
    shockFastTrackEdge: 0.060, shockMaxLeadMin: 240, clvTrackMin: 120,
    windowLabel: "T-26m (post-lineups)"
  },
  NFL: {
    sport: "NFL", mode: "LINEUP_GATED",
    officialDeadlineMin: 90, windowOpenMin: 82, windowCloseMin: 5, lastCallMin: 20,
    minConfirmScans: 2, minConfirmGapMs: 4 * 60000,
    maxSpreadLine: 0.04, maxSpreadProp: 0.06,
    shockFastTrackEdge: 0.060, shockMaxLeadMin: 360, clvTrackMin: 120,
    windowLabel: "T-82m (post-inactives)"
  },
  NHL: {
    sport: "NHL", mode: "LINEUP_GATED",
    officialDeadlineMin: 30, windowOpenMin: 24, windowCloseMin: 2, lastCallMin: 10,
    minConfirmScans: 2, minConfirmGapMs: 4 * 60000,
    maxSpreadLine: 0.05, maxSpreadProp: 0.06,
    shockFastTrackEdge: 0.060, shockMaxLeadMin: 240, clvTrackMin: 90,
    windowLabel: "T-24m (post-warmups)"
  },
  CFB: {
    sport: "CFB", mode: "HYBRID_AVAILABILITY",
    officialDeadlineMin: 90, windowOpenMin: 80, windowCloseMin: 5, lastCallMin: 20,
    earlyWindowOpenMin: 240, earlyMinEdge: 0.050,
    minConfirmScans: 2, minConfirmGapMs: 4 * 60000,
    maxSpreadLine: 0.05, maxSpreadProp: 0.06,
    shockFastTrackEdge: 0.065, shockMaxLeadMin: 240, clvTrackMin: 180,
    windowLabel: "T-80m (availability) or +5% early"
  },
  MCBB: {
    sport: "MCBB", mode: "SOFT_OPENER",
    officialDeadlineMin: null, windowOpenMin: 180, windowCloseMin: 3, lastCallMin: 20,
    minConfirmScans: 2, minConfirmGapMs: 4 * 60000,
    maxSpreadLine: 0.05, maxSpreadProp: 0.06,
    shockFastTrackEdge: 0.070, shockMaxLeadMin: 240, clvTrackMin: 180,
    windowLabel: "T-180m (2-scan persist)"
  },
  TENNIS: {
    sport: "TENNIS", mode: "SOFT_OPENER",
    officialDeadlineMin: null, windowOpenMin: 90, windowCloseMin: 2, lastCallMin: 15,
    minConfirmScans: 2, minConfirmGapMs: 4 * 60000,
    maxSpreadLine: 0.04, maxSpreadProp: 0.04,
    shockFastTrackEdge: 0.070, shockMaxLeadMin: 180, clvTrackMin: 120,
    windowLabel: "T-90m (2-scan persist)"
  }
};

export function getLockPolicy(sport) {
  const sp = String(sport || "NBA").toUpperCase();
  return LOCK_POLICIES[sp] || LOCK_POLICIES.NBA;
}

export function isHotWindowActive(matchups, shocks, nowMs = Date.now()) {
  const preGameKeys = new Set();
  for (const m of (matchups || [])) {
    if (m.status && m.status !== "pre") continue;
    const startMs = Number(m.start_ms ?? m.startMs ?? 0);
    if (!startMs) continue;
    const mins = (startMs - nowMs) / 60000;
    // Ignore games that already tipped off (>2m past start) so stale shocks never lock hot-window ON
    if (mins <= -2) continue;
    const gKey = m.game_key || m.gameKey || "";
    if (gKey) preGameKeys.add(gKey);
    const pol = getLockPolicy(m.sport);
    const hotLead = Math.max(pol.windowOpenMin + 15, 40);
    if (mins <= hotLead) return true;
  }
  for (const sh of (shocks || [])) {
    const gKey = sh.game_key || sh.gameKey || "";
    if (gKey && !preGameKeys.has(gKey)) continue;
    if (String(sh.status || "").toUpperCase() === "OUT" && String(sh.severity || "").toUpperCase() === "HIGH") {
      return true;
    }
  }
  return false;
}

function hasConfirmedOutShock(signal, shocksByGame) {
  const list = shocksByGame.get(signal.gameKey) || [];
  return list.some((sh) => String(sh.status || "").toUpperCase() === "OUT");
}

export function evaluateSignalLock(signal, { nowMs, watchEntry, alreadyLockedReason, hasOutShock, theta = DEFAULT_THETA }) {
  const pol = getLockPolicy(signal.sport);
  if (alreadyLockedReason) {
    return {
      state: "LOCKED", shouldLock: false, lockReason: alreadyLockedReason,
      label: "LOCKED FOR RECORD", detail: `Locked via ${alreadyLockedReason.replace(/_/g, " ").toLowerCase()}`
    };
  }
  if (signal.isStarted || !isPreGame(signal.startMs, "pre", nowMs)) {
    return { state: "STARTED", shouldLock: false, lockReason: "", label: "IN PLAY", detail: "Game already started" };
  }

  const ask = Number(signal.pmAsk);
  if (!isFinite(ask) || ask <= 0.02 || ask >= 0.98) {
    return { state: "NO_PRICE", shouldLock: false, lockReason: "", label: "NO ASK", detail: "Waiting for Polymarket US ask" };
  }

  const cls = classifySignalFull(signal.modelProb, ask, theta);
  if (!cls.playable) {
    return {
      state: "PASS", shouldLock: false, lockReason: "",
      label: cls.categoryLabel, detail: "Not eligible to lock into Public Record"
    };
  }

  const edge = cls.netEdge;
  const maxSp = signal.marketCat === "PROP" ? pol.maxSpreadProp : pol.maxSpreadLine;
  const spreadVal = signal.pmSpread != null ? Number(signal.pmSpread) : NaN;

  if (!isFinite(spreadVal)) {
    return {
      state: "UNVERIFIED_BOOK", shouldLock: false, lockReason: "",
      label: "AWAITING LIVE BBO", detail: "Holding lock until live Polymarket US bid/ask spread is verified"
    };
  }
  if (spreadVal > maxSp) {
    return {
      state: "WIDE_BOOK", shouldLock: false, lockReason: "",
      label: "WIDE BOOK · HOLD", detail: `Spread ${(spreadVal * 100).toFixed(1)}¢ exceeds ${(maxSp * 100).toFixed(0)}¢ lock cap`
    };
  }

  const startMs = Number(signal.startMs || 0);
  const minsToTip = startMs ? ((startMs - nowMs) / 60000) : 999;
  if (minsToTip <= pol.windowCloseMin) {
    return { state: "TOO_LATE", shouldLock: false, lockReason: "", label: "CLOSING", detail: "Inside tip-off cutoff" };
  }

  const streak = Number(watchEntry?.streak || 0);
  const inLastCall = minsToTip <= pol.lastCallMin;
  const inPrimaryWindow = minsToTip <= pol.windowOpenMin && minsToTip > pol.windowCloseMin;

  // 1) Confirmed-OUT Shock Fast-Track
  const shockFastEligible =
    hasOutShock && edge >= pol.shockFastTrackEdge && minsToTip <= pol.shockMaxLeadMin && spreadVal <= 0.04;

  if (shockFastEligible) {
    if (streak >= 2 || edge >= 0.095) {
      return {
        state: "LOCKED", shouldLock: true, lockReason: "SHOCK_FAST_TRACK",
        label: "LOCKED · SHOCK", detail: "Confirmed OUT injury shock fast-track"
      };
    }
    return {
      state: "CONFIRMING", shouldLock: false, lockReason: "",
      label: `CONFIRMING SHOCK (${streak}/2)`, detail: "Verifying shock edge holds across consecutive 5m scans"
    };
  }

  // 2) Hybrid Early Opener Lock (CFB only)
  if (pol.mode === "HYBRID_AVAILABILITY" && !inPrimaryWindow && minsToTip <= pol.earlyWindowOpenMin && edge >= pol.earlyMinEdge) {
    if (streak >= pol.minConfirmScans) {
      return {
        state: "LOCKED", shouldLock: true, lockReason: "EARLY_PERSIST",
        label: "LOCKED · EARLY", detail: `Held >=+${(pol.earlyMinEdge * 100).toFixed(0)}% across ${streak} scans`
      };
    }
    return {
      state: "CONFIRMING", shouldLock: false, lockReason: "",
      label: `CONFIRMING (${streak}/${pol.minConfirmScans})`, detail: "Verifying early opener edge persists"
    };
  }

  // 3) Primary Sport Lock Window
  if (inPrimaryWindow) {
    if (streak >= pol.minConfirmScans || inLastCall) {
      const reason = inLastCall && streak < pol.minConfirmScans
        ? "LAST_CALL"
        : (pol.mode === "SOFT_OPENER" ? "OPENER_PERSIST" : "LINEUP_WINDOW");
      return {
        state: "LOCKED", shouldLock: true, lockReason: reason,
        label: "LOCKED FOR RECORD",
        detail: reason === "LINEUP_WINDOW"
          ? `Confirmed post-deadline (${pol.windowLabel})`
          : (reason === "LAST_CALL" ? "Final pre-tip lock" : `Persisted ${streak} consecutive scans`)
      };
    }
    return {
      state: "CONFIRMING", shouldLock: false, lockReason: "",
      label: `CONFIRMING (${streak}/${pol.minConfirmScans})`, detail: `Inside ${pol.windowLabel} — waiting for 2nd timed scan`
    };
  }

  // 4) Pre-Window Watch State
  const minsUntilOpen = Math.max(1, Math.round(minsToTip - pol.windowOpenMin));
  const waitText = minsUntilOpen >= 60 ? `${Math.floor(minsUntilOpen / 60)}h ${minsUntilOpen % 60}m` : `${minsUntilOpen}m`;
  return {
    state: "WATCHING", shouldLock: false, lockReason: "",
    label: `WATCHING · LOCKS T-${pol.windowOpenMin}m`,
    detail: `Opens in ~${waitText} (${pol.windowLabel})`
  };
}

export async function runUniversalLockEngine(db, { sport = "NBA", dateIso, signals, shocks, genNum, nowMs, kvGetJson, kvSetJson }) {
  const sp = String(sport || signals?.[0]?.sport || "NBA").toUpperCase();
  const watchKey = `SIGNAL_WATCH_${sp}`;
  const prevWatchRaw = await kvGetJson(db, watchKey, { dateIso, items: {} });
  const prevItems = (prevWatchRaw && prevWatchRaw.dateIso === dateIso && prevWatchRaw.items) ? prevWatchRaw.items : {};

  const existingRows = (await db.prepare(
    "SELECT rec_key, lock_reason FROM public_record WHERE date_iso = ?"
  ).bind(dateIso).all()).results || [];
  const lockedMap = new Map(existingRows.map((r) => [r.rec_key, r.lock_reason || "LINEUP_WINDOW"]));

  const shocksByGame = new Map();
  for (const sh of (shocks || [])) {
    if (!shocksByGame.has(sh.gameKey)) shocksByGame.set(sh.gameKey, []);
    shocksByGame.get(sh.gameKey).push(sh);
  }

  const nextItems = {};
  const stmts = [];
  let newlyLocked = 0;
  let clvUpdated = 0;

  for (const s of (signals || [])) {
    const recKey = `${dateIso}|${s.sigKey}`;
    const ask = Number(s.pmAsk);
    const hasValidAsk = !s.isStarted && isPreGame(s.startMs, "pre", nowMs) && isFinite(ask) && ask > 0.02 && ask < 0.98;
    const pol = getLockPolicy(s.sport);
    const minsToTip = s.startMs ? ((Number(s.startMs) - nowMs) / 60000) : 999;

    const cls = classifySignalFull(s.modelProb, hasValidAsk ? ask : null, DEFAULT_THETA);
    const maxSp = s.marketCat === "PROP" ? pol.maxSpreadProp : pol.maxSpreadLine;
    const spreadVal = s.pmSpread != null ? Number(s.pmSpread) : NaN;
    const spreadVerifiedOk = isFinite(spreadVal) && spreadVal <= maxSp;
    const isCandidate = hasValidAsk && cls.playable && spreadVerifiedOk && minsToTip > pol.windowCloseMin;

    let watchEntry = null;
    if (isCandidate) {
      const prev = prevItems[s.sigKey];
      const elapsed = prev ? (nowMs - Number(prev.lastSeenMs || 0)) : Infinity;
      if (prev && elapsed <= 35 * 60000) {
        const canIncrement = elapsed >= (pol.minConfirmGapMs || 240000);
        watchEntry = {
          streak: canIncrement ? Math.min(20, Number(prev.streak || 0) + 1) : Number(prev.streak || 1),
          firstSeenMs: Number(prev.firstSeenMs || nowMs),
          lastSeenMs: canIncrement ? nowMs : Number(prev.lastSeenMs || nowMs),
          lastAsk: ask,
          lastEdge: r4(cls.netEdge)
        };
      } else {
        watchEntry = {
          streak: 1, firstSeenMs: nowMs, lastSeenMs: nowMs,
          lastAsk: ask, lastEdge: r4(cls.netEdge)
        };
      }
      nextItems[s.sigKey] = watchEntry;
    }

    const decision = evaluateSignalLock(s, {
      nowMs, watchEntry,
      alreadyLockedReason: lockedMap.get(recKey) || "",
      hasOutShock: hasConfirmedOutShock(s, shocksByGame),
      theta: DEFAULT_THETA
    });

    if (decision.shouldLock && hasValidAsk) {
      stmts.push(db.prepare(
        `INSERT OR IGNORE INTO public_record (
          rec_key, date_iso, sport, market_cat, market_type, espn_id, pm_slug,
          matchup, pick_label, player_name, stat_type, side, line_val,
          tier_at_lock, signal_category, model_prob, entry_ask, close_ask, net_edge_at_lock,
          features_json, generation_num, result, final_score, start_ms, locked_at, lock_reason
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Pending', '', ?, ?, ?)`
      ).bind(
        recKey, dateIso, s.sport, s.marketCat, s.marketType, s.espnId || "", s.pmSlug || "",
        s.matchup, s.pickLabel, s.playerName || "", s.statType || "", s.side || "",
        (s.lineVal != null && isFinite(Number(s.lineVal))) ? Number(s.lineVal) : null,
        cls.tier, cls.category, Number(s.modelProb), ask, ask, Number(cls.netEdge),
        JSON.stringify(s.featureVec || {}), genNum, Number(s.startMs || 0), nowMs, decision.lockReason
      ));
      lockedMap.set(recKey, decision.lockReason);
      newlyLocked++;
    }

    if (lockedMap.has(recKey) && hasValidAsk && spreadVerifiedOk && minsToTip > 0.5 && minsToTip <= pol.clvTrackMin) {
      stmts.push(db.prepare(
        "UPDATE public_record SET close_ask = ? WHERE rec_key = ? AND result = 'Pending'"
      ).bind(ask, recKey));
      clvUpdated++;
    }
  }

  for (let i = 0; i < stmts.length; i += 50) {
    await db.batch(stmts.slice(i, i + 50));
  }

  await kvSetJson(db, watchKey, { sport: sp, dateIso, updatedAt: nowMs, items: nextItems });
  return { newlyLocked, clvUpdated, watchingCount: Object.keys(nextItems).length, writesUsed: stmts.length + 1 };
}
