import {DASH, dateStamp, decimal, finite, freezeView, hasStarted, marketCategory, marketFamily, pct, safe, timeLabel, validDate, valueOf} from "./data.mjs";

const FAMILIES = [
  ["moneyline", "Moneyline", ["away", "home"]],
  ["spread", "Point Spread", ["away", "home"]],
  ["total", "Over/Under Total", ["over", "under"]],
];
const STALE_AFTER = 15 * 60_000;
const DRAFTKINGS_SPLITS = "https://dknetwork.draftkings.com/draftkings-sportsbook-betting-splits/";
const INSIGHT_MATCH_LABELS = {
  exact: "Exact Polymarket line",
  different_line: "Different line",
  different_terms: "Different settlement rules",
  no_match: "No matching Polymarket line",
};

function fraction(value) {
  return finite(value) && 0 <= value && value <= 1;
}

function verifiedMarket(market, family, keys) {
  if (market?.family !== family || (family !== "moneyline" && !finite(market.line)) ||
      !Array.isArray(market.sides) || market.sides.length !== keys.length) return false;
  return keys.every((key) => market.sides.some((side) => side?.key === key && fraction(side.tickets) && fraction(side.handle)))
    && ["tickets", "handle"].every((field) => Math.abs(market.sides.reduce((sum, side) => sum + side[field], 0) - 1) < 0.015);
}

function matchStatus(game, market) {
  if (market.match === "different_terms") return "Different settlement rules";
  if (market.comparable === false) return market.match === "different_line" ? "Different line" : "No matching Polymarket line";
  const family = market.family === "moneyline" ? "winner" : market.family;
  const exchange = (game.markets ?? []).find((line) => line.main !== false && marketCategory(line) === "Game Lines"
    && marketFamily(line) === family);
  if (!exchange) return "No matching Polymarket line";
  const exactLine = family === "winner" || valueOf(exchange.line, exchange.threshold) === market.line;
  return exactLine ? "Exact Polymarket line" : "Different line";
}

function signed(value) {
  return `${value > 0 ? "+" : ""}${decimal(value)}`;
}

function sideLabel(game, market, side) {
  if (market.family === "total") {
    const label = side === "over" ? "Over" : "Under";
    return finite(market.line) ? `${label} ${decimal(market.line)}` : label;
  }
  const team = game[side];
  const label = typeof team === "string" ? team : team?.name || team?.abbr || DASH;
  if (market.family === "moneyline" || !finite(market.line)) return label;
  const line = side === "home" ? market.line : -market.line;
  return `${label} ${signed(line)}`;
}

function sourceNote(feed, market) {
  const source = market?.provider || market?.source || feed.source;
  const at = market?.as_of ?? feed.as_of;
  const books = market?.count ?? (market.consensus ? feed.count : null);
  return [typeof source === "string" ? safe(source) : "", Number.isSafeInteger(books) && books > 0 ? `${books} contributing ${books === 1 ? "book" : "books"}` : "",
    validDate(at) ? `<time datetime="${safe(at)}">${dateStamp(at)} at ${timeLabel(at)}</time>` : ""].filter(Boolean).join(" · ");
}

function ageLabel(game, at, now) {
  if (!validDate(at)) return "Timestamp unavailable";
  const observed = new Date(at).getTime();
  if (observed > now) return "Timestamp unverified";
  if (hasStarted(game, now)) {
    const start = validDate(game.actual_start) ? game.actual_start : game.start;
    return validDate(start) && observed < new Date(start).getTime() ? "Pregame snapshot" : "Pregame timestamp unverified";
  }
  return now - observed > STALE_AFTER ? "Stale snapshot" : "";
}

function readingInfo(source, status, age) {
  return `<div class="split-source-info">${source ? `<p class="inline-note">${source}</p>` : ""}
    <span class="split-match${status.startsWith("Exact") ? " split-match-exact" : ""}">${status}</span>
    ${age ? `<span class="split-match${age === "Pregame snapshot" ? " split-match-exact" : ""}">${age}</span>` : ""}</div>`;
}

function marketTable(game, feed, market, label, keys, now) {
  const source = sourceNote(feed, market);
  const status = matchStatus(game, market);
  const age = ageLabel(game, market.as_of ?? feed.as_of, now);
  const consensus = market.consensus === true;
  const caption = `${label} betting splits${consensus ? " consensus" : market.provider ? ` from ${market.provider}` : ""}`;
  return `<div class="split-source">
    ${consensus ? '<h4 class="split-consensus">Sportsbook Consensus</h4>' : ""}
    ${readingInfo(source, status, age)}
    <table class="split-table"><caption class="sr-only">${safe(caption)}</caption>
      <thead><tr><th scope="col">Side</th><th scope="col">Tickets</th><th scope="col">Money</th><th scope="col" title="Money share minus ticket share">Gap</th></tr></thead>
      <tbody>${keys.map((key) => {
    const side = market.sides.find((item) => item.key === key);
    const gap = Math.round((side.handle - side.tickets) * 1000) / 10;
    return `<tr><th scope="row">${safe(sideLabel(game, market, key))}</th><td>${pct(side.tickets)}</td><td>${pct(side.handle)}</td>
      <td class="split-gap${gap > 0 ? " split-gap-positive" : ""}">${signed(gap)} pp</td></tr>`;
  }).join("")}</tbody></table>
  </div>`;
}

function marketSources(game, feed, rows, label, keys, now) {
  const consensus = rows.filter((market) => market.consensus === true);
  const books = rows.filter((market) => market.consensus !== true);
  const render = (rows) => rows.map((market) => marketTable(game, feed, market, label, keys, now)).join("");
  if (!consensus.length) return render(books);
  return render(consensus) + (books.length ? `<details class="split-books"><summary>Sportsbook breakdown</summary>${render(books)}</details>` : "");
}

function propLineInsight(game, feed, family, keys, now) {
  if (feed?.source !== "PropLine · DraftKings" || !Array.isArray(feed.markets)) return "";
  const records = feed.markets.filter((record) => record?.family === family);
  if (records.length !== 1) return "";
  const [record] = records;
  if ((record.side !== null && !keys.includes(record.side)) || !Object.hasOwn(INSIGHT_MATCH_LABELS, record.match)) return "";

  let match = record.match;
  let line;
  if (match === "exact") {
    const exchangeFamily = family === "moneyline" ? "winner" : family;
    const matches = (game.markets ?? []).filter((market) => market.main !== false && marketCategory(market) === "Game Lines"
      && marketFamily(market) === exchangeFamily && record.market_id && String(market.id) === String(record.market_id));
    if (matches.length === 1) line = valueOf(matches[0].line, matches[0].threshold);
    if (matches.length !== 1 || !freezeView(game, now).eligible || (family !== "moneyline" && !finite(line))) {
      match = "no_match";
      line = undefined;
    }
  }

  const at = record.as_of ?? feed.as_of;
  const age = ageLabel(game, at, now);
  const reading = age.endsWith("unverified") || age.endsWith("unavailable") ? "No verified pregame reading."
    : record.side === null ? "No clear gap between money and ticket shares."
    : `<strong>${safe(sideLabel(game, {family, line}, record.side))}</strong> drew a greater share of money than tickets.`;
  return `<div class="split-source">
    ${readingInfo(sourceNote(feed, record), INSIGHT_MATCH_LABELS[match], age)}
    <p>${reading}${match === "exact" ? "" : " This reading is for display only."}</p>
  </div>`;
}

export function bettingSplits(game, now = Date.now()) {
  const feed = game.betting_splits ?? {};
  const markets = feed.status === "verified" && Array.isArray(feed.markets) ? feed.markets : [];
  const groups = FAMILIES.map(([family, label, keys]) => [family, label, keys, markets.filter((market) => verifiedMarket(market, family, keys))]);
  const hasMarkets = groups.some(([, , , rows]) => rows.length > 0);
  const readings = new Map(groups.map(([family, , keys]) => [family, propLineInsight(game, game.propline_split_insight, family, keys, now)]));
  const hasReading = [...readings.values()].some(Boolean);
  return `<section class="panel split-intro" aria-labelledby="betting-splits-title">
    <div class="section-title"><h2 id="betting-splits-title">Betting Splits</h2></div>
    <p class="inline-note">${hasMarkets
    ? "Tickets are the share of bets. Money is the share of dollars wagered. The gap is money share minus ticket share, in percentage points."
    : hasReading ? "DraftKings readings compare a side’s share of money with its share of tickets."
    : "No verified sportsbook ticket and money splits are available for this matchup."}</p>
    <p class="inline-note"><a href="${DRAFTKINGS_SPLITS}" target="_blank" rel="noopener noreferrer">View full DraftKings splits</a></p>
  </section>
  ${groups.map(([family, label, keys, rows]) => `<section class="panel split-panel" aria-labelledby="split-${family}">
    <div class="section-title"><h3 id="split-${family}">${label}</h3></div>
    ${marketSources(game, feed, rows, label, keys, now)}${readings.get(family) || (!rows.length ? '<p class="inline-note">Splits unavailable.</p>' : "")}
  </section>`).join("")}`;
}
