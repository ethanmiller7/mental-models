/**
 * src/grading.js - Audited ESPN Game-Line & Player-Prop Boxscore Grading + Sign-Correct Self-Learning (v3.2)
 */

import { DEFAULT_NBA_WEIGHTS, getActiveGeneration } from "./db.js";
import { norm, prevYmd, r3, r4, tokMatch } from "./math.js";

const ESPN_NBA = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba";

function gradeGameLine(pickLabel, fg) {
  const s = String(pickLabel || "").trim();
  const tm = s.match(/^(Over|Under)\s+(\d+(?:\.\d+)?)$/i);
  if (tm) {
    const tot = fg.awayScore + fg.homeScore;
    const ln = Number(tm[2]);
    if (Math.abs(tot - ln) < 0.001) return { result: "Void", score: `Total ${tot} (${fg.scoreStr})` };
    const win = tm[1].toLowerCase() === "over" ? (tot > ln) : (tot < ln);
    return { result: win ? "Win" : "Loss", score: `Total ${tot} (${fg.scoreStr})` };
  }
  const sm = s.match(/^(.+?)\s+([+-]\d+(?:\.\d+)?)$/);
  if (sm) {
    const teamN = norm(sm[1]), ln = Number(sm[2]);
    const isHome = tokMatch(teamN, norm(fg.homeTeam));
    const margin = (isHome ? (fg.homeScore - fg.awayScore) : (fg.awayScore - fg.homeScore)) + ln;
    if (Math.abs(margin) < 0.001) return { result: "Void", score: `Push (${fg.scoreStr})` };
    return { result: margin > 0 ? "Win" : "Loss", score: fg.scoreStr };
  }
  const mlTeam = norm(s.replace(/\s+ML$/i, ""));
  const isHome = tokMatch(mlTeam, norm(fg.homeTeam));
  const homeWon = fg.homeScore > fg.awayScore;
  const win = isHome ? homeWon : !homeWon;
  return { result: win ? "Win" : "Loss", score: fg.scoreStr };
}

/**
 * Parses every player's final NBA boxscore line from ESPN /summary?event={espnId}
 */
async function fetchEventBoxscorePlayers(espnId) {
  if (!espnId) return null;
  try {
    const r = await fetch(`${ESPN_NBA}/summary?event=${encodeURIComponent(espnId)}`, {
      headers: { "Accept": "application/json", "User-Agent": "MentalModels/3.2" }
    });
    if (!r.ok) return null;
    const j = await r.json();
    const state = String(j.header?.competitions?.[0]?.status?.type?.state || "").toLowerCase();
    if (state !== "post") return null;

    const map = {};
    for (const tm of (j.boxscore?.players || [])) {
      for (const grp of (tm.statistics || [])) {
        const labels = (grp.labels || grp.names || []).map((x) => String(x).toUpperCase());
        const idxMin = labels.indexOf("MIN");
        const idxPts = labels.indexOf("PTS");
        const idxReb = labels.indexOf("REB");
        const idxAst = labels.indexOf("AST");
        const idx3pt = labels.findIndex((l) => l === "3PT" || l === "3PM");

        for (const row of (grp.athletes || [])) {
          const nm = row.athlete?.displayName || row.athlete?.shortName || "";
          if (!nm) continue;
          const st = row.stats || [];
          const didNotPlay = row.didNotPlay === true || !st.length || (idxMin >= 0 && (!st[idxMin] || st[idxMin] === "0" || st[idxMin] === "--"));
          const pts = idxPts >= 0 ? Number(st[idxPts]) : NaN;
          const reb = idxReb >= 0 ? Number(st[idxReb]) : NaN;
          const ast = idxAst >= 0 ? Number(st[idxAst]) : NaN;
          let tpm = NaN;
          if (idx3pt >= 0 && st[idx3pt] != null) {
            const raw3 = String(st[idx3pt]);
            tpm = Number(raw3.includes("-") ? raw3.split("-")[0] : raw3);
          }
          map[norm(nm)] = { name: nm, dnp: didNotPlay, pts, reb, ast, tpm };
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
      if (tokMatch(k, plKey)) { row = v; break; }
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
    const tens = [row.pts, row.reb, row.ast].filter((v) => isFinite(v) && v >= 10).length;
    actual = (stat === "DD" ? tens >= 2 : tens >= 3) ? 1 : 0;
  }

  if (!isFinite(actual)) return null;
  if (Math.abs(actual - line) < 0.001) return { result: "Void", score: `${actual} ${stat} (Push)` };
  const win = side === "under" ? (actual < line) : (actual > line);
  return { result: win ? "Win" : "Loss", score: `${actual} ${stat}` };
}

async function fetchFinishedNba(ymds) {
  const fin = {};
  const resps = await Promise.allSettled(
    ymds.map((ymd) => fetch(`${ESPN_NBA}/scoreboard?dates=${ymd}`, { headers: { "User-Agent": "MentalModels/3.2" } }))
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
          espnId: String(ev.id || ""),
          awayTeam, homeTeam, awayScore: aS, homeScore: hS,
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
 * Audited Self-Learning Regularized Weight Updater:
 * - Trains strictly on ML & Spread rows (never Totals or Props).
 * - Flips feature signs when side === 'away' so Away wins train in the exact right direction.
 * - Uses normalized continuous feature magnitudes (clipped to [-2.5, +2.5]) instead of Math.sign().
 */
async function maybeAdvanceGeneration(db) {
  const cur = await getActiveGeneration(db, "NBA");
  const settledRows = (await db.prepare(
    `SELECT * FROM public_record
     WHERE sport = 'NBA' AND market_cat = 'GAME_LINE' AND market_type IN ('ML', 'Spread')
       AND result IN ('Win', 'Loss')
     ORDER BY graded_at ASC LIMIT 250`
  ).all()).results || [];

  const n = settledRows.length;
  if (n < 10 || (n - cur.settledN) < 10) return { advanced: false, genNum: cur.genNum, settledN: n };

  let mBrierSum = 0, pBrierSum = 0, clvSum = 0, clvCnt = 0;
  const grads = { w_net_rating: 0, w_home_court: 0, w_recent_form: 0, w_rest_fatigue: 0, w_injury_shock: 0 };
  const clip = (x, lim = 2.5) => Math.max(-lim, Math.min(lim, x));

  for (const r of settledRows) {
    const y = r.result === "Win" ? 1 : 0;
    const p = Number(r.model_prob || 0.5);
    const ask = Number(r.entry_ask || 0.5);
    mBrierSum += Math.pow(p - y, 2);
    pBrierSum += Math.pow(ask - y, 2);
    if (r.close_ask != null && isFinite(Number(r.close_ask))) {
      clvSum += (Number(r.close_ask) - ask);
      clvCnt++;
    }

    let fv = {};
    try { fv = JSON.parse(r.features_json || "{}"); } catch {}

    // Determine pick perspective: +1 if Home pick, -1 if Away pick
    const sideStr = String(r.side || "").toLowerCase();
    const dir = sideStr === "away" ? -1 : 1;
    const err = (y - p) * dir; // Positive means Home outperformed model expectation

    if (isFinite(Number(fv.netDiff)))  grads.w_net_rating   += err * clip(Number(fv.netDiff) / 6.0);
    if (isFinite(Number(fv.hca)))      grads.w_home_court   += err * Number(fv.hca);
    if (isFinite(Number(fv.formDiff))) grads.w_recent_form  += err * clip(Number(fv.formDiff) / 3.0);
    if (isFinite(Number(fv.restDiff))) grads.w_rest_fatigue += err * clip(Number(fv.restDiff));
    if (isFinite(Number(fv.injDiff)))  grads.w_injury_shock += err * clip(Number(fv.injDiff) / 2.5);
  }

  const lr = 0.04;
  const l2 = 0.08;
  const bounds = {
    w_net_rating:   [0.50, 1.00],
    w_home_court:   [1.40, 3.20],
    w_recent_form:  [0.10, 0.65],
    w_rest_fatigue: [0.80, 2.40],
    w_injury_shock: [0.65, 1.40]
  };
  const labels = {
    w_net_rating:   "Season Net Rating",
    w_home_court:   "Home Court Advantage",
    w_recent_form:  "Recent 10-Game Form",
    w_rest_fatigue: "Rest / Back-to-Back Edge",
    w_injury_shock: "Injury Shock Weight"
  };

  const nextWeights = { ...cur.weights };
  const deltas = [];

  for (const [k, [lo, hi]] of Object.entries(bounds)) {
    const oldV = Number(cur.weights[k] ?? DEFAULT_NBA_WEIGHTS[k]);
    const priorV = Number(DEFAULT_NBA_WEIGHTS[k]);
    const step = (lr * (grads[k] / n)) - (l2 * (oldV - priorV));
    const newV = r3(Math.max(lo, Math.min(hi, oldV + step)));
    nextWeights[k] = newV;
    const diff = r3(newV - oldV);
    if (Math.abs(diff) >= 0.005) {
      deltas.push({
        key: k,
        label: labels[k],
        from: oldV,
        to: newV,
        delta: diff,
        direction: diff > 0 ? "TRUSTED MORE" : "TRUSTED LESS"
      });
    }
  }

  const nextGen = cur.genNum + 1;
  const mBrier = r4(mBrierSum / n);
  const pBrier = r4(pBrierSum / n);
  const avgClv = clvCnt ? r4(clvSum / clvCnt) : null;
  const summary = `Auto-retrained on ${n} settled NBA margin picks · Model Brier ${mBrier} vs Polymarket ${pBrier}`;

  await db.prepare(
    `INSERT INTO model_generations
     (sport, gen_num, created_at, settled_n, model_brier, poly_brier, avg_clv, weights_json, deltas_json, summary)
     VALUES ('NBA', ?, ?, ?, ?, ?, ?, ?, ?, ?)`
  ).bind(nextGen, Date.now(), n, mBrier, pBrier, avgClv, JSON.stringify(nextWeights), JSON.stringify(deltas), summary).run();

  return { advanced: true, genNum: nextGen, settledN: n, mBrier, pBrier };
}

export async function runGradingAndLearning(db, todayYmd) {
  const pending = (await db.prepare(
    "SELECT * FROM public_record WHERE result = 'Pending' AND sport = 'NBA' ORDER BY start_ms ASC LIMIT 80"
  ).all()).results || [];

  let graded = 0;
  if (pending.length) {
    const ymdSet = new Set([todayYmd, prevYmd(todayYmd), prevYmd(prevYmd(todayYmd))]);
    for (const p of pending) {
      const y = String(p.date_iso || "").replace(/-/g, "");
      if (/^\d{8}$/.test(y)) ymdSet.add(y);
    }
    const fin = await fetchFinishedNba(Array.from(ymdSet).slice(0, 5));
    const now = Date.now();
    const stmts = [];
    const boxCache = new Map();

    for (const p of pending) {
      const fg = (p.espn_id && fin[`id:${p.espn_id}`]) || fin[`m:${norm(p.matchup)}`];
      if (!fg) continue;

      let g = null;
      if (p.market_cat === "GAME_LINE") {
        g = gradeGameLine(p.pick_label, fg);
      } else if (p.market_cat === "PROP" && fg.espnId) {
        if (!boxCache.has(fg.espnId) && boxCache.size < 10) {
          boxCache.set(fg.espnId, await fetchEventBoxscorePlayers(fg.espnId));
        }
        g = gradePlayerProp(p, boxCache.get(fg.espnId));
      }

      if (!g) continue;
      stmts.push(db.prepare(
        "UPDATE public_record SET result = ?, final_score = ?, graded_at = ? WHERE rec_key = ?"
      ).bind(g.result, g.score, now, p.rec_key));
      graded++;
    }
    if (stmts.length) await db.batch(stmts);
  }

  const learning = await maybeAdvanceGeneration(db);
  return { graded, learning };
}
