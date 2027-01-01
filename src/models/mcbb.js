/**
 * src/models/mcbb.js - Model #2: Men's College Basketball Engine (V3.6)
 * - Strictly Game Lines Only: ML, Spread (single main line), Total (single main line). Zero player props.
 * - Strictly Pre-Game Only (`isPreGame(startMs, status, nowMs)`).
 * - Powered by free GitHub Actions D1 Sparse Ridge SOS Quant Brain (`public/data/mcbb_brain.json`),
 *   handling neutral-site games (`HCA = 0`), schedule fatigue, Universal Projected Scores,
 *   Bayesian Market Shrinkage, and Category-Level Self-Learning (`catCalMap`).
 */

import {
  DEFAULT_THETA, buildProjectedScore, classifySignalFull, formatCstTime,
  invNormCdf, isPreGame, norm, probOverNormal, probSpreadCover, r2, r3, r4, sgn,
  shrinkTowardMarket, tokMatch
} from "../math.js";
import { fetchPolymarketMcbb, matchEventMarketToGame, resolveSideIsHome } from "../polymarket.js";
import { buildTeamBroadcastNuggets } from "../nuggets.js";

const ESPN_MCBB = "https://site.api.espn.com/apis/site/v2/sports/basketball/mens-college-basketball";

function espnLogo(team) {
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
    const r = await fetch(url, { headers: { "Accept": "application/json", "User-Agent": "MentalModels/3.6" } });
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

function parseRecordWinPct(recStr) {
  const m = String(recStr || "").match(/^(\d+)-(\d+)/);
  if (!m) return 0.5;
  const w = Number(m[1]), l = Number(m[2]);
  return (w + l) > 0 ? w / (w + l) : 0.5;
}

export async function runMcbbModel(db, dateIso, ymd, prevDateYmd, weights, budget, brainAsset = null, catCalMap = {}) {
  const nowMs = Date.now();
  const hasBrain = Boolean(brainAsset && brainAsset.gamesAnalyzed > 50 && brainAsset.teams && Object.keys(brainAsset.teams).length >= 100);
  const brainTeams = hasBrain ? brainAsset.teams : {};

  // Build secondary name lookup in case ESPN team ID misses
  const brainByName = {};
  if (hasBrain) {
    for (const tm of Object.values(brainTeams)) {
      if (tm && tm.name) brainByName[norm(tm.name)] = tm;
    }
  }

  const [sbToday, sbPrev] = await Promise.all([
    fetchJsonSafe(`${ESPN_MCBB}/scoreboard?dates=${ymd}&groups=50&limit=300`, budget),
    fetchJsonSafe(`${ESPN_MCBB}/scoreboard?dates=${prevDateYmd}&groups=50&limit=300`, budget)
  ]);

  const b2bTeamIds = new Set();
  for (const ev of (sbPrev?.events || [])) {
    for (const c of (ev.competitions?.[0]?.competitors || [])) {
      const tid = String(c.team?.id || "");
      if (tid) b2bTeamIds.add(tid);
    }
  }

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
    ? await fetchPolymarketMcbb(budget, todayGamesMeta)
    : { ok: true, maintenance: false, markets: [], summary: "0 pre-game slates remaining" };
  const pmMarkets = pmRes.markets || [];

  const matchups = [];
  const signals = [];
  const shocks = [];
  const trainingGames = [];
  let matchedToPm = 0;

  const lgPpg = (hasBrain && isFinite(Number(brainAsset.leaguePpg))) ? Number(brainAsset.leaguePpg) : 73.0;
  const calMl = catCalMap["MCBB|GAME_LINE|ML"] || null;
  const calSp = catCalMap["MCBB|GAME_LINE|Spread"] || null;
  const calTot = catCalMap["MCBB|GAME_LINE|Total"] || null;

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
    const awayLogo = espnLogo(awayC.team);
    const homeLogo = espnLogo(homeC.team);
    const awayRecord = awayC.records?.[0]?.summary || "";
    const homeRecord = homeC.records?.[0]?.summary || "";
    const isNeutral = Boolean(comp.neutralSite);
    const timeStr = formatCstTime(startMs);
    const matchupStr = `${awayTeam} at ${homeTeam}`;
    const gameKey = `MCBB|${dateIso}|${espnId || `${awayId}_${homeId}`}`;

    const gamePm = pmMarkets.filter((pm) =>
      pm.kind !== "prop" && matchEventMarketToGame(pm, awayTeam, homeTeam, awayAbbr, homeAbbr, startMs, awayLoc, homeLoc)
    );
    // Keep MCBB slate crisp & relevant: only surface games listed on Polymarket US (prevents 100+ unpriced D1 clutter)
    if (!gamePm.length) continue;
    matchedToPm++;

    const pmMl = gamePm.find((m) => m.kind === "ml");
    const pmSpreads = gamePm.filter((m) => m.kind === "spread");
    const pmTotals = gamePm.filter((m) => m.kind === "total");

    const bA = brainTeams[awayId] || brainByName[norm(awayTeam)] || null;
    const bH = brainTeams[homeId] || brainByName[norm(homeTeam)] || null;
    const bothRated = Boolean(bA && bH && bA.gp >= 5 && bH.gp >= 5);
    // Skip non-D1 / unrated exhibition opponents completely so raw win% never invents fake edges
    if (hasBrain && !bothRated) continue;

    // Fallback win% differential if a non-D1 opponent isn't in Brain yet
    const aWinP = parseRecordWinPct(awayRecord);
    const hWinP = parseRecordWinPct(homeRecord);
    const aNet = bA ? Number(bA.sosNet) : r2((aWinP - 0.5) * 16.0);
    const hNet = bH ? Number(bH.sosNet) : r2((hWinP - 0.5) * 16.0);
    const aOff = bA ? Number(bA.sosOff) : lgPpg;
    const aDef = bA ? Number(bA.sosDef) : lgPpg;
    const hOff = bH ? Number(bH.sosOff) : lgPpg;
    const hDef = bH ? Number(bH.sosDef) : lgPpg;
    const aL10 = bA ? Number(bA.l10Pct) : aWinP;
    const hL10 = bH ? Number(bH.l10Pct) : hWinP;

    const netDiff = r2(hNet - aNet);
    const formDiff = r2((hL10 - aL10) * 5.0);
    const b2bDiff = (b2bTeamIds.has(awayId) ? 1 : 0) - (b2bTeamIds.has(homeId) ? 1 : 0);
    const densityDiff = (((bA?.gamesLast4d || 0) >= 3 ? 0.45 : 0) - ((bH?.gamesLast4d || 0) >= 3 ? 0.45 : 0));
    const restDiff = r2(b2bDiff + densityDiff);
    const hcaFlag = isNeutral ? 0 : 1;

    const effNetW = bothRated ? Math.max(0.80, Math.min(1.15, weights.w_net_rating ?? 1.00)) : 0.55;
    const baseHca = hasBrain && isFinite(Number(brainAsset.empHca))
      ? r2(((weights.w_home_court ?? 3.10) * 0.4) + (Number(brainAsset.empHca) * 0.6))
      : (weights.w_home_court ?? 3.10);

    const fNet = netDiff * effNetW;
    const fHca = hcaFlag * baseHca;
    const fForm = formDiff * (weights.w_recent_form ?? 0.25);
    const fRest = restDiff * (weights.w_rest_fatigue ?? 1.25);

    const projHomeMargin = r2(fNet + fHca + fForm + fRest);
    const sigmaMargin = hasBrain && isFinite(Number(brainAsset.empSigmaMargin))
      ? Number(brainAsset.empSigmaMargin)
      : Number(weights.sigma_margin || 11.4);

    // Exact Ridge additive scoring equation for college basketball totals
    const totScale = bothRated ? 1.0 : 0.65;
    const expHomePts = lgPpg + ((hOff - lgPpg) + (aDef - lgPpg)) * totScale;
    const expAwayPts = lgPpg + ((aOff - lgPpg) + (hDef - lgPpg)) * totScale;
    const projTotal = r2(Math.max(112, Math.min(182, (expHomePts + expAwayPts) * (weights.w_total_pace ?? 1.0))));
    const sigmaTotal = hasBrain && isFinite(Number(brainAsset.empSigmaTotal))
      ? Number(brainAsset.empSigmaTotal)
      : Number(weights.sigma_total || 14.5);

    const rawHomeWin = probSpreadCover(0, projHomeMargin, sigmaMargin);
    const rawAwayWin = r4(1 - rawHomeWin);

    const featureVec = { netDiff: r3(netDiff), hca: hcaFlag, formDiff: r3(formDiff), restDiff, injDiff: 0 };

    const buildGameFactors = (favorHome, mktInfo = null) => {
      const s = favorHome ? 1 : -1;
      const list = [
        { label: bothRated ? "D1 SOS Net Rating" : "Record Strength", impactPts: r2(fNet * s), detail: `${homeAbbr} ${sgn(hNet)} vs ${awayAbbr} ${sgn(aNet)}` },
        { label: isNeutral ? "Neutral Court" : "College Home Court", impactPts: r2(fHca * s), detail: isNeutral ? "Neutral-site venue (0 HCA)" : `${homeTeam} at home` },
        { label: "Recent 10-Game Form", impactPts: r2(fForm * s), detail: `L10 Win% ${Math.round(hL10 * 100)}% vs ${Math.round(aL10 * 100)}%` },
        { label: "Rest / Tournament Fatigue", impactPts: r2(fRest * s), detail: restDiff === 0 ? "Even rest" : (restDiff > 0 ? `${awayAbbr} fatigued` : `${homeAbbr} fatigued`) }
      ];
      if (mktInfo && mktInfo.marketWeight > 0) {
        list.push({
          label: "Market Anchor Guardrail",
          impactPts: r2((mktInfo.prob - mktInfo.rawProb) * 28),
          detail: `Blends ${Math.round(mktInfo.marketWeight * 100)}% PM-US prior (${mktInfo.catStatus || "LEARNING"})`
        });
      }
      return list;
    };

    const buildGameWhatIf = (pickHome) => {
      const s = pickHome ? 1 : -1;
      return isNeutral
        ? { label: "Simulate partisan crowd swing on picked side (+2.5 pts)", deltaMargin: 2.5, deltaProb: 0.065 }
        : { label: "Simulate neutral-site HCA removal", deltaMargin: r2(-baseHca * s), deltaProb: r3(-(baseHca / sigmaMargin) * 0.36 * s) };
    };

    // --- A. MONEYLINE ---
    let mlHomeAsk = null, mlAwayAsk = null, mlSlug = "", mlBid = null, mlSpread = null;
    if (pmMl) {
      const o0IsHome = resolveSideIsHome(pmMl, homeTeam, awayTeam, { homeLoc, awayLoc, homeAbbr, awayAbbr });
      if (o0IsHome !== null) {
        mlSlug = pmMl.slug;
        mlSpread = pmMl.bboSpread;
        mlHomeAsk = o0IsHome ? pmMl.ask0 : pmMl.ask1;
        mlAwayAsk = o0IsHome ? pmMl.ask1 : pmMl.ask0;
        mlBid = pmMl.bid0;
      }
    }

    const fairHomeMl = marketFairMid(mlHomeAsk, mlAwayAsk);
    const shrinkH = shrinkTowardMarket(rawHomeWin, fairHomeMl, {
      bboSpread: mlSpread, hasConfirmedOutShock: false, marketCat: "GAME_LINE",
      catCal: calMl, isSoftMarket: true
    });
    const calHomeWin = shrinkH.prob;
    const calAwayWin = r4(1 - calHomeWin);

    // Universal 6-Sport Projected Final Score (MCBB whole-number, synced to calHomeWin, zero ties!)
    const projScore = buildProjectedScore("MCBB", {
      awayAbbr, homeAbbr, awayTeam, homeTeam,
      projTotal, rawHomeMargin: projHomeMargin, calHomeWinProb: calHomeWin, sigmaMargin
    });

    // Log EVERY matched MCBB game into unbiased full-slate training_games ledger
    const tgRec = {
      trainKey: `MCBB|${dateIso}|${espnId || `${awayId}_${homeId}`}`,
      dateIso, sport: "MCBB", espnId, matchup: matchupStr, homeTeam, awayTeam,
      rawHomeProb: r4(rawHomeWin), calHomeProb: r4(calHomeWin), projHomeMargin,
      projAwayScore: projScore.away, projHomeScore: projScore.home, projTotal: projScore.total,
      pmHomeClose: isFinite(fairHomeMl) ? fairHomeMl : null,
      features: featureVec, startMs
    };
    trainingGames.push(tgRec);

    const cHomeMl = classifySignalFull(calHomeWin, mlHomeAsk, DEFAULT_THETA);
    const cAwayMl = classifySignalFull(calAwayWin, mlAwayAsk, DEFAULT_THETA);
    let pickHomeMl = calHomeWin >= calAwayWin;
    if (cHomeMl.playable && !cAwayMl.playable) pickHomeMl = true;
    else if (cAwayMl.playable && !cHomeMl.playable) pickHomeMl = false;
    else if (cHomeMl.playable && cAwayMl.playable) pickHomeMl = cHomeMl.netEdge >= cAwayMl.netEdge;

    const mlCls = pickHomeMl ? cHomeMl : cAwayMl;
    const mlModelP = pickHomeMl ? calHomeWin : calAwayWin;
    const mlRawP = pickHomeMl ? rawHomeWin : rawAwayWin;
    const mlAsk = pickHomeMl ? mlHomeAsk : mlAwayAsk;

    signals.push({
      sigKey: `${gameKey}|ML`, gameKey, dateIso, sport: "MCBB", espnId,
      marketCat: "GAME_LINE", marketType: "ML", matchup: matchupStr,
      awayTeam, homeTeam, awayLogo, homeLogo,
      pickLabel: `${pickHomeMl ? homeTeam : awayTeam} ML`,
      playerName: "", statType: "", lineVal: 0, side: pickHomeMl ? "home" : "away",
      pmSlug: mlSlug, rawModelProb: r4(mlRawP), modelProb: r4(mlModelP),
      pmAsk: isFinite(mlAsk) ? mlAsk : null, pmBid: mlBid, pmSpread: mlSpread,
      baseEdge: mlCls.netEdge, expRoi: mlCls.expRoi, tier: mlCls.tier,
      signalCategory: mlCls.category, categoryLabel: mlCls.categoryLabel,
      projScore, vis: { homeAbbr, awayAbbr, homeNet: hNet, awayNet: aNet, homeOff: hOff, awayOff: aOff, homeDef: hDef, awayDef: aDef, rawMargin: projHomeMargin, rawTotal: projTotal },
      distType: "normal_margin", projMu: pickHomeMl ? projHomeMargin : -projHomeMargin, projSigma: sigmaMargin,
      factors: buildGameFactors(pickHomeMl, { ...shrinkH, rawProb: mlRawP, prob: mlModelP }),
      whatIf: buildGameWhatIf(pickHomeMl), shockTag: isNeutral ? "NEUTRAL SITE" : "", featureVec, startMs, timeStr, isStarted: false
    });

    // --- B. SPREAD (Strict Single Main Line Only) ---
    if (pmSpreads.length) {
      const validSp = pmSpreads.filter((sp) => isFinite(sp.ask0) && isFinite(sp.ask1) && sp.ask0 >= 0.25 && sp.ask0 <= 0.75);
      validSp.sort((a, b) => {
        const mA = a.evMainSpread != null ? Math.abs(Math.abs(a.line0) - a.evMainSpread) : 99;
        const mB = b.evMainSpread != null ? Math.abs(Math.abs(b.line0) - b.evMainSpread) : 99;
        if (Math.abs(mA - mB) > 0.25) return mA - mB;
        return Math.abs(a.ask0 - 0.5) - Math.abs(b.ask0 - 0.5);
      });
      const sp = validSp[0] || null;
      if (sp) {
        const t0Home = resolveSideIsHome(sp, homeTeam, awayTeam, {
          homeLoc, awayLoc, homeAbbr, awayAbbr, side0Override: sp.team0, side1Override: sp.team1
        });
        if (t0Home !== null) {
        const homeLine = t0Home ? sp.line0 : sp.line1;
        const awayLine = -homeLine;
        const askHome = t0Home ? sp.ask0 : sp.ask1;
        const askAway = t0Home ? sp.ask1 : sp.ask0;

        const blowoutSigma = r2(sigmaMargin * (1 + Math.max(0, Math.abs(homeLine) - 18) * 0.015));
        const rawCovH = probSpreadCover(homeLine, projHomeMargin, blowoutSigma);
        const fairCovH = marketFairMid(askHome, askAway);
        const shH = shrinkTowardMarket(rawCovH, fairCovH, {
          bboSpread: sp.bboSpread, hasConfirmedOutShock: false, marketCat: "GAME_LINE",
          catCal: calSp, isSoftMarket: true
        });
        const calCovH = shH.prob;
        const calCovA = r4(1 - calCovH);

        const cH = classifySignalFull(calCovH, askHome, DEFAULT_THETA);
        const cA = classifySignalFull(calCovA, askAway, DEFAULT_THETA);
        let pickH = calCovH >= calCovA;
        if (cH.playable && !cA.playable) pickH = true;
        else if (cA.playable && !cH.playable) pickH = false;
        else if (cH.playable && cA.playable) pickH = cH.netEdge >= cA.netEdge;

        const cls = pickH ? cH : cA;
        const line = pickH ? homeLine : awayLine;
        const modelP = pickH ? calCovH : calCovA;
        const rawP = pickH ? rawCovH : r4(1 - rawCovH);
        const ask = pickH ? askHome : askAway;

        signals.push({
          sigKey: `${gameKey}|SPREAD|${line}`, gameKey, dateIso, sport: "MCBB", espnId,
          marketCat: "GAME_LINE", marketType: "Spread", matchup: matchupStr,
          awayTeam, homeTeam, awayLogo, homeLogo,
          pickLabel: `${pickH ? homeTeam : awayTeam} ${sgn(line)}`,
          playerName: "", statType: "", lineVal: line, side: pickH ? "home" : "away",
          pmSlug: sp.slug, rawModelProb: r4(rawP), modelProb: r4(modelP),
          pmAsk: isFinite(ask) ? ask : null, pmBid: sp.bid0, pmSpread: sp.bboSpread,
          baseEdge: cls.netEdge, expRoi: cls.expRoi, tier: cls.tier,
          signalCategory: cls.category, categoryLabel: cls.categoryLabel,
          projScore, vis: { homeAbbr, awayAbbr, homeNet: hNet, awayNet: aNet, homeOff: hOff, awayOff: aOff, homeDef: hDef, awayDef: aDef, rawMargin: projHomeMargin, rawTotal: projTotal },
          distType: "normal_margin", projMu: pickH ? projHomeMargin : -projHomeMargin, projSigma: sigmaMargin,
          factors: buildGameFactors(pickH, { ...shH, rawProb: rawP, prob: modelP }),
          whatIf: buildGameWhatIf(pickH), shockTag: isNeutral ? "NEUTRAL SITE" : "", featureVec, startMs, timeStr, isStarted: false
        });
        }
      }
    }

    // --- C. TOTAL (Strict Single Main Line Only) ---
    if (pmTotals.length) {
      const validTot = pmTotals.filter((tot) => isFinite(tot.ask0) && isFinite(tot.ask1) && tot.ask0 >= 0.25 && tot.ask0 <= 0.75);
      validTot.sort((a, b) => {
        const mA = a.evMainTotal != null ? Math.abs(a.totalLine - a.evMainTotal) : 99;
        const mB = b.evMainTotal != null ? Math.abs(b.totalLine - b.evMainTotal) : 99;
        if (Math.abs(mA - mB) > 0.25) return mA - mB;
        return Math.abs(a.ask0 - 0.5) - Math.abs(b.ask0 - 0.5);
      });
      const tot = validTot[0] || null;
      if (tot) {
        const askOver = tot.is0Over ? tot.ask0 : tot.ask1;
        const askUnder = tot.is0Over ? tot.ask1 : tot.ask0;
        const rawOver = probOverNormal(tot.totalLine, projTotal, sigmaTotal);
        const fairOver = marketFairMid(askOver, askUnder);
        const shO = shrinkTowardMarket(rawOver, fairOver, {
          bboSpread: tot.bboSpread, hasConfirmedOutShock: false, marketCat: "GAME_LINE",
          catCal: calTot, isSoftMarket: true
        });
        const calOver = shO.prob;
        const calUnder = r4(1 - calOver);

        const cO = classifySignalFull(calOver, askOver, DEFAULT_THETA);
        const cU = classifySignalFull(calUnder, askUnder, DEFAULT_THETA);
        let pickOver = calOver >= calUnder;
        if (cO.playable && !cU.playable) pickOver = true;
        else if (cU.playable && !cO.playable) pickOver = false;
        else if (cO.playable && cU.playable) pickOver = cO.netEdge >= cU.netEdge;

        const cls = pickOver ? cO : cU;
        const s = pickOver ? 1 : -1;
        const modelP = pickOver ? calOver : calUnder;
        const rawP = pickOver ? rawOver : r4(1 - rawOver);
        const ask = pickOver ? askOver : askUnder;

        // Sync projScore badge with calibrated Total so score badge NEVER contradicts Over/Under win%!
        const calTotSynced = r2(tot.totalLine + invNormCdf(calOver) * (sigmaTotal));
        const syncedScore = buildProjectedScore("MCBB", {
          awayAbbr, homeAbbr, awayTeam, homeTeam,
          projTotal, calTotal: calTotSynced, rawHomeMargin: projHomeMargin, calHomeWinProb: calHomeWin, sigmaMargin
        });
        Object.assign(projScore, syncedScore);
        tgRec.projAwayScore = projScore.away; tgRec.projHomeScore = projScore.home; tgRec.projTotal = projScore.total;

        signals.push({
          sigKey: `${gameKey}|TOTAL|${tot.totalLine}`, gameKey, dateIso, sport: "MCBB", espnId,
          marketCat: "GAME_LINE", marketType: "Total", matchup: matchupStr,
          awayTeam, homeTeam, awayLogo, homeLogo,
          pickLabel: `${pickOver ? "Over" : "Under"} ${tot.totalLine}`,
          playerName: "", statType: "", lineVal: tot.totalLine, side: pickOver ? "over" : "under",
          pmSlug: tot.slug, rawModelProb: r4(rawP), modelProb: r4(modelP),
          pmAsk: isFinite(ask) ? ask : null, pmBid: tot.bid0, pmSpread: tot.bboSpread,
          baseEdge: cls.netEdge, expRoi: cls.expRoi, tier: cls.tier,
          signalCategory: cls.category, categoryLabel: cls.categoryLabel,
          projScore, vis: { homeAbbr, awayAbbr, homeNet: hNet, awayNet: aNet, homeOff: hOff, awayOff: aOff, homeDef: hDef, awayDef: aDef, rawMargin: projHomeMargin, rawTotal: projTotal },
          distType: "normal_total", projMu: calTotSynced, projSigma: sigmaTotal,
          factors: [
            { label: "SOS Combined Scoring", impactPts: r2((projTotal - tot.totalLine) * s), detail: `Model projects ${projTotal} pts vs ${tot.totalLine}` },
            { label: "Defense Allowed", impactPts: r2(((hDef + aDef) / 2 - lgPpg) * s), detail: `${homeAbbr} allows ${hDef} · ${awayAbbr} allows ${aDef}` },
            { label: "Market Anchor Guardrail", impactPts: r2((modelP - rawP) * 28), detail: `Blends ${Math.round(shO.marketWeight * 100)}% PM-US prior (${shO.catStatus || "LEARNING"})` }
          ],
          whatIf: { label: "Foul-heavy late game (+5 pts)", deltaMargin: 5.0 * s, deltaProb: 0.08 * s },
          shockTag: isNeutral ? "NEUTRAL SITE" : "", featureVec, startMs, timeStr, isStarted: false
        });
      }
    }

    matchups.push({
      gameKey, dateIso, sport: "MCBB", espnId, startMs, timeStr,
      status: stType, awayTeam, homeTeam, awayAbbr, homeAbbr,
      awayLogo, homeLogo, awayRecord, homeRecord,
      awayScore: null, homeScore: null,
      venue: comp.venue?.fullName || "",
      pmEventSlug: pmMl ? pmMl.evSlug : "",
      meta: (() => {
        const awayLast10 = Array.isArray(bA?.last10) ? bA.last10 : [];
        const homeLast10 = Array.isArray(bH?.last10) ? bH.last10 : [];
        const nuggets = buildTeamBroadcastNuggets({
          sport: "MCBB", awayTeam, homeTeam, awayAbbr, homeAbbr, awayLast10, homeLast10,
          projTotal: projScore.total, projHomeMargin, isNeutral, venue: comp.venue?.fullName || "",
          awayB2b: b2bTeamIds.has(awayId), homeB2b: b2bTeamIds.has(homeId),
          awayGames4d: bA?.gamesLast4d || 0, homeGames4d: bH?.gamesLast4d || 0
        });
        return {
          projHomeMargin, projTotal: projScore.total, projAwayScore: projScore.away, projHomeScore: projScore.home, projScore,
          awayNet: aNet, homeNet: hNet, awayB2b: b2bTeamIds.has(awayId), homeB2b: b2bTeamIds.has(homeId),
          neutralSite: isNeutral, shockCount: 0, awayLast10, homeLast10, nuggets
        };
      })()
    });
  }

  return {
    matchups,
    signals,
    shocks,
    trainingGames,
    pmSummary: `MCBB: ${matchedToPm} PM games (${pmRes.summary}) · ${hasBrain ? `brain:${brainAsset.gamesAnalyzed}g/${brainAsset.teamCount}t` : "no brain yet"}${skippedLiveOrFinal ? ` · ${skippedLiveOrFinal} live/final hidden` : ""}`,
    maintenance: pmRes.maintenance
  };
}
