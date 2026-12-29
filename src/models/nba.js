/**
 * src/models/nba.js - Audited Model #1: Bottom-Up NBA Engine (v3.2)
 * Upgrades:
 *  - Fixes ESPN standings traversal (`node.standings`) so all 30 teams load real Net Rating, PPG, OPPG, L10.
 *  - Pulls all ~300 active NBA players' per-game averages (PTS, REB, AST, 3PM, MIN) in 1 cached call
 *    (cached 6h in D1 kv_state) to power BOTH full-roster Player Props and accurate Injury Shock deltas.
 *  - Calibrates Gen 1 priors (0.72 Net Rating, 2.20 HCA, 12.2 sigma) and incremental injury shrinkage (0.60).
 *  - Fixes What-If scenario direction signs so flipping an injury reflects the actual picked side.
 */

import { kvGetJson, kvSetJson } from "../db.js";
import {
  DEFAULT_THETA, calcNetEdge, clampP, classifyEdgeTier, formatCstTime,
  negBinOverProb, norm, poissonOverProb, probOverNormal, probSpreadCover,
  r2, r3, r4, sgn, tokMatch
} from "../math.js";
import { fetchPolymarketNba, matchEventMarketToGame } from "../polymarket.js";

const ESPN_NBA = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba";
const ESPN_STANDINGS = "https://site.api.espn.com/apis/v2/sports/basketball/nba/standings";
const ESPN_BY_ATHLETE_BASE = "https://site.web.api.espn.com/apis/common/v3/sports/basketball/nba/statistics/byathlete";

const ABBR_ALIAS = {
  GS: "GSW", GSW: "GSW",
  NO: "NOP", NOP: "NOP",
  NY: "NYK", NYK: "NYK",
  SA: "SAS", SAS: "SAS",
  UTAH: "UTA", UTA: "UTA",
  WSH: "WAS", WAS: "WAS",
  PHX: "PHX", PHO: "PHX",
  BKN: "BKN", BRK: "BKN"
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
    const r = await fetch(url, { headers: { "Accept": "application/json", "User-Agent": "MentalModels/3.2" } });
    if (!r.ok) return null;
    return await r.json();
  } catch {
    return null;
  }
}

/**
 * Traverses ESPN standings including nested `children[].standings.entries[]`.
 */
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
          ppg: r2(ppg),
          oppg: r2(oppg),
          netRating: r2(diff),
          winPct: r3(winPct),
          l10Pct: r3(l10Pct),
          record: `${wins}-${losses}`,
          streak: String(stats.streak_disp || "")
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
  // Handle "made-attempted" strings like "2.6-6.8" -> 2.6
  if (/^\d+(?:\.\d+)?-\d+(?:\.\d+)?$/.test(s)) return Number(s.split("-")[0]);
  const n = Number(s.replace(/,/g, ""));
  return isFinite(n) ? n : NaN;
}

function ingestByAthletePayload(json, players) {
  if (!json || !Array.isArray(json.athletes)) return 0;
  const topCats = Array.isArray(json.categories) ? json.categories : [];
  const catByName = {};
  for (const c of topCats) {
    if (c && c.name && Array.isArray(c.names)) catByName[c.name] = c.names;
  }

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

    players[k] = {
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

/**
 * Fetches & caches ~250-300 active NBA players' per-game averages (PTS, REB, AST, 3PM, MIN) for 6 hours in D1.
 * Uses clean paginated ESPN Web v3 `byathlete` calls (limit=100, pages 1-3) with automatic no-param fallback.
 */
async function getNbaPlayerPool(db, budget) {
  const cached = await kvGetJson(db, "NBA_PLAYER_POOL_V2", null);
  const sixHours = 6 * 3600000;
  if (cached && cached.updatedAt && (Date.now() - cached.updatedAt) < sixHours && cached.players && Object.keys(cached.players).length >= 50) {
    return { players: cached.players, diag: "cached" };
  }

  const players = {};
  const diagParts = [];

  // Fetch pages 1-3 with limit=100 (clean ESPN Web v3 parameters, no invalid sort/category rejection)
  const urls = [
    `${ESPN_BY_ATHLETE_BASE}?isqualified=false&limit=100&page=1&sort=offensive.avgPoints:desc`,
    `${ESPN_BY_ATHLETE_BASE}?isqualified=false&limit=100&page=2&sort=offensive.avgPoints:desc`,
    `${ESPN_BY_ATHLETE_BASE}?isqualified=false&limit=100&page=3&sort=offensive.avgPoints:desc`
  ];

  const grant = budget.take(urls.length, 24);
  const resps = await Promise.allSettled(
    urls.slice(0, grant).map((u) => fetch(u, { headers: { "Accept": "application/json", "User-Agent": "MentalModels/3.2" } }))
  );

  for (let i = 0; i < resps.length; i++) {
    const r = resps[i];
    if (r.status !== "fulfilled") { diagParts.push(`p${i + 1}:err`); continue; }
    if (!r.value.ok) { diagParts.push(`p${i + 1}:${r.value.status}`); continue; }
    try {
      const j = await r.value.json();
      const cnt = ingestByAthletePayload(j, players);
      diagParts.push(`p${i + 1}:${cnt}`);
    } catch {
      diagParts.push(`p${i + 1}:parse`);
    }
  }

  // Fallback: minimal valid URL (`?limit=100&page=1` + `?category=offensive&limit=100&page=1`) if sort param failed
  if (Object.keys(players).length < 25 && budget.remaining(20) >= 2) {
    const fbUrls = [
      `${ESPN_BY_ATHLETE_BASE}?limit=100&page=1`,
      `${ESPN_BY_ATHLETE_BASE}?category=offensive&limit=100&page=1`
    ];
    budget.take(fbUrls.length);
    const fbResps = await Promise.allSettled(
      fbUrls.map((u) => fetch(u, { headers: { "Accept": "application/json", "User-Agent": "MentalModels/3.2" } }))
    );
    for (let i = 0; i < fbResps.length; i++) {
      const r = fbResps[i];
      if (r.status !== "fulfilled" || !r.value.ok) {
        diagParts.push(`fb${i + 1}:${r.status === "fulfilled" ? r.value.status : "err"}`);
        continue;
      }
      try {
        const j = await r.value.json();
        const cnt = ingestByAthletePayload(j, players);
        diagParts.push(`fb${i + 1}:${cnt}`);
      } catch {
        diagParts.push(`fb${i + 1}:parse`);
      }
    }
  }

  const total = Object.keys(players).length;
  if (total >= 30) {
    await kvSetJson(db, "NBA_PLAYER_POOL_V2", { updatedAt: Date.now(), count: total, players });
  }
  return { players, diag: diagParts.join(",") };
}

function parseInjuriesMap(json) {
  const byTeam = {};
  if (!json || !Array.isArray(json.injuries)) return byTeam;
  for (const grp of json.injuries) {
    const tName = norm(grp.displayName || grp.team?.displayName || "");
    const tAbbr = canonAbbr(grp.team?.abbreviation);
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

function lookupPlayerStats(name, playerPool, teamLeaders) {
  const n = norm(name);
  if (playerPool && playerPool[n]) return playerPool[n];
  let pts = 0, reb = 0, ast = 0, found = false;
  for (const ld of (teamLeaders || [])) {
    if (tokMatch(ld.name, n)) {
      found = true;
      if (ld.cat === "points") pts = Math.max(pts, ld.val);
      if (ld.cat === "rebounds") reb = Math.max(reb, ld.val);
      if (ld.cat === "assists") ast = Math.max(ast, ld.val);
    }
  }
  return found ? { name, pts, reb, ast, tpm: 0, min: 32, fullStats: false } : null;
}

/**
 * Estimates incremental spread impact for an injured player using actual roster stats.
 * Bench/two-way players carry ~0.35 pts; 20+ PPG starters scale up to 4.2 pts before 0.60 incremental shrinkage.
 */
function estimateInjuryImpact(inj, playerPool, teamLeaders) {
  const st = lookupPlayerStats(inj.playerName, playerPool, teamLeaders);
  const isRotationStar = Boolean(st && (st.pts >= 13.5 || st.min >= 26 || (st.pts >= 10 && st.ast >= 5)));

  const fullImpact = st
    ? Math.min(4.2, Math.max(0.35, (st.pts * 0.11) + (st.ast * 0.14) + (st.reb * 0.06)))
    : 0.35;

  const statusMult = inj.status === "OUT" ? 1.0 : (inj.status === "DOUBTFUL" ? 0.75 : 0.40);
  // 0.60 incremental shrinkage prevents double-counting absences already baked into season Net Rating
  const incremental = fullImpact * statusMult * (isRotationStar ? 0.60 : 0.65);

  return {
    fullImpact: r2(fullImpact),
    expectedImpact: r2(incremental),
    isRotationStar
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

export async function runNbaModel(db, dateIso, ymd, prevDateYmd, weights, budget) {
  // Phase 1: ESPN schedule, yesterday's B2B slate, 30-team standings, injuries, and cached 300-player pool
  const [sbToday, sbPrev, standingsJson, injuriesJson, poolRes] = await Promise.all([
    fetchJsonSafe(`${ESPN_NBA}/scoreboard?dates=${ymd}`, budget),
    fetchJsonSafe(`${ESPN_NBA}/scoreboard?dates=${prevDateYmd}`, budget),
    fetchJsonSafe(ESPN_STANDINGS, budget),
    fetchJsonSafe(`${ESPN_NBA}/injuries`, budget),
    getNbaPlayerPool(db, budget)
  ]);

  const playerPool = poolRes?.players || {};
  const poolDiag = poolRes?.diag || '';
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
  for (const ev of events) {
    const comp = ev.competitions?.[0];
    const awayC = comp?.competitors?.find((c) => c.homeAway === "away");
    const homeC = comp?.competitors?.find((c) => c.homeAway === "home");
    if (!awayC || !homeC) continue;
    todayGamesMeta.push({
      awayTeam: awayC.team?.displayName || awayC.team?.name || "",
      homeTeam: homeC.team?.displayName || homeC.team?.name || "",
      awayAbbr: canonAbbr(awayC.team?.abbreviation),
      homeAbbr: canonAbbr(homeC.team?.abbreviation),
      startMs: Date.parse(ev.date || comp.date || "") || 0
    });
  }

  // Phase 2: Hydrate Polymarket US full markets (ML + Spread + Total + Props) for today's exact NBA games
  const pmRes = await fetchPolymarketNba(budget, todayGamesMeta);
  const pmMarkets = pmRes.markets || [];

  const matchups = [];
  const signals = [];
  const shocks = [];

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
    const evalSideInjuries = (list, sideTeam, sideAbbr, sideLogo, oppLogo, sideLeaders, isHome) => {
      let totalLoss = 0;

      // Active top teammates from player pool (fallback to ESPN leaders)
      const poolTeammates = Object.values(playerPool || {})
        .filter((p) => p.team === sideAbbr && !list.some((inj) => inj.status === "OUT" && tokMatch(p.name, inj.playerName)))
        .sort((a, b) => b.pts - a.pts)
        .slice(0, 2);

      const activeTopTeammates = poolTeammates.length
        ? poolTeammates.map((p) => ({ name: p.name, pos: p.pos, cat: "points" }))
        : sideLeaders.filter((ld) => !list.some((inj) => inj.status === "OUT" && tokMatch(ld.name, inj.playerName))).slice(0, 2);

      // Process ALL injuries (no arbitrary 6-player slice)
      for (const inj of list) {
        const imp = estimateInjuryImpact(inj, playerPool, sideLeaders);
        totalLoss += imp.expectedImpact;

        // Only surface meaningful rotation shocks (>= 0.90 incremental pts) instead of bench noise
        if (imp.isRotationStar && imp.expectedImpact >= 0.90) {
          const mlDelta = r3((imp.expectedImpact / (weights.sigma_margin || 12.2)) * 0.36);
          const boosts = activeTopTeammates.map((tm) => ({
            player: tm.name,
            pos: tm.pos || "",
            boostLabel: tm.cat === "points"
              ? `+${r2(imp.expectedImpact * 1.1)} PTS · +${r2(imp.expectedImpact * 1.3)}% USG`
              : (tm.cat === "rebounds" ? `+${r2(imp.expectedImpact * 0.5)} REB` : `+${r2(imp.expectedImpact * 0.45)} AST`)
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
            severity: imp.expectedImpact >= 1.65 ? "HIGH" : "MEDIUM",
            spreadDelta: isHome ? r2(-imp.expectedImpact) : r2(imp.expectedImpact),
            mlDelta: isHome ? -mlDelta : mlDelta,
            summary: `${inj.playerName} (${inj.status}) shifts ${sideTeam} by -${imp.expectedImpact} pts${inj.detail ? ` · ${inj.detail}` : ""}`,
            teammates: boosts,
            linkedSigKey: ""
          });
        }
      }
      return Math.min(4.2, r2(totalLoss));
    };

    const awayInjLoss = evalSideInjuries(aInjList, awayTeam, awayAbbr, awayLogo, homeLogo, aLeaders, false);
    const homeInjLoss = evalSideInjuries(hInjList, homeTeam, homeAbbr, homeLogo, awayLogo, hLeaders, true);

    const netDiff = (hSt.netRating - aSt.netRating);
    const formDiff = ((hSt.l10Pct - aSt.l10Pct) * 6.0);
    const restDiff = (b2bTeams.has(awayAbbr) ? 1 : 0) - (b2bTeams.has(homeAbbr) ? 1 : 0);
    const injDiff = (awayInjLoss - homeInjLoss);

    const fNet = netDiff * (weights.w_net_rating ?? 0.72);
    const fHca = (weights.w_home_court ?? 2.20);
    const fForm = formDiff * (weights.w_recent_form ?? 0.30);
    const fRest = restDiff * (weights.w_rest_fatigue ?? 1.40);
    const fInj = injDiff * (weights.w_injury_shock ?? 1.00);

    const projHomeMargin = r2(fNet + fHca + fForm + fRest + fInj);
    const sigmaMargin = Number(weights.sigma_margin || 12.2);

    const rawHomePts = ((hSt.ppg + aSt.oppg) / 2) + (projHomeMargin / 2) - (homeInjLoss * 0.45);
    const rawAwayPts = ((aSt.ppg + hSt.oppg) / 2) - (projHomeMargin / 2) - (awayInjLoss * 0.45);
    const projTotal = r2(Math.max(192, Math.min(258, (rawHomePts + rawAwayPts) * (weights.w_total_pace ?? 1.0))));
    const sigmaTotal = Number(weights.sigma_total || 14.8);

    const pHomeWin = probSpreadCover(0, projHomeMargin, sigmaMargin);
    const pAwayWin = r4(1 - pHomeWin);

    // Match Polymarket US markets for this exact game (with 18-hour date guard)
    const gamePm = pmMarkets.filter((pm) => pm.kind !== "prop" && matchEventMarketToGame(pm, awayTeam, homeTeam, awayAbbr, homeAbbr, startMs));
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

    // Direction-aware What-If builder (fixes always-positive Math.abs bug)
    const buildGameWhatIf = (pickHome) => {
      if (gameShocks.length) {
        const sh = gameShocks[0];
        // Flipping the shock reverses sh.spreadDelta (which is in Home points)
        const flipHomeDelta = -Number(sh.spreadDelta || 0);
        const flipHomeMl = -Number(sh.mlDelta || 0);
        const dir = pickHome ? 1 : -1;
        return {
          label: `What if ${sh.playerName} (${sh.status}) plays instead?`,
          deltaMargin: r2(flipHomeDelta * dir),
          deltaProb: r3(flipHomeMl * dir)
        };
      }
      return {
        label: "Simulate a late starter scratch on picked side (-2.5 pts)",
        deltaMargin: -2.5,
        deltaProb: -0.068
      };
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
    const mlSigKey = `${gameKey}|ML`;

    signals.push({
      sigKey: mlSigKey, gameKey, dateIso, sport: "NBA", espnId,
      marketCat: "GAME_LINE", marketType: "ML", matchup: matchupStr,
      awayTeam, homeTeam, awayLogo, homeLogo,
      pickLabel: `${pickHomeMl ? homeTeam : awayTeam} ML`,
      playerName: "", statType: "", lineVal: 0, side: pickHomeMl ? "home" : "away",
      pmSlug: mlSlug, modelProb: r4(mlModelP),
      pmAsk: isFinite(mlAsk) ? mlAsk : null, pmBid: mlBid, pmSpread: mlSpread,
      baseEdge: mlEdge, tier: classifyEdgeTier(mlEdge).tier,
      distType: "normal_margin", projMu: pickHomeMl ? projHomeMargin : -projHomeMargin, projSigma: sigmaMargin,
      factors: buildGameFactors(pickHomeMl), whatIf: buildGameWhatIf(pickHomeMl), shockTag,
      featureVec, startMs, timeStr, isStarted
    });

    // B. SPREAD
    if (pmSpreads.length) {
      // Only evaluate main/near-main spreads (ask in [0.22, 0.78] or within 3.5 pts of official mainSpreadLine)
      const mainSpreads = pmSpreads.filter((sp) => {
        if (!isFinite(sp.ask0) || !isFinite(sp.ask1)) return false;
        const nearMain = sp.evMainSpread != null && Math.abs(Math.abs(sp.line0) - sp.evMainSpread) <= 3.5;
        const balancedPx = sp.ask0 >= 0.22 && sp.ask0 <= 0.78 && sp.ask1 >= 0.22 && sp.ask1 <= 0.78;
        return nearMain || balancedPx;
      });
      const spPool = mainSpreads.length ? mainSpreads : pmSpreads.filter((sp) => isFinite(sp.ask0) && sp.ask0 >= 0.15 && sp.ask0 <= 0.85);
      let bestSp = null;
      for (const sp of spPool) {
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
          edge: pickH ? eH : eA,
          isExactMain: sp.evMainSpread != null && Math.abs(Math.abs(homeLine) - sp.evMainSpread) <= 0.6
        };
        if (!bestSp || (cand.edge > 0.015 ? cand.edge > bestSp.edge : (cand.isExactMain && !bestSp.isExactMain) || cand.edge > bestSp.edge)) {
          bestSp = cand;
        }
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
          factors: buildGameFactors(bestSp.pickH), whatIf: buildGameWhatIf(bestSp.pickH), shockTag,
          featureVec, startMs, timeStr, isStarted
        });
      }
    }

    // C. TOTAL
    if (pmTotals.length) {
      const mainTotals = pmTotals.filter((tot) => {
        if (!isFinite(tot.ask0) || !isFinite(tot.ask1)) return false;
        const nearMain = tot.evMainTotal != null && Math.abs(tot.totalLine - tot.evMainTotal) <= 4.0;
        const balancedPx = tot.ask0 >= 0.22 && tot.ask0 <= 0.78 && tot.ask1 >= 0.22 && tot.ask1 <= 0.78;
        return nearMain || balancedPx;
      });
      const totPool = mainTotals.length ? mainTotals : pmTotals.filter((tot) => isFinite(tot.ask0) && tot.ask0 >= 0.15 && tot.ask0 <= 0.85);
      let bestTot = null;
      for (const tot of totPool) {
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
          edge: pickOver ? eO : eU,
          isExactMain: tot.evMainTotal != null && Math.abs(tot.totalLine - tot.evMainTotal) <= 0.6
        };
        if (!bestTot || (cand.edge > 0.015 ? cand.edge > bestTot.edge : (cand.isExactMain && !bestTot.isExactMain) || cand.edge > bestTot.edge)) {
          bestTot = cand;
        }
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

    // D. FULL-ROSTER NBA PLAYER PROPS (Matches all ~300 players + team leaders for PTS, REB, AST, 3PM, PRA, DD, TD)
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
          isOut: (isHomeP ? hInjList : aInjList).some((i) => i.status === "OUT" && tokMatch(p.name, i.playerName))
        });
        seenPl.add(norm(p.name));
      }
    }
    // Supplement with ESPN leaders in case a player isn't in top-300 yet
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
          isOut: (isHomeP ? hInjList : aInjList).some((i) => i.status === "OUT" && tokMatch(l.name, i.playerName))
        });
      }
    }

    const pmProps = pmMarkets.filter((pm) => pm.kind === "prop" && (!pm.evSlug || !pmMl?.evSlug || pm.evSlug === pmMl.evSlug));
    const bestPropByPlStat = new Map();

    for (const pm of pmProps) {
      const pl = teamRoster.find((p) => !p.isOut && tokMatch(p.name, pm.playerNorm));
      if (!pl) continue;

      // Require complete multi-category stats before pricing PRA / DD / TD (never fire on 0-rebound leader fallbacks)
      if ((pm.stat === "PRA" || pm.stat === "DD" || pm.stat === "TD") && (!pl.fullStats || pl.pts <= 0 || pl.reb <= 0 || pl.ast <= 0)) {
        continue;
      }

      let baseVal = 0;
      if (pm.stat === "PTS") baseVal = pl.pts;
      else if (pm.stat === "REB") baseVal = pl.reb;
      else if (pm.stat === "AST") baseVal = pl.ast;
      else if (pm.stat === "3PM") baseVal = pl.tpm;
      else if (pm.stat === "PRA") baseVal = pl.pts + pl.reb + pl.ast;
      else if (pm.stat === "DD" || pm.stat === "TD") baseVal = pl.pts;
      if (!isFinite(baseVal) || baseVal <= 0.1) continue;

      const oppFactor = clampP(pl.oppDef / 113.5, 0.90, 1.12);
      const usageBoost = pl.injBoost >= 1.2
        ? (pm.stat === "PTS" ? pl.injBoost * 0.75 : (pm.stat === "PRA" ? pl.injBoost * 1.1 : (pm.stat === "3PM" ? pl.injBoost * 0.14 : pl.injBoost * 0.30)))
        : 0;

      let pOver = 0.5, mu = r2((baseVal * oppFactor) + usageBoost), sigma = 1.5, distType = "negbin";
      if (pm.stat === "DD") {
        const pPts10 = negBinOverProb(9.5, pl.pts * oppFactor + pl.injBoost * 0.6, 11.0);
        const pReb10 = negBinOverProb(9.5, pl.reb * oppFactor + pl.injBoost * 0.25, 7.5);
        const pAst10 = negBinOverProb(9.5, pl.ast * oppFactor + pl.injBoost * 0.25, 6.0);
        pOver = clampP((pPts10 * pReb10) + (pPts10 * pAst10) + (pReb10 * pAst10) - (2 * pPts10 * pReb10 * pAst10));
        mu = r2(pOver);
        sigma = 0.35;
        distType = "normal_prop";
      } else if (pm.stat === "TD") {
        const pPts10 = negBinOverProb(9.5, pl.pts * oppFactor, 11.0);
        const pReb10 = negBinOverProb(9.5, pl.reb * oppFactor, 7.5);
        const pAst10 = negBinOverProb(9.5, pl.ast * oppFactor, 6.0);
        pOver = clampP(pPts10 * pReb10 * pAst10);
        mu = r2(pOver);
        sigma = 0.25;
        distType = "normal_prop";
      } else if (pm.stat === "3PM") {
        pOver = poissonOverProb(pm.line, mu);
        sigma = r2(Math.sqrt(Math.max(0.5, mu)));
        distType = "poisson";
      } else {
        const dispR = pm.stat === "PRA" ? 14.0 : (pm.stat === "PTS" ? 11.0 : (pm.stat === "REB" ? 7.5 : 6.0));
        pOver = negBinOverProb(pm.line, mu, dispR);
        sigma = r2(Math.sqrt(mu + (mu * mu / dispR)));
        distType = "negbin";
      }

      const pUnder = r4(1 - pOver);
      const askOver = pm.is0Over ? pm.ask0 : pm.ask1;
      const askUnder = pm.is0Over ? pm.ask1 : pm.ask0;
      const eO = isFinite(askOver) ? calcNetEdge(pOver, askOver, DEFAULT_THETA) : -9;
      const eU = isFinite(askUnder) ? calcNetEdge(pUnder, askUnder, DEFAULT_THETA) : -9;
      const pickOver = isFinite(askOver) && isFinite(askUnder) ? (eO >= eU) : (pOver >= pUnder);
      const chosenAsk = pickOver ? askOver : askUnder;
      const edge = pickOver ? eO : eU;
      const sDir = pickOver ? 1 : -1;

      // Strictly ignore extreme lottery milestone rungs (< 18% or > 82% ask) where tail variance dominates
      if (!isFinite(chosenAsk) || chosenAsk < 0.18 || chosenAsk > 0.82) continue;
      const isExtremeRung = false;
      const hasBbo = pm.bboSpread != null && isFinite(pm.bboSpread);

      const cand = {
        sig: {
          sigKey: `${gameKey}|PROP|${pm.slug}`, gameKey, dateIso, sport: "NBA", espnId,
          marketCat: "PROP", marketType: pm.stat, matchup: matchupStr,
          awayTeam, homeTeam, awayLogo, homeLogo,
          pickLabel: pm.stat === "DD" || pm.stat === "TD"
            ? `${pl.name} ${pickOver ? "Yes" : "No"} ${pm.stat}`
            : `${pl.name} ${pickOver ? "Over" : "Under"} ${pm.line} ${pm.stat}`,
          playerName: pl.name, statType: pm.stat, lineVal: pm.line, side: pickOver ? "over" : "under",
          pmSlug: pm.slug, modelProb: r4(pickOver ? pOver : pUnder),
          pmAsk: isFinite(chosenAsk) ? chosenAsk : null,
          pmBid: pm.bid0, pmSpread: pm.bboSpread,
          baseEdge: edge, tier: classifyEdgeTier(edge).tier,
          distType, projMu: mu, projSigma: sigma,
          factors: [
            { label: "Season Average", impactPts: r2((baseVal - pm.line) * sDir), detail: `${pl.name} averages ${r2(baseVal)} ${pm.stat}` },
            { label: "Opponent Defense", impactPts: r2(baseVal * (oppFactor - 1) * sDir), detail: `${pl.oppName} allows ${pl.oppDef} PPG` },
            { label: "Teammate Injury Boost", impactPts: r2(usageBoost * sDir), detail: usageBoost > 0 ? "Extra touches with starter out" : "Normal rotation usage" }
          ],
          whatIf: { label: "Teammate-out usage bump (+10%)", deltaMargin: r2(mu * 0.10 * sDir), deltaProb: r3(0.065 * sDir) },
          shockTag: usageBoost > 0 ? `+${r2(usageBoost)} ${pm.stat} USG BOOST` : shockTag,
          featureVec, startMs, timeStr, isStarted
        },
        // Ranking score: prefer non-extreme main line with live BBO and highest edge (or closest to 50/50)
        score: (isExtremeRung ? -10 : 0) + (hasBbo ? 2 : 0) + (edge > 0.015 ? (edge * 20) : -Math.abs((chosenAsk ?? 0.5) - 0.5))
      };

      // Collapse alt-line ladder to 1 cleanest line per (player, stat)
      const dedupKey = `${norm(pl.name)}|${pm.stat}`;
      const prev = bestPropByPlStat.get(dedupKey);
      if (!prev || cand.score > prev.score) {
        bestPropByPlStat.set(dedupKey, cand);
      }
    }

    for (const item of bestPropByPlStat.values()) {
      signals.push(item.sig);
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

  const poolCount = Object.keys(playerPool || {}).length;
  return {
    matchups,
    signals,
    shocks,
    pmSummary: `${pmRes.summary} · ${standingsCount} teams · ${poolCount} players (${poolDiag})`,
    maintenance: pmRes.maintenance
  };
}
