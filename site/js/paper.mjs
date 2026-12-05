import {DASH, decimal, finite, pct, safe} from "./data.mjs";

const marketLabels = {moneyline: "Moneyline", spread: "Spread", total: "Total", pra: "Points + Rebounds + Assists", fantasy_ppr: "Fantasy Points (PPR)"};

export function marketName(family) {
  return marketLabels[family] ?? family.replaceAll("_", " ").replace(/\btd(s?)\b/g, "touchdown$1")
    .replace(/\b\w/g, (part) => part.toUpperCase());
}

function sample(cohort) {
  const pending = cohort?.pending ? ` · ${cohort.pending} pending` : "";
  if (!cohort?.settled) return pending ? `${cohort.pending} pending` : DASH;
  const games = `${cohort.games} ${cohort.games === 1 ? "game" : "games"}`;
  return `${pct(cohort.roi)} <small>(${cohort.settled} settled, ${games})${pending}</small>`;
}

function closingPrice(closing) {
  if (!finite(closing?.mean)) return DASH;
  const points = (closing.mean * 100).toFixed(1);
  return `${closing.mean > 0 ? "+" : ""}${points} pp <small>(${closing.n} ${closing.n === 1 ? "quote" : "quotes"})</small>`;
}

function paperTable(data) {
  const overall = data?.overall;
  if (!overall?.selected) return '<p class="inline-note">No after-cost paper picks recorded yet.</p>';
  const order = {moneyline: 0, spread: 1, total: 2};
  const groups = [...(data.groups ?? [])].sort((a, b) => (order[a.family] ?? 3) - (order[b.family] ?? 3));
  return `<div class="scroll-table"><table>
      <thead><tr><th scope="col">Market</th><th scope="col">Return with size verified</th><th scope="col">Quote-only return</th><th scope="col">Closing midpoint minus buy cost</th></tr></thead>
      <tbody><tr><th scope="row">All markets</th><td>${sample(overall.verified)}</td><td>${sample(overall.quote_only)}</td><td>${closingPrice(overall.closing)}</td></tr>
      ${groups.map((group) => `<tr><th scope="row">${safe(marketName(group.family))}</th><td>${sample(group.verified)}</td><td>${sample(group.quote_only)}</td><td>${closingPrice(group.closing)}</td></tr>`).join("")}</tbody>
    </table></div><p class="inline-note">${safe(overall.selected)} qualified · ${safe(overall.missing_price_or_fee ?? 0)} missing a usable price or fee · ${safe(overall.insufficient?.quotes ?? 0)} too small for one contract.</p>`;
}

function higherPriceTest(data) {
  const stress = data?.overall?.slippage;
  if (!stress?.length) return "";
  return `<details class="contract-rules" data-results-drawer="higher-prices"><summary>Higher buy price test</summary>
    <p class="inline-note">Same paper picks with a higher hypothetical buy price and recalculated fees.</p>
    <div class="scroll-table"><table><thead><tr><th scope="col">Price increase</th><th scope="col">Size-verified sample</th>
    <th scope="col">Quote-only sample</th></tr></thead><tbody>${stress.map((row) => `<tr>
      <th scope="row">${finite(row.extra_ask) ? `${Math.round(row.extra_ask * 100)}¢` : DASH}</th>
      <td>${sample(row.verified)}</td><td>${sample(row.quote_only)}</td></tr>`).join("")}</tbody></table></div>
  </details>`;
}

function lateQuotes(data) {
  const overall = data?.overall;
  const measurements = [
    ["Midpoint movement", overall?.midpoint_movement],
    ["Hypothetical resale, verified entry size", overall?.closing_bid?.verified],
    ["Hypothetical resale, quote-only entry", overall?.closing_bid?.quote_only],
  ].filter(([, item]) => finite(item?.mean) && item.n > 0);
  if (!measurements.length) return "";
  return `<details class="contract-rules" data-results-drawer="late-quotes"><summary>Late pregame quotes</summary>
    <p class="inline-note">Midpoint movement compares the two quotes. Hypothetical resale includes buy and sell fees.</p>
    <div class="scroll-table"><table><thead><tr><th scope="col">Measurement</th><th scope="col">Per contract</th>
      <th scope="col">Quotes</th><th scope="col">Games</th><th scope="col">Average time before start</th></tr></thead>
      <tbody>${measurements.map(([label, item]) => `<tr><th scope="row">${label}</th>
        <td>${item.mean > 0 ? "+" : ""}${decimal(item.mean * 100)}¢</td><td>${safe(item.n)}</td><td>${safe(item.games)}</td>
        <td>${finite(item.mean_seconds_before_start) ? `${decimal(item.mean_seconds_before_start / 60)} min` : DASH}</td></tr>`).join("")}</tbody>
    </table></div></details>`;
}

export function paperScorecard(data, historical, previousSummary = "") {
  return `<section class="panel" aria-labelledby="paper-execution-title">
    <div class="section-title"><h2 id="paper-execution-title">After-cost paper results</h2></div>
    <p class="inline-note result-record-note">Paper picks need at least 1¢ of estimated value per contract after the Polymarket US buy price and standard app/web Tier 1 fee. Verified size means the pregame order book showed enough at that price.</p>
    ${paperTable(data)}
    ${higherPriceTest(data)}
    ${lateQuotes(data)}
    <p class="inline-note"><a class="source-link" href="https://docs.polymarket.us/fees" target="_blank" rel="noopener noreferrer">Polymarket US fee schedule ↗</a></p>
    ${historical?.overall?.selected || previousSummary ? `<details class="contract-rules previous-paper" data-results-drawer="earlier-paper">
      <summary>Earlier paper results</summary>
      <p class="inline-note result-record-note">Earlier picks used the midpoint to qualify. This table grades them using the buy price plus fees.</p>
      ${historical?.overall?.selected ? paperTable(historical) : ""}
      ${previousSummary ? `<details class="contract-rules" data-results-drawer="earlier-tier"><summary>Earlier tier results before fees</summary>${previousSummary}</details>` : ""}
    </details>` : ""}
  </section>`;
}
