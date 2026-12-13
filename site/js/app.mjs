import {
  DAILY_PLAY_TAB, DAILY_PLAY_TITLE, SPORTS, dailyPlayLink, dateKey, dateLabel, freezeView, hasStarted, loadFeed, readRoute, routeLink, rowsForPendingGames,
  scheduledForToday, sportName, timeLabel, validDate,
} from "./data.mjs";
import {bindChart, empty, gameCard, gameHub} from "./games.mjs";
import {splitMatchupFeed, splitMatchupUrl} from "./betting-splits.mjs";
import {resultsShell, selectedResultRecords, updateResults} from "./results.mjs";
import {homePage} from "./home.mjs";
import {dailyPlayResults, resultsDirectory} from "./daily-play.mjs";

const SLOT = 300_000;
const STALE_AFTER = 25 * 60_000;
const content = document.querySelector("#content");
const view = document.querySelector("#view");
const sports = document.querySelector("#sports");
const sportStrip = sports.closest(".sport-strip");
const brand = document.querySelector("#brand");
const globalResults = document.querySelector("#global-results-link");
const views = document.querySelector("#views");
const statusDot = document.querySelector("#status-dot");
const feedStatus = document.querySelector("#feed-status");
const rebuildIndicator = document.querySelector("#rebuild-indicator");
const heading = document.querySelector("#page-title");
const dateLine = document.querySelector("#date-line");
const announcement = document.querySelector("#announcement");
const splitsEndpoint = document.querySelector('meta[name="mental-models-splits-endpoint"]')?.content;
const defaultFilters = () => ({mode: "lines", category: "", scope: "tracked", propScope: "main", search: "", grade: "", tier: "", signal: "", page: 1});

let route = readRoute(location.hash);
let slate = null;
let slateFailed = false;
let fetching = false;
let lastFetch = 0;
let index = null;
let indexFailed = false;
let indexRequest = null;
let renderedHtml = "";
let renderedResults = null;
let matchupDetail = null;
let matchupRequest = null;
let matchupVisualState = null;
let matchupSplits = null;
let clockTimer;
let searchTimer;

const perSport = new Map(SPORTS.map(({id}) => [id, {
  filters: defaultFilters(), chunks: new Map(), pending: new Set(), required: 1, error: false,
}]));

const chosenSport = () => SPORTS.find(({id}) => id === route.sport);
const choices = () => slate?.games?.filter((game) => game.sport === route.sport) ?? [];
const selectedGame = () => route.view === "game" ? choices().find((game) => String(game.id) === route.id) : null;
const manifests = (sport) => index?.archives?.[sport] ?? [];
const onDailyResults = () => route.view === "global-results" && route.tab === DAILY_PLAY_TAB;

function filteredManifests(sport, filters) {
  const {mode, category, tier, signal, scope, propScope} = filters;
  const files = manifests(sport);
  if (!category && !tier && !signal && !(mode === "props" && propScope === "main")) return files;
  if (!signal && mode === "lines" && scope !== "tracked") return files;
  const records = selectedResultRecords(index, sport, filters);
  const group = category ? records?.stats?.find(({family}) => family === category) : records;
  const paths = tier ? group?.archive_paths_by_tier?.[tier] : group?.archive_paths;
  if (!Array.isArray(paths)) return files;
  const matching = new Set(paths);
  return files.filter(({path}) => matching.has(path));
}

function setStatus(now) {
  rebuildIndicator.hidden = slate?.rebuild?.mode !== "active";
  const updated = slate?.generated_at;
  const broadCheck = slate?.checked_at;
  const useBroadCheck = validDate(broadCheck) && (!validDate(updated) || new Date(broadCheck) > new Date(updated));
  const checked = useBroadCheck ? broadCheck : updated;
  if (slateFailed) {
    feedStatus.textContent = slate ? "Update delayed" : "Schedule unavailable";
    statusDot.dataset.state = "stale";
    return;
  }
  if (!validDate(checked)) {
    feedStatus.textContent = slate ? "Awaiting first update" : "Loading data";
    statusDot.dataset.state = "";
    return;
  }
  const delayed = now - new Date(checked).getTime() >= STALE_AFTER;
  const status = delayed ? "Last checked" : useBroadCheck ? "Checked" : "Updated";
  feedStatus.textContent = `${status} ${timeLabel(checked)}`;
  statusDot.dataset.state = delayed ? "stale" : "fresh";
  feedStatus.title = `${dateLabel(checked)} · ${timeLabel(checked)}`;
}

function renderNav() {
  const home = route.view === "home";
  const global = route.view === "global-results";
  sportStrip.hidden = home || global;
  views.hidden = home;
  if (home) brand.setAttribute("aria-current", "page");
  else brand.removeAttribute("aria-current");
  if (global) globalResults.setAttribute("aria-current", route.tab ? "location" : "page");
  else globalResults.removeAttribute("aria-current");
  for (const link of sports.querySelectorAll("[data-sport]")) {
    if (link.dataset.sport === route.sport) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  if (home) return;
  if (global) {
    views.setAttribute("aria-label", "Results views");
    views.innerHTML = `<a class="view-link" href="#/results"${!route.tab ? ' aria-current="page"' : ""}>Sports</a>
      <a class="view-link" href="${dailyPlayLink()}"${route.tab === DAILY_PLAY_TAB ? ' aria-current="page"' : ""}>${DAILY_PLAY_TITLE}</a>`;
    return;
  }
  views.setAttribute("aria-label", "Sport views");
  views.innerHTML = [["today", "Today’s Games"], ["results", "Results"]].map(([id, label]) =>
    `<a class="view-link" href="${routeLink(route.sport, id)}"${id === "results" ? ` aria-label="${sportName(route.sport)} Results"` : ""}${route.view === id ? ' aria-current="page"' : ""}>${label}</a>`).join("");
}

function setPropExpanded(button, expanded) {
  button.setAttribute("aria-expanded", String(expanded));
  const row = document.getElementById(button.getAttribute("aria-controls"));
  if (row) row.hidden = !expanded;
}

function replaceView(html) {
  if (!renderedResults && renderedHtml === html) return false;
  const expanded = view.querySelector('.prop-row-toggle[aria-expanded="true"]');
  const propId = expanded?.getAttribute("aria-controls");
  const restoreFocus = expanded?.contains(document.activeElement);
  renderedResults = null;
  renderedHtml = html;
  view.innerHTML = html;
  if (propId) {
    const button = view.querySelector(`.prop-row-toggle[aria-controls="${CSS.escape(propId)}"]`);
    if (button) {
      setPropExpanded(button, true);
      if (restoreFocus) button.focus({preventScroll: true});
    }
  }
  return true;
}

function renderMatchup(game, now) {
  const url = route.tab === "betting-splits" ? splitMatchupUrl(splitsEndpoint, game) : null;
  const reveal = matchupSplits?.url === url?.href ? matchupSplits : null;
  const hub = gameHub(game, route, now, chosenSport().props, {
    ...reveal, canLoad: Boolean(url) && game.status === "upcoming" && !hasStarted(game, now),
  });
  if (hub.tab !== "visuals") {
    const splitFocus = hub.tab === "betting-splits" && document.activeElement?.dataset?.action === "reveal-draftkings";
    if (replaceView(hub.html) && splitFocus) view.querySelector('[data-action="reveal-draftkings"]')?.focus({preventScroll: true});
    return;
  }
  const key = `${game.sport}/${game.id}`;
  if (matchupVisualState?.key !== key) matchupVisualState = {key, controls: new Map()};
  const previous = view.querySelector("[data-visual-game]");
  const controls = [["[data-score-detail]", "open"], ["[data-extra-charts]", "open"],
    ["#chart-kind", "value"], ["[data-movement-team]", "value"]];
  if (previous?.dataset.visualGame === key) {
    const pressed = previous.querySelector('[data-score-mode][aria-pressed="true"]');
    if (pressed) matchupVisualState.mode = pressed.dataset.scoreMode;
    for (const [selector, property] of controls) {
      const control = previous.querySelector(selector);
      if (control) matchupVisualState.controls.set(selector, control[property]);
    }
  }
  if (!replaceView(hub.html)) return;

  bindChart(view, game, hub.markets);
  const {mode} = matchupVisualState;
  if (mode) view.querySelector(`[data-score-mode="${CSS.escape(mode)}"][aria-pressed="false"]`)?.click();
  for (const [selector, property] of controls) {
    const control = view.querySelector(selector);
    const value = matchupVisualState.controls.get(selector);
    if (!control || value === undefined) continue;
    if (property === "open") {
      control.open = value;
    } else if (control.value !== value && [...control.options].some((option) => option.value === value)) {
      control.value = value;
      control.dispatchEvent(new Event("change"));
    }
  }
}

function renderResults(now) {
  const state = perSport.get(route.sport);
  if (!renderedResults || renderedResults.sport !== route.sport || renderedResults.index !== index
      || renderedResults.mode !== state.filters.mode) {
    const focus = view.contains(document.activeElement) ? document.activeElement : null;
    const selected = focus?.type === "search" ? [focus.selectionStart, focus.selectionEnd] : null;
    const openDrawers = new Set([...view.querySelectorAll("details[data-results-drawer][open]")].map((drawer) => drawer.dataset.resultsDrawer));
    view.innerHTML = resultsShell(index, route.sport, state.filters, chosenSport().props);
    renderedHtml = "";
    renderedResults = {sport: route.sport, index, mode: state.filters.mode};
    for (const drawer of view.querySelectorAll("details[data-results-drawer]")) {
      drawer.open = openDrawers.has(drawer.dataset.resultsDrawer);
    }
    if (focus && Object.hasOwn(state.filters, focus.name)) {
      const replacement = view.querySelector(`[name="${focus.name}"]`);
      replacement?.focus({preventScroll: true});
      if (selected && selected[0] !== null) replacement?.setSelectionRange(...selected);
    }
  }
  const files = manifests(route.sport);
  const loaded = files.filter((file) => state.chunks.get(file.path)?.version === file.version);
  const filtered = filteredManifests(route.sport, state.filters);
  const loadedPaths = new Set(loaded.map(({path}) => path));
  const archiveRows = loaded.flatMap((file) => state.chunks.get(file.path).rows)
    .filter((row) => hasStarted({start: row.start, status: row.status}, now));
  const seen = new Set(archiveRows.map((row) => String(row.game_id)));
  const pending = rowsForPendingGames(choices(), now, seen, index?.model_versions);
  const linkedGames = new Set(choices().filter((game) => game.details?.visuals).map((game) => String(game.id)));
  const rows = [...archiveRows, ...pending].sort((a, b) => Date.parse(b.start) - Date.parse(a.start))
    .map((row) => linkedGames.has(String(row.game_id)) ? {...row, visuals_link: true} : row);
  updateResults(view, rows, index, route.sport, state.filters, {
    rows: archiveRows,
    loading: Boolean(indexRequest || filtered.some(({path}) => state.pending.has(path))),
    remaining: filtered.filter(({path}) => !loadedPaths.has(path)).length,
    error: indexFailed || state.error,
  });
}

function scheduleClock(now) {
  clearTimeout(clockTimer);
  let next = Math.floor(now / 30_000) * 30_000 + 30_000;
  for (const game of route.view === "home" ? slate?.games ?? [] : choices()) {
    const start = new Date(game.start).getTime();
    const cutoff = validDate(game.freeze?.cutoff) ? new Date(game.freeze.cutoff).getTime() : start - 900_000;
    if (start > now) next = Math.min(next, start);
    if (cutoff > now) next = Math.min(next, cutoff);
  }
  clockTimer = setTimeout(render, Math.max(next - now + 25, 25));
}

function render() {
  const now = Date.now();
  setStatus(now);
  const home = route.view === "home";
  const global = route.view === "global-results";
  const game = selectedGame();
  const title = {home: "Mental Models", "global-results": "Results", results: "Results", game: "Matchup"}[route.view] ?? "Today’s Games";
  content.dataset.view = route.view;
  heading.textContent = title;
  dateLine.textContent = home ? dateLabel(now) : global ? "All sports"
    : route.view === "today" ? `${sportName(route.sport)} · ${dateLabel(now)}` : sportName(route.sport);
  document.title = home ? title : global ? `${onDailyResults() ? DAILY_PLAY_TITLE : title} | Mental Models` : `${route.sport} ${title} | Mental Models`;
  view.setAttribute("aria-busy", String(!slate && !slateFailed && !home && !global && route.view !== "results"));

  if (home) {
    replaceView(homePage(slate, now, slateFailed));
  } else if (global) {
    replaceView(onDailyResults() ? dailyPlayResults(index?.daily_plays, Boolean(index), indexFailed) : resultsDirectory());
  } else if (route.view === "results") {
    renderResults(now);
  } else if (!slate && !slateFailed) {
    replaceView(empty("Loading today’s data"));
  } else if (!slate) {
    replaceView(`${empty("Schedule unavailable", "The latest schedule could not be loaded.")}
      <p class="retry-box"><button type="button" class="control" data-action="retry-slate">Retry</button></p>`);
  } else if (route.view === "game") {
    if (!game) {
      replaceView(`${empty("Matchup unavailable", "This matchup has moved off the current schedule.")}
        <p class="retry-box"><a class="back-link" href="${routeLink(route.sport, "today")}">← Today’s Games</a></p>`);
    } else {
      renderMatchup(withMatchupDetail(game), now);
    }
  } else {
    const today = choices().filter((item) => scheduledForToday(item, now));
    const checkedToday = validDate(slate.generated_at) && dateKey(slate.generated_at) === dateKey(now);
    if (today.length) {
      replaceView(`<div class="slate">${today.map((item) => gameCard(item, now)).join("")}</div>`);
    } else if (slateFailed || !checkedToday || slate.sources?.[route.sport]?.schedule === "unavailable") {
      replaceView(empty("Today’s schedule is awaiting an update", "Games will appear here after the next successful schedule check."));
    } else {
      replaceView(empty("No upcoming games today", "Open Results for games that already started."));
    }
  }
  scheduleClock(now);
}

function withMatchupDetail(game) {
  if (!matchupDetail || game.details?.version !== matchupDetail.version) return game;
  const {score_map, props, movement, final_score} = matchupDetail;
  return {...game, movement, final_score,
    visuals: score_map ? {...game.visuals, score_map} : game.visuals,
    markets: props && route.tab === "props" ? game.markets.map((market) => Object.hasOwn(props, market.id)
      ? {...market, prop_projection: props[market.id]} : market) : game.markets};
}

async function fetchMatchupDetail() {
  if (!["props", "visuals"].includes(route.tab)) return;
  const game = selectedGame();
  const descriptor = game?.details;
  if (!descriptor || descriptor.version === matchupDetail?.version || descriptor.version === matchupRequest?.version) return;
  matchupRequest = descriptor;
  try {
    const detail = await loadFeed(descriptor.path);
    if (matchupRequest !== descriptor || detail.schema !== 1 || detail.version !== descriptor.version
        || detail.id !== String(game.id) || detail.sport !== game.sport) return;
    matchupDetail = detail;
  } catch {
    // Core matchup data and contract terms remain available independently.
  } finally {
    if (matchupRequest === descriptor) {
      matchupRequest = null;
      if (route.view === "game") render();
    }
  }
}

async function revealDraftKings() {
  const game = selectedGame();
  const url = game && splitMatchupUrl(splitsEndpoint, game);
  if (route.tab !== "betting-splits" || !url || game.status !== "upcoming" || hasStarted(game, Date.now())
      || (matchupSplits?.url === url.href && matchupSplits.status === "loading")) return;
  matchupSplits?.controller.abort();
  const controller = new AbortController();
  const request = {url: url.href, status: "loading", controller};
  matchupSplits = request;
  render();
  const timeout = setTimeout(() => controller.abort(), 8_000);
  try {
    const response = await fetch(url, {
      cache: "no-store", credentials: "omit", redirect: "error", signal: controller.signal,
      headers: {Accept: "application/json"},
    });
    if (response.status === 404 || response.status === 410) {
      request.status = "unavailable";
      return;
    }
    if (!response.ok) throw new Error("DraftKings splits unavailable");
    const data = await response.json();
    request.feed = splitMatchupFeed(data, game, Date.now());
    request.status = request.feed ? "ready" : "unavailable";
  } catch {
    request.status = "error";
  } finally {
    clearTimeout(timeout);
    if (matchupSplits === request) render();
  }
}

async function fetchSlate() {
  if (fetching) return;
  fetching = true;
  lastFetch = Date.now();
  try {
    const next = await loadFeed("data/slate.json");
    if (next.schema !== 1 || !Array.isArray(next.games)) throw new Error("Invalid schedule feed");
    slate = next;
    slateFailed = false;
  } catch {
    slateFailed = true;
  } finally {
    fetching = false;
    render();
    void fetchMatchupDetail();
  }
}

async function fetchIndex() {
  if (indexRequest) return indexRequest;
  indexRequest = (async () => {
    try {
      const data = await loadFeed("data/results.json");
      if (data.schema !== 1 || !data.archives || !Array.isArray(data.summary)
          || !data.model_versions?.game_lines || !data.model_versions?.player_props) throw new Error("Invalid results index");
      if (!index || JSON.stringify(index) !== JSON.stringify(data)) index = data;
      indexFailed = false;
    } catch {
      indexFailed = true;
    } finally {
      indexRequest = null;
      if (route.view === "results" || onDailyResults()) render();
    }
  })();
  if (route.view === "results" || onDailyResults()) render();
  return indexRequest;
}

async function loadChunks(sport, retries = false) {
  const state = perSport.get(sport);
  if (retries) state.error = false;
  if (state.error) return;
  const targetCount = state.filters.search.trim() ? Infinity : state.required;
  const files = filteredManifests(sport, state.filters).slice(0, targetCount);
  const awaiting = files.filter((file) => !state.pending.has(file.path) && state.chunks.get(file.path)?.version !== file.version);

  async function load(file) {
    state.pending.add(file.path);
    try {
      const data = await loadFeed(file.path);
      if (data.schema !== 1 || data.sport !== sport || !Array.isArray(data.games)) throw new Error("Invalid results archive");
      const rows = data.games.flatMap(({rows, id, ...game}) => rows.map((row) => ({...game, ...row, sport, game_id: id})));
      state.chunks.set(file.path, {rows, version: file.version});
    } catch {
      state.error = true;
    } finally {
      state.pending.delete(file.path);
    }
  }

  for (let i = 0; i < awaiting.length && !state.error; i += 3) {
    const batch = Promise.all(awaiting.slice(i, i + 3).filter((file) => !state.pending.has(file.path)).map(load));
    if (route.sport === sport && route.view === "results") render();
    await batch;
  }
  if (route.sport === sport && route.view === "results") render();
}

async function loadResults(sport, {refresh = false, retries = false} = {}) {
  if (!index || refresh || indexFailed) await fetchIndex();
  await loadChunks(sport, retries);
}

sports.innerHTML = `<a class="sport-link home-nav-link" href="${routeLink(null, "home")}">Home</a>` +
  SPORTS.map(({id, name, icon}) => `<a class="sport-link" data-sport="${id}" aria-label="${name}" href="${routeLink(id, "today")}">
  <img class="sport-icon" src="${icon}" alt="" decoding="async" data-mark>${id}</a>`).join("");

document.addEventListener("error", (event) => {
  if (!(event.target instanceof HTMLImageElement) || !event.target.hasAttribute("data-mark")) return;
  event.target.hidden = true;
  if (event.target.nextElementSibling) event.target.nextElementSibling.hidden = false;
}, true);

function changeRoute() {
  const viewsFocused = views.contains(document.activeElement);
  route = readRoute(location.hash);
  matchupSplits?.controller.abort();
  matchupSplits = null;
  if (route.legacyStats) history.replaceState(null, "", routeLink(route.sport, "today"));
  if (route.legacyDailyPlay) history.replaceState(null, "", dailyPlayLink());
  clearTimeout(searchTimer);
  renderNav();
  render();
  if (viewsFocused) views.querySelector('[aria-current="page"]')?.focus({preventScroll: true});
  announcement.textContent = route.view === "home" ? "Mental Models home"
    : onDailyResults() ? `${DAILY_PLAY_TITLE} results` : route.view === "global-results" ? "Sports results"
    : `${sportName(route.sport)} ${heading.textContent}`;
  if (route.view === "results") void loadResults(route.sport);
  else if (onDailyResults() && (!index || indexFailed)) void fetchIndex();
  else void fetchMatchupDetail();
}

window.addEventListener("hashchange", changeRoute);
document.querySelector(".skip-link").addEventListener("click", (event) => {
  event.preventDefault();
  content.focus();
});

view.addEventListener("submit", (event) => {
  if (event.target.id === "ledger-filters") event.preventDefault();
});

function changeFilter(event) {
  if (route.view !== "results" || !event.target.closest("#ledger-filters")) return;
  if ((event.type === "input") !== (event.target.name === "search")) return;
  const data = perSport.get(route.sport);
  if (!Object.hasOwn(data.filters, event.target.name)) return;
  data.filters[event.target.name] = event.target.value;
  data.filters.page = 1;
  renderResults(Date.now());
  if (event.target.name === "search") {
    clearTimeout(searchTimer);
    const sport = route.sport;
    searchTimer = setTimeout(() => void loadResults(sport), 300);
  } else if (["category", "tier", "scope"].includes(event.target.name)) {
    void loadResults(route.sport);
  }
}

view.addEventListener("input", changeFilter);
view.addEventListener("change", changeFilter);
view.addEventListener("click", (event) => {
  const button = event.target.closest("button");
  if (!button) return;
  if (button.classList.contains("prop-row-toggle")) {
    const current = view.querySelector('.prop-row-toggle[aria-expanded="true"]');
    if (current) setPropExpanded(current, false);
    if (current !== button) setPropExpanded(button, true);
    return;
  }
  if (button.dataset.action === "reveal-draftkings") {
    void revealDraftKings();
    return;
  }
  if (button.dataset.action === "retry-slate") void fetchSlate();
  if (onDailyResults() && button.dataset.action === "retry-daily-plays") void fetchIndex();
  if (route.view !== "results") return;
  const state = perSport.get(route.sport);
  const mode = button.dataset.resultsMode;
  if ((mode === "lines" || mode === "props") && mode !== state.filters.mode) {
    if (mode === "props" && !chosenSport().props) return;
    Object.assign(state.filters, {mode, category: "", scope: "tracked", page: 1});
    renderResults(Date.now());
    view.querySelector(`[data-results-mode="${mode}"]`)?.focus({preventScroll: true});
    void loadResults(route.sport);
  } else if (state.filters.mode === "props" && ["main", "all"].includes(button.dataset.propScope)) {
    const propScope = button.dataset.propScope;
    if (propScope === state.filters.propScope) return;
    Object.assign(state.filters, {propScope, category: "", page: 1});
    renderResults(Date.now());
    view.querySelector(`[data-prop-scope="${propScope}"]`)?.focus({preventScroll: true});
    void loadResults(route.sport);
  } else if (Object.hasOwn(button.dataset, "resultSignal")) {
    const signal = button.dataset.resultSignal;
    Object.assign(state.filters, {signal, page: 1});
    if (signal) state.filters.tier = "";
    renderResults(Date.now());
    view.querySelector(`[data-result-signal="${CSS.escape(signal)}"]`)?.focus({preventScroll: true});
    void loadResults(route.sport);
  } else if (Object.hasOwn(button.dataset, "propTier")) {
    const tier = button.dataset.propTier;
    Object.assign(state.filters, {tier, page: 1});
    renderResults(Date.now());
    view.querySelector(`[data-prop-tier="${CSS.escape(tier)}"]`)?.focus({preventScroll: true});
    void loadResults(route.sport);
  } else if (button.dataset.propStat) {
    const family = button.dataset.propStat;
    const category = state.filters.category === family ? "" : family;
    Object.assign(state.filters, {category, page: 1});
    renderResults(Date.now());
    view.querySelector("#result-ledger-title")?.focus();
    void loadResults(route.sport);
  } else if (button.dataset.trackFamily) {
    const market = view.querySelector('#ledger-filters select[name="category"]');
    if (market) {
      market.value = button.dataset.trackFamily;
      market.dispatchEvent(new Event("change", {bubbles: true}));
    }
    view.querySelector("#market-ledger-title")?.focus();
  } else if (button.dataset.page) {
    state.filters.page = Number(button.dataset.page);
    renderResults(Date.now());
  } else if (button.dataset.action === "older") {
    if (!state.error && !indexFailed) state.required += 1;
    void loadResults(route.sport, {retries: true});
  }
});

function poll() {
  if (document.hidden) return;
  render();
  if (Date.now() - lastFetch < SLOT) return;
  void fetchSlate();
  if (route.view === "results") void loadResults(route.sport, {refresh: true});
  else if (onDailyResults()) void fetchIndex();
}

document.addEventListener("visibilitychange", poll);
setInterval(poll, SLOT);
changeRoute();
void fetchSlate();
