import {CENTRAL, decimal, finite, pct, safe, validDate} from "./data.mjs";

const shortDate = new Intl.DateTimeFormat("en-US", {timeZone: CENTRAL, month: "numeric", day: "numeric"});
const fullDate = new Intl.DateTimeFormat("en-US", {timeZone: CENTRAL, month: "long", day: "numeric", year: "numeric"});
const statValue = new Intl.NumberFormat("en-US", {maximumFractionDigits: 2});
const eventStats = new Set(["double_double", "triple_double", "first_td", "team_first_td"]);

function historyBar(row, y, zero, asEvent) {
  const played = row.status === "played" && finite(row.value);
  const short = validDate(row.start) ? shortDate.format(new Date(row.start)) : "—";
  const date = validDate(row.start) ? fullDate.format(new Date(row.start)) : "Date unavailable";
  const state = played ? (row.hit === true ? "hit" : row.hit === false ? "miss" : "recorded") : "empty";
  const value = played ? (asEvent ? (row.value >= 1 ? "Yes" : "No") : statValue.format(row.value)) :
    (row.status === "dnp" ? "DNP" : "—");
  const outcome = {hit: "cleared today’s side", miss: "missed today’s side"}[state];
  const details = [date, row.opponent && `versus ${row.opponent}`,
    played ? value : row.status === "dnp" ? "did not play" : "stat unavailable", outcome].filter(Boolean).join(", ");
  const position = played ? y(row.value) : zero;
  const top = Math.min(zero, position);
  const height = Math.abs(position - zero);
  return `<li class="prop-history-entry" data-outcome="${state}" aria-label="${safe(details)}" title="${safe(details)}">
    <span class="prop-history-value" aria-hidden="true">${safe(value)}</span>
    <div class="prop-history-track" aria-hidden="true"><i style="--bar-top:${top}%;--bar-height:${height}%"></i></div>
    <span class="prop-history-date" aria-hidden="true">${safe(short)}</span>
  </li>`;
}

export function propHistoryHTML(market, side) {
  const projection = market.prop_projection ?? {};
  const source = Array.isArray(projection.history) ? projection.history.slice(0, 10) : [];
  const isNo = (side?.key ?? "").toLowerCase() === "no" || side?.key === "under" || side?.long === false;
  const rows = source.slice().reverse().map(row => ({
    ...row,
    hit: row.status === "played" && typeof row.hit === "boolean" ? (isNo ? !row.hit : row.hit) : null,
  }));
  const known = rows.filter(row => typeof row.hit === "boolean");
  const results = rows.filter(row => row.status === "played" && finite(row.value)).map(row => row.value);
  const asEvent = eventStats.has(market.family);
  const line = finite(market.line) ? market.line : market.threshold;
  const scaleLine = finite(line) ? line : 0;
  const min = Math.min(0, scaleLine, ...results);
  const max = Math.max(1, scaleLine, ...results);
  const y = (value) => 5 + 90 * (max - value) / (max - min);
  const zero = y(0);
  const projected = finite(projection.expected) ? `<span><strong>${asEvent ? pct(projection.expected) : decimal(projection.expected)}</strong> Projected if active</span>` : "";
  const model = finite(side?.model) ? `<span><strong>${pct(side.model)}</strong> Model chance for this side</span>` : "";
  const count = known.length ? `<strong>${known.filter(row => row.hit).length} / ${known.length}</strong> cleared today’s side` : "";
  const lineLabel = finite(line) ? `<span><i class="prop-history-legend-line"></i> Today’s line ${safe(statValue.format(line))}</span>` : "";
  const totals = known.length ? `<span><i class="prop-history-legend-hit"></i> Cleared</span><span><i class="prop-history-legend-miss"></i> Missed</span>` : "";
  return `<div class="prop-history">
    <div class="prop-history-heading"><h3>${market.family === "most_passing_yards" ? "Recent Passing Yards" : "Recent Games"}</h3>${count ? `<span>${count}</span>` : ""}</div>
    ${projected || model ? `<div class="prop-history-forecast">${projected}${model}</div>` : ""}
    ${rows.length ? `<figure class="prop-history-chart" aria-label="Recent verified player results">
      <ol class="prop-history-bars" style="--games:${rows.length}">${rows.map(row => historyBar(row, y, zero, asEvent)).join("")}</ol>
      <div class="prop-history-rules" aria-hidden="true"><i class="prop-history-zero" style="--at:${zero}%"></i>
        ${finite(line) ? `<i class="prop-history-line" style="--at:${y(line)}%"></i>` : ""}</div>
    </figure>${lineLabel || totals ? `<div class="prop-history-legend">${lineLabel}${totals}</div>` : ""}` :
      `<p class="inline-note">No verified game history available for this prop.</p>`}
  </div>`;
}
