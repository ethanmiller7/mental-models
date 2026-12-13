import {DASH, SPORTS, dateLabel, decimal, routeLink, safe, stat, timeLabel, validDate} from "./data.mjs";
import {marketName} from "./paper.mjs";

function metric(label, value) {
  return `<div class="rebuild-metric"><dt>${label}</dt><dd>${decimal(value)}</dd></div>`;
}

function timestamp(value) {
  return validDate(value) ? `<time datetime="${safe(value)}">${dateLabel(value)} · ${timeLabel(value)}</time>` : "";
}

export function rebuildHome(summary) {
  if (summary?.mode !== "active") return "";
  const leagueGames = Object.values(summary.sports ?? {});
  const count = (key) => leagueGames.every((league) => Number.isInteger(league[key])) && leagueGames.length
    ? leagueGames.reduce((total, league) => total + league[key], 0) : null;
  return `<section class="panel rebuild-panel" aria-labelledby="home-rebuild-title">
    <div class="rebuild-header"><h2 id="home-rebuild-title">Model rebuild</h2><span class="rebuild-status">Learning active</span></div>
    <p>Test forecasts learn from verified finals. Each sport’s Results page compares them with the live model and Polymarket.</p>
    <dl class="rebuild-grid">
      ${metric("Settled games with exact prices", count("matched_games"))}
      ${metric("Games with frozen test forecasts", count("candidate_games"))}
      ${metric("Games graded from frozen tests", count("prospective_games"))}
    </dl>
    <ul class="rebuild-sport-list" role="list">${SPORTS.map(({id, name}) =>
      `<li><a href="${routeLink(id, "results")}" aria-label="${safe(name)} Results">${safe(id)} <span aria-hidden="true">↗</span></a></li>`).join("")}</ul>
  </section>`;
}

function modelScores(test, names = ["live", "candidate", "polymarket"]) {
  return names.map((name) => {
    const scores = test?.metrics?.[name];
    if (!Number.isFinite(scores?.brier)) return `<td>${DASH}</td>`;
    return `<td>${stat(scores.brier)} <small>/ ${stat(scores.log_loss)}</small></td>`;
  }).join("");
}

function learningRows(groups, prospective) {
  return groups.map((group) => {
    const test = prospective ? group.prospective : group;
    const games = prospective ? test?.settled_games : test?.evaluated_games;
    const count = Number.isInteger(games) ? games : null;
    const status = prospective ? (games ? "Graded" : "Collecting")
      : {collecting: "Collecting", evaluated: "Evaluated", better_in_replay: "Led in replay"}[group.status] ?? "Collecting";
    return `<tr><th scope="row">${safe(marketName(group.family))}<small>${safe(group.revision)}</small></th>
      <td>${decimal(group.latest_fit?.games ?? group.training_games)}</td><td>${decimal(count)} <small>${status}</small></td>${modelScores(test)}</tr>`;
  }).join("");
}

function learningTable(groups, prospective) {
  return `<div class="scroll-table"><table>
    <caption>${prospective ? "Frozen pregame tests" : "Historical replay"}</caption>
    <thead><tr><th scope="col">Market</th><th scope="col">Training games</th><th scope="col">Test games</th>
      <th scope="col">Live model</th><th scope="col">Rebuild</th><th scope="col">Polymarket</th></tr></thead>
    <tbody>${learningRows(groups, prospective)}</tbody>
  </table></div>`;
}

const inputLabels = {schedule: "Schedule", venue: "Venue", team_history: "Team history", pace: "Pace", efficiency: "Efficiency",
  availability: "Player availability", rest: "Rest", travel: "Travel", roof: "Roof", weather: "Weather", quotes: "Prices", player_roles: "Player roles",
  moneyline: "Moneyline", spread: "Spread", total: "Total"};
const inputStatuses = {verified: "verified", partial: "partial", missing: "missing", stale: "stale", conflicting: "conflicting",
  not_applicable: "not applicable", unobserved: "awaiting a check"};

function coverageTable(input) {
  const counts = (values) => Object.entries(inputStatuses).filter(([key]) => values[key])
    .map(([key, label]) => `${decimal(values[key])} ${label}`).join(" · ") || DASH;
  if (!input?.upcoming_games) return "<p>No upcoming games in the source check.</p>";
  const rows = [...Object.entries(input.checks ?? {}), ...Object.entries(input.game_lines ?? {})];
  const props = Object.entries(input.props ?? {});
  return `<div class="scroll-table"><table>
    <caption>Inputs for ${decimal(input.upcoming_games)} upcoming games</caption>
    <tbody>${rows.map(([name, values]) => `<tr><th scope="row">${safe(inputLabels[name])}</th><td>${counts(values)}</td></tr>`).join("")}</tbody>
  </table></div>${props.length ? `<div class="scroll-table"><table><caption>Player props</caption>
    <thead><tr><th scope="col">Stat</th><th scope="col">Games</th><th scope="col">Contracts</th><th scope="col">Forecasted</th><th scope="col">Priced</th></tr></thead>
    <tbody>${props.map(([family, row]) => `<tr><th scope="row">${safe(marketName(family))}</th><td>${decimal(row.games)}</td>
      <td>${decimal(row.offered)}</td><td>${decimal(row.forecast_available)}</td><td>${decimal(row.priced)}</td></tr>`).join("")}</tbody>
  </table></div>` : ""}`;
}

function marketTable(markets) {
  const rows = Object.entries(markets).flatMap(([family, group]) => [["Quote movement", group.signals?.midpoint_move],
    ["Displayed order size", group.signals?.displayed_size]].filter(([, row]) => row?.games)
    .map(([label, row]) => ({family, label, row})));
  if (!rows.length) return "<p>No qualifying quote-movement or order-size signals have been recorded for this sport.</p>";
  const points = (value) => Number.isFinite(value) ? `${value > 0 ? "+" : ""}${value.toFixed(1)} pp` : DASH;
  return `<p>A positive number means the price moved in the signal’s direction, or that side won more often than its starting price implied.</p>
    <div class="scroll-table"><table><caption>Exact-contract Polymarket US signals</caption>
    <thead><tr><th scope="col">Market</th><th scope="col">Signal</th><th scope="col">Games</th>
      <th scope="col">Later price move</th><th scope="col">Settled outcome vs. price</th></tr></thead>
    <tbody>${rows.map(({family, label, row}) => `<tr><th scope="row">${safe(marketName(family))}</th><td>${label}</td><td>${decimal(row.games)}</td>
      <td>${points(row.mean_late_move_pp)} <small>${decimal(row.late_games)} games</small></td>
      <td>${points(row.mean_outcome_minus_midpoint_pp)} <small>${decimal(row.settled_games)} games</small></td></tr>`).join("")}</tbody>
  </table></div>`;
}

const testLabels = {
  flow: ["Market-flow forecast test", "verified price moves and displayed order sizes"],
  splits: ["Sportsbook splits forecast test", "the difference between money share and ticket share on the exact line"],
  joint: ["Betting splits and price movement test", "verified splits and pregame price changes on the same contract"],
};

function splitCapture(coverage) {
  const reasons = {candidate: "Pregame test saved", frozen: "Test frozen on time", stale_split: "Stale split",
    missing_split: "Missing split", different_line: "Different line", different_terms: "Different settlement rules",
    no_market_match: "Missing matching market", no_eligible_quote: "Missing eligible quote",
    no_eligible_forecast: "Missing eligible forecast", no_freeze: "Missed freeze", no_split_receipt: "Freeze without a splits test"};
  const counts = Object.entries(reasons).filter(([key]) => coverage?.games?.[key] > 0);
  if (!counts.length) return "";
  return `<div class="scroll-table"><table><caption>Splits capture on ${safe(coverage.date)} CT</caption>
    <tbody>${counts.map(([key, label]) => `<tr><th scope="row">${label}</th><td>${decimal(coverage.games[key])} games</td></tr>`).join("")}</tbody>
  </table></div>`;
}

function marketTest(flow, sport, kind = "flow") {
  if (!flow) return "";
  const groups = flow.sports?.[sport]?.groups ?? [];
  const status = {collecting: "Collecting", testing: "Testing", eligible_for_review: "Ready for review",
    insufficient_evidence: "Insufficient evidence"};
  const [title, inputs] = testLabels[kind];
  const joint = kind === "joint";
  const scoreColumns = joint ? ["live", "candidate", "split_only", "polymarket"] : undefined;
  const largeGaps = joint ? groups.filter(group => group.prospective?.large_gaps?.settled_games > 0) : [];
  const groupName = group => `${safe(marketName(group.family))}${group.source ? `<small>${safe(group.source)}</small>` : ""}`;
  return `<h3>${title}</h3>
    <p>Test forecasts learn from ${inputs}. Fitting starts at ${decimal(flow.minimum_training_games)} settled games per market and model version. The adjustment is capped at ${decimal(flow.adjustment_cap_pp)} percentage points and needs ${decimal(flow.minimum_test_games)} later games for review. Its live weight is zero.</p>
    ${groups.length ? `<div class="scroll-table"><table>
      <caption>${title} · Brier / log loss</caption>
      <thead><tr><th scope="col">Market</th><th scope="col">Captured games</th><th scope="col">Training games</th><th scope="col">Graded test games</th>
      <th scope="col">Live model</th><th scope="col">Test blend</th>${joint ? '<th scope="col">Splits only</th>' : ""}
      <th scope="col">Polymarket</th></tr></thead>
      <tbody>${groups.map((group) => `<tr><th scope="row">${groupName(group)}<small>${status[group.status] ?? "Collecting"}</small></th>
        <td>${decimal(group.candidate_games)}</td><td>${decimal(group.training_games)}</td>
        <td>${decimal(group.prospective?.settled_games)}</td>${modelScores(group.prospective, scoreColumns)}</tr>`).join("")}</tbody>
    </table></div>` : `<p>${kind === "splits" ? "Waiting for a verified sportsbook split on an exact pregame line." : "Waiting for eligible pregame signals for this sport."}</p>`}
    ${largeGaps.length ? `<div class="scroll-table"><table>
      <caption>Games where the live model and Polymarket differed by at least 10 percentage points · Brier / log loss</caption>
      <thead><tr><th scope="col">Market</th><th scope="col">Graded games</th><th scope="col">Live model</th>
      <th scope="col">Test blend</th><th scope="col">Splits only</th><th scope="col">Polymarket</th></tr></thead>
      <tbody>${largeGaps.map(group => `<tr><th scope="row">${groupName(group)}</th><td>${decimal(group.prospective.large_gaps.settled_games)}</td>
        ${modelScores(group.prospective.large_gaps, scoreColumns)}</tr>`).join("")}</tbody></table></div>` : ""}`;
}

export function rebuildResults(rebuild, sport) {
  if (rebuild?.mode !== "active") return "";
  const input = rebuild.inputs?.sports?.[sport];
  const freeze = input?.freeze;
  const window = rebuild.inputs?.freeze_window;
  const learner = rebuild.learning;
  const report = learner?.sports?.[sport];
  const groups = report?.groups ?? [];
  return `<details class="panel health-drawer rebuild-panel rebuild-details" data-results-drawer="rebuild">
    <summary><span>Model rebuild</span> <span class="rebuild-status">Learning active</span></summary>
    <div class="rebuild-header"><h3>Forecast tests</h3>${timestamp(rebuild.as_of)}</div>
    <p>Tests adjust the sports model’s confidence after ${decimal(learner?.minimum_training_games)} verified games in the same market and model version. Scores are Brier / log loss. Lower is better.</p>
    ${groups.length ? learningTable(groups, true) + learningTable(groups, false) : "<p>Waiting for verified outcomes for this sport.</p>"}
    <h3>Pregame coverage</h3>
    ${window && freeze ? `<p>Known cutoffs from ${safe(window.from)} to ${safe(window.through)} CT. ${decimal(freeze.frozen)} of ${decimal(freeze.cutoff_elapsed)} froze on time, ${decimal(freeze.missed)} missed, ${decimal(freeze.unrecorded)} unrecorded.${freeze.rescheduled ? ` ${decimal(freeze.rescheduled)} rescheduled.` : ""}</p>` : ""}
    ${coverageTable(input)}
    <h3>Market evidence</h3>
    <p>Displayed order size measures offers. The matchup’s Betting Splits tab shows available sportsbook readings and their sources.</p>
    ${marketTable(rebuild.market?.by_sport?.[sport] ?? {})}
    ${marketTest(rebuild.market_flow, sport)}
    ${marketTest(rebuild.sportsbook_splits, sport, "splits")}
    ${splitCapture(rebuild.split_capture?.[sport])}
    ${marketTest(rebuild.sportsbook_splits?.split_and_move, sport, "joint")}
  </details>`;
}
