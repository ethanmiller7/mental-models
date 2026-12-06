import {CENTRAL, DASH, externalUrl, finite, loadFeed, safe, validDate} from "./data.mjs";

const PAGE_SIZE = 40;
const REFRESH_AFTER = 15 * 60_000;
const UPDATED = new Intl.DateTimeFormat("en-US", {timeZone: CENTRAL, month: "short", day: "numeric", year: "numeric"});
const NUMBER = new Intl.NumberFormat("en-US", {maximumFractionDigits: 2});
const PERCENT = new Intl.NumberFormat("en-US", {style: "percent", maximumFractionDigits: 2});
const byName = new Intl.Collator("en-US", {sensitivity: "base", numeric: true});
const groups = [["teams", "Teams"], ["players", "Players"]];

function searchText(value) {
  return String(value ?? "").normalize("NFD").replace(/\p{Diacritic}/gu, "")
    .toLowerCase().replace(/[^\p{L}\p{N}]+/gu, " ").trim();
}

function displayValue(value, metric) {
  if (!finite(value)) return DASH;
  return (metric?.format === "percent" ? PERCENT : NUMBER).format(value);
}

function valueFor(row, metric) {
  return row.stats?.[metric?.key];
}

function rankRows(group, metric) {
  const order = metric?.direction === "asc" ? 1 : -1;
  const entries = group.rows.map((row, index) => ({row, index, value: valueFor(row, metric), rank: null,
    search: searchText([row.name, row.abbr, row.team, row.team_abbr, row.position, row.group, row.conference]
      .filter(Boolean).join(" "))}));
  entries.sort((left, right) => {
    if (finite(left.value) && finite(right.value) && left.value !== right.value) return order * (left.value - right.value);
    if (finite(left.value) !== finite(right.value)) return finite(left.value) ? -1 : 1;
    return byName.compare(left.row.name, right.row.name) || left.index - right.index;
  });
  for (const [i, entry] of entries.entries()) {
    if (!finite(entry.value)) break;
    const prior = entries[i - 1];
    entry.rank = prior?.value === entry.value ? prior.rank : i + 1;
  }
  return entries;
}

function detailStats(group, row, id) {
  const values = group.metrics.map((metric) => {
    const value = valueFor(row, metric);
    if (!finite(value)) return `<div><dt>${safe(metric.label)}</dt><dd>${DASH}</dd></div>`;
    let rank = 1;
    for (const other of group.rows) {
      const compared = valueFor(other, metric);
      if (finite(compared) && (metric.direction === "asc" ? compared < value : compared > value)) rank += 1;
    }
    return `<div><dt>${safe(metric.label)}</dt><dd>${displayValue(value, metric)} <span>Rank ${rank}</span></dd></div>`;
  }).join("");
  return `<tr class="stats-details" id="${id}"><td colspan="3">
    ${values ? `<dl class="stats-values" aria-label="${safe(row.name)} season stats">${values}</dl>`
      : '<p class="inline-note">Season stats are unavailable.</p>'}</td></tr>`;
}

function resultTable(entries, group, metric, kind, expanded) {
  const sort = metric?.direction === "asc" ? "ascending" : "descending";
  return `<table class="stats-table">
    <thead><tr><th scope="col">Rank</th><th scope="col">${kind === "teams" ? "Team" : "Player"}</th>
    <th scope="col"${metric ? ` aria-sort="${sort}"` : ""}>${safe(metric?.label ?? "Value")}</th></tr></thead>
    <tbody>${entries.map((entry) => {
      const {row, rank, index, value} = entry;
      const detailId = `stats-detail-${index}`;
      const open = expanded === index;
      const subtitle = (kind === "players" ? [row.team, row.position, row.group] : [row.abbr, row.conference, row.group])
        .filter(Boolean).join(" · ");
      return `<tr><td class="stats-rank">${rank ?? DASH}</td><th scope="row">
        <button class="stats-entity" type="button" data-stats-row="${index}" aria-expanded="${open}"
          ${open ? `aria-controls="${detailId}"` : ""}>${safe(row.name)}<span class="stats-chevron" aria-hidden="true"></span></button>
        ${subtitle && subtitle !== row.name ? `<span class="stats-subtitle">${safe(subtitle)}</span>` : ""}</th>
        <td class="stats-number">${displayValue(value, metric)}</td></tr>
        ${open ? detailStats(group, row, detailId) : ""}`;
    }).join("")}</tbody></table>`;
}

function shell() {
  return `<section class="panel stats-view" data-stats-view aria-label="Season rankings">
      <div class="stats-intro" data-stats-intro hidden></div>
      <div class="stats-controls" data-stats-controls hidden>
        <div class="stats-groups" role="group" aria-label="Rankings by team or player">
          ${groups.map(([key, label]) => `<button type="button" data-stats-group="${key}">${label}</button>`).join("")}
        </div>
        <label class="field stats-search">Search <input type="search" data-stats-search autocomplete="off"></label>
        <label class="field stats-sort">Rank by <select data-stats-metric></select></label>
      </div>
      <p class="inline-note stats-warning" data-stats-warning hidden></p>
      <p class="stats-summary" data-stats-summary role="status"></p>
      <div class="scroll-table" data-stats-table></div>
      <div class="paging stats-pagination" data-stats-pagination hidden>
        <button class="control" type="button" data-stats-page="-1">Previous</button>
        <span data-stats-page-label></span>
        <button class="control" type="button" data-stats-page="1">Next</button>
      </div>
      <div class="stats-sources inline-note" data-stats-sources hidden></div>
    </section>`;
}

function validFeed(data, sport) {
  return data?.schema === 1 && data.sport === sport && groups.every(([key]) =>
    Array.isArray(data[key]?.rows) && Array.isArray(data[key]?.metrics));
}

function selection() {
  return {query: "", metric: null, page: 1, expanded: null};
}

export function createStatsView(view) {
  const cache = new Map();
  let mounted = null;

  const active = (sport) => mounted?.sport === sport && view.contains(mounted.root);

  function draw(sport) {
    if (!active(sport)) return;
    const {root} = mounted;
    const state = cache.get(sport);
    const {data, kind, filters, loading, error} = state;
    const fields = (name) => root.querySelector(`[data-stats-${name}]`);
    view.setAttribute("aria-busy", String(!data && !error));
    fields("intro").hidden = fields("controls").hidden = !data;
    const warning = fields("warning");
    warning.hidden = !error;
    warning.innerHTML = error ? `${data ? "Showing the last available snapshot." : "Stats are temporarily unavailable."}
      <button class="control" type="button" data-stats-retry>Retry</button>` : "";
    if (!data) {
      fields("summary").textContent = loading || !error ? "Loading season stats…" : "";
      return;
    }

    const info = [data.season && `Season ${data.season}`, data.scope,
      validDate(data.as_of) && `Updated ${UPDATED.format(new Date(data.as_of))}`].filter(Boolean);
    fields("intro").innerHTML = info.map((value) => `<span>${safe(value)}</span>`).join("");

    const group = data[kind];
    const filter = filters[kind];
    const defaultMetric = group.default_metric ?? (kind === "teams" ? "win_pct" : undefined);
    const metric = group.metrics.find(({key}) => key === filter.metric)
      ?? group.metrics.find(({key}) => key === defaultMetric) ?? group.metrics[0];
    root.querySelectorAll("[data-stats-group]").forEach((button) => {
      button.setAttribute("aria-pressed", String(button.dataset.statsGroup === kind));
    });
    const search = fields("search");
    if (search.value !== filter.query) search.value = filter.query;
    search.placeholder = kind === "teams" ? "Team or code" : "Name or team";

    const select = fields("metric");
    if (mounted.group !== group) {
      select.innerHTML = group.metrics.map(({key, label}) => `<option value="${safe(key)}">${safe(label)}</option>`).join("");
      select.disabled = group.metrics.length === 0;
      mounted.group = group;
    }
    select.value = metric?.key ?? "";

    if (state.rankingGroup !== group || state.rankingMetric !== metric) {
      state.ranking = rankRows(group, metric);
      state.rankingGroup = group;
      state.rankingMetric = metric;
    }
    const tokens = searchText(filter.query).split(" ").filter(Boolean);
    const results = tokens.length ? state.ranking.filter((entry) => tokens.every((token) => entry.search.includes(token))) : state.ranking;
    const pages = Math.max(1, Math.ceil(results.length / PAGE_SIZE));
    filter.page = Math.min(filter.page, pages);
    const start = (filter.page - 1) * PAGE_SIZE;
    const displayed = results.slice(start, start + PAGE_SIZE);
    fields("summary").textContent = results.length
      ? `Showing ${NUMBER.format(start + 1)}–${NUMBER.format(start + displayed.length)} of ${NUMBER.format(results.length)} ${kind}. Ranks include all entries with this stat.`
      : `No ${kind} ${tokens.length ? "match your search" : "in this snapshot"}.`;
    fields("table").innerHTML = results.length ? resultTable(displayed, group, metric, kind, filter.expanded) : "";
    fields("pagination").hidden = pages <= 1;
    fields("page-label").textContent = `Page ${filter.page} of ${pages}`;
    root.querySelector('[data-stats-page="-1"]').disabled = filter.page <= 1;
    root.querySelector('[data-stats-page="1"]').disabled = filter.page >= pages;

    const links = (Array.isArray(data.sources) ? data.sources : []).flatMap((source) => {
      const url = externalUrl(source?.url);
      return url && source.label ? [`<a href="${url}" target="_blank" rel="noopener noreferrer">${safe(source.label)}</a>`] : [];
    });
    fields("sources").hidden = links.length === 0;
    fields("sources").innerHTML = links.length ? `<span>Sources</span> ${links.join("")}` : "";
  }

  async function refresh(sport, force = false) {
    const state = cache.get(sport);
    if (!state || state.loading || (!force && Date.now() - state.requestedAt < REFRESH_AFTER)) return;
    state.loading = true;
    state.requestedAt = Date.now();
    if (force && state.error) {
      state.error = false;
      draw(sport);
    }
    try {
      const data = await loadFeed(`data/stats/${sport.toLowerCase()}.json`);
      if (!validFeed(data, sport)) throw new Error("Invalid stats feed");
      state.data = data;
      state.error = false;
      for (const filter of Object.values(state.filters)) filter.expanded = null;
    } catch {
      state.error = true;
    } finally {
      state.loading = false;
      draw(sport);
    }
  }

  function show(sport) {
    if (!cache.has(sport)) {
      cache.set(sport, {kind: "teams", data: null, loading: false, error: false, requestedAt: -Infinity,
        filters: {teams: selection(), players: selection()}});
    }
    if (active(sport)) return;
    view.innerHTML = shell();
    mounted = {sport, root: view.querySelector("[data-stats-view]")};
    draw(sport);
    void refresh(sport);
  }

  function change(event) {
    if (!mounted || !mounted.root.contains(event.target)) return;
    const {sport} = mounted;
    const state = cache.get(sport);
    const filter = state.filters[state.kind];
    if (event.type === "input" && event.target.hasAttribute("data-stats-search")) filter.query = event.target.value;
    else if (event.type === "change" && event.target.hasAttribute("data-stats-metric")) filter.metric = event.target.value;
    else return;
    filter.page = 1;
    filter.expanded = null;
    draw(sport);
  }

  view.addEventListener("input", change);
  view.addEventListener("change", change);
  view.addEventListener("click", (event) => {
    const button = event.target.closest("button");
    if (!button || !mounted || !mounted.root.contains(button)) return;
    const {sport, root} = mounted;
    const state = cache.get(sport);
    const {statsGroup, statsPage, statsRow} = button.dataset;
    if (button.hasAttribute("data-stats-retry")) {
      void refresh(sport, true);
      return;
    }
    if (statsGroup && Object.hasOwn(state.filters, statsGroup)) {
      state.kind = statsGroup;
      draw(sport);
      return;
    }
    const filter = state.filters[state.kind];
    if (statsPage) {
      filter.page = Math.max(1, filter.page + Number(statsPage));
      filter.expanded = null;
      draw(sport);
      if (button.disabled) root.querySelector("[data-stats-page]:not(:disabled)")?.focus({preventScroll: true});
    } else if (statsRow !== undefined) {
      const index = Number(statsRow);
      filter.expanded = filter.expanded === index ? null : index;
      draw(sport);
      root.querySelector(`[data-stats-row="${index}"]`)?.focus({preventScroll: true});
    }
  });

  return {show, refresh};
}
