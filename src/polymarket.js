/**
 * src/polymarket.js - $0 CPU-Hardened Polymarket US Public Gateway Client (V3.3)
 * - Reads exact Polymarket US `bestBidQuote`/`bestAskQuote` & `marketSides[i].quote.value`.
 * - Enforces ironclad two-sided sum invariant [0.985, 1.20].
 * - Early-drops period/quarter/team-total/extreme-lottery markets BEFORE regex parsing to stay well under 10ms CPU!
 */

import { isPolymarketMaintenance, norm, r3, tokMatch } from "./math.js";

const GW_BASE = "https://gateway.polymarket.us";

export function parseUsPx(v) {
  if (v == null || v === "") return NaN;
  const num = (typeof v === "object")
    ? Number(v.value != null ? v.value : (v.px != null ? v.px : NaN))
    : Number(v);
  if (!isFinite(num) || num <= 0) return NaN;
  if (num > 1 && num < 100) return num / 100;
  if (num >= 100 && num <= 1000) return num / 1000;
  return num;
}

function parseJsonArr(v) {
  if (Array.isArray(v)) return v;
  if (typeof v === "string" && v.trim()) {
    try { const p = JSON.parse(v); return Array.isArray(p) ? p : []; } catch {}
  }
  return [];
}

function extractEventsList(json) {
  if (!json) return [];
  if (Array.isArray(json)) return json;
  let out = [];
  if (Array.isArray(json.events)) out = out.concat(json.events);
  if (Array.isArray(json.data)) out = out.concat(json.data);
  if (Array.isArray(json.sections)) {
    for (const sec of json.sections) if (sec && Array.isArray(sec.events)) out = out.concat(sec.events);
  }
  return out;
}

function isPeriodOrSubGameMarket(m) {
  const sl = String(m.slug || "").toLowerCase();
  if (/-(1h|2h|1q|2q|3q|4q)-/.test(sl)) return true;
  const smt = String(m.sportsMarketTypeV2 || m.sportsMarketType || "").toLowerCase();
  if (smt.includes("first_half") || smt.includes("second_half") || smt.includes("quarter") || smt.includes("team_total") || smt.includes("race")) {
    return true;
  }
  const q = `${m.question || ""} ${m.title || ""} ${m.groupItemTitle || ""}`.toLowerCase();
  return /\b(1st half|2nd half|first half|second half|1h|2h|1st quarter|2nd quarter|3rd quarter|4th quarter|1q|2q|3q|4q|first quarter|race to|odd\/even|team total)\b/.test(q);
}

function detectStatType(text) {
  const s = String(text || "").toLowerCase();
  if (/\b(points?\s*\+\s*rebounds?\s*\+\s*assists?|pts\s*\+\s*reb\s*\+\s*ast|pra)\b/.test(s)) return "PRA";
  if (/\b(double[- ]?double)\b/.test(s)) return "DD";
  if (/\b(triple[- ]?double)\b/.test(s)) return "TD";
  if (/\b(three[- ]?pointers?|3[- ]?pointers?|3pm|threes made|3-pt|3pt)\b/.test(s)) return "3PM";
  if (/\b(rebounds?|rebs?)\b/.test(s)) return "REB";
  if (/\b(assists?|asts?)\b/.test(s)) return "AST";
  if (/\b(points?|pts)\b/.test(s)) return "PTS";
  return "";
}

function parsePlayerProp(m, evTitle) {
  const q = String(m.question || m.title || m.groupItemTitle || "").trim();
  const stat = detectStatType(`${q} ${m.slug || ""}`);
  if (!stat) return null;

  let player = "";
  let line = (m.line != null && m.line !== "" && isFinite(Number(m.line))) ? Number(m.line) : NaN;
  let isMilestone = false;

  if (m.playerName) player = String(m.playerName).trim();
  if (!player) {
    // Handles 2-3 word names (including "Jr.", "III", apostrophes, hyphens) before ":", "-", "Over", "Under", "to", or a number
    const p1 = q.match(/^([A-Z][a-zA-Z.'-]+(?:\s+[A-Za-z][a-zA-Z.'-]+){1,2}?)\s*(?::|-|\s+(?:over|under|to\s+record|to\s+score|to\s+have|to\s+make)\b|\s+\d)/i);
    if (p1) player = p1[1].trim();
  }
  if (!player) {
    const p2 = q.match(/will\s+([A-Z][a-zA-Z.'-]+(?:\s+[A-Z][a-zA-Z.'-]+){1,2})\s+(?:score|record|have|get|make|hit)/i);
    if (p2) player = p2[1].trim();
  }

  if (!isFinite(line)) {
    const lm = q.match(/(\d+(?:\.\d+)?)\+?\s*(?:points?\s*\+\s*rebounds?\s*\+\s*assists?|points?|pts|rebounds?|rebs?|assists?|asts?|threes?|3pm|three|pra)/i)
      || q.match(/(?:over|under|o\/u|at least)\s+(\d+(?:\.\d+)?)/i);
    if (lm) line = Number(lm[1]);
  }

  // On Polymarket US, EVERY integer NBA player prop (e.g., 2 3PM, 10 PTS, 20 PRA) is a
  // discrete "N+" milestone contract (Over/Yes hits on >= N, Under/No hits on <= N-1).
  // Normalizing N -> N - 0.5 ensures Poisson/NegBin compute exact P(X >= N) with zero off-by-1 bias!
  let wholeTarget = null;
  if (isFinite(line) && Number.isInteger(line) && line >= 1 && stat !== "DD" && stat !== "TD") {
    wholeTarget = line;
    line = line - 0.5;
    isMilestone = true;
  } else if (isFinite(line) && Math.abs((line % 1) - 0.5) < 0.01) {
    wholeTarget = Math.ceil(line);
  }

  if (!player) return null;
  if ((stat === "DD" || stat === "TD") && !isFinite(line)) line = 0.5;
  if (!isFinite(line) || line <= 0) return null;

  return { player, playerNorm: norm(player), stat, line, wholeTarget, isMilestone, evTitle: evTitle || "" };
}

function extractMarketSides(m) {
  const sides = Array.isArray(m.marketSides) ? m.marketSides : [];
  if (sides.length >= 2) {
    const s0 = sides[0], s1 = sides[1];
    const q0 = parseUsPx(s0.quote ?? s0.ask ?? s0.offer);
    const q1 = parseUsPx(s1.quote ?? s1.ask ?? s1.offer);
    const is0Long = s0.long === true || String(s0.side || "").toUpperCase() === "LONG";
    const is1Long = s1.long === true || String(s1.side || "").toUpperCase() === "LONG";
    return {
      o0: String(s0.description || s0.name || s0.label || s0.team?.name || "").trim(),
      o1: String(s1.description || s1.name || s1.label || s1.team?.name || "").trim(),
      q0, q1,
      side0IsLong: is0Long || !is1Long
    };
  }
  const outs = parseJsonArr(m.outcomes);
  return {
    o0: String(outs[0] || "Yes").trim(),
    o1: String(outs[1] || "No").trim(),
    q0: NaN, q1: NaN, side0IsLong: true
  };
}

function parseSpreadFromMarket(m, sInfo) {
  const q = String(m.question || m.title || m.groupItemTitle || "");
  const m0 = sInfo.o0.match(/([+-]\d+(?:\.\d+)?)/);
  const m1 = sInfo.o1.match(/([+-]\d+(?:\.\d+)?)/);
  if (m0 && m1 && Math.abs(Number(m0[1]) + Number(m1[1])) < 0.05) {
    return {
      team0: norm(sInfo.o0.replace(m0[0], "")), line0: Number(m0[1]),
      team1: norm(sInfo.o1.replace(m1[0], "")), line1: Number(m1[1])
    };
  }

  let mag = (m.line != null && m.line !== "" && isFinite(Number(m.line)) && Number(m.line) !== 0) ? Number(m.line) : NaN;
  const sl = String(m.slug || "").toLowerCase();
  if (!isFinite(mag)) {
    const sm = sl.match(/-(pos|neg)-(\d+)(?:pt(\d+))?$/);
    if (sm) {
      const val = Number(sm[2] + (sm[3] ? `.${sm[3]}` : ""));
      mag = sm[1] === "neg" ? -val : val;
    }
  } else if (mag > 0 && sl.includes("-neg-")) {
    mag = -mag;
  }
  if (!isFinite(mag) || mag === 0) {
    const qm = q.match(/([+-]\d+(?:\.\d+)?)/);
    if (qm) mag = Number(qm[1]);
  }
  if (!isFinite(mag) || mag === 0) return null;

  const t0 = norm(sInfo.o0.replace(/[+-]\d+(?:\.\d+)?/, ""));
  const t1 = norm(sInfo.o1.replace(/[+-]\d+(?:\.\d+)?/, ""));
  return sInfo.side0IsLong
    ? { team0: t0, line0: mag, team1: t1, line1: -mag }
    : { team0: t0, line0: -mag, team1: t1, line1: mag };
}

function parseTotalFromMarket(m, sInfo) {
  if (m.line != null && m.line !== "" && isFinite(Number(m.line)) && Number(m.line) > 80) return Number(m.line);
  const blob = `${m.question || ""} ${m.title || ""} ${m.groupItemTitle || ""} ${sInfo.o0} ${sInfo.o1}`;
  const tm = blob.match(/(?:o\/u|over\/under|total|over|under)\s*:?\s*(\d{2,3}(?:\.\d+)?)/i);
  if (tm && Number(tm[1]) > 80) return Number(tm[1]);
  const sl = String(m.slug || "");
  const m2 = sl.match(/-(\d{2,3})pt(\d+)$/i);
  if (m2 && Number(m2[1]) > 80) return Number(`${m2[1]}.${m2[2]}`);
  return null;
}

function classifyMarketKind(m, sInfo) {
  const smt = String(m.sportsMarketTypeV2 || m.sportsMarketType || m.marketType || "").toLowerCase();
  const sl = String(m.slug || "").toLowerCase();
  const q = String(m.question || m.title || m.groupItemTitle || "").toLowerCase();
  if (smt.includes("prop") || smt.includes("stat") || sl.includes("astatc") || detectStatType(q)) return "prop";
  if (smt.includes("spread") || sl.includes("-pos-") || sl.includes("-neg-") || /\bspread\b/.test(q)) return "spread";
  if (smt.includes("total") || /\b(over\/under|o\/u|total points)\b/.test(q) || (/^over\b/i.test(sInfo.o0) && /^under\b/i.test(sInfo.o1))) return "total";
  return "ml";
}

function buildParsedRecord(m, ev, sport, mainLines = null) {
  if (!m || m.closed === true) return null;
  if (isPeriodOrSubGameMarket(m)) return null;
  const slug = String(m.slug || m.marketSlug || "").trim();
  if (!slug) return null;

  const sInfo = extractMarketSides(m);
  const kind = classifyMarketKind(m, sInfo);

  // Extract inline BBO / two-sided quotes FIRST so we can early-drop extreme alt rungs before regex work (CPU saver!)
  const bAsk = parseUsPx(m.bestAskQuote ?? m.bestAsk ?? m.bestOffer);
  const bBid = parseUsPx(m.bestBidQuote ?? m.bestBid);

  let ask0 = NaN, ask1 = NaN, bboSpread = null, pxSrc = "none";

  if (isFinite(bAsk) && isFinite(bBid) && bAsk > 0.01 && bBid > 0.01 && bAsk < 0.99 && bBid < 0.99 && bAsk >= bBid) {
    if (sInfo.side0IsLong) { ask0 = r3(bAsk); ask1 = r3(1 - bBid); }
    else { ask1 = r3(bAsk); ask0 = r3(1 - bBid); }
    bboSpread = r3(Math.max(0, bAsk - bBid));
    pxSrc = "inline_bbo";
  } else if (isFinite(sInfo.q0) && isFinite(sInfo.q1)) {
    const sum = sInfo.q0 + sInfo.q1;
    if (sum >= 0.985 && sum <= 1.20) {
      ask0 = r3(sInfo.q0);
      ask1 = r3(sInfo.q1);
      bboSpread = r3(Math.max(0, sum - 1));
      pxSrc = "side_quote";
    }
  }

  // Ironclad two-sided invariant
  if (isFinite(ask0) && isFinite(ask1)) {
    const sum = ask0 + ask1;
    if (sum < 0.985 || sum > 1.20 || ask0 <= 0.01 || ask0 >= 0.99 || ask1 <= 0.01 || ask1 >= 0.99) {
      ask0 = NaN; ask1 = NaN; bboSpread = null; pxSrc = "rejected";
    }
  } else {
    ask0 = NaN; ask1 = NaN; bboSpread = null;
  }

  // CPU Guardrail: Early-drop extreme alt-spread / alt-total / lottery prop rungs (<14% or >86%) before regex parsing
  if (kind !== "ml" && isFinite(ask0) && (ask0 < 0.14 || ask0 > 0.86)) return null;

  const evTitle = String((ev && (ev.title || ev.name)) || m.eventTitle || m.title || m.question || "").trim();
  const startMs = Date.parse(m.gameStartTime || (ev && (ev.startTime || ev.startDate)) || m.startDate || "") || 0;

  const base = {
    slug, sport, kind,
    evSlug: String((ev && ev.slug) || m.eventSlug || ""),
    evTitle, evTitleNorm: norm(evTitle), startMs,
    o0: sInfo.o0, o1: sInfo.o1, o0N: norm(sInfo.o0), o1N: norm(sInfo.o1),
    side0IsLong: sInfo.side0IsLong,
    ask0, ask1, bid0: isFinite(bBid) ? r3(bBid) : null,
    bboSpread, liq: Number(m.liquidity || m.volume || 0), pxSrc,
    evMainSpread: mainLines?.mainSpread ?? null,
    evMainTotal: mainLines?.mainTotal ?? null
  };

  if (kind === "spread") {
    const sp = parseSpreadFromMarket(m, sInfo);
    if (!sp) return null;
    return { ...base, ...sp };
  }
  if (kind === "total") {
    const tot = parseTotalFromMarket(m, sInfo);
    if (!tot) return null;
    const is0Over = /^over\b/i.test(sInfo.o0) || !/^under\b/i.test(sInfo.o0);
    return { ...base, totalLine: tot, is0Over };
  }
  if (kind === "prop") {
    const pr = parsePlayerProp(m, evTitle);
    if (!pr) return null;
    const is0Over = /^(over|yes)\b/i.test(sInfo.o0) || !/^(under|no)\b/i.test(sInfo.o0);
    return { ...base, ...pr, is0Over };
  }
  return base;
}

const COLLEGE_SYNONYMS = {
  "connecticut": ["uconn"], "uconn": ["connecticut"],
  "mississippi": ["ole miss"], "ole miss": ["mississippi"],
  "north carolina": ["unc"], "unc": ["north carolina"],
  "southern california": ["usc"], "usc": ["southern california"],
  "louisiana state": ["lsu"], "lsu": ["louisiana state"],
  "southern methodist": ["smu"], "smu": ["southern methodist"],
  "texas christian": ["tcu"], "tcu": ["texas christian"],
  "brigham young": ["byu"], "byu": ["brigham young"],
  "virginia commonwealth": ["vcu"], "vcu": ["virginia commonwealth"],
  "central florida": ["ucf"], "ucf": ["central florida"],
  "nevada las vegas": ["unlv"], "unlv": ["nevada las vegas"],
  "texas el paso": ["utep"], "utep": ["texas el paso"],
  "texas san antonio": ["utsa"], "utsa": ["texas san antonio"],
  "pittsburgh": ["pitt"], "pitt": ["pittsburgh"],
  "massachusetts": ["umass"], "umass": ["massachusetts"],
  "california": ["cal"], "pennsylvania": ["penn"],
  "nc state": ["north carolina state"], "north carolina state": ["nc state"]
};

function teamHitsBlob(blob, teamName, teamAbbr, teamLoc = "") {
  const nFull = norm(teamName);
  const nLoc = norm(teamLoc);
  const ab = String(teamAbbr || "").toLowerCase();
  const parts = nFull.split(" ").filter(Boolean);
  const mascot = parts.length >= 2 ? parts[parts.length - 1] : "";
  const schoolOnly = parts.length >= 2 ? parts.slice(0, -1).join(" ") : nFull;
  const normBlob = ` ${blob} `;

  if (nFull && tokMatch(blob, nFull)) return true;
  if (nLoc && nLoc.length >= 4 && normBlob.includes(` ${nLoc} `)) return true;
  if (schoolOnly && schoolOnly.length >= 4 && normBlob.includes(` ${schoolOnly} `)) return true;
  if (mascot && mascot.length >= 5 && !["state", "tigers", "eagles", "bears", "lions", "hawks", "bulls", "wildcats", "bulldogs", "cougars", "panthers", "wolves", "rebels", "knights", "pirates", "trojans", "spartans", "cardinals", "falcons", "huskies", "raiders", "aggies", "rams", "hornets", "jaguars", "broncos", "bisons", "owls", "saints", "giants", "warriors", "vikings", "mustangs", "flames", "bruins", "pioneers", "colonels", "gaels", "bucs", "bobcats", "rockets", "blazers", "royals", "wolves", "monarchs", "sharks"].includes(mascot) && normBlob.includes(` ${mascot} `)) {
    return true;
  }
  if (ab && ab.length >= 3 && normBlob.includes(` ${ab} `)) return true;

  // Handle "st " <-> "saint " and common college abbreviations
  const stAlt = nLoc.replace(/\bst\b/g, "saint");
  if (stAlt && stAlt !== nLoc && normBlob.includes(` ${stAlt} `)) return true;
  const syns = COLLEGE_SYNONYMS[nLoc] || COLLEGE_SYNONYMS[schoolOnly] || [];
  for (const s of syns) {
    if (normBlob.includes(` ${s} `)) return true;
  }
  return false;
}

export function matchEventMarketToGame(pm, awayTeam, homeTeam, awayAbbr, homeAbbr, gameStartMs = 0, awayLoc = "", homeLoc = "") {
  if (gameStartMs && pm.startMs && Math.abs(pm.startMs - gameStartMs) > 18 * 3600000) return false;
  const blob = norm(`${pm.evTitleNorm} ${pm.o0N} ${pm.o1N} ${String(pm.slug || "").replace(/-/g, " ")} ${String(pm.evSlug || "").replace(/-/g, " ")}`);
  const hitA = teamHitsBlob(blob, awayTeam, awayAbbr, awayLoc);
  const hitH = teamHitsBlob(blob, homeTeam, homeAbbr, homeLoc);
  return hitA && hitH;
}

function extractMainLinesFromEvent(ev) {
  const es = ev?.eventState || ev?.metadata?.gameState || null;
  if (!es) return null;
  const sp = Number(es.mainSpreadLine);
  const tot = Number(es.mainTotalLine);
  return {
    mainSpread: isFinite(sp) && sp > 0 ? sp : null,
    mainTotal: isFinite(tot) && tot > 80 ? tot : null
  };
}

export async function fetchPolymarketLeague(leagueSlug, sportId, budget, todayGames = [], { maxHydrate = 16, includeProps = true } = {}) {
  if (isPolymarketMaintenance()) {
    return { ok: false, maintenance: true, markets: [], summary: "PM-US Weekly Maintenance (Thu 6–8 AM ET)" };
  }

  const bySlug = new Map();
  const matchedEvs = []; // { slug, startMs }
  const todayEventSlugs = new Set();
  const mainLinesByEvSlug = new Map();

  if (budget.take(1, 14) >= 1) {
    try {
      const r = await fetch(`${GW_BASE}/v2/leagues/${encodeURIComponent(leagueSlug)}/events?limit=200&active=true&closed=false`, {
        headers: { "Accept": "application/json", "User-Agent": "MentalModels/3.6" }
      });
      if (r.ok) {
        const evs = extractEventsList(await r.json());
        const nowMs = Date.now();
        for (const ev of evs) {
          const evStartMs = Date.parse(ev.startTime || ev.startDate || "") || 0;
          const evTitle = String(ev.title || ev.name || "");
          const evSlug = String(ev.slug || "");
          const ml = extractMainLinesFromEvent(ev);
          if (evSlug && ml) mainLinesByEvSlug.set(evSlug, ml);

          for (const m of (ev.markets || [])) {
            const rec = buildParsedRecord(m, ev, sportId, ml);
            if (rec && (includeProps || rec.kind !== "prop")) bySlug.set(rec.slug, rec);
          }

          if (evSlug && !todayEventSlugs.has(evSlug)) {
            const matchesToday = todayGames.length
              ? todayGames.some((g) => matchEventMarketToGame(
                  { evTitleNorm: norm(evTitle), o0N: "", o1N: "", slug: evSlug, evSlug, startMs: evStartMs },
                  g.awayTeam, g.homeTeam, g.awayAbbr, g.homeAbbr, g.startMs, g.awayLoc || "", g.homeLoc || ""
                ))
              : (evStartMs && evStartMs >= nowMs - 4 * 3600000 && evStartMs <= nowMs + 28 * 3600000);
            if (matchesToday) {
              todayEventSlugs.add(evSlug);
              matchedEvs.push({ slug: evSlug, startMs: evStartMs || 9e15 });
            }
          }
        }
      }
    } catch {}
  }

  // Prioritize earliest-starting games first so imminent games ALWAYS get full Spread/Total hydration first!
  matchedEvs.sort((a, b) => a.startMs - b.startMs);
  const slugList = matchedEvs.map((x) => x.slug).slice(0, maxHydrate);
  const hydGrant = Math.min(slugList.length, budget.remaining(6));
  let hydOk = 0;

  if (hydGrant > 0) {
    budget.take(hydGrant);
    const hResps = await Promise.allSettled(
      slugList.slice(0, hydGrant).map((sl) =>
        fetch(`${GW_BASE}/v1/events/slug/${encodeURIComponent(sl)}`, {
          headers: { "Accept": "application/json", "User-Agent": "MentalModels/3.6" }
        })
      )
    );
    for (const hr of hResps) {
      if (hr.status !== "fulfilled" || !hr.value.ok) continue;
      try {
        const j = await hr.value.json();
        const evObj = (j && j.event) ? j.event : j;
        if (!evObj) continue;
        hydOk++;
        const evSlug = String(evObj.slug || "");
        const ml = extractMainLinesFromEvent(evObj) || mainLinesByEvSlug.get(evSlug) || null;
        const allMkts = [];
        if (Array.isArray(evObj.markets)) allMkts.push(...evObj.markets);
        for (const grp of (evObj.groups || evObj.marketGroups || [])) {
          if (grp && Array.isArray(grp.markets)) allMkts.push(...grp.markets);
        }
        for (const m of allMkts) {
          const rec = buildParsedRecord(m, evObj, sportId, ml);
          if (!rec || (!includeProps && rec.kind === "prop")) continue;
          if (!bySlug.has(rec.slug) || rec.pxSrc === "inline_bbo" || rec.pxSrc === "side_quote") {
            bySlug.set(rec.slug, rec);
          }
        }
      } catch {}
    }
  }

  const all = Array.from(bySlug.values());
  const isTodayMarket = (m) => {
    if (m.evSlug && todayEventSlugs.has(m.evSlug)) return true;
    if (todayGames.length) {
      return todayGames.some((g) => matchEventMarketToGame(m, g.awayTeam, g.homeTeam, g.awayAbbr, g.homeAbbr, g.startMs, g.awayLoc || "", g.homeLoc || ""));
    }
    return true;
  };

  const todayList = all.filter((m) => isTodayMarket(m));
  const inlineCount = todayList.filter((m) => m.pxSrc === "inline_bbo" || m.pxSrc === "side_quote").length;

  const needBbo = todayList
    .filter((m) => m.pxSrc !== "inline_bbo" && m.pxSrc !== "side_quote")
    .sort((a, b) => {
      const rankKind = (k) => k === "ml" ? 1 : (k === "spread" ? 2 : (k === "total" ? 3 : 4));
      if (rankKind(a.kind) !== rankKind(b.kind)) return rankKind(a.kind) - rankKind(b.kind);
      return (b.liq || 0) - (a.liq || 0);
    });

  const maxBbo = Math.min(14, budget.remaining(2));
  const targets = needBbo.slice(0, maxBbo);
  let bboOk = 0;

  if (targets.length) {
    budget.take(targets.length);
    const bResps = await Promise.allSettled(
      targets.map((t) => fetch(`${GW_BASE}/v1/markets/${encodeURIComponent(t.slug)}/bbo`, {
        headers: { "Accept": "application/json", "User-Agent": "MentalModels/3.5" }
      }))
    );
    for (let i = 0; i < targets.length; i++) {
      const r = bResps[i];
      if (!r || r.status !== "fulfilled" || !r.value.ok) continue;
      try {
        const j = await r.value.json();
        const md = (j && j.marketData) ? j.marketData : j;
        if (!md) continue;
        const bid = parseUsPx(md.bestBid ?? md.bid);
        const ask = parseUsPx(md.bestAsk ?? md.bestOffer ?? md.offer);
        const t = targets[i];
        if (isFinite(bid) && isFinite(ask) && ask > 0.01 && bid > 0.01 && ask < 0.99 && bid < 0.99 && ask >= bid) {
          if (t.side0IsLong) { t.ask0 = r3(ask); t.ask1 = r3(1 - bid); }
          else { t.ask1 = r3(ask); t.ask0 = r3(1 - bid); }
          t.bid0 = r3(bid);
          t.bboSpread = r3(Math.max(0, ask - bid));
          t.pxSrc = "bbo";
          bboOk++;
        }
      } catch {}
    }
  }

  return {
    ok: true,
    maintenance: false,
    markets: todayList,
    summary: `${todayList.length} playable mkts (${hydOk} games · ${inlineCount} inline + ${bboOk} bbo)`
  };
}

export async function fetchPolymarketNba(budget, todayGames = []) {
  return fetchPolymarketLeague("nba", "NBA", budget, todayGames, { maxHydrate: 14, includeProps: true });
}

export async function fetchPolymarketMcbb(budget, todayGames = []) {
  return fetchPolymarketLeague("cbb", "MCBB", budget, todayGames, { maxHydrate: 22, includeProps: false });
}
