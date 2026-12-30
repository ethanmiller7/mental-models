/**
 * src/models/nba.js - Mental Models V3.3 NBA Engine
 * Upgrades:
 *  - Bayesian Market Shrinkage (anti-fake-edge guardrail) toward tight Polymarket US fair midpoints.
 *  - Complete 6-Category classification (`FAVORITE_EDGE`, `UNDERDOG_VALUE`, `LONGSHOT_WATCH`,
 *    `LIKELY_WINNER_OVERPRICED`, `COIN_FLIP_PASS`, `PASS_NO_EDGE`) + Expected ROI.
 *  - Projected final scores on every matchup (`projAwayScore`, `projHomeScore`).
 *  - Whole-number NBA prop labels (`25+ PTS` with `Over 24.5` clarity).
 *  - Full-slate `trainingGames[]` export so self-learning trains on 100% of NBA games (zero selection bias).
 *  - Ready hook for GitHub Actions `data/nba_brain.json` (SOS ratings + rolling L10 player logs in Step 2).
 */

import { kvGetJson, kvSetJson } from "../db.js";
import {
  DEFAULT_THETA, buildProjectedScore, clampP, classifySignalFull, extractEspnAthleteMeta, formatCstTime, invNormCdf, isPreGame,
  negBinOverProb, norm, playerMatch, poissonOverProb, probOverNormal, probSpreadCover,
  r2, r3, r4, sgn, shrinkTowardMarket, tokMatch
} from "../math.js";
import { fetchPolymarketNba, matchEventMarketToGame, resolveSideIsHome } from "../polymarket.js";
import { buildTeamBroadcastNuggets } from "../nuggets.js";


function computeNbaStreaks(pl, stat, line) {
  const hist = Array.isArray(pl?.hist) ? pl.hist : null;
  let vals = [];
  if (hist && hist.length) {
    vals = hist.map((h) => {
      if (stat === "PTS") return Number(h[0] ?? 0);
      if (stat === "REB") return Number(h[1] ?? 0);
      if (stat === "AST") return Number(h[2] ?? 0);
      if (stat === "3PM") return Number(h[3] ?? 0);
      if (stat === "PRA") return Number(h[0] ?? 0) + Number(h[1] ?? 0) + Number(h[2] ?? 0);
      if (stat === "DD") return Number(h[4] ?? 0);
      if (stat === "TD") return Number(h[5] ?? 0);
      return 0;
    });
  } else {
    const raw = Array.isArray(pl?.last10) ? pl.last10 : [];
    const keyMap = { PTS: "pts", REB: "reb", AST: "ast", "3PM": "tpm", PRA: "pra", DD: "dd", TD: "td" };
    const k = keyMap[stat] || "pts";
    vals = raw.map((g) => Number(g[k] ?? 0));
  }
  const isBin = stat === "DD" || stat === "TD";
  let overStreak = 0, underStreak = 0;
  for (let i = vals.length - 1; i >= 0; i--) {
    const ok = isBin ? (vals[i] >= 1) : (vals[i] > line);
    if (ok) overStreak++; else break;
  }
  for (let i = vals.length - 1; i >= 0; i--) {
    const ok = isBin ? (vals[i] === 0) : (vals[i] < line);
    if (ok) underStreak++; else break;
  }
  return { overStreak, underStreak, totalGames: vals.length };
}

function extractNbaPropLast10(pl, stat, line, pickOver) {
  const raw = Array.isArray(pl?.last10) ? pl.last10 : [];
  if (!raw.length) return [];
  const keyMap = { PTS: "pts", REB: "reb", AST: "ast", "3PM": "tpm", PRA: "pra", DD: "dd", TD: "td" };
  const k = keyMap[stat] || "pts";
  return raw.map((g) => {
    const v = Number(g[k] ?? 0);
    const hit = (stat === "DD" || stat === "TD") ? (pickOver ? v >= 1 : v === 0) : (pickOver ? v > line : v < line);
    return { d: g.d, o: g.o, v, hit: hit ? 1 : 0 };
  });
}


const ESPN_NBA = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba";
const ESPN_STANDINGS = "https://site.api.espn.com/apis/v2/sports/basketball/nba/standings";
const ESPN_BY_ATHLETE_BASE = "https://site.web.api.espn.com/apis/common/v3/sports/basketball/nba/statistics/byathlete";

const ABBR_ALIAS = {
  GS: "GSW", GSW: "GSW", NO: "NOP", NOP: "NOP", NY: "NYK", NYK: "NYK",
  SA: "SAS", SAS: "SAS", UTAH: "UTA", UTA: "UTA", WSH: "WAS", WAS: "WAS",
  PHX: "PHX", PHO: "PHX", BKN: "BKN", BRK: "BKN"
};
function canonAbbr(ab) {
  const s = String(ab || "").trim().toUpperCase();
  return ABBR_ALIAS[s] || s;
}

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
    const r = await fetch(url, { headers: { "Accept": "application/json", "User-Agent": "MentalModels/3.5" } });
    if (!r.ok) return null;
    return await r.json();
  } catch {
    return null;
  }
}

function parseStandingsMap(json) {
  const map = {};
  const uniqueTeams = new Set();
  if (!json) return { map, count: 0 };

  const walk = (node) => {
    if (!node || typeof node !== "object") return;
    if (Array.isArray(node.entries)) {
      for (const e of node.entries) {
        const tm = e.team;
        if (!tm) continue;
        const stats = {};
        for (const st of (e.stats || [])) {
          const val = st.value != null ? Number(st.value) : Number(st.displayValue);
          if (st.name) {
            stats[st.name] = isFinite(val) ? val : st.displayValue;
            if (st.displayValue) stats[`${st.name}_disp`] = st.displayValue;
          }
          if (st.type) {
            stats[st.type] = isFinite(val) ? val : st.displayValue;
            if (st.displayValue) stats[`${st.type}_disp`] = st.displayValue;
          }
        }
        const wins = Number(stats.wins || 0), losses = Number(stats.losses || 0);
        const gp = Math.max(1, wins + losses);

        let ppg = Number(stats.avgPointsFor);
        if (!isFinite(ppg) || ppg < 70 || ppg > 160) {
          const pf = Number(stats.pointsFor);
          ppg = (isFinite(pf) && pf > 500) ? (pf / gp) : 113.5;
        }
        let oppg = Number(stats.avgPointsAgainst);
        if (!isFinite(oppg) || oppg < 70 || oppg > 160) {
          const pa = Number(stats.pointsAgainst);
          oppg = (isFinite(pa) && pa > 500) ? (pa / gp) : 113.5;
        }

        const rawDiff = Number(stats.differential);
        const diff = (isFinite(ppg) && isFinite(oppg) && Math.abs(ppg - oppg) < 35)
          ? (ppg - oppg)
          : (isFinite(rawDiff) && Math.abs(rawDiff) < 35 ? rawDiff : (isFinite(rawDiff) ? rawDiff / gp : 0));

        const winPct = isFinite(Number(stats.winPercent))
          ? Number(stats.winPercent)
          : (wins + losses ? wins / (wins + losses) : 0.5);

        let l10Pct = winPct;
        const l10Str = String(
          stats["Last Ten Games_disp"] || stats["lasttengames_disp"] || stats["lastTen_disp"] || stats["L10_disp"] || ""
        );
        const lm = l10Str.match(/^(\d+)-(\d+)/);
        if (lm && (Number(lm[1]) + Number(lm[2])) > 0) {
          l10Pct = Number(lm[1]) / (Number(lm[1]) + Number(lm[2]));
        }

        const rec = {
          id: String(tm.id || ""),
          name: tm.displayName || tm.name || "",
          abbr: canonAbbr(tm.abbreviation),
          ppg: r2(ppg), oppg: r2(oppg), netRating: r2(diff),
          winPct: r3(winPct), l10Pct: r3(l10Pct),
          record: `${wins}-${losses}`, streak: String(stats.streak_disp || "")
        };
        if (rec.abbr) { map[rec.abbr] = rec; uniqueTeams.add(rec.abbr); }
        if (rec.name) map[norm(rec.name)] = rec;
      }
    }
    if (node.standings && typeof node.standings === "object") walk(node.standings);
    if (Array.isArray(node.children)) node.children.forEach(walk);
  };
  walk(json);
  return { map, count: uniqueTeams.size };
}

function parseEspnNum(raw) {
  if (raw == null || raw === "") return NaN;
  if (typeof raw === "number") return isFinite(raw) ? raw : NaN;
  const s = String(raw).trim();
  if (/^\d+(?:\.\d+)?-\d+(?:\.\d+)?$/.test(s)) return Number(s.split("-")[0]);
  const n = Number(s.replace(/,/g, ""));
  return isFinite(n) ? n : NaN;
}

function ingestByAthletePayload(json, players) {
  if (!json || !Array.isArray(json.athletes)) return 0;
  const topCats = Array.isArray(json.categories) ? json.categories : [];
  const catByName = {};
  for (const c of topCats) if (c && c.name && Array.isArray(c.names)) catByName[c.name] = c.names;

  let added = 0;
  for (const row of json.athletes) {
    const ath = row.athlete || {};
    const name = String(ath.displayName || ath.fullName || "").trim();
    if (!name) continue;
    const stats = {};
    const rowCats = Array.isArray(row.categories) ? row.categories : [];
    for (let ci = 0; ci < rowCats.length; ci++) {
      const c = rowCats[ci];
      if (!c) continue;
      const names = c.names || (c.name && catByName[c.name]) || (topCats[ci]?.names) || [];
      const vals = (Array.isArray(c.values) && c.values.length)
        ? c.values
        : ((Array.isArray(c.totals) && c.totals.length) ? c.totals : (c.displayValues || []));
      for (let i = 0; i < Math.min(names.length, vals.length); i++) {
        const v = parseEspnNum(vals[i]);
        if (isFinite(v)) stats[names[i]] = v;
      }
    }

    const gp = Math.max(1, Number(stats.gamesPlayed || 1));
    let pts = Number(stats.avgPoints);
    if (!isFinite(pts) && isFinite(Number(stats.points))) pts = Number(stats.points) / gp;
    let reb = Number(stats.avgRebounds);
    if (!isFinite(reb) && isFinite(Number(stats.rebounds))) reb = Number(stats.rebounds) / gp;
    let ast = Number(stats.avgAssists);
    if (!isFinite(ast) && isFinite(Number(stats.assists))) ast = Number(stats.assists) / gp;
    let tpm = Number(
      stats.avgThreePointFieldGoalsMade ??
      stats["avgThreePointFieldGoalsMade-avgThreePointFieldGoalsAttempted"] ??
      stats.threePointFieldGoalsMade
    );
    if (!isFinite(tpm)) tpm = 0;
    else if (tpm > 12 && gp > 1) tpm = tpm / gp;
    let min = Number(stats.avgMinutes);
    if (!isFinite(min) && isFinite(Number(stats.minutes))) min = Number(stats.minutes) / gp;

    if ((!isFinite(pts) || pts <= 0) && (!isFinite(min) || min <= 0)) continue;

    const k = norm(name);
    const prev = players[k] || {};
    const teamAb = canonAbbr(
      ath.teamShortName || ath.team?.abbreviation || (Array.isArray(ath.teams) && ath.teams[0]?.abbreviation) || prev.team || ""
    );

    const athMeta = extractEspnAthleteMeta(ath, "nba");
    players[k] = {
      id: athMeta.playerId || prev.id || "",
      headshotUrl: athMeta.headshotUrl || prev.headshotUrl || "",
      name,
      pos: String(ath.position?.abbreviation || prev.pos || ""),
      team: teamAb,
      pts: isFinite(pts) && pts > 0 ? r2(pts) : (prev.pts || 0),
      reb: isFinite(reb) && reb >= 0 ? r2(reb) : (prev.reb || 0),
      ast: isFinite(ast) && ast >= 0 ? r2(ast) : (prev.ast || 0),
      tpm: isFinite(tpm) && tpm >= 0 ? r2(tpm) : (prev.tpm || 0),
      min: isFinite(min) && min > 0 ? r2(min) : (prev.min || 0),
      fullStats: true
    };
    added++;
  }
  return added;
}

async function getNbaPlayerPool(db, budget) {
  const cached = await kvGetJson(db, "NBA_PLAYER_POOL_V2", null);
  const sixHours = 6 * 3600000;
  if (cached && cached.updatedAt && (Date.now() - cached.updatedAt) < sixHours && cached.players && Object.keys(cached.players).length >= 50) {
    return { players: cached.players, diag: "cached" };
  }

  const players = {};
  const diagParts = [];
  const urls = [
    `${ESPN_BY_ATHLETE_BASE}?isqualified=false&limit=100&page=1&sort=offensive.avgPoints:desc`,
    `${ESPN_BY_ATHLETE_BASE}?isqualified=false&limit=100&page=2&sort=offensive.avgPoints:desc`,
    `${ESPN_BY_ATHLETE_BASE}?isqualified=false&limit=100&page=3&sort=offensive.avgPoints:desc`
  ];
  const grant = budget.take(urls.length, 24);
  const resps = await Promise.allSettled(
    urls.slice(0, grant).map((u) => fetch(u, { headers: { "Accept": "application/json", "User-Agent": "MentalModels/3.5" } }))
  );

  for (let i = 0; i < resps.length; i++) {
    const r = resps[i];
    if (r.status !== "fulfilled" || !r.value.ok) { diagParts.push(`p${i + 1}:${r.status === "fulfilled" ? r.value.status : "err"}`); continue; }
    try { diagParts.push(`p${i + 1}:${ingestByAthletePayload(await r.value.json(), players)}`); }
    catch { diagParts.push(`p${i + 1}:parse`); }
  }

  const total = Object.keys(players).length;
  if (total >= 30) {
    await kvSetJson(db, "NBA_PLAYER_POOL_V2", { updatedAt: Date.now(), count: total, players });
  }
  return { players, diag: diagParts.join(",") };
}

const NBA_NAME_TO_ABBR = {
  "atlanta hawks": "ATL", "boston celtics": "BOS", "brooklyn nets": "BKN", "charlotte hornets": "CHA",
  "chicago bulls": "CHI", "cleveland cavaliers": "CLE", "dallas mavericks": "DAL", "denver nuggets": "DEN",
  "detroit pistons": "DET", "golden state warriors": "GSW", "houston rockets": "HOU", "indiana pacers": "IND",
  "la clippers": "LAC", "los angeles clippers": "LAC", "la lakers": "LAL", "los angeles lakers": "LAL",
  "memphis grizzlies": "MEM", "miami heat": "MIA", "milwaukee bucks": "MIL", "minnesota timberwolves": "MIN",
  "new orleans pelicans": "NOP", "new york knicks": "NYK", "oklahoma city thunder": "OKC", "orlando magic": "ORL",
  "philadelphia 76ers": "PHI", "phoenix suns": "PHX", "portland trail blazers": "POR", "sacramento kings": "SAC",
  "san antonio spurs": "SAS", "toronto raptors": "TOR", "utah jazz": "UTA", "washington wizards": "WAS"
};

function parseInjuriesMap(json) {
  const byTeam = {};
  if (!json || !Array.isArray(json.injuries)) return byTeam;
  for (const grp of json.injuries) {
    const tName = norm(grp.displayName || grp.team?.displayName || "");
    const tAbbr = canonAbbr(grp.team?.abbreviation || NBA_NAME_TO_ABBR[tName] || "");
    const list = [];
    for (const item of (grp.injuries || [])) {
      const statusRaw = String(item.status || "").trim();
      const stLow = statusRaw.toLowerCase();
      if (!stLow.includes("out") && !stLow.includes("doubtful") && !stLow.includes("questionable") && !stLow.includes("day-to-day") && !stLow.includes("suspend") && !stLow.includes("ir")) continue;
      const ath = item.athlete || {};
      const pName = String(ath.displayName || ath.fullName || "").trim();
      if (!pName) continue;
      const athMeta = extractEspnAthleteMeta(ath, "nba");
      list.push({
        playerId: athMeta.playerId,
        headshotUrl: athMeta.headshotUrl,
        playerName: pName,
        position: String(ath.position?.abbreviation || ""),
        status: (stLow.includes("out") || stLow.includes("suspend") || stLow.includes("ir")) ? "OUT" : (stLow.includes("doubtful") ? "DOUBTFUL" : "QUESTIONABLE"),
        detail: String(item.shortComment || item.longComment || item.details?.type || statusRaw).slice(0, 140)
      });
    }
    if (tName) byTeam[tName] = list;
    if (tAbbr) byTeam[tAbbr] = list;
  }
  return byTeam;
}

function lookupPlayerStats(name, playerPool, teamLeaders, sideAbbr = "") {
  const n = norm(name);
  if (playerPool) {
    if (playerPool[n]) return playerPool[n];
    for (const st of Object.values(playerPool)) {
      if (st && (!sideAbbr || st.team === sideAbbr) && st.name && playerMatch(st.name, n)) return st;
    }
  }
  let pts = 0, reb = 0, ast = 0, found = false, ldId = "", ldHs = "";
  for (const ld of (teamLeaders || [])) {
    if (playerMatch(ld.name, n)) {
      found = true;
      if (!ldId && ld.id) ldId = ld.id;
      if (!ldHs && ld.headshotUrl) ldHs = ld.headshotUrl;
      if (ld.cat === "points") pts = Math.max(pts, ld.val);
      if (ld.cat === "rebounds") reb = Math.max(reb, ld.val);
      if (ld.cat === "assists") ast = Math.max(ast, ld.val);
    }
  }
  return found ? { id: ldId, headshotUrl: ldHs, name, pts, reb, ast, tpm: 0, min: 32, fullStats: false } : null;
}

function estimateInjuryImpact(inj, playerPool, teamLeaders, brainTeamGp = 0, sideAbbr = "") {
  const st = lookupPlayerStats(inj.playerName, playerPool, teamLeaders, sideAbbr);
  const isRotationStar = Boolean(st && (st.pts >= 10.5 || st.min >= 24 || st.reb >= 7.0 || st.ast >= 4.5));
  const fullImpact = st
    ? Math.min(4.2, Math.max(0.35, (st.pts * 0.11) + (st.ast * 0.14) + (st.reb * 0.06)))
    : 0.35;
  const statusMult = inj.status === "OUT" ? 1.0 : (inj.status === "DOUBTFUL" ? 0.75 : 0.40);

  // Anti-Double-Counting using Rolling Boxscore History:
  // If Quant Brain shows this player already missed most of their team's recent games,
  // their absence is ALREADY priced into the team's recency-weighted SOS rating!
  let freshnessFactor = isRotationStar ? 0.60 : 0.65;
  if (st && st.gpRecent != null && st.teamGpRecent >= 4) {
    const playRate = st.gpRecent / Math.max(1, st.teamGpRecent);
    if (playRate >= 0.70) freshnessFactor = 0.80;       // Fresh injury -> major real shock!
    else if (playRate >= 0.35) freshnessFactor = 0.45;  // Missed half of recent games -> partial shock
    else freshnessFactor = 0.15;                        // Long-term IR -> already baked into team SOS
  } else if (brainTeamGp >= 5 && !st) {
    // Not in recent 110-game boxscore pool at all -> either deep bench or long-term IR
    freshnessFactor = 0.20;
  }

  const incremental = fullImpact * statusMult * freshnessFactor;
  return { fullImpact: r2(fullImpact), expectedImpact: r2(incremental), freshnessFactor, isRotationStar, playerId: String(inj.playerId || st?.id || ""), headshotUrl: String(inj.headshotUrl || st?.headshotUrl || "") };
}

function extractLeadersFromComp(comp) {
  const out = [];
  for (const grp of (comp?.leaders || [])) {
    const cat = String(grp.name || "").toLowerCase();
    for (const l of (grp.leaders || [])) {
      const nm = l.athlete?.displayName || l.athlete?.shortName || "";
      const val = Number(l.value);
      if (nm && isFinite(val)) {
        const lm = extractEspnAthleteMeta(l.athlete, "nba");
        out.push({
          id: lm.playerId, headshotUrl: lm.headshotUrl,
          name: nm, pos: l.athlete?.position?.abbreviation || "",
          cat: cat.includes("point") ? "points" : (cat.includes("rebound") ? "rebounds" : (cat.includes("assist") ? "assists" : cat)),
          val: r2(val)
        });
      }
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

export async function runNbaModel(db, dateIso, ymd, prevDateYmd, weights, budget, brainAsset = null, catCalMap = {}) {
  const nowMs = Date.now();
  // Prefer fresh GitHub Actions Python Quant Brain from bundled static assets (0 subrequests), else D1 fallback
  const brain = (brainAsset && brainAsset.gamesAnalyzed > 0)
    ? brainAsset
    : await kvGetJson(db, "NBA_QUANT_BRAIN", null);
  const hasBrain = Boolean(brain && brain.gamesAnalyzed > 0 && brain.teams && Object.keys(brain.teams).length >= 20);
  const brainTeams = hasBrain ? brain.teams : null;
  const brainPlayers = (hasBrain && brain.players && Object.keys(brain.players).length >= 30) ? brain.players : null;

  const [sbToday, sbPrev, standingsJson, injuriesJson, poolRes] = await Promise.all([
    fetchJsonSafe(`${ESPN_NBA}/scoreboard?dates=${ymd}`, budget),
    fetchJsonSafe(`${ESPN_NBA}/scoreboard?dates=${prevDateYmd}`, budget),
    fetchJsonSafe(ESPN_STANDINGS, budget),
    fetchJsonSafe(`${ESPN_NBA}/injuries`, budget),
    brainPlayers ? Promise.resolve({ players: {}, diag: "brain" }) : getNbaPlayerPool(db, budget)
  ]);

  const playerPool = brainPlayers ? brainPlayers : (poolRes?.players || {});
  const poolDiag = brainPlayers ? `brain:${brain.gamesAnalyzed}g` : (poolRes?.diag || "");
  const { map: standings, count: standingsCount } = parseStandingsMap(standingsJson);
  const injMap = parseInjuriesMap(injuriesJson);

  const b2bTeams = new Set();
  for (const ev of (sbPrev?.events || [])) {
    for (const c of (ev.competitions?.[0]?.competitors || [])) {
      const ab = canonAbbr(c.team?.abbreviation);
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
    // STRICT PRE-GAME ONLY: never hydrate or surface live ("in") or settled ("post") games
    if (!isPreGame(startMs, stType, nowMs)) {
      skippedLiveOrFinal++;
      continue;
    }
    todayGamesMeta.push({
      awayTeam: awayC.team?.displayName || awayC.team?.name || "",
      homeTeam: homeC.team?.displayName || homeC.team?.name || "",
      awayAbbr: canonAbbr(awayC.team?.abbreviation),
      homeAbbr: canonAbbr(homeC.team?.abbreviation),
      startMs
    });
  }

  const pmRes = todayGamesMeta.length
    ? await fetchPolymarketNba(budget, todayGamesMeta)
    : { ok: true, maintenance: false, markets: [], summary: "0 pre-game slates remaining" };
  const pmMarkets = pmRes.markets || [];

  const matchups = [];
  const signals = [];
  const shocks = [];
  const perfectForm = [];
  const trainingGames = [];

  for (const ev of events) {
    const comp = ev.competitions?.[0];
    if (!comp) continue;
    const awayC = comp.competitors?.find((c) => c.homeAway === "away");
    const homeC = comp.competitors?.find((c) => c.homeAway === "home");
    if (!awayC || !homeC) continue;

    const espnId = String(ev.id || "");
    const awayTeam = awayC.team?.displayName || awayC.team?.name || "Away";
    const homeTeam = homeC.team?.displayName || homeC.team?.name || "Home";
    const awayAbbr = canonAbbr(awayC.team?.abbreviation);
    const homeAbbr = canonAbbr(homeC.team?.abbreviation);
    const awayLogo = espnLogo(awayC.team);
    const homeLogo = espnLogo(homeC.team);
    const matchupStr = `${awayTeam} at ${homeTeam}`;
    const gameKey = `NBA|${dateIso}|${espnId || `${awayAbbr}_${homeAbbr}`}`;

    const startMs = Date.parse(ev.date || comp.date || "") || 0;
    const timeStr = formatCstTime(startMs);
    const stType = String(comp.status?.type?.state || ev.status?.type?.state || "pre").toLowerCase();
    // STRICT PRE-GAME ONLY: live and settled games NEVER enter matchups, signals, or shocks!
    if (!isPreGame(startMs, stType, nowMs)) continue;
    const isStarted = false;

    const aRaw = standings[awayAbbr] || standings[norm(awayTeam)] || { ppg: 113.5, oppg: 113.5, netRating: 0, winPct: 0.5, l10Pct: 0.5, record: "" };
    const hRaw = standings[homeAbbr] || standings[norm(homeTeam)] || { ppg: 113.5, oppg: 113.5, netRating: 0, winPct: 0.5, l10Pct: 0.5, record: "" };
    const bA = brainTeams?.[awayAbbr] || null;
    const bH = brainTeams?.[homeAbbr] || null;
    const aSt = bA ? {
      ...aRaw,
      netRating: r2(bA.sosNet ?? aRaw.netRating),
      ppg: r2(bA.sosOff ?? aRaw.ppg),
      oppg: r2(bA.sosDef ?? aRaw.oppg),
      l10Pct: bA.l10Pct != null ? r3(bA.l10Pct) : aRaw.l10Pct,
      gamesLast4d: Number(bA.gamesLast4d || 0)
    } : { ...aRaw, gamesLast4d: 0 };
    const hSt = bH ? {
      ...hRaw,
      netRating: r2(bH.sosNet ?? hRaw.netRating),
      ppg: r2(bH.sosOff ?? hRaw.ppg),
      oppg: r2(bH.sosDef ?? hRaw.oppg),
      l10Pct: bH.l10Pct != null ? r3(bH.l10Pct) : hRaw.l10Pct,
      gamesLast4d: Number(bH.gamesLast4d || 0)
    } : { ...hRaw, gamesLast4d: 0 };

    const awayRecord = awayC.records?.[0]?.summary || aSt.record || "";
    const homeRecord = homeC.records?.[0]?.summary || hSt.record || "";

    const aLeaders = extractLeadersFromComp(awayC);
    const hLeaders = extractLeadersFromComp(homeC);
    const aInjList = (injMap[awayAbbr] || injMap[norm(awayTeam)] || []);
    const hInjList = (injMap[homeAbbr] || injMap[norm(homeTeam)] || []);

    const gameShocks = [];
    const evalSideInjuries = (list, sideTeam, sideAbbr, sideLogo, oppLogo, sideLeaders, isHome) => {
      let totalLoss = 0;
      const poolTeammates = Object.values(playerPool || {})
        .filter((p) => p.team === sideAbbr && !list.some((inj) => inj.status === "OUT" && playerMatch(p.name, inj.playerName)))
        .sort((a, b) => b.pts - a.pts)
        .slice(0, 2);

      const activeTopTeammates = poolTeammates.length
        ? poolTeammates.map((p) => ({ name: p.name, pos: p.pos, cat: "points" }))
        : sideLeaders.filter((ld) => !list.some((inj) => inj.status === "OUT" && playerMatch(ld.name, inj.playerName))).slice(0, 2);

      for (const inj of list) {
        const imp = estimateInjuryImpact(inj, playerPool, sideLeaders, Number(brain?.teamRecentGp?.[sideAbbr] || 0), sideAbbr);
        totalLoss += imp.expectedImpact;

        if (imp.isRotationStar && (imp.expectedImpact >= 0.45 || imp.fullImpact >= 1.50)) {
          const isFreshShock = imp.expectedImpact >= 0.85 && imp.freshnessFactor >= 0.40;
          const mlDelta = r3((imp.expectedImpact / (weights.sigma_margin || 12.2)) * 0.36);
          const boosts = activeTopTeammates.map((tm) => ({
            player: tm.name, pos: tm.pos || "",
            boostLabel: tm.cat === "points"
              ? `+${r2(Math.max(0.5, imp.expectedImpact) * 1.1)} PTS · +${r2(Math.max(0.5, imp.expectedImpact) * 1.3)}% USG`
              : (tm.cat === "rebounds" ? `+${r2(Math.max(0.5, imp.expectedImpact) * 0.5)} REB` : `+${r2(Math.max(0.5, imp.expectedImpact) * 0.45)} AST`)
          }));
          const oppTeamName = isHome ? awayTeam : homeTeam;
          gameShocks.push({
            shockKey: `${gameKey}|${norm(inj.playerName)}`,
            sport: "NBA", gameKey, matchup: matchupStr, team: sideTeam, oppTeam: oppTeamName,
            teamLogo: sideLogo, oppLogo, playerId: imp.playerId || inj.playerId || "", headshotUrl: imp.headshotUrl || inj.headshotUrl || "",
            playerName: inj.playerName, position: inj.position,
            status: inj.status, severity: imp.expectedImpact >= 1.50 ? "HIGH" : "MEDIUM",
            isFreshShock,
            startMs, timeStr,
            impactMag: r2(imp.expectedImpact), impactUnit: "pts", winShiftPct: r3(mlDelta),
            spreadDelta: isHome ? r2(-imp.expectedImpact) : r2(imp.expectedImpact),
            mlDelta: isHome ? -mlDelta : mlDelta,
            plainImpact: isFreshShock
              ? `Weakens ${sideTeam} by ~${imp.expectedImpact.toFixed(1)} pts · Helps ${oppTeamName} (+${(mlDelta * 100).toFixed(1)}% win chance)`
              : `Mostly priced into recent ratings (${imp.expectedImpact.toFixed(1)} pts residual · full value ~${imp.fullImpact.toFixed(1)} pts)`,
            summary: `${inj.playerName} (${inj.status}) ${isFreshShock ? `lowers ${sideTeam} expected margin by ~${imp.expectedImpact.toFixed(1)} pts` : `flagged on ${sideTeam} report (mostly baked into recent SOS; -${imp.expectedImpact.toFixed(1)} pts residual)`}${inj.detail ? ` · ${inj.detail}` : ""}`,
            teammates: boosts, linkedSigKey: ""
          });
        }
      }
      return Math.min(4.2, r2(totalLoss));
    };

    const awayInjLoss = evalSideInjuries(aInjList, awayTeam, awayAbbr, awayLogo, homeLogo, aLeaders, false);
    const homeInjLoss = evalSideInjuries(hInjList, homeTeam, homeAbbr, homeLogo, awayLogo, hLeaders, true);
    const hasOutShock = gameShocks.some((sh) => sh.status === "OUT" && sh.isFreshShock !== false);

    const netDiff = (hSt.netRating - aSt.netRating);
    const formDiff = ((hSt.l10Pct - aSt.l10Pct) * 6.0);
    const b2bDiff = (b2bTeams.has(awayAbbr) ? 1 : 0) - (b2bTeams.has(homeAbbr) ? 1 : 0);
    // Add 3-in-4 schedule density fatigue from Python Quant Brain
    const densityDiff = ((aSt.gamesLast4d >= 3 ? 0.5 : 0) - (hSt.gamesLast4d >= 3 ? 0.5 : 0));
    const restDiff = r2(b2bDiff + densityDiff);
    const injDiff = (awayInjLoss - homeInjLoss);

    // SOS-adjusted ratings are already Ridge-shrunk, so scale cleanly (0.95 vs raw 0.72)
    const effNetWeight = hasBrain ? Math.min(1.02, (weights.w_net_rating ?? 0.72) * 1.28) : (weights.w_net_rating ?? 0.72);
    const effHca = hasBrain && isFinite(Number(brain.empHca))
      ? r2(((weights.w_home_court ?? 2.20) * 0.4) + (Number(brain.empHca) * 0.6))
      : (weights.w_home_court ?? 2.20);

    const fNet = netDiff * effNetWeight;
    const fHca = effHca;
    const fForm = formDiff * (weights.w_recent_form ?? 0.30);
    const fRest = restDiff * (weights.w_rest_fatigue ?? 1.40);
    const fInj = injDiff * (weights.w_injury_shock ?? 1.00);

    const projHomeMargin = r2(fNet + fHca + fForm + fRest + fInj);
    const sigmaMargin = hasBrain && isFinite(Number(brain.empSigmaMargin))
      ? Number(brain.empSigmaMargin)
      : Number(weights.sigma_margin || 12.2);

    const lgPpg = (hasBrain && isFinite(Number(brain.leaguePpg))) ? Number(brain.leaguePpg) : 113.5;
    const totDevScale = hasBrain ? 1.0 : 0.72;
    const expHomeOff = lgPpg + ((hSt.ppg - lgPpg) + (aSt.oppg - lgPpg)) * totDevScale;
    const expAwayOff = lgPpg + ((aSt.ppg - lgPpg) + (hSt.oppg - lgPpg)) * totDevScale;
    const rawTotal = (expHomeOff + expAwayOff) - ((homeInjLoss + awayInjLoss) * 0.45);
    const projTotal = r2(Math.max(192, Math.min(258, rawTotal * (weights.w_total_pace ?? 1.0))));
    const sigmaTotal = hasBrain && isFinite(Number(brain.empSigmaTotal))
      ? Number(brain.empSigmaTotal)
      : Number(weights.sigma_total || 14.8);

    const rawHomeWin = probSpreadCover(0, projHomeMargin, sigmaMargin);
    const rawAwayWin = r4(1 - rawHomeWin);

    const gamePm = pmMarkets.filter((pm) => pm.kind !== "prop" && matchEventMarketToGame(pm, awayTeam, homeTeam, awayAbbr, homeAbbr, startMs));
    const pmMl = gamePm.find((m) => m.kind === "ml");
    const pmSpreads = gamePm.filter((m) => m.kind === "spread");
    const pmTotals = gamePm.filter((m) => m.kind === "total");

    const featureVec = { netDiff: r3(netDiff), hca: 1, formDiff: r3(formDiff), restDiff, injDiff: r3(injDiff) };

    const buildGameFactors = (favorHome, mktAnchorInfo = null) => {
      const s = favorHome ? 1 : -1;
      const list = [
        { label: brainTeams ? "SOS-Adjusted Net Rating" : "Season Net Rating", impactPts: r2(fNet * s), detail: `${homeAbbr} ${sgn(hSt.netRating)} vs ${awayAbbr} ${sgn(aSt.netRating)}` },
        { label: "Home Court Advantage", impactPts: r2(fHca * s), detail: `${homeTeam} at home` },
        { label: "Recent 10-Game Form", impactPts: r2(fForm * s), detail: `L10 Win% ${Math.round(hSt.l10Pct * 100)}% vs ${Math.round(aSt.l10Pct * 100)}%` },
        { label: "Rest / Back-to-Back", impactPts: r2(fRest * s), detail: restDiff === 0 ? "Even rest" : (restDiff > 0 ? `${awayAbbr} on B2B` : `${homeAbbr} on B2B`) },
        { label: "Injury Shock Delta", impactPts: r2(fInj * s), detail: injDiff === 0 ? "No major disparity" : `Home -${homeInjLoss} / Away -${awayInjLoss} pts` }
      ];
      if (mktAnchorInfo && mktAnchorInfo.marketWeight > 0) {
        list.push({
          label: "Market Anchor Guardrail",
          impactPts: r2((mktAnchorInfo.prob - mktAnchorInfo.rawProb) * 32),
          detail: `Blends ${Math.round(mktAnchorInfo.marketWeight * 100)}% liquid PM-US prior to filter fake divergence`
        });
      }
      return list;
    };

    const buildGameWhatIf = (pickHome) => {
      if (gameShocks.length) {
        const sh = gameShocks[0];
        const dir = pickHome ? 1 : -1;
        return {
          label: `What if ${sh.playerName} (${sh.status}) plays instead?`,
          deltaMargin: r2(-Number(sh.spreadDelta || 0) * dir),
          deltaProb: r3(-Number(sh.mlDelta || 0) * dir)
        };
      }
      return { label: "Simulate a late starter scratch on picked side (-2.5 pts)", deltaMargin: -2.5, deltaProb: -0.068 };
    };

    const shockTag = gameShocks.length ? `${gameShocks[0].playerName} ${gameShocks[0].status}` : "";

    // --- A. MONEYLINE (with Bayesian Market Shrinkage + Unbiased Full-Slate Training Log) ---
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
    const shrinkH = shrinkTowardMarket(rawHomeWin, fairHomeMl, { bboSpread: mlSpread, hasConfirmedOutShock: hasOutShock, marketCat: "GAME_LINE", catCal: catCalMap["NBA|GAME_LINE|ML"] || null });
    const calHomeWin = shrinkH.prob;
    const calAwayWin = r4(1 - calHomeWin);

    // Universal 6-Sport Calibrated Projected Final Score (synced to calHomeWin, zero impossible ties!)
    const projScore = buildProjectedScore("NBA", {
      awayAbbr, homeAbbr, awayTeam, homeTeam,
      projTotal, rawHomeMargin: projHomeMargin, calHomeWinProb: calHomeWin, sigmaMargin
    });
    const projAwayScore = projScore.away;
    const projHomeScore = projScore.home;

    // Record EVERY pre-tip NBA game into unbiased training_games ledger (even PASS games!)
    if (!isStarted) {
      trainingGames.push({
        trainKey: `NBA|${dateIso}|${espnId || `${awayAbbr}_${homeAbbr}`}`,
        dateIso, sport: "NBA", espnId, matchup: matchupStr, homeTeam, awayTeam,
        rawHomeProb: r4(rawHomeWin),
        calHomeProb: r4(calHomeWin),
        projHomeMargin,
        pmHomeClose: isFinite(fairHomeMl) ? fairHomeMl : null,
        features: featureVec,
        startMs
      });
    }

    const cHomeMl = classifySignalFull(calHomeWin, mlHomeAsk, DEFAULT_THETA);
    const cAwayMl = classifySignalFull(calAwayWin, mlAwayAsk, DEFAULT_THETA);
    // Prefer whichever side is playable; if neither is playable, display the Model's predicted winner (shows LIKELY WINNER · OVERPRICED cleanly!)
    let pickHomeMl = calHomeWin >= calAwayWin;
    if (cHomeMl.playable && !cAwayMl.playable) pickHomeMl = true;
    else if (cAwayMl.playable && !cHomeMl.playable) pickHomeMl = false;
    else if (cHomeMl.playable && cAwayMl.playable) pickHomeMl = cHomeMl.netEdge >= cAwayMl.netEdge;

    const mlCls = pickHomeMl ? cHomeMl : cAwayMl;
    const mlModelP = pickHomeMl ? calHomeWin : calAwayWin;
    const mlRawP = pickHomeMl ? rawHomeWin : rawAwayWin;
    const mlAsk = pickHomeMl ? mlHomeAsk : mlAwayAsk;
    const mlSigKey = `${gameKey}|ML`;

    signals.push({
      sigKey: mlSigKey, gameKey, dateIso, sport: "NBA", espnId,
      marketCat: "GAME_LINE", marketType: "ML", matchup: matchupStr,
      awayTeam, homeTeam, awayLogo, homeLogo,
      pickLabel: `${pickHomeMl ? homeTeam : awayTeam} ML`,
      playerName: "", statType: "", lineVal: 0, side: pickHomeMl ? "home" : "away",
      pmSlug: mlSlug, rawModelProb: r4(mlRawP), modelProb: r4(mlModelP),
      pmAsk: isFinite(mlAsk) ? mlAsk : null, pmBid: mlBid, pmSpread: mlSpread,
      baseEdge: mlCls.netEdge, expRoi: mlCls.expRoi, tier: mlCls.tier,
      signalCategory: mlCls.category, categoryLabel: mlCls.categoryLabel,
      projScore,
      vis: { homeAbbr, awayAbbr, homeNet: hSt.netRating, awayNet: aSt.netRating, homeOff: hSt.ppg, awayOff: aSt.ppg, homeDef: hSt.oppg, awayDef: aSt.oppg, rawMargin: projHomeMargin, rawTotal: projTotal },
      distType: "normal_margin", projMu: pickHomeMl ? projHomeMargin : -projHomeMargin, projSigma: sigmaMargin,
      factors: buildGameFactors(pickHomeMl, { ...shrinkH, rawProb: mlRawP, prob: mlModelP }),
      whatIf: buildGameWhatIf(pickHomeMl), shockTag, featureVec, startMs, timeStr, isStarted
    });

    // --- B. SPREAD (Strict Single Official Main Line Only — Zero Alt-Line Cherry-Picking) ---
    if (pmSpreads.length) {
      const validSp = pmSpreads.filter((sp) => isFinite(sp.ask0) && isFinite(sp.ask1) && sp.ask0 >= 0.25 && sp.ask0 <= 0.75);
      validSp.sort((a, b) => {
        const mA = a.evMainSpread != null ? Math.abs(Math.abs(a.line0) - a.evMainSpread) : 99;
        const mB = b.evMainSpread != null ? Math.abs(Math.abs(b.line0) - b.evMainSpread) : 99;
        if (Math.abs(mA - mB) > 0.25) return mA - mB;
        return Math.abs(a.ask0 - 0.5) - Math.abs(b.ask0 - 0.5);
      });
      const sp = validSp[0] || null;
      let bestSp = null;
      if (sp) {
        const t0Home = resolveSideIsHome(sp, homeTeam, awayTeam, { homeAbbr, awayAbbr, side0Override: sp.team0, side1Override: sp.team1 });
        if (t0Home !== null) {
        const homeLine = t0Home ? sp.line0 : sp.line1;
        const awayLine = -homeLine;
        const askHome = t0Home ? sp.ask0 : sp.ask1;
        const askAway = t0Home ? sp.ask1 : sp.ask0;

        const rawCovH = probSpreadCover(homeLine, projHomeMargin, sigmaMargin);
        const fairCovH = marketFairMid(askHome, askAway);
        const shH = shrinkTowardMarket(rawCovH, fairCovH, { bboSpread: sp.bboSpread, hasConfirmedOutShock: hasOutShock, marketCat: "GAME_LINE", catCal: catCalMap["NBA|GAME_LINE|Spread"] || null });
        const calCovH = shH.prob;
        const calCovA = r4(1 - calCovH);

        const cH = classifySignalFull(calCovH, askHome, DEFAULT_THETA);
        const cA = classifySignalFull(calCovA, askAway, DEFAULT_THETA);
        let pickH = calCovH >= calCovA;
        if (cH.playable && !cA.playable) pickH = true;
        else if (cA.playable && !cH.playable) pickH = false;
        else if (cH.playable && cA.playable) pickH = cH.netEdge >= cA.netEdge;

        const cls = pickH ? cH : cA;
        bestSp = {
          sp, pickH, line: pickH ? homeLine : awayLine,
          rawP: pickH ? rawCovH : r4(1 - rawCovH),
          modelP: pickH ? calCovH : calCovA,
          ask: pickH ? askHome : askAway,
          cls, shInfo: shH
        };
        }
      }
      if (bestSp) {
        signals.push({
          sigKey: `${gameKey}|SPREAD|${bestSp.line}`, gameKey, dateIso, sport: "NBA", espnId,
          marketCat: "GAME_LINE", marketType: "Spread", matchup: matchupStr,
          awayTeam, homeTeam, awayLogo, homeLogo,
          pickLabel: `${bestSp.pickH ? homeTeam : awayTeam} ${sgn(bestSp.line)}`,
          playerName: "", statType: "", lineVal: bestSp.line, side: bestSp.pickH ? "home" : "away",
          pmSlug: bestSp.sp.slug, rawModelProb: r4(bestSp.rawP), modelProb: r4(bestSp.modelP),
          pmAsk: isFinite(bestSp.ask) ? bestSp.ask : null, pmBid: bestSp.sp.bid0, pmSpread: bestSp.sp.bboSpread,
          baseEdge: bestSp.cls.netEdge, expRoi: bestSp.cls.expRoi, tier: bestSp.cls.tier,
          signalCategory: bestSp.cls.category, categoryLabel: bestSp.cls.categoryLabel,
          projScore,
          vis: { homeAbbr, awayAbbr, homeNet: hSt.netRating, awayNet: aSt.netRating, homeOff: hSt.ppg, awayOff: aSt.ppg, homeDef: hSt.oppg, awayDef: aSt.oppg, rawMargin: projHomeMargin, rawTotal: projTotal },
          distType: "normal_margin", projMu: bestSp.pickH ? projHomeMargin : -projHomeMargin, projSigma: sigmaMargin,
          factors: buildGameFactors(bestSp.pickH, { ...bestSp.shInfo, rawProb: bestSp.rawP, prob: bestSp.modelP }),
          whatIf: buildGameWhatIf(bestSp.pickH), shockTag, featureVec, startMs, timeStr, isStarted
        });
      }
    }

    // --- C. TOTAL (Strict Single Official Main Line Only — Zero Alt-Total Cherry-Picking) ---
    if (pmTotals.length) {
      const validTot = pmTotals.filter((tot) => isFinite(tot.ask0) && isFinite(tot.ask1) && tot.ask0 >= 0.25 && tot.ask0 <= 0.75);
      validTot.sort((a, b) => {
        const mA = a.evMainTotal != null ? Math.abs(a.totalLine - a.evMainTotal) : 99;
        const mB = b.evMainTotal != null ? Math.abs(b.totalLine - b.evMainTotal) : 99;
        if (Math.abs(mA - mB) > 0.25) return mA - mB;
        return Math.abs(a.ask0 - 0.5) - Math.abs(b.ask0 - 0.5);
      });
      const tot = validTot[0] || null;
      let bestTot = null;
      if (tot) {
        const askOver = tot.is0Over ? tot.ask0 : tot.ask1;
        const askUnder = tot.is0Over ? tot.ask1 : tot.ask0;
        const rawOver = probOverNormal(tot.totalLine, projTotal, sigmaTotal);
        const fairOver = marketFairMid(askOver, askUnder);
        const shO = shrinkTowardMarket(rawOver, fairOver, { bboSpread: tot.bboSpread, hasConfirmedOutShock: hasOutShock, marketCat: "GAME_LINE", catCal: catCalMap["NBA|GAME_LINE|Total"] || null });
        const calOver = shO.prob;
        const calUnder = r4(1 - calOver);

        const cO = classifySignalFull(calOver, askOver, DEFAULT_THETA);
        const cU = classifySignalFull(calUnder, askUnder, DEFAULT_THETA);
        let pickOver = calOver >= calUnder;
        if (cO.playable && !cU.playable) pickOver = true;
        else if (cU.playable && !cO.playable) pickOver = false;
        else if (cO.playable && cU.playable) pickOver = cO.netEdge >= cU.netEdge;

        const cls = pickOver ? cO : cU;
        bestTot = {
          tot, pickOver, line: tot.totalLine,
          rawP: pickOver ? rawOver : r4(1 - rawOver),
          modelP: pickOver ? calOver : calUnder,
          ask: pickOver ? askOver : askUnder,
          cls, shInfo: shO
        };
      }
      if (bestTot) {
        const s = bestTot.pickOver ? 1 : -1;
        const calTotSynced = r2(bestTot.line + invNormCdf(bestTot.shInfo.prob) * sigmaTotal);
        const syncedScore = buildProjectedScore("NBA", {
          awayAbbr, homeAbbr, awayTeam, homeTeam,
          projTotal, calTotal: calTotSynced, rawHomeMargin: projHomeMargin, calHomeWinProb: calHomeWin, sigmaMargin
        });
        Object.assign(projScore, syncedScore);
        signals.push({
          sigKey: `${gameKey}|TOTAL|${bestTot.line}`, gameKey, dateIso, sport: "NBA", espnId,
          marketCat: "GAME_LINE", marketType: "Total", matchup: matchupStr,
          awayTeam, homeTeam, awayLogo, homeLogo,
          pickLabel: `${bestTot.pickOver ? "Over" : "Under"} ${bestTot.line}`,
          playerName: "", statType: "", lineVal: bestTot.line, side: bestTot.pickOver ? "over" : "under",
          pmSlug: bestTot.tot.slug, rawModelProb: r4(bestTot.rawP), modelProb: r4(bestTot.modelP),
          pmAsk: isFinite(bestTot.ask) ? bestTot.ask : null, pmBid: bestTot.tot.bid0, pmSpread: bestTot.tot.bboSpread,
          baseEdge: bestTot.cls.netEdge, expRoi: bestTot.cls.expRoi, tier: bestTot.cls.tier,
          signalCategory: bestTot.cls.category, categoryLabel: bestTot.cls.categoryLabel,
          projScore,
          vis: { homeAbbr, awayAbbr, homeNet: hSt.netRating, awayNet: aSt.netRating, homeOff: hSt.ppg, awayOff: aSt.ppg, homeDef: hSt.oppg, awayDef: aSt.oppg, rawMargin: projHomeMargin, rawTotal: projTotal, calTotal: calTotSynced },
          distType: "normal_total", projMu: calTotSynced, projSigma: sigmaTotal,
          factors: [
            { label: "Combined Team Scoring", impactPts: r2((projTotal - bestTot.line) * s), detail: `Model projects ${projTotal} pts vs ${bestTot.line}` },
            { label: "Defense Allowed", impactPts: r2(((hSt.oppg + aSt.oppg) / 2 - lgPpg) * s), detail: `${homeAbbr} allows ${hSt.oppg} · ${awayAbbr} allows ${aSt.oppg}` },
            { label: "Injury Scoring Drag", impactPts: r2(-((homeInjLoss + awayInjLoss) * 0.45) * s), detail: "Missing starters reduce scoring efficiency" },
            { label: "Market Anchor Guardrail", impactPts: r2((bestTot.modelP - bestTot.rawP) * 32), detail: `Blends ${Math.round(bestTot.shInfo.marketWeight * 100)}% liquid PM-US prior` }
          ],
          whatIf: { label: "Pace +4 possessions faster", deltaMargin: 4.5 * s, deltaProb: 0.08 * s },
          shockTag, featureVec, startMs, timeStr, isStarted
        });
      }
    }

    // --- D. FULL-ROSTER NBA PLAYER PROPS (1 Best Playable Line per Player+Stat + Whole-Number Labels + Shrinkage) ---
    const teamRoster = [];
    const seenPl = new Set();
    for (const p of Object.values(playerPool || {})) {
      if (p.team === awayAbbr || p.team === homeAbbr) {
        const isHomeP = p.team === homeAbbr;
        teamRoster.push({
          ...p,
          teamName: isHomeP ? homeTeam : awayTeam,
          oppName: isHomeP ? awayTeam : homeTeam,
          oppDef: isHomeP ? aSt.oppg : hSt.oppg,
          injBoost: isHomeP ? homeInjLoss : awayInjLoss,
          isOut: (isHomeP ? hInjList : aInjList).some((i) => i.status === "OUT" && playerMatch(p.name, i.playerName))
        });
        seenPl.add(norm(p.name));
      }
    }
    for (const [ldList, isHomeP] of [[aLeaders, false], [hLeaders, true]]) {
      for (const l of ldList) {
        const nk = norm(l.name);
        if (seenPl.has(nk)) continue;
        seenPl.add(nk);
        const st = lookupPlayerStats(l.name, null, ldList);
        if (!st) continue;
        teamRoster.push({
          ...st,
          teamName: isHomeP ? homeTeam : awayTeam,
          oppName: isHomeP ? awayTeam : homeTeam,
          oppDef: isHomeP ? aSt.oppg : hSt.oppg,
          injBoost: isHomeP ? homeInjLoss : awayInjLoss,
          isOut: (isHomeP ? hInjList : aInjList).some((i) => i.status === "OUT" && playerMatch(l.name, i.playerName))
        });
      }
    }

    const gameEvSlug = pmMl?.evSlug || gamePm[0]?.evSlug || "";
    const rawGameProps = pmMarkets.filter((pm) => {
      if (pm.kind !== "prop") return false;
      if (gameEvSlug && pm.evSlug) return pm.evSlug === gameEvSlug;
      return matchEventMarketToGame(pm, awayTeam, homeTeam, awayAbbr, homeAbbr, startMs);
    });

    // Select ONLY the single primary line closest to 50/50 per (player, stat) BEFORE edge evaluation
    const primaryPropByPlStat = new Map();
    for (const pm of rawGameProps) {
      const askO = pm.is0Over ? pm.ask0 : pm.ask1;
      const askU = pm.is0Over ? pm.ask1 : pm.ask0;
      if (!isFinite(askO) || !isFinite(askU)) continue;
      if (askO < 0.25 || askO > 0.75) continue;
      const k = `${pm.playerNorm}|${pm.stat}`;
      const dist50 = Math.abs(askO - 0.5);
      const prev = primaryPropByPlStat.get(k);
      if (!prev || dist50 < prev.dist50) primaryPropByPlStat.set(k, { pm, dist50 });
    }

    const bestPropByPlStat = new Map();
    const propHeaters = [];
    for (const { pm } of primaryPropByPlStat.values()) {
      const pl = teamRoster.find((p) => !p.isOut && playerMatch(p.name, pm.playerNorm));
      if (!pl) continue;
      // Check full-window sample size (`gpTotal`, fallback `gpRecent`) so returning stars aren't wrongly dropped
      const sampleN = pl.gpTotal ?? pl.gpRecent ?? null;
      if (sampleN != null && sampleN < 3) continue;
      if ((pm.stat === "PRA" || pm.stat === "DD" || pm.stat === "TD") && (!pl.fullStats || pl.pts <= 0 || pl.reb <= 0 || pl.ast <= 0)) continue;

      let baseVal = 0;
      if (pm.stat === "PTS") baseVal = pl.pts;
      else if (pm.stat === "REB") baseVal = pl.reb;
      else if (pm.stat === "AST") baseVal = pl.ast;
      else if (pm.stat === "3PM") baseVal = pl.tpm;
      else if (pm.stat === "PRA") baseVal = pl.pts + pl.reb + pl.ast;
      else if (pm.stat === "DD" || pm.stat === "TD") baseVal = pl.pts;
      if (!isFinite(baseVal) || baseVal <= 0.1) continue;

      const askOver = pm.is0Over ? pm.ask0 : pm.ask1;
      const askUnder = pm.is0Over ? pm.ask1 : pm.ask0;

      // Damped opponent defense factor (50%) + Proportional teammate usage boost (capped at +7% of player's baseline)
      const oppFactor = clampP(1 + ((pl.oppDef / lgPpg) - 1) * 0.50, 0.94, 1.06);
      const boostPct = pl.injBoost >= 1.5 ? Math.min(0.07, pl.injBoost * 0.022) : 0;
      const usageBoost = r2(baseVal * boostPct);

      let rawOver = 0.5, mu = r2((baseVal * oppFactor) + usageBoost), sigma = 1.5, distType = "negbin";
      if (pm.stat === "DD") {
        const pPts10 = negBinOverProb(9.5, pl.pts * oppFactor + pl.injBoost * 0.6, 11.0);
        const pReb10 = negBinOverProb(9.5, pl.reb * oppFactor + pl.injBoost * 0.25, 7.5);
        const pAst10 = negBinOverProb(9.5, pl.ast * oppFactor + pl.injBoost * 0.25, 6.0);
        rawOver = clampP((pPts10 * pReb10) + (pPts10 * pAst10) + (pReb10 * pAst10) - (2 * pPts10 * pReb10 * pAst10));
        mu = r2(rawOver); sigma = 0.35; distType = "normal_prop";
      } else if (pm.stat === "TD") {
        const pPts10 = negBinOverProb(9.5, pl.pts * oppFactor, 11.0);
        const pReb10 = negBinOverProb(9.5, pl.reb * oppFactor, 7.5);
        const pAst10 = negBinOverProb(9.5, pl.ast * oppFactor, 6.0);
        rawOver = clampP(pPts10 * pReb10 * pAst10);
        mu = r2(rawOver); sigma = 0.25; distType = "normal_prop";
      } else if (pm.stat === "3PM") {
        rawOver = poissonOverProb(pm.line, mu);
        sigma = r2(Math.sqrt(Math.max(0.5, mu))); distType = "poisson";
      } else {
        let dispR = pm.stat === "PRA" ? 14.0 : (pm.stat === "PTS" ? 11.0 : (pm.stat === "REB" ? 7.5 : 6.0));
        const empS = pm.stat === "PTS" ? pl.ptsStd : (pm.stat === "REB" ? pl.rebStd : (pm.stat === "AST" ? pl.astStd : null));
        if (empS && isFinite(empS) && empS > 0.5 && (empS * empS) > (mu * 1.05)) {
          // Fit NegBin dispersion r directly from player's empirical recent variance (blended with prior)
          const empR = (mu * mu) / ((empS * empS) - mu);
          dispR = r2(Math.max(2.5, Math.min(28.0, (dispR * 0.45) + (empR * 0.55))));
        }
        rawOver = negBinOverProb(pm.line, mu, dispR);
        sigma = r2(Math.sqrt(mu + (mu * mu / dispR))); distType = "negbin";
      }

      const fairOver = marketFairMid(askOver, askUnder);
      // Anti-Misparsed-Contract Guardrail: reject extreme >32% unexplained raw prop gaps without a fresh injury shock
      if (isFinite(fairOver) && !(pl.injBoost >= 1.8 && hasOutShock) && Math.abs(rawOver - fairOver) > 0.32) continue;
      const shP = shrinkTowardMarket(rawOver, fairOver, {
        bboSpread: pm.bboSpread,
        hasConfirmedOutShock: pl.injBoost >= 1.8 && hasOutShock,
        marketCat: "PROP",
        sampleGames: sampleN ?? 10,
        catCal: catCalMap[`NBA|PROP|${pm.stat}`] || null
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

      // Clean whole-number formatting for NBA milestone lines (e.g., "25+ PTS" or "Under 25 PTS")
      const wholeN = pm.wholeTarget || Math.ceil(pm.line);
      let pickLabel = "";
      if (pm.stat === "DD" || pm.stat === "TD") {
        pickLabel = `${pl.name} ${pickOver ? "Yes" : "No"} ${pm.stat}`;
      } else if (pickOver) {
        pickLabel = `${pl.name} ${wholeN}+ ${pm.stat}`;
      } else {
        pickLabel = `${pl.name} Under ${wholeN} ${pm.stat}`;
      }

      // 100% Recent Form Scanner (Checks BOTH Over & Under streaks >= 3 games — ZERO impact on model math!)
      const stk = computeNbaStreaks(pl, pm.stat, pm.line);
      const pushPf = (isOv, sLen) => {
        if (sLen < 3) return;
        const pAsk = isOv ? askOver : askUnder;
        if (!isFinite(pAsk)) return;
        const pMod = isOv ? calOver : calUnder;
        const pCls = isOv ? cO : cU;
        const pLbl = (pm.stat === "DD" || pm.stat === "TD")
          ? `${pl.name} ${isOv ? "Yes" : "No"} ${pm.stat}`
          : (isOv ? `${pl.name} ${wholeN}+ ${pm.stat}` : `${pl.name} Under ${wholeN} ${pm.stat}`);
        const l10Arr = extractNbaPropLast10(pl, pm.stat, pm.line, isOv);
        perfectForm.push({
          pfKey: `${gameKey}|PF|${pm.slug}|${isOv ? "O" : "U"}`,
          sigKey: `${gameKey}|PROP|${pm.slug}`,
          gameKey, dateIso, sport: "NBA", espnId,
          marketCat: "PROP", marketType: pm.stat, statType: pm.stat,
          matchup: matchupStr, awayTeam, homeTeam, awayLogo, homeLogo,
          pickLabel: pLbl, lineVal: pm.line, wholeTarget: wholeN,
          side: isOv ? "over" : "under",
          playerName: pl.name, playerId: String(pl.id || ""), playerPos: String(pl.pos || ""),
          playerTeam: String(pl.team || ""), playerTeamLogo: pl.team === homeAbbr ? homeLogo : awayLogo,
          playerOppAbbr: pl.team === homeAbbr ? awayAbbr : homeAbbr, playerIsHome: pl.team === homeAbbr,
          pmSlug: pm.slug, modelProb: r4(pMod), pmAsk: pAsk, pmSpread: pm.bboSpread,
          baseEdge: pCls.netEdge, expRoi: pCls.expRoi, tier: pCls.tier,
          signalCategory: pCls.category, categoryLabel: pCls.categoryLabel,
          streakLen: sLen, totalGames: stk.totalGames,
          projMu: mu, projSigma: sigma, distType,
          vis: { playerAvg: r2(baseVal), adjMu: mu, stat: pm.stat, wholeTarget: wholeN, sampleGames: sampleN, oppName: pl.oppName, injBoost: r2(pl.injBoost || 0), pLast10: l10Arr, l10Hits: l10Arr.filter((x) => x.hit === 1).length, l10N: l10Arr.length },
          factors: [
            { label: "Player Baseline", impactPts: r2((baseVal - pm.line) * (isOv ? 1 : -1)), detail: `${pl.name} averages ${r2(baseVal)} ${pm.stat} (line ${pm.line})` },
            { label: "Opponent Defense", impactPts: r2(baseVal * (oppFactor - 1) * (isOv ? 1 : -1)), detail: `${pl.oppName} allows ${pl.oppDef} PPG` },
            { label: "Market Anchor Guardrail", impactPts: r2((pMod - (isOv ? rawOver : r4(1 - rawOver))) * 20), detail: `Blends ${Math.round(shP.marketWeight * 100)}% PM-US prior` }
          ],
          startMs, timeStr, isStarted
        });
      };
      if (stk.overStreak >= 3) pushPf(true, stk.overStreak);
      if (stk.underStreak >= 3) pushPf(false, stk.underStreak);

      const hasBbo = pm.bboSpread != null && isFinite(pm.bboSpread);
      const cand = {
        sig: {
          sigKey: `${gameKey}|PROP|${pm.slug}`, gameKey, dateIso, sport: "NBA", espnId,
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
            const pLast10 = extractNbaPropLast10(pl, pm.stat, pm.line, pickOver);
            const hits = pLast10.filter((x) => x.hit === 1).length;
            if (pickOver && pLast10.length >= 6 && hits >= Math.ceil(pLast10.length * 0.7)) {
              const avg10 = r2(pLast10.reduce((a, b) => a + b.v, 0) / pLast10.length);
              propHeaters.push({ player: pl.name, stat: pm.stat, target: wholeN, hits, n: pLast10.length, avg: avg10 });
            }
            return { playerAvg: r2(baseVal), adjMu: mu, stat: pm.stat, wholeTarget: wholeN, sampleGames: sampleN, oppName: pl.oppName, injBoost: r2(pl.injBoost || 0), pLast10, l10Hits: hits, l10N: pLast10.length };
          })(),
          distType, projMu: mu, projSigma: sigma,
          factors: [
            { label: "Player Baseline", impactPts: r2((baseVal - pm.line) * sDir), detail: `${pl.name} averages ${r2(baseVal)} ${pm.stat} (line ${pm.line})` },
            { label: "Opponent Defense", impactPts: r2(baseVal * (oppFactor - 1) * sDir), detail: `${pl.oppName} allows ${pl.oppDef} PPG` },
            { label: "Teammate Injury Boost", impactPts: r2(usageBoost * sDir), detail: usageBoost > 0 ? "Extra touches with starter out" : "Normal rotation usage" },
            { label: "Market Anchor Guardrail", impactPts: r2((modelP - rawP) * 20), detail: `Blends ${Math.round(shP.marketWeight * 100)}% liquid PM-US prior` }
          ],
          whatIf: { label: "Teammate-out usage bump (+10%)", deltaMargin: r2(mu * 0.10 * sDir), deltaProb: r3(0.065 * sDir) },
          shockTag: usageBoost > 0 ? `+${r2(usageBoost)} ${pm.stat} USG BOOST` : shockTag,
          featureVec, startMs, timeStr, isStarted
        },
        score: (hasBbo ? 2 : 0) + (cls.playable ? (cls.netEdge * 20 + 5) : -Math.abs(chosenAsk - 0.5))
      };

      const dedupKey = `${norm(pl.name)}|${pm.stat}`;
      const prev = bestPropByPlStat.get(dedupKey);
      if (!prev || cand.score > prev.score) bestPropByPlStat.set(dedupKey, cand);
    }

    // Fast alternate-line 100% Recent Form pass (streak-gated FIRST so zero wasted math!)
    const seenPfKeys = new Set(perfectForm.map((x) => x.pfKey));
    for (const pm of rawGameProps) {
      const pl = teamRoster.find((p) => !p.isOut && playerMatch(p.name, pm.playerNorm));
      if (!pl) continue;
      const stk = computeNbaStreaks(pl, pm.stat, pm.line);
      if (stk.overStreak < 3 && stk.underStreak < 3) continue;
      const askO = pm.is0Over ? pm.ask0 : pm.ask1;
      const askU = pm.is0Over ? pm.ask1 : pm.ask0;
      if (!isFinite(askO) && !isFinite(askU)) continue;
      let baseVal = 0;
      if (pm.stat === "PTS") baseVal = pl.pts;
      else if (pm.stat === "REB") baseVal = pl.reb;
      else if (pm.stat === "AST") baseVal = pl.ast;
      else if (pm.stat === "3PM") baseVal = pl.tpm;
      else if (pm.stat === "PRA") baseVal = pl.pts + pl.reb + pl.ast;
      else if (pm.stat === "DD" || pm.stat === "TD") baseVal = pl.pts;
      if (!isFinite(baseVal) || baseVal <= 0.1) continue;
      const oppFactor = clampP(1 + ((pl.oppDef / lgPpg) - 1) * 0.50, 0.94, 1.06);
      const boostPct = pl.injBoost >= 1.5 ? Math.min(0.07, pl.injBoost * 0.022) : 0;
      const mu = r2((baseVal * oppFactor) + r2(baseVal * boostPct));
      let rawO = 0.5, sigV = 1.5, dType = "negbin";
      if (pm.stat === "DD") {
        const p1 = negBinOverProb(9.5, pl.pts * oppFactor, 11.0), p2 = negBinOverProb(9.5, pl.reb * oppFactor, 7.5), p3 = negBinOverProb(9.5, pl.ast * oppFactor, 6.0);
        rawO = clampP((p1 * p2) + (p1 * p3) + (p2 * p3) - (2 * p1 * p2 * p3)); sigV = 0.35; dType = "normal_prop";
      } else if (pm.stat === "TD") {
        rawO = clampP(negBinOverProb(9.5, pl.pts * oppFactor, 11.0) * negBinOverProb(9.5, pl.reb * oppFactor, 7.5) * negBinOverProb(9.5, pl.ast * oppFactor, 6.0)); sigV = 0.25; dType = "normal_prop";
      } else if (pm.stat === "3PM") {
        rawO = poissonOverProb(pm.line, mu); sigV = r2(Math.sqrt(Math.max(0.5, mu))); dType = "poisson";
      } else {
        const dispR = pm.stat === "PRA" ? 14.0 : (pm.stat === "PTS" ? 11.0 : (pm.stat === "REB" ? 7.5 : 6.0));
        rawO = negBinOverProb(pm.line, mu, dispR); sigV = r2(Math.sqrt(mu + (mu * mu / dispR)));
      }
      const fO = marketFairMid(askO, askU);
      const shAlt = shrinkTowardMarket(rawO, fO, { bboSpread: pm.bboSpread, hasConfirmedOutShock: false, marketCat: "PROP", sampleGames: pl.gpTotal ?? 10, catCal: catCalMap[`NBA|PROP|${pm.stat}`] || null });
      const calO = shAlt.prob, calU = r4(1 - calO);
      const wN = pm.wholeTarget || Math.ceil(pm.line);
      const pushAlt = (isOv, sLen) => {
        const k = `${gameKey}|PF|${pm.slug}|${isOv ? "O" : "U"}`;
        if (seenPfKeys.has(k)) return;
        const pAsk = isOv ? askO : askU;
        if (!isFinite(pAsk)) return;
        seenPfKeys.add(k);
        const pMod = isOv ? calO : calU;
        const pCls = classifySignalFull(pMod, pAsk, DEFAULT_THETA);
        const pLbl = (pm.stat === "DD" || pm.stat === "TD") ? `${pl.name} ${isOv ? "Yes" : "No"} ${pm.stat}` : (isOv ? `${pl.name} ${wN}+ ${pm.stat}` : `${pl.name} Under ${wN} ${pm.stat}`);
        const l10Arr = extractNbaPropLast10(pl, pm.stat, pm.line, isOv);
        perfectForm.push({
          pfKey: k, sigKey: `${gameKey}|PROP|${pm.slug}`, gameKey, dateIso, sport: "NBA", espnId,
          marketCat: "PROP", marketType: pm.stat, statType: pm.stat,
          matchup: matchupStr, awayTeam, homeTeam, awayLogo, homeLogo,
          pickLabel: pLbl, lineVal: pm.line, wholeTarget: wN, side: isOv ? "over" : "under",
          playerName: pl.name, playerId: String(pl.id || ""), playerPos: String(pl.pos || ""),
          playerTeam: String(pl.team || ""), playerTeamLogo: pl.team === homeAbbr ? homeLogo : awayLogo,
          playerOppAbbr: pl.team === homeAbbr ? awayAbbr : homeAbbr, playerIsHome: pl.team === homeAbbr,
          pmSlug: pm.slug, modelProb: r4(pMod), pmAsk: pAsk, pmSpread: pm.bboSpread,
          baseEdge: pCls.netEdge, expRoi: pCls.expRoi, tier: pCls.tier,
          signalCategory: pCls.category, categoryLabel: pCls.categoryLabel,
          streakLen: sLen, totalGames: stk.totalGames, projMu: mu, projSigma: sigV, distType: dType,
          vis: { playerAvg: r2(baseVal), adjMu: mu, stat: pm.stat, wholeTarget: wN, sampleGames: pl.gpTotal ?? 10, oppName: pl.oppName, injBoost: r2(pl.injBoost || 0), pLast10: l10Arr, l10Hits: l10Arr.filter((x) => x.hit === 1).length, l10N: l10Arr.length },
          factors: [
            { label: "Player Baseline", impactPts: r2((baseVal - pm.line) * (isOv ? 1 : -1)), detail: `${pl.name} averages ${r2(baseVal)} ${pm.stat} (line ${pm.line})` },
            { label: "Opponent Defense", impactPts: r2(baseVal * (oppFactor - 1) * (isOv ? 1 : -1)), detail: `${pl.oppName} allows ${pl.oppDef} PPG` },
            { label: "Market Anchor Guardrail", impactPts: r2((pMod - (isOv ? rawO : r4(1 - rawO))) * 20), detail: `Blends ${Math.round(shAlt.marketWeight * 100)}% PM-US prior` }
          ],
          startMs, timeStr, isStarted
        });
      };
      if (stk.overStreak >= 3) pushAlt(true, stk.overStreak);
      if (stk.underStreak >= 3) pushAlt(false, stk.underStreak);
    }

    for (const item of bestPropByPlStat.values()) signals.push(item.sig);
    for (const sh of gameShocks) { sh.linkedSigKey = mlSigKey; shocks.push(sh); }

    matchups.push({
      gameKey, dateIso, sport: "NBA", espnId, startMs, timeStr,
      status: stType, awayTeam, homeTeam, awayAbbr, homeAbbr,
      awayLogo, homeLogo, awayRecord, homeRecord,
      awayScore: awayC.score != null && awayC.score !== "" ? Number(awayC.score) : null,
      homeScore: homeC.score != null && homeC.score !== "" ? Number(homeC.score) : null,
      venue: comp.venue?.fullName || "",
      pmEventSlug: pmMl ? pmMl.evSlug : "",
      meta: (() => {
        const awayLast10 = Array.isArray(brainTeams?.[awayAbbr]?.last10) ? brainTeams[awayAbbr].last10 : [];
        const homeLast10 = Array.isArray(brainTeams?.[homeAbbr]?.last10) ? brainTeams[homeAbbr].last10 : [];
        propHeaters.sort((a, b) => (b.hits / b.n) - (a.hits / a.n));
        const nuggets = buildTeamBroadcastNuggets({
          sport: "NBA", awayTeam, homeTeam, awayAbbr, homeAbbr, awayLast10, homeLast10,
          projTotal: projScore.total, projHomeMargin, venue: comp.venue?.fullName || "",
          awayB2b: b2bTeams.has(awayAbbr), homeB2b: b2bTeams.has(homeAbbr),
          awayGames4d: aSt.gamesLast4d || 0, homeGames4d: hSt.gamesLast4d || 0,
          shocks: gameShocks, propHeaters
        });
        return {
          projHomeMargin, projTotal: projScore.total, projAwayScore: projScore.away, projHomeScore: projScore.home, projScore,
          awayNet: aSt.netRating, homeNet: hSt.netRating,
          awayPpg: aSt.ppg, homePpg: hSt.ppg,
          awayB2b: b2bTeams.has(awayAbbr), homeB2b: b2bTeams.has(homeAbbr),
          shockCount: gameShocks.length, awayLast10, homeLast10, nuggets
        };
      })()
    });
  }

  const poolCount = Object.keys(playerPool || {}).length;
  return {
    matchups,
    signals,
    shocks,
    perfectForm: perfectForm.sort((a, b) => (b.streakLen - a.streakLen) || (b.baseEdge - a.baseEdge)).slice(0, 100),
    trainingGames,
    pmSummary: `${pmRes.summary} · ${standingsCount} teams · ${poolCount} players (${poolDiag})${skippedLiveOrFinal ? ` · ${skippedLiveOrFinal} live/final hidden` : ""}`,
    maintenance: pmRes.maintenance
  };
}
