/**
 * src/math.js - Mental Models V3.2 Core Math, Probability Distributions & Polymarket US Fee Engine
 */

export const FEE_TIERS = {
  APP_11:   { id: "APP_11",   label: "App / Web Tier 1 (0.11)", theta: 0.11 },
  APP_10:   { id: "APP_10",   label: "App / Web Tier 2 (0.10)", theta: 0.10 },
  APP_09:   { id: "APP_09",   label: "App / Web Tier 3 (0.09)", theta: 0.09 },
  API_0695: { id: "API_0695", label: "API Taker (0.0695)",      theta: 0.0695 }
};

export const DEFAULT_THETA = 0.11;

export const EDGE_TIERS = [
  { id: "ABSOLUTELY MENTAL", minEdge: 0.095, rank: 1 },
  { id: "MENTAL",            minEdge: 0.060, rank: 2 },
  { id: "REASONABLE EDGE",   minEdge: 0.035, rank: 3 },
  { id: "SMALL EDGE",        minEdge: 0.015, rank: 4 },
  { id: "PASS",              minEdge: -99,   rank: 5 }
];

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

export function calcMaxBuyPrice(modelProb, theta = DEFAULT_THETA, minEdge = 0.015) {
  const targetCost = Number(modelProb) - Number(minEdge);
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

export function classifyEdgeTier(netEdge) {
  const e = Number(netEdge);
  if (!isFinite(e) || e < 0.015) return { tier: "PASS", rank: 5 };
  if (e >= 0.095) return { tier: "ABSOLUTELY MENTAL", rank: 1 };
  if (e >= 0.060) return { tier: "MENTAL", rank: 2 };
  if (e >= 0.035) return { tier: "REASONABLE EDGE", rank: 3 };
  return { tier: "SMALL EDGE", rank: 4 };
}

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

export function norm(s) {
  return String(s || "")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .replace(/&/g, " and ")
    .replace(/\b(jr|sr|ii|iii|iv)\b/g, " ")
    .replace(/[^a-z0-9\s]/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

export function tokMatch(a, b) {
  const na = norm(a), nb = norm(b);
  if (!na || !nb) return false;
  if (na === nb || na.includes(nb) || nb.includes(na)) return true;
  const ta = na.split(" ").filter((x) => x.length >= 3);
  const tb = new Set(nb.split(" ").filter((x) => x.length >= 3));
  let hits = 0;
  for (const t of ta) if (tb.has(t)) hits++;
  return hits >= 1 && (hits >= Math.min(ta.length, tb.size));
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
