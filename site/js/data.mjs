const ncaaSportBanners = "https://www.ncaa.com/modules/custom/casablanca_core/img/sportbanners";
export const SPORTS = [
  {id: "NFL", name: "NFL", icon: "https://a.espncdn.com/i/teamlogos/leagues/500/nfl.png", props: true},
  {id: "NBA", name: "NBA", icon: "https://a.espncdn.com/i/teamlogos/leagues/500/nba.png", props: true},
  {id: "CFB", name: "College Football", icon: `${ncaaSportBanners}/football.svg`},
  {id: "CBB", name: "Men’s College Basketball", icon: `${ncaaSportBanners}/basketball-men.svg`},
  {id: "WCBB", name: "Women’s College Basketball", icon: `${ncaaSportBanners}/basketball-women.svg`},
];
export const TIERS = ["MENTAL PLAY", "STRONG PLAY", "PLAY", "UNDERDOG VALUE", "CAUTION", "PASS"];
export const GRADES = ["WIN", "LOSS", "PUSH", "VOID", "SPLIT", "PENDING", "NO FORECAST"];
export const CENTRAL = "America/Chicago";
export const DASH = "—";
export const DAILY_PLAY_TAB = "mental-lock-of-the-day";
export const DAILY_PLAY_TITLE = "Mental Lock Of The Day";
const OLD_DAILY_PLAY_TAB = "play-of-the-day";

const esc = {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"};
const dateKeyFormatter = new Intl.DateTimeFormat("en-CA", {timeZone: CENTRAL, year: "numeric", month: "2-digit", day: "2-digit"});
const dateLabelFormatter = new Intl.DateTimeFormat("en-US", {timeZone: CENTRAL, weekday: "long", month: "long", day: "numeric", year: "numeric"});
const timeFormatter = new Intl.DateTimeFormat("en-US", {timeZone: CENTRAL, hour: "numeric", minute: "2-digit"});
const decimalFormatter = new Intl.NumberFormat("en-US", {maximumFractionDigits: 1});
const percentageFormatter = new Intl.NumberFormat("en-US", {style: "percent", minimumFractionDigits: 1, maximumFractionDigits: 1});
const MAX_FREEZE_CANDIDATE_AGE = 20 * 60_000;

export const safe = (value) => String(value ?? "").replace(/[&<>"']/g, (char) => esc[char]);
export const finite = (value) => typeof value === "number" && Number.isFinite(value);
export const valueOf = (...values) => values.find(finite);
export function dateKey(value) {
  if (!validDate(value)) return "";
  const parts = Object.fromEntries(dateKeyFormatter.formatToParts(new Date(value)).map(({type, value}) => [type, value]));
  return `${parts.year}-${parts.month}-${parts.day}`;
}
export const dateLabel = (value) => dateLabelFormatter.format(new Date(value));
export const timeLabel = (value) => validDate(value) ? timeFormatter.format(new Date(value)) + " CT" : "Time to be announced";
export const validDate = (value) => value != null && !Number.isNaN(new Date(value).getTime());
export const pct = (value) => finite(value) ? percentageFormatter.format(value) : DASH;
export const decimal = (value) => finite(value) ? decimalFormatter.format(value) : DASH;
export const edgeLabel = (value) => finite(value) ? `${value > 0 ? "+" : ""}${pct(value)}` : DASH;
export const stat = (value) => finite(value) ? value.toFixed(3) : DASH;
export const sportName = (sport) => SPORTS.find((choice) => choice.id === sport)?.name ?? sport;

export function externalUrl(input) {
  try {
    const url = new URL(input);
    return url.protocol === "https:" ? safe(url.href) : "";
  } catch {
    return "";
  }
}

export function assetUrl(input) {
  if (typeof input !== "string") return "";
  return input.startsWith("./assets/") && /^[.\/\w-]+$/.test(input) ? safe(input) : externalUrl(input);
}

export function readRoute(hash) {
  let segments = [];
  try {
    segments = hash.replace(/^#\/?/, "").split("/").map(decodeURIComponent);
  } catch {
    return {view: "home"};
  }
  if (segments[0] === "results") {
    const tab = segments[1];
    return [DAILY_PLAY_TAB, OLD_DAILY_PLAY_TAB].includes(tab)
      ? {view: "global-results", tab: DAILY_PLAY_TAB, legacyDailyPlay: tab === OLD_DAILY_PLAY_TAB}
      : {view: "global-results"};
  }
  const sport = SPORTS.find((item) => item.id === segments[0]?.toUpperCase())?.id;
  if (!sport) return {view: "home"};
  if (segments[1] === "game" && segments[2]) {
    const tab = segments[3] || "lines";
    return {sport, view: "game", id: segments[2], tab};
  }
  if (segments[1] === "stats") return {sport, view: "today", legacyStats: true};
  if (segments[1] === "results" && [OLD_DAILY_PLAY_TAB, DAILY_PLAY_TAB].includes(segments[2])) {
    return {view: "global-results", tab: DAILY_PLAY_TAB, legacyDailyPlay: true};
  }
  return {sport, view: segments[1] === "results" ? "results" : "today"};
}

export function routeLink(sport, view, id = "", tab = "lines") {
  if (view === "home") return "#/";
  const path = `#/${sport}/${view}`;
  if (view !== "game") return path;
  return `${path}/${encodeURIComponent(id)}/${tab}`;
}

export function dailyPlayLink() {
  return `#/results/${DAILY_PLAY_TAB}`;
}

export async function loadFeed(path) {
  const url = new URL(path.replace(/^\.\//, ""), document.baseURI);
  if (url.origin !== location.origin || !url.pathname.startsWith(new URL("data/", document.baseURI).pathname)) {
    throw new Error("Unexpected feed path");
  }
  const res = await fetch(url, {cache: "no-cache", headers: {Accept: "application/json"}});
  if (!res.ok) throw new Error(`Feed unavailable (${res.status})`);
  return res.json();
}

export function scheduledForToday(game, now) {
  if (!validDate(game.start)) return false;
  return dateKey(game.start) === dateKey(new Date(now)) && !hasStarted(game, now)
    && !["CANCELED", "CANCELLED", "POSTPONED", "PPD"].includes(String(game.status).toUpperCase());
}

export function hasStarted(game, now) {
  const status = String(game.status).toUpperCase();
  if (["FINAL", "COMPLETED", "SETTLED", "IN_PROGRESS", "LIVE", "STARTED", "HALFTIME"].includes(status)) return true;
  if (["CANCELED", "CANCELLED", "POSTPONED", "PPD"].includes(status)) return false;
  return validDate(game.start) && new Date(game.start).getTime() <= now;
}

export function marketCategory(market) {
  const category = String(market?.category ?? "").toLowerCase().replaceAll("_", " ");
  if (category.includes("prop") || category.includes("player") || market?.player) return "Player Props";
  return "Game Lines";
}

export function marketFamily(market) {
  const family = String(market?.family ?? market?.market ?? "").toLowerCase();
  if (family === "winner" || family.includes("moneyline")) return "winner";
  if (family.includes("spread")) return "spread";
  if (family.includes("total")) return "total";
  return family;
}

export function normalizedTier(tier) {
  return String(tier ?? "").toUpperCase().replaceAll("_", " ");
}

export function outcomeGrade(value) {
  return GRADES.includes(String(value).toUpperCase()) ? String(value).toUpperCase() : "PENDING";
}

export function actualValue(actual) {
  if (actual == null) return DASH;
  if (typeof actual === "object") {
    if (finite(actual.home) && finite(actual.away)) return `${actual.away}–${actual.home}`;
    if (finite(actual.stat)) return decimal(actual.stat);
    return safe(actual.label ?? actual.text ?? DASH);
  }
  return safe(actual);
}

export function gradeBadge(grade) {
  const key = outcomeGrade(grade);
  return `<span class="badge ${key.toLowerCase().replaceAll(" ", "-")}">${key}</span>`;
}

export function freezeView(game, now) {
  const freeze = game.freeze ?? {};
  const status = String(freeze.status ?? "").toLowerCase().replaceAll("-", "_");
  const cutoff = validDate(freeze.cutoff) ? new Date(freeze.cutoff).getTime() : new Date(game.start).getTime() - 900000;
  if (["frozen", "locked"].includes(status)) return {eligible: true, label: "Frozen pregame"};
  if (["missed", "missed_freeze", "freeze_missed"].includes(status)) return {eligible: false, label: "Freeze missed"};
  if (now < cutoff) return {eligible: true, label: ""};

  const capturedAt = freeze.captured_at || game.captured_at || game.observed_at;
  const captured = new Date(capturedAt).getTime();
  if (game.projection && validDate(capturedAt) && captured <= cutoff && cutoff - captured <= MAX_FREEZE_CANDIDATE_AGE) {
    return {eligible: true, label: "Freeze confirmation pending"};
  }
  return {eligible: false, label: "Freeze confirmation pending"};
}

export function badge(tier, edge) {
  const name = normalizedTier(tier);
  if (!TIERS.includes(name)) return "";
  let theme = {"MENTAL PLAY": "mental", "STRONG PLAY": "strong", PLAY: "play", "UNDERDOG VALUE": "underdog", CAUTION: "caution", PASS: ""}[name];
  if (name === "UNDERDOG VALUE" && edge >= 0.08) theme += " high";
  if (name === "PASS" && edge < 0) {
    theme = edge <= -0.08 ? "negative-deep" : edge <= -0.04 ? "negative-mid" : "negative-soft";
  }
  const tooltip = name === "CAUTION" ? ' title="Likely to win, but overpriced on Polymarket"' : "";
  return `<span class="badge ${theme}"${tooltip}>${name}</span>`;
}

export function edgeClass(edge) {
  if (!finite(edge) || edge === 0) return "";
  if (edge > 0) return edge >= 0.05 ? "strong-edge" : "positive";
  return edge <= -0.08 ? "deep-negative" : "negative";
}

export function teamImage(team, extraClass = "team-logo") {
  if (!team) return "";
  if (typeof team === "string") return `<span class="${extraClass} team-fallback" aria-hidden="true">${safe(team.slice(0, 3).toUpperCase())}</span>`;
  const mark = assetUrl(team.logo ?? team.logo_url);
  const initials = team.abbr ?? team.abbreviation ?? team.name?.split(/\s+/).filter(Boolean).map((piece) => piece[0]).slice(0, 3).join("") ?? "";
  const fallback = `<span class="${extraClass} team-fallback" aria-hidden="true"${mark ? " hidden" : ""}>${safe(initials)}</span>`;
  return mark ? `<img class="${extraClass}" src="${mark}" alt="" loading="lazy" decoding="async" data-mark>${fallback}` : fallback;
}

export function teamLabel(team, role = "", {record, rank, showRecordStatus = false} = {}) {
  const ranking = Number.isInteger(rank) && rank >= 1 && rank <= 25
    ? `<span class="team-rank"><span class="sr-only">Rank </span><span aria-hidden="true">#</span>${rank}</span> ` : "";
  const overall = typeof record === "string" && record.trim()
    ? `<span class="team-record"><span class="sr-only">Overall record </span>${safe(record)}</span>` : "";
  const details = [safe(role), overall].filter(Boolean).join(' <span aria-hidden="true">·</span> ');
  const status = showRecordStatus && !overall ? '<span class="team-record-status">Record unavailable</span>' : "";
  return `<span class="team">${teamImage(team)}<span><span class="team-name">${ranking}${safe(team?.name ?? team ?? DASH)}</span>${details || status ? `<span class="team-role">${details}${status}</span>` : ""}</span></span>`;
}

export function dateStamp(value) {
  if (!validDate(value)) return DASH;
  const date = new Date(value);
  if (typeof value === "string" && /^\d{4}-\d{2}-\d{2}$/.test(value)) {
    return new Intl.DateTimeFormat("en-US", {timeZone: "UTC", month: "short", day: "numeric", year: "numeric"}).format(date);
  }
  return new Intl.DateTimeFormat("en-US", {timeZone: CENTRAL, month: "short", day: "numeric", year: "numeric"}).format(date);
}

export function rowsForPendingGames(games, now, seenGames, versions) {
  if (!versions?.game_lines || !versions?.player_props) return [];
  const pending = [];
  for (const game of games) {
    if (!hasStarted(game, now) || seenGames.has(String(game.id))) continue;
    const gameMatches = game.model_version === versions.game_lines;
    const markets = (game.markets ?? []).filter((market) => marketCategory(market) === "Player Props"
      ? market.model_version === versions.player_props : gameMatches && market.model_version === versions.game_lines);
    if (!gameMatches && !markets.length) continue;
    const base = {game_id: game.id, sport: game.sport, date: dateKey(game.start), start: game.start, away: game.away, home: game.home, grade: "PENDING"};
    const frozen = freezeView(game, now);
    if (!frozen.eligible) continue;
    if (!markets.length) {
      pending.push({...base, id: `pending-${game.id}`, market: "Game", contract: frozen.label || "Awaiting official grade"});
      continue;
    }
    for (const market of markets) {
      for (const side of market.sides ?? []) {
        if (!finite(side.model)) continue;
        pending.push({...base, id: `${game.id}-${market.id}-${side.id ?? side.key}`, market_id: market.id,
          category: marketCategory(market), family: market.family, market: market.label ?? market.family, contract: side.label,
          player: market.player ?? market.player_name, model: side.model, face: side.face, edge: side.edge, tier: side.tier});
      }
    }
  }
  return pending;
}
