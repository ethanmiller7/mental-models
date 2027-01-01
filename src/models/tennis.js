/**
 * src/models/tennis.js - Model #6: Tennis Engine (V4.0 — ATP & WTA Singles ML Only)
 * - Strictly Match Winner (ML) Only. Zero spreads, totals, or props.
 * - Scans today + tomorrow CST across BOTH ATP and WTA ESPN scoreboards (captures Australian/European
 *   overnight sessions cleanly) and matches Polymarket US `atp` + `wta` leagues.
 * - Powered by free GitHub Actions Surface Elo Quant Brain (`public/data/tennis_brain.json`):
 *   blends 60% Overall Elo + 40% Surface Elo (Hard/Clay/Grass), converts Best-of-3 to exact Best-of-5
 *   Markov probability on ATP Grand Slams, syncs projected set scores (`Proj Sinner 2–0`), and logs
 *   unbiased full-slate `training_games` for self-learning.
 */

import {
  DEFAULT_THETA, buildProjectedScore, clampP, classifySignalFull, formatCstTime,
  isPreGame, nextYmd, norm, playerMatch, r2, r3, r4, shrinkTowardMarket,
  tennisBestOf5Prob
} from "../math.js";
import { fetchPolymarketTennis, matchTennisMarketToMatch, resolveTennisSideIsHome } from "../polymarket.js";
import { buildTennisBroadcastNuggets } from "../nuggets.js";

const ESPN_TENNIS = "https://site.api.espn.com/apis/site/v2/sports/tennis";

async function fetchJsonSafe(url, budget) {
  if (budget && budget.take(1) < 1) return null;
  try {
    const r = await fetch(url, { headers: { "Accept": "application/json", "User-Agent": "MentalModels/4.0" } });
    if (!r.ok) return null;
    return await r.json();
  } catch {
    return null;
  }
}

function detectSurface(eventName, venueText = "") {
  const b = `${eventName || ""} ${venueText || ""}`.toLowerCase();
  if (/french open|roland garros|monte[- ]?carlo|madrid|rome|barcelona|stuttgart|charleston|hamburg|munich|geneva|lyon|rio|buenos aires|santiago|bastad|gstaad|kitzbuhel|umag|clay/.test(b)) return "clay";
  if (/wimbledon|queen|halle|eastbourne|mallorca|berlin|bad homburg|nottingham|hertogenbosch|newport|grass/.test(b)) return "grass";
  return "hard";
}

function isGrandSlam(eventName) {
  return /australian open|french open|roland garros|wimbledon|us open|u\.s\. open/i.test(String(eventName || ""));
}

function isSoftTennisEvent(eventName) {
  return !isGrandSlam(eventName) && !/indian wells|miami open|monte[- ]?carlo|madrid|rome|canada|cincinnati|shanghai|paris|finals|beijing|wuhan|doha|dubai/i.test(String(eventName || ""));
}

function isTourProSinglesLabel(label, tour) {
  const s = String(label || "").toLowerCase().trim();
  if (!s) return true;
  if (/double|mixed|boy|girl|junior|wheelchair|quad|legend|senior|invitational|exhibition/.test(s)) return false;
  const hasWomen = /\bwomen(?:'?s)?\b|womens|ladies|wta/.test(s);
  const hasMen = /\bmen(?:'?s)?\b|mens|atp/.test(s) && !hasWomen;
  const t = String(tour || "").toLowerCase();
  if (t === "atp" && hasWomen) return false;
  if (t === "wta" && hasMen) return false;
  return s.includes("single") || hasMen || hasWomen;
}

function extractSinglesComps(ev, tour) {
  const comps = [];
  if (Array.isArray(ev?.groupings) && ev.groupings.length) {
    for (const grp of ev.groupings) {
      const gobj = grp?.grouping || {};
      const glabel = `${gobj.displayName || ""} ${gobj.slug || ""}`.trim();
      if (!isTourProSinglesLabel(glabel, tour)) continue;
      for (const c of (grp.competitions || [])) {
        const tp = `${c?.type?.text || ""} ${c?.type?.slug || ""}`.trim();
        if (tp && !isTourProSinglesLabel(tp, tour)) continue;
        comps.push(c);
      }
    }
  } else {
    for (const c of (ev?.competitions || [])) {
      const tp = `${c?.type?.text || ""} ${c?.type?.abbreviation || ""} ${c?.type?.slug || ""}`.trim();
      if (tp && !isTourProSinglesLabel(tp, tour)) continue;
      comps.push(c);
    }
  }
  return comps;
}

function lookupTennisPlayer(pool, displayName) {
  if (!pool) return null;
  const k = norm(String(displayName || "").replace(/-/g, " "));
  if (pool[k]) return pool[k];
  for (const [pk, rec] of Object.entries(pool)) {
    if (playerMatch(pk, k)) return rec;
  }
  return null;
}

function marketFairMid(askSide, askOpp) {
  if (!isFinite(askSide) || !isFinite(askOpp) || askSide <= 0.01 || askOpp <= 0.01) return NaN;
  const sum = askSide + askOpp;
  if (sum < 0.985 || sum > 1.20) return NaN;
  return r4(askSide / sum);
}

function playerLastTag(name) {
  const p = String(name || "").trim().split(/\s+/);
  return (p[p.length - 1] || "PLY").toUpperCase().slice(0, 6);
}

export async function runTennisModel(db, dateIso, ymd, prevDateYmd, weights, budget, brainAsset = null, catCalMap = {}) {
  const nowMs = Date.now();
  const hasBrain = Boolean(brainAsset && ((brainAsset.atp && Object.keys(brainAsset.atp).length >= 30) || (brainAsset.wta && Object.keys(brainAsset.wta).length >= 30)));
  const atpPool = hasBrain ? (brainAsset.atp || {}) : {};
  const wtaPool = hasBrain ? (brainAsset.wta || {}) : {};

  const tmrYmd = nextYmd(ymd);
  const [atpToday, atpTmr, wtaToday, wtaTmr] = await Promise.all([
    fetchJsonSafe(`${ESPN_TENNIS}/atp/scoreboard?dates=${ymd}`, budget),
    fetchJsonSafe(`${ESPN_TENNIS}/atp/scoreboard?dates=${tmrYmd}`, budget),
    fetchJsonSafe(`${ESPN_TENNIS}/wta/scoreboard?dates=${ymd}`, budget),
    fetchJsonSafe(`${ESPN_TENNIS}/wta/scoreboard?dates=${tmrYmd}`, budget)
  ]);

  const rawMatches = [];
  const seenCompIds = new Set();
  let skippedLiveOrFinal = 0;

  const ingestBoard = (sb, tour) => {
    for (const ev of (sb?.events || [])) {
      const evName = String(ev.name || ev.shortName || `${tour} Tour`);
      const venue = String(ev.venue?.fullName || "");
      const surface = detectSurface(evName, venue);
      const bestOf = (tour === "ATP" && isGrandSlam(evName)) ? 5 : 3;

      for (const comp of extractSinglesComps(ev, tour)) {
        const cid = String(comp.id || "");
        if (cid && seenCompIds.has(cid)) continue;
        const stType = String(comp.status?.type?.state || "pre").toLowerCase();
        const startMs = Date.parse(comp.date || comp.startDate || ev.date || "") || 0;
        if (!isPreGame(startMs, stType, nowMs)) {
          skippedLiveOrFinal++;
          continue;
        }
        if (startMs && (startMs - nowMs) > 30 * 3600000) continue;

        const cs = comp.competitors || [];
        if (cs.length !== 2) continue;
        const a0 = cs[0]?.athlete || {};
        const a1 = cs[1]?.athlete || {};
        const pAway = String(a0.displayName || a0.fullName || "").trim();
        const pHome = String(a1.displayName || a1.fullName || "").trim();
        if (!pAway || !pHome || pAway.toUpperCase() === "TBD" || pHome.toUpperCase() === "TBD" || pAway.includes("/") || pHome.includes("/")) continue;

        if (cid) seenCompIds.add(cid);
        rawMatches.push({
          espnId: cid || `${tour}_${norm(pAway)}_${norm(pHome)}`,
          tour, eventName: evName, venue, surface, bestOf, startMs, status: stType,
          awayTeam: pAway, homeTeam: pHome,
          awayLogo: String(a0.flag?.href || ""), homeLogo: String(a1.flag?.href || ""),
          awaySeed: cs[0]?.curatedRank?.current || 0, homeSeed: cs[1]?.curatedRank?.current || 0
        });
      }
    }
  };

  ingestBoard(atpToday, "ATP");
  ingestBoard(atpTmr, "ATP");
  ingestBoard(wtaToday, "WTA");
  ingestBoard(wtaTmr, "WTA");

  if (!rawMatches.length) {
    return {
      matchups: [], signals: [], shocks: [], trainingGames: [],
      pmSummary: `TENNIS: 0 upcoming singles matches · ${hasBrain ? `brain:${brainAsset.gamesAnalyzed}g/${brainAsset.playerCount}p` : "no brain yet"}${skippedLiveOrFinal ? ` · ${skippedLiveOrFinal} live/final hidden` : ""}`,
      maintenance: false
    };
  }

  const pmRes = await fetchPolymarketTennis(budget, rawMatches);
  const pmMarkets = pmRes.markets || [];

  const matchups = [];
  const signals = [];
  const shocks = [];
  const trainingGames = [];
  const calMl = catCalMap["TENNIS|GAME_LINE|ML"] || null;

  const wElo = weights.w_net_rating ?? 1.00;
  const wSurf = weights.w_home_court ?? 0.40;
  const wForm = weights.w_recent_form ?? 25.0;

  for (const m of rawMatches) {
    const pmMl = pmMarkets.find((pm) => pm.kind === "ml" && matchTennisMarketToMatch(pm, m.awayTeam, m.homeTeam, m.startMs));
    if (!pmMl) continue;

    const pool = m.tour === "WTA" ? wtaPool : atpPool;
    const profA = lookupTennisPlayer(pool, m.awayTeam);
    const profH = lookupTennisPlayer(pool, m.homeTeam);
    if (hasBrain && (!profA || !profH)) continue;

    const surfKey = m.surface === "clay" ? "clayElo" : (m.surface === "grass" ? "grassElo" : "hardElo");
    const aOv = profA ? Number(profA.elo) : 1500;
    const hOv = profH ? Number(profH.elo) : 1500;
    const aSf = profA ? Number(profA[surfKey] ?? aOv) : aOv;
    const hSf = profH ? Number(profH[surfKey] ?? hOv) : hOv;

    const surfBlend = Math.max(0.15, Math.min(0.65, wSurf));
    const aEff = ((1 - surfBlend) * aOv) + (surfBlend * aSf);
    const hEff = ((1 - surfBlend) * hOv) + (surfBlend * hSf);

    const formDiff = r3((profH?.l10Pct ?? 0.5) - (profA?.l10Pct ?? 0.5));
    const eloDiff = r2(((hEff - aEff) * wElo) + (formDiff * wForm));

    const pBo3Home = clampP(1 / (1 + Math.pow(10, -eloDiff / 400)), 0.03, 0.97);
    const rawHomeWin = m.bestOf === 5 ? tennisBestOf5Prob(pBo3Home) : r4(pBo3Home);
    const rawAwayWin = r4(1 - rawHomeWin);

    const o0IsHome = resolveTennisSideIsHome(pmMl, m.homeTeam, m.awayTeam);
    if (o0IsHome === null) continue;

    const mlHomeAsk = o0IsHome ? pmMl.ask0 : pmMl.ask1;
    const mlAwayAsk = o0IsHome ? pmMl.ask1 : pmMl.ask0;
    const fairHomeMl = marketFairMid(mlHomeAsk, mlAwayAsk);

    const shrinkH = shrinkTowardMarket(rawHomeWin, fairHomeMl, {
      bboSpread: pmMl.bboSpread,
      hasConfirmedOutShock: false,
      marketCat: "GAME_LINE",
      catCal: calMl,
      isSoftMarket: isSoftTennisEvent(m.eventName)
    });
    const calHomeWin = shrinkH.prob;
    const calAwayWin = r4(1 - calHomeWin);

    const awayAbbr = playerLastTag(m.awayTeam);
    const homeAbbr = playerLastTag(m.homeTeam);
    const timeStr = formatCstTime(m.startMs);
    const matchupStr = `${m.awayTeam} vs ${m.homeTeam}`;
    const gameKey = `TENNIS|${dateIso}|${m.espnId}`;

    const projScore = buildProjectedScore("TENNIS", {
      awayAbbr, homeAbbr, awayTeam: m.awayTeam, homeTeam: m.homeTeam,
      calHomeWinProb: calHomeWin, bestOf: m.bestOf
    });

    const featureVec = {
      netDiff: r3((hEff - aEff) / 40.0),
      hca: r3((hSf - aSf) / 40.0),
      formDiff: r3(formDiff * 3.0),
      restDiff: 0,
      injDiff: 0
    };

    trainingGames.push({
      trainKey: `TENNIS|${dateIso}|${m.espnId}`,
      dateIso, sport: "TENNIS", espnId: m.espnId, matchup: matchupStr,
      homeTeam: m.homeTeam, awayTeam: m.awayTeam,
      rawHomeProb: r4(rawHomeWin), calHomeProb: r4(calHomeWin), projHomeMargin: projScore.margin,
      projAwayScore: projScore.away, projHomeScore: projScore.home, projTotal: projScore.total,
      pmHomeClose: isFinite(fairHomeMl) ? fairHomeMl : null, features: featureVec, startMs: m.startMs
    });

    const cH = classifySignalFull(calHomeWin, mlHomeAsk, DEFAULT_THETA);
    const cA = classifySignalFull(calAwayWin, mlAwayAsk, DEFAULT_THETA);
    let pickH = calHomeWin >= calAwayWin;
    if (cH.playable && !cA.playable) pickH = true;
    else if (cA.playable && !cH.playable) pickH = false;
    else if (cH.playable && cA.playable) pickH = cH.netEdge >= cA.netEdge;

    const cls = pickH ? cH : cA;
    const mlModelP = pickH ? calHomeWin : calAwayWin;
    const mlRawP = pickH ? rawHomeWin : rawAwayWin;
    const mlAsk = pickH ? mlHomeAsk : mlAwayAsk;
    const s = pickH ? 1 : -1;
    const surfLabel = m.surface.toUpperCase();

    signals.push({
      sigKey: `${gameKey}|ML`, gameKey, dateIso, sport: "TENNIS", espnId: m.espnId,
      marketCat: "GAME_LINE", marketType: "ML", matchup: matchupStr,
      awayTeam: m.awayTeam, homeTeam: m.homeTeam, awayLogo: m.awayLogo, homeLogo: m.homeLogo,
      pickLabel: `${pickH ? m.homeTeam : m.awayTeam} ML`,
      playerName: "", statType: "", lineVal: 0, side: pickH ? "home" : "away",
      pmSlug: pmMl.slug, rawModelProb: r4(mlRawP), modelProb: r4(mlModelP),
      pmAsk: isFinite(mlAsk) ? mlAsk : null, pmBid: pmMl.bid0, pmSpread: pmMl.bboSpread,
      baseEdge: cls.netEdge, expRoi: cls.expRoi, tier: cls.tier,
      signalCategory: cls.category, categoryLabel: cls.categoryLabel,
      projScore, vis: { tour: m.tour, surface: m.surface, bestOf: m.bestOf, homeRank: profH?.rank || 0, awayRank: profA?.rank || 0, homeElo: Math.round(hOv), awayElo: Math.round(aOv), homeHard: Math.round(profH?.hardElo ?? hOv), awayHard: Math.round(profA?.hardElo ?? aOv), homeClay: Math.round(profH?.clayElo ?? hOv), awayClay: Math.round(profA?.clayElo ?? aOv), homeGrass: Math.round(profH?.grassElo ?? hOv), awayGrass: Math.round(profA?.grassElo ?? aOv), homeL10: profH?.l10Pct ?? 0.5, awayL10: profA?.l10Pct ?? 0.5 },
      distType: "elo_tennis", projMu: r2(projScore.margin * s), projSigma: 4.0,
      factors: [
        { label: `${surfLabel} Surface Elo`, impactPts: r2(((hSf - aSf) / 25) * s), detail: `${m.homeTeam} ${Math.round(hSf)} vs ${m.awayTeam} ${Math.round(aSf)} (${m.tour})` },
        { label: "Overall Tour Elo", impactPts: r2(((hOv - aOv) / 25) * s), detail: `Rank #${profH?.rank || "—"} (${Math.round(hOv)}) vs #${profA?.rank || "—"} (${Math.round(aOv)})` },
        { label: "Recent 10-Match Form", impactPts: r2((formDiff * 4.0) * s), detail: `L10 ${Math.round((profH?.l10Pct ?? 0.5) * 100)}% vs ${Math.round((profA?.l10Pct ?? 0.5) * 100)}% · Best of ${m.bestOf}` },
        { label: "Market Anchor Guardrail", impactPts: r2((mlModelP - mlRawP) * 18), detail: `Blends ${Math.round(shrinkH.marketWeight * 100)}% PM-US prior (${shrinkH.catStatus || "LEARNING"})` }
      ],
      whatIf: { label: "Simulate fatigue / minor niggle on picked player (-65 Elo)", deltaMargin: -2.6, deltaProb: -0.075 },
      shockTag: `${m.tour} · ${surfLabel}${m.bestOf === 5 ? " · BO5" : ""}`,
      featureVec, startMs: m.startMs, timeStr, isStarted: false
    });

    matchups.push({
      gameKey, dateIso, sport: "TENNIS", espnId: m.espnId, startMs: m.startMs, timeStr, status: m.status,
      awayTeam: m.awayTeam, homeTeam: m.homeTeam, awayAbbr, homeAbbr,
      awayLogo: m.awayLogo, homeLogo: m.homeLogo,
      awayRecord: profA?.rank ? `#${profA.rank} ${m.tour}` : m.tour,
      homeRecord: profH?.rank ? `#${profH.rank} ${m.tour}` : m.tour,
      awayScore: null, homeScore: null,
      venue: `${m.eventName} (${surfLabel})`,
      pmEventSlug: pmMl.evSlug || "",
      meta: (() => {
        const awayLast10 = Array.isArray(profA?.last10) ? profA.last10 : [];
        const homeLast10 = Array.isArray(profH?.last10) ? profH.last10 : [];
        const nuggets = buildTennisBroadcastNuggets({
          awayTeam: m.awayTeam, homeTeam: m.homeTeam, tour: m.tour, surface: m.surface,
          bestOf: m.bestOf, eventName: m.eventName, awayRank: profA?.rank || 0, homeRank: profH?.rank || 0,
          awayElo: aOv, homeElo: hOv, awaySurfElo: aSf, homeSurfElo: hSf, awayLast10, homeLast10
        });
        return {
          projHomeMargin: r2(eloDiff / 50), projTotal: m.bestOf,
          projAwayScore: projScore.away, projHomeScore: projScore.home, projScore,
          tour: m.tour, surface: m.surface, bestOf: m.bestOf, shockCount: 0,
          awayLast10, homeLast10, nuggets
        };
      })()
    });
  }

  return {
    matchups, signals, shocks, trainingGames,
    pmSummary: `TENNIS: ${matchups.length} PM singles (${pmRes.summary}) · ${hasBrain ? `brain:${brainAsset.gamesAnalyzed}g/${brainAsset.playerCount}p` : "no brain yet"}${skippedLiveOrFinal ? ` · ${skippedLiveOrFinal} live/final hidden` : ""}`,
    maintenance: pmRes.maintenance
  };
}
