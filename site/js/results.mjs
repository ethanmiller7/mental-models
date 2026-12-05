import {
  DASH, GRADES, TIERS, badge, dateStamp, decimal, edgeClass, edgeLabel, finite, marketCategory,
  marketFamily, normalizedTier, outcomeGrade, pct, routeLink, safe, stat, teamLabel,
} from "./data.mjs";
import {bindCalibration, calibrationChart} from "./calibration.mjs";
import {empty} from "./games.mjs";
import {marketName, paperScorecard} from "./paper.mjs";
import {postgameRarityPanel} from "./postgame-rarity.mjs";

const PAGE_SIZE = 50;
const gameLineTracks = [["moneyline", "Moneyline"], ["spread", "Spread"], ["total", "Total"]];
const disagreementPercent = new Intl.NumberFormat("en-US", {style: "percent", maximumFractionDigits: 2});
const disagreementOutcomes = {
  model_wins: "Model was right", polymarket_wins: "Polymarket was right", pending: "Pending", voids: "Void", splits: "Split",
};
const forecasts = [
  ["raw", "Raw Polymarket midpoint"], ["recalibrated", "Recalibrated midpoint"],
  ["independent", "Independent sports model"], ["blend", "Market-anchored blend"],
];

function categoryOf(row) {
  if (!row.category && !row.player && row.market === "Game") return "";
  return marketCategory(row);
}

function tierOf(row) {
  return normalizedTier(row.tier);
}

function matchup(row, showVisuals) {
  const teams = !row.away && !row.home ? safe(row.matchup ?? DASH) : teamLabel(row.away) + teamLabel(row.home);
  if (!showVisuals && !row.away && !row.home) return teams;
  const label = row.matchup || [row.away, row.home].map((team) =>
    team?.name ?? team?.abbr ?? (typeof team === "string" ? team : "")).filter(Boolean).join(" vs. ");
  const link = showVisuals ? `<a class="source-link" href="${safe(routeLink(row.sport, "game", row.game_id, "visuals"))}"
    ${label ? `aria-label="Visuals for ${safe(label)}"` : ""}>Visuals</a>` : "";
  return `<div class="ledger-matchup">${teams}${link}</div>`;
}

function actualValue(actual) {
  if (actual == null) return DASH;
  if (typeof actual === "object") {
    if (finite(actual.home) && finite(actual.away)) return `${actual.away}–${actual.home}`;
    if (finite(actual.stat)) return decimal(actual.stat);
    return safe(actual.label ?? actual.text ?? DASH);
  }
  return safe(actual);
}

function counted(value) {
  return finite(value) ? value : 0;
}

function gradeBadge(grade) {
  const key = outcomeGrade(grade);
  return `<span class="badge ${key.toLowerCase().replaceAll(" ", "-")}">${key}</span>`;
}

function aggregate(rows) {
  return rows.reduce((total, row) => {
    for (const key of ["wins", "losses", "pushes", "voids", "splits"]) total[key] += counted(row[key]);
    const priced = counted(row.priced_count);
    if (priced && finite(row.roi)) {
      total.priced_count += priced;
      total.contribution += priced * row.roi;
    }
    return total;
  }, {wins: 0, losses: 0, pushes: 0, voids: 0, splits: 0, priced_count: 0, contribution: 0});
}

function record(row) {
  return `${counted(row.wins)}–${counted(row.losses)}–${counted(row.pushes)}`;
}

function winRate(row) {
  const decisions = counted(row.wins) + counted(row.losses);
  return finite(row.win_pct) ? row.win_pct : decisions ? row.wins / decisions : null;
}

function returnRate(row) {
  return finite(row.roi) ? row.roi : row.priced_count ? row.contribution / row.priced_count : null;
}

function recordKpis(metrics) {
  return `<div class="results-kpis">
    ${metrics.map(([metric, label]) => `<div class="kpi"><strong>${metric}</strong><span>${label}</span></div>`).join("")}
  </div>`;
}

function gameLineRecords(index, sport) {
  const tracks = index?.game_line_tracks?.[sport] ?? {};
  return `<section class="panel"><div class="section-title"><h2>Game line results</h2></div>
    <p class="inline-note result-record-note">Tracks the frozen model favorite on the moneyline and the side above 50% on each main spread and total. Grades use verified results.</p>
    <div class="results-kpis line-tracks">${gameLineTracks.map(([key, label]) => {
      const result = tracks[key] ?? (key === "moneyline" ? index?.winner_records?.[sport] : null) ?? {};
      const settled = result.settled ?? ["wins", "losses", "pushes", "voids", "splits"].reduce((n, field) => n + counted(result[field]), 0);
      const pending = counted(result.pending);
      const rate = winRate(result);
      const settlement = [settled ? `${settled.toLocaleString()} settled` : "No settled forecasts", `${pending.toLocaleString()} pending`,
        ...(result.voids ? [`${counted(result.voids)} void`] : []), ...(result.splits ? [`${counted(result.splits)} split`] : [])];
      return `<section class="kpi"><h3>${label}</h3><strong>${record(result)}</strong><span>Win–Loss–Push</span>
        <p class="inline-note">${settlement.join(" · ")}${finite(rate) ? ` · ${pct(rate)} win rate` : ""}</p>
        <button class="control" type="button" data-track-family="${key}">View ${label.toLowerCase()} ledger</button></section>`;
    }).join("")}</div>
  </section>`;
}

function disagreementSide(side) {
  const chance = disagreementPercent.format(side.chance);
  return `<strong>${safe(side.label)}</strong> <span class="inline-note">${chance === "50%" ? "&gt;50%" : chance}</span>`;
}

function disagreements(tracks) {
  const active = gameLineTracks.filter(([family]) => tracks?.[family]?.games);
  const recent = active.flatMap(([family, label]) => (tracks[family].sample ?? []).map((game) => ({game, label})))
    .sort((a, b) => b.game.start.localeCompare(a.game.start)).slice(0, 8);
  return `<details class="panel health-drawer" data-results-drawer="disagreements"><summary>Where We Disagreed</summary>
    <p class="inline-note result-record-note">Each comparison uses the same main line at the pregame freeze. The model and Polymarket each favored an opposite side above 50%.</p>
    ${active.length ? `<div class="scroll-table"><table>
      <thead><tr><th scope="col">Market</th><th scope="col">Disagreements</th><th scope="col">Model right</th>
        <th scope="col">Polymarket right</th><th scope="col">Ties or pushes</th><th scope="col">Pending</th><th scope="col">Void or split</th></tr></thead>
      <tbody>${gameLineTracks.map(([family, label]) => {
        const line = tracks[family] ?? {};
        return `<tr><th scope="row">${label}</th><td>${counted(line.games)}</td><td>${counted(line.model_wins)}</td>
          <td>${counted(line.polymarket_wins)}</td><td>${counted(line.pushes)}</td><td>${counted(line.pending)}</td>
          <td>${counted(line.voids) + counted(line.splits)}</td></tr>`;
      }).join("")}</tbody></table></div>` : '<p class="inline-note">No opposite favorites recorded yet for this sport.</p>'}
    ${recent.length ? `<h3>Recent disagreements</h3><div class="scroll-table"><table><thead><tr>
      <th scope="col">Matchup</th><th scope="col">Market</th><th scope="col">Model favored</th>
      <th scope="col">Polymarket favored</th><th scope="col">Result</th>
      </tr></thead><tbody>${recent.map(({game, label}) => {
        const result = game.result === "pushes" ? (game.family === "moneyline" ? "Tie" : "Push") : disagreementOutcomes[game.result];
        const actual = game.actual == null ? "" : `<div class="inline-note">${actualValue(game.actual)}</div>`;
        return `<tr><td>${matchup(game, false)}<div class="inline-note">${dateStamp(game.start)}</div></td><td>${label}</td>
          <td>${disagreementSide(game.model)}</td><td>${disagreementSide(game.polymarket)}</td><td>${result}${actual}</td></tr>`;
      }).join("")}</tbody></table></div>` : ""}
  </details>`;
}

function recentPostgameRarity(rows, loading) {
  const games = new Map();
  for (const row of rows) {
    if (row.postgame_rarity && !games.has(row.game_id)) games.set(row.game_id, row);
    if (games.size === 6) break;
  }
  if (!games.size) return `<p class="inline-note">${loading ? "Loading recent results…"
    : "Waiting for a verified final with a saved score forecast."}</p>`;
  return `<div class="scroll-table"><table><thead><tr><th scope="col">Matchup</th><th scope="col">Final score rarity</th></tr></thead>
    <tbody>${[...games.values()].map((row) => `<tr><td>${matchup(row, row.visuals_link)}
      <div class="inline-note">${dateStamp(row.date ?? row.start)}</div></td>
      <td>${postgameRarityPanel(row.postgame_rarity, {compact: true})}</td></tr>`).join("")}</tbody></table></div>`;
}

function summaryHtml(index, sport) {
  const rows = index?.winner_records ? index.summary ?? [] : [];
  const selected = rows.filter((row) => row.sport === sport);
  const total = aggregate(selected);
  if (!selected.length) return '<p class="inline-note">No settled plays for this view yet.</p>';
  const metrics = recordKpis([
    [record(total), "Win–Loss–Push"],
    [pct(winRate(total)), "Win rate"],
    [pct(returnRate(total)), "Average return before fees"],
  ]);
  const breakdown = selected.map((row) => `<tr>
    <td>${safe(categoryOf(row))}</td><td>${badge(tierOf(row)) || DASH}</td><td>${record(row)}</td>
    <td>${pct(winRate(row))}</td><td>${pct(returnRate(row))}</td>
    <td>${counted(row.voids)}</td><td>${counted(row.splits)}</td>
  </tr>`).join("");
  return `${metrics}
  <div class="scroll-table"><table><thead><tr><th scope="col">Market</th><th scope="col">Tier</th><th scope="col">W–L–P</th>
    <th scope="col">Win %</th><th scope="col">Return before fees</th><th scope="col">Voids</th><th scope="col">Splits</th></tr></thead>
    <tbody>${breakdown}</tbody></table></div>`;
}

function kpiMetric(value, digits = 3) {
  return finite(value) ? value.toFixed(digits) : DASH;
}

function modelHealth(data) {
  const entries = data?.forecasts;
  if (!entries || !Object.keys(entries).length) {
    return '<p class="inline-note">Model Health will populate after matched forecasts settle.</p>';
  }
  const forecastTable = forecasts.map(([id, label]) => {
    const item = entries[id] ?? {};
    return `<tr><td>${label}</td><td>${safe(item.n ?? DASH)}</td><td>${stat(item.brier)}</td>
      <td>${stat(item.log_loss ?? item.logloss)}</td><td>${kpiMetric(item.margin_mae ?? (id === "blend" ? data.margin_mae : null), 2)}</td>
      <td>${kpiMetric(item.total_mae ?? (id === "blend" ? data.total_mae : null), 2)}</td></tr>`;
  }).join("");
  const closing = data.clv;
  const closingMean = finite(closing) ? closing : closing?.mean ?? closing?.mean_clv;
  const closingN = closing?.n ?? closing?.count ?? data.clv_n;
  const buckets = forecasts.flatMap(([id, label]) => (entries[id]?.buckets ?? []).map((bucket) => {
    const named = bucket.label ?? bucket.range;
    const interval = named ? safe(named) : `${pct(bucket.min)}–${pct(bucket.max)}`;
    return `<tr><td>${label}</td><td>${interval}</td><td>${safe(bucket.n ?? bucket.count ?? DASH)}</td>
      <td>${pct(bucket.predicted ?? bucket.mean_prediction)}</td><td>${pct(bucket.actual ?? bucket.observed)}</td></tr>`;
  }));
  return `<p class="inline-note">Forecasts compared on matching pregame records. Lower Brier, log loss, and score errors are better.</p>
    <div class="scroll-table"><table><thead><tr><th scope="col">Forecast</th><th scope="col">Sample</th>
      <th scope="col">Brier</th><th scope="col">Log loss</th><th scope="col">Margin MAE</th><th scope="col">Total MAE</th></tr></thead>
      <tbody>${forecastTable}</tbody></table></div>
    <h3>Closing line value</h3>
    <p class="inline-note">Mean change ${edgeLabel(closingMean)} · ${safe(closingN ?? DASH)} matched closing quotes</p>
    ${buckets.length ? `<h3>Calibration</h3><div class="scroll-table"><table><thead><tr>
      <th scope="col">Forecast</th><th scope="col">Probability band</th><th scope="col">Sample</th>
      <th scope="col">Forecast rate</th><th scope="col">Observed rate</th>
    </tr></thead><tbody>${buckets.join("")}</tbody></table></div>` : ""}`;
}

function filterRows(rows, filters) {
  const needle = filters.search.trim().toLowerCase();
  const family = filters.category === "moneyline" ? "winner" : filters.category;
  const byLine = ["winner", "spread", "total"].includes(family);
  return rows.filter((row) => {
    const category = categoryOf(row);
    if (byLine && (category !== "Game Lines" || marketFamily(row) !== family)) return false;
    if (!byLine && filters.category && category !== filters.category) return false;
    if (filters.tier && tierOf(row) !== filters.tier) return false;
    if (filters.grade && outcomeGrade(row.grade) !== filters.grade) return false;
    if (!needle) return true;
    return [row.date, row.away?.name ?? row.away, row.home?.name ?? row.home, row.matchup,
      row.contract, row.player?.name ?? row.player, row.market, row.tier, row.grade]
      .some((field) => String(field ?? "").toLowerCase().includes(needle));
  });
}

function tableHtml(rows, filters, loading, remaining = 0, archiveError = false) {
  const shown = filterRows(rows, filters);
  const pages = Math.max(1, Math.ceil(shown.length / PAGE_SIZE));
  const page = Math.min(pages, Math.max(1, filters.page));
  const start = (page - 1) * PAGE_SIZE;
  const end = Math.min(start + PAGE_SIZE, shown.length);
  const pageRows = shown.slice(start, end);
  const status = `${shown.length.toLocaleString()} ${shown.length === 1 ? "entry" : "entries"}${remaining ? " loaded" : ""}`;
  const older = archiveError
    ? '<button class="control" type="button" data-action="older">Retry archive</button>'
    : remaining
      ? `<button class="control" type="button" data-action="older"${loading ? " disabled" : ""}>Load older results</button>`
      : "";
  const foot = `<div class="paging">
    ${older}<span>${loading ? "Loading results…" : archiveError ? "Some results could not be loaded." : status}</span>
    ${pages > 1 ? `<button class="control" type="button" data-page="${page - 1}"${page <= 1 ? " disabled" : ""} aria-label="Previous results page">←</button>
      <span>${page} / ${pages}</span><button class="control" type="button" data-page="${page + 1}"${page >= pages ? " disabled" : ""} aria-label="Next results page">→</button>` : ""}
  </div>`;
  if (!pageRows.length) return (loading ? '<p class="inline-note">Loading results…</p>'
    : (filters.search || filters.grade || filters.tier || filters.category)
      ? empty("No matching entries", "Try a different search or filter.")
      : empty("No results yet", "Started games appear here while their grades are pending.")) + foot;
  const matchups = new Set();
  const body = pageRows.map((row) => {
    const key = `${row.sport}/${row.game_id}`;
    const showVisuals = Boolean(row.sport && row.game_id != null && row.visuals_link === true && !matchups.has(key));
    matchups.add(key);
    const tracked = row.line_track ? "Tracked forecast" : row.record_kind === "winner" ? "Model winner" :
      row.record_kind === "play" ? "Pregame tier pick" : "";
    const edge = marketFamily(row) === "winner" ? `<td>${DASH}</td>`
      : `<td class="choice-edge ${edgeClass(row.edge)}">${edgeLabel(row.edge)}</td>`;
    return `<tr>
      <td class="ledger-date">${dateStamp(row.date ?? row.start)}</td><td>${safe(row.sport ?? DASH)}</td><td>${matchup(row, showVisuals)}</td>
      <td><span class="contract">${safe(row.contract ?? row.market ?? DASH)}</span>
        ${row.player ? `<br><span class="inline-note">${safe(row.player?.name ?? row.player)}</span>` : ""}
        ${row.market && row.contract !== row.market ? `<br><span class="inline-note">${safe(row.market)}</span>` : ""}
        ${tracked ? `<br><span class="inline-note">${tracked}</span>` : ""}</td>
      <td>${pct(row.model)}</td><td>${pct(row.face)}</td>${edge}
      <td>${badge(row.tier, row.edge) || DASH}</td><td>${actualValue(row.actual)}</td><td>${gradeBadge(row.grade)}</td>
    </tr>`;
  }).join("");
  return `<div class="scroll-table"><table>
    <thead><tr><th scope="col">Date</th><th scope="col">Sport</th><th scope="col">Matchup</th><th scope="col">Exact contract</th>
      <th scope="col">Frozen Model %</th><th scope="col">Frozen Polymarket %</th><th scope="col" title="Model % minus Polymarket %">Edge</th>
      <th scope="col">Tier</th><th scope="col">Final score or stat</th><th scope="col">Grade</th></tr></thead>
    <tbody>${body}</tbody>
  </table></div>${foot}`;
}

function filterSelect(name, title, defaultLabel, options, current) {
  return `<label class="field">${title}<select name="${name}"><option value="">${defaultLabel}</option>
    ${options.map((option) => {
      const [key, label] = Array.isArray(option) ? option : [option, option];
      return `<option value="${key}"${current === key ? " selected" : ""}>${label}</option>`;
    }).join("")}
  </select></label>`;
}

function forecastInputTests(rows, sport) {
  const tests = (rows ?? []).filter((row) => row.sport === sport);
  const families = {moneyline: "Winner", spread: "Spread", total: "Total"};
  const statuses = {collecting: "Collecting results", outperformed: "Beat both in paired testing",
    insufficient_evidence: "Improvement unproven"};
  return `<details class="panel health-drawer" data-results-drawer="initial-tests"><summary>Initial forecast input tests</summary>
    <p class="inline-note result-record-note">Tests compare recent pace and verified player availability against the current model and the same-time Polymarket midpoint. Each forecast is saved before the game.</p>
    ${tests.length ? `<div class="scroll-table"><table>
      <thead><tr><th scope="col">Market</th><th scope="col">Matched games</th><th scope="col">Pace</th><th scope="col">Availability</th>
        <th scope="col">Test error</th><th scope="col">Current model error</th><th scope="col">Polymarket error</th><th scope="col">Status</th></tr></thead>
      <tbody>${tests.map((row) => `<tr><th scope="row">${safe(families[row.family] ?? row.family)}</th>
        <td>${safe(row.games)} <span class="inline-note">(${safe(row.min_games)} needed)</span></td>
        <td>${safe(row.pace_games)}</td><td>${safe(row.availability_games)}</td>
        <td>${stat(row.metrics?.challenger?.brier)}</td><td>${stat(row.metrics?.live?.brier)}</td><td>${stat(row.metrics?.polymarket?.brier)}</td>
        <td>${safe(statuses[row.status] ?? "Collecting results")}</td></tr>`).join("")}</tbody>
      </table></div><p class="inline-note">Lower error is better. Pace and availability counts show the matched games that had each input.</p>`
      : '<p class="inline-note">The first paired results appear here after the new forecasts settle.</p>'}
  </details>`;
}

const experimentNames = {
  pace: "Recent pace", availability: "Player availability", both: "Pace and availability",
  qb: "Quarterback change", weather: "Weather", shot_mix: "Shot mix", rotation: "Rotation",
};

function pairedScores(metrics) {
  return `${kpiMetric(metrics?.brier, 4)} / ${kpiMetric(metrics?.log_loss, 4)}`;
}

function shadowExperiments(rows, sport) {
  const games = (rows ?? []).filter((row) => row.sport === sport);
  const rowsHtml = games.flatMap((game) => {
    const label = gameLineTracks.find(([key]) => key === game.family)?.[1] ?? game.family;
    return Object.entries(game.variants ?? {}).map(([key, trial]) => `<tr>
      <th scope="row">${safe(label)}</th><td>${safe(experimentNames[key] ?? key.replaceAll("_", " "))}</td>
      <td>${counted(trial.games)} matched <span class="inline-note">· ${counted(trial.triggered_games)} with input</span></td>
      <td>${pairedScores(trial.metrics?.market_residual)}</td><td>${pairedScores(trial.metrics?.independent)}</td>
      <td>${pairedScores(trial.metrics?.live)}</td><td>${pairedScores(trial.metrics?.polymarket)}</td>
      <td>${pairedScores(trial.metrics?.calibrated_market)}</td></tr>`);
  }).join("");
  return `<details class="panel health-drawer" data-results-drawer="forecast-experiments"><summary>Forecast experiments</summary>
    <p class="inline-note result-record-note">Each test runs before the game. Scores show Brier error and log loss on the same settled markets. Lower is better.</p>
    ${rowsHtml ? `<div class="scroll-table"><table><thead><tr>
      <th scope="col">Market</th><th scope="col">Test input</th><th scope="col">Games</th>
      <th scope="col">Test with Polymarket</th><th scope="col">Test on its own</th>
      <th scope="col">Current model</th><th scope="col">Polymarket midpoint</th><th scope="col">Calibrated midpoint</th>
      </tr></thead><tbody>${rowsHtml}</tbody></table></div>` : '<p class="inline-note">Waiting for the first pregame tests.</p>'}
  </details>`;
}

function quoteObservations(data) {
  return `<details class="panel health-drawer" data-results-drawer="observations"><summary>Pregame data coverage</summary>
    ${data?.games ? `<p class="inline-note result-record-note">${counted(data.games)} games logged · ${counted(data.with_market)} with matched markets · ${counted(data.freeze_missed)} missed freezes.</p>
      <div class="scroll-table"><table><thead><tr><th scope="col">Before game</th><th scope="col">Games captured</th>
      <th scope="col">With quotes</th><th scope="col">With availability</th><th scope="col">With book data</th>
      <th scope="col">Avg. quote time off target</th></tr></thead>
      <tbody>${["60", "30", "15", "5"].map((window) => {
        const slot = data.windows?.[window] ?? {};
        return `<tr><th scope="row">${window} min</th><td>${counted(slot.games)}</td><td>${counted(slot.with_quote)}</td>
          <td>${counted(slot.with_availability)}</td><td>${counted(slot.with_book)}</td>
          <td>${finite(slot.mean_absolute_offset_seconds) ? `${decimal(slot.mean_absolute_offset_seconds / 60)} min` : DASH}</td></tr>`;
      }).join("")}</tbody></table></div>` : '<p class="inline-note">Pregame observations will appear as markets and reports are captured.</p>'}
  </details>`;
}

function propExperiments(rows, sport) {
  const tests = (rows ?? []).filter((item) => item.sport === sport);
  const benchmarks = [["live", "Current model"], ["polymarket", "Polymarket midpoint"],
    ["calibrated_midpoint", "Calibrated midpoint"]];
  return `<details class="panel health-drawer" data-results-drawer="prop-tests"><summary>Player prop experiments</summary>
    <p class="inline-note result-record-note">Tests compare the new player forecast with each baseline on the same contracts. Positive changes in Brier error and log loss favor the test. Props from the same game share one comparison.</p>
    ${tests.length ? `<div class="scroll-table"><table><thead><tr><th scope="col">Prop</th>
      <th scope="col">Games tested</th><th scope="col">Settled sample</th>
      ${benchmarks.map(([, label]) => `<th scope="col">${label}</th>`).join("")}</tr></thead>
      <tbody>${tests.map((test) => `<tr><th scope="row">${safe(marketName(test.family))}</th>
        <td>${counted(test.forecast_games)} of ${counted(test.eligible_games)}</td>
        <td>${counted(test.games)} games · ${counted(test.settled_markets)} props</td>
        ${benchmarks.map(([key]) => `<td>${kpiMetric(test.versus?.[key]?.brier_improvement, 4)} / ${kpiMetric(test.versus?.[key]?.log_loss_improvement, 4)}</td>`).join("")}
        </tr>`).join("")}</tbody></table></div>` : '<p class="inline-note">Waiting for the first eligible pregame prop forecasts.</p>'}
  </details>`;
}

export function resultsShell(index, sport, filters, hasProps) {
  const health = index?.health?.[sport];
  return `<div class="section-stack">
    ${gameLineRecords(index, sport)}
    ${disagreements(index?.disagreements?.[sport])}
    <details class="panel health-drawer" data-results-drawer="postgame-rarity"><summary>Was That Weird?</summary>
      <p class="inline-note result-record-note">Recent final scores compared with the frozen pregame simulations.</p>
      <div id="postgame-rarity-entries" aria-live="polite"></div>
    </details>
    ${paperScorecard(index?.after_cost?.[sport], index?.paper_execution?.[sport],
      index?.summary?.some((row) => row.sport === sport) ? summaryHtml(index, sport) : "")}
    <section class="panel" aria-labelledby="market-ledger-title">
      <div class="section-title"><h2 id="market-ledger-title" tabindex="-1">Market ledger</h2></div>
      <p class="inline-note result-record-note">The ledger includes both sides of each archived market.</p>
      <form class="filters" id="ledger-filters" role="search">
        <label class="field search">Search ledger<input type="search" name="search" value="${safe(filters.search)}" placeholder="Team, player, or contract"></label>
        ${filterSelect("category", "Market", "All markets", ["Game Lines", ...gameLineTracks, ...(hasProps ? ["Player Props"] : [])], filters.category)}
        ${filterSelect("tier", "Tier", "All tiers", TIERS, filters.tier)}
        ${filterSelect("grade", "Grade", "All grades", GRADES, filters.grade)}
      </form>
      <div id="ledger-entries" aria-live="polite"></div>
    </section>
    <details class="panel health-drawer" data-results-drawer="health"><summary>Model Health</summary>${calibrationChart(health, filters, hasProps)}${modelHealth(health)}</details>
    ${shadowExperiments(index?.shadow_experiments, sport)}
    ${hasProps ? propExperiments(index?.prop_shadow, sport) : ""}
    ${quoteObservations(index?.observations?.[sport])}
    ${forecastInputTests(index?.shadow, sport)}
  </div>`;
}

export function updateResults(root, rows, index, sport, filters, archive) {
  bindCalibration(root, index?.health?.[sport], filters);
  const rarity = root.querySelector("#postgame-rarity-entries");
  if (rarity) {
    const rendered = recentPostgameRarity(rows, archive.loading);
    if (rarity.dataset.signature !== rendered) {
      rarity.innerHTML = rendered;
      rarity.dataset.signature = rendered;
    }
  }
  const table = root.querySelector("#ledger-entries");
  if (table) {
    const updated = tableHtml(rows, filters, archive.loading, archive.remaining, archive.error);
    if (table.dataset.signature !== updated) {
      const activePage = table.contains(document.activeElement) ? document.activeElement?.dataset : null;
      table.innerHTML = updated;
      table.dataset.signature = updated;
      if (activePage?.page) {
        table.querySelector(`[data-page="${Number(activePage.page)}"]:not(:disabled)`)?.focus();
      }
    }
  }
}
