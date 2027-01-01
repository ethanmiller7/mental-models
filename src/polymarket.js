/**
 * src/polymarket.js - $0 CPU-Hardened Polymarket US Public Gateway Client (V3.3)
 * - Reads exact Polymarket US `bestBidQuote`/`bestAskQuote` & `marketSides[i].quote.value`.
 * - Enforces ironclad two-sided sum invariant [0.985, 1.20].
 * - Early-drops period/quarter/team-total/extreme-lottery markets BEFORE regex parsing to stay well under 10ms CPU!
 */

import { isPolymarketMaintenance, norm, playerMatch, r3, tokMatch } from "./math.js";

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

function isPeriodOrSubGameMarket(m, sport = "") {
  const sl = String(m.slug || "").toLowerCase();
  if (/-(1h|2h|1q|2q|3q|4q|1p|2p|3p|reg|3way|set1|set2|1stset)-/.test(sl)) return true;
  const smt = String(m.sportsMarketTypeV2 || m.sportsMarketType || "").toLowerCase();
  if (smt.includes("first_half") || smt.includes("second_half") || smt.includes("quarter") || smt.includes("period")
      || smt.includes("team_total") || smt.includes("race") || smt.includes("three_way") || smt.includes("3_way")
      || smt.includes("first_goal") || smt.includes("both_teams") || smt.includes("power_play") || smt.includes("powerplay")
      || smt.includes("shorthanded") || smt.includes("shutout") || smt.includes("hat_trick")
      || smt.includes("first_td") || smt.includes("last_td") || smt.includes("first_touchdown")
      || smt.includes("set_spread") || smt.includes("game_spread") || smt.includes("total_games") || smt.includes("total_sets")
      || smt.includes("first_set") || smt.includes("tiebreak")) {
    return true;
  }
  const q = `${m.question || ""} ${m.title || ""} ${m.groupItemTitle || ""} ${m.slug || ""}`.toLowerCase();
  if (/\b(1st half|2nd half|first half|second half|1h|2h|1st quarter|2nd quarter|3rd quarter|4th quarter|1q|2q|3q|4q|first quarter|1st period|2nd period|3rd period|first period|second period|third period|1p|2p|3p|regulation time|60 min|3-way|three-way|first goal|first to score|last goal|both teams to score|race to|odd\/even|team total|power\s*play|powerplay|pp\s+points?|pp\s+goals?|pp\s+assists?|short[- ]?handed|even\s+strength|hat\s+trick|shutout|empty\s+net|overtime\s+goal|shootout|winning\s+margin|exact\s+score|go\s+to\s+overtime|will\s+there\s+be\s+overtime)\b/.test(q)) {
    return true;
  }
  const sp = String(sport || "").toUpperCase();
  if (sp === "NFL") {
    if (/\b(1st\s+td|first\s+td|first\s+touchdown|last\s+td|last\s+touchdown|2\+\s*td|2\+\s*touchdown|multiple\s+td|passing\s+td|passing\s+touchdown|pass\s+td|interception|sacks?|tackles?|field\s+goal|kicking|longest\s+reception|longest\s+rush|longest\s+pass|completions?|pass\s+attempts?|rushing\s+attempts?|carries|rush\s*\+\s*rec|rushing\s*\+\s*receiving|defense\/special)\b/.test(q)) {
      return true;
    }
  }
  if (sp === "TENNIS") {
    if (/\b(set\s+spread|game\s+spread|games?\s+handicap|sets?\s+handicap|total\s+games?|total\s+sets?|first\s+set|1st\s+set|2nd\s+set|exact\s+sets?|to\s+win\s+a\s+set|tiebreak|tie[- ]?break|aces?|double\s+faults?)\b/.test(q)) {
      return true;
    }
  }
  return false;
}

function detectStatType(text, sport = "NBA") {
  const s = String(text || "").toLowerCase();
  const sp = String(sport || "NBA").toUpperCase();
  if (sp === "NHL") {
    // IMPORTANT: check "shots on goal" BEFORE "goal" so SOG never misclassifies as Goals!
    if (/\b(shots?\s+on\s+goal|sog|shots?)\b/.test(s)) return "SOG";
    if (/\b(saves?|goalie\s+saves?)\b/.test(s)) return "Saves";
    if (/\b(anytime\s+goal|score\s+a\s+goal|goals?)\b/.test(s)) return "Goals";
    if (/\b(assists?|asts?)\b/.test(s)) return "Assists";
    if (/\b(points?|pts)\b/.test(s)) return "Points";
    return "";
  }
  if (sp === "NFL") {
    if (/\b(passing\s+yards?|pass\s+yards?|pass\s+yds)\b/.test(s)) return "Pass Yds";
    if (/\b(rushing\s+yards?|rush\s+yards?|rush\s+yds)\b/.test(s)) return "Rush Yds";
    if (/\b(receiving\s+yards?|rec\s+yards?|rec\s+yds)\b/.test(s)) return "Rec Yds";
    if (/\b(receptions?|catches)\b/.test(s)) return "Receptions";
    if (/\b(anytime\s+td|anytime\s+touchdown|score\s+a\s+touchdown|to\s+score\s+a\s+td|1\+\s*touchdown|1\+\s*td)\b/.test(s)) return "Anytime TD";
    return "";
  }
  if (sp === "TENNIS" || sp === "MCBB" || sp === "CFB") return "";
  if (/\b(points?\s*\+\s*rebounds?\s*\+\s*assists?|pts\s*\+\s*reb\s*\+\s*ast|pra)\b/.test(s)) return "PRA";
  if (/\b(double[- ]?double)\b/.test(s)) return "DD";
  if (/\b(triple[- ]?double)\b/.test(s)) return "TD";
  if (/\b(three[- ]?pointers?|3[- ]?pointers?|3pm|threes made|3-pt|3pt)\b/.test(s)) return "3PM";
  if (/\b(rebounds?|rebs?)\b/.test(s)) return "REB";
  if (/\b(assists?|asts?)\b/.test(s)) return "AST";
  if (/\b(points?|pts)\b/.test(s)) return "PTS";
  return "";
}

function parsePlayerProp(m, evTitle, sport = "NBA", sInfo = null) {
  const q = String(m.question || m.title || m.groupItemTitle || "").trim();
  const stat = detectStatType(`${q} ${m.slug || ""}`, sport);
  if (!stat) return null;

  let player = "";
  let line = (m.line != null && m.line !== "" && isFinite(Number(m.line))) ? Number(m.line) : NaN;
  let isMilestone = false;

  if (m.playerName) player = String(m.playerName).trim();
  if (!player) {
    const p1 = q.match(/^([A-Z][a-zA-Z.'-]+(?:\s+[A-Za-z][a-zA-Z.'-]+){1,2}?)\s*(?::|-|\s+(?:over|under|to\s+record|to\s+score|to\s+have|to\s+make|anytime)\b|\s+\d)/i);
    if (p1) player = p1[1].trim();
  }
  if (!player) {
    const p2 = q.match(/will\s+([A-Z][a-zA-Z.'-]+(?:\s+[A-Z][a-zA-Z.'-]+){1,2})\s+(?:score|record|have|get|make|hit)/i);
    if (p2) player = p2[1].trim();
  }

  if (!isFinite(line)) {
    const sideBlob = sInfo ? `${sInfo.o0 || ""} ${sInfo.o1 || ""}` : "";
    const lm = q.match(/(\d+(?:\.\d+)?)\+?\s*(?:points?\s*\+\s*rebounds?\s*\+\s*assists?|passing\s+yards?|pass\s+yards?|pass\s+yds|rushing\s+yards?|rush\s+yards?|rush\s+yds|receiving\s+yards?|rec\s+yards?|rec\s+yds|receptions?|catches|shots?\s+on\s+goal|sog|shots?|saves?|goals?|points?|pts|rebounds?|rebs?|assists?|asts?|threes?|3pm|three|pra)/i)
      || q.match(/(?:over|under|o\/u|at least)\s+(\d+(?:\.\d+)?)/i)
      || sideBlob.match(/(?:over|under)\s+(\d+(?:\.\d+)?)/i)
      || sideBlob.match(/\b(\d+(?:\.\d+)?)\+/);
    if (lm) line = Number(lm[1]);
  }

  // Anytime Goal Scorer / 1+ Goal without an explicit number -> line = 0.5 (wholeTarget = 1)
  if (!isFinite(line) && sport === "NHL" && (stat === "Goals" || stat === "Assists" || stat === "Points")) {
    if (/\b(anytime|score a goal|record a point|record an assist)\b/i.test(q)) {
      line = 0.5;
      isMilestone = true;
    }
  }
  if (!isFinite(line) && sport === "NFL" && stat === "Anytime TD") {
    line = 0.5;
    isMilestone = true;
  }

  // On Polymarket US, EVERY integer discrete count prop (2 3PM, 10 PTS, 3 SOG, 25 Saves, 1 Goal)
  // is an "N+" contract (Over/Yes hits on >= N, Under/No hits on <= N-1). Normalize N -> N - 0.5!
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
      o0TeamName: String(s0.team?.name || s0.team?.alias || "").trim(),
      o1TeamName: String(s1.team?.name || s1.team?.alias || "").trim(),
      o0Abbr: String(s0.team?.displayAbbreviation || s0.team?.abbreviation || "").trim().toLowerCase(),
      o1Abbr: String(s1.team?.displayAbbreviation || s1.team?.abbreviation || "").trim().toLowerCase(),
      o0Ordering: String(s0.team?.ordering || "").trim().toLowerCase(),
      o1Ordering: String(s1.team?.ordering || "").trim().toLowerCase(),
      q0, q1,
      side0IsLong: is0Long || !is1Long
    };
  }
  const outs = parseJsonArr(m.outcomes);
  return {
    o0: String(outs[0] || "Yes").trim(),
    o1: String(outs[1] || "No").trim(),
    o0TeamName: "", o1TeamName: "", o0Abbr: "", o1Abbr: "", o0Ordering: "", o1Ordering: "",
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

function parseTotalFromMarket(m, sInfo, sport = "NBA") {
  const sp = String(sport || "NBA").toUpperCase();
  const minTot = sp === "NHL" ? 3.5 : ((sp === "NFL" || sp === "CFB") ? 24 : 80);
  const maxTot = sp === "NHL" ? 12.5 : ((sp === "NFL" || sp === "CFB") ? 95 : 290);

  if (m.line != null && m.line !== "" && isFinite(Number(m.line))) {
    const v = Number(m.line);
    if (v >= minTot && v <= maxTot) return v;
  }
  const blob = `${m.question || ""} ${m.title || ""} ${m.groupItemTitle || ""} ${sInfo.o0} ${sInfo.o1}`;
  const tm = blob.match(/(?:o\/u|over\/under|total|over|under)\s*:?\s*(\d{1,3}(?:\.\d+)?)/i);
  if (tm) {
    const v = Number(tm[1]);
    if (v >= minTot && v <= maxTot) return v;
  }
  const sl = String(m.slug || "");
  const m2 = sl.match(/-(\d{1,3})pt(\d+)$/i);
  if (m2) {
    const v = Number(`${m2[1]}.${m2[2]}`);
    if (v >= minTot && v <= maxTot) return v;
  }
  return null;
}

function classifyMarketKind(m, sInfo, sport = "NBA") {
  const smt = String(m.sportsMarketTypeV2 || m.sportsMarketType || m.marketType || "").toLowerCase();
  const sl = String(m.slug || "").toLowerCase();
  const q = String(m.question || m.title || m.groupItemTitle || "").toLowerCase();
  // Check totals/spreads BEFORE NHL "goals" prop keyword so "Total Goals O/U 6.5" isn't confused with a player prop!
  if (smt.includes("total") || /\b(over\/under|o\/u|total points|total goals)\b/.test(q) || (/^over\b/i.test(sInfo.o0) && /^under\b/i.test(sInfo.o1) && !smt.includes("prop") && !smt.includes("stat") && !sl.includes("astatc"))) {
    if (!smt.includes("prop") && !smt.includes("stat") && !sl.includes("astatc") && !m.playerName) return "total";
  }
  if (smt.includes("spread") || smt.includes("puck") || sl.includes("-pos-") || sl.includes("-neg-") || /\b(spread|puck line)\b/.test(q)) return "spread";
  if (smt.includes("prop") || smt.includes("stat") || sl.includes("astatc") || m.playerName || detectStatType(q, sport)) return "prop";
  return "ml";
}

function buildParsedRecord(m, ev, sport, mainLines = null) {
  if (!m || m.closed === true) return null;
  if (isPeriodOrSubGameMarket(m, sport)) return null;
  const slug = String(m.slug || m.marketSlug || "").trim();
  if (!slug) return null;

  const sInfo = extractMarketSides(m);
  const kind = classifyMarketKind(m, sInfo, sport);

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
    o0TeamN: norm(sInfo.o0TeamName), o1TeamN: norm(sInfo.o1TeamName),
    o0Abbr: sInfo.o0Abbr, o1Abbr: sInfo.o1Abbr,
    o0Ordering: sInfo.o0Ordering, o1Ordering: sInfo.o1Ordering,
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
    const tot = parseTotalFromMarket(m, sInfo, sport);
    if (!tot) return null;
    const is0Over = /^over\b/i.test(sInfo.o0) || !/^under\b/i.test(sInfo.o0);
    return { ...base, totalLine: tot, is0Over };
  }
  if (kind === "prop") {
    const pr = parsePlayerProp(m, evTitle, sport, sInfo);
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
  "nc state": ["north carolina state"], "north carolina state": ["nc state"],
  "miami": ["miami fl"], "miami fl": ["miami"],
  "miami oh": ["miami ohio"], "miami ohio": ["miami oh"],
  "st johns": ["saint johns"], "saint johns": ["st johns"],
  "st marys": ["saint marys"], "saint marys": ["st marys"],
  "st bonaventure": ["saint bonaventure"], "saint bonaventure": ["st bonaventure"],
  "st josephs": ["saint josephs"], "saint josephs": ["st josephs"],
  "st louis": ["saint louis"], "saint louis": ["st louis"],
  "utah mammoth": ["utah hockey club", "utah"], "utah hockey club": ["utah mammoth", "utah"],
  "east carolina": ["ecu"], "ecu": ["east carolina"],
  "south carolina": ["s carolina"], "oklahoma state": ["oklahoma st", "ok state"],
  "louisiana tech": ["la tech"], "la tech": ["louisiana tech"],
  "north dakota state": ["ndsu", "north dakota st"], "ndsu": ["north dakota state"],
  "florida state": ["fsu"], "fsu": ["florida state"],
  "penn state": ["psu"], "iowa state": ["isu"]
};

const QUALIFIER_TOKENS = new Set(["state", "tech", "christian", "central", "northern", "southern", "eastern", "western", "international", "atlantic", "pacific", "am", "ohio", "oh", "mount", "st", "saint"]);

function expandSchoolAliases(teamName, teamLoc = "", teamAbbr = "") {
  const out = new Set();
  const nFull = norm(teamName);
  const nLoc = norm(teamLoc);
  const ab = norm(teamAbbr);
  if (nFull) out.add(nFull);
  if (nLoc) out.add(nLoc);
  const parts = nFull.split(" ").filter(Boolean);
  if (parts.length >= 2) {
    out.add(parts.slice(0, -1).join(" ")); // Drop last mascot word
  }
  if (ab && ab.length >= 2) out.add(ab);

  for (const base of Array.from(out)) {
    const stAlt = base.replace(/\bst\b/g, "saint");
    if (stAlt !== base) out.add(stAlt);
    const sAlt = base.replace(/\bsaint\b/g, "st");
    if (sAlt !== base) out.add(sAlt);
    for (const syn of (COLLEGE_SYNONYMS[base] || [])) out.add(syn);
  }
  return Array.from(out).filter(Boolean);
}

/**
 * Scores how cleanly a single Polymarket team label/side matches an ESPN team (0 = no match, 100 = exact).
 * Strictly blocks qualifier collisions like "Michigan" vs "Michigan State" or "Georgia" vs "Georgia Tech"!
 */
const PRO_ABBR_NORM = {
  no: "nop", nop: "nop", gs: "gsw", gsw: "gsw", ny: "nyk", nyk: "nyk",
  sa: "sas", sas: "sas", utah: "uta", uta: "uta", wsh: "was", was: "was",
  pho: "phx", phx: "phx", brk: "bkn", bkn: "bkn",
  la: "la", lak: "lak", lar: "lar", jac: "jax", jax: "jax", lvr: "lv", lv: "lv", nj: "njd", njd: "njd", sj: "sjs", sjs: "sjs",
  tb: "tbl", tbl: "tbl", mon: "mtl", mtl: "mtl", clb: "cbj", cbj: "cbj",
  veg: "vgk", vgk: "vgk", cal: "cgy", cgy: "cgy", nas: "nsh", nsh: "nsh", win: "wpg", wpg: "wpg"
};
function canonProAb(a) {
  const s = norm(a);
  return PRO_ABBR_NORM[s] || s;
}

function scoreSingleTeamMatch(pmLabel, pmAbbr, teamName, teamLoc = "", teamAbbr = "") {
  const cand = norm(pmLabel).replace(/\s*[+-]\d+(?:\.\d+)?$/, "").replace(/\bmiami\s+fl\b/g, "miami").trim();
  const candAb = canonProAb(pmAbbr);
  const espnFull = norm(teamName);
  const espnLoc = norm(teamLoc);
  const espnAb = canonProAb(teamAbbr);
  if (!cand && !candAb) return 0;

  // 1) Exact full name match
  if (cand && espnFull && cand === espnFull) return 100;

  // 2) Exact school/alias match (e.g., "uconn" == "uconn", "michigan state" == "michigan state")
  const aliases = expandSchoolAliases(teamName, teamLoc, teamAbbr);
  for (const al of aliases) {
    if (cand === al) return 90;
  }

  // 3) Check college qualifier conflict! If one string contains "state"/"tech"/"ohio"/"mount" and the other doesn't -> REJECT!
  if (cand && espnLoc) {
    const cToks = new Set(cand.split(" "));
    const eToks = new Set(espnFull.split(" "));
    for (const q of QUALIFIER_TOKENS) {
      if (q === "st" || q === "saint") continue;
      if (cToks.has(q) !== eToks.has(q)) return 0;
    }
  }

  // 4) Handle Polymarket "<ABBR> <Mascot>" format (e.g., "ORL Magic", "NO Pelicans", "LAL Lakers", "PHI 76ers", "POR Trail Blazers")
  if (cand && espnFull) {
    const cParts = cand.split(" ").filter(Boolean);
    const eParts = espnFull.split(" ").filter(Boolean);
    const cLast = cParts[cParts.length - 1] || "";
    const eLast = eParts[eParts.length - 1] || "";
    const cFirstAb = cParts.length >= 2 ? canonProAb(cParts[0]) : "";
    if (cFirstAb && espnAb && cFirstAb === espnAb && cLast && cLast === eLast) return 92;
    // Also match when dropping leading 2-3 char abbr leaves exact mascot inside espnFull (e.g., "por blazers" / "no pelicans")
    if (cParts.length >= 2 && cParts[0].length <= 3 && !espnLoc) {
      const rest = cParts.slice(1).join(" ");
      if (rest.length >= 4 && tokMatch(rest, espnFull)) return 85;
    }
  }

  // 5) All tokens of cand appear in espnFull (e.g., "Pelicans" inside "New Orleans Pelicans", "Tar Heels" inside "North Carolina Tar Heels")
  if (cand && cand.length >= 4 && tokMatch(cand, espnFull)) return 75;
  for (const al of aliases) {
    if (al.length >= 4 && cand && tokMatch(cand, al)) return 70;
  }

  // 6) Exact abbreviation match
  if (candAb && espnAb && candAb === espnAb) return 65;
  if (cand && espnAb && canonProAb(cand) === espnAb) return 60;

  return 0;
}

/**
 * Collision-free game matcher: splits Polymarket event title / sides into 2 distinct teams
 * and verifies they map 1-to-1 to (awayTeam, homeTeam) — prevents "Michigan" matching "Michigan State"!
 */
export function matchEventMarketToGame(pm, awayTeam, homeTeam, awayAbbr, homeAbbr, gameStartMs = 0, awayLoc = "", homeLoc = "") {
  if (gameStartMs && pm.startMs && Math.abs(pm.startMs - gameStartMs) > 18 * 3600000) return false;

  // Prefer matching against explicit two-sided team names when available
  const sideA = pm.o0TeamN || pm.o0N || "";
  const sideB = pm.o1TeamN || pm.o1N || "";
  const isTwoTeamSides = sideA && sideB && !/^(over|under|yes|no)\b/i.test(sideA) && !/^(over|under|yes|no)\b/i.test(sideB);

  let left = "", right = "", leftAb = "", rightAb = "";
  if (isTwoTeamSides) {
    left = sideA; right = sideB;
    leftAb = pm.o0Abbr || ""; rightAb = pm.o1Abbr || "";
  } else {
    const rawTitle = String(pm.evTitle || "").trim();
    const parts = rawTitle.split(/\s+(?:vs\.?|at|@)\s+/i);
    if (parts.length >= 2) {
      left = parts[0]; right = parts[1];
    }
  }

  if (left && right) {
    const sLA = scoreSingleTeamMatch(left, leftAb, awayTeam, awayLoc, awayAbbr);
    const sRH = scoreSingleTeamMatch(right, rightAb, homeTeam, homeLoc, homeAbbr);
    const sLH = scoreSingleTeamMatch(left, leftAb, homeTeam, homeLoc, homeAbbr);
    const sRA = scoreSingleTeamMatch(right, rightAb, awayTeam, awayLoc, awayAbbr);
    if ((sLA >= 60 && sRH >= 60) || (sLH >= 60 && sRA >= 60)) return true;
    return false;
  }

  // Fallback only if title couldn't be split
  const blob = norm(`${pm.evTitleNorm} ${String(pm.evSlug || "").replace(/-/g, " ")}`);
  const hitA = scoreSingleTeamMatch(blob, "", awayTeam, awayLoc, awayAbbr) >= 70;
  const hitH = scoreSingleTeamMatch(blob, "", homeTeam, homeLoc, homeAbbr) >= 70;
  return hitA && hitH;
}

/**
 * Unambiguous Home/Away side resolver for Moneyline & Spread markets.
 * Returns:
 *   true  -> Side 0 is Home (Side 1 is Away)
 *   false -> Side 0 is Away (Side 1 is Home)
 *   null  -> Ambiguous / unmatched (CALLER MUST REJECT MARKET — NEVER SILENTLY FLIP!)
 */
export function resolveSideIsHome(pm, homeTeam, awayTeam, { homeLoc = "", awayLoc = "", homeAbbr = "", awayAbbr = "", side0Override = "", side1Override = "" } = {}) {
  const c0List = [pm.o0TeamN, pm.o0N, side0Override].filter(Boolean);
  const c1List = [pm.o1TeamN, pm.o1N, side1Override].filter(Boolean);
  const ab0 = pm.o0Abbr || "";
  const ab1 = pm.o1Abbr || "";

  const bestScore = (labels, ab, team, loc, tAb) => {
    let best = scoreSingleTeamMatch("", ab, team, loc, tAb);
    for (const lbl of labels) {
      const sc = scoreSingleTeamMatch(lbl, ab, team, loc, tAb);
      if (sc > best) best = sc;
    }
    return best;
  };

  const score0Home = bestScore(c0List, ab0, homeTeam, homeLoc, homeAbbr) + bestScore(c1List, ab1, awayTeam, awayLoc, awayAbbr);
  const score0Away = bestScore(c0List, ab0, awayTeam, awayLoc, awayAbbr) + bestScore(c1List, ab1, homeTeam, homeLoc, homeAbbr);

  // Add slight tie-breaker bonus if Polymarket's official team.ordering metadata agrees
  const bonus0Home = (pm.o0Ordering === "home" && pm.o1Ordering === "away") ? 15 : 0;
  const bonus0Away = (pm.o0Ordering === "away" && pm.o1Ordering === "home") ? 15 : 0;

  const tot0Home = score0Home + bonus0Home;
  const tot0Away = score0Away + bonus0Away;

  if (tot0Home >= 120 && tot0Home > tot0Away + 20) return true;
  if (tot0Away >= 120 && tot0Away > tot0Home + 20) return false;
  return null;
}

function extractMainLinesFromEvent(ev) {
  const es = ev?.eventState || ev?.metadata?.gameState || null;
  if (!es) return null;
  const sp = Number(es.mainSpreadLine);
  const tot = Number(es.mainTotalLine);
  return {
    mainSpread: isFinite(sp) && sp > 0 ? sp : null,
    mainTotal: isFinite(tot) && tot > 3.0 ? tot : null
  };
}


/**
 * Strictly caps concurrent outgoing fetches to <= 6 to respect Cloudflare Workers'
 * 6-simultaneous-connection limit and prevent socket queuing / CPU spikes!
 */
async function mapWithConcurrency(items, concurrency, fn) {
  const list = Array.isArray(items) ? items : [];
  if (!list.length) return [];
  const results = new Array(list.length);
  const limit = Math.max(1, Math.min(concurrency, list.length));
  let cursor = 0;
  const worker = async () => {
    while (true) {
      const idx = cursor++;
      if (idx >= list.length) break;
      try {
        results[idx] = { status: "fulfilled", value: await fn(list[idx], idx) };
      } catch (reason) {
        results[idx] = { status: "rejected", reason };
      }
    }
  };
  await Promise.all(Array.from({ length: limit }, () => worker()));
  return results;
}

export async function fetchPolymarketLeague(leagueSlug, sportId, budget, todayGames = [], { maxHydrate = 16, includeProps = true, customMatcher = null } = {}) {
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
            const tArr = Array.isArray(ev.teams) ? ev.teams : [];
            const evProbe = {
              evTitle,
              evTitleNorm: norm(evTitle),
              o0N: norm(tArr[0]?.safeName || tArr[0]?.name || ""),
              o1N: norm(tArr[1]?.safeName || tArr[1]?.name || ""),
              o0TeamN: norm(tArr[0]?.name || tArr[0]?.alias || ""),
              o1TeamN: norm(tArr[1]?.name || tArr[1]?.alias || ""),
              o0Abbr: String(tArr[0]?.displayAbbreviation || tArr[0]?.abbreviation || "").toLowerCase(),
              o1Abbr: String(tArr[1]?.displayAbbreviation || tArr[1]?.abbreviation || "").toLowerCase(),
              slug: evSlug,
              evSlug,
              startMs: evStartMs
            };
            const matchesToday = todayGames.length
              ? todayGames.some((g) => matchEventMarketToGame(
                  evProbe,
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

  // Prioritize imminent pre-game matchups (starting inside T-90m first, then soonest pre-game tip!)
  // Guarantees huge 140+ game MCBB Saturday slates ALWAYS hydrate every game approaching its lock window!
  const nowHydMs = Date.now();
  matchedEvs.sort((a, b) => {
    const aLive = a.startMs > 0 && a.startMs < nowHydMs ? 1 : 0;
    const bLive = b.startMs > 0 && b.startMs < nowHydMs ? 1 : 0;
    if (aLive !== bLive) return aLive - bLive;
    const aImm = (a.startMs >= nowHydMs && (a.startMs - nowHydMs) <= 90 * 60000) ? 0 : 1;
    const bImm = (b.startMs >= nowHydMs && (b.startMs - nowHydMs) <= 90 * 60000) ? 0 : 1;
    if (aImm !== bImm) return aImm - bImm;
    return a.startMs - b.startMs;
  });
  const slugList = matchedEvs.map((x) => x.slug).slice(0, maxHydrate);
  const hydGrant = Math.min(slugList.length, budget.remaining(6));
  let hydOk = 0;

  if (hydGrant > 0) {
    budget.take(hydGrant);
    const hResps = await mapWithConcurrency(slugList.slice(0, hydGrant), 6, (sl) =>
      fetch(`${GW_BASE}/v1/events/slug/${encodeURIComponent(sl)}`, {
        headers: { "Accept": "application/json", "User-Agent": "MentalModels/4.7" }
      })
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
    if (typeof customMatcher === "function") return Boolean(customMatcher(m));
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
    const bResps = await mapWithConcurrency(targets, 6, (t) =>
      fetch(`${GW_BASE}/v1/markets/${encodeURIComponent(t.slug)}/bbo`, {
        headers: { "Accept": "application/json", "User-Agent": "MentalModels/4.7" }
      })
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
  return fetchPolymarketLeague("cbb", "MCBB", budget, todayGames, { maxHydrate: 26, includeProps: false });
}

export async function fetchPolymarketNhl(budget, todayGames = []) {
  return fetchPolymarketLeague("nhl", "NHL", budget, todayGames, { maxHydrate: 16, includeProps: true });
}

export async function fetchPolymarketCfb(budget, todayGames = []) {
  return fetchPolymarketLeague("cfb", "CFB", budget, todayGames, { maxHydrate: 14, includeProps: false });
}

function splitEventTitleTeams(evTitle) {
  const cleaned = String(evTitle || "").replace(/^[^:]{2,40}:\s*/, "").trim();
  const m = cleaned.match(/^(.+?)\s+(?:vs\.?|v\.?|at|@)\s+(.+?)(?:\s*[-–|:(].*)?$/i);
  if (!m) return null;
  const a = m[1].trim(), b = m[2].trim();
  return (a && b) ? [a, b] : null;
}

function scoreTennisPlayer(pmLabel, espnName) {
  const a = norm(String(pmLabel || "").replace(/-/g, " "));
  const b = norm(String(espnName || "").replace(/-/g, " "));
  if (!a || !b) return 0;
  if (a === b) return 100;
  if (playerMatch(a, b)) return 90;
  const ta = a.split(" ").filter(Boolean);
  const tb = b.split(" ").filter(Boolean);
  if (ta.length >= 1 && tb.length >= 2) {
    const tailB = tb.slice(1).join(" ");
    if (a === tailB || a === tb[tb.length - 1]) return 72;
  }
  if (tb.length >= 1 && ta.length >= 2) {
    const tailA = ta.slice(1).join(" ");
    if (b === tailA || b === ta[ta.length - 1]) return 72;
  }
  return 0;
}

export function matchTennisMarketToMatch(pm, pAway, pHome, startMs = 0) {
  if (startMs && pm.startMs && Math.abs(pm.startMs - startMs) > 30 * 3600000) return false;
  let left = pm.o0TeamN || pm.o0N || "";
  let right = pm.o1TeamN || pm.o1N || "";
  if (!left || !right || /^yes$|^no$|^over\b|^under\b/.test(left)) {
    const split = splitEventTitleTeams(pm.evTitle || "");
    if (split) { left = split[0]; right = split[1]; }
  }
  if (!left || !right) return false;
  const s1 = scoreTennisPlayer(left, pAway) + scoreTennisPlayer(right, pHome);
  const s2 = scoreTennisPlayer(left, pHome) + scoreTennisPlayer(right, pAway);
  return Math.max(s1, s2) >= 140;
}

export function resolveTennisSideIsHome(pm, pHome, pAway) {
  const c0 = pm.o0TeamN || pm.o0N || "";
  const c1 = pm.o1TeamN || pm.o1N || "";
  const sc0Home = scoreTennisPlayer(c0, pHome) + scoreTennisPlayer(c1, pAway);
  const sc0Away = scoreTennisPlayer(c0, pAway) + scoreTennisPlayer(c1, pHome);
  if (sc0Home >= 140 && sc0Home > sc0Away + 20) return true;
  if (sc0Away >= 140 && sc0Away > sc0Home + 20) return false;
  return null;
}

export async function fetchPolymarketNfl(budget, todayGames = []) {
  return fetchPolymarketLeague("nfl", "NFL", budget, todayGames, { maxHydrate: 16, includeProps: true });
}

export async function fetchPolymarketTennis(budget, todayMatches = []) {
  if (isPolymarketMaintenance()) {
    return { ok: false, maintenance: true, markets: [], summary: "PM-US Weekly Maintenance (Thu 6–8 AM ET)" };
  }
  const atpMatches = todayMatches.filter((m) => m.tour === "ATP");
  const wtaMatches = todayMatches.filter((m) => m.tour === "WTA");

  const runTour = async (slug, list) => {
    if (!list.length) return { markets: [], summary: `0 ${slug.toUpperCase()}` };
    const r = await fetchPolymarketLeague(slug, "TENNIS", budget, [], {
      maxHydrate: 0,
      includeProps: false,
      customMatcher: (m) => m.kind === "ml" && list.some((g) => matchTennisMarketToMatch(m, g.awayTeam, g.homeTeam, g.startMs))
    });
    const mlOnly = r.markets || [];
    return { markets: mlOnly, summary: `${mlOnly.length} ${slug.toUpperCase()} ML` };
  };

  const [atpRes, wtaRes] = await Promise.all([
    runTour("atp", atpMatches),
    runTour("wta", wtaMatches)
  ]);

  const combined = [...atpRes.markets, ...wtaRes.markets];
  return {
    ok: true,
    maintenance: false,
    markets: combined,
    summary: `${combined.length} ML mkts (${atpRes.summary} · ${wtaRes.summary})`
  };
}
