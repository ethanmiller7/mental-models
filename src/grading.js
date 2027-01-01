/**
 * src/grading.js - Multi-Sport ESPN Grading, Full-Slate Ridge Learning &
 * Empirical Bayes Category-Level Self-Learning Engine (V3.6)
 *
 * Tunes TWO independent levels automatically with strict anti-overfit guardrails:
 *  1) Sport Margin Weights (`model_generations`) from unbiased `training_games` (every 15 NBA / 25 MCBB games)
 *  2) Subcategory Market Calibration (`category_calibration`) per `(sport, market_cat, sub_type)`
 *     once `N >= 15` settled picks accumulate in that subcategory (Empirical Bayes shrinkage!).
 */

import { getActiveGeneration, getDefaultWeights } from "./db.js";
import { SubrequestBudget, nextYmd, norm, playerMatch, prevYmd, r1, r3, r4, sgn, tokMatch } from "./math.js";

const ESPN_ENDPOINTS = {
  NBA:  (ymd) => `https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates=${ymd}`,
  MCBB: (ymd) => `https://site.api.espn.com/apis/site/v2/sports/basketball/mens-college-basketball/scoreboard?dates=${ymd}&groups=50&limit=350`,
  NHL:  (ymd) => `https://site.api.espn.com/apis/site/v2/sports/hockey/nhl/scoreboard?dates=${ymd}`,
  CFB:  (ymd) => `https://site.api.espn.com/apis/site/v2/sports/football/college-football/scoreboard?dates=${ymd}&groups=80&limit=200`,
  NFL:  (ymd) => `https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard?dates=${ymd}`
};
const ESPN_NBA = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba";
const ESPN_NHL = "https://site.api.espn.com/apis/site/v2/sports/hockey/nhl";
const ESPN_NFL = "https://site.api.espn.com/apis/site/v2/sports/football/nfl";
const ESPN_TENNIS = "https://site.api.espn.com/apis/site/v2/sports/tennis";

function gradeGameLine(p, fg) {
  const s = String(p.pick_label || "").trim();
  const storedSide = String(p.side || "").toLowerCase();

  const tm = s.match(/^(Over|Under)\s+(\d+(?:\.\d+)?)$/i);
  if (tm) {
    const tot = fg.awayScore + fg.homeScore;
    const ln = (p.line_val != null && isFinite(Number(p.line_val))) ? Number(p.line_val) : Number(tm[2]);
    const diff = r1(tot - ln);
    if (Math.abs(diff) < 0.001) return { result: "Void", score: `Total ${tot} (Push vs ${ln} · ${fg.scoreStr})`, actualVal: tot };
    const isOver = storedSide === "over" ? true : (storedSide === "under" ? false : tm[1].toLowerCase() === "over");
    const win = isOver ? (tot > ln) : (tot < ln);
    return { result: win ? "Win" : "Loss", score: `Total ${tot} (${sgn(diff)} vs ${ln} · ${fg.scoreStr})`, actualVal: tot };
  }

  const sm = s.match(/^(.+?)\s+([+-]\d+(?:\.\d+)?)$/);
  if (sm) {
    const ln = (p.line_val != null && isFinite(Number(p.line_val)) && Number(p.line_val) !== 0) ? Number(p.line_val) : Number(sm[2]);
    // Trust stored `p.side` ("home" / "away") directly to eliminate college name ambiguity!
    const isHome = storedSide === "home" ? true : (storedSide === "away" ? false : tokMatch(norm(sm[1]), norm(fg.homeTeam)));
    const teamDiff = isHome ? (fg.homeScore - fg.awayScore) : (fg.awayScore - fg.homeScore);
    const coverBy = r1(teamDiff + ln);
    if (Math.abs(coverBy) < 0.001) return { result: "Void", score: `${fg.scoreStr} (${sgn(teamDiff)} · Push)`, actualVal: teamDiff };
    const verdict = coverBy > 0 ? `Covered by ${Math.abs(coverBy)}` : `Missed by ${Math.abs(coverBy)}`;
    return { result: coverBy > 0 ? "Win" : "Loss", score: `${fg.scoreStr} (${sgn(teamDiff)} · ${verdict})`, actualVal: teamDiff };
  }

  const mlTeam = norm(s.replace(/\s+ML$/i, ""));
  if (fg.homeScore === fg.awayScore) {
    return { result: "Void", score: `Tie (${fg.scoreStr})`, actualVal: 0 };
  }
  const isHome = storedSide === "home" ? true : (storedSide === "away" ? false : tokMatch(mlTeam, norm(fg.homeTeam)));
  const teamDiff = isHome ? (fg.homeScore - fg.awayScore) : (fg.awayScore - fg.homeScore);
  const win = teamDiff > 0;
  const suffix = String(p.sport || "").toUpperCase() === "TENNIS"
    ? `(${fg.awayScore}-${fg.homeScore} sets)`
    : (win ? `(Won by ${teamDiff})` : `(Lost by ${Math.abs(teamDiff)})`);
  return { result: win ? "Win" : "Loss", score: `${fg.scoreStr} ${suffix}`, actualVal: teamDiff };
}

async function fetchEventBoxscorePlayers(espnId) {
  if (!espnId) return null;
  try {
    const r = await fetch(`${ESPN_NBA}/summary?event=${encodeURIComponent(espnId)}`, {
      headers: { "Accept": "application/json", "User-Agent": "MentalModels/3.6" }
    });
    if (!r.ok) return null;
    const j = await r.json();
    const state = String(j.header?.competitions?.[0]?.status?.type?.state || "").toLowerCase();
    if (state !== "post") return null;

    const map = {};
    for (const tm of (j.boxscore?.players || [])) {
      for (const grp of (tm.statistics || [])) {
        const labels = (grp.labels || grp.names || []).map((x) => String(x).toUpperCase());
        const idxMin = labels.indexOf("MIN"), idxPts = labels.indexOf("PTS");
        const idxReb = labels.indexOf("REB"), idxAst = labels.indexOf("AST");
        const idxStl = labels.indexOf("STL"), idxBlk = labels.indexOf("BLK");
        const idx3pt = labels.findIndex((l) => l === "3PT" || l === "3PM");

        for (const row of (grp.athletes || [])) {
          const nm = row.athlete?.displayName || row.athlete?.shortName || "";
          if (!nm) continue;
          const st = row.stats || [];
          const didNotPlay = row.didNotPlay === true || !st.length || (idxMin >= 0 && (!st[idxMin] || st[idxMin] === "0" || st[idxMin] === "--"));
          const pts = idxPts >= 0 ? Number(st[idxPts]) : NaN;
          const reb = idxReb >= 0 ? Number(st[idxReb]) : NaN;
          const ast = idxAst >= 0 ? Number(st[idxAst]) : NaN;
          const stl = idxStl >= 0 ? Number(st[idxStl]) : 0;
          const blk = idxBlk >= 0 ? Number(st[idxBlk]) : 0;
          let tpm = NaN;
          if (idx3pt >= 0 && st[idx3pt] != null) {
            const raw3 = String(st[idx3pt]);
            tpm = Number(raw3.includes("-") ? raw3.split("-")[0] : raw3);
          }
          map[norm(nm)] = { name: nm, dnp: didNotPlay, pts, reb, ast, stl, blk, tpm };
        }
      }
    }
    return map;
  } catch {
    return null;
  }
}

function gradePlayerProp(p, boxMap) {
  const plKey = norm(p.player_name || "");
  if (!plKey || !boxMap) return null;
  let row = boxMap[plKey];
  if (!row) {
    for (const [k, v] of Object.entries(boxMap)) {
      if (playerMatch(k, plKey)) { row = v; break; }
    }
  }
  if (!row || row.dnp) return { result: "Void", score: "DNP (Void)" };

  const stat = String(p.stat_type || p.market_type || "").toUpperCase();
  const side = String(p.side || "over").toLowerCase();
  const line = Number(p.line_val);

  let actual = NaN;
  if (stat === "PTS") actual = row.pts;
  else if (stat === "REB") actual = row.reb;
  else if (stat === "AST") actual = row.ast;
  else if (stat === "3PM") actual = row.tpm;
  else if (stat === "PRA") actual = row.pts + row.reb + row.ast;
  else if (stat === "DD" || stat === "TD") {
    const tens = [row.pts, row.reb, row.ast, row.stl, row.blk].filter((v) => isFinite(v) && v >= 10).length;
    actual = (stat === "DD" ? tens >= 2 : tens >= 3) ? 1 : 0;
  }
  if (!isFinite(actual)) return null;
  if (Math.abs(actual - line) < 0.001) return { result: "Void", score: `${actual} ${stat} (Push)`, actualVal: actual };
  const win = side === "under" ? (actual < line) : (actual > line);
  const diff = r1(actual - line); return { result: win ? "Win" : "Loss", score: `${actual} ${stat} (${sgn(diff)} vs ${line})`, actualVal: actual };
}


async function fetchNhlBoxscorePlayers(espnId) {
  if (!espnId) return null;
  try {
    const r = await fetch(`${ESPN_NHL}/summary?event=${encodeURIComponent(espnId)}`, {
      headers: { "Accept": "application/json", "User-Agent": "MentalModels/3.7" }
    });
    if (!r.ok) return null;
    const j = await r.json();
    const state = String(j.header?.competitions?.[0]?.status?.type?.state || "").toLowerCase();
    if (state !== "post") return null;

    const map = {};
    for (const tm of (j.boxscore?.players || [])) {
      for (const grp of (tm.statistics || [])) {
        const gname = String(grp.name || grp.type || "").toLowerCase();
        const labels = (grp.labels || grp.names || []).map((x) => String(x).toUpperCase());
        const isGoalieGrp = gname.includes("goalie") || (labels.includes("SA") && labels.includes("SV"));

        if (isGoalieGrp) {
          const iSa = labels.indexOf("SA"), iGa = labels.indexOf("GA"), iSv = labels.indexOf("SV"), iToi = labels.indexOf("TOI");
          for (const row of (grp.athletes || [])) {
            const nm = row.athlete?.displayName || row.athlete?.shortName || "";
            if (!nm) continue;
            const st = row.stats || [];
            const toiStr = iToi >= 0 ? String(st[iToi] || "") : "";
            const dnp = row.didNotPlay === true || !st.length || !toiStr || toiStr === "0:00" || toiStr === "0" || toiStr === "--";
            const sa = iSa >= 0 ? Number(st[iSa]) : NaN;
            const ga = iGa >= 0 ? Number(st[iGa]) : NaN;
            const sv = iSv >= 0 ? Number(st[iSv]) : (isFinite(sa) && isFinite(ga) ? sa - ga : NaN);
            map[norm(nm)] = { name: nm, dnp, isGoalie: true, saves: sv };
          }
        } else {
          const iG = labels.indexOf("G"), iA = labels.indexOf("A"), iToi = labels.indexOf("TOI");
          const iSog = labels.findIndex((l) => l === "SOG" || l === "S" || l === "SHOTS");
          for (const row of (grp.athletes || [])) {
            const nm = row.athlete?.displayName || row.athlete?.shortName || "";
            if (!nm) continue;
            const st = row.stats || [];
            const toiStr = iToi >= 0 ? String(st[iToi] || "") : "";
            const dnp = row.didNotPlay === true || !st.length || (iToi >= 0 && (!toiStr || toiStr === "0:00" || toiStr === "0" || toiStr === "--"));
            const goals = iG >= 0 ? Number(st[iG]) : NaN;
            const assists = iA >= 0 ? Number(st[iA]) : NaN;
            const sog = iSog >= 0 ? Number(st[iSog]) : NaN;
            map[norm(nm)] = {
              name: nm, dnp, isGoalie: false,
              goals, assists, points: (isFinite(goals) && isFinite(assists)) ? (goals + assists) : NaN, sog
            };
          }
        }
      }
    }
    return map;
  } catch {
    return null;
  }
}

function gradeNhlPlayerProp(p, boxMap) {
  const plKey = norm(p.player_name || "");
  if (!plKey || !boxMap) return null;
  let row = boxMap[plKey];
  if (!row) {
    for (const [k, v] of Object.entries(boxMap)) {
      if (playerMatch(k, plKey)) { row = v; break; }
    }
  }
  if (!row || row.dnp) return { result: "Void", score: "DNP (Void)" };

  const stat = String(p.stat_type || p.market_type || "");
  const stLow = stat.toLowerCase();
  const side = String(p.side || "over").toLowerCase();
  const line = Number(p.line_val);

  let actual = NaN;
  if (stLow === "sog") actual = row.sog;
  else if (stLow === "goals") actual = row.goals;
  else if (stLow === "assists") actual = row.assists;
  else if (stLow === "points") actual = row.points;
  else if (stLow === "saves") actual = row.saves;

  if (!isFinite(actual)) return null;
  if (Math.abs(actual - line) < 0.001) return { result: "Void", score: `${actual} ${stat} (Push)`, actualVal: actual };
  const win = side === "under" ? (actual < line) : (actual > line);
  const diff = r1(actual - line); return { result: win ? "Win" : "Loss", score: `${actual} ${stat} (${sgn(diff)} vs ${line})`, actualVal: actual };
}


async function fetchNflBoxscorePlayers(espnId) {
  if (!espnId) return null;
  try {
    const r = await fetch(`${ESPN_NFL}/summary?event=${encodeURIComponent(espnId)}`, {
      headers: { "Accept": "application/json", "User-Agent": "MentalModels/4.0" }
    });
    if (!r.ok) return null;
    const j = await r.json();
    const state = String(j.header?.competitions?.[0]?.status?.type?.state || "").toLowerCase();
    if (state !== "post") return null;

    const map = {};
    for (const tm of (j.boxscore?.players || [])) {
      for (const grp of (tm.statistics || [])) {
        const gname = String(grp.name || "").toLowerCase();
        const labels = (grp.labels || grp.keys || []).map((x) => String(x).toUpperCase());
        const iYds = labels.indexOf("YDS"), iTd = labels.indexOf("TD"), iRec = labels.indexOf("REC");
        for (const row of (grp.athletes || [])) {
          const nm = row.athlete?.displayName || row.athlete?.shortName || "";
          const st = row.stats || [];
          if (!nm || !st.length) continue;
          const pk = norm(nm);
          // Index EVERY active player across ALL stat groups (fumbles, returns, defensive, etc.)
          // so active players with 0 offensive yards grade accurately instead of falsely Voiding as DNP!
          if (!map[pk]) map[pk] = { name: nm, dnp: false, passYds: 0, rushYds: 0, recYds: 0, receptions: 0, scrimTd: 0 };
          const num = (idx) => (idx >= 0 && idx < st.length && isFinite(Number(st[idx]))) ? Number(st[idx]) : 0;
          if (gname === "passing") map[pk].passYds += num(iYds);
          else if (gname === "rushing") { map[pk].rushYds += num(iYds); map[pk].scrimTd += num(iTd); }
          else if (gname === "receiving") { map[pk].recYds += num(iYds); map[pk].receptions += num(iRec); map[pk].scrimTd += num(iTd); }
        }
      }
    }
    return map;
  } catch {
    return null;
  }
}

function gradeNflPlayerProp(p, boxMap) {
  const plKey = norm(p.player_name || "");
  if (!plKey || !boxMap) return null;
  let row = boxMap[plKey];
  if (!row) {
    for (const [k, v] of Object.entries(boxMap)) {
      if (playerMatch(k, plKey)) { row = v; break; }
    }
  }
  if (!row || row.dnp) return { result: "Void", score: "DNP (Void)" };

  const stat = String(p.stat_type || p.market_type || "");
  const stLow = stat.toLowerCase();
  const side = String(p.side || "over").toLowerCase();
  const line = Number(p.line_val);

  let actual = NaN;
  if (stLow === "pass yds") actual = row.passYds;
  else if (stLow === "rush yds") actual = row.rushYds;
  else if (stLow === "rec yds") actual = row.recYds;
  else if (stLow === "receptions") actual = row.receptions;
  else if (stLow === "anytime td") actual = row.scrimTd;

  if (!isFinite(actual)) return null;
  if (Math.abs(actual - line) < 0.001) return { result: "Void", score: `${actual} ${stat} (Push)`, actualVal: actual };
  const win = side === "under" ? (actual < line) : (actual > line);
  const diff = r1(actual - line); return { result: win ? "Win" : "Loss", score: `${actual} ${stat} (${sgn(diff)} vs ${line})`, actualVal: actual };
}

async function fetchFinishedTennisMatches(ymds, budget) {
  const fin = {};
  const ymdList = Array.from(new Set([...ymds.slice(0, 2), nextYmd(ymds[0])])).slice(0, 3);
  const urls = [];
  for (const ymd of ymdList) {
    urls.push(`${ESPN_TENNIS}/atp/scoreboard?dates=${ymd}`);
    urls.push(`${ESPN_TENNIS}/wta/scoreboard?dates=${ymd}`);
  }
  const grant = budget ? budget.take(urls.length) : urls.length;
  if (grant <= 0) return fin;

  const resps = await Promise.allSettled(
    urls.slice(0, grant).map((u) => fetch(u, { headers: { "User-Agent": "MentalModels/4.0" } }))
  );
  for (const r of resps) {
    if (r.status !== "fulfilled" || !r.value.ok) continue;
    try {
      const j = await r.value.json();
      for (const ev of (j.events || [])) {
        const comps = [];
        if (Array.isArray(ev.groupings) && ev.groupings.length) {
          for (const grp of ev.groupings) {
            const gn = `${grp?.grouping?.displayName || ""} ${grp?.grouping?.slug || ""}`.toLowerCase();
            if (/double|mixed|boy|girl|junior|wheelchair|quad|legend|senior/.test(gn)) continue;
            for (const c of (grp.competitions || [])) comps.push(c);
          }
        } else {
          for (const c of (ev.competitions || [])) {
            const tp = `${c?.type?.text || ""} ${c?.type?.slug || ""}`.toLowerCase();
            if (/double|mixed|boy|girl|junior|wheelchair|quad|legend|senior/.test(tp)) continue;
            comps.push(c);
          }
        }
        for (const comp of comps) {
          const stType = comp.status?.type || {};
          if (String(stType.state || "").toLowerCase() !== "post") continue;
          const desc = String(stType.description || stType.shortDetail || "").toLowerCase();
          const isWalkover = desc.includes("walkover") || desc.includes("cancel") || desc.includes("abandon");
          const isRetired = desc.includes("retired") || desc.includes("default");

          const cs = comp.competitors || [];
          if (cs.length !== 2) continue;
          const awayTeam = cs[0]?.athlete?.displayName || "";
          const homeTeam = cs[1]?.athlete?.displayName || "";
          if (!awayTeam || !homeTeam) continue;

          const aSets = (cs[0]?.linescores || []).filter((l) => l.winner).length;
          const hSets = (cs[1]?.linescores || []).filter((l) => l.winner).length;
          const aWon = Boolean(cs[0]?.winner);
          const hWon = Boolean(cs[1]?.winner);

          const setParts = (cs[0]?.linescores || []).map((l, idx) => {
            const v0 = l.value ?? "";
            const v1 = cs[1]?.linescores?.[idx]?.value ?? "";
            return (v0 !== "" && v1 !== "") ? `${v0}-${v1}` : "";
          }).filter(Boolean).join(", ");

          const rec = {
            espnId: String(comp.id || ""),
            awayTeam, homeTeam,
            awayScore: aWon ? Math.max(1, aSets) : aSets,
            homeScore: hWon ? Math.max(1, hSets) : hSets,
            isWalkover, isRetired,
            scoreStr: isWalkover ? "Walkover (Void)" : `${setParts || `${aSets}-${hSets}`}${isRetired ? " (Ret.)" : ""}`
          };
          if (rec.espnId) fin[`id:${rec.espnId}`] = rec;
          fin[`m:${norm(`${awayTeam} vs ${homeTeam}`)}`] = rec;
          fin[`m:${norm(`${awayTeam} at ${homeTeam}`)}`] = rec;
        }
      }
    } catch {}
  }
  return fin;
}

async function fetchFinishedGamesForSport(sport, ymds, budget = null) {
  if (sport === "TENNIS") return fetchFinishedTennisMatches(ymds, budget);
  const urlFn = ESPN_ENDPOINTS[sport];
  if (!urlFn) return {};
  const list = ymds.slice(0, 3);
  const grant = budget ? budget.take(list.length) : list.length;
  if (grant <= 0) return {};
  const fin = {};
  const resps = await Promise.allSettled(
    list.slice(0, grant).map((ymd) => fetch(urlFn(ymd), { headers: { "User-Agent": "MentalModels/4.0" } }))
  );
  for (const r of resps) {
    if (r.status !== "fulfilled" || !r.value.ok) continue;
    try {
      const j = await r.value.json();
      for (const ev of (j.events || [])) {
        const comp = ev.competitions?.[0];
        if (!comp || String(comp.status?.type?.state || "").toLowerCase() !== "post") continue;
        const aC = comp.competitors?.find((c) => c.homeAway === "away");
        const hC = comp.competitors?.find((c) => c.homeAway === "home");
        if (!aC || !hC) continue;
        const aS = Number(aC.score), hS = Number(hC.score);
        if (!isFinite(aS) || !isFinite(hS)) continue;
        const awayTeam = aC.team?.displayName || "", homeTeam = hC.team?.displayName || "";
        const rec = {
          espnId: String(ev.id || ""), awayTeam, homeTeam, awayScore: aS, homeScore: hS,
          scoreStr: `${aC.team?.abbreviation || "AWY"} ${aS} - ${hC.team?.abbreviation || "HME"} ${hS}`
        };
        if (rec.espnId) fin[`id:${rec.espnId}`] = rec;
        fin[`m:${norm(`${awayTeam} at ${homeTeam}`)}`] = rec;
      }
    } catch {}
  }
  return fin;
}

/**
 * Unbiased Full-Slate Sport Weight Retraining (independent per sport: NBA every 15g, MCBB every 25g).
 */
async function maybeAdvanceGenerationForSport(db, sport) {
  const sp = String(sport).toUpperCase();
  const minBatch = sp === "MCBB" ? 25 : (sp === "TENNIS" ? 20 : ((sp === "CFB" || sp === "NFL") ? 12 : 15));
  const cur = await getActiveGeneration(db, sp);
  const [cntRow, rowsRes, clvRow] = await Promise.all([
    db.prepare(
      `SELECT COUNT(*) AS total_n FROM training_games
       WHERE sport = ? AND graded_at IS NOT NULL AND home_won IS NOT NULL`
    ).bind(sp).first(),
    db.prepare(
      `SELECT * FROM training_games
       WHERE sport = ? AND graded_at IS NOT NULL AND home_won IS NOT NULL
       ORDER BY graded_at DESC LIMIT 350`
    ).bind(sp).all(),
    db.prepare(
      `SELECT AVG(close_ask - entry_ask) AS avg_clv FROM public_record
       WHERE sport = ? AND result IN ('Win', 'Loss') AND close_ask IS NOT NULL`
    ).bind(sp).first()
  ]);

  const totalSettled = Number(cntRow?.total_n || 0);
  const rows = rowsRes.results || [];
  const n = rows.length;
  const sportAvgClv = (clvRow && clvRow.avg_clv != null && isFinite(Number(clvRow.avg_clv))) ? r4(Number(clvRow.avg_clv)) : null;
  if (totalSettled < minBatch || (totalSettled - cur.settledN) < minBatch || n < 1) {
    return { advanced: false, sport: sp, genNum: cur.genNum, settledN: totalSettled };
  }

  let mBrierSum = 0, pBrierSum = 0, pBrierCnt = 0;
  const grads = { w_net_rating: 0, w_home_court: 0, w_recent_form: 0, w_rest_fatigue: 0, w_injury_shock: 0 };
  const clip = (x, lim = 2.5) => Math.max(-lim, Math.min(lim, x));

  for (const r of rows) {
    const y = Number(r.home_won);
    const pRaw = Number(r.raw_home_prob || 0.5);
    const pCal = Number(r.cal_home_prob || 0.5);
    mBrierSum += Math.pow(pCal - y, 2);
    if (r.pm_home_close != null && isFinite(Number(r.pm_home_close))) {
      pBrierSum += Math.pow(Number(r.pm_home_close) - y, 2);
      pBrierCnt++;
    }
    let fv = {};
    try { fv = JSON.parse(r.features_json || "{}"); } catch {}
    const err = y - pRaw;
    // Sport-native feature scaling so NHL (goals) and Tennis (Elo/40) learn at full fidelity!
    const netDiv = sp === "NHL" ? 0.65 : (sp === "TENNIS" ? 1.5 : 6.0);
    const injDiv = sp === "NHL" ? 0.25 : 2.5;
    if (isFinite(Number(fv.netDiff)))  grads.w_net_rating   += err * clip(Number(fv.netDiff) / netDiv);
    if (isFinite(Number(fv.hca)))      grads.w_home_court   += err * clip(Number(fv.hca));
    if (isFinite(Number(fv.formDiff))) grads.w_recent_form  += err * clip(Number(fv.formDiff) / 3.0);
    if (isFinite(Number(fv.restDiff))) grads.w_rest_fatigue += err * clip(Number(fv.restDiff));
    if (isFinite(Number(fv.injDiff)))  grads.w_injury_shock += err * clip(Number(fv.injDiff) / injDiv);
  }

  const defaults = getDefaultWeights(sp);
  const lrs = sp === "NHL"
    ? { w_net_rating: 0.040, w_home_court: 0.020, w_recent_form: 0.025, w_rest_fatigue: 0.020, w_injury_shock: 0.040 }
    : (sp === "TENNIS"
      ? { w_net_rating: 0.035, w_home_court: 0.025, w_recent_form: 1.500 }
      : { w_net_rating: 0.045, w_home_court: 0.120, w_recent_form: 0.030, w_rest_fatigue: 0.080, w_injury_shock: 0.055 });
  const l2 = 0.08;
  const bounds = sp === "MCBB"
    ? { w_net_rating: [0.65, 1.15], w_home_court: [2.00, 4.80], w_recent_form: [0.05, 0.55], w_rest_fatigue: [0.50, 2.20] }
    : (sp === "NHL"
      ? { w_net_rating: [0.65, 1.15], w_home_court: [0.08, 0.42], w_recent_form: [0.05, 0.55], w_rest_fatigue: [0.04, 0.30], w_injury_shock: [0.65, 1.40] }
      : (sp === "CFB"
        ? { w_net_rating: [0.70, 1.20], w_home_court: [1.20, 3.80], w_recent_form: [0.05, 0.55] }
        : (sp === "NFL"
          ? { w_net_rating: [0.70, 1.20], w_home_court: [0.80, 3.20], w_recent_form: [0.05, 0.55], w_rest_fatigue: [0.30, 1.80], w_injury_shock: [0.65, 1.40] }
          : (sp === "TENNIS"
            ? { w_net_rating: [0.75, 1.25], w_home_court: [0.15, 0.65], w_recent_form: [5.0, 50.0] }
            : { w_net_rating: [0.50, 1.00], w_home_court: [1.20, 3.20], w_recent_form: [0.10, 0.65], w_rest_fatigue: [0.80, 2.40], w_injury_shock: [0.65, 1.40] }))));
  const labels = {
    w_net_rating: "SOS Net Rating", w_home_court: "Home Court Advantage",
    w_recent_form: "Recent 10-Game Form", w_rest_fatigue: "Rest / Fatigue Edge", w_injury_shock: "Injury Shock Weight"
  };

  const nextWeights = { ...cur.weights };
  const deltas = [];
  for (const [k, [lo, hi]] of Object.entries(bounds)) {
    const oldV = Number(cur.weights[k] ?? defaults[k]);
    const priorV = Number(defaults[k]);
    const step = ((lrs[k] || 0.045) * (grads[k] / n)) - (l2 * (oldV - priorV));
    const newV = r3(Math.max(lo, Math.min(hi, oldV + step)));
    nextWeights[k] = newV;
    const diff = r3(newV - oldV);
    if (Math.abs(diff) >= 0.005) {
      deltas.push({ key: k, label: labels[k], from: oldV, to: newV, delta: diff, direction: diff > 0 ? "TRUSTED MORE" : "TRUSTED LESS" });
    }
  }

  const nextGen = cur.genNum + 1;
  const mBrier = r4(mBrierSum / n);
  const pBrier = pBrierCnt ? r4(pBrierSum / pBrierCnt) : null;
  const summary = `Unbiased retrain on ${totalSettled} full-slate ${sp} games (rolling ${n}g window) · Model Brier ${mBrier}${pBrier != null ? ` vs PM-US Close ${pBrier}` : ""}`;

  await db.prepare(
    `INSERT INTO model_generations
     (sport, gen_num, created_at, settled_n, model_brier, poly_brier, avg_clv, weights_json, deltas_json, summary)
     VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`
  ).bind(sp, nextGen, Date.now(), totalSettled, mBrier, pBrier, sportAvgClv, JSON.stringify(nextWeights), JSON.stringify(deltas), summary).run();

  return { advanced: true, sport: sp, genNum: nextGen, settledN: totalSettled, mBrier, pBrier, avgClv: sportAvgClv };
}

/**
 * Category-Level Self-Learning Engine (Empirical Bayes Shrinkage):
 * Evaluates EVERY `(sport, market_cat, sub_type)` subcategory (e.g. `NBA|PROP|3PM`, `MCBB|GAME_LINE|Spread`).
 * - Below N=15 settled picks: `LEARNING` (0 adjustment, prevents small-sample overfitting).
 * - At N>=15 settled picks: smoothly tunes `mkt_anchor_delta` [-0.14, +0.22] and `prob_bias` [-0.04, +0.04]
 *   based on Model Brier vs Polymarket Brier and empirical calibration residual.
 */
export async function updateCategoryCalibrations(db) {
  // Aggregate strictly inside D1 SQL (~25 rows returned instead of pulling entire ledger into JS RAM!)
  const aggRows = (await db.prepare(
    `SELECT
       UPPER(COALESCE(sport, 'NBA')) AS sport,
       COALESCE(market_cat, 'GAME_LINE') AS market_cat,
       CASE WHEN COALESCE(market_cat, 'GAME_LINE') = 'PROP'
            THEN COALESCE(NULLIF(stat_type, ''), NULLIF(market_type, ''), 'Other')
            ELSE COALESCE(NULLIF(market_type, ''), 'ML') END AS sub_type,
       COUNT(*) AS n,
       SUM(CASE WHEN result = 'Win' THEN 1 ELSE 0 END) AS wins,
       SUM(CASE WHEN result = 'Loss' THEN 1 ELSE 0 END) AS losses,
       AVG((model_prob - CASE WHEN result = 'Win' THEN 1.0 ELSE 0.0 END) * (model_prob - CASE WHEN result = 'Win' THEN 1.0 ELSE 0.0 END)) AS m_brier,
       AVG((entry_ask - CASE WHEN result = 'Win' THEN 1.0 ELSE 0.0 END) * (entry_ask - CASE WHEN result = 'Win' THEN 1.0 ELSE 0.0 END)) AS p_brier,
       AVG(model_prob) AS avg_prob,
       AVG(CASE WHEN close_ask IS NOT NULL THEN (close_ask - entry_ask) END) AS avg_clv
     FROM public_record
     WHERE result IN ('Win', 'Loss')
     GROUP BY sport, market_cat, sub_type`
  ).all()).results || [];

  const now = Date.now();
  const stmts = [];
  for (const row of aggRows) {
    const sp = String(row.sport || "NBA").toUpperCase();
    const cat = String(row.market_cat || "GAME_LINE");
    const sub = String(row.sub_type || "Other");
    const g = { key: `${sp}|${cat}|${sub}`, sport: sp, marketCat: cat, subType: sub, wins: Number(row.wins || 0), losses: Number(row.losses || 0) };
    const n = Number(row.n || (g.wins + g.losses));
    if (n <= 0) continue;
    const mBrier = r4(Number(row.m_brier || 0.25));
    const pBrier = r4(Number(row.p_brier || 0.25));
    const avgClv = row.avg_clv != null && isFinite(Number(row.avg_clv)) ? r4(Number(row.avg_clv)) : null;
    const winRate = g.wins / n;
    const avgProb = Number(row.avg_prob || 0.5);

    let mktAnchorDelta = 0;
    let probBias = 0;
    let status = "LEARNING";

    if (n >= 15) {
      // Empirical Bayes credibility ramps smoothly: 0.375 at N=15 -> 0.67 at N=50 -> 0.80 at N=100
      const cred = n / (n + 25);
      const brierEdge = pBrier - mBrier; // >0 means Model beat Polymarket!
      const calResidual = winRate - avgProb; // >0 underconfident, <0 overconfident

      mktAnchorDelta = r3(Math.max(-0.14, Math.min(0.22, -brierEdge * 2.5 * cred)));
      probBias = r3(Math.max(-0.04, Math.min(0.04, calResidual * 0.55 * cred)));

      if (brierEdge >= 0.008) status = "TRUSTED";
      else if (brierEdge <= -0.010) status = "DAMPENED";
      else status = "NEUTRAL";
    }

    stmts.push(db.prepare(
      `INSERT INTO category_calibration (
        cal_key, sport, market_cat, sub_type, settled_n, wins, losses,
        model_brier, poly_brier, avg_clv, mkt_anchor_delta, prob_bias, status, updated_at
      ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
      ON CONFLICT(cal_key) DO UPDATE SET
        settled_n = excluded.settled_n, wins = excluded.wins, losses = excluded.losses,
        model_brier = excluded.model_brier, poly_brier = excluded.poly_brier, avg_clv = excluded.avg_clv,
        mkt_anchor_delta = excluded.mkt_anchor_delta, prob_bias = excluded.prob_bias,
        status = excluded.status, updated_at = excluded.updated_at`
    ).bind(
      g.key, g.sport, g.marketCat, g.subType, n, g.wins, g.losses,
      mBrier, pBrier, avgClv, mktAnchorDelta, probBias, status, now
    ));
  }

  for (let i = 0; i < stmts.length; i += 40) {
    await db.batch(stmts.slice(i, i + 40));
  }
  return { updatedCategories: aggRows.length };
}

async function gradeSport(db, sport, todayYmd, budget = null) {
  // Query newest-first so old postponed games can NEVER starve today's & yesterday's grading!
  const [pendingRes, ungradedTrainRes] = await Promise.all([
    db.prepare("SELECT * FROM public_record WHERE result = 'Pending' AND sport = ? ORDER BY start_ms DESC LIMIT 80").bind(sport).all(),
    db.prepare("SELECT * FROM training_games WHERE graded_at IS NULL AND sport = ? ORDER BY start_ms DESC LIMIT 120").bind(sport).all()
  ]);

  const pending = pendingRes.results || [];
  const ungradedTrain = ungradedTrainRes.results || [];
  let gradedPicks = 0, gradedTrain = 0;

  if (pending.length || ungradedTrain.length) {
    const now = Date.now();
    const STALE_VOID_MS = 7 * 86400000;
    const prevD = prevYmd(todayYmd);
    const recentDates = new Set();
    for (const r of [...pending, ...ungradedTrain]) {
      const y = String(r.date_iso || "").replace(/-/g, "");
      if (/^\d{8}$/.test(y)) recentDates.add(y);
    }
    // Always prioritize today + yesterday first (if present or needed), plus 1 additional recent date
    const ymdPriority = [];
    if (recentDates.has(todayYmd)) ymdPriority.push(todayYmd);
    if (recentDates.has(prevD)) ymdPriority.push(prevD);
    for (const d of Array.from(recentDates).sort((a, b) => b.localeCompare(a))) {
      if (!ymdPriority.includes(d) && ymdPriority.length < 3) ymdPriority.push(d);
    }
    if (!ymdPriority.length) ymdPriority.push(todayYmd);
    if (ymdPriority.length < 3 && !ymdPriority.includes(prevD)) ymdPriority.push(prevD);

    const fin = await fetchFinishedGamesForSport(sport, ymdPriority.slice(0, 3), budget);
    const stmts = [];
    const boxCache = new Map();

    for (const p of pending) {
      const fg = (p.espn_id && fin[`id:${p.espn_id}`]) || fin[`m:${norm(p.matchup)}`];
      if (!fg) {
        const sm = Number(p.start_ms || 0);
        if (sm > 0 && (now - sm) > STALE_VOID_MS) {
          stmts.push(db.prepare(
            "UPDATE public_record SET result = 'Void', final_score = 'Postponed / Unplayed (Void)', graded_at = ? WHERE rec_key = ?"
          ).bind(now, p.rec_key));
          gradedPicks++;
        }
        continue;
      }
      let g = null;
      if (p.market_cat === "GAME_LINE") {
        if (sport === "TENNIS" && fg.isWalkover) {
          g = { result: "Void", score: fg.scoreStr };
        } else {
          g = gradeGameLine(p, fg);
        }
      } else if (p.market_cat === "PROP" && sport === "NBA" && fg.espnId) {
        if (!boxCache.has(fg.espnId) && boxCache.size < 12 && (!budget || budget.take(1, 4) >= 1)) {
          boxCache.set(fg.espnId, await fetchEventBoxscorePlayers(fg.espnId));
        }
        g = gradePlayerProp(p, boxCache.get(fg.espnId));
      } else if (p.market_cat === "PROP" && sport === "NHL" && fg.espnId) {
        if (!boxCache.has(fg.espnId) && boxCache.size < 12 && (!budget || budget.take(1, 4) >= 1)) {
          boxCache.set(fg.espnId, await fetchNhlBoxscorePlayers(fg.espnId));
        }
        g = gradeNhlPlayerProp(p, boxCache.get(fg.espnId));
      } else if (p.market_cat === "PROP" && sport === "NFL" && fg.espnId) {
        if (!boxCache.has(fg.espnId) && boxCache.size < 12 && (!budget || budget.take(1, 4) >= 1)) {
          boxCache.set(fg.espnId, await fetchNflBoxscorePlayers(fg.espnId));
        }
        g = gradeNflPlayerProp(p, boxCache.get(fg.espnId));
      }
      if (!g) continue;
      const actV = g.actualVal != null && isFinite(Number(g.actualVal)) ? Number(g.actualVal) : null;
      stmts.push(db.prepare(
        "UPDATE public_record SET result = ?, final_score = ?, actual_val = ?, graded_at = ? WHERE rec_key = ?"
      ).bind(g.result, g.score, actV, now, p.rec_key));
      gradedPicks++;
    }

    for (const tg of ungradedTrain) {
      const fg = (tg.espn_id && fin[`id:${tg.espn_id}`]) || fin[`m:${norm(tg.matchup)}`];
      if (!fg) {
        const sm = Number(tg.start_ms || 0);
        if (sm > 0 && (now - sm) > STALE_VOID_MS) {
          stmts.push(db.prepare("UPDATE training_games SET home_won = NULL, actual_home_margin = NULL, graded_at = ? WHERE train_key = ?").bind(now, tg.train_key));
        }
        continue;
      }
      if ((sport === "TENNIS" && (fg.isWalkover || fg.isRetired)) || fg.homeScore === fg.awayScore) {
        stmts.push(db.prepare("UPDATE training_games SET home_won = NULL, actual_home_margin = 0, graded_at = ? WHERE train_key = ?").bind(now, tg.train_key));
        continue;
      }
      const homeWon = fg.homeScore > fg.awayScore ? 1 : 0;
      const margin = fg.homeScore - fg.awayScore;
      const aSc = isFinite(Number(fg.awayScore)) ? Number(fg.awayScore) : null;
      const hSc = isFinite(Number(fg.homeScore)) ? Number(fg.homeScore) : null;
      const totSc = (aSc != null && hSc != null) ? (aSc + hSc) : null;
      stmts.push(db.prepare(
        "UPDATE training_games SET home_won = ?, actual_home_margin = ?, actual_away_score = ?, actual_home_score = ?, actual_total = ?, graded_at = ? WHERE train_key = ?"
      ).bind(homeWon, margin, aSc, hSc, totSc, now, tg.train_key));
      gradedTrain++;
    }

    for (let i = 0; i < stmts.length; i += 50) {
      await db.batch(stmts.slice(i, i + 50));
    }
  }

  const learning = await maybeAdvanceGenerationForSport(db, sport);
  return { sport, gradedPicks, gradedTrain, learning };
}

export async function runGradingAndLearning(db, todayYmd) {
  const gradeBudget = new SubrequestBudget(42);
  const nba = await gradeSport(db, "NBA", todayYmd, gradeBudget);
  const mcbb = await gradeSport(db, "MCBB", todayYmd, gradeBudget);
  const nhl = await gradeSport(db, "NHL", todayYmd, gradeBudget);
  const cfb = await gradeSport(db, "CFB", todayYmd, gradeBudget);
  const nfl = await gradeSport(db, "NFL", todayYmd, gradeBudget);
  const tennis = await gradeSport(db, "TENNIS", todayYmd, gradeBudget);
  const catCal = await updateCategoryCalibrations(db);
  return { nba, mcbb, nhl, cfb, nfl, tennis, catCal, subreqsUsed: gradeBudget.used };
}
