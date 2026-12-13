import {SPORTS, dateKey, routeLink, safe, scheduledForToday, teamLabel, timeLabel} from "./data.mjs";
import {dailyPlayHome} from "./daily-play.mjs";
import {rebuildHome} from "./rebuild.mjs";

function sportCard({id, name, icon}, count) {
  const schedule = count === null ? "Schedule awaiting update"
    : count === 0 ? "No upcoming games today" : `${count} upcoming ${count === 1 ? "game" : "games"} today`;
  return `<li class="home-sport">
    <a class="home-sport-main" href="${routeLink(id, "today")}" aria-label="${safe(name)} Today’s Games" aria-describedby="home-${id}-schedule">
      <span class="home-sport-icon" aria-hidden="true"><img src="${icon}" alt="" decoding="async" data-mark><span hidden>${id}</span></span>
      <span class="home-sport-name">${safe(name)}</span>
      <span class="home-sport-count" id="home-${id}-schedule">${schedule}</span>
    </a>
    <div class="home-sport-links">
      <a href="${routeLink(id, "results")}" aria-label="${safe(name)} Results">Results</a>
    </div>
  </li>`;
}

function matchupRow(game) {
  return `<li><a class="home-game" href="${safe(routeLink(game.sport, "game", game.id))}">
    <span class="home-game-sport">${safe(game.sport)}</span>
    <span class="home-game-teams">${teamLabel(game.away)}<span class="home-game-at">at</span>${teamLabel(game.home)}</span>
    <time datetime="${safe(game.start)}">${timeLabel(game.start)}</time>
    <span class="home-arrow" aria-hidden="true">→</span>
  </a></li>`;
}

export function homePage(slate, now, failed = false) {
  const checkedToday = slate && dateKey(slate.generated_at) === dateKey(now);
  const games = new Map(SPORTS.map(({id}) => [id, []]));
  const available = new Set(SPORTS.filter(({id}) => checkedToday && slate.sources?.[id]?.schedule !== "unavailable")
    .map(({id}) => id));
  for (const game of slate?.games ?? []) {
    if (available.has(game.sport) && scheduledForToday(game, now)) games.get(game.sport).push(game);
  }
  const earlier = (a, b) => Date.parse(a.start) - Date.parse(b.start);
  const upcoming = [...games.values()].map((items) => items.sort(earlier)[0]).filter(Boolean).sort(earlier);
  const message = failed ? (checkedToday ? "Showing the last available schedule for today." : "Today’s schedule could not be loaded.")
    : !slate ? "Loading today’s schedule…"
    : available.size === SPORTS.length ? "No upcoming matchups today." : "Today’s schedule is awaiting an update.";
  const status = failed ? `<div class="home-schedule-status"><p>${message}</p>
    <button type="button" class="control" data-action="retry-slate">Retry</button></div>` : "";

  return `${dailyPlayHome(slate, now, failed)}
  <section class="home-section" aria-labelledby="home-sports-title">
    <h2 id="home-sports-title">Browse sports</h2>
    <ul class="home-sports" role="list">${SPORTS.map((sport) => sportCard(sport,
      available.has(sport.id) ? games.get(sport.id).length : null)).join("")}</ul>
  </section>
  ${rebuildHome(slate?.rebuild)}
  <section class="home-section" aria-labelledby="home-matchups-title">
    <h2 id="home-matchups-title">Next matchup by sport</h2>
    ${status}
    ${upcoming.length ? `<ul class="home-matchups" role="list">${upcoming.map(matchupRow).join("")}</ul>`
      : failed ? "" : `<p class="home-schedule-status">${message}</p>`}
  </section>`;
}
