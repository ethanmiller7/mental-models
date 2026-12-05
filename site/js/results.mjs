import {
  DASH, GRADES, TIERS, badge, dateStamp, decimal, edgeClass, edgeLabel, finite, marketCategory,
  marketFamily, normalizedTier, outcomeGrade, pct, routeLink, safe, stat, teamLabel,
} from "./data.mjs";
import {bindCalibration, calibrationChart} from "./calibration.mjs";
import {empty} from "./games.mjs";
import {paperScorecard} from "./paper.mjs";

const PAGE_SIZE = 50;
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

function winnerRecordHtml(index, sport) {
  const result = index?.winner_records?.[sport];
  if (!result) return '<p class="inline-note">Settled winner forecasts will appear here as final scores are verified.</p>';
  const sample = counted(result.wins) + counted(result.losses) + counted(result.pushes);
  return recordKpis([
    [record(result), "Win–Loss–Push"],
    [pct(winRate(result)), "Win rate"],
    [sample.toLocaleString(), "Settled forecasts"],
  ]);
}

function summaryHtml(index, sport, filters) {
  const rows = index?.winner_records ? index.summary ?? [] : [];
  const selected = rows.filter((row) => row.sport === sport
    && (!filters.category || categoryOf(row) === filters.category)
    && (!filters.tier || tierOf(row) === filters.tier));
  const total = aggregate(selected);
  if (!selected.length) return '<p class="inline-note">No settled plays for this view yet.</p>';
  const metrics = recordKpis([
    [record(total), "Win–Loss–Push"],
    [pct(winRate(total)), "Win rate"],
    [pct(returnRate(total)), "Paper ROI"],
  ]);
  const breakdown = selected.map((row) => `<tr>
    <td>${safe(categoryOf(row))}</td><td>${badge(tierOf(row)) || DASH}</td><td>${record(row)}</td>
    <td>${pct(winRate(row))}</td><td>${pct(returnRate(row))}</td>
    <td>${counted(row.voids)}</td><td>${counted(row.splits)}</td>
  </tr>`).join("");
  return `${metrics}
  <div class="scroll-table"><table><thead><tr><th scope="col">Market</th><th scope="col">Tier</th><th scope="col">W–L–P</th>
    <th scope="col">Win %</th><th scope="col">Paper ROI</th><th scope="col">Voids</th><th scope="col">Splits</th></tr></thead>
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
  return rows.filter((row) => {
    if (filters.category && categoryOf(row) !== filters.category) return false;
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
    const tracked = row.record_kind === "play" ? "Qualified play" : row.record_kind === "winner" ? "Model winner" : "";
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
    ${options.map((option) => `<option value="${option}"${current === option ? " selected" : ""}>${option}</option>`).join("")}
  </select></label>`;
}

function forecastInputTests(rows, sport) {
  const tests = (rows ?? []).filter((row) => row.sport === sport);
  const families = {moneyline: "Winner", spread: "Spread", total: "Total"};
  const statuses = {collecting: "Collecting results", outperformed: "Beat both in paired testing",
    insufficient_evidence: "Improvement unproven"};
  return `<details class="panel health-drawer"><summary>Forecast input tests</summary>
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

export function resultsShell(index, sport, filters, hasProps) {
  const health = index?.health?.[sport];
  return `<div class="section-stack">
    <section class="panel"><div class="section-title"><h2>Model winners</h2></div>
      <p class="inline-note result-record-note">One pregame winner forecast per matchup when a team had a model win chance above 50%.</p>
      ${winnerRecordHtml(index, sport)}
    </section>
    <section class="panel"><div class="section-title"><h2>Qualified plays</h2></div>
      <p class="inline-note result-record-note">The highest qualifying pregame edge per spread, total, or player prop market.</p>
      <div id="record-summary">${summaryHtml(index, sport, filters)}</div>
    </section>
    ${paperScorecard(index?.paper_execution?.[sport])}
    <section class="panel">
      <div class="section-title"><h2>Market ledger</h2></div>
      <p class="inline-note result-record-note">The ledger includes both sides of each archived market.</p>
      <form class="filters" id="ledger-filters" role="search">
        <label class="field search">Search ledger<input type="search" name="search" value="${safe(filters.search)}" placeholder="Team, player, or contract"></label>
        ${hasProps ? filterSelect("category", "Market", "All markets", ["Game Lines", "Player Props"], filters.category) : ""}
        ${filterSelect("tier", "Tier", "All tiers", TIERS, filters.tier)}
        ${filterSelect("grade", "Grade", "All grades", GRADES, filters.grade)}
      </form>
      <div id="ledger-entries" aria-live="polite"></div>
    </section>
    <details class="panel health-drawer"><summary>Model Health</summary>${calibrationChart(health, filters, hasProps)}${modelHealth(health)}</details>
    ${forecastInputTests(index?.shadow, sport)}
  </div>`;
}

export function updateResults(root, rows, index, sport, filters, archive) {
  bindCalibration(root, index?.health?.[sport], filters);
  const table = root.querySelector("#ledger-entries");
  const summary = root.querySelector("#record-summary");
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
  if (summary) summary.innerHTML = summaryHtml(index, sport, filters);
}
