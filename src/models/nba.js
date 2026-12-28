/**
 * src/models/nba.js - Model #1: Bottom-Up NBA Engine (v3.0)
 */

import {
  DEFAULT_THETA, calcNetEdge, classifyEdgeTier, formatCstTime,
  negBinOverProb, norm, poissonOverProb, probOverNormal, probSpreadCover,
  r2, r3, r4, sgn, tokMatch
} from "../math.js";
import { fetchPolymarketNba, matchEventMarketToGame } from "../polymarket.js";

const ESPN_NBA = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba";
const ESPN_STANDINGS = "https://site.api.espn.com/apis/v2/sports/basketball/nba/standings";

function espnLogo(team) {
  if (!team) return "";
  let u = String(team.logo || (Array.isArray(team.logos) && team.logos[0]?.href) || "").trim();
  if (u.startsWith("//")) u = "https:" + u;
  else if (u.startsWith("http://")) u = "https://" + u.slice(7);
  if (/^https:\/\//i.test(u)) return u;
  const abbr = String(team.abbreviation || "").toLowerCase().replace(/[^a-z0-9]/g, "");
  return abbr ? `https://a.espncdn.com/i/teamlogos/nba/500/${abbr}.png` : "";
}

async function fetchJsonSafe(url, budget) {
  if (budget && budget.take(1) < 1) return null;
  try {
    const r = await fetch(url, { headers: { "Accept": "application/json", "User-Agent": "MentalModels/3.0" } });
    if (!r.ok) return null;
    return await r.json();
  } catch {
    return null;
  }
}

function parseStandingsMap(json) {
  const map = {};
  if (!json) return map;
  const walk = (node) => {
    if (!node || typeof node !== "object") return;
    if (Array.isArray(node.entries)) {
      for (const e of node.entries) {
        const tm = e.team;
        if (!tm) continue;
        const stats = {};
        for (const st of (e.stats || [])) {
          stats[st.name] = st.value != null ? Number(st.value) : st.displayValue;
          if (st.displayValue && !stats[`${st.name}_disp`]) stats[`${st.name}_disp`] = st.displayValue;
        }
        const ppg = Number(stats.avgPointsFor || 113.5);
        const oppg = Number(stats.avgPointsAgainst || 113.5);
        const diff = isFinite(Number(stats.differential)) ? Number(stats.differential) : (ppg - oppg);
        const wins = Number(stats.wins || 0), losses = Number(stats.losses || 0);
        const winPct = isFinite(Number(stats.winPercent)) ? Number(stats.winPercent) : (wins + losses ? wins / (wins + losses) : 0.5);

        let l10Pct = winPct;
        const l10Str = String(stats["Last Ten Games_disp"] || stats["lastTen_disp"] || "");
        const lm = l10Str.match(/^(\d+)-(\d+)/);
        if (lm && (Number(lm[1]) + Number(lm[2])) > 0) {
          l10Pct = Number(lm[1]) / (Number(lm[1]) + Number(lm[2]));
        }

        const rec = {
          id: String(tm.id || ""),
          name: tm.displayName || tm.name || "",
          abbr: String(tm.abbreviation || "").toUpperCase(),
          ppg: r2(ppg),
          oppg: r2(oppg),
          netRating: r2(diff),
          winPct: r3(winPct),
          l10Pct: r3(l10Pct),
          record: `${wins}-${losses}`,
          streak: String(stats.streak_disp || "")
        };
        map[rec.abbr] = rec;
        map[norm(rec.name)] = rec;
      }
    }
    if (Array.isArray(node.children)) node.children.forEach(walk);
  };
  walk(json);
  return map;
}

function parseInjuriesMap(json) {
  const byTeam = {};
  if (!json || !Array.isArray(json.injuries)) return byTeam;
  for (const grp of json.injuries) {
    const tName = norm(grp.displayName || grp.team?.displayName || "");
    const tAbbr = String(grp.team?.abbreviation || "").toUpperCase();
    const list = [];
    for (const item of (grp.injuries || [])) {
      const statusRaw = String(item.status || "").trim();
      const stLow = statusRaw.toLowerCase();
      if (!stLow.includes("out") && !stLow.includes("doubtful") && !stLow.includes("questionable") && !stLow.includes("day-to-day")) continue;
      const ath = item.athlete || {};
      const pName = String(ath.displayName || ath.fullName || "").trim();
      if (!pName) continue;
      list.push({
        playerName: pName,
        position: String(ath.position?.abbreviation || ""),
        status: stLow.includes("out") ? "OUT" : (stLow.includes("doubtful") ? "DOUBTFUL" : "QUESTIONABLE"),
        detail: String(item.shortComment || item.longComment || item.details?.type || statusRaw).slice(0, 140)
      });
    }
    if (tName) byTeam[tName] = list;
    if (tAbbr) byTeam[tAbbr] = list;
  }
  return byTeam;
}

function estimateInjuryImpact(inj, teamLeaders) {
  const pNorm = norm(inj.playerName);
  let pts = 0, reb = 0, ast = 0, isLeader = false;
  for (const ld of (teamLeaders || [])) {
    if (tokMatch(ld.name, pNorm)) {
      isLeader = true;
      if (ld.cat === "points") pts = Math.max(pts, ld.val);
      if (ld.cat === "rebounds") reb = Math.max(reb, ld.val);
      if (ld.cat === "assists") ast = Math.max(ast, ld.val);
    }
  }
  const fullImpact = isLeader
    ? Math.min(4.8, Math.max(2.1, (pts * 0.14) + (ast * 0.16) + (reb * 0.08)))
    : 1.15;

  const mult = inj.status === "OUT" ? 1.0 : (inj.status === "DOUBTFUL" ? 0.80 : 0.45);
  return {
    fullImpact: r2(fullImpact),
    expectedImpact: r2(fullImpact * mult),
    isStar: isLeader || fullImpact >= 2.2
  };
}

function extractLeadersFromComp(comp) {
  const out = [];
  for (const grp of (comp?.leaders || [])) {
    const cat = String(grp.name || "").toLowerCase();
    for (const l of (grp.leaders || [])) {
      const nm = l.athlete?.displayName || l.athlete?.shortName || "";
      const val = Number(l.value);
      if (nm && isFinite(val)) {
        out.push({
          name: nm,
          pos: l.athlete?.position?.abbreviation || "",
          cat: cat.includes("point") ? "points" : (cat.includes("rebound") ? "rebounds" : (cat.includes("assist") ? "assists" : cat)),
          val: r2(val)
        });
      }
    }
  }
  return out;
}

export async function runNbaModel(dateIso, ymd, prevDateYmd, weights, budget) {
  const [sbToday, sbPrev, standingsJson, injuriesJson, pmRes] = await Promise.all([
    fetchJsonSafe(`${ESPN_NBA}/scoreboard?dates=${ymd}`, budget),
    fetchJsonSafe(`${ESPN_NBA}/scoreboard?dates=${prevDateYmd}`, budget),
    fetchJsonSafe(ESPN_STANDINGS, budget),
    fetchJsonSafe(`${ESPN_NBA}/injuries`, budget),
    fetchPolymarketNba(budget)
  ]);

  const standings = parseStandingsMap(standingsJson);
  const injMap = parseInjuriesMap(injuriesJson);

  const b2bTeams = new Set();
  for (const ev of (sbPrev?.events || [])) {
    for (const c of (ev.competitions?.[0]?.competitors || [])) {
      const ab = String(c.team?.abbreviation || "").toUpperCase();
      if (ab) b2bTeams.add(ab);
    }
  }

  const events = sbToday?.events || [];
  const matchups = [];
  const signals = [];
  const shocks = [];
  const pmMarkets = pmRes.markets || [];

  for (const ev of events) {
    const comp = ev.competitions?.[0];
    if (!comp) continue;
    const awayC = comp.competitors?.find((c) => c.homeAway === "away");
    const homeC = comp.competitors?.find((c) => c.homeAway === "home");
    if (!awayC || !homeC) continue;

    const espnId = String(ev.id || "");
    const awayTeam = awayC.team?.displayName || awayC.team?.name || "Away";
    const homeTeam = homeC.team?.displayName || homeC.team?.name || "Home";
    const awayAbbr = String(awayC.team?.abbreviation || "").toUpperCase();
    const homeAbbr = String(homeC.team?.abbreviation || "").toUpperCase();
    const awayLogo = espnLogo(awayC.team);
    const homeLogo = espnLogo(homeC.team);
    const matchupStr = `${awayTeam} at ${homeTeam}`;
    const gameKey = `NBA|${dateIso}|${espnId || `${awayAbbr}_${homeAbbr}`}`;

    const startMs = Date.parse(ev.date || comp.date || "") || 0;
    const timeStr = formatCstTime(startMs);
    const stType = String(comp.status?.type?.state || ev.status?.type?.state || "pre").toLowerCase();
    const isStarted = stType === "in" || stType === "post";

    const aSt = standings[awayAbbr] || standings[norm(awayTeam)] || { ppg: 113.5, oppg: 113.5, netRating: 0, winPct: 0.5, l10Pct: 0.5, record: "" };
    const hSt = standings[homeAbbr] || standings[norm(homeTeam)] || { ppg: 113.5, oppg: 113.5, netRating: 0, winPct: 0.5, l10Pct: 0.5, record: "" };

    const awayRecord = awayC.records?.[0]?.summary || aSt.record || "";
    const homeRecord = homeC.records?.[0]?.summary || hSt.record || "";

    const aLeaders = extractLeadersFromComp(awayC);
    const hLeaders = extractLeadersFromComp(homeC);

    const aInjList = (injMap[awayAbbr] || injMap[norm(awayTeam)] || []);
    const hInjList = (injMap[homeAbbr] || injMap[norm(homeTeam)] || []);

    const gameShocks = [];

    const evalSideInjuries = (list, sideTeam, sideLogo, oppLogo, sideLeaders, isHome) => {
      let totalLoss = 0;
      const activeTopTeammates = sideLeaders
        .filter((ld) => !list.some((inj) => inj.status === "OUT" && tokMatch(ld.name, inj.playerName)))
        .slice(0, 2);

      for (const inj of list.slice(0, 6)) {
        const imp = estimateInjuryImpact(inj, sideLeaders);
        totalLoss += imp.expectedImpact;

        if ((imp.isStar || inj.status === "OUT" || inj.status === "DOUBTFUL") && imp.expectedImpact >= 0.9) {
          const mlDelta = r3((imp.expectedImpact / (weights.sigma_margin || 11.8)) * 0.36);
          const boosts = activeTopTeammates.map((tm) => ({
            player: tm.name,
            pos: tm.pos || "",
            boostLabel: tm.cat === "points"
              ? `+${r2(imp.expectedImpact * 1.15)} PTS · +${r2(imp.expectedImpact * 1.4)}% USG`
              : (tm.cat === "rebounds" ? `+${r2(imp.expectedImpact * 0.55)} REB` : `+${r2(imp.expectedImpact * 0.45)} AST`)
          }));
          gameShocks.push({
            shockKey: `${gameKey}|${norm(inj.playerName)}`,
            sport: "NBA",
            gameKey,
            matchup: matchupStr,
            team: sideTeam,
            teamLogo: sideLogo,
            oppLogo,
            playerName: inj.playerName,
            position: inj.position,
            status: inj.status,
            severity: imp.expectedImpact >= 2.3 ? "HIGH" : "MEDIUM",
            spreadDelta: isHome ? r2(-imp.expectedImpact) : r2(imp.expectedImpact),
            mlDelta: isHome ? -mlDelta : mlDelta,
            summary: `${inj.playerName} (${inj.status}) shifts ${sideTeam} by -${imp.expectedImpact} pts${inj.detail ? ` · ${inj.detail}` : ""}`,
            teammates: boosts,
            linkedSigKey: ""
          });
        }
      }
      return Math.min(7.5, totalLoss);
    };

    const awayInjLoss = evalSideInjuries(aInjList, awayTeam, awayLogo, homeLogo, aLeaders, false);
    const homeInjLoss = evalSideInjuries(hInjList, homeTeam, homeLogo, awayLogo, hLeaders, true);

    const netDiff = (hSt.netRating - aSt.netRating);
    const formDiff = ((hSt.l10Pct - aSt.l10Pct) * 8.0);
    const restDiff = (b2bTeams.has(awayAbbr) ? 1 : 0) - (b2bTeams.has(homeAbbr) ? 1 : 0);
    const injDiff = (awayInjLoss - homeInjLoss);

    const fNet = netDiff * (weights.w_net_rating ?? 1.0);
    const fHca = (weights.w_home_court ?? 2.4);
    const fForm = formDiff * (weights.w_recent_form ?? 0.35);
    const fRest = restDiff * (weights.w_rest_fatigue ?? 1.6);
    const fInj = injDiff * (weights.w_injury_shock ?? 1.0);

    const projHomeMargin = r2(fNet + fHca + fForm + fRest + fInj);
    const sigmaMargin = Number(weights.sigma_margin || 11.8);

    const rawHomePts = ((hSt.ppg + aSt.oppg) / 2) + (projHomeMargin / 2) - (homeInjLoss * 0.45);
    const rawAwayPts = ((aSt.ppg + hSt.oppg) / 2) - (projHomeMargin / 2) - (awayInjLoss * 0.45);
    const projTotal = r2(Math.max(192, Math.min(258, (rawHomePts + rawAwayPts) * (weights.w_total_pace ?? 1.0))));
    const sigmaTotal = Number(weights.sigma_total || 14.6);

    const pHomeWin = probSpreadCover(0, projHomeMargin, sigmaMargin);
    const pAwayWin = r4(1 - pHomeWin);

    const gamePm = pmMarkets.filter((pm) => pm.kind !== "prop" && matchEventMarketToGame(pm, awayTeam, homeTeam, awayAbbr, homeAbbr));
    const pmMl = gamePm.find((m) => m.kind === "ml");
    const pmSpreads = gamePm.filter((m) => m.kind === "spread");
    const pmTotals = gamePm.filter((m) => m.kind === "total");

    const espnOdds = comp.odds?.[0] || null;
    const espnOverUnder = espnOdds && isFinite(Number(espnOdds.overUnder)) ? Number(espnOdds.overUnder) : null;

    const featureVec = {
      netDiff: r3(netDiff),
      hca: 1,
      formDiff: r3(formDiff),
      restDiff,
      injDiff: r3(injDiff)
    };

    const buildGameFactors = (favorHome) => {
      const s = favorHome ? 1 : -1;
      return [
        { label: "Season Net Rating", impactPts: r2(fNet * s), detail: `${homeAbbr} ${sgn(hSt.netRating)} vs ${awayAbbr} ${sgn(aSt.netRating)}` },
        { label: "Home Court Advantage", impactPts: r2(fHca * s), detail: `${homeTeam} at home` },
        { label: "Recent 10-Game Form", impactPts: r2(fForm * s), detail: `L10 Win% ${Math.round(hSt.l10Pct * 100)}% vs ${Math.round(aSt.l10Pct * 100)}%` },
        { label: "Rest / Back-to-Back", impactPts: r2(fRest * s), detail: restDiff === 0 ? "Even rest" : (restDiff > 0 ? `${awayAbbr} on B2B` : `${homeAbbr} on B2B`) },
        { label: "Injury Shock Delta", impactPts: r2(fInj * s), detail: injDiff === 0 ? "No major disparity" : `Home -${homeInjLoss} / Away -${awayInjLoss} pts` }
      ];
    };

    const gameWhatIf = gameShocks.length
      ? {
          label: `Flip ${gameShocks[0].playerName} status (${gameShocks[0].status})`,
          deltaMargin: r2(Math.abs(gameShocks[0].spreadDelta)),
          deltaProb: r3(Math.abs(gameShocks[0].mlDelta))
        }
      : {
          label: "Simulate a late starter scratch (-2.8 pts)",
          deltaMargin: -2.8,
          deltaProb: -0.075
        };

    const shockTag = gameShocks.length ? `${gameShocks[0].playerName} ${gameShocks[0].status}` : "";

    // A. MONEYLINE
    let mlHomeAsk = null, mlAwayAsk = null, mlSlug = "", mlBid = null, mlSpread = null;
    if (pmMl) {
      mlSlug = pmMl.slug;
      mlSpread = pmMl.bboSpread;
      const o0IsHome = tokMatch(pmMl.o0N, norm(homeTeam)) || (homeAbbr && pmMl.o0N === homeAbbr.toLowerCase());
      mlHomeAsk = o0IsHome ? pmMl.ask0 : pmMl.ask1;
      mlAwayAsk = o0IsHome ? pmMl.ask1 : pmMl.ask0;
      mlBid = pmMl.bid0;
    }

    const edgeHomeMl = isFinite(mlHomeAsk) ? calcNetEdge(pHomeWin, mlHomeAsk, DEFAULT_THETA) : -9;
    const edgeAwayMl = isFinite(mlAwayAsk) ? calcNetEdge(pAwayWin, mlAwayAsk, DEFAULT_THETA) : -9;
    const pickHomeMl = isFinite(mlHomeAsk) && isFinite(mlAwayAsk) ? (edgeHomeMl >= edgeAwayMl) : (pHomeWin >= pAwayWin);

    const mlModelP = pickHomeMl ? pHomeWin : pAwayWin;
    const mlAsk = pickHomeMl ? mlHomeAsk : mlAwayAsk;
    const mlEdge = isFinite(mlAsk) ? calcNetEdge(mlModelP, mlAsk, DEFAULT_THETA) : -9;
    const mlTier = classifyEdgeTier(mlEdge).tier;
    const mlSigKey = `${gameKey}|ML`;

    signals.push({
      sigKey: mlSigKey, gameKey, dateIso, sport: "NBA", espnId,
      marketCat: "GAME_LINE", marketType: "ML", matchup: matchupStr,
      awayTeam, homeTeam, awayLogo, homeLogo,
      pickLabel: `${pickHomeMl ? homeTeam : awayTeam} ML`,
      playerName: "", statType: "", lineVal: 0, side: pickHomeMl ? "home" : "away",
      pmSlug: mlSlug, modelProb: r4(mlModelP),
      pmAsk: isFinite(mlAsk) ? mlAsk : null, pmBid: mlBid, pmSpread: mlSpread,
      baseEdge: mlEdge, tier: mlTier,
      distType: "normal_margin", projMu: pickHomeMl ? projHomeMargin : -projHomeMargin, projSigma: sigmaMargin,
      factors: buildGameFactors(pickHomeMl), whatIf: gameWhatIf, shockTag,
      featureVec, startMs, timeStr, isStarted
    });

    // B. SPREAD
    if (pmSpreads.length) {
      let bestSp = null;
      for (const sp of pmSpreads) {
        const t0Home = tokMatch(sp.team0, norm(homeTeam)) || (homeAbbr && sp.team0 === homeAbbr.toLowerCase());
        const homeLine = t0Home ? sp.line0 : sp.line1;
        const awayLine = -homeLine;
        const pCovHome = probSpreadCover(homeLine, projHomeMargin, sigmaMargin);
        const pCovAway = r4(1 - pCovHome);
        const askHome = t0Home ? sp.ask0 : sp.ask1;
        const askAway = t0Home ? sp.ask1 : sp.ask0;
        const eH = isFinite(askHome) ? calcNetEdge(pCovHome, askHome, DEFAULT_THETA) : -9;
        const eA = isFinite(askAway) ? calcNetEdge(pCovAway, askAway, DEFAULT_THETA) : -9;
        const pickH = eH >= eA;
        const cand = {
          sp, pickH, line: pickH ? homeLine : awayLine,
          modelP: pickH ? pCovHome : pCovAway,
          ask: pickH ? askHome : askAway,
          edge: pickH ? eH : eA
        };
        if (!bestSp || cand.edge > bestSp.edge) bestSp = cand;
      }
      if (bestSp) {
        signals.push({
          sigKey: `${gameKey}|SPREAD|${bestSp.line}`, gameKey, dateIso, sport: "NBA", espnId,
          marketCat: "GAME_LINE", marketType: "Spread", matchup: matchupStr,
          awayTeam, homeTeam, awayLogo, homeLogo,
          pickLabel: `${bestSp.pickH ? homeTeam : awayTeam} ${sgn(bestSp.line)}`,
          playerName: "", statType: "", lineVal: bestSp.line, side: bestSp.pickH ? "home" : "away",
          pmSlug: bestSp.sp.slug, modelProb: r4(bestSp.modelP),
          pmAsk: isFinite(bestSp.ask) ? bestSp.ask : null, pmBid: bestSp.sp.bid0, pmSpread: bestSp.sp.bboSpread,
          baseEdge: bestSp.edge, tier: classifyEdgeTier(bestSp.edge).tier,
          distType: "normal_margin", projMu: bestSp.pickH ? projHomeMargin : -projHomeMargin, projSigma: sigmaMargin,
          factors: buildGameFactors(bestSp.pickH), whatIf: gameWhatIf, shockTag,
          featureVec, startMs, timeStr, isStarted
        });
      }
    }

    // C. TOTAL
    if (pmTotals.length) {
      let bestTot = null;
      for (const tot of pmTotals) {
        const pOver = probOverNormal(tot.totalLine, projTotal, sigmaTotal);
        const pUnder = r4(1 - pOver);
        const askOver = tot.is0Over ? tot.ask0 : tot.ask1;
        const askUnder = tot.is0Over ? tot.ask1 : tot.ask0;
        const eO = isFinite(askOver) ? calcNetEdge(pOver, askOver, DEFAULT_THETA) : -9;
        const eU = isFinite(askUnder) ? calcNetEdge(pUnder, askUnder, DEFAULT_THETA) : -9;
        const pickOver = eO >= eU;
        const cand = {
          tot, pickOver, line: tot.totalLine,
          modelP: pickOver ? pOver : pUnder,
          ask: pickOver ? askOver : askUnder,
          edge: pickOver ? eO : eU
        };
        if (!bestTot || cand.edge > bestTot.edge) bestTot = cand;
      }
      if (bestTot) {
        const s = bestTot.pickOver ? 1 : -1;
        signals.push({
          sigKey: `${gameKey}|TOTAL|${bestTot.line}`, gameKey, dateIso, sport: "NBA", espnId,
          marketCat: "GAME_LINE", marketType: "Total", matchup: matchupStr,
          awayTeam, homeTeam, awayLogo, homeLogo,
          pickLabel: `${bestTot.pickOver ? "Over" : "Under"} ${bestTot.line}`,
          playerName: "", statType: "", lineVal: bestTot.line, side: bestTot.pickOver ? "over" : "under",
          pmSlug: bestTot.tot.slug, modelProb: r4(bestTot.modelP),
          pmAsk: isFinite(bestTot.ask) ? bestTot.ask : null, pmBid: bestTot.tot.bid0, pmSpread: bestTot.tot.bboSpread,
          baseEdge: bestTot.edge, tier: classifyEdgeTier(bestTot.edge).tier,
          distType: "normal_total", projMu: projTotal, projSigma: sigmaTotal,
          factors: [
            { label: "Combined Team Scoring", impactPts: r2((projTotal - bestTot.line) * s), detail: `Model projects ${projTotal} pts vs ${bestTot.line}` },
            { label: "Defense Allowed", impactPts: r2(((hSt.oppg + aSt.oppg) / 2 - 113.5) * s), detail: `${homeAbbr} allows ${hSt.oppg} · ${awayAbbr} allows ${aSt.oppg}` },
            { label: "Injury Scoring Drag", impactPts: r2(-((homeInjLoss + awayInjLoss) * 0.45) * s), detail: "Missing starters reduce pace/efficiency" }
          ],
          whatIf: { label: "Pace +4 possessions faster", deltaMargin: 4.5 * s, deltaProb: 0.08 * s },
          shockTag, featureVec, startMs, timeStr, isStarted
        });
      }
    }

    // D. NBA PLAYER PROPS
    const allGameLeaders = [
      ...aLeaders.map((l) => ({ ...l, team: awayTeam, opp: homeTeam, oppDef: hSt.oppg, injBoost: awayInjLoss })),
      ...hLeaders.map((l) => ({ ...l, team: homeTeam, opp: awayTeam, oppDef: aSt.oppg, injBoost: homeInjLoss }))
    ];

    const pmProps = pmMarkets.filter((pm) => pm.kind === "prop");
    for (const pm of pmProps) {
      const ld = allGameLeaders.find((l) =>
        tokMatch(l.name, pm.playerNorm) &&
        ((pm.stat === "PTS" && l.cat === "points") || (pm.stat === "REB" && l.cat === "rebounds") || (pm.stat === "AST" && l.cat === "assists"))
      );
      if (!ld) continue;

      const oppFactor = (ld.oppDef / 113.5);
      const usageBoost = ld.injBoost >= 1.8 ? (pm.stat === "PTS" ? ld.injBoost * 0.95 : ld.injBoost * 0.35) : 0;
      const mu = r2((ld.val * oppFactor) + usageBoost);
      const dispR = pm.stat === "PTS" ? 11.0 : (pm.stat === "REB" ? 7.5 : 6.0);
      const pOver = pm.stat === "3PM" ? poissonOverProb(pm.line, mu) : negBinOverProb(pm.line, mu, dispR);
      const pUnder = r4(1 - pOver);

      const eO = isFinite(pm.ask0) ? calcNetEdge(pOver, pm.ask0, DEFAULT_THETA) : -9;
      const eU = isFinite(pm.ask1) ? calcNetEdge(pUnder, pm.ask1, DEFAULT_THETA) : -9;
      const pickOver = eO >= eU;
      const edge = pickOver ? eO : eU;

      signals.push({
        sigKey: `${gameKey}|PROP|${pm.slug}`, gameKey, dateIso, sport: "NBA", espnId,
        marketCat: "PROP", marketType: pm.stat, matchup: matchupStr,
        awayTeam, homeTeam, awayLogo, homeLogo,
        pickLabel: `${ld.name} ${pickOver ? "Over" : "Under"} ${pm.line} ${pm.stat}`,
        playerName: ld.name, statType: pm.stat, lineVal: pm.line, side: pickOver ? "over" : "under",
        pmSlug: pm.slug, modelProb: r4(pickOver ? pOver : pUnder),
        pmAsk: isFinite(pickOver ? pm.ask0 : pm.ask1) ? (pickOver ? pm.ask0 : pm.ask1) : null,
        pmBid: pm.bid0, pmSpread: pm.bboSpread,
        baseEdge: edge, tier: classifyEdgeTier(edge).tier,
        distType: "negbin", projMu: mu, projSigma: r2(Math.sqrt(mu + (mu * mu / dispR))),
        factors: [
          { label: "Season Baseline", impactPts: r2(ld.val - pm.line), detail: `${ld.name} averages ${ld.val} ${pm.stat}` },
          { label: "Opponent Defense Pace", impactPts: r2(ld.val * (oppFactor - 1)), detail: `${ld.opp} allows ${ld.oppDef} PPG` },
          { label: "Teammate Injury Boost", impactPts: r2(usageBoost), detail: usageBoost > 0 ? "Increased usage with starter out" : "Full rotation expected" }
        ],
        whatIf: { label: "Teammate-out usage bump (+12%)", deltaMargin: r2(mu * 0.12), deltaProb: 0.08 },
        shockTag: usageBoost > 0 ? `+${r2(usageBoost)} ${pm.stat} USG BOOST` : shockTag,
        featureVec, startMs, timeStr, isStarted
      });
    }

    for (const sh of gameShocks) {
      sh.linkedSigKey = mlSigKey;
      shocks.push(sh);
    }

    matchups.push({
      gameKey, dateIso, sport: "NBA", espnId, startMs, timeStr,
      status: stType, awayTeam, homeTeam, awayAbbr, homeAbbr,
      awayLogo, homeLogo, awayRecord, homeRecord,
      awayScore: awayC.score != null && awayC.score !== "" ? Number(awayC.score) : null,
      homeScore: homeC.score != null && homeC.score !== "" ? Number(homeC.score) : null,
      venue: comp.venue?.fullName || "",
      pmEventSlug: pmMl ? pmMl.evSlug : "",
      meta: {
        projHomeMargin, projTotal, espnOverUnder,
        awayNet: aSt.netRating, homeNet: hSt.netRating,
        awayPpg: aSt.ppg, homePpg: hSt.ppg,
        awayB2b: b2bTeams.has(awayAbbr), homeB2b: b2bTeams.has(homeAbbr),
        shockCount: gameShocks.length
      }
    });
  }

  return {
    matchups,
    signals,
    shocks,
    pmSummary: pmRes.summary,
    maintenance: pmRes.maintenance
  };
}
