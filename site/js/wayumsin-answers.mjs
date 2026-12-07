import {
  SPORTS, TIERS, dateKey, dateStamp, decimal, finite, freezeView, hasStarted, loadFeed,
  marketCategory, marketFamily, normalizedTier, pct, routeLink, scheduledForToday, sportName, timeLabel,
} from "./data.mjs";

const FRESH_FOR = 35 * 60_000;
const CACHE_FOR = 5 * 60_000;
const DAY = 86_400_000;
const sportIds = new Set(SPORTS.map(({id}) => id));
const qualifiedTiers = new Set(TIERS.slice(0, 4));
const sportWords = [
  ["WCBB", /\b(wcbb|wbb|ncaaw|wncaab|women s (?:college )?basketball|womens (?:college )?basketball)\b/],
  ["CBB", /\b(cbb|mcbb|mbb|ncaam|ncaab|men s (?:college )?basketball|mens (?:college )?basketball)\b/],
  ["CFB", /\b(cfb|ncaaf|college football)\b/],
  ["NFL", /\b(nfl|pro football)\b/],
  ["NBA", /\b(nba|pro basketball)\b/],
];
const metricAliases = {
  ppg: "points per game", rpg: "rebounds per game", apg: "assists per game", mpg: "minutes per game",
  bpg: "blocks per game", spg: "steals per game", "win percentage": "win %", "winning percentage": "win %", "win rate": "win %",
  "three pointers": "three point field goals made", "three point percentage": "three point field goal %",
  "passing touchdowns": "passing tds", "receiving touchdowns": "receiving tds", "rushing touchdowns": "rushing tds",
};
const stopNames = new Set([
  "the", "this", "today", "last", "over", "under", "state", "north", "south", "east", "west", "college",
  "for", "at", "in", "on", "of", "to", "by", "as", "is", "it", "or", "and", "vs", "who", "did", "why", "how", "now",
]);

const normalize = (value) => String(value ?? "").normalize("NFD").replace(/\p{Diacritic}/gu, "")
  .toLowerCase().replace(/[^\p{L}\p{N}]+/gu, " ").trim();
const contains = (text, word) => word && ` ${text} `.includes(` ${word} `);
const stamp = (value) => value == null ? NaN : new Date(value).getTime();
const isProbability = (value) => finite(value) && value >= 0 && value <= 1;
const gameLink = (game, tab) => ({label: `${game.away.name} at ${game.home.name}`, href: routeLink(game.sport, "game", game.id, tab)});
const resultsLinks = (sports) => sports.map((sport) => ({label: `${sportName(sport)} results`, href: routeLink(sport, "results")}));

function reply(text, {links = [], sport, subject, matched = true} = {}) {
  return {text, links, matched, ...(sport ? {sport} : {}), ...(subject ? {subject} : {}), facts: matched ? text : ""};
}

function nameScore(query, row, team = false) {
  const full = normalize(row?.name);
  if (!full) return 0;
  if (contains(query, full)) return full.length + 30;
  const abbr = normalize(row.abbr ?? row.abbreviation);
  if (team && abbr.length >= 2 && !stopNames.has(abbr) && contains(query, abbr)) return abbr.length + 10;
  const parts = full.split(" ");
  if (parts.length < 2) return 0;
  const short = team ? [parts.at(-1), parts.slice(0, -1).join(" ")] : [parts.at(-1)];
  return Math.max(0, ...short.filter((name) => name.length >= 4 && !stopNames.has(name) && contains(query, name))
    .map((name) => name.length));
}

function freshest(game, now) {
  const captured = stamp(game.freeze?.captured_at ?? game.captured_at ?? game.observed_at);
  return finite(captured) && captured <= now && captured >= now - FRESH_FOR;
}

function selection(market, side) {
  if (marketCategory(market) === "Player Props") {
    const player = market.player?.name ?? market.player_name ?? (typeof market.player === "string" ? market.player : "");
    return [player, market.label, side.label ?? side.key].filter(Boolean).join(" · ");
  }
  const family = marketFamily(market);
  const homeLine = market.home_line ?? market.line;
  const threshold = family === "spread" ? (side.line ?? (finite(homeLine) ? homeLine * (side.key === "away" ? -1 : 1) : undefined))
    : (side.line ?? market.line ?? market.threshold);
  const name = side.label ?? side.key ?? market.label ?? "Selection";
  return finite(threshold) && !/\d/.test(name) ? `${name} ${threshold}` : name;
}

function recommend(games, now, mode, question) {
  const names = new Set(games.flatMap((game) => (game.markets ?? []).map((market) =>
    market.player?.name ?? market.player_name ?? (typeof market.player === "string" ? market.player : "")))
    .filter((name) => nameScore(question, {name})));
  const picks = [];
  for (const game of games) {
    if (!scheduledForToday(game, now) || !freezeView(game, now).eligible || !freshest(game, now)) continue;
    for (const market of game.markets ?? []) {
      const props = marketCategory(market) === "Player Props";
      const family = marketFamily(market);
      if (market.main === false || (props && !["NBA", "NFL"].includes(game.sport))) continue;
      if (props ? market.prop_status !== "calibrated" : !["spread", "total"].includes(family)) continue;
      if (names.size && (!props || !names.has(market.player?.name ?? market.player_name ?? market.player))) continue;
      if (props && (["spread", "total", "lines"].includes(mode))) continue;
      if (!props && (mode === "props" || (["spread", "total"].includes(mode) && mode !== family))) continue;
      if (props && /\b(rebounds?|assists?|passing yards|rushing yards|receiving yards|points|touchdowns?|steals?|blocks?)\b/.test(question)) {
        const stat = question.match(/\b(rebounds?|assists?|passing yards|rushing yards|receiving yards|points|touchdowns?|steals?|blocks?)\b/)[0];
        if (!normalize(`${market.label} ${market.family}`).includes(stat.replace(/s$/, ""))) continue;
      }
      const sides = (market.sides ?? []).filter((side) => side.key && qualifiedTiers.has(normalizedTier(side.tier))
        && [side.model, side.face, side.edge].every(isProbability) && side.edge > 0
        && (!side.execution?.quoted_at || (stamp(side.execution.quoted_at) <= now && stamp(side.execution.quoted_at) >= now - FRESH_FOR)))
        .sort((a, b) => b.edge - a.edge);
      if (sides[0] && Number(sides[0].edge.toFixed(12)) > 0 && (!sides[1] || sides[0].edge.toFixed(12) !== sides[1].edge.toFixed(12))) {
        picks.push({game, market, side: sides[0], props});
      }
    }
  }
  return picks.sort((a, b) => b.side.edge - a.side.edge || b.side.model - a.side.model);
}

function metricFor(metrics, question) {
  let query = question;
  for (const [alias, label] of Object.entries(metricAliases)) {
    if (contains(query, alias)) query = ` ${query} `.replace(` ${alias} `, ` ${normalize(label)} `).trim();
  }
  return metrics.map((metric) => ({metric, score: Math.max(...[normalize(metric.label), normalize(metric.key)]
    .map((name) => name.length >= 3 && contains(query, name) ? name.length : 0))}))
    .filter(({score}) => score > 0).sort((a, b) => b.score - a.score)[0]?.metric;
}

function defaultMetric(group, kind) {
  return group.metrics.find(({key}) => key === (group.default_metric ?? (kind === "teams" ? "win_pct" : undefined)))
    ?? group.metrics[0];
}

function showMetric(value, metric) {
  if (metric.format === "percent") return pct(value);
  return new Intl.NumberFormat("en-US", {maximumFractionDigits: 2}).format(value);
}

function seasonReply(feed, question, options) {
  const {sport, leaders, players, teams} = options;
  const kinds = players ? ["players"] : teams ? ["teams"] : ["teams", "players"];
  const candidates = kinds.flatMap((kind) => feed[kind].rows
    .map((row) => ({row, kind, score: nameScore(question, row, kind === "teams")})).filter(({score}) => score > 0));
  candidates.sort((a, b) => b.score - a.score);
  const candidate = candidates[0];
  const ties = candidate ? candidates.filter(({score}) => score === candidate.score) : [];
  const source = [{label: `${sportName(sport)} season stats`, href: `data/stats/${sport.toLowerCase()}.json`}];
  if (new Set(ties.map(({row}) => `${row.name}|${row.team ?? ""}`)).size > 1) {
    const choices = [...new Set(ties.map(({row}) => row.team ? `${row.name} (${row.team})` : row.name))].slice(0, 4);
    return reply(`Which one did you mean? I found ${choices.join(", ")}.`, {sport, links: source});
  }
  const kind = candidate?.kind ?? (players ? "players" : teams ? "teams" : "players");
  const group = feed[kind];
  let metric = metricFor(group.metrics, question);
  if (leaders && !candidate) {
    // A football team-only metric can also be requested without the word “team”.
    const useTeams = !players && !teams && !metric && metricFor(feed.teams.metrics, question);
    const ranked = useTeams ? feed.teams : group;
    metric = useTeams || metric || defaultMetric(ranked, kind);
    if (!metric) return null;
    const order = metric.direction === "asc" ? 1 : -1;
    const rows = ranked.rows.filter((row) => finite(row.stats?.[metric.key]))
      .sort((a, b) => order * (a.stats[metric.key] - b.stats[metric.key]));
    if (!rows.length) return null;
    let rank = 1;
    const lines = rows.slice(0, 5).map((row, index) => {
      if (index && rows[index - 1].stats[metric.key] !== row.stats[metric.key]) rank = index + 1;
      return `${rank}. ${row.name} — ${showMetric(row.stats[metric.key], metric)}`;
    });
    return reply(`${sportName(sport)} ${metric.label.toLowerCase()} leaders in the published season snapshot (updated ${dateStamp(feed.as_of)}).\n${lines.join("\n")}`, {sport, links: source});
  }
  if (!candidate) return null;
  const {row} = candidate;
  const heading = `${row.name}${row.team ? ` (${row.team})` : ""}`;
  if (/\b(record|standings)\b/.test(question) && kind === "teams" && finite(row.stats?.wins) && finite(row.stats?.losses)) {
    const ties = row.stats.ties > 0 ? `–${row.stats.ties}` : "";
    return reply(`The published season record for ${heading} is ${row.stats.wins}–${row.stats.losses}${ties}, updated ${dateStamp(feed.as_of)}.`,
      {sport, subject: row.name, links: source});
  }
  const metrics = metric ? [metric] : group.metrics.filter(({key}) => finite(row.stats?.[key])).slice(0, 5);
  if (!metrics.length || (metric && !finite(row.stats?.[metric.key]))) {
    return reply(`${heading} is in the season snapshot. The published stats do not include a value${metric ? ` for ${metric.label.toLowerCase()}` : ""}.`,
      {sport, subject: row.name, links: source});
  }
  const facts = metrics.map((stat) => {
    const value = row.stats[stat.key];
    const populated = group.rows.filter((other) => finite(other.stats?.[stat.key]));
    const rank = 1 + populated.filter((other) => (stat.direction === "asc" ? other.stats[stat.key] < value : other.stats[stat.key] > value)).length;
    return `• ${stat.label} — ${showMetric(value, stat)} (rank ${rank} of ${populated.length})`;
  });
  return reply(`${heading} in the published season stats (updated ${dateStamp(feed.as_of)}).\n${facts.join("\n")}`,
    {sport, subject: row.name, links: source});
}

function scoreFor(game) {
  return game.rows?.map(({actual}) => actual).find((score) => finite(score?.away) && finite(score?.home));
}

function archiveDate(question, now) {
  if (/\byesterday\b/.test(question)) return dateKey(now - DAY);
  if (/\btoday\b/.test(question)) return dateKey(now);
  const iso = /\b(20\d{2}) (\d{2}) (\d{2})\b/.exec(question);
  return iso ? `${iso[1]}-${iso[2]}-${iso[3]}` : "";
}

function archiveSubject(query) {
  let subject = query;
  for (const [, words] of sportWords) subject = subject.replace(words, " ");
  return subject.replace(/\b(20\d{2} \d{2} \d{2}|today|yesterday|last night|who|won|win|beat|what|was|were|the|final|score|scores|result|results|game|games|latest|recent|last|did|for|of|all|sports|show|tell|me|this|in|at|on|and)\b/g, " ")
    .trim();
}

function modelHealth(index, scope) {
  const labels = [];
  for (const sport of scope) {
    const {blend, raw} = index.health?.[sport]?.forecasts ?? {};
    if (!blend || !raw || blend.n !== raw.n || !blend.n || ![blend.brier, raw.brier].every(finite)) continue;
    const loss = [blend.log_loss, raw.log_loss].every(finite)
      ? ` · log loss ${blend.log_loss.toFixed(3)} vs ${raw.log_loss.toFixed(3)}` : "";
    labels.push(`• ${sportName(sport)} — Brier ${blend.brier.toFixed(3)} vs ${raw.brier.toFixed(3)}${loss} (${blend.n} matched forecasts).`);
  }
  return labels.length ? `Published model versus Polymarket midpoint results. Lower errors are better.\n${labels.join("\n")}`
    : "Matched model-versus-market performance is not available in the published results yet.";
}

export function createWayumsinAnswers({load = loadFeed} = {}) {
  const cache = new Map();
  async function fetchFeed(path) {
    const cached = cache.get(path);
    if (cached && Date.now() < cached.until) return cached.value;
    const value = Promise.resolve().then(() => load(path));
    cache.set(path, {value, until: Date.now() + CACHE_FOR});
    try { return await value; }
    catch (error) {
      if (cache.get(path)?.value === value) cache.delete(path);
      throw error;
    }
  }

  async function recentResults(index, sports, query, now, selected, targeted) {
    const date = archiveDate(query, now);
    const files = sports.flatMap((sport) => (index.archives?.[sport] ?? []).slice(0, 3)
      .filter(({path}) => new RegExp(`^data/results/${sport.toLowerCase()}/\\d{4}-W\\d{2}\\.json$`).test(path))
      .map(({path}) => ({path, sport})));
    const outcomes = await Promise.allSettled(files.map(async ({path, sport}) => {
      const data = await fetchFeed(path);
      if (data?.schema !== 1 || data.sport !== sport || !Array.isArray(data.games)) return [];
      return data.games.map((game) => ({...game, sport}));
    }));
    const matches = outcomes.flatMap((outcome) => outcome.status === "fulfilled" ? outcome.value : [])
      .filter((game) => scoreFor(game) && (!date || dateKey(game.start) === date))
      .map((game) => ({game, score: (selected && game.id === selected.id && game.sport === selected.sport ? 1000 : 0)
        + nameScore(query, game.away, true) + nameScore(query, game.home, true)}));
    matches.sort((a, b) => b.score - a.score || stamp(b.game.start) - stamp(a.game.start));
    if (!matches.length || (targeted && matches[0].score === 0)) return null;
    const top = matches[0].score;
    const rows = matches.filter(({score}) => top === 0 || score > 0).slice(0, top ? 1 : 5);
    const scores = rows.map(({game}) => {
      const score = scoreFor(game);
      return `• ${game.away.name} ${score.away}, ${game.home.name} ${score.home} (${dateStamp(game.start)})`;
    });
    return reply(`Published final ${rows.length === 1 ? "score" : "scores"}.\n${scores.join("\n")}`,
      {sport: rows.length === 1 ? rows[0].game.sport : undefined, links: resultsLinks([...new Set(rows.map(({game}) => game.sport))])});
  }

  async function answer(question, context = {}, {previous} = {}) {
    const query = normalize(question);
    const now = finite(stamp(context.now)) ? stamp(context.now) : Date.now();
    const games = Array.isArray(context.slate?.games) ? context.slate.games.filter((game) => game.away?.name && game.home?.name) : [];
    const selected = context.gameId == null ? null : games.find((game) => game.sport === context.sport && String(game.id) === String(context.gameId));
    const explicit = sportWords.find(([, regex]) => regex.test(query))?.[0];
    const followup = query.split(" ").length <= 5 || /\b(they|he|she|their|his|her|what about)\b/.test(query);
    const performance = /\b(model (?:health|performance|accuracy|performing)|model (?:is )?doing|brier|log loss)\b/.test(query);
    const archive = performance || /\b(results?|final scores?|who won|last game|beat|won yesterday|(?:model|picks|bets) win rate|hit rate|recorded picks|graded)\b/.test(query);
    const ranked = /\b(leads?|leading|leaderboard|leaders|rankings?|top [1-9]|most|highest)\b/.test(query);
    const stats = ranked || /\b(stats?|statistics|win (?:rate|percentage)|record|standings|averages?|per game|ppg|rpg|apg|mpg|passing yards|receiving yards|rushing yards|rebounds|assists|blocks|steals)\b/.test(query);
    const bet = /\b(best|top|strongest|good) (?:\w+ ){0,3}(?:bet|bets|picks?|value|edges?|plays?|props?)\b|\b(should i bet|what should i bet|what should i play|what to bet|any bets|best bet|mental plays|strong plays)\b/.test(query);
    const sports = [...new Set(games.filter((game) => nameScore(query, game.away, true) || nameScore(query, game.home, true)).map(({sport}) => sport))];
    const sport = explicit ?? (sports.length === 1 ? sports[0] : undefined)
      ?? (sportIds.has(context.sport) ? context.sport : undefined) ?? (followup && sportIds.has(previous?.sport) ? previous.sport : undefined);
    const allSports = !explicit && /\b(all sports|every sport|entire slate|all games|across sports)\b/.test(query);
    const scoped = sport && !allSports ? games.filter((game) => game.sport === sport) : games;
    const here = !allSports && /\b(this game|this matchup|this match|this one)\b/.test(query) ? selected : null;
    const teamGames = scoped.map((game) => ({game, score: nameScore(query, game.away, true) + nameScore(query, game.home, true)}))
      .filter(({score}) => score > 0).sort((a, b) => b.score - a.score || stamp(a.game.start) - stamp(b.game.start));
    const isSlateFresh = !context.slateFailed && stamp(context.slate?.generated_at) <= now
      && stamp(context.slate?.generated_at) >= now - FRESH_FOR;

    if (bet) {
      if (!isSlateFresh) return reply("The published slate is unavailable or out of date. I’ll wait for a fresh update before ranking picks.", {sport});
      const mode = /\b(props?|player props)\b/.test(query) ? "props" : /\b(spreads?|cover)\b/.test(query) ? "spread"
        : /\b(totals?|over under)\b/.test(query) ? "total" : /\b(game lines|lines)\b/.test(query) ? "lines" : "all";
      if (/\b(moneyline|straight up|winner)\b/.test(query)) {
        return reply("Mental Models tracks straight-up winner forecasts separately from qualified picks. Ask who’s favored in a specific matchup for the model’s win probabilities.", {sport});
      }
      const named = here ? [here] : teamGames.length ? teamGames.map(({game}) => game) : scoped;
      const shortlist = recommend(named, now, mode, query).slice(0, /\b(bets|picks|props|plays|top 3)\b/.test(query) ? 3 : 1);
      if (!shortlist.length) return reply("No fresh published picks qualify for that request on today’s slate.", {sport});
      const picks = shortlist.map(({game, market, side}) => {
        const edge = `${new Intl.NumberFormat("en-US", {maximumFractionDigits: 1}).format(side.edge * 100)} pp`;
        const quote = side.execution?.quoted_at ? ` · quote ${timeLabel(side.execution.quoted_at)}` : "";
        return `• ${game.away.name} at ${game.home.name} — ${selection(market, side)} (${normalizedTier(side.tier)}). Model ${pct(side.model)} · Polymarket ${pct(side.face)} · edge +${edge}${quote}.`;
      });
      return reply(`Highest published model edge${shortlist.length > 1 ? "s" : ""} among qualifying picks for today. Slate updated ${timeLabel(context.slate.generated_at)}.\n${picks.join("\n")}`,
        {sport, links: shortlist.map(({game, props}) => gameLink(game, props ? "props" : "lines"))});
    }

    if (archive) {
      const scope = sport && !allSports ? [sport] : [...sportIds];
      try {
        const index = await fetchFeed("data/results.json");
        if (index?.schema !== 1 || !Array.isArray(index.summary)) throw new Error("Invalid results index");
        if (performance) return reply(modelHealth(index, scope), {sport, links: resultsLinks(scope)});
        const subject = /\b(results?|final scores?|who won|beat|last game)\b/.test(query) && archiveSubject(query);
        if (teamGames.length || selected || subject || /\b(final scores?|who won|beat|last game|yesterday|today)\b/.test(query) || archiveDate(query, now)) {
          return await recentResults(index, scope, query, now, teamGames.length || subject ? null : selected,
            Boolean(teamGames.length || selected || subject))
            ?? reply("I don’t see a verified final for that matchup in the recent results archive.", {sport, links: resultsLinks(scope)});
        }
        const lines = [];
        for (const id of scope) {
          const gameRows = index.summary.filter((row) => row.sport === id && row.category === "game_lines");
          const propRows = index.summary.filter((row) => row.sport === id && row.category === "player_props");
          const summarize = (rows, name) => {
            const wins = rows.reduce((sum, row) => sum + (row.wins ?? 0), 0);
            const losses = rows.reduce((sum, row) => sum + (row.losses ?? 0), 0);
            return rows.length ? `${name} ${wins}–${losses}${wins + losses ? ` (${pct(wins / (wins + losses))})` : ""}` : "";
          };
          const groups = [summarize(gameRows, "game lines"), summarize(propRows, "props")].filter(Boolean);
          if (groups.length) lines.push(`• ${sportName(id)} — ${groups.join(" · ")}`);
        }
        return reply(lines.length ? `Settled qualified picks in the published results ledger (wins–losses).\n${lines.join("\n")}`
          : "I don’t see any settled qualified picks for that sport in the published results ledger.", {sport, links: resultsLinks(scope)});
      } catch {
        return reply("The published results feed is unavailable right now.", {sport});
      }
    }

    if (stats) {
      if (!sport) return reply("Which sport? I can pull season stats for NFL, NBA, college football, and both college basketball leagues.");
      try {
        const feed = await fetchFeed(`data/stats/${sport.toLowerCase()}.json`);
        if (feed?.schema !== 1 || feed.sport !== sport || ![feed.players, feed.teams].every((part) => Array.isArray(part?.rows) && Array.isArray(part.metrics))) {
          throw new Error("Invalid stats feed");
        }
        const players = /\b(players?|qb|quarterbacks?)\b/.test(query);
        const teams = !players && /\b(teams?|defenses?|offenses?|standings|record)\b/.test(query);
        const options = {sport, leaders: ranked, players, teams};
        return seasonReply(feed, query, options)
          ?? (followup && previous?.subject ? seasonReply(feed, `${query} ${normalize(previous.subject)}`, options) : null)
          ?? reply(`Which ${sportName(sport)} team, player, or stat would you like to look up?`, {sport});
      } catch {
        return reply(`The published ${sportName(sport)} season-stats snapshot is unavailable right now.`, {sport});
      }
    }

    if (/\b(schedule|slate|upcoming games|games tonight|games today|who plays|who is playing|whos playing)\b/.test(query)) {
      if (!isSlateFresh) return reply("The published schedule is unavailable or out of date right now.", {sport});
      const scheduled = scoped.filter((game) => scheduledForToday(game, now))
        .sort((a, b) => stamp(a.start) - stamp(b.start));
      const gamesToShow = scheduled.slice(0, 5);
      const today = gamesToShow.map((game) => `• ${game.away.name} at ${game.home.name} — ${timeLabel(game.start)}`);
      return reply(today.length ? `Today’s published schedule${scheduled.length > 5 ? `, next 5 of ${scheduled.length}` : ""}.\n${today.join("\n")}`
        : "There are no upcoming games for that request on today’s published schedule.", {sport, links: gamesToShow.map((game) => gameLink(game))});
    }

    const matchup = teamGames.find(({game}) => !hasStarted(game, now))?.game ?? selected;
    if (/\b(injury|injuries|availability|injured|inactive|lineup|roster|questionable|who is out)\b/.test(query)) {
      if (!matchup) return reply("Which matchup should I check for availability reports?", {sport});
      const links = [gameLink(matchup, "injuries")];
      if (!isSlateFresh || hasStarted(matchup, now) || !freshest(matchup, now)) {
        return reply("A fresh pregame availability report for that matchup is unavailable.", {sport: matchup.sport, links});
      }
      const reports = (matchup.injuries ?? []).filter((row) => row.name && row.status && row.source && finite(stamp(row.reported_at)) && stamp(row.reported_at) <= now);
      const match = reports.filter((row) => nameScore(query, row));
      const shown = (match.length ? match : reports).slice(0, 8);
      const claims = shown.map((row) => `• ${row.name} — ${row.status}${row.team ? ` (${row.team})` : ""}, reported ${dateStamp(row.reported_at)} at ${timeLabel(row.reported_at)}.`);
      return reply(claims.length ? `Published availability reports for ${matchup.away.name} at ${matchup.home.name}.\n${claims.join("\n")}`
        : "The site does not have a verified pregame availability report for this matchup.", {sport: matchup.sport, links});
    }
    if (/\b(favored|favourite|favorite|projection|predict|forecast|win chance|win probability|matchup|winner|who wins|odds|spread|total)\b/.test(query) && matchup) {
      const projection = matchup.projection ?? {};
      if (!isSlateFresh || hasStarted(matchup, now) || !freshest(matchup, now) || !freezeView(matchup, now).eligible || !finite(projection.home_win) || !finite(projection.away_win)) {
        return reply("A fresh pregame forecast for that matchup is unavailable.", {sport: matchup.sport, links: [gameLink(matchup)]});
      }
      const moneyline = matchup.markets?.find((item) => marketFamily(item) === "winner");
      const prices = ["away", "home"].map((side) => {
        const quote = moneyline?.sides?.find(({key}) => key === side)?.face;
        return `${matchup[side].name} ${pct(projection[`${side}_win`])} model${isProbability(quote) ? ` · ${pct(quote)} Polymarket` : ""}`;
      });
      const total = matchup.markets?.find((item) => marketFamily(item) === "total")?.line;
      const spread = matchup.markets?.find((item) => marketFamily(item) === "spread");
      const lines = [finite(total) ? `Polymarket total ${decimal(total)}` : "",
        ...(spread?.sides ?? []).flatMap((side) => finite(side.line) ? [selection(spread, side)] : [])].filter(Boolean);
      const spreadOrTotal = lines.length ? `\n${lines.join(" · ")}` : "";
      return reply(`${matchup.away.name} at ${matchup.home.name}, ${timeLabel(matchup.start)}.\n${prices.join("\n")}${spreadOrTotal}`,
        {sport: matchup.sport, links: [gameLink(matchup)]});
    }
    return reply("I couldn’t find that in the published site data. Ask me about today’s qualifying picks, a matchup, season stats, or recent results.", {sport, matched: false});
  }

  return answer;
}
