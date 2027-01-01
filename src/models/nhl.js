/**
 * src/models/nhl.js - Model #3: NHL Bivariate Poisson + Goalie GSAA Engine (V3.7)
 * - Strictly Pre-Game Only (`isPreGame(startMs, status, nowMs)`).
 * - Uses exact Bivariate Poisson (`poissonMatchProbs`) for ML (incl. OT/SO), Puck Line (-1.5/+1.5),
 *   and Game Total (including the +1 OT/SO goal on regulation ties).
 * - Powered by free GitHub Actions NHL Quant Brain (`public/data/nhl_brain.json`):
 *   SOS-adjusted Offense/Defense goals, Bayesian-shrunk Goalie GSAA, automatic B2B backup-goalie
 *   fatigue adjustment, live ESPN injury shocks, and 240-game blended Skater & Goalie props.
 */

import {
  DEFAULT_THETA, buildProjectedScore, clampP, classifySignalFull, extractEspnAthleteMeta, formatCstTime,
  invNormCdf, isPreGame, negBinOverProb, norm, playerMatch, poissonMatchProbs, poissonOverProb,
  r2, r3, r4, sgn, shrinkTowardMarket
} from "../math.js";
import { fetchPolymarketNhl, matchEventMarketToGame, resolveSideIsHome } from "../polymarket.js";
import { buildTeamBroadcastNuggets } from "../nuggets.js";


function computeNhlStreaks(pl, stat, line) {
  const hist = Array.isArray(pl?.hist) ? pl.hist : null;
  let vals = [];
  if (hist && hist.length) {
    if (stat === "Saves") {
      vals = hist.map((h) => Number(Array.isArray(h) ? h[0] : h));
    } else {
      const idx = stat === "SOG" ? 0 : (stat === "Goals" ? 1 : (stat === "Assists" ? 2 : 3));
      vals = hist.map((h) => Number(Array.isArray(h) ? (h[idx] ?? 0) : 0));
    }
  } else {
    const raw = Array.isArray(pl?.last10) ? pl.last10 : [];
    const keyMap = { SOG: "sog", Goals: "g", Assists: "a", Points: "p", Saves: "sv" };
    const k = keyMap[stat] || "sog";
    vals = raw.map((g) => Number(g[k] ?? 0));
  }
  let overStreak = 0, underStreak = 0;
  for (let i = vals.length - 1; i >= 0; i--) { if (vals[i] > line) overStreak++; else break; }
  for (let i = vals.length - 1; i >= 0; i--) { if (vals[i] < line) underStreak++; else break; }
  return { overStreak, underStreak, totalGames: vals.length };
}

function extractNhlPropLast10(pl, stat, line, pickOver) {
  const raw = Array.isArray(pl?.last10) ? pl.last10 : [];
  if (!raw.length) return [];
  const keyMap = { SOG: "sog", Goals: "g", Assists: "a", Points: "p", Saves: "sv" };
  const k = keyMap[stat] || "sog";
  return raw.map((g) => {
    const v = Number(g[k] ?? 0);
    const hit = pickOver ? v > line : v < line;
    return { d: g.d, o: g.o, v, hit: hit ? 1 : 0 };
  });
}


const ESPN_NHL = "https://site.api.espn.com/apis/site/v2/sports/hockey/nhl";

const NHL_ABBR_ALIAS = {
  LA: "LAK", LAK: "LAK", NJ: "NJD", NJD: "NJD", SJ: "SJS", SJS: "SJS",
  TB: "TBL", TBL: "TBL", MON: "MTL", MTL: "MTL", CLB: "CBJ", CBJ: "CBJ",
  UTAH: "UTA", UTA: "UTA", WAS: "WSH", WSH: "WSH", VEG: "VGK", VGK: "VGK",
  CAL: "CGY", CGY: "CGY", NAS: "NSH", NSH: "NSH", WIN: "WPG", WPG: "WPG"
};
function canonNhlAbbr(ab) {
  const s = String(ab || "").trim().toUpperCase();
  return NHL_ABBR_ALIAS[s] || s;
}

function espnNhlLogo(team) {
  if (!team) return "";
  let u = String(team.logo || (Array.isArray(team.logos) && team.logos[0]?.href) || "").trim();
  if (u.startsWith("//")) u = "https:" + u;
  else if (u.startsWith("http://")) u = "https://" + u.slice(7);
  if (/^https:\/\//i.test(u)) return u;
  const abbr = String(team.abbreviation || "").toLowerCase().replace(/[^a-z0-9]/g, "");
  return abbr ? `https://a.espncdn.com/i/teamlogos/nhl/500/${abbr}.png` : "";
}

async function fetchJsonSafe(url, budget) {
  if (budget && budget.take(1) < 1) return null;
  try {
    const r = await fetch(url, { headers: { "Accept": "application/json", "User-Agent": "MentalModels/3.7" } });
    if (!r.ok) return null;
    return await r.json();
  } catch {
    return null;
  }
}

function parseNhlStandings(json) {
  const map = {};
  let count = 0;
  if (!json) return { map, count };
  const walk = (node) => {
    if (!node || typeof node !== "object") return;
    if (Array.isArray(node.entries)) {
      for (const e of node.entries) {
        const tm = e.team;
        if (!tm) continue;
        const st = {};
        for (const s of (e.stats || [])) {
          const v = s.value != null ? Number(s.value) : Number(s.displayValue);
          if (s.name) st[s.name] = isFinite(v) ? v : s.displayValue;
          if (s.type) st[s.type] = isFinite(v) ? v : s.displayValue;
        }
        const gp = Math.max(1, Number(st.gamesPlayed || (Number(st.wins || 0) + Number(st.losses || 0) + Number(st.otLosses || 0)) || 1));
        const gf = Number(st.pointsFor ?? st.goalsFor ?? (gp * 3.05));
        const ga = Number(st.pointsAgainst ?? st.goalsAgainst ?? (gp * 3.05));
        const gpg = isFinite(gf) && gf > 10 ? r3(gf / gp) : 3.05;
        const gapg = isFinite(ga) && ga > 10 ? r3(ga / gp) : 3.05;
        const ab = canonNhlAbbr(tm.abbreviation);
        const rec = {
          abbr: ab,
          name: tm.displayName || tm.name || "",
          sosOff: gpg,
          sosDef: gapg,
          sosNet: r3(gpg - gapg),
          l10Pct: isFinite(Number(st.winPercent)) ? r3(Number(st.winPercent)) : 0.5,
          record: `${Number(st.wins || 0)}-${Number(st.losses || 0)}-${Number(st.otLosses || 0)}`
        };
        if (ab) { map[ab] = rec; count++; }
        if (rec.name) map[norm(rec.name)] = rec;
      }
    }
    if (node.standings && typeof node.standings === "object") walk(node.standings);
    if (Array.isArray(node.children)) node.children.forEach(walk);
  };
  walk(json);
  return { map, count };
}

const NHL_NAME_TO_ABBR = {
  "anaheim ducks": "ANA", "boston bruins": "BOS", "buffalo sabres": "BUF", "calgary flames": "CGY",
  "carolina hurricanes": "CAR", "chicago blackhawks": "CHI", "colorado avalanche": "COL", "columbus blue jackets": "CBJ",
  "dallas stars": "DAL", "detroit red wings": "DET", "edmonton oilers": "EDM", "florida panthers": "FLA",
  "los angeles kings": "LAK", "la kings": "LAK", "minnesota wild": "MIN", "montreal canadiens": "MTL",
  "nashville predators": "NSH", "new jersey devils": "NJD", "new york islanders": "NYI", "ny islanders": "NYI",
  "new york rangers": "NYR", "ny rangers": "NYR", "ottawa senators": "OTT", "philadelphia flyers": "PHI",
  "pittsburgh penguins": "PIT", "san jose sharks": "SJS", "seattle kraken": "SEA", "st louis blues": "STL",
  "tampa bay lightning": "TBL", "toronto maple leafs": "TOR", "utah hockey club": "UTA", "utah mammoth": "UTA",
  "vancouver canucks": "VAN", "vegas golden knights": "VGK", "washington capitals": "WSH", "winnipeg jets": "WPG"
};


function extractProbableGoalieFromComp(compSide) {
  const probs = Array.isArray(compSide?.probables) ? compSide.probables : [];
  for (const pr of probs) {
    const nm = String(pr?.athlete?.displayName || pr?.athlete?.fullName || pr?.displayName || "").trim();
    if (!nm) continue;
    const meta = extractEspnAthleteMeta(pr.athlete || pr, "nhl");
    const status = String(pr?.status?.name || pr?.status || pr?.shortDisplayName || "Probable").trim();
    const isConfirmed = /confirm|start/i.test(status);
    return { name: nm, playerId: meta.playerId, headshotUrl: meta.headshotUrl, confirmed: isConfirmed, status };
  }
  return null;
}

function extractGoalieFromSummary(sumJson, teamAbbr, canonFn) {
  if (!sumJson) return null;
  const hComps = sumJson.header?.competitions?.[0]?.competitors || [];
  for (const c of hComps) {
    if (canonFn(c?.team?.abbreviation) !== teamAbbr) continue;
    const g = extractProbableGoalieFromComp(c);
    if (g) return g;
  }
  for (const rTm of (sumJson.rosters || [])) {
    if (canonFn(rTm?.team?.abbreviation) !== teamAbbr) continue;
    for (const ent of (rTm.roster || [])) {
      const pos = String(ent?.position?.abbreviation || ent?.athlete?.position?.abbreviation || "").toUpperCase();
      if (pos === "G" && ent?.starter) {
        const nm = String(ent?.athlete?.displayName || ent?.athlete?.fullName || "").trim();
        if (nm) {
          const meta = extractEspnAthleteMeta(ent.athlete, "nhl");
          return { name: nm, playerId: meta.playerId, headshotUrl: meta.headshotUrl, confirmed: true, status: "Confirmed" };
        }
      }
    }
  }
  return null;
}

function parseNhlInjuries(json) {
  const byTeam = {};
  if (!json || !Array.isArray(json.injuries)) return byTeam;
  for (const grp of json.injuries) {
    const tName = norm(grp.displayName || grp.team?.displayName || "");
    const tAbbr = canonNhlAbbr(grp.team?.abbreviation || NHL_NAME_TO_ABBR[tName] || "");
    const list = [];
    for (const item of (grp.injuries || [])) {
      const statusRaw = String(item.status || "").trim();
      const low = statusRaw.toLowerCase();
      if (!low.includes("out") && !low.includes("ir") && !low.includes("doubtful") && !low.includes("questionable") && !low.includes("day-to-day") && !low.includes("suspend")) continue;
      const ath = item.athlete || {};
      const pName = String(ath.displayName || ath.fullName || "").trim();
      if (!pName) continue;
      const athMeta = extractEspnAthleteMeta(ath, "nhl");
      list.push({
        playerId: athMeta.playerId,
        headshotUrl: athMeta.headshotUrl,
        playerName: pName,
        position: String(ath.position?.abbreviation || ""),
        status: (low.includes("out") || low.includes("ir") || low.includes("suspend")) ? "OUT" : (low.includes("doubtful") ? "DOUBTFUL" : "QUESTIONABLE"),
        detail: String(item.shortComment || item.longComment || item.details?.type || statusRaw).slice(0, 140)
      });
    }
    if (tName) byTeam[tName] = list;
    if (tAbbr) byTeam[tAbbr] = list;
  }
  return byTeam;
}

function marketFairMid(askSide, askOpp) {
  if (!isFinite(askSide) || !isFinite(askOpp) || askSide <= 0.01 || askOpp <= 0.01) return NaN;
  const sum = askSide + askOpp;
  if (sum < 0.985 || sum > 1.20) return NaN;
  return r4(askSide / sum);
}

export async function runNhlModel(db, dateIso, ymd, prevDateYmd, weights, budget, brainAsset = null, catCalMap = {}) {
  const nowMs = Date.now();
  const hasBrain = Boolean(brainAsset && brainAsset.gamesAnalyzed > 30 && brainAsset.teams && Object.keys(brainAsset.teams).length >= 24);
  const brainTeams = hasBrain ? brainAsset.teams : {};
  const skaterPool = (hasBrain && brainAsset.players) ? brainAsset.players : {};
  const goaliePool = (hasBrain && brainAsset.goalies) ? brainAsset.goalies : {};
  const lgGpg = (hasBrain && isFinite(Number(brainAsset.leagueGpg))) ? Number(brainAsset.leagueGpg) : 3.05;

  const [sbToday, sbPrev, standingsJson, injuriesJson] = await Promise.all([
    fetchJsonSafe(`${ESPN_NHL}/scoreboard?dates=${ymd}`, budget),
    fetchJsonSafe(`${ESPN_NHL}/scoreboard?dates=${prevDateYmd}`, budget),
    hasBrain ? Promise.resolve(null) : fetchJsonSafe(`${ESPN_NHL}/standings`, budget),
    fetchJsonSafe(`${ESPN_NHL}/injuries`, budget)
  ]);

  const { map: standingsMap } = parseNhlStandings(standingsJson);
  const injMap = parseNhlInjuries(injuriesJson);

  const b2bTeams = new Set();
  for (const ev of (sbPrev?.events || [])) {
    for (const c of (ev.competitions?.[0]?.competitors || [])) {
      const ab = canonNhlAbbr(c.team?.abbreviation);
      if (ab) b2bTeams.add(ab);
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
      awayAbbr: canonNhlAbbr(awayC.team?.abbreviation),
      homeAbbr: canonNhlAbbr(homeC.team?.abbreviation),
      startMs
    });
  }

  const pmRes = todayGamesMeta.length
    ? await fetchPolymarketNhl(budget, todayGamesMeta)
    : { ok: true, maintenance: false, markets: [], summary: "0 pre-game slates remaining" };
  const pmMarkets = pmRes.markets || [];

  const matchups = [];
  const signals = [];
  const shocks = [];
  const perfectForm = [];
  const trainingGames = [];

  const calMl = catCalMap["NHL|GAME_LINE|ML"] || null;
  const calSp = catCalMap["NHL|GAME_LINE|Spread"] || null;
  const calTot = catCalMap["NHL|GAME_LINE|Total"] || null;

  let goalieSummaryFetches = 0;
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
    const awayAbbr = canonNhlAbbr(awayC.team?.abbreviation);
    const homeAbbr = canonNhlAbbr(homeC.team?.abbreviation);
    const awayLogo = espnNhlLogo(awayC.team);
    const homeLogo = espnNhlLogo(homeC.team);
    const awayRecord = awayC.records?.[0]?.summary || standingsMap[awayAbbr]?.record || "";
    const homeRecord = homeC.records?.[0]?.summary || standingsMap[homeAbbr]?.record || "";
    const timeStr = formatCstTime(startMs);
    const matchupStr = `${awayTeam} at ${homeTeam}`;
    const gameKey = `NHL|${dateIso}|${espnId || `${awayAbbr}_${homeAbbr}`}`;

    const aBase = brainTeams[awayAbbr] || standingsMap[awayAbbr] || standingsMap[norm(awayTeam)] || { sosOff: lgGpg, sosDef: lgGpg, sosNet: 0, l10Pct: 0.5, gamesLast4d: 0, starterGsaa: 0, backupGsaa: -0.20 };
    const hBase = brainTeams[homeAbbr] || standingsMap[homeAbbr] || standingsMap[norm(homeTeam)] || { sosOff: lgGpg, sosDef: lgGpg, sosNet: 0, l10Pct: 0.5, gamesLast4d: 0, starterGsaa: 0, backupGsaa: -0.20 };

    const aInjList = injMap[awayAbbr] || injMap[norm(awayTeam)] || [];
    const hInjList = injMap[homeAbbr] || injMap[norm(homeTeam)] || [];
    const awayB2b = b2bTeams.has(awayAbbr);
    const homeB2b = b2bTeams.has(homeAbbr);

    // Evaluate fresh skater & goalie injuries (with anti-double-counting via gpRecent/teamGpRecent!)
    const gameShocks = [];
    const evalNhlSideInj = (list, sideTeam, sideAbbr, sideLogo, oppLogo, isHome) => {
      let offLoss = 0, defLoss = 0;
      const teamGp = Number(brainAsset?.teamRecentGp?.[sideAbbr] || 0);
      for (const inj of list) {
        const nk = norm(inj.playerName);
        const sk = skaterPool[nk] || Object.values(skaterPool).find((x) => x && x.team === sideAbbr && x.name && playerMatch(x.name, nk)) || null;
        const go = goaliePool[nk] || Object.values(goaliePool).find((x) => x && x.team === sideAbbr && x.name && playerMatch(x.name, nk)) || null;
        const statusMult = inj.status === "OUT" ? 1.0 : (inj.status === "DOUBTFUL" ? 0.70 : 0.35);

        let freshness = 0.50;
        const rec = sk || go;
        if (rec && rec.gpRecent != null && rec.teamGpRecent >= 4) {
          const rate = rec.gpRecent / Math.max(1, rec.teamGpRecent);
          freshness = rate >= 0.65 ? 0.80 : (rate >= 0.30 ? 0.40 : 0.12);
        } else if (teamGp >= 5 && !rec) {
          freshness = 0.15; // Long-term IR already baked into team SOS!
        }

        if (go && go.gpTotal >= 4) {
          const rawG = Math.max(0.06, go.gsaaPerStart - (isHome ? (hBase.backupGsaa ?? -0.20) : (aBase.backupGsaa ?? -0.20)));
          const gDelta = r3(Math.min(0.45, rawG * statusMult * freshness));
          if (go.gsaaPerStart > 0.08) defLoss += gDelta;
          const isFreshShock = gDelta >= 0.14 && freshness >= 0.40;
          const oppTeamName = isHome ? awayTeam : homeTeam;
          const winShift = r3(gDelta * 0.14);
          gameShocks.push({
            shockKey: `${gameKey}|${nk}`, sport: "NHL", gameKey, matchup: matchupStr, team: sideTeam, oppTeam: oppTeamName,
            teamLogo: sideLogo, oppLogo, playerId: String(inj.playerId || go.id || ""), headshotUrl: String(inj.headshotUrl || ""),
            playerName: inj.playerName, position: "G",
            status: inj.status, severity: gDelta >= 0.22 ? "HIGH" : "MEDIUM",
            isFreshShock,
            startMs, timeStr, impactMag: r2(gDelta), impactUnit: "goals", winShiftPct: winShift,
            spreadDelta: isHome ? r2(-gDelta) : r2(gDelta),
            mlDelta: isHome ? -winShift : winShift,
            plainImpact: isFreshShock
              ? `Weakens ${sideTeam} defense by +${gDelta.toFixed(2)} goals allowed · Helps ${oppTeamName} (+${(winShift * 100).toFixed(1)}% win chance)`
              : `Starting goalie on ${sideTeam} injury report (${gDelta.toFixed(2)} goals residual · mostly priced in)`,
            summary: `Goalie ${inj.playerName} (${inj.status}) ${isFreshShock ? `downgrades ${sideTeam} goaltending by ~${gDelta.toFixed(2)} expected goals` : `listed on ${sideTeam} report (~${gDelta.toFixed(2)} xGA residual)`}${inj.detail ? ` · ${inj.detail}` : ""}`,
            teammates: [], linkedSigKey: ""
          });
        } else if (sk && (sk.points >= 0.55 || sk.toi >= 18.0)) {
          const sDelta = r3(Math.min(0.32, (sk.points * 0.22 + (sk.toi >= 21 ? 0.05 : 0)) * statusMult * freshness));
          if (sk.points >= 0.65 || sk.toi >= 19.5) offLoss += sDelta;
          const isFreshShock = sDelta >= 0.11 && freshness >= 0.40;
          if (isFreshShock || sk.points >= 0.65 || sk.toi >= 20.0) {
            const oppTeamName = isHome ? awayTeam : homeTeam;
            const winShift = r3(sDelta * 0.14);
            gameShocks.push({
              shockKey: `${gameKey}|${nk}`, sport: "NHL", gameKey, matchup: matchupStr, team: sideTeam, oppTeam: oppTeamName,
              teamLogo: sideLogo, oppLogo, playerId: String(inj.playerId || sk.id || ""), headshotUrl: String(inj.headshotUrl || ""),
              playerName: inj.playerName, position: sk.pos || inj.position,
              status: inj.status, severity: sDelta >= 0.18 ? "HIGH" : "MEDIUM",
              isFreshShock,
              startMs, timeStr, impactMag: r2(sDelta), impactUnit: "goals", winShiftPct: winShift,
              spreadDelta: isHome ? r2(-sDelta) : r2(sDelta),
              mlDelta: isHome ? -winShift : winShift,
              plainImpact: isFreshShock
                ? `Weakens ${sideTeam} offense by -${sDelta.toFixed(2)} goals · Helps ${oppTeamName} (+${(winShift * 100).toFixed(1)}% win chance)`
                : `Top skater on ${sideTeam} report (-${sDelta.toFixed(2)} goals residual · mostly priced into recent SOS)`,
              summary: `Key skater ${inj.playerName} (${inj.status}) ${isFreshShock ? `lowers ${sideTeam} expected scoring by ~${sDelta.toFixed(2)} goals` : `flagged on ${sideTeam} report (-${sDelta.toFixed(2)} xGF residual)`}${inj.detail ? ` · ${inj.detail}` : ""}`,
              teammates: [], linkedSigKey: ""
            });
          }
        }
      }
      return { offLoss: Math.min(0.45, r3(offLoss)), defLoss: Math.min(0.50, r3(defLoss)) };
    };

    const aInj = evalNhlSideInj(aInjList, awayTeam, awayAbbr, awayLogo, homeLogo, false);
    const hInj = evalNhlSideInj(hInjList, homeTeam, homeAbbr, homeLogo, awayLogo, true);
    const hasOutShock = gameShocks.some((sh) => sh.status === "OUT" && sh.isFreshShock !== false);

    // Confirmed / Probable Starting Goalie Detection (0 extra subrequests from scoreboard; <= 4 T-50m summary lookups!)
    let awayProbG = extractProbableGoalieFromComp(awayC);
    let homeProbG = extractProbableGoalieFromComp(homeC);
    const minsToPuckDrop = startMs ? ((startMs - nowMs) / 60000) : 999;
    if (espnId && (!awayProbG || !homeProbG) && minsToPuckDrop <= 50 && minsToPuckDrop > 0 && goalieSummaryFetches < 4 && budget && budget.remaining(10) >= 1) {
      goalieSummaryFetches++;
      const sumJson = await fetchJsonSafe(`${ESPN_NHL}/summary?event=${encodeURIComponent(espnId)}`, budget);
      if (sumJson) {
        if (!awayProbG) awayProbG = extractGoalieFromSummary(sumJson, awayAbbr, canonNhlAbbr);
        if (!homeProbG) homeProbG = extractGoalieFromSummary(sumJson, homeAbbr, canonNhlAbbr);
      }
    }

    const resolveGoalieDrag = (probG, isB2b, teamObj, sideTeam, sideAbbr, sideLogo, oppTeamName, oppLogo, sideInjDefLoss, isHome) => {
      const fatigue = (teamObj.gamesLast4d >= 3) ? 0.05 : 0;
      if (probG && probG.name) {
        const nk = norm(probG.name);
        const rec = goaliePool[nk] || Object.values(goaliePool).find((x) => x && x.team === sideAbbr && x.name && playerMatch(x.name, nk)) || null;
        if (rec && rec.gpTotal >= 3 && isFinite(Number(rec.gsaaPerStart))) {
          const baseStarter = Number(teamObj.starterGsaa ?? 0);
          const rawDelta = baseStarter - Number(rec.gsaaPerStart); // >0 means weaker backup starting!
          // Avoid double-counting if team's starter injury already penalized defLoss
          const netDelta = sideInjDefLoss > 0.08 ? Math.max(-0.22, rawDelta - sideInjDefLoss) : rawDelta;
          const weight = probG.confirmed ? 0.85 : 0.60;
          const adj = r3(Math.max(-0.28, Math.min(0.42, netDelta * weight)));
          if (adj >= 0.14 && !gameShocks.some((sh) => sh.shockKey === `${gameKey}|${nk}`)) {
            const winShift = r3(adj * 0.14);
            gameShocks.push({
              shockKey: `${gameKey}|G|${nk}`, sport: "NHL", gameKey, matchup: matchupStr, team: sideTeam, oppTeam: oppTeamName,
              teamLogo: sideLogo, oppLogo, playerId: String(probG.playerId || rec.id || ""), headshotUrl: String(probG.headshotUrl || ""),
              playerName: probG.name, position: "G",
              status: probG.confirmed ? "OUT" : "QUESTIONABLE",
              severity: adj >= 0.22 ? "HIGH" : "MEDIUM",
              isFreshShock: true,
              startMs, timeStr, impactMag: r2(adj), impactUnit: "goals", winShiftPct: winShift,
              spreadDelta: isHome ? r2(-adj) : r2(adj),
              mlDelta: isHome ? -winShift : winShift,
              plainImpact: `${probG.confirmed ? "Confirmed" : "Probable"} backup start (${probG.name}) adds +${adj.toFixed(2)} xGA for ${sideTeam} · Helps ${oppTeamName} (+${(winShift * 100).toFixed(1)}% win)`,
              summary: `🥅 ${probG.confirmed ? "Confirmed" : "Probable"} goalie ${probG.name} starts for ${sideTeam} (GSAA ${Number(rec.gsaaPerStart).toFixed(2)} vs starter ${baseStarter.toFixed(2)})`,
              teammates: [], linkedSigKey: ""
            });
          }
          return { drag: r3(adj + fatigue), label: `${probG.name} (${probG.confirmed ? "Confirmed" : "Prob"})` };
        }
        return { drag: fatigue, label: `${probG.name} (${probG.confirmed ? "Confirmed" : "Prob"})` };
      }
      // Fallback B2B backup-goalie probability adjustment when starter isn't announced yet
      if (!isB2b) return { drag: fatigue, label: "" };
      const diff = Math.max(0.08, Math.min(0.38, (teamObj.starterGsaa ?? 0) - (teamObj.backupGsaa ?? -0.18)));
      return { drag: r3((diff * 0.65) + fatigue), label: "B2B Backup Risk" };
    };

    const awayGInfo = resolveGoalieDrag(awayProbG, awayB2b, aBase, awayTeam, awayAbbr, awayLogo, homeTeam, homeLogo, aInj.defLoss, false);
    const homeGInfo = resolveGoalieDrag(homeProbG, homeB2b, hBase, homeTeam, homeAbbr, homeLogo, awayTeam, awayLogo, hInj.defLoss, true);
    const awayB2bGoalDrag = awayGInfo.drag;
    const homeB2bGoalDrag = homeGInfo.drag;
    const goalieMatchupNote = (awayGInfo.label || homeGInfo.label)
      ? `${awayAbbr}: ${awayGInfo.label || "TBD"} vs ${homeAbbr}: ${homeGInfo.label || "TBD"}`
      : "";

    const wSos = weights.w_net_rating ?? 0.92;
    const hcaGoals = hasBrain && isFinite(Number(brainAsset.empHca))
      ? r3(((weights.w_home_court ?? 0.22) * 0.4) + (Number(brainAsset.empHca) * 0.6))
      : (weights.w_home_court ?? 0.22);
    const formShift = ((hBase.l10Pct - aBase.l10Pct) * 0.35) * (weights.w_recent_form ?? 0.25);
    const restShift = ((awayB2b ? 1 : 0) - (homeB2b ? 1 : 0)) * (weights.w_rest_fatigue ?? 0.14);

    // Expected regulation Poisson goals for Home & Away
    const rawLamHome = lgGpg
      + ((hBase.sosOff - lgGpg) + (aBase.sosDef - lgGpg)) * wSos
      + (hcaGoals * 0.5) + (formShift * 0.5) + (restShift * 0.5)
      + awayB2bGoalDrag + aInj.defLoss - hInj.offLoss;

    const rawLamAway = lgGpg
      + ((aBase.sosOff - lgGpg) + (hBase.sosDef - lgGpg)) * wSos
      - (hcaGoals * 0.5) - (formShift * 0.5) - (restShift * 0.5)
      + homeB2bGoalDrag + hInj.defLoss - aInj.offLoss;

    const paceScale = weights.w_total_pace ?? 1.0;
    const lamHome = r3(Math.max(1.5, Math.min(5.0, rawLamHome * paceScale)));
    const lamAway = r3(Math.max(1.5, Math.min(5.0, rawLamAway * paceScale)));
    const projGoalDiff = r2(lamHome - lamAway);

    const pois = poissonMatchProbs(lamHome, lamAway, 0.515);
    const projFinalTotal = pois.expFinalTotal;

    const gamePm = pmMarkets.filter((pm) => pm.kind !== "prop" && matchEventMarketToGame(pm, awayTeam, homeTeam, awayAbbr, homeAbbr, startMs));
    const pmMl = gamePm.find((m) => m.kind === "ml");
    const pmSpreads = gamePm.filter((m) => m.kind === "spread");
    const pmTotals = gamePm.filter((m) => m.kind === "total");

    const featureVec = {
      netDiff: r3(hBase.sosNet - aBase.sosNet),
      hca: 1,
      formDiff: r3((hBase.l10Pct - aBase.l10Pct) * 3.0),
      restDiff: r2((awayB2b ? 1 : 0) - (homeB2b ? 1 : 0)),
      injDiff: r3((aInj.offLoss + aInj.defLoss) - (hInj.offLoss + hInj.defLoss))
    };

    const buildNhlFactors = (favorHome, mktInfo = null) => {
      const s = favorHome ? 1 : -1;
      const list = [
        { label: hasBrain ? "SOS Expected Goals" : "Season Goals Diff", impactPts: r2((hBase.sosNet - aBase.sosNet) * s), detail: `${homeAbbr} ${hBase.sosOff.toFixed(2)} GF / ${hBase.sosDef.toFixed(2)} GA vs ${awayAbbr} ${aBase.sosOff.toFixed(2)} / ${aBase.sosDef.toFixed(2)}` },
        { label: "Home Ice Advantage", impactPts: r2(hcaGoals * s), detail: `${homeTeam} at home (+${hcaGoals.toFixed(2)} xG)` },
        { label: goalieMatchupNote ? "Goalie Matchup & Rest" : "Rest & B2B Goalie Fatigue", impactPts: r2(((awayB2bGoalDrag - homeB2bGoalDrag) + restShift) * s), detail: goalieMatchupNote || ((awayB2b || homeB2b) ? `${awayB2b ? `${awayAbbr} B2B` : ""}${awayB2b && homeB2b ? " · " : ""}${homeB2b ? `${homeAbbr} B2B` : ""}` : "Both teams rested") },
        { label: "Injury / Goalie Shock", impactPts: r2(((aInj.defLoss - hInj.offLoss) - (hInj.defLoss - aInj.offLoss)) * s), detail: gameShocks.length ? gameShocks[0].summary : "Projected starters healthy" }
      ];
      if (mktInfo && mktInfo.marketWeight > 0) {
        list.push({
          label: "Market Anchor Guardrail",
          impactPts: r2((mktInfo.prob - mktInfo.rawProb) * 6.0),
          detail: `Blends ${Math.round(mktInfo.marketWeight * 100)}% PM-US prior (${mktInfo.catStatus || "LEARNING"})`
        });
      }
      return list;
    };

    const shockTag = gameShocks.length
      ? `${gameShocks[0].playerName} ${gameShocks[0].status}`
      : (awayB2b ? `${awayAbbr} B2B` : (homeB2b ? `${homeAbbr} B2B` : ""));

    const gameWhatIf = (pickHome) => ({
      label: "Simulate confirmed backup goalie swap (-0.30 xGA)",
      deltaMargin: pickHome ? -0.30 : 0.30,
      deltaProb: pickHome ? -0.048 : 0.048
    });

    // --- A. MONEYLINE (Includes OT/SO via Exact Bivariate Poisson) ---
    let mlHomeAsk = null, mlAwayAsk = null, mlSlug = "", mlBid = null, mlSpread = null;
    if (pmMl) {
      const o0IsHome = resolveSideIsHome(pmMl, homeTeam, awayTeam, { homeAbbr, awayAbbr });
      if (o0IsHome !== null) {
        mlSlug = pmMl.slug;
        mlSpread = pmMl.bboSpread;
        mlHomeAsk = o0IsHome ? pmMl.ask0 : pmMl.ask1;
        mlAwayAsk = o0IsHome ? pmMl.ask1 : pmMl.ask0;
        mlBid = pmMl.bid0;
      }
    }

    const fairHomeMl = marketFairMid(mlHomeAsk, mlAwayAsk);
    const shrinkH = shrinkTowardMarket(pois.pHomeWin, fairHomeMl, {
      bboSpread: mlSpread, hasConfirmedOutShock: hasOutShock, marketCat: "GAME_LINE", catCal: calMl
    });
    const calHomeWin = shrinkH.prob;
    const calAwayWin = r4(1 - calHomeWin);

    // Universal 6-Sport Projected Final Score for NHL (1-decimal expected goals synced to calHomeWin!)
    const projScore = buildProjectedScore("NHL", {
      awayAbbr, homeAbbr, awayTeam, homeTeam,
      projTotal: projFinalTotal, rawHomeMargin: projGoalDiff, calHomeWinProb: calHomeWin
    });

    // Log EVERY pre-tip NHL game into unbiased `training_games` ledger
    const tgRec = {
      trainKey: `NHL|${dateIso}|${espnId || `${awayAbbr}_${homeAbbr}`}`,
      dateIso, sport: "NHL", espnId, matchup: matchupStr, homeTeam, awayTeam,
      rawHomeProb: r4(pois.pHomeWin), calHomeProb: r4(calHomeWin), projHomeMargin: projGoalDiff,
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
    const mlRawP = pickHomeMl ? pois.pHomeWin : pois.pAwayWin;
    const mlAsk = pickHomeMl ? mlHomeAsk : mlAwayAsk;
    const mlSigKey = `${gameKey}|ML`;

    signals.push({
      sigKey: mlSigKey, gameKey, dateIso, sport: "NHL", espnId,
      marketCat: "GAME_LINE", marketType: "ML", matchup: matchupStr,
      awayTeam, homeTeam, awayLogo, homeLogo,
      pickLabel: `${pickHomeMl ? homeTeam : awayTeam} ML`,
      playerName: "", statType: "", lineVal: 0, side: pickHomeMl ? "home" : "away",
      pmSlug: mlSlug, rawModelProb: r4(mlRawP), modelProb: r4(mlModelP),
      pmAsk: isFinite(mlAsk) ? mlAsk : null, pmBid: mlBid, pmSpread: mlSpread,
      baseEdge: mlCls.netEdge, expRoi: mlCls.expRoi, tier: mlCls.tier,
      signalCategory: mlCls.category, categoryLabel: mlCls.categoryLabel,
      projScore, vis: { lamHome, lamAway, pTieReg: pois.pTieReg, homeAbbr, awayAbbr, homeOff: hBase.sosOff, homeDef: hBase.sosDef, awayOff: aBase.sosOff, awayDef: aBase.sosDef },
      distType: "normal_margin", projMu: pickHomeMl ? projGoalDiff : -projGoalDiff, projSigma: 2.35,
      factors: buildNhlFactors(pickHomeMl, { ...shrinkH, rawProb: mlRawP, prob: mlModelP }),
      whatIf: gameWhatIf(pickHomeMl), shockTag, featureVec, startMs, timeStr, isStarted: false
    });

    // --- B. PUCK LINE / SPREAD (Strict Single Main Line, Exact Poisson OT-Aware!) ---
    if (pmSpreads.length) {
      const validSp = pmSpreads.filter((sp) => isFinite(sp.ask0) && isFinite(sp.ask1) && sp.ask0 >= 0.20 && sp.ask0 <= 0.80);
      validSp.sort((a, b) => {
        const mA = a.evMainSpread != null ? Math.abs(Math.abs(a.line0) - a.evMainSpread) : Math.abs(Math.abs(a.line0) - 1.5);
        const mB = b.evMainSpread != null ? Math.abs(Math.abs(b.line0) - b.evMainSpread) : Math.abs(Math.abs(b.line0) - 1.5);
        if (Math.abs(mA - mB) > 0.25) return mA - mB;
        return Math.abs(a.ask0 - 0.5) - Math.abs(b.ask0 - 0.5);
      });
      const sp = validSp[0] || null;
      if (sp) {
        const t0Home = resolveSideIsHome(sp, homeTeam, awayTeam, { homeAbbr, awayAbbr, side0Override: sp.team0, side1Override: sp.team1 });
        if (t0Home !== null) {
          const homeLine = t0Home ? sp.line0 : sp.line1;
          const awayLine = -homeLine;
          const askHome = t0Home ? sp.ask0 : sp.ask1;
          const askAway = t0Home ? sp.ask1 : sp.ask0;

          const rawCovH = pois.probHomeSpread(homeLine);
          const fairCovH = marketFairMid(askHome, askAway);
          const shH = shrinkTowardMarket(rawCovH, fairCovH, {
            bboSpread: sp.bboSpread, hasConfirmedOutShock: hasOutShock, marketCat: "GAME_LINE", catCal: calSp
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
            sigKey: `${gameKey}|SPREAD|${line}`, gameKey, dateIso, sport: "NHL", espnId,
            marketCat: "GAME_LINE", marketType: "Spread", matchup: matchupStr,
            awayTeam, homeTeam, awayLogo, homeLogo,
            pickLabel: `${pickH ? homeTeam : awayTeam} ${sgn(line)}`,
            playerName: "", statType: "", lineVal: line, side: pickH ? "home" : "away",
            pmSlug: sp.slug, rawModelProb: r4(rawP), modelProb: r4(modelP),
            pmAsk: isFinite(ask) ? ask : null, pmBid: sp.bid0, pmSpread: sp.bboSpread,
            baseEdge: cls.netEdge, expRoi: cls.expRoi, tier: cls.tier,
            signalCategory: cls.category, categoryLabel: cls.categoryLabel,
            projScore, vis: { lamHome, lamAway, pTieReg: pois.pTieReg, homeAbbr, awayAbbr, homeOff: hBase.sosOff, homeDef: hBase.sosDef, awayOff: aBase.sosOff, awayDef: aBase.sosDef },
            distType: "normal_margin", projMu: pickH ? projGoalDiff : -projGoalDiff, projSigma: 2.35,
            factors: buildNhlFactors(pickH, { ...shH, rawProb: rawP, prob: modelP }),
            whatIf: gameWhatIf(pickH), shockTag, featureVec, startMs, timeStr, isStarted: false
          });
        }
      }
    }

    // --- C. GAME TOTAL (Strict Single Main Line, Exact Poisson + OT Goal!) ---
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
        const rawOver = pois.probTotalOver(tot.totalLine);
        const fairOver = marketFairMid(askOver, askUnder);
        const shO = shrinkTowardMarket(rawOver, fairOver, {
          bboSpread: tot.bboSpread, hasConfirmedOutShock: hasOutShock, marketCat: "GAME_LINE", catCal: calTot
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
        const calTotSynced = r2(tot.totalLine + invNormCdf(calOver) * (2.25));
        const syncedScore = buildProjectedScore("NHL", {
          awayAbbr, homeAbbr, awayTeam, homeTeam,
          projTotal: projFinalTotal, calTotal: calTotSynced, rawHomeMargin: projGoalDiff, calHomeWinProb: calHomeWin
        });
        Object.assign(projScore, syncedScore);
        tgRec.projAwayScore = projScore.away; tgRec.projHomeScore = projScore.home; tgRec.projTotal = projScore.total;

        signals.push({
          sigKey: `${gameKey}|TOTAL|${tot.totalLine}`, gameKey, dateIso, sport: "NHL", espnId,
          marketCat: "GAME_LINE", marketType: "Total", matchup: matchupStr,
          awayTeam, homeTeam, awayLogo, homeLogo,
          pickLabel: `${pickOver ? "Over" : "Under"} ${tot.totalLine}`,
          playerName: "", statType: "", lineVal: tot.totalLine, side: pickOver ? "over" : "under",
          pmSlug: tot.slug, rawModelProb: r4(rawP), modelProb: r4(modelP),
          pmAsk: isFinite(ask) ? ask : null, pmBid: tot.bid0, pmSpread: tot.bboSpread,
          baseEdge: cls.netEdge, expRoi: cls.expRoi, tier: cls.tier,
          signalCategory: cls.category, categoryLabel: cls.categoryLabel,
          projScore, vis: { lamHome, lamAway, pTieReg: pois.pTieReg, homeAbbr, awayAbbr, homeOff: hBase.sosOff, homeDef: hBase.sosDef, awayOff: aBase.sosOff, awayDef: aBase.sosDef },
          distType: "poisson", projMu: calTotSynced, projSigma: r2(Math.sqrt(Math.max(2, calTotSynced))),
          factors: [
            { label: "Poisson Expected Goals", impactPts: r2((projFinalTotal - tot.totalLine) * s), detail: `Model projects ${projFinalTotal.toFixed(2)} goals (incl. OT) vs ${tot.totalLine}` },
            { label: "Team Defense & Goalies", impactPts: r2(((hBase.sosDef + aBase.sosDef) / 2 - lgGpg) * s), detail: `${homeAbbr} ${hBase.sosDef.toFixed(2)} GA · ${awayAbbr} ${aBase.sosDef.toFixed(2)} GA` },
            { label: "Market Anchor Guardrail", impactPts: r2((modelP - rawP) * 6.0), detail: `Blends ${Math.round(shO.marketWeight * 100)}% PM-US prior (${shO.catStatus || "LEARNING"})` }
          ],
          whatIf: { label: "High-penalty / power-play game (+0.75 xG)", deltaMargin: 0.75 * s, deltaProb: 0.08 * s },
          shockTag, featureVec, startMs, timeStr, isStarted: false
        });
      }
    }

    // --- D. NHL PLAYER PROPS (SOG, Goals, Assists, Points via Poisson; Saves via NegBin) ---
    const teamPlayers = [];
    for (const poolObj of [skaterPool, goaliePool]) {
      for (const p of Object.values(poolObj || {})) {
        if (p.team !== awayAbbr && p.team !== homeAbbr) continue;
        const isHomeP = p.team === homeAbbr;
        const isOut = (isHomeP ? hInjList : aInjList).some((i) => i.status === "OUT" && playerMatch(p.name, i.playerName));
        if (isOut) continue;
        teamPlayers.push({
          ...p,
          oppDef: isHomeP ? aBase.sosDef : hBase.sosDef,
          oppOff: isHomeP ? aBase.sosOff : hBase.sosOff,
          oppName: isHomeP ? awayTeam : homeTeam,
          teamOffLoss: isHomeP ? hInj.offLoss : aInj.offLoss
        });
      }
    }

    const gameEvSlug = pmMl?.evSlug || gamePm[0]?.evSlug || "";
    const rawGameProps = pmMarkets.filter((pm) => {
      if (pm.kind !== "prop") return false;
      if (gameEvSlug && pm.evSlug) return pm.evSlug === gameEvSlug;
      return matchEventMarketToGame(pm, awayTeam, homeTeam, awayAbbr, homeAbbr, startMs);
    });

    // Primary 50/50 line ONLY per (player, stat) BEFORE edge evaluation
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

    // Scan ALL live NHL prop lines (including alternates) for 100% Recent Form streaks (>= 3 in a row)
    for (const pm of rawGameProps) {
      const pl = teamPlayers.find((p) => playerMatch(p.name, pm.playerNorm));
      if (!pl || (pm.stat === "Saves" && !pl.isGoalie) || (pm.stat !== "Saves" && pl.isGoalie)) continue;
      const stk = computeNhlStreaks(pl, pm.stat, pm.line);
      if (stk.overStreak < 3 && stk.underStreak < 3) continue;
      const baseVal = pm.stat === "SOG" ? pl.sog : (pm.stat === "Goals" ? pl.goals : (pm.stat === "Assists" ? pl.assists : (pm.stat === "Points" ? pl.points : pl.avgSaves)));
      if (!isFinite(baseVal) || baseVal <= 0.08) continue;
      const aO = pm.is0Over ? pm.ask0 : pm.ask1;
      const aU = pm.is0Over ? pm.ask1 : pm.ask0;
      const oppRatio = pm.stat === "Saves" ? (pl.oppOff / lgGpg) : (pl.oppDef / lgGpg);
      const oppFactor = clampP(1 + (oppRatio - 1) * 0.45, 0.92, 1.08);
      const mu = r2(baseVal * oppFactor);
      const dType = pm.stat === "Saves" ? "negbin" : "poisson";
      const rawO = dType === "negbin" ? negBinOverProb(pm.line, mu, 14.0) : poissonOverProb(pm.line, mu);
      const sigV = dType === "negbin" ? r2(Math.sqrt(mu + (mu * mu / 14.0))) : r2(Math.sqrt(Math.max(0.3, mu)));
      const fO = marketFairMid(aO, aU);
      const shPf = shrinkTowardMarket(rawO, fO, { bboSpread: pm.bboSpread, hasConfirmedOutShock: false, marketCat: "PROP", catCal: catCalMap[`NHL|PROP|${pm.stat}`] || null });
      const calO = shPf.prob, calU = r4(1 - calO);
      const wN = pm.wholeTarget || Math.ceil(pm.line);
      const addPf = (isOv, sLen) => {
        const pAsk = isOv ? aO : aU;
        if (!isFinite(pAsk)) return;
        const pMod = isOv ? calO : calU;
        const pCls = classifySignalFull(pMod, pAsk, DEFAULT_THETA);
        const pLbl = (pm.stat === "Goals" && wN === 1) ? (isOv ? `${pl.name} Anytime Goal` : `${pl.name} No Goal`) : (isOv ? `${pl.name} ${wN}+ ${pm.stat}` : `${pl.name} Under ${wN} ${pm.stat}`);
        const l10Arr = extractNhlPropLast10(pl, pm.stat, pm.line, isOv);
        perfectForm.push({
          pfKey: `${gameKey}|PF|${pm.slug}|${isOv ? "O" : "U"}`,
          sigKey: `${gameKey}|PROP|${pm.slug}`,
          gameKey, dateIso, sport: "NHL", espnId,
          marketCat: "PROP", marketType: pm.stat, statType: pm.stat,
          matchup: matchupStr, awayTeam, homeTeam, awayLogo, homeLogo,
          pickLabel: pLbl, lineVal: pm.line, wholeTarget: wN, side: isOv ? "over" : "under",
          playerName: pl.name, playerId: String(pl.id || ""), playerPos: String(pl.pos || (pl.isGoalie ? "G" : "")),
          playerTeam: String(pl.team || ""), playerTeamLogo: pl.team === homeAbbr ? homeLogo : awayLogo,
          playerOppAbbr: pl.team === homeAbbr ? awayAbbr : homeAbbr, playerIsHome: pl.team === homeAbbr,
          pmSlug: pm.slug, modelProb: r4(pMod), pmAsk: pAsk, pmSpread: pm.bboSpread,
          baseEdge: pCls.netEdge, expRoi: pCls.expRoi, tier: pCls.tier,
          signalCategory: pCls.category, categoryLabel: pCls.categoryLabel,
          streakLen: sLen, totalGames: stk.totalGames,
          projMu: mu, projSigma: sigV, distType: dType,
          vis: { playerAvg: r2(baseVal), adjMu: mu, stat: pm.stat, wholeTarget: wN, sampleGames: Number(pl.gpTotal || 10), oppName: pl.oppName, pLast10: l10Arr, l10Hits: l10Arr.filter((x) => x.hit === 1).length, l10N: l10Arr.length },
          factors: [],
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
      if (sampleN < 4) continue;

      let baseVal = 0;
      let distType = "poisson";
      if (pm.stat === "Saves") {
        if (!pl.isGoalie) continue;
        baseVal = pl.avgSaves;
        distType = "negbin";
      } else {
        if (pl.isGoalie) continue;
        if (pm.stat === "SOG") baseVal = pl.sog;
        else if (pm.stat === "Goals") baseVal = pl.goals;
        else if (pm.stat === "Assists") baseVal = pl.assists;
        else if (pm.stat === "Points") baseVal = pl.points;
      }
      if (!isFinite(baseVal) || baseVal <= 0.08) continue;

      const askOver = pm.is0Over ? pm.ask0 : pm.ask1;
      const askUnder = pm.is0Over ? pm.ask1 : pm.ask0;

      const oppRatio = pm.stat === "Saves" ? (pl.oppOff / lgGpg) : (pl.oppDef / lgGpg);
      const oppFactor = clampP(1 + (oppRatio - 1) * 0.45, 0.92, 1.08);
      const mu = r2(baseVal * oppFactor);

      let rawOver = 0.5, sigma = r2(Math.sqrt(Math.max(0.3, mu)));
      if (distType === "negbin") {
        rawOver = negBinOverProb(pm.line, mu, 14.0);
        sigma = r2(Math.sqrt(mu + (mu * mu / 14.0)));
      } else {
        rawOver = poissonOverProb(pm.line, mu);
      }

      const fairOver = marketFairMid(askOver, askUnder);
      // Anti-Misparsed-Contract Guardrail: if raw model disagrees with a tight liquid prop market by >32%
      // (e.g. a specialty power-play contract or line mismatch), reject rather than letting shrinkage create a fake edge!
      if (isFinite(fairOver) && Math.abs(rawOver - fairOver) > 0.32) continue;
      const shP = shrinkTowardMarket(rawOver, fairOver, {
        bboSpread: pm.bboSpread,
        hasConfirmedOutShock: false,
        marketCat: "PROP",
        sampleGames: sampleN,
        catCal: catCalMap[`NHL|PROP|${pm.stat}`] || null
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
      if (pm.stat === "Goals" && wholeN === 1) {
        pickLabel = pickOver ? `${pl.name} Anytime Goal` : `${pl.name} No Goal`;
      } else if (pickOver) {
        pickLabel = `${pl.name} ${wholeN}+ ${pm.stat}`;
      } else {
        pickLabel = `${pl.name} Under ${wholeN} ${pm.stat}`;
      }

      signals.push({
        sigKey: `${gameKey}|PROP|${pm.slug}`, gameKey, dateIso, sport: "NHL", espnId,
        marketCat: "PROP", marketType: pm.stat, matchup: matchupStr,
        awayTeam, homeTeam, awayLogo, homeLogo, pickLabel,
        playerName: pl.name, playerId: String(pl.id || ""), playerPos: String(pl.pos || (pl.isGoalie ? "G" : "")),
        playerTeam: String(pl.team || ""), playerTeamLogo: pl.team === homeAbbr ? homeLogo : awayLogo,
        playerOppAbbr: pl.team === homeAbbr ? awayAbbr : homeAbbr, playerIsHome: pl.team === homeAbbr,
        statType: pm.stat, lineVal: pm.line, side: pickOver ? "over" : "under",
        pmSlug: pm.slug, rawModelProb: r4(rawP), modelProb: r4(modelP),
        pmAsk: chosenAsk, pmBid: pm.bid0, pmSpread: pm.bboSpread,
        baseEdge: cls.netEdge, expRoi: cls.expRoi, tier: cls.tier,
        signalCategory: cls.category, categoryLabel: cls.categoryLabel,
        vis: (() => {
          const pLast10 = extractNhlPropLast10(pl, pm.stat, pm.line, pickOver);
          const hits = pLast10.filter((x) => x.hit === 1).length;
          if (pickOver && pLast10.length >= 6 && hits >= Math.ceil(pLast10.length * 0.7)) {
            const avg10 = r2(pLast10.reduce((a, b) => a + b.v, 0) / pLast10.length);
            propHeaters.push({ player: pl.name, stat: pm.stat, target: wholeN, hits, n: pLast10.length, avg: avg10 });
          }
          return { playerAvg: r2(baseVal), adjMu: mu, stat: pm.stat, wholeTarget: wholeN, sampleGames: sampleN, oppName: pl.oppName, pLast10, l10Hits: hits, l10N: pLast10.length };
        })(),
        distType, projMu: mu, projSigma: sigma,
        factors: [
          { label: "Rolling Baseline", impactPts: r2((baseVal - pm.line) * sDir), detail: `${pl.name} averages ${r2(baseVal)} ${pm.stat} over ${sampleN}g (line ${pm.line})` },
          { label: "Opponent Matchup", impactPts: r2(baseVal * (oppFactor - 1) * sDir), detail: `vs ${pl.oppName} (${pm.stat === "Saves" ? `${pl.oppOff.toFixed(2)} GF` : `${pl.oppDef.toFixed(2)} GA`})` },
          { label: "Market Anchor Guardrail", impactPts: r2((modelP - rawP) * 10), detail: `Blends ${Math.round(shP.marketWeight * 100)}% PM-US prior (${shP.catStatus || "LEARNING"})` }
        ],
        whatIf: { label: "Extra power-play ice time (+12%)", deltaMargin: r2(mu * 0.12 * sDir), deltaProb: r3(0.055 * sDir) },
        shockTag, featureVec, startMs, timeStr, isStarted: false
      });
    }

    for (const sh of gameShocks) { sh.linkedSigKey = mlSigKey; shocks.push(sh); }

    matchups.push({
      gameKey, dateIso, sport: "NHL", espnId, startMs, timeStr,
      status: stType, awayTeam, homeTeam, awayAbbr, homeAbbr,
      awayLogo, homeLogo, awayRecord, homeRecord,
      awayScore: null, homeScore: null,
      venue: comp.venue?.fullName || "",
      pmEventSlug: pmMl ? pmMl.evSlug : "",
      meta: (() => {
        const awayLast10 = Array.isArray(aBase?.last10) ? aBase.last10 : [];
        const homeLast10 = Array.isArray(hBase?.last10) ? hBase.last10 : [];
        propHeaters.sort((a, b) => (b.hits / b.n) - (a.hits / a.n));
        const nuggets = buildTeamBroadcastNuggets({
          sport: "NHL", awayTeam, homeTeam, awayAbbr, homeAbbr, awayLast10, homeLast10,
          projTotal: projScore.total, projHomeMargin: projGoalDiff, venue: comp.venue?.fullName || "",
          awayB2b, homeB2b,
          awayGames4d: aBase.gamesLast4d || 0, homeGames4d: hBase.gamesLast4d || 0,
          shocks: gameShocks, propHeaters
        });
        return {
          projHomeMargin: projGoalDiff, projTotal: projScore.total,
          projAwayScore: projScore.away, projHomeScore: projScore.home, projScore,
          awayNet: aBase.sosNet, homeNet: hBase.sosNet,
          awayB2b, homeB2b, shockCount: gameShocks.length, awayLast10, homeLast10, nuggets
        };
      })()
    });
  }

  const pCount = Object.keys(skaterPool).length + Object.keys(goaliePool).length;
  return {
    matchups,
    signals,
    shocks,
    perfectForm: perfectForm.sort((a, b) => (b.streakLen - a.streakLen) || (b.baseEdge - a.baseEdge)).slice(0, 100),
    trainingGames,
    pmSummary: `NHL: ${matchups.length} games (${pmRes.summary}) · ${hasBrain ? `brain:${brainAsset.gamesAnalyzed}g/${pCount}p` : "no brain yet"}${skippedLiveOrFinal ? ` · ${skippedLiveOrFinal} live/final hidden` : ""}`,
    maintenance: pmRes.maintenance
  };
}
