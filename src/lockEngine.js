/**
 * src/lockEngine.js - Universal 6-Sport Adaptive Lock-In Engine (v3.2 Audited)
 * Fixes all 3 audit loopholes:
 *  1) Requires verified live BBO bid-ask spread (pmSpread != null) before locking — never locks ghost/fallback quotes.
 *  2) Enforces >= 4-minute minimum gap between persistence scans so clicking "Sync Now" twice cannot spoof 2/2.
 *  3) Only treats confirmed OUT shocks as hot-cron triggers when the game is still pre-tip (status === "pre").
 */

import { DEFAULT_THETA, calcNetEdge, classifyEdgeTier, r4 } from "./math.js";

export const LOCK_POLICIES = {
  NBA: {
    sport: "NBA",
    mode: "LINEUP_GATED",
    officialDeadlineMin: 30,
    windowOpenMin: 26,
    windowCloseMin: 2,
    lastCallMin: 11,
    minConfirmScans: 2,
    minConfirmGapMs: 4 * 60000,
    maxSpreadLine: 0.05,
    maxSpreadProp: 0.06,
    shockFastTrackEdge: 0.060,
    shockMaxLeadMin: 240,
    clvTrackMin: 120,
    windowLabel: "T-26m (post-lineups)"
  },
  NFL: {
    sport: "NFL",
    mode: "LINEUP_GATED",
    officialDeadlineMin: 90,
    windowOpenMin: 82,
    windowCloseMin: 5,
    lastCallMin: 20,
    minConfirmScans: 2,
    minConfirmGapMs: 4 * 60000,
    maxSpreadLine: 0.04,
    maxSpreadProp: 0.06,
    shockFastTrackEdge: 0.060,
    shockMaxLeadMin: 360,
    clvTrackMin: 120,
    windowLabel: "T-82m (post-inactives)"
  },
  NHL: {
    sport: "NHL",
    mode: "LINEUP_GATED",
    officialDeadlineMin: 30,
    windowOpenMin: 24,
    windowCloseMin: 2,
    lastCallMin: 10,
    minConfirmScans: 2,
    minConfirmGapMs: 4 * 60000,
    maxSpreadLine: 0.05,
    maxSpreadProp: 0.06,
    shockFastTrackEdge: 0.060,
    shockMaxLeadMin: 240,
    clvTrackMin: 90,
    windowLabel: "T-24m (post-warmups)"
  },
  CFB: {
    sport: "CFB",
    mode: "HYBRID_AVAILABILITY",
    officialDeadlineMin: 90,
    windowOpenMin: 80,
    windowCloseMin: 5,
    lastCallMin: 20,
    earlyWindowOpenMin: 240,
    earlyMinEdge: 0.050,
    minConfirmScans: 2,
    minConfirmGapMs: 4 * 60000,
    maxSpreadLine: 0.05,
    maxSpreadProp: 0.06,
    shockFastTrackEdge: 0.065,
    shockMaxLeadMin: 240,
    clvTrackMin: 180,
    windowLabel: "T-80m (availability) or +5% early"
  },
  MCBB: {
    sport: "MCBB",
    mode: "SOFT_OPENER",
    officialDeadlineMin: null,
    windowOpenMin: 180,
    windowCloseMin: 3,
    lastCallMin: 20,
    minConfirmScans: 2,
    minConfirmGapMs: 4 * 60000,
    maxSpreadLine: 0.05,
    maxSpreadProp: 0.06,
    shockFastTrackEdge: 0.070,
    shockMaxLeadMin: 240,
    clvTrackMin: 180,
    windowLabel: "T-180m (2-scan persist)"
  },
  TENNIS: {
    sport: "TENNIS",
    mode: "SOFT_OPENER",
    officialDeadlineMin: null,
    windowOpenMin: 90,
    windowCloseMin: 2,
    lastCallMin: 15,
    minConfirmScans: 2,
    minConfirmGapMs: 4 * 60000,
    maxSpreadLine: 0.04,
    maxSpreadProp: 0.04,
    shockFastTrackEdge: 0.070,
    shockMaxLeadMin: 180,
    clvTrackMin: 120,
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
    const gKey = m.game_key || m.gameKey || "";
    if (gKey) preGameKeys.add(gKey);
    const startMs = Number(m.start_ms ?? m.startMs ?? 0);
    if (!startMs) continue;
    const mins = (startMs - nowMs) / 60000;
    const pol = getLockPolicy(m.sport);
    const hotLead = Math.max(pol.windowOpenMin + 15, 40);
    if (mins > -5 && mins <= hotLead) return true;
  }
  // Only stay in 5m hot mode for HIGH confirmed-OUT shocks on games that are still PRE-TIP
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
      state: "LOCKED",
      shouldLock: false,
      lockReason: alreadyLockedReason,
      label: "LOCKED FOR RECORD",
      detail: `Locked via ${alreadyLockedReason.replace(/_/g, " ").toLowerCase()}`
    };
  }

  if (signal.isStarted) {
    return { state: "STARTED", shouldLock: false, lockReason: "", label: "IN PLAY", detail: "Game already started" };
  }

  const ask = Number(signal.pmAsk);
  if (!isFinite(ask) || ask <= 0.02 || ask >= 0.98) {
    return { state: "NO_PRICE", shouldLock: false, lockReason: "", label: "NO ASK", detail: "Waiting for Polymarket US ask" };
  }

  const edge = calcNetEdge(signal.modelProb, ask, theta);
  const tier = classifyEdgeTier(edge).tier;

  if (tier === "PASS") {
    return { state: "PASS", shouldLock: false, lockReason: "", label: "PASS", detail: "Below +1.5% fee-adjusted edge" };
  }

  // Strict Live-BBO Spread Guardrail: never lock unverified fallback quotes (pmSpread == null) or wide books
  const maxSp = signal.marketCat === "PROP" ? pol.maxSpreadProp : pol.maxSpreadLine;
  const spreadVal = signal.pmSpread != null ? Number(signal.pmSpread) : NaN;
  if (!isFinite(spreadVal)) {
    return {
      state: "UNVERIFIED_BOOK",
      shouldLock: false,
      lockReason: "",
      label: "AWAITING LIVE BBO",
      detail: "Holding lock until live Polymarket US bid/ask spread is verified"
    };
  }
  if (spreadVal > maxSp) {
    return {
      state: "WIDE_BOOK",
      shouldLock: false,
      lockReason: "",
      label: "WIDE BOOK · HOLD",
      detail: `Spread ${(spreadVal * 100).toFixed(1)}¢ exceeds ${(maxSp * 100).toFixed(0)}¢ lock cap`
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

  // 1) Confirmed-OUT Shock Fast-Track (requires verified tight BBO <= 4c + 2-scan persistence unless >= 9.5%)
  const shockFastEligible =
    hasOutShock &&
    edge >= pol.shockFastTrackEdge &&
    minsToTip <= pol.shockMaxLeadMin &&
    spreadVal <= 0.04;

  if (shockFastEligible) {
    if (streak >= 2 || edge >= 0.095) {
      return {
        state: "LOCKED",
        shouldLock: true,
        lockReason: "SHOCK_FAST_TRACK",
        label: "LOCKED · SHOCK",
        detail: "Confirmed OUT injury shock fast-track"
      };
    }
    return {
      state: "CONFIRMING",
      shouldLock: false,
      lockReason: "",
      label: `CONFIRMING SHOCK (${streak}/2)`,
      detail: "Verifying shock edge holds across consecutive 5m scans"
    };
  }

  // 2) Hybrid Early Opener Lock (CFB only)
  if (pol.mode === "HYBRID_AVAILABILITY" && !inPrimaryWindow && minsToTip <= pol.earlyWindowOpenMin && edge >= pol.earlyMinEdge) {
    if (streak >= pol.minConfirmScans) {
      return {
        state: "LOCKED",
        shouldLock: true,
        lockReason: "EARLY_PERSIST",
        label: "LOCKED · EARLY",
        detail: `Held >=+${(pol.earlyMinEdge * 100).toFixed(0)}% across ${streak} scans`
      };
    }
    return {
      state: "CONFIRMING",
      shouldLock: false,
      lockReason: "",
      label: `CONFIRMING (${streak}/${pol.minConfirmScans})`,
      detail: "Verifying early opener edge persists"
    };
  }

  // 3) Primary Sport Lock Window
  if (inPrimaryWindow) {
    if (streak >= pol.minConfirmScans || inLastCall) {
      const reason = inLastCall && streak < pol.minConfirmScans
        ? "LAST_CALL"
        : (pol.mode === "SOFT_OPENER" ? "OPENER_PERSIST" : "LINEUP_WINDOW");
      return {
        state: "LOCKED",
        shouldLock: true,
        lockReason: reason,
        label: "LOCKED FOR RECORD",
        detail: reason === "LINEUP_WINDOW"
          ? `Confirmed post-deadline (${pol.windowLabel})`
          : (reason === "LAST_CALL" ? "Final pre-tip lock" : `Persisted ${streak} consecutive scans`)
      };
    }
    return {
      state: "CONFIRMING",
      shouldLock: false,
      lockReason: "",
      label: `CONFIRMING (${streak}/${pol.minConfirmScans})`,
      detail: `Inside ${pol.windowLabel} — waiting for 2nd timed scan`
    };
  }

  // 4) Pre-Window Watch State
  const minsUntilOpen = Math.max(1, Math.round(minsToTip - pol.windowOpenMin));
  const waitText = minsUntilOpen >= 60
    ? `${Math.floor(minsUntilOpen / 60)}h ${minsUntilOpen % 60}m`
    : `${minsUntilOpen}m`;

  return {
    state: "WATCHING",
    shouldLock: false,
    lockReason: "",
    label: `WATCHING · LOCKS T-${pol.windowOpenMin}m`,
    detail: `Opens in ~${waitText} (${pol.windowLabel})`
  };
}

export async function runUniversalLockEngine(db, { dateIso, signals, shocks, genNum, nowMs, kvGetJson, kvSetJson }) {
  const prevWatchRaw = await kvGetJson(db, "SIGNAL_WATCH", { dateIso, items: {} });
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
    const hasValidAsk = !s.isStarted && isFinite(ask) && ask > 0.02 && ask < 0.98;
    const pol = getLockPolicy(s.sport);
    const minsToTip = s.startMs ? ((Number(s.startMs) - nowMs) / 60000) : 999;

    const maxSp = s.marketCat === "PROP" ? pol.maxSpreadProp : pol.maxSpreadLine;
    const spreadVal = s.pmSpread != null ? Number(s.pmSpread) : NaN;
    const spreadVerifiedOk = isFinite(spreadVal) && spreadVal <= maxSp;
    const isCandidate = hasValidAsk && s.tier !== "PASS" && spreadVerifiedOk && minsToTip > pol.windowCloseMin;

    let watchEntry = null;
    if (isCandidate) {
      const prev = prevItems[s.sigKey];
      const elapsed = prev ? (nowMs - Number(prev.lastSeenMs || 0)) : Infinity;
      if (prev && elapsed <= 35 * 60000) {
        // Require >= 4 minutes between scans to increment streak (prevents double-click Sync Now spoofing)
        const canIncrement = elapsed >= (pol.minConfirmGapMs || 240000);
        watchEntry = {
          streak: canIncrement ? Math.min(20, Number(prev.streak || 0) + 1) : Number(prev.streak || 1),
          firstSeenMs: Number(prev.firstSeenMs || nowMs),
          lastSeenMs: canIncrement ? nowMs : Number(prev.lastSeenMs || nowMs),
          lastAsk: ask,
          lastEdge: r4(s.baseEdge)
        };
      } else {
        watchEntry = {
          streak: 1,
          firstSeenMs: nowMs,
          lastSeenMs: nowMs,
          lastAsk: ask,
          lastEdge: r4(s.baseEdge)
        };
      }
      nextItems[s.sigKey] = watchEntry;
    }

    const decision = evaluateSignalLock(s, {
      nowMs,
      watchEntry,
      alreadyLockedReason: lockedMap.get(recKey) || "",
      hasOutShock: hasConfirmedOutShock(s, shocksByGame),
      theta: DEFAULT_THETA
    });

    if (decision.shouldLock && hasValidAsk) {
      stmts.push(db.prepare(
        `INSERT OR IGNORE INTO public_record (
          rec_key, date_iso, sport, market_cat, market_type, espn_id, pm_slug,
          matchup, pick_label, player_name, stat_type, side, line_val,
          tier_at_lock, model_prob, entry_ask, close_ask, net_edge_at_lock,
          features_json, generation_num, result, final_score, start_ms, locked_at, lock_reason
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Pending', '', ?, ?, ?)`
      ).bind(
        recKey, dateIso, s.sport, s.marketCat, s.marketType, s.espnId || "", s.pmSlug || "",
        s.matchup, s.pickLabel, s.playerName || "", s.statType || "", s.side || "",
        isFinite(Number(s.lineVal)) ? Number(s.lineVal) : null,
        s.tier, Number(s.modelProb), ask, ask, Number(s.baseEdge),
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

  await kvSetJson(db, "SIGNAL_WATCH", { dateIso, updatedAt: nowMs, items: nextItems });
  return { newlyLocked, clvUpdated, watchingCount: Object.keys(nextItems).length };
}
