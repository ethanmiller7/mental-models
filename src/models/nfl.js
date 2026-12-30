/**
 * src/models/nfl.js - Model #5: NFL Engine (V4.0)
 * - Strictly Pre-Game Only (`isPreGame(startMs, status, nowMs)`).
 * - Key-Number Spread Model (`probNflSpreadCover`) accounting for NFL margin clustering at ±3, ±7, ±6, ±10, ±4.
 * - Calibrated Total & Margin `projScore` synced to BOTH ML and Total post-shrinkage probabilities.
 * - Live ESPN NFL Injury Shocks (QB1 / WR1 / RB1 / TE1 with anti-double-counting `gpRecent / teamGpRecent`).
 * - All 5 Official NFL Player Props:
 *     - Pass Yds (Gamma k=11.0), Rush Yds (Gamma k=4.0), Rec Yds (Gamma k=3.2)
 *     - Receptions (NegBin r=6.5)
 *     - Anytime TD (Poisson scrimmage TDs ONLY: rushTD + recTD, NEVER passing TDs!)
 * - Calibrated 56%–84% prop anchor + >32% anti-misparsed-prop rejection guardrail.
 */

import {
  DEFAULT_THETA, buildProjectedScore, clampP, classifySignalFull, extractEspnAthleteMeta, formatCstTime,
  gammaOverProb, invNormCdf, isPreGame, negBinOverProb, norm, playerMatch,
  poissonOverProb, probNflSpreadCover, probOverNormal, r2, r3, r4, sgn,
  shrinkTowardMarket
} from "../math.js";
import { fetchPolymarketNfl, matchEventMarketToGame, resolveSideIsHome } from "../polymarket.js";
import { buildTeamBroadcastNuggets } from "../nuggets.js";


function computeNflStreaks(pl, stat, line) {
  const hist = Array.isArray(pl?.hist) ? pl.hist : null;
  let vals = [];
  if (hist && hist.length) {
    const idx = stat === "Pass Yds" ? 0 : (stat === "Rush Yds" ? 1 : (stat === "Rec Yds" ? 2 : (stat === "Receptions" ? 3 : 4)));
    vals = hist.map((h) => Number(Array.isArray(h) ? (h[idx] ?? 0) : 0));
  } else {
    const raw = Array.isArray(pl?.last10) ? pl.last10 : [];
    const keyMap = { "Pass Yds": "py", "Rush Yds": "ry", "Rec Yds": "cy", Receptions: "rec", "Anytime TD": "td" };
    const k = keyMap[stat] || "ry";
    vals = raw.map((g) => Number(g[k] ?? 0));
  }
  let overStreak = 0, underStreak = 0;
  for (let i = vals.length - 1; i >= 0; i--) { if (vals[i] > line) overStreak++; else break; }
  for (let i = vals.length - 1; i >= 0; i--) { if (vals[i] < line) underStreak++; else break; }
  return { overStreak, underStreak, totalGames: vals.length };
}

function extractNflPropLast10(pl, stat, line, pickOver) {
  const raw = Array.isArray(pl?.last10) ? pl.last10 : [];
  if (!raw.length) return [];
  const keyMap = { "Pass Yds": "py", "Rush Yds": "ry", "Rec Yds": "cy", Receptions: "rec", "Anytime TD": "td" };
  const k = keyMap[stat] || "ry";
  return raw.map((g) => {
    const v = Number(g[k] ?? 0);
    const hit = pickOver ? v > line : v < line;
    return { d: g.d, o: g.o, v, hit: hit ? 1 : 0 };
  });
}


const ESPN_NFL = "https://site.api.espn.com/apis/site/v2/sports/football/nfl";

const NFL_ABBR_ALIAS = {
  WSH: "WAS", WAS: "WAS", JAC: "JAX", JAX: "JAX", LA: "LAR", LAR: "LAR", LVR: "LV", LV: "LV", SD: "LAC", LAC: "LAC"
};
function canonNflAbbr(ab) {
  const s = String(ab || "").trim().toUpperCase();
  return NFL_ABBR_ALIAS[s] || s;
}

function espnNflLogo(team) {
  if (!team) return "";
  let u = String(team.logo || (Array.isArray(team.logos) && team.logos[0]?.href) || "").trim();
  if (u.startsWith("//")) u = "https:" + u;
  else if (u.startsWith("http://")) u = "https://" + u.slice(7);
  if (/^https:\/\//i.test(u)) return u;
  const ab = String(team.abbreviation || "").toLowerCase().replace(/[^a-z0-9]/g, "");
  return ab ? `https://a.espncdn.com/i/teamlogos/nfl/500/${ab}.png` : "";
}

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

const NFL_NAME_TO_ABBR = {
  "arizona cardinals": "ARI", "atlanta falcons": "ATL", "baltimore ravens": "BAL", "buffalo bills": "BUF",
  "carolina panthers": "CAR", "chicago bears": "CHI", "cincinnati bengals": "CIN", "cleveland browns": "CLE",
  "dallas cowboys": "DAL", "denver broncos": "DEN", "detroit lions": "DET", "green bay packers": "GB",
  "houston texans": "HOU", "indianapolis colts": "IND", "jacksonville jaguars": "JAX", "kansas city chiefs": "KC",
  "las vegas raiders": "LV", "los angeles chargers": "LAC", "la chargers": "LAC", "los angeles rams": "LAR", "la rams": "LAR",
  "miami dolphins": "MIA", "minnesota vikings": "MIN", "new england patriots": "NE", "new orleans saints": "NO",
  "new york giants": "NYG", "ny giants": "NYG", "new york jets": "NYJ", "ny jets": "NYJ",
  "philadelphia eagles": "PHI", "pittsburgh steelers": "PIT", "san francisco 49ers": "SF", "seattle seahawks": "SEA",
  "tampa bay buccaneers": "TB", "tennessee titans": "TEN", "washington commanders": "WAS"
};

function parseNflInjuries(json) {
  const byTeam = {};
  if (!json || !Array.isArray(json.injuries)) return byTeam;
  for (const grp of json.injuries) {
    const tName = norm(grp.displayName || grp.team?.displayName || "");
    const tAbbr = canonNflAbbr(grp.team?.abbreviation || NFL_NAME_TO_ABBR[tName] || "");
    const list = [];
    for (const item of (grp.injuries || [])) {
      const statusRaw = String(item.status || "").trim();
      const low = statusRaw.toLowerCase();
      if (!low.includes("out") && !low.includes("ir") && !low.includes("doubtful") && !low.includes("questionable") && !low.includes("suspend")) continue;
      const ath = item.athlete || {};
      const pName = String(ath.displayName || ath.fullName || "").trim();
      if (!pName) continue;
      const athMeta = extractEspnAthleteMeta(ath, "nfl");
      list.push({
        playerId: athMeta.playerId,
        headshotUrl: athMeta.headshotUrl,
        playerName: pName,
        position: String(ath.position?.abbreviation || "").toUpperCase(),
        status: (low.includes("out") || low.includes("ir") || low.includes("suspend")) ? "OUT" : (low.includes("doubtful") ? "DOUBTFUL" : "QUESTIONABLE"),
        detail: String(item.shortComment || item.longComment || item.details?.type || statusRaw).slice(0, 140)
      });
    }
    if (tName) byTeam[tName] = list;
    if (tAbbr) byTeam[tAbbr] = list;
  }
  return byTeam;
}

function extractNflLeaders(compSide) {
  const out = [];
  for (const grp of (compSide?.leaders || [])) {
    for (const l of (grp.leaders || [])) {
      const nm = l.athlete?.displayName || l.athlete?.shortName || "";
      if (!nm) continue;
      const lm = extractEspnAthleteMeta(l.athlete, "nfl");
      out.push({ name: nm, id: lm.playerId, headshotUrl: lm.headshotUrl, pos: String(l.athlete?.position?.abbreviation || "").toUpperCase() });
    }
  }
  return out;
}

function marketFairMid(askSide, askOpp) {
  if (!isFinite(askSide) || !isFinite(askOpp) || askSide <= 0.01 || askOpp <= 0.01) return NaN;
  const sum = askSide + askOpp;
  if (sum < 0.985 || sum > 1.20) return NaN;
  return r4(askSide / sum);
}

export async function runNflModel(db, dateIso, ymd, prevDateYmd, weights, budget, brainAsset = null, catCalMap = {}) {
  const nowMs = Date.now();
  const hasBrain = Boolean(brainAsset && brainAsset.gamesAnalyzed >= 32 && brainAsset.teams && Object.keys(brainAsset.teams).length >= 28);
  const brainTeams = hasBrain ? brainAsset.teams : {};
  const playerPool = (hasBrain && brainAsset.players) ? brainAsset.players : {};
  const lgPpg = (hasBrain && isFinite(Number(brainAsset.leaguePpg))) ? Number(brainAsset.leaguePpg) : 22.5;

  const sbToday = await fetchJsonSafe(`${ESPN_NFL}/scoreboard?dates=${ymd}`, budget);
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
      awayAbbr: canonNflAbbr(awayC.team?.abbreviation),
      homeAbbr: canonNflAbbr(homeC.team?.abbreviation),
      startMs
    });
  }

  if (!todayGamesMeta.length) {
    return {
      matchups: [], signals: [], shocks: [], perfectForm: [], trainingGames: [],
      pmSummary: `NFL: 0 pre-game slates today · ${hasBrain ? `brain:${brainAsset.gamesAnalyzed}g/${Object.keys(playerPool).length}p` : "no brain yet"}${skippedLiveOrFinal ? ` · ${skippedLiveOrFinal} live/final hidden` : ""}`,
      maintenance: false
    };
  }

  const [injuriesJson, pmRes] = await Promise.all([
    fetchJsonSafe(`${ESPN_NFL}/injuries`, budget),
    fetchPolymarketNfl(budget, todayGamesMeta)
  ]);

  const injMap = parseNflInjuries(injuriesJson);
  const pmMarkets = pmRes.markets || [];

  const matchups = [];
  const signals = [];
  const shocks = [];
  const perfectForm = [];
  const trainingGames = [];

  const calMl = catCalMap["NFL|GAME_LINE|ML"] || null;
  const calSp = catCalMap["NFL|GAME_LINE|Spread"] || null;
  const calTot = catCalMap["NFL|GAME_LINE|Total"] || null;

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
    const awayTeam = awayC.team?.displayName || awayC.team?.name || "Away";
    const homeTeam = homeC.team?.displayName || homeC.team?.name || "Home";
    const awayAbbr = canonNflAbbr(awayC.team?.abbreviation);
    const homeAbbr = canonNflAbbr(homeC.team?.abbreviation);
    const awayLogo = espnNflLogo(awayC.team);
    const homeLogo = espnNflLogo(homeC.team);
    const awayRecord = awayC.records?.[0]?.summary || "";
    const homeRecord = homeC.records?.[0]?.summary || "";
    const isNeutral = Boolean(comp.neutralSite);
    const timeStr = formatCstTime(startMs);
    const matchupStr = `${awayTeam} at ${homeTeam}`;
    const gameKey = `NFL|${dateIso}|${espnId || `${awayAbbr}_${homeAbbr}`}`;

    const aBase = brainTeams[awayAbbr] || { sosNet: 0, sosOff: lgPpg, sosDef: lgPpg, l5Pct: 0.5, daysRest: 7 };
    const hBase = brainTeams[homeAbbr] || { sosNet: 0, sosOff: lgPpg, sosDef: lgPpg, l5Pct: 0.5, daysRest: 7 };

    const aLeaders = extractNflLeaders(awayC);
    const hLeaders = extractNflLeaders(homeC);
    const aInjList = injMap[awayAbbr] || injMap[norm(awayTeam)] || [];
    const hInjList = injMap[homeAbbr] || injMap[norm(homeTeam)] || [];

    const gameShocks = [];
    const evalNflSideInj = (list, sideTeam, sideAbbr, sideLogo, oppLogo, sideLeaders, isHome) => {
      let ptsLoss = 0;
      const teamGp = Number(brainAsset?.teamRecentGp?.[sideAbbr] || 0);
      const sideCands = [];

      for (const inj of list) {
        const nk = norm(inj.playerName);
        const prof = playerPool[nk] || Object.values(playerPool).find((x) => x && x.team === sideAbbr && x.name && playerMatch(x.name, nk)) || null;
        const ld = (sideLeaders || []).find((x) => playerMatch(x.name, nk)) || null;
        const pos = String(prof?.pos || inj.position || ld?.pos || "").toUpperCase();
        const statusMult = inj.status === "OUT" ? 1.0 : (inj.status === "DOUBTFUL" ? 0.72 : 0.30);

        let freshness = 0.55;
        if (prof && prof.gpRecent != null && prof.teamGpRecent >= 3) {
          const rate = prof.gpRecent / Math.max(1, prof.teamGpRecent);
          freshness = rate >= 0.65 ? 0.85 : (rate >= 0.35 ? 0.45 : 0.15);
        } else if (teamGp >= 4 && !prof) {
          freshness = 0.12;
        }

        // Strict calibrated spread impact ONLY from verified brain stats (keeps model math untouched!)
        let baseVal = 0;
        if (pos === "QB" && prof && prof.passAtt >= 18) baseVal = 4.6;
        else if (prof && prof.recYds >= 62) baseVal = 1.8;
        else if (prof && prof.rushYds >= 55) baseVal = 1.4;
        else if (prof && (prof.recYds >= 40 || prof.rushYds >= 35)) baseVal = 0.8;

        const impact = r2(baseVal * statusMult * freshness);
        if (impact >= 0.4) ptsLoss += impact;

        // Guaranteed game-day injury radar visibility for NFL starters, leaders & key skill positions!
        const isSkillPos = pos === "QB" || pos === "RB" || pos === "WR" || pos === "TE";
        const isKeyDefense = pos === "DE" || pos === "EDGE" || pos === "CB" || pos === "LB" || pos === "S" || pos === "DT";
        const showOnRadar =
          (baseVal >= 0.8) ||
          Boolean(ld) ||
          (pos === "QB") ||
          (isSkillPos && (Boolean(prof) || inj.status === "OUT" || inj.status === "DOUBTFUL")) ||
          (isKeyDefense && inj.status === "OUT" && Boolean(inj.headshotUrl || inj.playerId));

        if (showOnRadar) {
          const isFreshShock = impact >= 0.90 && freshness >= 0.40;
          const displayMag = impact > 0 ? impact : r2((pos === "QB" ? 1.5 : (isSkillPos ? 0.6 : 0.4)) * statusMult * freshness);
          const oppTeamName = isHome ? awayTeam : homeTeam;
          const winShift = r3(displayMag * 0.026);
          const rankScore = (isFreshShock ? 100 : 0) + (baseVal * 15) + (ld ? 12 : 0) + (pos === "QB" ? 10 : (isSkillPos ? 5 : 1)) + (inj.status === "OUT" ? 3 : 1);
          sideCands.push({
            rankScore,
            shock: {
              shockKey: `${gameKey}|${nk}`, sport: "NFL", gameKey, matchup: matchupStr, team: sideTeam, oppTeam: oppTeamName,
              teamLogo: sideLogo, oppLogo,
              playerId: String(inj.playerId || prof?.id || ld?.id || ""),
              headshotUrl: String(inj.headshotUrl || ld?.headshotUrl || ""),
              playerName: inj.playerName, position: pos,
              status: inj.status, severity: displayMag >= 2.0 ? "HIGH" : "MEDIUM",
              isFreshShock,
              startMs, timeStr, impactMag: displayMag, impactUnit: "pts", winShiftPct: winShift,
              spreadDelta: isHome ? r2(-displayMag) : r2(displayMag),
              mlDelta: isHome ? -winShift : winShift,
              plainImpact: isFreshShock
                ? `Weakens ${sideTeam} by ~${displayMag.toFixed(1)} pts · Helps ${oppTeamName} (+${(winShift * 100).toFixed(1)}% win chance)`
                : `Listed on ${sideTeam} game-day report (${displayMag.toFixed(1)} pts residual · mostly priced into ratings)`,
              summary: `${pos || "Starter"} ${inj.playerName} (${inj.status}) ${isFreshShock ? `lowers ${sideTeam} expected margin by ~${displayMag.toFixed(1)} pts` : `listed on ${sideTeam} injury report`}${inj.detail ? ` · ${inj.detail}` : ""}`,
              teammates: [], linkedSigKey: ""
            }
          });
        }
      }

      // Keep top 6 highest-impact injuries per NFL team so every game day populates cleanly without practice-squad clutter
      sideCands.sort((a, b) => b.rankScore - a.rankScore);
      for (const c of sideCands.slice(0, 6)) gameShocks.push(c.shock);
      return Math.min(6.5, r2(ptsLoss));
    };

    const aInjLoss = evalNflSideInj(aInjList, awayTeam, awayAbbr, awayLogo, homeLogo, aLeaders, false);
    const hInjLoss = evalNflSideInj(hInjList, homeTeam, homeAbbr, homeLogo, awayLogo, hLeaders, true);
    const hasOutShock = gameShocks.some((sh) => sh.status === "OUT" && sh.isFreshShock !== false);

    const restScore = (d) => (d >= 10 ? 0.9 : (d <= 5 ? -0.7 : 0));
    const restDiff = r2(restScore(hBase.daysRest ?? 7) - restScore(aBase.daysRest ?? 7));

    const netDiff = r2(hBase.sosNet - aBase.sosNet);
    const formDiff = r2(((hBase.l5Pct ?? 0.5) - (aBase.l5Pct ?? 0.5)) * 3.0);
    const injDiff = r2(aInjLoss - hInjLoss);
    const hcaFlag = isNeutral ? 0 : 1;

    const baseHca = hasBrain && isFinite(Number(brainAsset.empHca))
      ? r2(((weights.w_home_court ?? 1.90) * 0.4) + (Number(brainAsset.empHca) * 0.6))
      : (weights.w_home_court ?? 1.90);

    const fNet = netDiff * (weights.w_net_rating ?? 0.96);
    const fHca = hcaFlag * baseHca;
    const fForm = formDiff * (weights.w_recent_form ?? 0.25);
    const fRest = restDiff * (weights.w_rest_fatigue ?? 1.00);
    const fInj = injDiff * (weights.w_injury_shock ?? 1.00);

    const projHomeMargin = r2(fNet + fHca + fForm + fRest + fInj);
    const sigmaMargin = hasBrain && isFinite(Number(brainAsset.empSigmaMargin))
      ? Number(brainAsset.empSigmaMargin)
      : Number(weights.sigma_margin || 13.4);
    const sigmaTotal = hasBrain && isFinite(Number(brainAsset.empSigmaTotal))
      ? Number(brainAsset.empSigmaTotal)
      : Number(weights.sigma_total || 13.6);

    const expHomePts = lgPpg + ((hBase.sosOff - lgPpg) + (aBase.sosDef - lgPpg)) - (hInjLoss * 0.65);
    const expAwayPts = lgPpg + ((aBase.sosOff - lgPpg) + (hBase.sosDef - lgPpg)) - (aInjLoss * 0.65);
    const projTotal = r2(Math.max(26, Math.min(68, (expHomePts + expAwayPts) * (weights.w_total_pace ?? 1.0))));

    const rawHomeWin = probNflSpreadCover(0, projHomeMargin, sigmaMargin);
    const rawAwayWin = r4(1 - rawHomeWin);

    const gamePm = pmMarkets.filter((pm) => pm.kind !== "prop" && matchEventMarketToGame(pm, awayTeam, homeTeam, awayAbbr, homeAbbr, startMs));
    const pmMl = gamePm.find((m) => m.kind === "ml");
    const pmSpreads = gamePm.filter((m) => m.kind === "spread");
    const pmTotals = gamePm.filter((m) => m.kind === "total");

    const featureVec = { netDiff: r3(netDiff), hca: hcaFlag, formDiff: r3(formDiff), restDiff: r2(restDiff), injDiff: r2(injDiff) };

    let mlHomeAsk = null, mlAwayAsk = null, mlSlug = "", mlBid = null, mlSpread = null;
    if (pmMl) {
      const o0IsHome = resolveSideIsHome(pmMl, homeTeam, awayTeam, { homeAbbr, awayAbbr });
      if (o0IsHome !== null) {
        mlSlug = pmMl.slug; mlSpread = pmMl.bboSpread;
        mlHomeAsk = o0IsHome ? pmMl.ask0 : pmMl.ask1;
        mlAwayAsk = o0IsHome ? pmMl.ask1 : pmMl.ask0;
        mlBid = pmMl.bid0;
      }
    }
    const fairHomeMl = marketFairMid(mlHomeAsk, mlAwayAsk);
    const shrinkH = shrinkTowardMarket(rawHomeWin, fairHomeMl, {
      bboSpread: mlSpread, hasConfirmedOutShock: hasOutShock, marketCat: "GAME_LINE", catCal: calMl
    });
    const calHomeWin = shrinkH.prob;
    const calAwayWin = r4(1 - calHomeWin);

    let mainTot = null, calTotalVal = projTotal, totData = null;
    if (pmTotals.length) {
      const validTot = pmTotals.filter((t) => isFinite(t.ask0) && isFinite(t.ask1) && t.ask0 >= 0.25 && t.ask0 <= 0.75);
      validTot.sort((a, b) => {
        const mA = a.evMainTotal != null ? Math.abs(a.totalLine - a.evMainTotal) : 99;
        const mB = b.evMainTotal != null ? Math.abs(b.totalLine - b.evMainTotal) : 99;
        if (Math.abs(mA - mB) > 0.25) return mA - mB;
        return Math.abs(a.ask0 - 0.5) - Math.abs(b.ask0 - 0.5);
      });
      mainTot = validTot[0] || null;
      if (mainTot) {
        const askOver = mainTot.is0Over ? mainTot.ask0 : mainTot.ask1;
        const askUnder = mainTot.is0Over ? mainTot.ask1 : mainTot.ask0;
        const rawOver = probOverNormal(mainTot.totalLine, projTotal, sigmaTotal);
        const fairOver = marketFairMid(askOver, askUnder);
        const shO = shrinkTowardMarket(rawOver, fairOver, {
          bboSpread: mainTot.bboSpread, hasConfirmedOutShock: hasOutShock, marketCat: "GAME_LINE", catCal: calTot
        });
        calTotalVal = r2(mainTot.totalLine + invNormCdf(shO.prob) * sigmaTotal);
        totData = { mainTot, askOver, askUnder, rawOver, shO };
      }
    }

    const projScore = buildProjectedScore("NFL", {
      awayAbbr, homeAbbr, awayTeam, homeTeam,
      projTotal, calTotal: calTotalVal, rawHomeMargin: projHomeMargin, calHomeWinProb: calHomeWin, sigmaMargin
    });

    trainingGames.push({
      trainKey: `NFL|${dateIso}|${espnId || `${awayAbbr}_${homeAbbr}`}`,
      dateIso, sport: "NFL", espnId, matchup: matchupStr, homeTeam, awayTeam,
      rawHomeProb: r4(rawHomeWin), calHomeProb: r4(calHomeWin), projHomeMargin,
      pmHomeClose: isFinite(fairHomeMl) ? fairHomeMl : null, features: featureVec, startMs
    });

    const buildNflFactors = (favorHome, mktInfo = null) => {
      const s = favorHome ? 1 : -1;
      const list = [
        { label: "SOS Net Rating", impactPts: r2(fNet * s), detail: `${homeAbbr} ${sgn(hBase.sosNet)} vs ${awayAbbr} ${sgn(aBase.sosNet)}` },
        { label: isNeutral ? "Neutral Site" : "Home Field", impactPts: r2(fHca * s), detail: isNeutral ? "Neutral stadium (0 HCA)" : `${homeTeam} at home (+${baseHca})` },
        { label: "Rest & Recent Form", impactPts: r2((fRest + fForm) * s), detail: `${homeAbbr} ${hBase.daysRest ?? 7}d rest vs ${awayAbbr} ${aBase.daysRest ?? 7}d rest` },
        { label: "Injury Shock Impact", impactPts: r2(fInj * s), detail: gameShocks.length ? gameShocks[0].summary : "Key offensive starters active" }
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

    const shockTag = gameShocks.length ? `${gameShocks[0].playerName} ${gameShocks[0].status}` : (isNeutral ? "NEUTRAL SITE" : "");
    const buildGameWhatIf = () => ({
      label: "Late inactive / weather swing on picked side (-3.0 pts)",
      deltaMargin: -3.0,
      deltaProb: r3(-(3.0 / sigmaMargin) * 0.38)
    });

    // --- A. MONEYLINE ---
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
    const mlSigKey = `${gameKey}|ML`;

    signals.push({
      sigKey: mlSigKey, gameKey, dateIso, sport: "NFL", espnId,
      marketCat: "GAME_LINE", marketType: "ML", matchup: matchupStr,
      awayTeam, homeTeam, awayLogo, homeLogo,
      pickLabel: `${pickH ? homeTeam : awayTeam} ML`,
      playerName: "", statType: "", lineVal: 0, side: pickH ? "home" : "away",
      pmSlug: mlSlug, rawModelProb: r4(mlRawP), modelProb: r4(mlModelP),
      pmAsk: isFinite(mlAsk) ? mlAsk : null, pmBid: mlBid, pmSpread: mlSpread,
      baseEdge: mlCls.netEdge, expRoi: mlCls.expRoi, tier: mlCls.tier,
      signalCategory: mlCls.category, categoryLabel: mlCls.categoryLabel,
      projScore, vis: { homeAbbr, awayAbbr, homeNet: hBase.sosNet, awayNet: aBase.sosNet, homeOff: hBase.sosOff, awayOff: aBase.sosOff, homeDef: hBase.sosDef, awayDef: aBase.sosDef, rawMargin: projHomeMargin, rawTotal: projTotal, calTotal: calTotalVal, isKeyNum: true },
      distType: "normal_margin", projMu: pickH ? projHomeMargin : -projHomeMargin, projSigma: sigmaMargin,
      factors: buildNflFactors(pickH, { ...shrinkH, rawProb: mlRawP, prob: mlModelP }),
      whatIf: buildGameWhatIf(), shockTag, featureVec, startMs, timeStr, isStarted: false
    });

    // --- B. SPREAD (Strict Single Official Main Line + NFL Key-Number Model!) ---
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
          homeAbbr, awayAbbr, side0Override: sp.team0, side1Override: sp.team1
        });
        if (t0Home !== null) {
          const homeLine = t0Home ? sp.line0 : sp.line1;
          const awayLine = -homeLine;
          const askHome = t0Home ? sp.ask0 : sp.ask1;
          const askAway = t0Home ? sp.ask1 : sp.ask0;

          const rawCovH = probNflSpreadCover(homeLine, projHomeMargin, sigmaMargin);
          const fairCovH = marketFairMid(askHome, askAway);
          const shH = shrinkTowardMarket(rawCovH, fairCovH, {
            bboSpread: sp.bboSpread, hasConfirmedOutShock: hasOutShock, marketCat: "GAME_LINE", catCal: calSp
          });
          const calCovH = shH.prob;
          const calCovA = r4(1 - calCovH);

          const cSpH = classifySignalFull(calCovH, askHome, DEFAULT_THETA);
          const cSpA = classifySignalFull(calCovA, askAway, DEFAULT_THETA);
          let pSpH = calCovH >= calCovA;
          if (cSpH.playable && !cSpA.playable) pSpH = true;
          else if (cSpA.playable && !cSpH.playable) pSpH = false;
          else if (cSpH.playable && cSpA.playable) pSpH = cSpH.netEdge >= cSpA.netEdge;

          const cls = pSpH ? cSpH : cSpA;
          const line = pSpH ? homeLine : awayLine;
          const modelP = pSpH ? calCovH : calCovA;
          const rawP = pSpH ? rawCovH : r4(1 - rawCovH);
          const ask = pSpH ? askHome : askAway;

          signals.push({
            sigKey: `${gameKey}|SPREAD|${line}`, gameKey, dateIso, sport: "NFL", espnId,
            marketCat: "GAME_LINE", marketType: "Spread", matchup: matchupStr,
            awayTeam, homeTeam, awayLogo, homeLogo,
            pickLabel: `${pSpH ? homeTeam : awayTeam} ${sgn(line)}`,
            playerName: "", statType: "", lineVal: line, side: pSpH ? "home" : "away",
            pmSlug: sp.slug, rawModelProb: r4(rawP), modelProb: r4(modelP),
            pmAsk: isFinite(ask) ? ask : null, pmBid: sp.bid0, pmSpread: sp.bboSpread,
            baseEdge: cls.netEdge, expRoi: cls.expRoi, tier: cls.tier,
            signalCategory: cls.category, categoryLabel: cls.categoryLabel,
            projScore, vis: { homeAbbr, awayAbbr, homeNet: hBase.sosNet, awayNet: aBase.sosNet, homeOff: hBase.sosOff, awayOff: aBase.sosOff, homeDef: hBase.sosDef, awayDef: aBase.sosDef, rawMargin: projHomeMargin, rawTotal: projTotal, calTotal: calTotalVal, isKeyNum: true },
            distType: "normal_margin", projMu: pSpH ? projHomeMargin : -projHomeMargin, projSigma: sigmaMargin,
            factors: buildNflFactors(pSpH, { ...shH, rawProb: rawP, prob: modelP }),
            whatIf: buildGameWhatIf(), shockTag, featureVec, startMs, timeStr, isStarted: false
          });
        }
      }
    }

    // --- C. TOTAL ---
    if (totData) {
      const { mainTot: tot, askOver, askUnder, rawOver, shO } = totData;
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

      signals.push({
        sigKey: `${gameKey}|TOTAL|${tot.totalLine}`, gameKey, dateIso, sport: "NFL", espnId,
        marketCat: "GAME_LINE", marketType: "Total", matchup: matchupStr,
        awayTeam, homeTeam, awayLogo, homeLogo,
        pickLabel: `${pO ? "Over" : "Under"} ${tot.totalLine}`,
        playerName: "", statType: "", lineVal: tot.totalLine, side: pO ? "over" : "under",
        pmSlug: tot.slug, rawModelProb: r4(rawP), modelProb: r4(modelP),
        pmAsk: isFinite(ask) ? ask : null, pmBid: tot.bid0, pmSpread: tot.bboSpread,
        baseEdge: cls.netEdge, expRoi: cls.expRoi, tier: cls.tier,
        signalCategory: cls.category, categoryLabel: cls.categoryLabel,
        projScore, vis: { homeAbbr, awayAbbr, homeNet: hBase.sosNet, awayNet: aBase.sosNet, homeOff: hBase.sosOff, awayOff: aBase.sosOff, homeDef: hBase.sosDef, awayDef: aBase.sosDef, rawMargin: projHomeMargin, rawTotal: projTotal, calTotal: calTotalVal, isKeyNum: true },
        distType: "normal_total", projMu: calTotalVal, projSigma: sigmaTotal,
        factors: [
          { label: "SOS Combined Scoring", impactPts: r2((projTotal - tot.totalLine) * s), detail: `Raw ${projTotal} · Calibrated ${calTotalVal} vs ${tot.totalLine}` },
          { label: "Defense Allowed", impactPts: r2(((hBase.sosDef + aBase.sosDef) / 2 - lgPpg) * s), detail: `${homeAbbr} ${hBase.sosDef} PA · ${awayAbbr} ${aBase.sosDef} PA` },
          { label: "Market Anchor Guardrail", impactPts: r2((modelP - rawP) * 24), detail: `Blends ${Math.round(shO.marketWeight * 100)}% PM-US prior (${shO.catStatus || "LEARNING"})` }
        ],
        whatIf: { label: "Wind / dome shootout swing (+4.0 pts)", deltaMargin: 4.0 * s, deltaProb: 0.08 * s },
        shockTag, featureVec, startMs, timeStr, isStarted: false
      });
    }

    // --- D. NFL PLAYER PROPS ---
    const teamPlayers = [];
    for (const p of Object.values(playerPool || {})) {
      if (p.team !== awayAbbr && p.team !== homeAbbr) continue;
      const isHomeP = p.team === homeAbbr;
      const isOut = (isHomeP ? hInjList : aInjList).some((i) => i.status === "OUT" && playerMatch(p.name, i.playerName));
      if (isOut) continue;
      teamPlayers.push({
        ...p,
        oppDef: isHomeP ? aBase.sosDef : hBase.sosDef,
        oppName: isHomeP ? awayTeam : homeTeam
      });
    }

    const gameEvSlug = pmMl?.evSlug || gamePm[0]?.evSlug || "";
    const rawGameProps = pmMarkets.filter((pm) => {
      if (pm.kind !== "prop") return false;
      if (gameEvSlug && pm.evSlug) return pm.evSlug === gameEvSlug;
      return matchEventMarketToGame(pm, awayTeam, homeTeam, awayAbbr, homeAbbr, startMs);
    });

    const primaryPropByPlStat = new Map();
    const propHeaters = [];
    for (const pm of rawGameProps) {
      const askO = pm.is0Over ? pm.ask0 : pm.ask1;
      const askU = pm.is0Over ? pm.ask1 : pm.ask0;
      if (!isFinite(askO) || !isFinite(askU)) continue;
      if (askO < 0.22 || askO > 0.78) continue;
      const k = `${pm.playerNorm}|${pm.stat}`;
      const dist50 = Math.abs(askO - 0.5);
      const prev = primaryPropByPlStat.get(k);
      if (!prev || dist50 < prev.dist50) primaryPropByPlStat.set(k, { pm, dist50 });
    }

    // Scan ALL live NFL prop lines (including alternates) for 100% Recent Form streaks (>= 3 in a row)
    for (const pm of rawGameProps) {
      const pl = teamPlayers.find((p) => playerMatch(p.name, pm.playerNorm));
      if (!pl) continue;
      const stk = computeNflStreaks(pl, pm.stat, pm.line);
      if (stk.overStreak < 3 && stk.underStreak < 3) continue;
      let baseVal = 0, dType = "gamma", shapeK = 4.0;
      if (pm.stat === "Pass Yds") { baseVal = pl.passYds; dType = "gamma"; shapeK = 11.0; }
      else if (pm.stat === "Rush Yds") { baseVal = pl.rushYds; dType = "gamma"; shapeK = 4.0; }
      else if (pm.stat === "Rec Yds") { baseVal = pl.recYds; dType = "gamma"; shapeK = 3.2; }
      else if (pm.stat === "Receptions") { baseVal = pl.receptions; dType = "negbin"; }
      else if (pm.stat === "Anytime TD") { baseVal = pl.anytimeTd; dType = "poisson"; }
      if (!isFinite(baseVal) || baseVal <= 0.08) continue;
      const aO = pm.is0Over ? pm.ask0 : pm.ask1;
      const aU = pm.is0Over ? pm.ask1 : pm.ask0;
      const oppFactor = clampP(1 + ((pl.oppDef / lgPpg) - 1) * 0.40, 0.90, 1.10);
      const mu = r2(baseVal * oppFactor);
      let rawO = 0.5, sigV = r2(mu / Math.sqrt(shapeK));
      if (dType === "gamma") { rawO = gammaOverProb(pm.line, mu, shapeK); sigV = r2(mu / Math.sqrt(shapeK)); }
      else if (dType === "negbin") { rawO = negBinOverProb(pm.line, mu, 6.5); sigV = r2(Math.sqrt(mu + (mu * mu / 6.5))); }
      else { rawO = poissonOverProb(pm.line, mu); sigV = r2(Math.sqrt(Math.max(0.25, mu))); }
      const fO = marketFairMid(aO, aU);
      const shPf = shrinkTowardMarket(rawO, fO, { bboSpread: pm.bboSpread, hasConfirmedOutShock: false, marketCat: "PROP", catCal: catCalMap[`NFL|PROP|${pm.stat}`] || null });
      const calO = shPf.prob, calU = r4(1 - calO);
      const wN = pm.wholeTarget || Math.ceil(pm.line);
      const addPf = (isOv, sLen) => {
        const pAsk = isOv ? aO : aU;
        if (!isFinite(pAsk)) return;
        const pMod = isOv ? calO : calU;
        const pCls = classifySignalFull(pMod, pAsk, DEFAULT_THETA);
        const pLbl = (pm.stat === "Anytime TD" && wN === 1) ? (isOv ? `${pl.name} Anytime TD` : `${pl.name} No TD`) : (isOv ? `${pl.name} ${wN}+ ${pm.stat}` : `${pl.name} Under ${wN} ${pm.stat}`);
        const l10Arr = extractNflPropLast10(pl, pm.stat, pm.line, isOv);
        perfectForm.push({
          pfKey: `${gameKey}|PF|${pm.slug}|${isOv ? "O" : "U"}`,
          sigKey: `${gameKey}|PROP|${pm.slug}`,
          gameKey, dateIso, sport: "NFL", espnId,
          marketCat: "PROP", marketType: pm.stat, statType: pm.stat,
          matchup: matchupStr, awayTeam, homeTeam, awayLogo, homeLogo,
          pickLabel: pLbl, lineVal: pm.line, wholeTarget: wN, side: isOv ? "over" : "under",
          playerName: pl.name, playerId: String(pl.id || ""), playerPos: String(pl.pos || ""),
          playerTeam: String(pl.team || ""), playerTeamLogo: pl.team === homeAbbr ? homeLogo : awayLogo,
          playerOppAbbr: pl.team === homeAbbr ? awayAbbr : homeAbbr, playerIsHome: pl.team === homeAbbr,
          pmSlug: pm.slug, modelProb: r4(pMod), pmAsk: pAsk, pmSpread: pm.bboSpread,
          baseEdge: pCls.netEdge, expRoi: pCls.expRoi, tier: pCls.tier,
          signalCategory: pCls.category, categoryLabel: pCls.categoryLabel,
          streakLen: sLen, totalGames: stk.totalGames,
          projMu: mu, projSigma: sigV, distType: dType,
          vis: { playerAvg: r2(baseVal), adjMu: mu, stat: pm.stat, wholeTarget: wN, sampleGames: Number(pl.gpTotal || 8), oppName: pl.oppName, shapeK, pLast10: l10Arr, l10Hits: l10Arr.filter((x) => x.hit === 1).length, l10N: l10Arr.length },
          factors: [
            { label: "Rolling Baseline", impactPts: r2((baseVal - pm.line) * (isOv ? 1 : -1)), detail: `${pl.name} averages ${r2(baseVal)} ${pm.stat} (line ${pm.line})` },
            { label: "Market Anchor Guardrail", impactPts: r2((pMod - (isOv ? rawO : r4(1 - rawO))) * 10), detail: `Blends ${Math.round(shPf.marketWeight * 100)}% PM-US prior` }
          ],
          startMs, timeStr, isStarted: false
        });
      };
      if (stk.overStreak >= 3) addPf(true, stk.overStreak);
      if (stk.underStreak >= 3) addPf(false, stk.underStreak);
    }

    for (const { pm } of primaryPropByPlStat.values()) {
      const pl = teamPlayers.find((p) => playerMatch(p.name, pm.playerNorm));
      if (!pl) continue;
      const sampleN = pl.gpTotal ?? pl.gpRecent ?? 0;
      if (sampleN < 3) continue;

      let baseVal = 0, distType = "gamma", shapeK = 4.0;
      if (pm.stat === "Pass Yds") { baseVal = pl.passYds; distType = "gamma"; shapeK = 11.0; }
      else if (pm.stat === "Rush Yds") { baseVal = pl.rushYds; distType = "gamma"; shapeK = 4.0; }
      else if (pm.stat === "Rec Yds") { baseVal = pl.recYds; distType = "gamma"; shapeK = 3.2; }
      else if (pm.stat === "Receptions") { baseVal = pl.receptions; distType = "negbin"; }
      else if (pm.stat === "Anytime TD") { baseVal = pl.anytimeTd; distType = "poisson"; }
      if (!isFinite(baseVal) || baseVal <= 0.08) continue;

      const askOver = pm.is0Over ? pm.ask0 : pm.ask1;
      const askUnder = pm.is0Over ? pm.ask1 : pm.ask0;

      const oppFactor = clampP(1 + ((pl.oppDef / lgPpg) - 1) * 0.40, 0.90, 1.10);
      const mu = r2(baseVal * oppFactor);

      let rawOver = 0.5, sigma = r2(mu / Math.sqrt(shapeK));
      if (distType === "gamma") {
        rawOver = gammaOverProb(pm.line, mu, shapeK);
        sigma = r2(mu / Math.sqrt(shapeK));
      } else if (distType === "negbin") {
        rawOver = negBinOverProb(pm.line, mu, 6.5);
        sigma = r2(Math.sqrt(mu + (mu * mu / 6.5)));
      } else {
        rawOver = poissonOverProb(pm.line, mu);
        sigma = r2(Math.sqrt(Math.max(0.25, mu)));
      }

      const fairOver = marketFairMid(askOver, askUnder);
      if (isFinite(fairOver) && Math.abs(rawOver - fairOver) > 0.32) continue;

      const shP = shrinkTowardMarket(rawOver, fairOver, {
        bboSpread: pm.bboSpread, hasConfirmedOutShock: false, marketCat: "PROP",
        sampleGames: sampleN, catCal: catCalMap[`NFL|PROP|${pm.stat}`] || null
      });
      const calOver = shP.prob;
      const calUnder = r4(1 - calOver);

      const cO = classifySignalFull(calOver, askOver, DEFAULT_THETA);
      const cU = classifySignalFull(calUnder, askUnder, DEFAULT_THETA);
      let pickOver = calOver >= calUnder;
      if (cO.playable && !cU.playable) pickOver = true;
      else if (cU.playable && !cO.playable) pickOver = false;
      else if (cO.playable && cU.playable) pickOver = cO.netEdge >= cU.netEdge;

      const cls = pickOver ? cO : cU;
      const chosenAsk = pickOver ? askOver : askUnder;
      const modelP = pickOver ? calOver : calUnder;
      const rawP = pickOver ? rawOver : r4(1 - rawOver);
      const sDir = pickOver ? 1 : -1;

      const wholeN = pm.wholeTarget || Math.ceil(pm.line);
      let pickLabel = "";
      if (pm.stat === "Anytime TD" && wholeN === 1) {
        pickLabel = pickOver ? `${pl.name} Anytime TD` : `${pl.name} No TD`;
      } else if (pickOver) {
        pickLabel = `${pl.name} ${wholeN}+ ${pm.stat}`;
      } else {
        pickLabel = `${pl.name} Under ${wholeN} ${pm.stat}`;
      }

      signals.push({
        sigKey: `${gameKey}|PROP|${pm.slug}`, gameKey, dateIso, sport: "NFL", espnId,
        marketCat: "PROP", marketType: pm.stat, matchup: matchupStr,
        awayTeam, homeTeam, awayLogo, homeLogo, pickLabel,
        playerName: pl.name, playerId: String(pl.id || ""), playerPos: String(pl.pos || ""),
        playerTeam: String(pl.team || ""), playerTeamLogo: pl.team === homeAbbr ? homeLogo : awayLogo,
        playerOppAbbr: pl.team === homeAbbr ? awayAbbr : homeAbbr, playerIsHome: pl.team === homeAbbr,
        statType: pm.stat, lineVal: pm.line, side: pickOver ? "over" : "under",
        pmSlug: pm.slug, rawModelProb: r4(rawP), modelProb: r4(modelP),
        pmAsk: chosenAsk, pmBid: pm.bid0, pmSpread: pm.bboSpread,
        baseEdge: cls.netEdge, expRoi: cls.expRoi, tier: cls.tier,
        signalCategory: cls.category, categoryLabel: cls.categoryLabel,
        vis: (() => {
          const pLast10 = extractNflPropLast10(pl, pm.stat, pm.line, pickOver);
          const hits = pLast10.filter((x) => x.hit === 1).length;
          if (pickOver && pLast10.length >= 5 && hits >= Math.ceil(pLast10.length * 0.7)) {
            const avg10 = r2(pLast10.reduce((a, b) => a + b.v, 0) / pLast10.length);
            propHeaters.push({ player: pl.name, stat: pm.stat, target: wholeN, hits, n: pLast10.length, avg: avg10 });
          }
          return { playerAvg: r2(baseVal), adjMu: mu, stat: pm.stat, wholeTarget: wholeN, sampleGames: sampleN, oppName: pl.oppName, shapeK, pLast10, l10Hits: hits, l10N: pLast10.length };
        })(),
        distType, projMu: mu, projSigma: sigma,
        factors: [
          { label: "Rolling Baseline", impactPts: r2((baseVal - pm.line) * sDir), detail: `${pl.name} averages ${r2(baseVal)} ${pm.stat} over ${sampleN}g (line ${pm.line})` },
          { label: "Opponent Defense", impactPts: r2(baseVal * (oppFactor - 1) * sDir), detail: `vs ${pl.oppName} (${pl.oppDef} PA/g)` },
          { label: "Market Anchor Guardrail", impactPts: r2((modelP - rawP) * 10), detail: `Blends ${Math.round(shP.marketWeight * 100)}% PM-US prior (${shP.catStatus || "LEARNING"})` }
        ],
        whatIf: { label: "Game-script volume bump (+12%)", deltaMargin: r2(mu * 0.12 * sDir), deltaProb: r3(0.06 * sDir) },
        shockTag, featureVec, startMs, timeStr, isStarted: false
      });
    }

    for (const sh of gameShocks) { sh.linkedSigKey = mlSigKey; shocks.push(sh); }

    matchups.push({
      gameKey, dateIso, sport: "NFL", espnId, startMs, timeStr, status: stType,
      awayTeam, homeTeam, awayAbbr, homeAbbr, awayLogo, homeLogo, awayRecord, homeRecord,
      awayScore: null, homeScore: null, venue: comp.venue?.fullName || "",
      pmEventSlug: pmMl ? pmMl.evSlug : "",
      meta: (() => {
        const awayLast10 = Array.isArray(aBase?.last10) ? aBase.last10 : [];
        const homeLast10 = Array.isArray(hBase?.last10) ? hBase.last10 : [];
        propHeaters.sort((a, b) => (b.hits / b.n) - (a.hits / a.n));
        const nuggets = buildTeamBroadcastNuggets({
          sport: "NFL", awayTeam, homeTeam, awayAbbr, homeAbbr, awayLast10, homeLast10,
          projTotal: projScore.total, projHomeMargin, isNeutral, venue: comp.venue?.fullName || "",
          awayDaysRest: aBase.daysRest ?? 7, homeDaysRest: hBase.daysRest ?? 7,
          shocks: gameShocks, propHeaters
        });
        return {
          projHomeMargin, projTotal: projScore.total, projAwayScore: projScore.away, projHomeScore: projScore.home, projScore,
          awayNet: aBase.sosNet, homeNet: hBase.sosNet, shockCount: gameShocks.length, awayLast10, homeLast10, nuggets
        };
      })()
    });
  }

  return {
    matchups, signals, shocks, perfectForm: perfectForm.sort((a, b) => (b.streakLen - a.streakLen) || (b.baseEdge - a.baseEdge)).slice(0, 100), trainingGames,
    pmSummary: `NFL: ${matchups.length} games (${pmRes.summary}) · ${hasBrain ? `brain:${brainAsset.gamesAnalyzed}g/${Object.keys(playerPool).length}p` : "no brain yet"}${skippedLiveOrFinal ? ` · ${skippedLiveOrFinal} live/final hidden` : ""}`,
    maintenance: pmRes.maintenance
  };
}
