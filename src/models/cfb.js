/**
 * src/models/cfb.js - Model #4: College Football Engine (V3.8.1 Audited)
 * - Strictly Game Lines Only: ML, Spread (single official main line), Total (single official main line).
 * - Strictly Pre-Game Only (`isPreGame(startMs, status, nowMs)`).
 * - Neutral-Site Bowl & CFP Aware (`0` HCA on neutral venues).
 * - Powered by full-season FBS SOS Quant Brain (`public/data/cfb_brain.json`),
 *   blowout spread variance scaling, strong college market anchor (`isSoftMarket: true`),
 *   and Category-Level Self-Learning (`catCalMap`).
 */

import {
  DEFAULT_THETA, buildProjectedScore, classifySignalFull, formatCstTime,
  invNormCdf, isPreGame, norm, probOverNormal, probSpreadCover, r2, r3, r4, sgn,
  shrinkTowardMarket
} from "../math.js";
import { fetchPolymarketCfb, matchEventMarketToGame, resolveSideIsHome } from "../polymarket.js";
import { buildTeamBroadcastNuggets } from "../nuggets.js";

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
    const r = await fetch(url, { headers: { "Accept": "application/json", "User-Agent": "MentalModels/3.8.1" } });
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
  const hasBrain = Boolean(brainAsset && brainAsset.gamesAnalyzed > 60 && brainAsset.teams && Object.keys(brainAsset.teams).length >= 60);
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
    ? await fetchPolymarketCfb(budget, todayGamesMeta)
    : { ok: true, maintenance: false, markets: [], summary: "0 pre-game bowls" };
  const pmMarkets = pmRes.markets || [];

  const matchups = [];
  const signals = [];
  const shocks = [];
  const trainingGames = [];
  let matchedToPm = 0;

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
    if (!gamePm.length) continue;
    matchedToPm++;

    const bA = brainTeams[awayId] || brainByName[norm(awayTeam)] || null;
    const bH = brainTeams[homeId] || brainByName[norm(homeTeam)] || null;
    const bothRated = Boolean(bA && bH && bA.gp >= 4 && bH.gp >= 4);
    // Guardrail: never invent fake edges on unrated / FCS opponents defaulting to sosNet = 0!
    if (hasBrain && !bothRated) continue;

    const pmMl = gamePm.find((m) => m.kind === "ml");
    const pmSpreads = gamePm.filter((m) => m.kind === "spread");
    const pmTotals = gamePm.filter((m) => m.kind === "total");

    const aNet = bA ? Number(bA.sosNet) : 0;
    const hNet = bH ? Number(bH.sosNet) : 0;
    const aOff = bA ? Number(bA.sosOff) : lgPpg;
    const aDef = bA ? Number(bA.sosDef) : lgPpg;
    const hOff = bH ? Number(bH.sosOff) : lgPpg;
    const hDef = bH ? Number(bH.sosDef) : lgPpg;
    const aL6 = bA ? Number(bA.l6Pct) : 0.5;
    const hL6 = bH ? Number(bH.l6Pct) : 0.5;

    const netDiff = r2(hNet - aNet);
    const formDiff = r2((hL6 - aL6) * 4.0);
    const hcaFlag = isNeutral ? 0 : 1;

    const effNetW = bothRated ? Math.max(0.75, Math.min(1.18, weights.w_net_rating ?? 1.00)) : 0.55;
    const baseHca = hasBrain && isFinite(Number(brainAsset.empHca))
      ? r2(((weights.w_home_court ?? 2.40) * 0.4) + (Number(brainAsset.empHca) * 0.6))
      : (weights.w_home_court ?? 2.40);

    const fNet = netDiff * effNetW;
    const fHca = hcaFlag * baseHca;
    const fForm = formDiff * (weights.w_recent_form ?? 0.25);

    const projHomeMargin = r2(fNet + fHca + fForm);
    const sigmaMargin = hasBrain && isFinite(Number(brainAsset.empSigmaMargin))
      ? Number(brainAsset.empSigmaMargin)
      : Number(weights.sigma_margin || 13.8);
    const sigmaTotal = hasBrain && isFinite(Number(brainAsset.empSigmaTotal))
      ? Number(brainAsset.empSigmaTotal)
      : Number(weights.sigma_total || 14.2);

    const totScale = bothRated ? 1.0 : 0.65;
    const expHomePts = lgPpg + ((hOff - lgPpg) + (aDef - lgPpg)) * totScale;
    const expAwayPts = lgPpg + ((aOff - lgPpg) + (hDef - lgPpg)) * totScale;
    const projTotal = r2(Math.max(30, Math.min(82, (expHomePts + expAwayPts) * (weights.w_total_pace ?? 1.0))));

    const rawHomeWin = probSpreadCover(0, projHomeMargin, sigmaMargin);
    const rawAwayWin = r4(1 - rawHomeWin);
    const featureVec = { netDiff: r3(netDiff), hca: hcaFlag, formDiff: r3(formDiff), restDiff: 0, injDiff: 0 };

    const buildGameFactors = (favorHome, mktInfo = null) => {
      const s = favorHome ? 1 : -1;
      const list = [
        { label: "FBS SOS Net Rating", impactPts: r2(fNet * s), detail: `${homeAbbr} ${sgn(hNet)} vs ${awayAbbr} ${sgn(aNet)}` },
        { label: isNeutral ? "Neutral Bowl / CFP Site" : "Home Field Advantage", impactPts: r2(fHca * s), detail: isNeutral ? "Neutral venue (0 HCA)" : `${homeTeam} at home` },
        { label: "Recent 6-Game Form", impactPts: r2(fForm * s), detail: `L6 Win% ${Math.round(hL6 * 100)}% vs ${Math.round(aL6 * 100)}%` }
      ];
      if (mktInfo && mktInfo.marketWeight > 0) {
        list.push({
          label: "Market Anchor Guardrail",
          impactPts: r2((mktInfo.prob - mktInfo.rawProb) * 24),
          detail: `Blends ${Math.round(mktInfo.marketWeight * 100)}% PM-US prior (${mktInfo.catStatus || "LEARNING"})`
        });
      }
      return list;
    };

    const buildGameWhatIf = () => ({
      label: "Bowl opt-out / transfer portal swing on picked side (-3.5 pts)",
      deltaMargin: -3.5,
      deltaProb: r3(-(3.5 / sigmaMargin) * 0.36)
    });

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
      bboSpread: mlSpread, hasConfirmedOutShock: false, marketCat: "GAME_LINE", catCal: calMl, isSoftMarket: true
    });
    const calHomeWin = shrinkH.prob;
    const calAwayWin = r4(1 - calHomeWin);

    const projScore = buildProjectedScore("CFB", {
      awayAbbr, homeAbbr, awayTeam, homeTeam,
      projTotal, rawHomeMargin: projHomeMargin, calHomeWinProb: calHomeWin, sigmaMargin
    });

    const tgRec = {
      trainKey: `CFB|${dateIso}|${espnId || `${awayId}_${homeId}`}`,
      dateIso, sport: "CFB", espnId, matchup: matchupStr, homeTeam, awayTeam,
      rawHomeProb: r4(rawHomeWin), calHomeProb: r4(calHomeWin), projHomeMargin,
      projAwayScore: projScore.away, projHomeScore: projScore.home, projTotal: projScore.total,
      pmHomeClose: isFinite(fairHomeMl) ? fairHomeMl : null, features: featureVec, startMs
    };
    trainingGames.push(tgRec);

    const cH = classifySignalFull(calHomeWin, mlHomeAsk, DEFAULT_THETA);
    const cA = classifySignalFull(calAwayWin, mlAwayAsk, DEFAULT_THETA);
    let pickH = calHomeWin >= calAwayWin;
    if (cH.playable && !cA.playable) pickH = true;
    else if (cA.playable && !cH.playable) pickH = false;
    else if (cH.playable && cA.playable) pickH = cH.netEdge >= cA.netEdge;

    const mlCls = pickH ? cH : cA;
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
      baseEdge: mlCls.netEdge, expRoi: mlCls.expRoi, tier: mlCls.tier,
      signalCategory: mlCls.category, categoryLabel: mlCls.categoryLabel,
      projScore, vis: { homeAbbr, awayAbbr, homeNet: hNet, awayNet: aNet, homeOff: hOff, awayOff: aOff, homeDef: hDef, awayDef: aDef, rawMargin: projHomeMargin, rawTotal: projTotal, neutral: isNeutral },
      distType: "normal_margin", projMu: pickH ? projHomeMargin : -projHomeMargin, projSigma: sigmaMargin,
      factors: buildGameFactors(pickH, { ...shrinkH, rawProb: mlRawP, prob: mlModelP }),
      whatIf: buildGameWhatIf(),
      shockTag: isNeutral ? "NEUTRAL BOWL" : "", featureVec, startMs, timeStr, isStarted: false
    });

    // --- B. SPREAD (Strict Single Official Main Line Only + Blowout Variance Scaling) ---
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

          const blowoutSigma = r2(sigmaMargin * (1 + Math.max(0, Math.abs(homeLine) - 17) * 0.015));
          const rawCovH = probSpreadCover(homeLine, projHomeMargin, blowoutSigma);
          const fairCovH = marketFairMid(askHome, askAway);
          const shH = shrinkTowardMarket(rawCovH, fairCovH, {
            bboSpread: sp.bboSpread, hasConfirmedOutShock: false, marketCat: "GAME_LINE", catCal: calSp, isSoftMarket: true
          });
          const calCovH = shH.prob;
          const calCovA = r4(1 - calCovH);

          const cCovH = classifySignalFull(calCovH, askHome, DEFAULT_THETA);
          const cCovA = classifySignalFull(calCovA, askAway, DEFAULT_THETA);
          let pH = calCovH >= calCovA;
          if (cCovH.playable && !cCovA.playable) pH = true;
          else if (cCovA.playable && !cCovH.playable) pH = false;
          else if (cCovH.playable && cCovA.playable) pH = cCovH.netEdge >= cCovA.netEdge;

          const cls = pH ? cCovH : cCovA;
          const line = pH ? homeLine : awayLine;
          const modelP = pH ? calCovH : calCovA;
          const rawP = pH ? rawCovH : r4(1 - rawCovH);
          const ask = pH ? askHome : askAway;

          signals.push({
            sigKey: `${gameKey}|SPREAD|${line}`, gameKey, dateIso, sport: "CFB", espnId,
            marketCat: "GAME_LINE", marketType: "Spread", matchup: matchupStr,
            awayTeam, homeTeam, awayLogo, homeLogo,
            pickLabel: `${pH ? homeTeam : awayTeam} ${sgn(line)}`,
            playerName: "", statType: "", lineVal: line, side: pH ? "home" : "away",
            pmSlug: sp.slug, rawModelProb: r4(rawP), modelProb: r4(modelP),
            pmAsk: isFinite(ask) ? ask : null, pmBid: sp.bid0, pmSpread: sp.bboSpread,
            baseEdge: cls.netEdge, expRoi: cls.expRoi, tier: cls.tier,
            signalCategory: cls.category, categoryLabel: cls.categoryLabel,
            projScore, vis: { homeAbbr, awayAbbr, homeNet: hNet, awayNet: aNet, homeOff: hOff, awayOff: aOff, homeDef: hDef, awayDef: aDef, rawMargin: projHomeMargin, rawTotal: projTotal, neutral: isNeutral },
            distType: "normal_margin", projMu: pH ? projHomeMargin : -projHomeMargin, projSigma: blowoutSigma,
            factors: buildGameFactors(pH, { ...shH, rawProb: rawP, prob: modelP }),
            whatIf: buildGameWhatIf(),
            shockTag: isNeutral ? "NEUTRAL BOWL" : "", featureVec, startMs, timeStr, isStarted: false
          });
        }
      }
    }

    // --- C. TOTAL (Strict Single Official Main Line Only + Proper Signed Direction) ---
    if (pmTotals.length) {
      const validTot = pmTotals.filter((t) => isFinite(t.ask0) && isFinite(t.ask1) && t.ask0 >= 0.25 && t.ask0 <= 0.75);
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
          bboSpread: tot.bboSpread, hasConfirmedOutShock: false, marketCat: "GAME_LINE", catCal: calTot, isSoftMarket: true
        });
        const calOver = shO.prob;
        const calUnder = r4(1 - calOver);

        const cO = classifySignalFull(calOver, askOver, DEFAULT_THETA);
        const cU = classifySignalFull(calUnder, askUnder, DEFAULT_THETA);
        let pO = calOver >= calUnder;
        if (cO.playable && !cU.playable) pO = true;
        else if (cU.playable && !cO.playable) pO = false;
        else if (cO.playable && cU.playable) pO = cO.netEdge >= cU.netEdge;

        const cls = pO ? cO : cU;
        const s = pO ? 1 : -1;
        const modelP = pO ? calOver : calUnder;
        const rawP = pO ? rawOver : r4(1 - rawOver);
        const ask = pO ? askOver : askUnder;

        // Sync projScore badge with calibrated Total so score badge NEVER contradicts Over/Under win%!
        const calTotSynced = r2(tot.totalLine + invNormCdf(calOver) * (sigmaTotal));
        const syncedScore = buildProjectedScore("CFB", {
          awayAbbr, homeAbbr, awayTeam, homeTeam,
          projTotal, calTotal: calTotSynced, rawHomeMargin: projHomeMargin, calHomeWinProb: calHomeWin, sigmaMargin
        });
        Object.assign(projScore, syncedScore);
        tgRec.projAwayScore = projScore.away; tgRec.projHomeScore = projScore.home; tgRec.projTotal = projScore.total;

        signals.push({
          sigKey: `${gameKey}|TOTAL|${tot.totalLine}`, gameKey, dateIso, sport: "CFB", espnId,
          marketCat: "GAME_LINE", marketType: "Total", matchup: matchupStr,
          awayTeam, homeTeam, awayLogo, homeLogo,
          pickLabel: `${pO ? "Over" : "Under"} ${tot.totalLine}`,
          playerName: "", statType: "", lineVal: tot.totalLine, side: pO ? "over" : "under",
          pmSlug: tot.slug, rawModelProb: r4(rawP), modelProb: r4(modelP),
          pmAsk: isFinite(ask) ? ask : null, pmBid: tot.bid0, pmSpread: tot.bboSpread,
          baseEdge: cls.netEdge, expRoi: cls.expRoi, tier: cls.tier,
          signalCategory: cls.category, categoryLabel: cls.categoryLabel,
          projScore, vis: { homeAbbr, awayAbbr, homeNet: hNet, awayNet: aNet, homeOff: hOff, awayOff: aOff, homeDef: hDef, awayDef: aDef, rawMargin: projHomeMargin, rawTotal: projTotal, neutral: isNeutral },
          distType: "normal_total", projMu: calTotSynced, projSigma: sigmaTotal,
          factors: [
            { label: "SOS Combined Scoring", impactPts: r2((projTotal - tot.totalLine) * s), detail: `Model projects ${projTotal} pts vs ${tot.totalLine}` },
            { label: "Defense Allowed", impactPts: r2(((hDef + aDef) / 2 - lgPpg) * s), detail: `${homeAbbr} allows ${hDef} · ${awayAbbr} allows ${aDef}` },
            { label: "Market Anchor Guardrail", impactPts: r2((modelP - rawP) * 24), detail: `Blends ${Math.round(shO.marketWeight * 100)}% PM-US prior (${shO.catStatus || "LEARNING"})` }
          ],
          whatIf: { label: "Red-zone / explosive play surge (+4.5 pts)", deltaMargin: 4.5 * s, deltaProb: 0.08 * s },
          shockTag: isNeutral ? "NEUTRAL BOWL" : "", featureVec, startMs, timeStr, isStarted: false
        });
      }
    }

    matchups.push({
      gameKey, dateIso, sport: "CFB", espnId, startMs, timeStr, status: stType,
      awayTeam, homeTeam, awayAbbr, homeAbbr, awayLogo, homeLogo, awayRecord, homeRecord,
      awayScore: null, homeScore: null, venue: comp.venue?.fullName || "",
      pmEventSlug: pmMl ? pmMl.evSlug : "",
      meta: (() => {
        const awayLast10 = Array.isArray(bA?.last10) ? bA.last10 : [];
        const homeLast10 = Array.isArray(bH?.last10) ? bH.last10 : [];
        const nuggets = buildTeamBroadcastNuggets({
          sport: "CFB", awayTeam, homeTeam, awayAbbr, homeAbbr, awayLast10, homeLast10,
          projTotal: projScore.total, projHomeMargin, isNeutral, venue: comp.venue?.fullName || ""
        });
        return {
          projHomeMargin, projTotal: projScore.total, projAwayScore: projScore.away, projHomeScore: projScore.home, projScore,
          awayNet: aNet, homeNet: hNet, neutralSite: isNeutral, shockCount: 0, awayLast10, homeLast10, nuggets
        };
      })()
    });
  }

  return {
    matchups, signals, shocks, trainingGames,
    pmSummary: `CFB: ${matchedToPm} PM bowls (${pmRes.summary}) · ${hasBrain ? `brain:${brainAsset.gamesAnalyzed}g/${brainAsset.teamCount}t` : "no brain yet"}${skippedLiveOrFinal ? ` · ${skippedLiveOrFinal} live/final hidden` : ""}`,
    maintenance: pmRes.maintenance
  };
}
