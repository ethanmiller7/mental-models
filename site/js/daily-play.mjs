import {
  DAILY_PLAY_TITLE, DASH, SPORTS, actualValue, dailyPlayLink, dateKey, dateStamp, decimal, edgeClass, finite,
  gradeBadge, pct, routeLink, safe, sportName, timeLabel, validDate,
} from "./data.mjs";

const lineTypes = {moneyline: "Moneyline", spread: "Spread", total: "Total"};
const countLabels = [["wins", "Wins"], ["losses", "Losses"], ["pushes", "Pushes"], ["voids", "Voids"], ["pending", "Pending"]];

function playName(play) {
  if (play.category !== "player_props") return play.label || play.market || DASH;
  const player = play.player?.name || play.player;
  return [player, play.market, play.label].filter(Boolean).join(" · ");
}

function gameName(play) {
  const name = (team) => typeof team === "string" ? team : team?.name || team?.abbr || DASH;
  return `${name(play.away)} at ${name(play.home)}`;
}

function playType(play) {
  const type = play.category === "player_props" ? "Player prop" : (lineTypes[play.family] ?? "Game line");
  return `${sportName(play.sport)} · ${type}`;
}

function pregamePrices(play) {
  const points = finite(play.edge) ? `${play.edge > 0 ? "+" : ""}${decimal(play.edge * 100)} pts` : DASH;
  return `<dl class="daily-play-prices" aria-label="Locked probabilities">
    <div><dt>Model</dt><dd>${pct(play.model)}</dd></div>
    <div><dt>Polymarket</dt><dd>${pct(play.face)}</dd></div>
    <div><dt>Edge</dt><dd class="${edgeClass(play.edge)}">${points}</dd></div>
  </dl>`;
}

function matchupLink(play, games) {
  const game = games?.find((game) => game.sport === play.sport && String(game.id) === String(play.game_id)
    && Date.parse(game.start) === Date.parse(play.start));
  if (!game) return "";
  const tab = play.category === "player_props" ? "props" : "lines";
  return `<a class="daily-play-link" href="${safe(routeLink(play.sport, "game", play.game_id, tab))}">View matchup</a>`;
}

export function dailyPlayHome(slate, now, failed) {
  const today = dateKey(now);
  const published = slate?.daily_play;
  const play = today && published?.date === today ? published : null;
  const history = `<a class="daily-play-link" href="${safe(dailyPlayLink())}">Lock history <span aria-hidden="true">→</span></a>`;
  if (!play) {
    const message = failed || !slate || dateKey(slate.generated_at) !== today
      ? "Waiting for today’s slate."
      : "A play can lock after 9 a.m. CT when a verified main line priced 45–55% has a positive model edge.";
    return `<section class="home-section" aria-labelledby="daily-play-title">
      <div class="panel daily-play-feature daily-play-empty">
        <div><h2 id="daily-play-title">${DAILY_PLAY_TITLE}</h2><p class="inline-note">${message}</p></div>
        ${history}
      </div>
    </section>`;
  }
  const timing = validDate(play.locked_at) ? `<time datetime="${safe(play.locked_at)}">Locked ${timeLabel(play.locked_at)}</time>` : "";
  const start = validDate(play.start) ? ` <span aria-hidden="true">·</span> <time datetime="${safe(play.start)}">${timeLabel(play.start)}</time>` : "";
  return `<section class="home-section" aria-labelledby="daily-play-title">
    <div class="panel daily-play-feature">
      <div class="daily-play-feature-head"><h2 id="daily-play-title">${DAILY_PLAY_TITLE}</h2>${timing}</div>
      <div class="daily-play-detail">
        <div><p class="daily-play-type">${safe(playType(play))}</p><h3>${safe(playName(play))}</h3>
          <p class="daily-play-matchup">${safe(gameName(play))}${start}</p></div>
        ${pregamePrices(play)}
      </div>
      <div class="daily-play-feature-links">${matchupLink(play, slate.games)}${history}</div>
    </div>
  </section>`;
}

export function resultsDirectory() {
  return `<div class="section-stack results-layout"><section class="panel results-section" aria-labelledby="results-directory-title">
    <div class="section-title"><h2 id="results-directory-title">Sports Results</h2></div>
    <ul class="results-directory-list" role="list">
      ${SPORTS.map(({id, name, icon}) => `<li><a href="${safe(routeLink(id, "results"))}">
        <img src="${safe(icon)}" alt="" decoding="async" data-mark><span>${safe(name)}</span>
      </a></li>`).join("")}
    </ul>
  </section></div>`;
}

function dailyPlayEntry(play) {
  const actual = actualValue(play.actual);
  const finalLabel = finite(play.actual?.home) && finite(play.actual?.away) ? "Final (away–home)" : "Actual";
  return `<li class="daily-play-entry">
    <div class="daily-play-entry-top"><p><time datetime="${safe(play.date)}">${dateStamp(play.date)}</time>
      <span aria-hidden="true"> · </span>${safe(playType(play))}</p>${gradeBadge(play.grade)}</div>
    <div class="daily-play-detail">
      <div><h3>${safe(playName(play))}</h3><p class="daily-play-matchup">${safe(gameName(play))}</p>
        ${actual !== DASH ? `<p class="daily-play-actual">${finalLabel} <strong>${actual}</strong></p>` : ""}</div>
      ${pregamePrices(play)}
    </div>
  </li>`;
}

export function dailyPlayResults(archive, loaded, failed) {
  const plays = archive?.plays ?? [];
  const emptyMessage = !loaded && !failed ? "Loading Mental Lock results…" : "Results will appear after the first selection locks.";
  const notice = failed ? `<p class="inline-note">${loaded ? "Mental Lock results could not be refreshed." : "Mental Lock results could not be loaded."}
    <button type="button" class="control" data-action="retry-daily-plays">Retry</button></p>` : "";
  return `<div class="section-stack results-layout">
    <section class="panel results-section" aria-labelledby="daily-play-results-title">
      <div class="section-title"><h2 id="daily-play-results-title">${DAILY_PLAY_TITLE}</h2></div>
      <p class="inline-note">One locked selection per eligible Central Time date across all five sports.</p>
      ${notice}
      ${archive?.counts ? `<dl class="daily-play-counts" aria-label="Mental Lock record">${countLabels.map(([key, label]) =>
        `<div><dt>${label}</dt><dd>${finite(archive.counts[key]) ? decimal(archive.counts[key]) : DASH}</dd></div>`).join("")}</dl>` : ""}
      ${plays.length ? `<ol class="daily-play-archive" role="list">${plays.map(dailyPlayEntry).join("")}</ol>`
        : !failed ? `<p class="inline-note daily-play-empty-message">${emptyMessage}</p>` : ""}
    </section>
  </div>`;
}
