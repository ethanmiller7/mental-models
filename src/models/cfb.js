/**
 * src/models/cfb.js - Model #4: College Football Engine (V3.8)
 * - Strictly Game Lines Only: ML, Spread (single main line), Total (single main line). Zero player props.
 * - Bowl & CFP Neutral-Site Aware (0 HCA on neutral bowl/CFP venues).
 * - Powered by free GitHub Actions FBS SOS Quant Brain (`public/data/cfb_brain.json`),
 *   strong college market anchoring (`isSoftMarket: true`), and Category-Level Self-Learning.
 */

import {
  DEFAULT_THETA, buildProjectedScore, classifySignalFull, formatCstTime,
  isPreGame, norm, probOverNormal, probSpreadCover, r2, r3, r4, sgn,
  shrinkTowardMarket
} from "../math.js";
import { fetchPolymarketLeague, matchEventMarketToGame, resolveSideIsHome } from "../polymarket.js";

const ESPN_CFB = "https://site.api.espn.com/apis/site/v2/sports/football/college-football";

function espnCfbLogo(team) {
  if (!team) return "";
  let u = String(team.logo || (Array.isArray(team.logos) && team.logos[0]?.href) || "").trim();
  if (u.startsWith("//")) u = "https:" + u;
  else if (u.startsWith("http://")) u = "https://" + u.slice(7);
  if (/^https:\/\//i.test(u)) return u;
  const tid = String(team.id || "").replace(/[^0-9]/g, "");
  return tid ? `https://a.espncdn.com/i/teamlogos/ncaa/500/${tid}.png` : "";
}

async function fetchJsonSafe(url, budget) {
  if (budget && budget.take(1) < 1) return null;
  try {
    const r = await fetch(url, { headers: { "Accept": "application/json", "User-Agent": "MentalModels/3.8" } });
    if (!r.ok) return null;
    return await r.json();
  } catch {
    return null;
  }
}

function marketFairMid(askSide, askOpp) {
  if (!isFinite(askSide) || !isFinite(askOpp) || askSide <= 0.01 || askOpp <= 0.01) return NaN;
  const sum = askSide + askOpp;
  if (sum < 0.985 || sum > 1.20) return NaN;
  return r4(askSide / sum);
}

export async function runCfbModel(db, dateIso, ymd, prevDateYmd, weights, budget, brainAsset = null, catCalMap = {}) {
  const nowMs = Date.now();
  const hasBrain = Boolean(brainAsset && brainAsset.gamesAnalyzed > 40 && brainAsset.teams && Object.keys(brainAsset.teams).length >= 50);
  const brainTeams = hasBrain ? brainAsset.teams : {};
  const brainByName = {};
  if (hasBrain) {
    for (const tm of Object.values(brainTeams)) {
      if (tm && tm.name) brainByName[norm(tm.name)] = tm;
    }
  }

  const sbToday = await fetchJsonSafe(`${ESPN_CFB}/scoreboard?dates=${ymd}&groups=80&limit=200`, budget);
  const events = sbToday?.events || [];
  const todayGamesMeta = [];
  let skippedLiveOrFinal = 0;

  for (const ev of events) {
    const comp = ev.competitions?.[0];
    const awayC = comp?.competitors?.find((c) => c.homeAway === "away");
    const homeC = comp?.competitors?.find((c) => c.homeAway === "home");
    if (!awayC || !homeC) continue;
    const stType = String(comp.status?.type?.state || ev.status?.type?.state || "pre").toLowerCase();
    const startMs = Date.parse(ev.date || comp.date || "") || 0;
    if (!isPreGame(startMs, stType, nowMs)) {
      skippedLiveOrFinal++;
      continue;
    }
    todayGamesMeta.push({
      awayTeam: awayC.team?.displayName || awayC.team?.name || "",
      homeTeam: homeC.team?.displayName || homeC.team?.name || "",
      awayLoc: awayC.team?.location || awayC.team?.shortDisplayName || "",
      homeLoc: homeC.team?.location || homeC.team?.shortDisplayName || "",
      awayAbbr: String(awayC.team?.abbreviation || "").toUpperCase(),
      homeAbbr: String(homeC.team?.abbreviation || "").toUpperCase(),
      startMs
    });
  }

  const pmRes = todayGamesMeta.length
    ? await fetchPolymarketLeague("cfb", "CFB", budget, todayGamesMeta, { maxHydrate: 12, includeProps: false })
    : { ok: true, maintenance: false, markets: [], summary: "0 pre-game bowls" };
  const pmMarkets = pmRes.markets || [];

  const matchups = [];
  const signals = [];
  const shocks = [];
  const trainingGames = [];

  const lgPpg = (hasBrain && isFinite(Number(brainAsset.leaguePpg))) ? Number(brainAsset.leaguePpg) : 27.5;
  const calMl = catCalMap["CFB|GAME_LINE|ML"] || null;
  const calSp = catCalMap["CFB|GAME_LINE|Spread"] || null;
  const calTot = catCalMap["CFB|GAME_LINE|Total"] || null;

  for (const ev of events) {
    const comp = ev.competitions?.[0];
    if (!comp) continue;
    const awayC = comp.competitors?.find((c) => c.homeAway === "away");
    const homeC = comp.competitors?.find((c) => c.homeAway === "home");
    if (!awayC || !homeC) continue;

    const startMs = Date.parse(ev.date || comp.date || "") || 0;
    const stType = String(comp.status?.type?.state || ev.status?.type?.state || "pre").toLowerCase();
    if (!isPreGame(startMs, stType, nowMs)) continue;

    const espnId = String(ev.id || "");
    const awayId = String(awayC.team?.id || "");
    const homeId = String(homeC.team?.id || "");
    const awayTeam = awayC.team?.displayName || awayC.team?.name || "Away";
    const homeTeam = homeC.team?.displayName || homeC.team?.name || "Home";
    const awayLoc = awayC.team?.location || awayC.team?.shortDisplayName || "";
    const homeLoc = homeC.team?.location || homeC.team?.shortDisplayName || "";
    const awayAbbr = String(awayC.team?.abbreviation || "").toUpperCase();
    const homeAbbr = String(homeC.team?.abbreviation || "").toUpperCase();
    const awayLogo = espnCfbLogo(awayC.team);
    const homeLogo = espnCfbLogo(homeC.team);
    const awayRecord = awayC.records?.[0]?.summary || "";
    const homeRecord = homeC.records?.[0]?.summary || "";
    const isNeutral = Boolean(comp.neutralSite);
    const timeStr = formatCstTime(startMs);
    const matchupStr = `${awayTeam} at ${homeTeam}`;
    const gameKey = `CFB|${dateIso}|${espnId || `${awayId}_${homeId}`}`;

    const gamePm = pmMarkets.filter((pm) =>
      pm.kind !== "prop" && matchEventMarketToGame(pm, awayTeam, homeTeam, awayAbbr, homeAbbr, startMs, awayLoc, homeLoc)
    );
    const pmMl = gamePm.find((m) => m.kind === "ml");
    const pmSpreads = gamePm.filter((m) => m.kind === "spread");
    const pmTotals = gamePm.filter((m) => m.kind === "total");

    const bA = brainTeams[awayId] || brainByName[norm(awayTeam)] || null;
    const bH = brainTeams[homeId] || brainByName[norm(homeTeam)] || null;

    const aNet = bA ? Number(bA.sosNet) : 0;
    const hNet = bH ? Number(bH.sosNet) : 0;
    const aOff = bA ? Number(bA.sosOff) : lgPpg;
    const aDef = bA ? Number(bA.sosDef) : lgPpg;
    const hOff = bH ? Number(bH.sosOff) : lgPpg;
    const hDef = bH ? Number(bH.sosDef) : lgPpg;

    const netDiff = r2(hNet - aNet);
    const formDiff = r2(((bH?.l6Pct ?? 0.5) - (bA?.l6Pct ?? 0.5)) * 4.0);
    const hcaFlag = isNeutral ? 0 : 1;
    const baseHca = hasBrain && isFinite(Number(brainAsset.empHca)) ? Number(brainAsset.empHca) : 2.3;
    const fNet = netDiff * (weights.w_net_rating ?? 0.95);
    const fHca = hcaFlag * baseHca;
    const fForm = formDiff * (weights.w_recent_form ?? 0.25);

    const projHomeMargin = r2(fNet + fHca + fForm);
    const sigmaMargin = hasBrain && isFinite(Number(brainAsset.empSigmaMargin)) ? Number(brainAsset.empSigmaMargin) : 13.8;
    const sigmaTotal = hasBrain && isFinite(Number(brainAsset.empSigmaTotal)) ? Number(brainAsset.empSigmaTotal) : 14.2;

    const expHomePts = lgPpg + ((hOff - lgPpg) + (aDef - lgPpg));
    const expAwayPts = lgPpg + ((aOff - lgPpg) + (hDef - lgPpg));
    const projTotal = r2(Math.max(30, Math.min(82, (expHomePts + expAwayPts) * (weights.w_total_pace ?? 1.0))));

    const rawHomeWin = probSpreadCover(0, projHomeMargin, sigmaMargin);
    const rawAwayWin = r4(1 - rawHomeWin);
    const featureVec = { netDiff: r3(netDiff), hca: hcaFlag, formDiff: r3(formDiff), restDiff: 0, injDiff: 0 };

    // ML
    let mlHomeAsk = null, mlAwayAsk = null, mlSlug = "", mlBid = null, mlSpread = null;
    if (pmMl) {
      const o0IsHome = resolveSideIsHome(pmMl, homeTeam, awayTeam, { homeLoc, awayLoc, homeAbbr, awayAbbr });
      if (o0IsHome !== null) {
        mlSlug = pmMl.slug; mlSpread = pmMl.bboSpread;
        mlHomeAsk = o0IsHome ? pmMl.ask0 : pmMl.ask1;
        mlAwayAsk = o0IsHome ? pmMl.ask1 : pmMl.ask0;
        mlBid = pmMl.bid0;
      }
    }
    const fairHomeMl = marketFairMid(mlHomeAsk, mlAwayAsk);
    const shrinkH = shrinkTowardMarket(rawHomeWin, fairHomeMl, {
      bboSpread: mlSpread, hasConfirmedOutShock: false, marketCat: "GAME_LINE", catCal: calMl, isSoftMarket: true
    });
    const calHomeWin = shrinkH.prob;
    const calAwayWin = r4(1 - calHomeWin);

    const projScore = buildProjectedScore("CFB", {
      awayAbbr, homeAbbr, awayTeam, homeTeam, projTotal, rawHomeMargin: projHomeMargin, calHomeWinProb: calHomeWin, sigmaMargin
    });

    trainingGames.push({
      trainKey: `CFB|${dateIso}|${espnId || `${awayId}_${homeId}`}`,
      dateIso, sport: "CFB", espnId, matchup: matchupStr, homeTeam, awayTeam,
      rawHomeProb: r4(rawHomeWin), calHomeProb: r4(calHomeWin), projHomeMargin,
      pmHomeClose: isFinite(fairHomeMl) ? fairHomeMl : null, features: featureVec, startMs
    });

    const cH = classifySignalFull(calHomeWin, mlHomeAsk, DEFAULT_THETA);
    const cA = classifySignalFull(calAwayWin, mlAwayAsk, DEFAULT_THETA);
    const pickH = (cH.playable && !cA.playable) ? true : ((cA.playable && !cH.playable) ? false : (cH.playable && cA.playable ? cH.netEdge >= cA.netEdge : calHomeWin >= calAwayWin));
    const cls = pickH ? cH : cA;
    const mlModelP = pickH ? calHomeWin : calAwayWin;
    const mlRawP = pickH ? rawHomeWin : rawAwayWin;
    const mlAsk = pickH ? mlHomeAsk : mlAwayAsk;

    signals.push({
      sigKey: `${gameKey}|ML`, gameKey, dateIso, sport: "CFB", espnId,
      marketCat: "GAME_LINE", marketType: "ML", matchup: matchupStr,
      awayTeam, homeTeam, awayLogo, homeLogo,
      pickLabel: `${pickH ? homeTeam : awayTeam} ML`,
      playerName: "", statType: "", lineVal: 0, side: pickH ? "home" : "away",
      pmSlug: mlSlug, rawModelProb: r4(mlRawP), modelProb: r4(mlModelP),
      pmAsk: isFinite(mlAsk) ? mlAsk : null, pmBid: mlBid, pmSpread: mlSpread,
      baseEdge: cls.netEdge, expRoi: cls.expRoi, tier: cls.tier,
      signalCategory: cls.category, categoryLabel: cls.categoryLabel,
      projScore, distType: "normal_margin", projMu: pickH ? projHomeMargin : -projHomeMargin, projSigma: sigmaMargin,
      factors: [
        { label: "FBS SOS Rating", impactPts: r2(fNet * (pickH ? 1 : -1)), detail: `${homeAbbr} ${sgn(hNet)} vs ${awayAbbr} ${sgn(aNet)}` },
        { label: isNeutral ? "Neutral Bowl Site" : "Home Field", impactPts: r2(fHca * (pickH ? 1 : -1)), detail: isNeutral ? "Neutral bowl/CFP venue (0 HCA)" : `${homeTeam} home field` },
        { label: "Market Anchor Guardrail", impactPts: r2((mlModelP - mlRawP) * 18), detail: `Blends ${Math.round(shrinkH.marketWeight * 100)}% PM-US prior (${shrinkH.catStatus || "LEARNING"})` }
      ],
      whatIf: { label: "Opt-out / transfer portal swing (-3.5 pts)", deltaMargin: -3.5, deltaProb: -0.09 },
      shockTag: isNeutral ? "NEUTRAL BOWL" : "", featureVec, startMs, timeStr, isStarted: false
    });

    // Spread (strict single main line)
    if (pmSpreads.length) {
      const validSp = pmSpreads.filter((sp) => isFinite(sp.ask0) && isFinite(sp.ask1) && sp.ask0 >= 0.25 && sp.ask0 <= 0.75);
      validSp.sort((a, b) => Math.abs(a.ask0 - 0.5) - Math.abs(b.ask0 - 0.5));
      const sp = validSp[0] || null;
      if (sp) {
        const t0Home = resolveSideIsHome(sp, homeTeam, awayTeam, { homeLoc, awayLoc, homeAbbr, awayAbbr, side0Override: sp.team0, side1Override: sp.team1 });
        if (t0Home !== null) {
          const homeLine = t0Home ? sp.line0 : sp.line1;
          const awayLine = -homeLine;
          const askHome = t0Home ? sp.ask0 : sp.ask1;
          const askAway = t0Home ? sp.ask1 : sp.ask0;
          const rawCovH = probSpreadCover(homeLine, projHomeMargin, sigmaMargin);
          const fairCovH = marketFairMid(askHome, askAway);
          const shH = shrinkTowardMarket(rawCovH, fairCovH, { bboSpread: sp.bboSpread, hasConfirmedOutShock: false, marketCat: "GAME_LINE", catCal: calSp, isSoftMarket: true });
          const cCovH = classifySignalFull(shH.prob, askHome, DEFAULT_THETA);
          const cCovA = classifySignalFull(1 - shH.prob, askAway, DEFAULT_THETA);
          const pH = (cCovH.playable && !cCovA.playable) ? true : ((cCovA.playable && !cCovH.playable) ? false : (cCovH.playable && cCovA.playable ? cCovH.netEdge >= cCovA.netEdge : shH.prob >= 0.5));
          const cls = pH ? cCovH : cCovA;
          const line = pH ? homeLine : awayLine;
          signals.push({
            sigKey: `${gameKey}|SPREAD|${line}`, gameKey, dateIso, sport: "CFB", espnId,
            marketCat: "GAME_LINE", marketType: "Spread", matchup: matchupStr,
            awayTeam, homeTeam, awayLogo, homeLogo, pickLabel: `${pH ? homeTeam : awayTeam} ${sgn(line)}`,
            playerName: "", statType: "", lineVal: line, side: pH ? "home" : "away",
            pmSlug: sp.slug, rawModelProb: r4(pH ? rawCovH : 1 - rawCovH), modelProb: r4(pH ? shH.prob : 1 - shH.prob),
            pmAsk: isFinite(pH ? askHome : askAway) ? (pH ? askHome : askAway) : null, pmBid: sp.bid0, pmSpread: sp.bboSpread,
            baseEdge: cls.netEdge, expRoi: cls.expRoi, tier: cls.tier, signalCategory: cls.category, categoryLabel: cls.categoryLabel,
            projScore, distType: "normal_margin", projMu: pH ? projHomeMargin : -projHomeMargin, projSigma: sigmaMargin,
            factors: [{ label: "FBS SOS Spread", impactPts: r2(projHomeMargin * (pH ? 1 : -1)), detail: `Proj margin ${sgn(projHomeMargin)} vs ${sgn(line)}` }],
            whatIf: { label: "Opt-out / portal swing (-3.5 pts)", deltaMargin: -3.5, deltaProb: -0.09 },
            shockTag: isNeutral ? "NEUTRAL BOWL" : "", featureVec, startMs, timeStr, isStarted: false
          });
        }
      }
    }

    // Total (strict single main line)
    if (pmTotals.length) {
      const validTot = pmTotals.filter((t) => isFinite(t.ask0) && isFinite(t.ask1) && t.ask0 >= 0.25 && t.ask0 <= 0.75);
      validTot.sort((a, b) => Math.abs(a.ask0 - 0.5) - Math.abs(b.ask0 - 0.5));
      const tot = validTot[0] || null;
      if (tot) {
        const askOver = tot.is0Over ? tot.ask0 : tot.ask1;
        const askUnder = tot.is0Over ? tot.ask1 : tot.ask0;
        const rawOver = probOverNormal(tot.totalLine, projTotal, sigmaTotal);
        const fairOver = marketFairMid(askOver, askUnder);
        const shO = shrinkTowardMarket(rawOver, fairOver, { bboSpread: tot.bboSpread, hasConfirmedOutShock: false, marketCat: "GAME_LINE", catCal: calTot, isSoftMarket: true });
        const cO = classifySignalFull(shO.prob, askOver, DEFAULT_THETA);
        const cU = classifySignalFull(1 - shO.prob, askUnder, DEFAULT_THETA);
        const pO = (cO.playable && !cU.playable) ? true : ((cU.playable && !cO.playable) ? false : (cO.playable && cU.playable ? cO.netEdge >= cU.netEdge : shO.prob >= 0.5));
        const cls = pO ? cO : cU;
        signals.push({
          sigKey: `${gameKey}|TOTAL|${tot.totalLine}`, gameKey, dateIso, sport: "CFB", espnId,
          marketCat: "GAME_LINE", marketType: "Total", matchup: matchupStr,
          awayTeam, homeTeam, awayLogo, homeLogo, pickLabel: `${pO ? "Over" : "Under"} ${tot.totalLine}`,
          playerName: "", statType: "", lineVal: tot.totalLine, side: pO ? "over" : "under",
          pmSlug: tot.slug, rawModelProb: r4(pO ? rawOver : 1 - rawOver), modelProb: r4(pO ? shO.prob : 1 - shO.prob),
          pmAsk: isFinite(pO ? askOver : askUnder) ? (pO ? askOver : askUnder) : null, pmBid: tot.bid0, pmSpread: tot.bboSpread,
          baseEdge: cls.netEdge, expRoi: cls.expRoi, tier: cls.tier, signalCategory: cls.category, categoryLabel: cls.categoryLabel,
          projScore, distType: "normal_total", projMu: projTotal, projSigma: sigmaTotal,
          factors: [{ label: "FBS SOS Total", impactPts: r2(projTotal - tot.totalLine), detail: `Model ${projTotal} vs ${tot.totalLine}` }],
          whatIf: { label: "Red-zone variance (+4.5 pts)", deltaMargin: 4.5, deltaProb: 0.09 },
          shockTag: isNeutral ? "NEUTRAL BOWL" : "", featureVec, startMs, timeStr, isStarted: false
        });
      }
    }

    matchups.push({
      gameKey, dateIso, sport: "CFB", espnId, startMs, timeStr, status: stType,
      awayTeam, homeTeam, awayAbbr, homeAbbr, awayLogo, homeLogo, awayRecord, homeRecord,
      awayScore: null, homeScore: null, venue: comp.venue?.fullName || "",
      pmEventSlug: pmMl ? pmMl.evSlug : "",
      meta: { projHomeMargin, projTotal, projAwayScore: projScore.away, projHomeScore: projScore.home, projScore, awayNet: aNet, homeNet: hNet, neutralSite: isNeutral, shockCount: 0 }
    });
  }

  return {
    matchups, signals, shocks, trainingGames,
    pmSummary: `CFB: ${matchups.length} bowls (${pmRes.summary}) · ${hasBrain ? `brain:${brainAsset.gamesAnalyzed}g/${brainAsset.teamCount}t` : "no brain yet"}${skippedLiveOrFinal ? ` · ${skippedLiveOrFinal} live/final hidden` : ""}`,
    maintenance: pmRes.maintenance
  };
}
