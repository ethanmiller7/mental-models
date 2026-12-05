import {DASH, finite, pct, safe} from "./data.mjs";

const marketLabels = {spread: "Spread", total: "Game total", pra: "Points + Rebounds + Assists", fantasy_ppr: "Fantasy Points (PPR)"};

function marketName(family) {
  return marketLabels[family] ?? family.replaceAll("_", " ").replace(/\btd(s?)\b/g, "touchdown$1")
    .replace(/\b\w/g, (part) => part.toUpperCase());
}

function sample(cohort) {
  if (!cohort?.settled) return DASH;
  const games = `${cohort.games} ${cohort.games === 1 ? "game" : "games"}`;
  return `${pct(cohort.roi)} <small>(${cohort.settled} settled, ${games})</small>`;
}

function closingPrice(closing) {
  if (!finite(closing?.mean)) return DASH;
  const points = (closing.mean * 100).toFixed(1);
  return `${closing.mean > 0 ? "+" : ""}${points} pp <small>(${closing.n} ${closing.n === 1 ? "quote" : "quotes"})</small>`;
}

export function paperScorecard(data) {
  const overall = data?.overall;
  return `<section class="panel" aria-labelledby="paper-execution-title">
    <div class="section-title"><h2 id="paper-execution-title">Paper results at the buy price</h2></div>
    <p class="inline-note result-record-note">Simulates buying one contract per qualified pregame pick at the recorded Polymarket US buy price, plus the standard app/web Tier 1 fee before rebates. Verified size means the pregame order book showed at least one contract available at that price.</p>
    ${overall?.selected ? `<div class="scroll-table"><table>
      <thead><tr><th scope="col">Market</th><th scope="col">Return with size verified</th><th scope="col">Quote-only return</th><th scope="col">Closing midpoint minus buy cost</th></tr></thead>
      <tbody><tr><th scope="row">All markets</th><td>${sample(overall.verified)}</td><td>${sample(overall.quote_only)}</td><td>${closingPrice(overall.closing)}</td></tr>
      ${data.groups.map((group) => `<tr><th scope="row">${safe(marketName(group.family))}</th><td>${sample(group.verified)}</td><td>${sample(group.quote_only)}</td><td>${closingPrice(group.closing)}</td></tr>`).join("")}</tbody>
    </table></div><p class="inline-note">${overall.selected} qualified · ${overall.missing_price_or_fee} missing a usable price or fee · ${overall.insufficient.quotes} too small for one contract.</p>`
      : '<p class="inline-note">Paper results will appear as qualifying markets are captured and settle.</p>'}
    <p class="inline-note"><a class="source-link" href="https://docs.polymarket.us/fees" target="_blank" rel="noopener noreferrer">Polymarket US fee schedule ↗</a></p>
  </section>`;
}
