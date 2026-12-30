/**
 * src/math.js - Mental Models V3.5 Core Math, Universal Projected Scores,
 * Calibrated Market Anchor & Collision-Free Name Matching
 */

export const FEE_TIERS = {
  APP_11:   { id: "APP_11",   label: "App / Web Tier 1 (0.11)", theta: 0.11 },
  APP_10:   { id: "APP_10",   label: "App / Web Tier 2 (0.10)", theta: 0.10 },
  APP_09:   { id: "APP_09",   label: "App / Web Tier 3 (0.09)", theta: 0.09 },
  API_0695: { id: "API_0695", label: "API Taker (0.0695)",      theta: 0.0695 }
};

export const DEFAULT_THETA = 0.11;
export const UNDERDOG_MIN_PROB = 0.22;
export const UNDERDOG_MIN_EDGE = 0.025;
export const FAVORITE_MIN_EDGE = 0.015;

export const r1 = (n) => Math.round(Number(n) * 10) / 10;
export const r2 = (n) => Math.round(Number(n) * 100) / 100;
export const r3 = (n) => Math.round(Number(n) * 1000) / 1000;
export const r4 = (n) => Math.round(Number(n) * 10000) / 10000;

export function clampP(p, lo = 0.02, hi = 0.98) {
  const x = Number(p);
  if (!isFinite(x)) return 0.5;
  return Math.max(lo, Math.min(hi, x));
}

export function effectiveCost(askPrice, theta = DEFAULT_THETA) {
  const p = Number(askPrice);
  if (!isFinite(p) || p <= 0 || p >= 1) return NaN;
  return p + (Number(theta) * p * (1 - p));
}

export function calcNetEdge(modelProb, askPrice, theta = DEFAULT_THETA) {
  const p = Number(modelProb);
  const c = effectiveCost(askPrice, theta);
  if (!isFinite(p) || !isFinite(c)) return -9;
  return r4(p - c);
}

export function calcExpectedRoi(modelProb, askPrice, theta = DEFAULT_THETA) {
  const p = Number(modelProb);
  const c = effectiveCost(askPrice, theta);
  if (!isFinite(p) || !isFinite(c) || c <= 0) return NaN;
  return r4((p / c) - 1);
}

export function calcMaxBuyPrice(modelProb, theta = DEFAULT_THETA, minEdge = null) {
  const mp = Number(modelProb);
  const reqEdge = minEdge != null ? Number(minEdge) : (mp < 0.50 ? UNDERDOG_MIN_EDGE : FAVORITE_MIN_EDGE);
  const targetCost = mp - reqEdge;
  if (!isFinite(targetCost) || targetCost <= 0.01) return 0.01;
  if (targetCost >= 0.98) return 0.98;
  const th = Number(theta);
  if (th <= 0) return r3(targetCost);
  const b = 1 + th;
  const disc = (b * b) - (4 * th * targetCost);
  if (disc < 0) return 0.01;
  const p = (b - Math.sqrt(disc)) / (2 * th);
  return r3(Math.max(0.01, Math.min(0.98, p)));
}

export function classifyEdgeTier(netEdge, minEdge = FAVORITE_MIN_EDGE) {
  const e = Number(netEdge);
  if (!isFinite(e) || e < minEdge) return { tier: "PASS", rank: 5 };
  if (e >= 0.095) return { tier: "ABSOLUTELY MENTAL", rank: 1 };
  if (e >= 0.060) return { tier: "MENTAL", rank: 2 };
  if (e >= 0.035) return { tier: "REASONABLE EDGE", rank: 3 };
  return { tier: "SMALL EDGE", rank: 4 };
}

/**
 * Complete 6-Category Signal Classification:
 * Ensures EVERY market has an explicit, honest category based on BOTH win% and fee-adjusted edge.
 */
export function classifySignalFull(modelProb, askPrice, theta = DEFAULT_THETA) {
  const mp = Number(modelProb);
  const hasAsk = askPrice != null && isFinite(Number(askPrice)) && Number(askPrice) > 0.01 && Number(askPrice) < 0.99;
  const netEdge = hasAsk ? calcNetEdge(mp, askPrice, theta) : -9;
  const expRoi = hasAsk ? calcExpectedRoi(mp, askPrice, theta) : null;

  if (!hasAsk) {
    return {
      netEdge: -9, expRoi: null, tier: "PASS", rank: 5, playable: false,
      category: mp >= 0.55 ? "LIKELY_WINNER_NO_ASK" : "NO_ASK",
      categoryLabel: mp >= 0.55 ? "MODEL FAVORITE · NO ASK" : "AWAITING MARKET"
    };
  }

  if (mp >= 0.50 && netEdge >= FAVORITE_MIN_EDGE) {
    const t = classifyEdgeTier(netEdge, FAVORITE_MIN_EDGE);
    return { netEdge, expRoi, tier: t.tier, rank: t.rank, playable: true, category: "FAVORITE_EDGE", categoryLabel: "FAVORITE EDGE" };
  }

  if (mp >= UNDERDOG_MIN_PROB && mp < 0.50 && netEdge >= UNDERDOG_MIN_EDGE) {
    const t = classifyEdgeTier(netEdge, UNDERDOG_MIN_EDGE);
    return { netEdge, expRoi, tier: t.tier, rank: t.rank, playable: true, category: "UNDERDOG_VALUE", categoryLabel: "UNDERDOG VALUE" };
  }

  if (mp < UNDERDOG_MIN_PROB && netEdge >= FAVORITE_MIN_EDGE) {
    return { netEdge, expRoi, tier: "PASS", rank: 5, playable: false, category: "LONGSHOT_WATCH", categoryLabel: "LONGSHOT · WATCH" };
  }

  if (mp >= 0.55) {
    return { netEdge, expRoi, tier: "PASS", rank: 5, playable: false, category: "LIKELY_WINNER_OVERPRICED", categoryLabel: "LIKELY WINNER · OVERPRICED" };
  }

  if (mp >= 0.45) {
    return { netEdge, expRoi, tier: "PASS", rank: 5, playable: false, category: "COIN_FLIP_PASS", categoryLabel: "COIN FLIP · PASS" };
  }

  return { netEdge, expRoi, tier: "PASS", rank: 5, playable: false, category: "PASS_NO_EDGE", categoryLabel: "PASS · NO EDGE" };
}

/**
 * Calibrated Bayesian Market Shrinkage (Log-Odds Pooling):
 * Anchors raw model probabilities toward liquid Polymarket US fair midpoints.
 * Prop markets receive stronger anchoring (56%-84%) because books price lineups & minute limits directly.
 */
export function shrinkTowardMarket(rawProb, marketFairProb, {
  bboSpread = null,
  hasConfirmedOutShock = false,
  marketCat = "GAME_LINE",
  sampleGames = 15,
  catCal = null,
  isSoftMarket = false
} = {}) {
  const rp = clampP(rawProb, 0.03, 0.97);
  const mp = Number(marketFairProb);
  const anchorDelta = (catCal && isFinite(Number(catCal.mktAnchorDelta)))
    ? Math.max(-0.14, Math.min(0.22, Number(catCal.mktAnchorDelta)))
    : 0;
  const probBias = (catCal && isFinite(Number(catCal.probBias)))
    ? Math.max(-0.04, Math.min(0.04, Number(catCal.probBias)))
    : 0;

  if (!isFinite(mp) || mp <= 0.03 || mp >= 0.97) {
    return { prob: r4(clampP(rp + probBias, 0.03, 0.97)), marketWeight: 0, divergence: 0, catStatus: catCal?.status || "LEARNING" };
  }

  const isTightBook = bboSpread != null && isFinite(Number(bboSpread)) && Number(bboSpread) <= 0.05;
  const rawGap = Math.abs(rp - mp);

  let wMkt;
  if (marketCat === "PROP") {
    wMkt = isTightBook ? 0.56 : 0.44;
    if (hasConfirmedOutShock) wMkt -= 0.10;
    if (sampleGames < 6) wMkt += 0.14;
    if (rawGap > 0.14) wMkt += 0.14;
    if (rawGap > 0.24) wMkt += 0.10;
    wMkt = Math.max(0.32, Math.min(0.88, wMkt + anchorDelta));
  } else if (isSoftMarket) {
    // College Game Lines (no live injury feed): anchor firmly to liquid Polymarket US books,
    // ramping sharply on large unexplained divergences (>12% / >20%) that almost always reflect
    // unmodeled college injuries, suspensions, or early-season roster noise.
    wMkt = isTightBook ? 0.48 : 0.38;
    if (rawGap > 0.12) wMkt += 0.16;
    if (rawGap > 0.20) wMkt += 0.14;
    if (rawGap > 0.28) wMkt += 0.08;
    wMkt = Math.max(0.30, Math.min(0.86, wMkt + anchorDelta));
  } else {
    // Pro Game Lines (NBA with live ESPN injury shock feed — unchanged from audited v3.5!)
    wMkt = isTightBook ? 0.34 : 0.22;
    if (hasConfirmedOutShock) wMkt *= 0.40;
    if (!hasConfirmedOutShock && rawGap > 0.12) wMkt = Math.min(0.60, wMkt + 0.16);
    wMkt = Math.max(0.12, Math.min(0.82, wMkt + anchorDelta));
  }

  const logit = (x) => Math.log(x / (1 - x));
  const invLogit = (z) => 1 / (1 + Math.exp(-z));
  const pooled = clampP(invLogit(((1 - wMkt) * logit(rp)) + (wMkt * logit(mp))) + probBias, 0.03, 0.97);

  return { prob: r4(pooled), marketWeight: r2(wMkt), divergence: r4(rp - mp), catStatus: catCal?.status || "LEARNING" };
}

/* ========================= PROBABILITY DISTRIBUTIONS ========================= */

export function erf(x) {
  const sign = x < 0 ? -1 : 1;
  const ax = Math.abs(x);
  const t = 1 / (1 + 0.3275911 * ax);
  const y = 1 - (((((1.061405429 * t - 1.453152027) * t) + 1.421413741) * t - 0.284496736) * t + 0.254829592) * t * Math.exp(-ax * ax);
  return sign * y;
}

export function normCdf(x) {
  return 0.5 * (1 + erf(x / Math.SQRT2));
}

/**
 * Exact inverse standard normal CDF via monotone bisection (28 iterations -> <1e-7 error).
 */
export function invNormCdf(p) {
  const q = clampP(p, 0.001, 0.999);
  let lo = -4.0, hi = 4.0;
  for (let i = 0; i < 28; i++) {
    const mid = (lo + hi) * 0.5;
    if (normCdf(mid) < q) lo = mid;
    else hi = mid;
  }
  return (lo + hi) * 0.5;
}

export function probOverNormal(line, mu, sigma) {
  if (!isFinite(line) || !isFinite(mu) || !isFinite(sigma) || sigma <= 0) return 0.5;
  return clampP(1 - normCdf((line - mu) / sigma));
}

export function probSpreadCover(teamLine, teamExpectedMargin, sigma = 12.2) {
  if (!isFinite(teamLine) || !isFinite(teamExpectedMargin) || sigma <= 0) return 0.5;
  return clampP(1 - normCdf((-teamLine - teamExpectedMargin) / sigma));
}

export function poissonOverProb(line, lambda) {
  const lam = Number(lambda);
  if (!isFinite(lam) || lam <= 0.01) return 0.02;
  const kMax = Math.floor(Number(line));
  if (kMax < 0) return 0.98;
  let term = Math.exp(-lam);
  let cdf = term;
  for (let k = 1; k <= Math.min(kMax, 120); k++) {
    term *= lam / k;
    cdf += term;
  }
  return clampP(1 - cdf);
}

export function negBinOverProb(line, mu, dispersionR = 8.0) {
  const m = Number(mu), r = Number(dispersionR);
  if (!isFinite(m) || m <= 0.1) return 0.02;
  if (!isFinite(r) || r <= 0.2) return poissonOverProb(line, m);
  const kMax = Math.floor(Number(line));
  if (kMax < 0) return 0.98;
  const p = r / (r + m);
  const q = 1 - p;
  let pmf = Math.pow(p, r);
  let cdf = pmf;
  for (let k = 1; k <= Math.min(kMax, 160); k++) {
    pmf *= ((k + r - 1) / k) * q;
    cdf += pmf;
    if (cdf >= 0.999999) break;
  }
  return clampP(1 - cdf);
}


/**
 * Exact Bivariate Poisson Hockey Engine (NHL):
 * Computes exact regulation + OT/SO Moneyline win%, exact Puck Line (-1.5/+1.5) cover%
 * (accounting for the fact that OT/SO games ALWAYS finish with a 1-goal margin, NEVER covering -1.5!),
 * and exact Final-Score Total Over/Under% (adding +1 goal on tied regulation scores for OT/SO!).
 */

function logGamma(z) {
  const g = 7;
  const p = [
    0.99999999999980993, 676.5203681218851, -1259.1392167224028,
    771.32342877765313, -176.61502916214059, 12.507343278686905,
    -0.13857109526572012, 9.9843695780195716e-6, 1.5056327351493116e-7
  ];
  if (z < 0.5) return Math.log(Math.PI / Math.sin(Math.PI * z)) - logGamma(1 - z);
  z -= 1;
  let x = p[0];
  for (let i = 1; i < g + 2; i++) x += p[i] / (z + i);
  const t = z + g + 0.5;
  return 0.5 * Math.log(2 * Math.PI) + (z + 0.5) * Math.log(t) - t + Math.log(x);
}

function gammaCdf(x, a) {
  if (x <= 0) return 0;
  const lg = logGamma(a);
  if (x < a + 1) {
    let ap = a, sum = 1 / a, del = sum;
    for (let n = 1; n <= 120; n++) {
      ap += 1;
      del *= x / ap;
      sum += del;
      if (Math.abs(del) < Math.abs(sum) * 1e-8) break;
    }
    return Math.max(0, Math.min(1, sum * Math.exp(-x + a * Math.log(x) - lg)));
  }
  let b = x + 1 - a, c = 1 / 1e-30, d = 1 / b, h = d;
  for (let i = 1; i <= 120; i++) {
    const an = -i * (i - a);
    b += 2;
    d = an * d + b; if (Math.abs(d) < 1e-30) d = 1e-30;
    c = b + an / c; if (Math.abs(c) < 1e-30) c = 1e-30;
    d = 1 / d;
    const del = d * c;
    h *= del;
    if (Math.abs(del - 1) < 1e-8) break;
  }
  const q = Math.exp(-x + a * Math.log(x) - lg) * h;
  return Math.max(0, Math.min(1, 1 - q));
}

export function gammaOverProb(line, mu, shapeK = 4.0) {
  const m = Number(mu), k = Number(shapeK), ln = Number(line);
  if (!isFinite(m) || m <= 0.5 || !isFinite(k) || k <= 0.4) return 0.5;
  if (!isFinite(ln) || ln <= 0) return 0.98;
  const x = (ln * k) / m;
  return clampP(1 - gammaCdf(x, k));
}

export function probNflSpreadCover(teamLine, teamExpectedMargin, sigma = 13.4) {
  const ln = Number(teamLine), mu = Number(teamExpectedMargin), sig = Number(sigma);
  if (!isFinite(ln) || !isFinite(mu) || !isFinite(sig) || sig <= 0) return 0.5;
  const keys = [
    { m: 3, w: 0.058 }, { m: -3, w: 0.058 },
    { m: 7, w: 0.036 }, { m: -7, w: 0.036 },
    { m: 6, w: 0.016 }, { m: -6, w: 0.016 },
    { m: 10, w: 0.015 }, { m: -10, w: 0.015 },
    { m: 4, w: 0.011 }, { m: -4, w: 0.011 }
  ];
  let spikeTot = 0, spikeWin = 0, spikePush = 0;
  for (const k of keys) {
    const localDens = Math.exp(-0.5 * Math.pow((k.m - mu) / sig, 2));
    const effW = k.w * (0.35 + 0.95 * localDens);
    spikeTot += effW;
    const net = k.m + ln;
    if (Math.abs(net) < 0.01) spikePush += effW;
    else if (net > 0) spikeWin += effW;
  }
  const contW = Math.max(0.55, 1 - spikeTot);
  const contWin = 1 - normCdf((-ln - mu) / sig);
  const totalWin = (contW * contWin) + spikeWin;
  const denom = Math.max(0.20, 1 - spikePush);
  return clampP(totalWin / denom, 0.03, 0.97);
}

export function tennisBestOf5Prob(pBo3) {
  const p3 = clampP(pBo3, 0.02, 0.98);
  let lo = 0.01, hi = 0.99;
  for (let i = 0; i < 28; i++) {
    const ps = (lo + hi) * 0.5;
    const val = ps * ps * (3 - 2 * ps);
    if (val < p3) lo = ps;
    else hi = ps;
  }
  const ps = (lo + hi) * 0.5;
  const p5 = ps * ps * ps * (10 - 15 * ps + 6 * ps * ps);
  return r4(clampP(p5, 0.02, 0.98));
}

export function poissonMatchProbs(lambdaHome, lambdaAway, otHomeEdge = 0.515) {
  const lh = Math.max(0.5, Math.min(8.0, Number(lambdaHome) || 3.0));
  const la = Math.max(0.5, Math.min(8.0, Number(lambdaAway) || 3.0));
  const K = 12;
  const pmf = (lam) => {
    const arr = new Array(K + 1).fill(0);
    let p = Math.exp(-lam);
    arr[0] = p;
    for (let k = 1; k <= K; k++) { p *= lam / k; arr[k] = p; }
    return arr;
  };
  const ph = pmf(lh), pa = pmf(la);

  let pHomeReg = 0, pAwayReg = 0, pTieReg = 0;
  let pHomeBy2Plus = 0, pAwayBy2Plus = 0;
  // Exact final-score total distribution (0..25 goals, including +1 OT/SO goal on ties)
  const totDist = new Array(26).fill(0);

  for (let h = 0; h <= K; h++) {
    for (let a = 0; a <= K; a++) {
      const pr = ph[h] * pa[a];
      if (h > a) {
        pHomeReg += pr;
        if (h - a >= 2) pHomeBy2Plus += pr;
        totDist[Math.min(25, h + a)] += pr;
      } else if (a > h) {
        pAwayReg += pr;
        if (a - h >= 2) pAwayBy2Plus += pr;
        totDist[Math.min(25, h + a)] += pr;
      } else {
        pTieReg += pr;
        // Tied after 60 mins -> OT or SO ALWAYS adds exactly 1 deciding goal to final score!
        totDist[Math.min(25, h + a + 1)] += pr;
      }
    }
  }

  const pHomeWin = clampP(pHomeReg + (pTieReg * otHomeEdge), 0.04, 0.96);

  // Exact spread cover probability for any hockey spread (including -1.5 / +1.5 / -2.5 / +2.5)
  const probHomeSpread = (homeLine) => {
    const ln = Number(homeLine);
    if (!isFinite(ln)) return pHomeWin;
    if (Math.abs(ln + 1.5) < 0.05) return clampP(pHomeBy2Plus, 0.03, 0.97);
    if (Math.abs(ln - 1.5) < 0.05) return clampP(1 - pAwayBy2Plus, 0.03, 0.97);
    // General integer/half-goal line
    let winP = 0, pushP = 0;
    for (let h = 0; h <= K; h++) {
      for (let a = 0; a <= K; a++) {
        const pr = ph[h] * pa[a];
        if (h === a) {
          // OT/SO resolves as +1 (otHomeEdge) or -1 (1 - otHomeEdge)
          const mH = 1 + ln, mA = -1 + ln;
          if (Math.abs(mH) < 0.001) pushP += pr * otHomeEdge;
          else if (mH > 0) winP += pr * otHomeEdge;
          if (Math.abs(mA) < 0.001) pushP += pr * (1 - otHomeEdge);
          else if (mA > 0) winP += pr * (1 - otHomeEdge);
        } else {
          const m = (h - a) + ln;
          if (Math.abs(m) < 0.001) pushP += pr;
          else if (m > 0) winP += pr;
        }
      }
    }
    const denom = Math.max(0.05, 1 - pushP);
    return clampP(winP / denom, 0.03, 0.97);
  };

  // Exact Over probability on final-score total (excluding pushes cleanly on integer totals like 6.0)
  const probTotalOver = (totalLine) => {
    const ln = Number(totalLine);
    if (!isFinite(ln)) return 0.5;
    let overP = 0, pushP = 0;
    for (let t = 0; t < totDist.length; t++) {
      if (Math.abs(t - ln) < 0.001) pushP += totDist[t];
      else if (t > ln) overP += totDist[t];
    }
    const denom = Math.max(0.05, 1 - pushP);
    return clampP(overP / denom, 0.03, 0.97);
  };

  // Expected final total including OT/SO +1 goal on regulation ties
  const expFinalTotal = r2(lh + la + pTieReg);

  return {
    pHomeWin: r4(pHomeWin),
    pAwayWin: r4(1 - pHomeWin),
    pTieReg: r4(pTieReg),
    pHomeBy2Plus: r4(pHomeBy2Plus),
    pAwayBy2Plus: r4(pAwayBy2Plus),
    expFinalTotal,
    probHomeSpread,
    probTotalOver
  };
}

/* ==================== UNIVERSAL 6-SPORT PROJECTED FINAL SCORE ==================== */

/**
 * Builds a calibrated, sport-accurate Projected Final Score synced to the post-shrinkage win probability.
 * Standard across ALL 6 sports (NBA, MCBB, NFL, CFB, NHL, TENNIS):
 *  - NBA / MCBB / NFL / CFB: whole-number scores, synced to calibrated win%, zero impossible basketball ties.
 *  - NHL: expected goals to 1 decimal (e.g., "Proj EDM 3.4 – TOR 2.8").
 *  - TENNIS: projected set score derived from match win probability & best-of format (e.g., "Proj Sinner 2–0").
 */
export function buildProjectedScore(sport, {
  awayAbbr = "AWY",
  homeAbbr = "HME",
  awayTeam = "",
  homeTeam = "",
  projTotal = null,
  calTotal = null,
  rawHomeMargin = 0,
  calHomeWinProb = 0.5,
  sigmaMargin = 12.2,
  bestOf = 3
} = {}) {
  const sp = String(sport || "NBA").toUpperCase();
  const pHome = clampP(calHomeWinProb, 0.02, 0.98);
  const aTag = awayAbbr || String(awayTeam || "AWY").split(" ").pop().slice(0, 6);
  const hTag = homeAbbr || String(homeTeam || "HME").split(" ").pop().slice(0, 6);

  if (sp === "TENNIS") {
    const setsToWin = bestOf >= 5 ? 3 : 2;
    const homeFav = pHome >= 0.5;
    const favP = homeFav ? pHome : (1 - pHome);
    const favName = (homeFav ? homeTeam : awayTeam).split(" ").pop() || (homeFav ? hTag : aTag);
    let oppSets = 0;
    if (setsToWin === 2) oppSets = favP >= 0.64 ? 0 : 1;
    else oppSets = favP >= 0.72 ? 0 : (favP >= 0.58 ? 1 : 2);
    const homeSets = homeFav ? setsToWin : oppSets;
    const awaySets = homeFav ? oppSets : setsToWin;
    return {
      sport: sp,
      away: awaySets,
      home: homeSets,
      margin: r2(homeSets - awaySets),
      total: homeSets + awaySets,
      display: `Proj ${favName} ${setsToWin}–${oppSets}`
    };
  }

  // Derive calibrated home margin directly from post-shrinkage win probability so score NEVER contradicts ML!
  const calMargin = isFinite(Number(sigmaMargin)) && Number(sigmaMargin) > 0
    ? r2(invNormCdf(pHome) * Number(sigmaMargin))
    : r2(rawHomeMargin);

  if (sp === "NHL") {
    const useTot = (calTotal != null && isFinite(Number(calTotal)) && Number(calTotal) > 2) ? Number(calTotal) : Number(projTotal);
    const tot = isFinite(useTot) && useTot > 2 ? useTot : 6.0;
    // Calibrated NHL goal margin (~2.35 goal std dev for Poisson difference -> synced strictly with calHomeWinProb!)
    const nhlCalMargin = invNormCdf(pHome) * 2.35;
    let hGoals = r1(Math.max(1.1, (tot + nhlCalMargin) / 2));
    let aGoals = r1(Math.max(1.1, (tot - nhlCalMargin) / 2));
    if (pHome >= 0.5 && hGoals <= aGoals) hGoals = r1(aGoals + 0.1);
    if (pHome < 0.5 && aGoals <= hGoals) aGoals = r1(hGoals + 0.1);
    return {
      sport: sp,
      away: aGoals,
      home: hGoals,
      margin: r1(hGoals - aGoals),
      total: r1(hGoals + aGoals),
      display: `Proj ${aTag} ${aGoals.toFixed(1)} – ${hTag} ${hGoals.toFixed(1)}`
    };
  }

  // NBA, MCBB, NFL, CFB — Whole-number calibrated scores with zero impossible ties
  const defaultTot = (sp === "NFL" || sp === "CFB") ? 45.0 : (sp === "MCBB" ? 144.0 : 224.0);
  const useTot = (calTotal != null && isFinite(Number(calTotal)) && Number(calTotal) > 10) ? Number(calTotal) : Number(projTotal);
  const tot = isFinite(useTot) && useTot > 10 ? useTot : defaultTot;

  let homePts = Math.round((tot + calMargin) / 2);
  let awayPts = Math.round((tot - calMargin) / 2);

  // Enforce strict direction match with calibrated win probability (prevents 112-112 ties or flipped winners!)
  if (pHome >= 0.5) {
    if (homePts <= awayPts) homePts = awayPts + 1;
  } else {
    if (awayPts <= homePts) awayPts = homePts + 1;
  }

  // Football sanity: 1-point team score is virtually impossible in NFL/CFB
  if (sp === "NFL" || sp === "CFB") {
    if (homePts === 1) homePts = 3;
    if (awayPts === 1) awayPts = 3;
  }

  return {
    sport: sp,
    away: awayPts,
    home: homePts,
    margin: homePts - awayPts,
    total: homePts + awayPts,
    display: `Proj ${aTag} ${awayPts} – ${hTag} ${homePts}`
  };
}

/* ========================= TIMEZONE & MATCHING HELPERS ========================= */

export function getCstParts(dateObj = new Date()) {
  const fmt = new Intl.DateTimeFormat("en-US", {
    timeZone: "America/Chicago",
    year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", weekday: "short", hour12: false
  });
  const parts = {};
  for (const p of fmt.formatToParts(dateObj)) parts[p.type] = p.value;
  const hour = Number(parts.hour) % 24;
  const min = Number(parts.minute);
  const dateIso = `${parts.year}-${parts.month}-${parts.day}`;
  const ymd = `${parts.year}${parts.month}${parts.day}`;
  const h12 = hour % 12 || 12;
  const ampm = hour >= 12 ? "PM" : "AM";
  const timeStr = `${h12}:${String(min).padStart(2, "0")} ${ampm}`;
  return { dateIso, ymd, hour, min, timeStr, weekday: parts.weekday };
}

export function isPreGame(startMs, status = "pre", nowMs = Date.now()) {
  const st = String(status || "pre").toLowerCase();
  if (st !== "pre") return false;
  const sm = Number(startMs || 0);
  if (sm > 0 && nowMs >= sm) return false;
  return true;
}

export function formatCstTime(ms) {
  if (!ms || !isFinite(Number(ms))) return "TBD";
  const d = new Date(Number(ms));
  return new Intl.DateTimeFormat("en-US", {
    timeZone: "America/Chicago",
    hour: "numeric", minute: "2-digit", hour12: true
  }).format(d) + " CST";
}

export function prevYmd(ymd) {
  const y = Number(ymd.slice(0, 4)), m = Number(ymd.slice(4, 6)) - 1, d = Number(ymd.slice(6, 8));
  const dt = new Date(Date.UTC(y, m, d) - 86400000);
  return `${dt.getUTCFullYear()}${String(dt.getUTCMonth() + 1).padStart(2, "0")}${String(dt.getUTCDate()).padStart(2, "0")}`;
}

export function nextYmd(ymd) {
  const y = Number(ymd.slice(0, 4)), m = Number(ymd.slice(4, 6)) - 1, d = Number(ymd.slice(6, 8));
  const dt = new Date(Date.UTC(y, m, d) + 86400000);
  return `${dt.getUTCFullYear()}${String(dt.getUTCMonth() + 1).padStart(2, "0")}${String(dt.getUTCDate()).padStart(2, "0")}`;
}

export function isPolymarketMaintenance(dateObj = new Date()) {
  const fmt = new Intl.DateTimeFormat("en-US", {
    timeZone: "America/New_York",
    weekday: "short", hour: "2-digit", hour12: false
  });
  const parts = {};
  for (const p of fmt.formatToParts(dateObj)) parts[p.type] = p.value;
  const hr = Number(parts.hour) % 24;
  return parts.weekday === "Thu" && hr >= 6 && hr < 8;
}

/**
 * Normalizes team and player names, stripping accents & suffixes and collapsing
 * spaced initials ("C.J. McCollum" -> "cj mccollum", "A.J. Green" -> "aj green").
 */
export function norm(s) {
  const raw = String(s || "")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .replace(/&/g, " and ")
    .replace(/\b(jr|sr|ii|iii|iv)\b\.?/g, " ")
    .replace(/[^a-z0-9\s]/g, " ")
    .replace(/\s+/g, " ")
    .trim();
  // Collapse leading/paired single-letter initials: "c j mccollum" -> "cj mccollum"
  return raw.replace(/\b([a-z])\s+([a-z])\b/g, "$1$2");
}

/**
 * Token matcher for team names & blobs (keeps 2-letter tokens like "aj", "la", "no" to prevent collisions).
 */
export function tokMatch(a, b) {
  const na = norm(a), nb = norm(b);
  if (!na || !nb) return false;
  if (na === nb) return true;
  const ta = na.split(" ").filter((x) => x.length >= 2);
  const tb = nb.split(" ").filter((x) => x.length >= 2);
  if (!ta.length || !tb.length) return false;
  const setA = new Set(ta);
  const setB = new Set(tb);
  // Every token in the shorter string must appear in the longer string
  const [small, big] = ta.length <= tb.length ? [ta, setB] : [tb, setA];
  return small.every((t) => big.has(t));
}

/**
 * Strict collision-free player name matcher:
 * Prevents "AJ Green" from matching "Draymond Green", "Ty Jerome" from matching "Jerome Robinson",
 * and "Jalen Williams" from matching "Jaylin Williams".
 */
export function playerMatch(a, b) {
  const na = norm(a), nb = norm(b);
  if (!na || !nb) return false;
  if (na === nb) return true;
  const ta = na.split(" ").filter(Boolean);
  const tb = nb.split(" ").filter(Boolean);
  if (ta.length < 2 || tb.length < 2) return na === nb;
  // Last names must match strictly
  if (ta[ta.length - 1] !== tb[tb.length - 1]) return false;
  // First names must either match exactly, share a clear nickname prefix (>=3 chars), or match initial ("d" vs "donovan")
  const fA = ta[0], fB = tb[0];
  if (fA === fB) return true;
  if (fA.length === 1 && fB.startsWith(fA)) return true;
  if (fB.length === 1 && fA.startsWith(fB)) return true;
  if (fA.length >= 3 && fB.length >= 3 && (fA.startsWith(fB) || fB.startsWith(fA))) return true;
  return false;
}

export function sgn(v) {
  const n = Number(v);
  return n > 0 ? `+${n}` : `${n}`;
}

export class SubrequestBudget {
  constructor(max = 44) {
    this.max = max;
    this.used = 0;
  }
  remaining(reserve = 0) {
    return Math.max(0, this.max - this.used - reserve);
  }
  take(n = 1, reserve = 0) {
    const avail = this.remaining(reserve);
    const grant = Math.min(n, avail);
    this.used += grant;
    return grant;
  }
  summary() {
    return `${this.used}/${this.max}`;
  }
}

/**
 * Bulletproof ESPN athlete ID & headshot extractor across /injuries, /scoreboard leaders & /summary boxscores.
 * ESPN's /injuries endpoint frequently omits top-level `athlete.id` while supplying `athlete.headshot.href`,
 * `athlete.links[].href` (`.../id/3975/...`), or `athlete.uid` (`s:40~l:46~a:3975`).
 */
export function extractEspnAthleteMeta(ath, sport = "") {
  if (!ath || typeof ath !== "object") return { playerId: "", headshotUrl: "" };
  const sp = String(sport || "").toLowerCase();
  let headshotUrl = "";
  const rawHs = typeof ath.headshot === "string" ? ath.headshot : (ath.headshot?.href || "");
  if (rawHs && /^https:\/\//i.test(rawHs)) headshotUrl = rawHs.trim();

  let playerId = String(ath.id || "").replace(/[^0-9]/g, "");
  if (!playerId && headshotUrl) {
    const hm = headshotUrl.match(/\/(?:full|500)\/(\d+)\.(?:png|jpg|webp)/i) || headshotUrl.match(/\/(\d{3,10})\.png/i);
    if (hm) playerId = hm[1];
  }
  if (!playerId && Array.isArray(ath.links)) {
    for (const lk of ath.links) {
      const href = String(lk?.href || "");
      const lm = href.match(/\/id\/(\d{3,10})\b/i);
      if (lm) { playerId = lm[1]; break; }
    }
  }
  if (!playerId && ath.uid) {
    const um = String(ath.uid).match(/~a:(\d{3,10})\b/i);
    if (um) playerId = um[1];
  }
  if (!headshotUrl && playerId && (sp === "nba" || sp === "nhl" || sp === "nfl")) {
    headshotUrl = `https://a.espncdn.com/i/headshots/${sp}/players/full/${playerId}.png`;
  }
  return { playerId, headshotUrl };
}
