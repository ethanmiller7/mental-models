/**
 * src/polymarket.js - Audited Zero-Key Polymarket US Public Gateway Client (v3.2)
 * Upgrades:
 *  - Hydrates each of today's matched NBA games directly via /v1/events/slug/{slug}
 *    so full Spreads, Totals, and Player Props are never crowded out by other leagues.
 *  - Fixes spread sign alignment when side0IsLong === false.
 *  - Enforces 18-hour start-time guard so back-to-back rematches never cross-wire.
 *  - Parses PTS, REB, AST, 3PM, PRA, DD, TD props and filters out 1Q/1H/team-total noise cleanly.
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
  const blob = `${m.slug || ""} ${m.sportsMarketTypeV2 || ""} ${m.sportsMarketType || ""} ${m.question || ""} ${m.title || ""} ${m.groupItemTitle || ""}`.toLowerCase();
  if (/\b(1st half|2nd half|first half|second half|1h|2h|1st quarter|2nd quarter|3rd quarter|4th quarter|1q|2q|3q|4q|first quarter|race to|odd\/even|team total)\b/.test(blob)) {
    return true;
  }
  if (/-(1h|2h|1q|2q|3q|4q)-/.test(String(m.slug || "").toLowerCase())) return true;
  return false;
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
  let line = (m.line != null && isFinite(Number(m.line))) ? Number(m.line) : NaN;

  if (m.playerName) player = String(m.playerName).trim();
  if (!player) {
    const p1 = q.match(/^([A-Z][a-zA-Z.'-]+(?:\s+[A-Z][a-zA-Z.'-]+){1,2})\s*(?::|-|\s+over|\s+under|\s+to\s+record|\s+to\s+score|\s+\d)/);
    if (p1) player = p1[1].trim();
  }
  if (!player) {
    const p2 = q.match(/will\s+([A-Z][a-zA-Z.'-]+(?:\s+[A-Z][a-zA-Z.'-]+){1,2})\s+(?:score|record|have|get|make|hit)/i);
    if (p2) player = p2[1].trim();
  }

  if (!isFinite(line)) {
    const lm = q.match(/(\d+(?:\.\d+)?)\+?\s*(?:points?\s*\+\s*rebounds?\s*\+\s*assists?|points?|pts|rebounds?|rebs?|assists?|asts?|threes?|3pm|three|pra)/i)
      || q.match(/(?:over|under|o\/u)\s+(\d+(?:\.\d+)?)/i);
    if (lm) {
      line = Number(lm[1]);
      if (q.includes(`${lm[1]}+`) && Number.isInteger(line)) line = line - 0.5;
    }
  }

  if (!player) return null;
  if ((stat === "DD" || stat === "TD") && !isFinite(line)) line = 0.5;
  if (!isFinite(line) || line <= 0) return null;

  return { player, playerNorm: norm(player), stat, line, evTitle: evTitle || "" };
}

function extractMarketSides(m) {
  const sides = Array.isArray(m.marketSides) ? m.marketSides : [];
  if (sides.length >= 2) {
    const s0 = sides[0], s1 = sides[1];
    const p0 = parseUsPx(s0.price ?? s0.ask ?? s0.offer ?? s0.currentPx);
    const p1 = parseUsPx(s1.price ?? s1.ask ?? s1.offer ?? s1.currentPx);
    const is0Long = s0.long === true || String(s0.side || "").toUpperCase() === "LONG";
    const is1Long = s1.long === true || String(s1.side || "").toUpperCase() === "LONG";
    return {
      o0: String(s0.description || s0.name || s0.label || s0.team?.name || "").trim(),
      o1: String(s1.description || s1.name || s1.label || s1.team?.name || "").trim(),
      p0, p1,
      side0IsLong: is0Long || !is1Long
    };
  }
  const outs = parseJsonArr(m.outcomes);
  const pxs = parseJsonArr(m.outcomePrices);
  return {
    o0: String(outs[0] || "Yes").trim(),
    o1: String(outs[1] || "No").trim(),
    p0: parseUsPx(pxs[0] ?? m.bestAsk ?? m.currentPx),
    p1: parseUsPx(pxs[1] ?? (isFinite(parseUsPx(m.bestBid)) ? (1 - parseUsPx(m.bestBid)) : NaN)),
    side0IsLong: true
  };
}

function parseSpreadFromMarket(m, sInfo) {
  const q = String(m.question || m.title || m.groupItemTitle || "");
  const m0 = sInfo.o0.match(/([+-]\d+(?:\.\d+)?)/);
  const m1 = sInfo.o1.match(/([+-]\d+(?:\.\d+)?)/);
  if (m0 && m1 && Math.abs(Number(m0[1]) + Number(m1[1])) < 0.05) {
    return {
      team0: norm(sInfo.o0.replace(m0[0], "")),
      line0: Number(m0[1]),
      team1: norm(sInfo.o1.replace(m1[0], "")),
      line1: Number(m1[1])
    };
  }

  let mag = (m.line != null && isFinite(Number(m.line)) && Number(m.line) !== 0) ? Number(m.line) : NaN;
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

  // Correctly assign `mag` to the LONG side (fixes sign inversion when side0IsLong === false)
  if (sInfo.side0IsLong) {
    return { team0: t0, line0: mag, team1: t1, line1: -mag };
  }
  return { team0: t0, line0: -mag, team1: t1, line1: mag };
}

function parseTotalFromMarket(m, sInfo) {
  if (m.line != null && isFinite(Number(m.line)) && Number(m.line) > 80) return Number(m.line);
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

function buildParsedRecord(m, ev, sport) {
  if (!m || m.closed === true) return null;
  if (isPeriodOrSubGameMarket(m)) return null;
  const slug = String(m.slug || m.marketSlug || "").trim();
  if (!slug) return null;
  const sInfo = extractMarketSides(m);
  const kind = classifyMarketKind(m, sInfo);
  const evTitle = String((ev && (ev.title || ev.name)) || m.eventTitle || m.title || m.question || "").trim();
  const startMs = Date.parse(m.gameStartTime || (ev && (ev.startTime || ev.startDate)) || m.startDate || "") || 0;

  let ask0 = sInfo.p0, ask1 = sInfo.p1;
  const bAsk = parseUsPx(m.bestAsk ?? m.bestOffer);
  const bBid = parseUsPx(m.bestBid);
  let bboSpread = null;
  if (isFinite(bAsk) && isFinite(bBid) && bAsk > 0.01 && bBid > 0.01 && bAsk < 0.99 && bBid < 0.99) {
    if (sInfo.side0IsLong) { ask0 = bAsk; ask1 = r3(1 - bBid); }
    else { ask1 = bAsk; ask0 = r3(1 - bBid); }
    bboSpread = r3(Math.max(0, bAsk - bBid));
  }

  const base = {
    slug,
    sport,
    kind,
    evSlug: String((ev && ev.slug) || m.eventSlug || ""),
    evTitle,
    evTitleNorm: norm(evTitle),
    startMs,
    o0: sInfo.o0,
    o1: sInfo.o1,
    o0N: norm(sInfo.o0),
    o1N: norm(sInfo.o1),
    side0IsLong: sInfo.side0IsLong,
    ask0: isFinite(ask0) && ask0 > 0.01 && ask0 < 0.99 ? r3(ask0) : NaN,
    ask1: isFinite(ask1) && ask1 > 0.01 && ask1 < 0.99 ? r3(ask1) : NaN,
    bid0: isFinite(bBid) ? r3(bBid) : null,
    bboSpread,
    liq: Number(m.liquidity || m.volume || 0),
    pxSrc: bboSpread != null ? "inline_bbo" : "market"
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

/**
 * Matches a Polymarket market/event to an ESPN game with an 18-hour start-time guard
 * so back-to-back rematches within 48 hours never cross-wire.
 */
export function matchEventMarketToGame(pm, awayTeam, homeTeam, awayAbbr, homeAbbr, gameStartMs = 0) {
  if (gameStartMs && pm.startMs && Math.abs(pm.startMs - gameStartMs) > 18 * 3600000) {
    return false;
  }
  const aN = norm(awayTeam), hN = norm(homeTeam);
  const aShort = aN.split(" ").pop(), hShort = hN.split(" ").pop();
  const blob = `${pm.evTitleNorm} ${pm.o0N} ${pm.o1N} ${String(pm.slug || "").replace(/-/g, " ")} ${String(pm.evSlug || "").replace(/-/g, " ")}`;
  const hitA = tokMatch(blob, aN) || (aShort && aShort.length >= 4 && blob.includes(aShort)) || (awayAbbr && blob.includes(` ${awayAbbr.toLowerCase()} `));
  const hitH = tokMatch(blob, hN) || (hShort && hShort.length >= 4 && blob.includes(hShort)) || (homeAbbr && blob.includes(` ${homeAbbr.toLowerCase()} `));
  return hitA && hitH;
}

/**
 * Fetches live NBA game lines & player props from Polymarket US Public Gateway.
 * Uses todayGames[] from ESPN to hydrate ONLY today's exact event slugs via /v1/events/slug/{slug}.
 */
export async function fetchPolymarketNba(budget, todayGames = []) {
  if (isPolymarketMaintenance()) {
    return { ok: false, maintenance: true, markets: [], summary: "PM-US Weekly Maintenance (Thu 6–8 AM ET)" };
  }

  const bySlug = new Map();
  const todayEventSlugs = new Set();

  // 1) Primary league events discovery (1 subrequest)
  if (budget.take(1, 20) >= 1) {
    try {
      const r = await fetch(`${GW_BASE}/v2/leagues/nba/events?limit=150&active=true&closed=false`, {
        headers: { "Accept": "application/json", "User-Agent": "MentalModels/3.2" }
      });
      if (r.ok) {
        const evs = extractEventsList(await r.json());
        const nowMs = Date.now();
        for (const ev of evs) {
          const evStartMs = Date.parse(ev.startTime || ev.startDate || "") || 0;
          const evTitle = String(ev.title || ev.name || "");
          const evSlug = String(ev.slug || "");

          // Parse any inline markets already attached to the event
          for (const m of (ev.markets || [])) {
            const rec = buildParsedRecord(m, ev, "NBA");
            if (rec) bySlug.set(rec.slug, rec);
          }

          // Identify today's exact game slugs so we hydrate their full Spread/Total/Prop groups next
          if (evSlug) {
            const matchesToday = todayGames.length
              ? todayGames.some((g) => matchEventMarketToGame(
                  { evTitleNorm: norm(evTitle), o0N: "", o1N: "", slug: evSlug, evSlug, startMs: evStartMs },
                  g.awayTeam, g.homeTeam, g.awayAbbr, g.homeAbbr, g.startMs
                ))
              : (evStartMs && evStartMs >= nowMs - 4 * 3600000 && evStartMs <= nowMs + 28 * 3600000);
            if (matchesToday) todayEventSlugs.add(evSlug);
          }
        }
      }
    } catch {}
  }

  // 2) Direct Per-Game Event Group Hydration (/v1/events/slug/{slug})
  // Pulls ALL spreads, totals, and player props for today's NBA games cleanly!
  const slugList = Array.from(todayEventSlugs);
  const hydGrant = Math.min(slugList.length, budget.remaining(18));
  let hydOk = 0;

  if (hydGrant > 0) {
    budget.take(hydGrant);
    const hResps = await Promise.allSettled(
      slugList.slice(0, hydGrant).map((sl) =>
        fetch(`${GW_BASE}/v1/events/slug/${encodeURIComponent(sl)}`, {
          headers: { "Accept": "application/json", "User-Agent": "MentalModels/3.2" }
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
        const allMkts = [];
        if (Array.isArray(evObj.markets)) allMkts.push(...evObj.markets);
        // Also collect nested market groups (spreads/totals/props) if returned in `groups` or `marketGroups`
        for (const grp of (evObj.groups || evObj.marketGroups || [])) {
          if (grp && Array.isArray(grp.markets)) allMkts.push(...grp.markets);
        }
        for (const m of allMkts) {
          const rec = buildParsedRecord(m, evObj, "NBA");
          if (rec && (!bySlug.has(rec.slug) || rec.pxSrc === "inline_bbo")) {
            bySlug.set(rec.slug, rec);
          }
        }
      } catch {}
    }
  }

  // 3) Live BBO Hydration strictly for today's matched markets (gives verified bid-ask spread for lock engine)
  const all = Array.from(bySlug.values());
  const isTodayMarket = (m) => {
    if (m.evSlug && todayEventSlugs.has(m.evSlug)) return true;
    if (todayGames.length) {
      return todayGames.some((g) => matchEventMarketToGame(m, g.awayTeam, g.homeTeam, g.awayAbbr, g.homeAbbr, g.startMs));
    }
    return true;
  };

  const bboCandidates = all
    .filter((m) => isTodayMarket(m) && m.pxSrc !== "inline_bbo")
    .sort((a, b) => {
      const rankKind = (k) => k === "ml" ? 1 : (k === "spread" ? 2 : (k === "total" ? 3 : 4));
      if (rankKind(a.kind) !== rankKind(b.kind)) return rankKind(a.kind) - rankKind(b.kind);
      return (b.liq || 0) - (a.liq || 0);
    });

  const maxBbo = Math.min(20, budget.remaining(4));
  const targets = bboCandidates.slice(0, maxBbo);
  let bboOk = 0;

  if (targets.length) {
    budget.take(targets.length);
    const bResps = await Promise.allSettled(
      targets.map((t) => fetch(`${GW_BASE}/v1/markets/${encodeURIComponent(t.slug)}/bbo`, {
        headers: { "Accept": "application/json", "User-Agent": "MentalModels/3.2" }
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
        const cur = parseUsPx(md.currentPx ?? md.lastTradePx);
        const t = targets[i];
        if (isFinite(bid) && isFinite(ask) && ask > 0.01 && bid > 0.01 && ask < 0.99 && bid < 0.99) {
          if (t.side0IsLong) { t.ask0 = r3(ask); t.ask1 = r3(1 - bid); }
          else { t.ask1 = r3(ask); t.ask0 = r3(1 - bid); }
          t.bid0 = r3(bid);
          t.bboSpread = r3(Math.max(0, ask - bid));
          t.pxSrc = "bbo";
          bboOk++;
        } else if (isFinite(cur) && cur > 0.01 && cur < 0.99) {
          if (t.side0IsLong) { t.ask0 = r3(cur); t.ask1 = r3(1 - cur); }
          else { t.ask1 = r3(cur); t.ask0 = r3(1 - cur); }
          t.pxSrc = "bbo_cur";
          bboOk++;
        }
      } catch {}
    }
  }

  const todayCount = all.filter(isTodayMarket).length;
  return {
    ok: true,
    maintenance: false,
    markets: all,
    summary: `${todayCount} today mkts (${hydOk} games hyd · BBO ${bboOk}/${targets.length})`
  };
}
