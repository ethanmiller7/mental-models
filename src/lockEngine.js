/**
 * src/lockEngine.js - Universal 6-Sport Adaptive Lock-In Engine (V4.4.1 Hardened)
 * Upgrades over V3.3:
 *  1) Tighter Pre-Start Lock Windows across all 6 sports (eliminates 3-6 hour early locks):
 *       NBA: T-20m (shock cap T-40m) · NHL: T-20m (shock cap T-40m)
 *       MCBB: T-30m · CFB: T-35m (removed 240m early opener)
 *       NFL: T-40m (shock cap T-60m) · TENNIS: T-25m
 *  2) Canonical Market-Slot Deduplication (`canonicalMarketSlot`):
 *       Strictly enforces MAX 1 lock per (game, marketType) for Game Lines (ML, Spread, Total)
 *       and MAX 1 lock per (game, player, statType) for Player Props!
 *       Prevents line-drift duplicates like locking both Under 162.5 and Under 163.5 on the same game.
 *  3) Clean CLV tracking: updates `close_ask` ONLY on exact `rec_key` matches so drifted lines
 *     never overwrite the closing price of an earlier locked line.
 */

import { DEFAULT_THETA, classifySignalFull, isPreGame, norm, r4 } from "./math.js";

export const LOCK_POLICIES = {
  NBA: {
    sport: "NBA", mode: "LINEUP_GATED",
    officialDeadlineMin: 30, windowOpenMin: 20, windowCloseMin: 2, lastCallMin: 8,
    minConfirmScans: 2, minConfirmGapMs: 4 * 60000,
    maxSpreadLine: 0.05, maxSpreadProp: 0.06,
    shockFastTrackEdge: 0.065, shockMaxLeadMin: 40, clvTrackMin: 45,
    windowLabel: "T-20m (post-lineups)"
  },
  NFL: {
    sport: "NFL", mode: "LINEUP_GATED",
    officialDeadlineMin: 90, windowOpenMin: 40, windowCloseMin: 4, lastCallMin: 15,
    minConfirmScans: 2, minConfirmGapMs: 4 * 60000,
    maxSpreadLine: 0.04, maxSpreadProp: 0.06,
    shockFastTrackEdge: 0.065, shockMaxLeadMin: 60, clvTrackMin: 90,
    windowLabel: "T-40m (post-inactives)"
  },
  NHL: {
    sport: "NHL", mode: "LINEUP_GATED",
    officialDeadlineMin: 30, windowOpenMin: 20, windowCloseMin: 2, lastCallMin: 8,
    minConfirmScans: 2, minConfirmGapMs: 4 * 60000,
    maxSpreadLine: 0.05, maxSpreadProp: 0.06,
    shockFastTrackEdge: 0.065, shockMaxLeadMin: 40, clvTrackMin: 45,
    windowLabel: "T-20m (post-warmups)"
  },
  CFB: {
    sport: "CFB", mode: "LINEUP_GATED",
    officialDeadlineMin: 90, windowOpenMin: 35, windowCloseMin: 4, lastCallMin: 12,
    minConfirmScans: 2, minConfirmGapMs: 4 * 60000,
    maxSpreadLine: 0.05, maxSpreadProp: 0.06,
    shockFastTrackEdge: 0.070, shockMaxLeadMin: 55, clvTrackMin: 60,
    windowLabel: "T-35m (pre-kickoff)"
  },
  MCBB: {
    sport: "MCBB", mode: "SOFT_OPENER",
    officialDeadlineMin: null, windowOpenMin: 30, windowCloseMin: 2, lastCallMin: 10,
    minConfirmScans: 2, minConfirmGapMs: 4 * 60000,
    maxSpreadLine: 0.05, maxSpreadProp: 0.06,
    shockFastTrackEdge: 0.075, shockMaxLeadMin: 40, clvTrackMin: 60,
    windowLabel: "T-30m (2-scan persist)"
  },
  TENNIS: {
    sport: "TENNIS", mode: "SOFT_OPENER",
    officialDeadlineMin: null, windowOpenMin: 25, windowCloseMin: 2, lastCallMin: 10,
    minConfirmScans: 2, minConfirmGapMs: 4 * 60000,
    maxSpreadLine: 0.04, maxSpreadProp: 0.04,
    shockFastTrackEdge: 0.075, shockMaxLeadMin: 35, clvTrackMin: 45,
    windowLabel: "T-25m (pre-walkon)"
  }
};

export function getLockPolicy(sport) {
  const sp = String(sport || "NBA").toUpperCase();
  return LOCK_POLICIES[sp] || LOCK_POLICIES.NBA;
}

/**
 * Builds the canonical deduplication slot for any signal OR `public_record` DB row.
 * Guarantees at most ONE lock per game per line type (ML / Spread / Total)
 * and at most ONE lock per player per stat (PTS / SOG / Pass Yds / etc.),
 * even if the Polymarket line drifts by 0.5–2 points before tip-off!
 */
export function canonicalMarketSlot(obj, fallbackDateIso = "") {
  const dateIso = String(obj?.dateIso || obj?.date_iso || fallbackDateIso || "");
  const sp = String(obj?.sport || "NBA").toUpperCase();
  const espnId = String(obj?.espnId || obj?.espn_id || "").trim();
  const gameId = espnId || norm(obj?.matchup || obj?.gameKey || "");
  const cat = String(obj?.marketCat || obj?.market_cat || "GAME_LINE").toUpperCase();

  if (cat === "PROP") {
    const pName = norm(obj?.playerName || obj?.player_name || "");
    const st = String(obj?.statType || obj?.stat_type || obj?.marketType || obj?.market_type || "PROP").trim().toUpperCase();
    return `${dateIso}|${sp}|${gameId}|PROP|${pName}|${st}`;
  }

  const mType = String(obj?.marketType || obj?.market_type || "ML").trim().toUpperCase();
  return `${dateIso}|${sp}|${gameId}|GAME_LINE|${mType}`;
}

export function isHotWindowActive(matchups, shocks, nowMs = Date.now()) {
  const outShockGames = new Set();
  for (const sh of (shocks || [])) {
    if (String(sh?.status || "").toUpperCase() === "OUT" && sh?.isFreshShock !== false && sh?.gameKey) {
      outShockGames.add(sh.gameKey);
    }
  }

  for (const m of (matchups || [])) {
    if (!isPreGame(m.startMs, m.status, nowMs)) continue;
    const startMs = Number(m.startMs || 0);
    if (!startMs) continue;
    const minsToTip = (startMs - nowMs) / 60000;
    const pol = getLockPolicy(m.sport);
    const hasOut = outShockGames.has(m.gameKey);
    // Wake up 12 minutes before windowOpenMin so the 5-minute cron always builds 2-scan streak cleanly
    const activeLead = Math.max(pol.windowOpenMin + 12, hasOut ? (pol.shockMaxLeadMin + 5) : 0);
    if (minsToTip <= activeLead && minsToTip > pol.windowCloseMin) {
      return true;
    }
  }
  return false;
}

export function evaluateSignalLock(signal, {
  nowMs = Date.now(),
  watchEntry = null,
  alreadyLockedReason = "",
  lockedSlotInfo = null,
  hasOutShock = false,
  theta = DEFAULT_THETA
} = {}) {
  const pol = getLockPolicy(signal?.sport);

  if (alreadyLockedReason) {
    return {
      state: "LOCKED", shouldLock: false, lockReason: alreadyLockedReason,
      label: "LOCKED FOR RECORD",
      detail: `Locked into public ledger (${alreadyLockedReason})`
    };
  }

  // Canonical slot already locked at a slightly different line (e.g. Under 162.5 locked -> block Under 163.5!)
  if (lockedSlotInfo) {
    const lockedLbl = lockedSlotInfo.pickLabel || "earlier line";
    const lineTag = lockedSlotInfo.lineVal != null && lockedSlotInfo.lineVal !== 0
      ? ` (${lockedSlotInfo.lineVal})`
      : "";
    const sigSide = String(signal?.side || "").toLowerCase();
    const lkdSide = String(lockedSlotInfo.side || "").toLowerCase();
    const sideMismatch = Boolean(sigSide && lkdSide && sigSide !== lkdSide);
    return {
      state: "LOCKED", shouldLock: false, lockReason: lockedSlotInfo.lockReason || "SLOT_LOCKED",
      label: `LOCKED${lineTag}`,
      detail: `Slot already locked at "${lockedLbl}" — duplicate line-drift lock prevented`,
      isSlotDuplicate: true,
      lockedLineVal: lockedSlotInfo.lineVal ?? null,
      lockSlotSideMismatch: sideMismatch
    };
  }

  if (signal?.isStarted || !isPreGame(signal?.startMs, "pre", nowMs)) {
    return { state: "STARTED", shouldLock: false, lockReason: "", label: "STARTED", detail: "Game already underway" };
  }

  const ask = signal?.pmAsk;
  if (ask == null || !isFinite(Number(ask)) || Number(ask) <= 0.01 || Number(ask) >= 0.99) {
    return { state: "NO_PRICE", shouldLock: false, lockReason: "", label: "AWAITING MARKET", detail: "No live Polymarket US ask" };
  }

  const cls = classifySignalFull(signal.modelProb, ask, theta);
  if (!cls.playable) {
    return { state: "PASS", shouldLock: false, lockReason: "", label: cls.categoryLabel, detail: "Below playable edge threshold" };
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
    return { state: "TOO_LATE", shouldLock: false, lockReason: "", label: "CLOSING", detail: "Inside start cutoff" };
  }

  const streak = Number(watchEntry?.streak || 0);
  const inLastCall = minsToTip <= pol.lastCallMin;
  const inPrimaryWindow = minsToTip <= pol.windowOpenMin && minsToTip > pol.windowCloseMin;

  // 1) Confirmed-OUT Shock Fast-Track (tightened to <= 40–60 min pre-start max!)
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

  // 2) Primary Tight Pre-Start Lock Window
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
          : (reason === "LAST_CALL" ? "Final pre-start lock" : `Persisted ${streak} consecutive scans`)
      };
    }
    return {
      state: "CONFIRMING", shouldLock: false, lockReason: "",
      label: `CONFIRMING (${streak}/${pol.minConfirmScans})`, detail: `Inside ${pol.windowLabel} — waiting for 2nd timed scan`
    };
  }

  // 3) Pre-Window Watch State
  const minsUntilOpen = Math.max(1, Math.round(minsToTip - pol.windowOpenMin));
  const waitText = minsUntilOpen >= 60 ? `${Math.floor(minsUntilOpen / 60)}h ${minsUntilOpen % 60}m` : `${minsUntilOpen}m`;
  return {
    state: "WATCHING", shouldLock: false, lockReason: "",
    label: `WATCHING · LOCKS T-${pol.windowOpenMin}m`,
    detail: `Opens in ~${waitText} (${pol.windowLabel})`
  };
}

async function sendLockAlertWebhook(webhookUrl, sport, sig, cls, lockReason) {
  if (!webhookUrl || !/^https:\/\//i.test(webhookUrl)) return;
  try {
    const pct = (v) => `${(Number(v) * 100).toFixed(1)}%`;
    const msg = `🔥 [${sport}] ${cls.tier} LOCKED: ${sig.pickLabel} (${sig.matchup}) | Model ${pct(sig.modelProb)} vs Ask ${pct(sig.pmAsk)} | Edge +${pct(cls.netEdge)} (${lockReason})`;
    if (/discord\.com\/api\/webhooks\//i.test(webhookUrl)) {
      await fetch(webhookUrl, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ content: msg })
      });
    } else {
      await fetch(webhookUrl, {
        method: "POST",
        headers: { "Title": `Mental Models · ${sport} ${cls.tier}`, "Priority": "high" },
        body: msg
      });
    }
  } catch {}
}

export async function runUniversalLockEngine(db, {
  sport = "NBA",
  dateIso,
  signals = [],
  shocks = [],
  genNum = 1,
  nowMs = Date.now(),
  kvGetJson,
  kvSetJson,
  alertWebhookUrl = ""
}) {
  const sp = String(sport || "NBA").toUpperCase();
  const pol = getLockPolicy(sp);
  const watchKey = `SIGNAL_WATCH_${sp}`;

  const [existingRes, watchBlob] = await Promise.all([
    db.prepare(
      `SELECT rec_key, lock_reason, sport, espn_id, matchup, market_cat, market_type,
              player_name, stat_type, side, line_val, pick_label
       FROM public_record WHERE date_iso = ? AND sport = ?`
    ).bind(dateIso, sp).all(),
    kvGetJson(db, watchKey, null)
  ]);

  const existingByRecKey = new Map();
  const lockedSlots = new Map();
  for (const r of (existingRes.results || [])) {
    existingByRecKey.set(r.rec_key, r.lock_reason || "LINEUP_WINDOW");
    const slot = canonicalMarketSlot(r, dateIso);
    if (!lockedSlots.has(slot)) {
      lockedSlots.set(slot, {
        recKey: r.rec_key,
        lockReason: r.lock_reason || "LINEUP_WINDOW",
        pickLabel: r.pick_label || "",
        side: r.side || "",
        lineVal: r.line_val != null ? Number(r.line_val) : null
      });
    }
  }

  const prevWatch = (watchBlob && watchBlob.dateIso === dateIso && watchBlob.items) ? watchBlob.items : {};
  const openPrices = (watchBlob && watchBlob.dateIso === dateIso && watchBlob.openPrices && typeof watchBlob.openPrices === "object")
    ? { ...watchBlob.openPrices }
    : {};
  const nextWatch = {};
  const alertsToSend = [];

  const outShockGames = new Set();
  for (const sh of (shocks || [])) {
    if (String(sh?.status || "").toUpperCase() === "OUT" && sh?.isFreshShock !== false && sh?.gameKey) {
      outShockGames.add(sh.gameKey);
    }
  }

  const stmts = [];
  let lockedNew = 0;
  let clvUpdates = 0;

  for (const s of (signals || [])) {
    if (!s || s.isStarted || !isPreGame(s.startMs, "pre", nowMs)) continue;
    const recKey = `${dateIso}|${s.sigKey}`;
    const slot = canonicalMarketSlot(s, dateIso);
    const ask = Number(s.pmAsk);
    const hasValidAsk = s.pmAsk != null && isFinite(ask) && ask > 0.01 && ask < 0.99;
    const openKey = s.pmSlug ? `${s.pmSlug}|${s.side || ""}` : s.sigKey;
    if (hasValidAsk && openPrices[openKey] == null) {
      openPrices[openKey] = r4(ask);
    }

    // 1) Closing-Line Value (CLV) tracking ONLY on exact rec_key match (never overwrite with a drifted line!)
    if (existingByRecKey.has(recKey)) {
      const startMs = Number(s.startMs || 0);
      const minsToTip = startMs ? ((startMs - nowMs) / 60000) : 999;
      if (hasValidAsk && minsToTip <= pol.clvTrackMin && minsToTip > 0) {
        stmts.push(
          db.prepare("UPDATE public_record SET close_ask = ? WHERE rec_key = ? AND result = 'Pending'")
            .bind(r4(ask), recKey)
        );
        clvUpdates++;
      }
      continue;
    }

    // 2) Update scan-persistence streak keyed by canonical slot (survives 0.5-pt pre-lock drift cleanly)
    const cls = classifySignalFull(s.modelProb, hasValidAsk ? ask : null, DEFAULT_THETA);
    const prev = prevWatch[slot] || prevWatch[s.sigKey] || null;
    let watchEntry = null;
    if (cls.playable) {
      if (prev && (nowMs - Number(prev.lastSeen || 0)) <= 45 * 60000) {
        const elapsed = nowMs - Number(prev.lastCounted || prev.firstSeen || 0);
        const bumped = elapsed >= pol.minConfirmGapMs;
        watchEntry = {
          streak: bumped ? Math.min(10, Number(prev.streak || 1) + 1) : Number(prev.streak || 1),
          firstSeen: Number(prev.firstSeen || nowMs),
          lastCounted: bumped ? nowMs : Number(prev.lastCounted || prev.firstSeen || nowMs),
          lastSeen: nowMs
        };
      } else {
        watchEntry = { streak: 1, firstSeen: nowMs, lastCounted: nowMs, lastSeen: nowMs };
      }
      nextWatch[slot] = watchEntry;
      nextWatch[s.sigKey] = watchEntry;
    }

    // 3) Evaluate lock eligibility with canonical slot dedup guard!
    const lInfo = evaluateSignalLock(s, {
      nowMs,
      watchEntry,
      alreadyLockedReason: "",
      lockedSlotInfo: lockedSlots.get(slot) || null,
      hasOutShock: outShockGames.has(s.gameKey),
      theta: DEFAULT_THETA
    });

    if (lInfo.shouldLock && hasValidAsk) {
      stmts.push(
        db.prepare(
          `INSERT OR IGNORE INTO public_record (
            rec_key, date_iso, sport, market_cat, market_type, espn_id, pm_slug,
            matchup, pick_label, player_name, stat_type, side, line_val,
            tier_at_lock, signal_category, model_prob, entry_ask, close_ask,
            net_edge_at_lock, features_json, generation_num, result, final_score,
            start_ms, locked_at, graded_at, lock_reason, proj_mu, proj_score
          ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Pending', '', ?, ?, NULL, ?, ?, ?)`
        ).bind(
          recKey, dateIso, sp, s.marketCat || "GAME_LINE", s.marketType || "ML",
          s.espnId || "", s.pmSlug || "", s.matchup || "", s.pickLabel || "",
          s.playerName || "", s.statType || "", s.side || "",
          s.lineVal != null && isFinite(Number(s.lineVal)) ? Number(s.lineVal) : null,
          cls.tier, cls.category, r4(s.modelProb), r4(ask), r4(ask),
          cls.netEdge, JSON.stringify(s.featureVec || {}), genNum,
          Number(s.startMs || 0), nowMs, lInfo.lockReason,
          s.projMu != null && isFinite(Number(s.projMu)) ? Number(s.projMu) : null,
          s.projScore?.display || (s.marketCat === "PROP" && s.projMu != null ? `Proj ${Number(s.projMu).toFixed(1)} ${s.statType || ""}`.trim() : "")
        )
      );
      // Immediately mark slot locked so even same-scan duplicates are impossible!
      existingByRecKey.set(recKey, lInfo.lockReason);
      lockedSlots.set(slot, {
        recKey,
        lockReason: lInfo.lockReason,
        pickLabel: s.pickLabel || "",
        side: s.side || "",
        lineVal: s.lineVal != null ? Number(s.lineVal) : null
      });
      if (alertWebhookUrl && (cls.tier === "ABSOLUTELY MENTAL" || lInfo.lockReason === "SHOCK_FAST_TRACK")) {
        alertsToSend.push({ sig: s, cls, lockReason: lInfo.lockReason });
      }
      lockedNew++;
    }
  }

  for (let i = 0; i < stmts.length; i += 40) {
    await db.batch(stmts.slice(i, i + 40));
  }
  // Cap openPrices map cleanly to <= 900 keys/sport/day to stay ultra-lean
  const opEntries = Object.entries(openPrices);
  const trimmedOpen = opEntries.length > 900 ? Object.fromEntries(opEntries.slice(-900)) : openPrices;
  await kvSetJson(db, watchKey, { dateIso, updatedAtMs: nowMs, items: nextWatch, openPrices: trimmedOpen });
  if (alertWebhookUrl && alertsToSend.length) {
    for (const a of alertsToSend.slice(0, 3)) {
      await sendLockAlertWebhook(alertWebhookUrl, sp, a.sig, a.cls, a.lockReason);
    }
  }

  return { lockedNew, clvUpdates, writesUsed: stmts.length + 1 };
}
