import {
  DASH, GRADES, TIERS, badge, dateKey, dateStamp, decimal, edgeClass, edgeLabel, finite, marketCategory,
  marketFamily, normalizedTier, outcomeGrade, pct, routeLink, safe, stat, teamLabel,
} from "./data.mjs";
import {bindCalibration, calibrationChart} from "./calibration.mjs";
import {empty} from "./games.mjs";
import {marketName, paperScorecard} from "./paper.mjs";
import {RESULT_SIGNALS, matchesResultSignal, resultSignalRecords} from "./result-signals.mjs";

const PAGE_SIZE = 30;
const gameLineTracks = [["moneyline", "Moneyline"], ["spread", "Spread"], ["total", "Total"]];
const lineNames = {winner: "Moneyline", spread: "Spread", total: "Total"};
const lineOrder = {winner: 0, spread: 1, total: 2};
const propNames = {touchdowns_scored: "Anytime Touchdowns", first_td: "First Touchdown", team_first_td: "First Touchdown by Team",
  pass_attempts: "Passing Attempts", pass_completions: "Passing Completions", double_double: "Double-Double", triple_double: "Triple-Double"};
const touchdownScorerFamilies = new Set(["first_td", "team_first_td", "touchdowns_scored"]);
const mainPropPriceLimit = .90;
const propScopes = [["main", "Main record"], ["all", "All props"]];
const recordTiers = [...TIERS, "UNRATED"];
const gradeCounts = Object.fromEntries([["WIN", "wins"], ["LOSS", "losses"], ["PUSH", "pushes"],
  ["VOID", "voids"], ["SPLIT", "splits"], ["PENDING", "pending"]]);
const skipOutcomes = new Map([
  ["good_skip", {count: "good_skips", label: "Good skip"}],
  ["would_have_hit", {count: "would_have_hit", label: "Would have hit"}],
]);
const forecasts = [
  ["raw", "Raw Polymarket midpoint"], ["recalibrated", "Recalibrated midpoint"],
  ["independent", "Independent sports model"], ["blend", "Market-anchored blend"],
];

function categoryOf(row) {
  if (!row.player && !row.family && row.market === "Game") return "";
  return marketCategory(row);
}

function tierOf(row) {
  return normalizedTier(row.tier);
}

function recordTierOf(row) {
  const tier = tierOf(row).trim();
  return TIERS.includes(tier) ? tier : "UNRATED";
}

function matchup(row, showVisuals) {
  const teams = !row.away && !row.home ? safe(row.matchup ?? DASH)
    : `${teamLabel(row.away)}<span class="results-versus" aria-label="at">@</span>${teamLabel(row.home)}`;
  const label = row.matchup || [row.away, row.home].map((team) =>
    team?.name ?? team?.abbr ?? (typeof team === "string" ? team : "")).filter(Boolean).join(" vs. ");
  const link = showVisuals ? `<a class="source-link" href="${safe(routeLink(row.sport, "game", row.game_id, "visuals"))}"
    ${label ? `aria-label="Visuals for ${safe(label)}"` : ""}>Visuals</a>` : "";
  return `<div class="results-matchup">${teams}</div>${link}`;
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
  const records = gameLineTracks.map(([key, label]) => {
    const result = tracks[key] ?? (key === "moneyline" ? index?.winner_records?.[sport] : null) ?? {};
    return recordCard(key, label, result);
  });
  return `<div class="results-record-grid">${records.join("")}</div>`;
}

function recordCard(key, label, result) {
  const rate = winRate(result);
  const notes = [[result.pending, "pending"], [result.voids, "void"], [result.splits, "split"]]
    .filter(([count]) => count > 0).map(([count, note]) => `${count.toLocaleString()} ${note}`);
  const skips = finite(result.good_skips) && finite(result.would_have_hit)
    ? `<span class="result-record-skips">${result.good_skips.toLocaleString()} good ${result.good_skips === 1 ? "skip" : "skips"} · ${result.would_have_hit.toLocaleString()} would have hit</span>` : "";
  return `<button class="results-record" type="button" data-track-family="${safe(key)}">
    <span class="result-record-name">${safe(label)}</span>
    <strong>${record(result)}</strong><span class="result-record-label">Win–Loss–Push</span>
    <span class="result-record-meta">${finite(rate) ? `${pct(rate)} win rate` : "No win/loss decisions"}${notes.length ? ` · ${notes.join(" · ")}` : ""}</span>
    ${skips}
  </button>`;
}

function propFamily(row) {
  return String(row.family || "other").toLowerCase();
}

function propLabel(key) {
  return propNames[key] ?? marketName(key);
}

function inMainPropRecord(row) {
  return !touchdownScorerFamilies.has(propFamily(row)) && finite(row.face) && row.face > 0 && row.face < mainPropPriceLimit;
}

export function selectedResultRecords(index, sport, {mode, signal, propScope}) {
  const records = signal ? resultSignalRecords(index, sport, mode, signal)
    : (mode === "props" ? index?.prop_records : index?.line_records)?.[sport];
  return mode === "props" && propScope !== "all" ? records?.main : records;
}

function lineFamily(row) {
  const family = marketFamily(row);
  return family === "winner" ? "moneyline" : family;
}

function lineLabel(key) {
  return lineNames[key === "moneyline" ? "winner" : key] ?? marketName(key);
}

function isTrackedLine(row) {
  return row.line_track || row.record_kind === "winner";
}

function matchesLedgerSignal(row, props, signal) {
  const mainLine = row.main_line ?? gameLineTracks.some(([family]) => family === row.family);
  return (props || mainLine) && matchesResultSignal(row, signal);
}

function preferredProps(rows) {
  const markets = new Map();
  for (const row of rows) {
    if (categoryOf(row) !== "Player Props" || !finite(row.model) || row.model < 0 || row.model > 1) continue;
    const identity = row.market_id == null
      ? [row.player?.name ?? row.player, propFamily(row), row.market]
      : [String(row.market_id)];
    const key = JSON.stringify([row.sport, row.game_id, ...identity]);
    const prior = markets.get(key);
    if (!prior || row.model > prior.row.model) {
      markets.set(key, {row, tied: false});
    } else if (row.model === prior.row.model && row.contract !== prior.row.contract) {
      prior.tied = true;
    }
  }
  return [...markets.values()].filter(({tied}) => !tied).map(({row}) => row);
}

function loadedRecords(rows, props, signal, mainProps) {
  const familyOf = props ? propFamily : lineFamily;
  const candidates = rows.filter((row) => categoryOf(row) === (props ? "Player Props" : "Game Lines"));
  let selections = signal ? candidates.filter((row) => matchesLedgerSignal(row, props, signal))
    : props ? preferredProps(candidates) : candidates.filter(isTrackedLine);
  if (mainProps) selections = selections.filter(inMainPropRecord);
  const families = props ? [...new Set((mainProps ? selections : candidates).map(familyOf))] : gameLineTracks.map(([family]) => family);
  const stats = new Map(families.map((family) => [family, {family, total: {}, by_tier: {}}]));
  const total = {};
  const byTier = {};
  for (const row of selections) {
    const tier = recordTierOf(row);
    const stat = stats.get(familyOf(row));
    if (!stat) continue;
    const grade = gradeCounts[outcomeGrade(row.grade)];
    const skip = skipOutcomes.get(row.skip_outcome);
    for (const result of [total, (byTier[tier] ??= {}), stat.total, (stat.by_tier[tier] ??= {})]) {
      if (grade) result[grade] = counted(result[grade]) + 1;
      if (skip) result[skip.count] = counted(result[skip.count]) + 1;
    }
  }
  return {tiers: recordTiers, stats: [...stats.values()], total, by_tier: byTier};
}

function tierRecord(recordGroup, tier) {
  return (tier ? recordGroup.by_tier?.[tier] : recordGroup.total) ?? {};
}

function winsLosses(result) {
  return `${counted(result.wins).toLocaleString()}–${counted(result.losses).toLocaleString()}`;
}

function otherOutcomes(result) {
  const counts = [[result.pushes, "Push"], [result.splits, "Split"], [result.voids, "Void"]];
  if (result.good_skips > 0) counts.push([result.good_skips, result.good_skips === 1 ? "Good skip" : "Good skips"]);
  if (result.would_have_hit > 0) counts.push([result.would_have_hit, "Would have hit"]);
  return counts.map(([value, label]) => `<span><b>${counted(value).toLocaleString()}</b> ${label}</span>`).join("");
}

function signalFilters(current) {
  const filters = [{id: "", label: "All forecasts"}, ...RESULT_SIGNALS];
  return `<div class="results-signal-panel">
    <p class="results-signal-heading" id="results-signal-heading">Highlights</p>
    <div class="results-signal-filters" role="group" aria-labelledby="results-signal-heading">
      ${filters.map(({id, label}) => `<button type="button" class="results-signal-filter" data-result-signal="${safe(id)}"
        aria-pressed="${current === id}" aria-controls="ledger-entries">${safe(label)}</button>`).join("")}
    </div>
  </div>`;
}

function resultsBreakdown(records, stats, filters, archived, loading) {
  const {tier, category, signal = "", mode, propScope = "main"} = filters;
  const props = mode === "props";
  const label = props ? propLabel : lineLabel;
  const total = tierRecord(records, tier);
  const entries = Object.values(gradeCounts).reduce((count, key) => count + counted(total[key]), 0);
  const note = signal ? "Counts matching contract sides. A side can appear in more than one highlight."
    : props ? "Counts the side with the higher pregame Model % for each prop."
      : "Counts tracked main moneyline, spread, and total forecasts.";
  const metrics = recordKpis([
    [winsLosses(total), "Win–Loss"], [pct(winRate(total)), "Win rate"],
    [entries.toLocaleString(), signal ? "Matching sides" : props ? "Archived props" : "Archived forecasts"],
  ]);
  const tiers = [["", "All tiers"], ...records.tiers.map((name) => [name, name])];
  const rows = stats.map(({family, ...counts}) => {
    const result = tierRecord(counts, tier);
    const pending = counted(result.pending).toLocaleString();
    return `<tr><th scope="row"><button type="button" class="prop-breakdown-stat" data-prop-stat="${safe(family)}"
      aria-pressed="${category === family}" aria-controls="ledger-entries">${safe(label(family))}</button></th>
      <td>${winsLosses(result)}</td><td>${pct(winRate(result))}</td>
      <td class="prop-breakdown-outcomes">${otherOutcomes(result)}<span class="prop-breakdown-mobile-pending"><b>${pending}</b> Pending</span></td>
      <td class="prop-breakdown-pending">${pending}</td></tr>`;
  }).join("");
  return `<header class="prop-breakdown-header"><h3 id="prop-breakdown-title">${props ? "Prop breakdown" : "Game line breakdown"}</h3>
    <p class="inline-note prop-breakdown-note">${archived ? "Full archive" : "Loaded archive results only"}. ${note} Win rate uses wins and losses.</p>
  </header>
  ${props ? `<div class="results-mode prop-record-scope" role="group" aria-label="Player prop record">
    ${propScopes.map(([key, label]) => `<button type="button" data-prop-scope="${key}" aria-pressed="${propScope === key}"
      aria-controls="ledger-entries">${label}</button>`).join("")}
  </div>
  <p class="inline-note prop-breakdown-note">${propScope === "all"
    ? "Includes all pregame price levels and touchdown scorer props."
    : `Uses a verified pregame Polymarket price below ${pct(mainPropPriceLimit)}. First and anytime touchdown scorer props appear in All props.`}</p>` : ""}
  ${signalFilters(signal)}
  <div class="prop-breakdown-tiers" role="group" aria-label="Result tier">
    ${tiers.map(([value, label]) => `<button type="button" class="prop-breakdown-tier" data-prop-tier="${safe(value)}"
      aria-pressed="${tier === value}">${safe(label)}</button>`).join("")}
  </div>
  <div class="prop-breakdown-overview">${metrics}</div>
  ${rows ? `<div class="prop-breakdown-table-wrap scroll-table"><table class="prop-breakdown-table" aria-labelledby="prop-breakdown-title">
    <thead><tr><th scope="col">${props ? "Stat" : "Market"}</th><th scope="col">W–L</th><th scope="col">Win %</th>
      <th scope="col">Other outcomes</th><th scope="col" class="prop-breakdown-pending">Pending</th></tr></thead><tbody>${rows}</tbody></table></div>
    <p class="inline-note prop-breakdown-table-note">${props ? "Select a stat to view its individual props." : "Select a market to view its individual game lines."}</p>`
    : `<p class="inline-note prop-breakdown-empty">${loading ? "Loading results…" : "No archived results yet."}</p>`}`;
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
  const props = filters.mode === "props";
  const needle = filters.search.trim().toLowerCase();
  return rows.filter((row) => {
    const category = categoryOf(row);
    const family = props ? propFamily(row) : lineFamily(row);
    if (props !== (category === "Player Props")) return false;
    if (filters.category && family !== filters.category) return false;
    if (filters.signal && !matchesLedgerSignal(row, props, filters.signal)) return false;
    if (!props && !filters.signal && filters.scope === "tracked" && category && !isTrackedLine(row)
        && !(row.id && outcomeGrade(row.grade) === "PENDING" && lineNames[marketFamily(row)] && row.model > .5)) return false;
    const tier = recordTierOf(row);
    if (filters.tier && tier !== filters.tier) return false;
    if (filters.grade && outcomeGrade(row.grade) !== filters.grade) return false;
    if (!needle) return true;
    return [row.date, dateStamp(row.date ?? row.start), row.away?.name ?? row.away, row.away?.abbr,
      row.home?.name ?? row.home, row.home?.abbr, row.matchup, row.contract, row.player?.name ?? row.player,
      row.market, props ? propLabel(family) : lineLabel(family), row.tier, tier, row.grade, skipOutcomes.get(row.skip_outcome)?.label]
      .some((field) => String(field ?? "").toLowerCase().includes(needle));
  });
}

function propSelection(row) {
  const line = row.market || propLabel(propFamily(row));
  const side = row.contract;
  const threshold = line.match(/^(\d+(?:\.\d+)?)\+\s+(.+)$/);
  if (!side || side === line) return line;
  if (threshold && side === "Yes") return line;
  if (threshold && side === "No") return `Under ${threshold[1]} ${threshold[2]}`;
  return `${side} · ${line}`;
}

function entryHtml(row, props) {
  const family = props ? propFamily(row) : marketFamily(row);
  const statType = props ? propLabel(family) : lineNames[family];
  const propPlayer = row.player?.name ?? row.player;
  const selection = props ? propSelection(row) : row.contract || row.market || DASH;
  const grade = outcomeGrade(row.grade);
  const scoreResult = row.actual && typeof row.actual === "object" && finite(row.actual.home) && finite(row.actual.away);
  const hasFinalTotal = !props && family === "total" && finite(row.actual?.total);
  const binaryProp = props && ["double_double", "triple_double"].includes(family) && [0, 1].includes(row.actual);
  const actual = binaryProp ? (row.actual === 1 ? "Yes" : "No")
    : props && scoreResult ? DASH : actualValue(hasFinalTotal ? row.actual.total : row.actual);
  const actualLabel = hasFinalTotal ? "Final total" : !props && scoreResult ? "Final (away–home)" : "Actual";
  const hasProbabilities = [row.model, row.face, row.edge].some(finite);
  const tierName = recordTierOf(row);
  const tier = hasProbabilities && tierName === "UNRATED" ? '<span class="badge">UNRATED</span>' : badge(tierName, row.edge);
  const signals = RESULT_SIGNALS.filter(({id}) => matchesLedgerSignal(row, props, id));
  const officialSelection = isTrackedLine(row) ? "Tracked forecast"
    : row.record_kind === "play" ? "Recorded pick" : "";
  const skip = skipOutcomes.get(row.skip_outcome);
  const detailKey = JSON.stringify([row.game_id, row.player?.name ?? row.player, row.family, row.market, row.contract]);
  return `<li class="results-pick"${signals.length ? ` data-signal="${safe(signals[0].id)}"` : ""}>
    <div class="results-pick-selection">
      ${statType ? `<span class="results-pick-type">${safe(statType)}</span>` : ""}
      ${propPlayer ? `<strong>${safe(propPlayer)}</strong><span>${safe(selection)}</span>` : `<strong>${safe(selection)}</strong>`}
      ${!props && officialSelection ? `<span class="results-selection-note">${officialSelection}</span>` : ""}
      ${signals.length ? `<div class="results-signal-badges">${signals.map(({id, label}) =>
        `<span class="results-signal-badge" data-signal="${safe(id)}">${safe(label)}</span>`).join("")}</div>` : ""}
    </div>
    <div class="results-pick-result">
      <div class="results-pick-badges">${gradeBadge(grade)}${skip
        ? `<span class="badge results-skip ${row.skip_outcome === "good_skip" ? "results-good-skip" : "results-would-have-hit"}">${skip.label}</span>` : ""}</div>
      ${actual !== DASH ? `<span>${actualLabel} <strong>${actual}</strong></span>` : ""}
    </div>
    ${hasProbabilities || tier ? `<details class="results-pick-details" data-result-detail="${safe(detailKey)}">
      <summary>Pregame details</summary>
      <dl>
        <div><dt>Model</dt><dd>${pct(row.model)}</dd></div>
        <div><dt>Polymarket</dt><dd>${pct(row.face)}</dd></div>
        ${family === "winner" && !signals.length ? "" : `<div><dt>Edge</dt><dd class="choice-edge ${edgeClass(row.edge)}">${edgeLabel(row.edge)}</dd></div>`}
        ${tier ? `<div><dt>Tier</dt><dd>${tier}</dd></div>` : ""}
      </dl>
    </details>` : ""}
  </li>`;
}

function pickOrder(left, right, props) {
  if (!props) return (lineOrder[marketFamily(left)] ?? 3) - (lineOrder[marketFamily(right)] ?? 3);
  const player = (row) => String(row.player?.name ?? row.player ?? "");
  return propLabel(propFamily(left)).localeCompare(propLabel(propFamily(right))) || player(left).localeCompare(player(right));
}

function gameEntries(rows, props) {
  const days = new Map();
  for (const row of rows) {
    const day = row.date || dateKey(row.start);
    if (!days.has(day)) days.set(day, new Map());
    const games = days.get(day);
    if (!games.has(row.game_id)) games.set(row.game_id, []);
    games.get(row.game_id).push(row);
  }
  return [...days].map(([day, games]) => `<section class="results-day">
    <h3>${dateStamp(day)}</h3>
    ${[...games.values()].map((picks) => {
      const first = picks[0];
      picks.sort((left, right) => pickOrder(left, right, props));
      const showVisuals = Boolean(first.sport && first.game_id != null && first.visuals_link === true);
      return `<article class="results-game">
        <header class="results-game-header">${matchup(first, showVisuals)}</header>
        <ul class="results-picks">${picks.map((row) => entryHtml(row, props)).join("")}</ul>
      </article>`;
    }).join("")}
  </section>`).join("");
}

function ledgerHtml(rows, filters, loading, remaining = 0, archiveError = false) {
  const props = filters.mode === "props";
  const shown = filterRows(rows, filters);
  const pages = Math.max(1, Math.ceil(shown.length / PAGE_SIZE));
  const page = Math.min(pages, Math.max(1, filters.page));
  const start = (page - 1) * PAGE_SIZE;
  const end = Math.min(start + PAGE_SIZE, shown.length);
  const pageRows = shown.slice(start, end);
  const status = shown.length ? `${(start + 1).toLocaleString()}–${end.toLocaleString()} of ${shown.length.toLocaleString()}${remaining ? " loaded" : ""}` : "";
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
  if (pageRows.length) return `${gameEntries(pageRows, props)}${foot}`;
  if (loading) return foot;
  const narrowed = filters.search || filters.grade || filters.tier || filters.category || filters.signal;
  const missing = narrowed ? empty("No matching entries", "Try a different search or filter.") : props
    ? empty("No player prop results yet", "Started games with saved player prop lines appear here.")
    : empty("No game line results yet", "Started games appear here while their grades are pending.");
  return `${missing}${foot}`;
}

function filterSelect(name, title, defaultLabel, options, current) {
  return `<label class="field">${title}<select name="${name}"><option value="">${defaultLabel}</option>
    ${options.map((option) => {
      const [key, label] = Array.isArray(option) ? option : [option, option];
      return `<option value="${safe(key)}"${current === key ? " selected" : ""}>${safe(label)}</option>`;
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

function ensembleResults(index, sport, props) {
  const rows = (props ? index?.prop_ensemble : index?.line_ensemble)?.filter((row) => row.sport === sport) ?? [];
  const headers = props ? ["Prop", "Forecast games", "Settled games", "vs. Polymarket", "vs. current model", "Gross paper ROI"]
    : ["Market", "Forecast games", "Matched checkpoint", "Ensemble", "Current model", "Polymarket", "5+ pp graded", "Gross paper ROI"];
  const comparisons = (row, baseline) => {
    const scores = row.versus?.[baseline];
    if (!scores?.games) return DASH;
    return `${kpiMetric(scores.brier_improvement, 4)} / ${kpiMetric(scores.log_loss_improvement, 4)} (${counted(scores.games)} games)`;
  };
  const table = rows.map((row) => {
    const name = marketName(row.family);
    if (props) return `<tr><th scope="row">${safe(name)}</th><td>${counted(row.forecast_games)} of ${counted(row.eligible_games)}</td>
      <td>${counted(row.games)}</td><td>${comparisons(row, "polymarket")}</td><td>${comparisons(row, "live")}</td>
      <td>${pct(row.gross_paper?.roi)} (${counted(row.gross_paper?.games)} games)</td></tr>`;
    return `<tr><th scope="row">${safe(name)}</th><td>${counted(row.forecast_games)} of ${counted(row.quoted_games)} quoted
      ${row.baseline_only_games ? `<span class="inline-note">· ${counted(row.baseline_only_games)} baseline only</span>` : ""}</td>
      <td>${counted(row.gate_games)}/${counted(row.min_games)} · ${counted(row.games)} total</td>
      <td>${pairedScores(row.metrics?.candidate)}</td><td>${pairedScores(row.metrics?.live)}</td>
      <td>${pairedScores(row.metrics?.polymarket)}</td><td>${counted(row.flags?.settled_games)}</td>
      <td>${pct(row.flags?.roi)} (${counted(row.flags?.settled_priced_games)} games)</td></tr>`;
  }).join("");
  return `<details class="panel health-drawer" data-results-drawer="independent-ensemble"><summary>Independent ensemble · shadow</summary>
    <p class="inline-note result-record-note">${props
      ? "Scores compare decisive prop results for players who participated. Positive Brier and log-loss differences favor the ensemble. Props from one matchup count as one game."
      : "Brier error and log loss use the same settled games. Lower scores are better. The 50-game mark is a review checkpoint."}
      Gross paper returns use recorded prices for research gaps of at least five percentage points.</p>
    ${rows.length ? `<div class="scroll-table"><table><thead><tr>${headers.map((name) => `<th scope="col">${name}</th>`).join("")}
      </tr></thead><tbody>${table}</tbody></table></div>` : '<p class="inline-note">Waiting for eligible pregame receipts.</p>'}
  </details>`;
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
  const trialNames = {
    "nba-recent-minutes-v1": "Recent team minutes",
    "nfl-starter-attempts-v1": "Confirmed starter workload",
    "nfl-confirmed-active-v1": "Confirmed active status",
  };
  const benchmarks = [["live", "Current model"], ["polymarket", "Polymarket midpoint"],
    ["calibrated_midpoint", "Calibrated midpoint"]];
  if (tests.some((item) => item.version === "nba-recent-minutes-v1")) benchmarks.unshift(["paired_control", "Same-draw control"]);
  return `<details class="panel health-drawer" data-results-drawer="prop-tests"><summary>Player prop experiments</summary>
    <p class="inline-note result-record-note">Tests compare the new player forecast with each baseline on the same contracts. Positive changes in Brier error and log loss favor the test. Props from the same game share one comparison.</p>
    ${tests.length ? `<div class="scroll-table"><table><thead><tr><th scope="col">Prop</th>
      <th scope="col">Games tested</th><th scope="col">Settled sample</th>
      ${benchmarks.map(([, label]) => `<th scope="col">${label}</th>`).join("")}</tr></thead>
      <tbody>${tests.map((test) => `<tr><th scope="row">${safe(marketName(test.family))}${trialNames[test.version]
        ? ` <span class="inline-note">· ${trialNames[test.version]}</span>` : ""}</th>
        <td>${counted(test.forecast_games)} of ${counted(test.eligible_games)}</td>
        <td>${counted(test.games)} games · ${counted(test.settled_markets)} props</td>
        ${benchmarks.map(([key]) => `<td>${kpiMetric(test.versus?.[key]?.brier_improvement, 4)} / ${kpiMetric(test.versus?.[key]?.log_loss_improvement, 4)}</td>`).join("")}
        </tr>`).join("")}</tbody></table></div>` : '<p class="inline-note">Waiting for the first eligible pregame prop forecasts.</p>'}
  </details>`;
}

export function resultsShell(index, sport, filters, hasProps) {
  const health = index?.health?.[sport];
  const props = filters.mode === "props" && hasProps;
  const modes = [["lines", "Game Lines"], ["props", "Player Props"]];
  return `<div class="section-stack results-layout">
    ${hasProps ? `<div class="results-mode" role="group" aria-label="Result type">
      ${modes.map(([key, label]) => `<button type="button" data-results-mode="${key}" aria-pressed="${key === (props ? "props" : "lines")}">${label}</button>`).join("")}
    </div>` : ""}
    <section class="panel results-section" aria-labelledby="market-ledger-title">
      <div class="section-title"><h2 id="market-ledger-title" tabindex="-1">${props ? "Player prop results" : "Game line results"}</h2></div>
      <p class="inline-note results-skip-note">For Pass and Caution forecasts above 50%, a loss earns a Good skip and a win shows as Would have hit.</p>
      ${!props && !index?.line_records?.[sport] && (index?.game_line_tracks?.[sport] || index?.winner_records?.[sport])
        ? `<div class="results-records">${gameLineRecords(index, sport)}</div>` : ""}
      <section class="prop-breakdown" id="prop-record-entries" aria-labelledby="prop-breakdown-title"></section>
      <h3 id="result-ledger-title" tabindex="-1">${props ? "Individual props" : "Individual game lines"}</h3>
      <form class="filters results-filters" id="ledger-filters" role="search">
        <label class="field search">Search<input type="search" name="search" value="${safe(filters.search)}" placeholder="${props ? "Player, team, or line" : "Team, date, or line"}"></label>
        ${filterSelect("category", props ? "Stat" : "Market", props ? "All stats" : "All game lines", props ? [] : gameLineTracks, filters.category)}
        ${props ? "" : filterSelect("scope", "Show", "All contract sides", [["tracked", "Tracked forecasts"]], filters.scope)}
        ${filterSelect("tier", "Tier", "All tiers", recordTiers, filters.tier)}
        ${filterSelect("grade", "Grade", "All grades", GRADES, filters.grade)}
      </form>
      <div id="ledger-entries" aria-live="polite"></div>
    </section>
    <details class="panel health-drawer results-paper" data-results-drawer="paper"><summary>Paper results</summary>
      ${paperScorecard(index?.after_cost?.[sport], index?.paper_execution?.[sport],
        index?.summary?.some((row) => row.sport === sport) ? summaryHtml(index, sport) : "")}
    </details>
    <details class="panel health-drawer" data-results-drawer="health"><summary>Model Health</summary>${calibrationChart(health, filters, hasProps)}${modelHealth(health)}</details>
    ${ensembleResults(index, sport, props)}
    ${shadowExperiments(index?.shadow_experiments, sport)}
    ${hasProps ? propExperiments(index?.prop_shadow, sport) : ""}
    ${quoteObservations(index?.observations?.[sport])}
    ${forecastInputTests(index?.shadow, sport)}
  </div>`;
}

export function updateResults(root, rows, index, sport, filters, archive) {
  bindCalibration(root, index?.health?.[sport], filters);
  const {mode, signal} = filters;
  const props = mode === "props";
  const mainProps = props && filters.propScope !== "all";
  const archivedRows = archive.rows ?? rows;
  const lineRecords = index?.line_records?.[sport];
  let resultRows = rows;
  if (signal) {
    resultRows = archivedRows;
  } else if (props) {
    resultRows = preferredProps(rows);
  } else if (lineRecords && filters.scope === "tracked") {
    const archivedGames = new Set(archivedRows.map((row) => row.game_id));
    resultRows = rows.filter((row) => row.line_track || !archivedGames.has(row.game_id) || !categoryOf(row));
  }
  if (mainProps) resultRows = resultRows.filter(inMainPropRecord);
  const records = root.querySelector("#prop-record-entries");
  if (records) {
    const archived = selectedResultRecords(index, sport, filters);
    const breakdown = archived ?? loadedRecords(archivedRows, props, signal, mainProps);
    const stats = props ? [...breakdown.stats].sort((a, b) => propLabel(a.family).localeCompare(propLabel(b.family))) : breakdown.stats;
    const rendered = resultsBreakdown(breakdown, stats, filters, Boolean(archived), archive.loading);
    if (records.dataset.signature !== rendered) {
      const focus = records.contains(document.activeElement) ? document.activeElement?.dataset : null;
      records.innerHTML = rendered;
      records.dataset.signature = rendered;
      if (focus) {
        const key = ["propScope", "resultSignal", "propTier", "propStat"].find((name) => Object.hasOwn(focus, name));
        if (key) [...records.querySelectorAll("button")].find((button) => button.dataset[key] === focus[key])?.focus({preventScroll: true});
      }
    }
    const statFilter = root.querySelector('#ledger-filters select[name="category"]');
    const label = props ? propLabel : lineLabel;
    const options = `<option value="">${props ? "All stats" : "All game lines"}</option>${stats.map(({family}) =>
      `<option value="${safe(family)}">${safe(label(family))}</option>`).join("")}`;
    if (statFilter.dataset.signature !== options) {
      statFilter.innerHTML = options;
      statFilter.dataset.signature = options;
    }
    statFilter.value = filters.category;
    root.querySelector('#ledger-filters select[name="tier"]').value = filters.tier;
    const scope = root.querySelector('#ledger-filters select[name="scope"]');
    if (scope) scope.closest("label").hidden = Boolean(signal);
  }
  const table = root.querySelector("#ledger-entries");
  if (table) {
    const updated = ledgerHtml(resultRows, filters, archive.loading, archive.remaining, archive.error);
    if (table.dataset.signature !== updated) {
      const activePage = table.contains(document.activeElement) ? document.activeElement?.dataset : null;
      const expanded = new Set([...table.querySelectorAll("[data-result-detail][open]")].map((detail) => detail.dataset.resultDetail));
      table.innerHTML = updated;
      table.dataset.signature = updated;
      for (const detail of table.querySelectorAll("[data-result-detail]")) detail.open = expanded.has(detail.dataset.resultDetail);
      if (activePage?.page) {
        table.querySelector(`[data-page="${Number(activePage.page)}"]:not(:disabled)`)?.focus();
      }
    }
  }
}
