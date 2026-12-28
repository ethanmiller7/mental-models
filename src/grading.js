/**
 * src/grading.js - Automated ESPN Grading & Nightly Regularized Self-Learning Loop (v3.0)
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

async function fetchFinishedNba(ymds) {
  const fin = {};
  const resps = await Promise.allSettled(
    ymds.map((ymd) => fetch(`${ESPN_NBA}/scoreboard?dates=${ymd}`, { headers: { "User-Agent": "MentalModels/3.0" } }))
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

async function maybeAdvanceGeneration(db) {
  const cur = await getActiveGeneration(db, "NBA");
  const settledRows = (await db.prepare(
    `SELECT * FROM public_record
     WHERE sport = 'NBA' AND market_cat = 'GAME_LINE' AND result IN ('Win', 'Loss')
     ORDER BY graded_at ASC LIMIT 250`
  ).all()).results || [];

  const n = settledRows.length;
  if (n < 10 || (n - cur.settledN) < 10) return { advanced: false, genNum: cur.genNum, settledN: n };

  let mBrierSum = 0, pBrierSum = 0, clvSum = 0, clvCnt = 0;
  const grads = { w_net_rating: 0, w_home_court: 0, w_recent_form: 0, w_rest_fatigue: 0, w_injury_shock: 0 };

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
    const err = y - p;
    if (isFinite(Number(fv.netDiff))) grads.w_net_rating += err * Math.sign(Number(fv.netDiff));
    if (isFinite(Number(fv.hca))) grads.w_home_court += err * Number(fv.hca);
    if (isFinite(Number(fv.formDiff))) grads.w_recent_form += err * Math.sign(Number(fv.formDiff));
    if (isFinite(Number(fv.restDiff))) grads.w_rest_fatigue += err * Math.sign(Number(fv.restDiff));
    if (isFinite(Number(fv.injDiff))) grads.w_injury_shock += err * Math.sign(Number(fv.injDiff));
  }

  const lr = 0.04;
  const l2 = 0.08;
  const bounds = {
    w_net_rating: [0.75, 1.30],
    w_home_court: [1.50, 3.40],
    w_recent_form: [0.15, 0.70],
    w_rest_fatigue: [0.80, 2.60],
    w_injury_shock: [0.70, 1.45]
  };
  const labels = {
    w_net_rating: "Season Net Rating",
    w_home_court: "Home Court Advantage",
    w_recent_form: "Recent 10-Game Form",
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
  const summary = `Auto-retrained on ${n} settled NBA picks · Model Brier ${mBrier} vs Polymarket ${pBrier}`;

  await db.prepare(
    `INSERT INTO model_generations
     (gen_num, sport, created_at, settled_n, model_brier, poly_brier, avg_clv, weights_json, deltas_json, summary)
     VALUES (?, 'NBA', ?, ?, ?, ?, ?, ?, ?, ?)`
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

    for (const p of pending) {
      if (p.market_cat !== "GAME_LINE") continue;
      const fg = (p.espn_id && fin[`id:${p.espn_id}`]) || fin[`m:${norm(p.matchup)}`];
      if (!fg) continue;
      const g = gradeGameLine(p.pick_label, fg);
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
