/**
 * src/lockEngine.js - Universal 6-Sport Adaptive Lock-In Engine (v3.1)
 * Applies to ALL models (NBA, NFL, NHL, CFB, MCBB, TENNIS).
 *
 * Instead of an arbitrary single timer or locking hours too early:
 *  1) Respects each league's real official lineup/inactive/warmup deadline.
 *  2) Enforces market liquidity quality (max bid-ask spread check).
 *  3) Requires 2 consecutive scan confirmations (anti-glitch persistence) unless in Last-Call.
 *  4) Supports Confirmed-OUT Shock Fast-Track for massive (>= +6.0%) mispricings.
 *  5) Drives Adaptive Cron Cadence: 5-minute hot-window polling near tip-off, 15-minute idle polling.
 */

import { DEFAULT_THETA, calcNetEdge, classifyEdgeTier, r4 } from "./math.js";

export const LOCK_POLICIES = {
  NBA: {
    sport: "NBA",
    mode: "LINEUP_GATED",
    officialDeadlineMin: 30, // NBA requires starting lineups 30m before tip-off
    windowOpenMin: 26,       // Open lock 4m after lineup submission so feeds propagate
    windowCloseMin: 2,
    lastCallMin: 11,         // Final 11m: lock on first valid scan so no game is missed
    minConfirmScans: 2,
    maxSpreadLine: 0.05,
    maxSpreadProp: 0.06,
    shockFastTrackEdge: 0.060, // MENTAL+ edge on confirmed OUT shock can fast-track
    shockMaxLeadMin: 240,
    clvTrackMin: 120,
    windowLabel: "T-26m (post-lineups)"
  },
  NFL: {
    sport: "NFL",
    mode: "LINEUP_GATED",
    officialDeadlineMin: 90, // NFL inactive lists are released 90m before kickoff
    windowOpenMin: 82,       // Open lock 8m after inactives post
    windowCloseMin: 5,
    lastCallMin: 20,
    minConfirmScans: 2,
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
    officialDeadlineMin: 30, // NHL pregame warmups (~30m pre-start) confirm starting goalies
    windowOpenMin: 24,
    windowCloseMin: 2,
    lastCallMin: 10,
    minConfirmScans: 2,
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
    officialDeadlineMin: 90, // Final availability reports drop 90m before kickoff
    windowOpenMin: 80,
    windowCloseMin: 5,
    lastCallMin: 20,
    earlyWindowOpenMin: 240, // Allow early lock on soft openers if edge >= +5% persists
    earlyMinEdge: 0.050,
    minConfirmScans: 2,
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
    officialDeadlineMin: null, // Soft pregame openers sharpen toward tip-off
    windowOpenMin: 180,        // Up to 3h before tip once liquidity & persistence confirm
    windowCloseMin: 3,
    lastCallMin: 20,
    minConfirmScans: 2,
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
    officialDeadlineMin: null, // Rolling court start times
    windowOpenMin: 90,
    windowCloseMin: 2,
    lastCallMin: 15,
    minConfirmScans: 2,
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

/**
 * Determines whether the 5-minute cron should run immediately (Hot Window)
 * or defer to the 15-minute idle cadence to save API calls when games are hours away.
 */
export function isHotWindowActive(matchups, shocks, nowMs = Date.now()) {
  for (const m of (matchups || [])) {
    if (m.status && m.status !== "pre") continue;
    const startMs = Number(m.start_ms ?? m.startMs ?? 0);
    if (!startMs) continue;
    const mins = (startMs - nowMs) / 60000;
    const pol = getLockPolicy(m.sport);
    // Hot window starts 15m before lock window opens (to build scan #1 before window) and runs to tip-off
    const hotLead = Math.max(pol.windowOpenMin + 15, 40);
    if (mins > -5 && mins <= hotLead) return true;
  }
  // Also stay on 5-minute polling whenever a HIGH-severity confirmed OUT shock is active pre-tip
  for (const sh of (shocks || [])) {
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

/**
 * Evaluates a single signal against its sport's Lock Policy, spread guardrail, and persistence streak.
 * Pure function — used both by the Worker locking loop and the API board status projector.
 */
export function evaluateSignalLock(signal, { nowMs, watchEntry, alreadyLockedReason, hasOutShock }) {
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

  const edge = isFinite(Number(signal.baseEdge))
    ? Number(signal.baseEdge)
    : calcNetEdge(signal.modelProb, ask, DEFAULT_THETA);
  const tier = classifyEdgeTier(edge).tier;

  if (tier === "PASS") {
    return { state: "PASS", shouldLock: false, lockReason: "", label: "PASS", detail: "Below +1.5% fee-adjusted edge" };
  }

  // Spread / liquidity guardrail (prevents locking fake edges on wide ghost books)
  const maxSp = signal.marketCat === "PROP" ? pol.maxSpreadProp : pol.maxSpreadLine;
  if (signal.pmSpread != null && isFinite(Number(signal.pmSpread)) && Number(signal.pmSpread) > maxSp) {
    return {
      state: "WIDE_BOOK",
      shouldLock: false,
      lockReason: "",
      label: "WIDE BOOK · HOLD",
      detail: `Spread ${(Number(signal.pmSpread) * 100).toFixed(1)}¢ exceeds ${(maxSp * 100).toFixed(0)}¢ lock cap`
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

  // 1) Confirmed-OUT Shock Fast-Track (captures massive stale lines before market finishes repricing)
  const shockFastEligible =
    hasOutShock &&
    edge >= pol.shockFastTrackEdge &&
    minsToTip <= pol.shockMaxLeadMin &&
    (signal.pmSpread == null || Number(signal.pmSpread) <= 0.04);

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
      detail: "Verifying shock edge holds on next 5m scan"
    };
  }

  // 2) Hybrid Early Opener Lock (CFB only: strong +5% edge persisting before final availability report)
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
      detail: `Inside ${pol.windowLabel} — waiting for 2nd consecutive scan`
    };
  }

  // 4) Pre-Window Watch State (Displayed live on Board, NOT prematurely locked into Public Record)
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

/**
 * Updates persistence streaks, locks qualified signals into public_record,
 * and continuously tracks pre-tip closing ask (CLV) for all pending locked picks.
 */
export async function runUniversalLockEngine(db, { dateIso, signals, shocks, genNum, nowMs, kvGetJson, kvSetJson }) {
  const prevWatchRaw = await kvGetJson(db, "SIGNAL_WATCH", { dateIso, items: {} });
  const prevItems = (prevWatchRaw && prevWatchRaw.dateIso === dateIso && prevWatchRaw.items) ? prevWatchRaw.items : {};

  // Fetch already-locked keys for today so we never re-lock or overwrite entry_ask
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

    // Maintain persistence streak only for valid actionable edges passing spread checks
    const maxSp = s.marketCat === "PROP" ? pol.maxSpreadProp : pol.maxSpreadLine;
    const spreadOk = s.pmSpread == null || !isFinite(Number(s.pmSpread)) || Number(s.pmSpread) <= maxSp;
    const isCandidate = hasValidAsk && s.tier !== "PASS" && spreadOk && minsToTip > pol.windowCloseMin;

    let watchEntry = null;
    if (isCandidate) {
      const prev = prevItems[s.sigKey];
      // Increment streak if previously seen within the last 35 minutes
      const contiguous = prev && (nowMs - Number(prev.lastSeenMs || 0)) <= 35 * 60000;
      watchEntry = {
        streak: contiguous ? Math.min(20, Number(prev.streak || 0) + 1) : 1,
        firstSeenMs: contiguous ? Number(prev.firstSeenMs || nowMs) : nowMs,
        lastSeenMs: nowMs,
        lastAsk: ask,
        lastEdge: r4(s.baseEdge)
      };
      nextItems[s.sigKey] = watchEntry;
    }

    const decision = evaluateSignalLock(s, {
      nowMs,
      watchEntry,
      alreadyLockedReason: lockedMap.get(recKey) || "",
      hasOutShock: hasConfirmedOutShock(s, shocksByGame)
    });

    if (decision.shouldLock && hasValidAsk) {
      stmts.push(db.prepare(
        `INSERT OR IGNORE INTO public_record (
          rec_key, date_iso, sport, market_cat, market_type, espn_id, pm_slug,
          matchup, pick_label, line_val, tier_at_lock, model_prob, entry_ask, close_ask,
          net_edge_at_lock, features_json, generation_num, result, final_score,
          start_ms, locked_at, lock_reason
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Pending', '', ?, ?, ?)`
      ).bind(
        recKey, dateIso, s.sport, s.marketCat, s.marketType, s.espnId || "", s.pmSlug || "",
        s.matchup, s.pickLabel, isFinite(Number(s.lineVal)) ? Number(s.lineVal) : null,
        s.tier, Number(s.modelProb), ask, ask,
        Number(s.baseEdge), JSON.stringify(s.featureVec || {}), genNum,
        Number(s.startMs || 0), nowMs, decision.lockReason
      ));
      lockedMap.set(recKey, decision.lockReason);
      newlyLocked++;
    }

    // Continuous pre-tip CLV tracking for already-locked picks right up to T-1m
    if (lockedMap.has(recKey) && hasValidAsk && minsToTip > 0.5 && minsToTip <= pol.clvTrackMin) {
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
