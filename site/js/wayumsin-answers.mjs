import {
  SPORTS, TIERS, dateKey, dateStamp, decimal, finite, freezeView, hasStarted, loadFeed,
  marketCategory, marketFamily, normalizedTier, pct, routeLink, scheduledForToday, sportName, timeLabel,
} from "./data.mjs";
import {createSeasonSearch, wantsSeasonStats} from "./wayumsin-stats.mjs";

const FRESH_FOR = 35 * 60_000;
const CACHE_FOR = 5 * 60_000;
const DAY = 86_400_000;
const sportIds = new Set(SPORTS.map(({id}) => id));
const qualifiedTiers = new Set(TIERS.slice(0, 4));
const sportWords = [
  ["WCBB", /\b(wcbb|wbb|ncaaw|wncaab|women s (?:college )?basketball|womens (?:college )?basketball)\b/],
  ["CBB", /\b(cbb|mcbb|mbb|ncaam|ncaab|men s (?:college )?basketball|mens (?:college )?basketball)\b/],
  ["CFB", /\b(cfb|ncaaf|college football)\b/],
  ["NFL", /\b(nfl|pro football|(?:monday|sunday|thursday) night football|mnf|snf|tnf)\b/],
  ["NBA", /\b(nba|pro basketball)\b/],
];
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

function reply(text, {links = [], sport, subject, gameId, matched = true} = {}) {
  return {text, links, matched, sport, subject, gameId, facts: matched ? text : ""};
}

function nameScore(query, row, team = false) {
  const full = normalize(row?.name);
  if (!full) return 0;
  if (contains(query, full)) return full.length + 60;
  const parts = full.split(" ");
  const location = parts.slice(0, -1).join(" ");
  if (team && parts.length > 2 && contains(query, location)) return location.length + 30;
  const abbr = normalize(row.abbr ?? row.abbreviation);
  if (team && abbr.length >= 2 && !stopNames.has(abbr) && contains(query, abbr)) return abbr.length + 10;
  if (parts.length < 2) return 0;
  const short = team ? [parts.at(-1), location] : [parts.at(-1)];
  return Math.max(0, ...short.filter((name) => name.length >= 4 && !stopNames.has(name) && contains(query, name))
    .map((name) => name.length));
}

function freshest(game, now) {
  const captured = stamp(game.freeze?.captured_at ?? game.captured_at ?? game.observed_at);
  return finite(captured) && captured <= now && captured >= now - FRESH_FOR;
}

function playerName(row) {
  return row?.player?.name ?? row?.player_name ?? (typeof row?.player === "string" ? row.player : row?.name);
}

function playerMatch(game, query) {
  return Math.max(0, ...(game.injuries ?? []).map((row) => nameScore(query, row)),
    ...(game.markets ?? []).filter((row) => marketCategory(row) === "Player Props")
      .map((market) => nameScore(query, {name: playerName(market)})));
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

function scoreFor(game) {
  return game.rows?.map(({actual}) => actual).find((score) => finite(score?.away) && finite(score?.home));
}

function requestedDate(question, now) {
  const shift = /\b(yesterday|last night)\b/.test(question) ? -1 : /\btomorrow\b/.test(question) ? 1 : 0;
  if (shift) return new Date(stamp(dateKey(now)) + shift * DAY).toISOString().slice(0, 10);
  if (/\b(today|tonight)\b/.test(question)) return dateKey(now);
  const iso = /\b(20\d{2}) (\d{2}) (\d{2})\b/.exec(question);
  return iso ? `${iso[1]}-${iso[2]}-${iso[3]}` : "";
}

function afterSport(query) {
  let subject = query;
  for (const [, words] of sportWords) subject = subject.replace(words, " ");
  return subject;
}

function archiveSubject(query) {
  return afterSport(query).replace(/\b(20\d{2} \d{2} \d{2}|today|tonight|tomorrow|yesterday|last night|who|won|win|winnings?|beat|lose|lost|what|was|were|the|final|scored?|scores|result|results|game|games|latest|recent|last|did|for|of|all|sports|show|tell|me|this|matchup|in|at|on|and)\b/g, " ").trim();
}

function pickSubject(query) {
  return afterSport(query).replace(/\b(20\d{2} \d{2} \d{2}|passing yards|rushing yards|receiving yards|anything|worth|any|best|biggest|top|strongest|good|favorite|favored|take|like|value|edge|edges|pick|picks|bet|bets|betting|play|plays|prop|props|sports|sportsbook|market|lines|line|spread|spreads|total|totals|over|under|points|rebounds|assists|steals|blocks|touchdowns?|moneyline|straight up|cover|covers|today|tonight|tomorrow|current|what|whats|s|now|is|are|the|game|games|matchup|which|have|has|should|can|could|would|please|give|get|some|few|tell|think|i|you|we|do|on|in|or|for|of|to|an|a|all|across|sport|sporting|show|me|this|entire|slate|anywhere)\b/g, " ")
    .replace(/\b\d+\b/g, " ").trim();
}

function upcoming(game, now) {
  return finite(stamp(game.start)) && !hasStarted(game, now) && !/cancel|postpon|^ppd$/i.test(game.status ?? "");
}

function weekKey(value) {
  const date = new Date(`${value}T12:00:00Z`);
  if (!finite(date.getTime()) || date.toISOString().slice(0, 10) !== value) return null;
  date.setUTCDate(date.getUTCDate() + 4 - (date.getUTCDay() || 7));
  const year = date.getUTCFullYear();
  const week = Math.ceil(((date - Date.UTC(year, 0, 1, 12)) / DAY + 1) / 7);
  return `${year}-W${String(week).padStart(2, "0")}`;
}

const PLAYER_BOX_FIELDS = [
  ["passing_yards", /\bpassing yards\b/, "passing yards"], ["rushing_yards", /\brushing yards\b/, "rushing yards"],
  ["receiving_yards", /\breceiving yards\b/, "receiving yards"], ["receptions", /\breceptions\b/, "receptions"],
  ["points", /\b(points|pts|ppg|scored?)\b/, "points"], ["assists", /\b(assists|ast|apg)\b/, "assists"],
  ["rebounds", /\b(rebounds|reb|rpg)\b/, "rebounds"], ["threes", /\b(threes|3s|3 pointers|three pointers)\b/, "made threes"],
  ["steals", /\bsteals\b/, "steals"], ["blocks", /\bblocks\b/, "blocks"],
];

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

function settledSummary(index, scope, sport) {
  const lines = [];
  for (const id of scope) {
    const sportRows = index.summary.filter((row) => row.sport === id);
    const pieces = [];
    for (const [category, label] of [["game_lines", "game lines"], ["player_props", "props"]]) {
      const rows = sportRows.filter((row) => row.category === category);
      if (!rows.length) continue;
      const wins = rows.reduce((sum, row) => sum + (row.wins ?? 0), 0);
      const losses = rows.reduce((sum, row) => sum + (row.losses ?? 0), 0);
      pieces.push(`${label} ${wins}–${losses}${wins + losses ? ` (${pct(wins / (wins + losses))})` : ""}`);
    }
    if (pieces.length) lines.push(`• ${sportName(id)} — ${pieces.join(" · ")}`);
  }
  return reply(lines.length ? `Settled qualified picks in the published results ledger (wins–losses).\n${lines.join("\n")}`
    : "The published results ledger has no settled qualified picks for that scope.", {sport, links: resultsLinks(scope)});
}

function scorecardProgress(index, scope, ensemble, sport) {
  const rows = ensemble ? index.line_ensemble : index.shadow;
  const markets = [["moneyline", "ML"], ["spread", "spread"], ["total", "total"]];
  const lines = scope.map((id) => {
    const cells = markets.map(([family, label]) => {
      const row = rows?.find((item) => item.sport === id && item.family === family);
      if (!finite(row?.gate_games) || !finite(row?.min_games)) return `${label} count unpublished`;
      const status = typeof row.status === "string" ? `, ${row.status.replaceAll("_", " ")}` : "";
      return `${label} ${row.gate_games}/${row.min_games}${status}`;
    });
    return `• ${sportName(id)} — ${cells.join(" · ")}`;
  });
  return reply(`${ensemble ? "Quote-blind ensemble" : "Active shadow"} scorecard, matched games by market.\n${lines.join("\n")}`,
    {sport, links: resultsLinks(scope)});
}

function pregameAnswer(game, now, fresh) {
  const projection = game.projection ?? {};
  const details = {sport: game.sport, gameId: game.id, links: [gameLink(game)]};
  if (!fresh || hasStarted(game, now) || !freshest(game, now) || !freezeView(game, now).eligible
      || !isProbability(projection.home_win) || !isProbability(projection.away_win)) {
    return reply("A fresh pregame forecast for that matchup is unavailable.", details);
  }
  const moneyline = game.markets?.find((market) => market.main !== false && marketFamily(market) === "winner");
  const probabilities = ["away", "home"].map((side) => {
    const quote = moneyline?.sides?.find(({key}) => key === side)?.face;
    return `${game[side].name}: ${pct(projection[`${side}_win`])} model${isProbability(quote) ? ` · ${pct(quote)} Polymarket` : ""}`;
  });
  const predicted = finite(projection.away) && finite(projection.home)
    ? `Projected score: ${game.away.abbr || game.away.name} ${decimal(projection.away)}, ${game.home.abbr || game.home.name} ${decimal(projection.home)}.` : "";
  const total = game.markets?.find((market) => market.main !== false && marketFamily(market) === "total")?.line;
  const spread = game.markets?.find((market) => market.main !== false && marketFamily(market) === "spread");
  const lines = [finite(total) ? `Polymarket total ${decimal(total)}` : "",
    ...(spread?.sides ?? []).filter((side) => finite(side.line) || finite(spread.home_line ?? spread.line))
      .map((side) => selection(spread, side))].filter(Boolean).join(" · ");
  return reply([`${game.away.name} at ${game.home.name} · ${timeLabel(game.start)}`, ...probabilities, predicted, lines]
    .filter(Boolean).join("\n"), details);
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

  const searchSeason = createSeasonSearch(fetchFeed, reply);

  async function archivedGames(index, sports, date) {
    const week = date && weekKey(date);
    const files = sports.flatMap((sport) => (index.archives?.[sport] ?? [])
      .filter(({path}) => new RegExp(`^data/results/${sport.toLowerCase()}/\\d{4}-W\\d{2}\\.json$`).test(path)
        && (!week || path.endsWith(`/${week}.json`)))
      .slice(0, 3)
      .map(({path}) => ({path, sport})));
    const outcomes = await Promise.allSettled(files.map(async ({path, sport}) => {
      const data = await fetchFeed(path);
      if (data?.schema !== 1 || data.sport !== sport || !Array.isArray(data.games)) return [];
      return data.games.map((game) => ({...game, sport}));
    }));
    return outcomes.flatMap((outcome) => outcome.status === "fulfilled" ? outcome.value : [])
      .filter((game) => !date || dateKey(game.start) === date);
  }

  async function recentResults(index, sports, query, date, selected, targeted) {
    const matches = (await archivedGames(index, sports, date)).filter((game) => scoreFor(game))
      .map((game) => ({game, score: (selected && game.id === selected.id && game.sport === selected.sport ? 1000 : 0)
        + nameScore(query, game.away, true) + nameScore(query, game.home, true)}));
    matches.sort((a, b) => b.score - a.score || stamp(b.game.start) - stamp(a.game.start));
    if (!matches.length || (targeted && matches[0].score === 0)) return null;
    const top = matches[0].score;
    const rows = matches.filter(({score}) => top === 0 || score > 0).slice(0, top ? 1 : 5);
    const scores = rows.map(({game}) => {
      const score = scoreFor(game);
      if (rows.length === 1 && score.away !== score.home) {
        const winner = score.away > score.home ? "away" : "home";
        const loser = winner === "away" ? "home" : "away";
        return `${game[winner].name} beat ${game[loser].name} ${score[winner]}–${score[loser]} (${dateStamp(game.start)}).`;
      }
      return `• ${game.away.name} ${score.away}, ${game.home.name} ${score.home} (${dateStamp(game.start)})`;
    });
    return reply(`Published final ${rows.length === 1 ? "score" : "scores"}.\n${scores.join("\n")}`,
      {sport: rows.length === 1 ? rows[0].game.sport : undefined, gameId: rows.length === 1 ? rows[0].game.id : undefined,
        links: resultsLinks([...new Set(rows.map(({game}) => game.sport))])});
  }

  async function dailyPerformance(index, sports, date, sport) {
    const tally = new Map();
    for (const game of await archivedGames(index, sports, date)) {
      for (const row of game.rows ?? []) {
        if (row.record_kind !== "play" || !["WIN", "LOSS"].includes(row.grade)) continue;
        const label = `${sportName(game.sport)} ${row.category === "player_props" ? "props" : "game lines"}`;
        const counts = tally.get(label) ?? [0, 0];
        counts[row.grade === "WIN" ? 0 : 1]++;
        tally.set(label, counts);
      }
    }
    const lines = [...tally].map(([label, [wins, losses]]) => `• ${label}: ${wins}–${losses} (${pct(wins / (wins + losses))})`);
    return reply(lines.length ? `Published qualified picks for games on ${dateStamp(date)} (wins–losses).\n${lines.join("\n")}`
      : `The results archive has no settled wins or losses for qualifying picks on ${dateStamp(date)} in that scope.`,
    {sport, links: resultsLinks(sports)});
  }

  async function recentPlayerStat(index, sports, query, date, metric) {
    const rows = [];
    const [family, , label] = metric;
    for (const game of await archivedGames(index, sports.filter((id) => id === "NBA" || id === "NFL"), date)) {
      const known = new Map();
      for (const row of game.rows ?? []) {
        if (row.category !== "player_props" || row.family !== family || !["WIN", "LOSS", "PUSH"].includes(row.grade)) continue;
        const player = playerName(row);
        const score = nameScore(query, {name: player});
        const stat = finite(row.actual) ? row.actual : row.actual?.stat;
        if (!score || !finite(stat)) continue;
        if (!known.has(player)) known.set(player, {score, values: new Set()});
        known.get(player).values.add(stat);
      }
      for (const [player, {score, values}] of known) {
        if (values.size === 1) rows.push({game, score, player, value: [...values][0]});
      }
    }
    rows.sort((a, b) => b.score - a.score || stamp(b.game.start) - stamp(a.game.start));
    const best = rows[0];
    if (!best) return null;
    if (new Set(rows.filter((x) => x.score === best.score).map((x) => x.player)).size > 1) {
      return reply("Several players match that name. Which full name should I check?", {matched: false});
    }
    const {game, player, value} = best;
    return reply(`${player} recorded ${decimal(value)} ${label} for ${game.away.name} at ${game.home.name} on ${dateStamp(game.start)}. That is the latest matching stat in the published player-prop results.`,
      {sport: game.sport, subject: player, links: resultsLinks([game.sport])});
  }

  async function answer(question, context = {}, {previous, interpretation} = {}) {
    const query = normalize(question).replace(/\b(what|who|how) s\b/g, "$1 is");
    const now = finite(stamp(context.now)) ? stamp(context.now) : Date.now();
    const games = Array.isArray(context.slate?.games) ? context.slate.games.filter((game) => game.away?.name && game.home?.name) : [];
    const selected = context.gameId == null ? null : games.find((game) => game.sport === context.sport && String(game.id) === String(context.gameId));
    const explicit = sportWords.find(([, regex]) => regex.test(query))?.[0];
    const followup = /\b(he|she|they|them|their|his|her|that game|what about|how about|and the|why|what does that mean)\b/.test(query);
    const intent = interpretation?.intent;
    const date = requestedDate(query, now);
    const today = dateKey(now);
    const here = /\b(this game|this matchup|this match|this one|that game|same game)\b/.test(query);
    const allSports = !explicit && /\b(all sports|every sport|entire slate|all games|across sports)\b/.test(query);

    const shadowProgress = /\b(shadow|ensemble|50 games|50 game gate|50 game threshold|50 matched)\b/.test(query);
    const performance = shadowProgress || intent === "performance"
      || /\b(?:brier|log loss|models? (?:health|performance|accuracy|performing)|model (?:is )?doing)\b/.test(query)
      || (/\b(?:models?|picks|bets)\b/.test(query) && /\b(?:how (?:is|are|did|has|have)|win rate|hit rate|grading|graded|record|recorded)\b/.test(query));
    const playerMetric = /\b(last game|last night|yesterday|did .+ (?:get|have|score|record))\b/.test(query)
      ? PLAYER_BOX_FIELDS.find(([, mentions]) => mentions.test(query)) : undefined;
    const archive = intent === "results" || playerMetric || /\b(results?|final scores?|who won|last game|beat|did .+ (?:win|lose)|what happened .+ (?:last night|yesterday)|won yesterday|scores? from|scores? yesterday|graded)\b/.test(query);
    const bet = !performance && (intent === "picks" || /\b(best|top|strongest|good|highest edge) (?:\w+ ){0,4}(?:bet|bets|picks?|value|edges?|plays?|props?)\b|\b(should i (?:bet|take|play)|what to bet|anything worth betting|any bets|anything worth a bet|mental plays|strong plays|give me (?:a few |some )?picks|which side (?:do you|would you) like|(?:what do you like|do you like anything) (?:today|tonight))\b/.test(query));
    const schedule = intent === "schedule" || /\b(schedule|slate|upcoming games|games (?:today|tonight|tomorrow)|games (?:are )?on|who (?:plays|is playing)|who (?:do|does) .+ play|what time .+ (?:play|start|kick|tip)|when .+ (?:play|start|kick|tip)|kickoff|tipoff)\b/.test(query);
    const injuries = intent === "injuries" || /\b(injur(?:y|ies|ed)|availability|inactive|lineups?|roster|questionable|who is out|(?:is|will) .+ (?:play|playing|available|out|sit|starting)(?: today| tonight| tomorrow)?$)\b/.test(query);
    const nuggets = /\b(broadcast nuggets?|nuggets?|historic(?:al)? angles?|trends? for this game)\b/.test(query);
    const matchupQuery = intent === "matchup" || /\b(favored|favourite|favorite|projection|predict|forecast|win chance|win probability|matchup|winner|who wins|who will win|odds|spread|total|projected score|model (?:and|vs) (?:the )?(?:market|polymarket)|what does (?:the )?(?:model|market|polymarket) (?:say|think|have)|vs|versus)\b/.test(query);

    const candidates = games.map((game) => ({
      game, score: nameScore(query, game.away, true) + nameScore(query, game.home, true),
      player: (bet || injuries || schedule) && upcoming(game, now) ? playerMatch(game, query) : 0,
    })).filter(({score, player}) => score || player);
    const sports = [...new Set(candidates.map(({game}) => game.sport))];
    const hintedSport = sportIds.has(interpretation?.sport) ? interpretation.sport : undefined;
    const sport = explicit ?? (sports.length === 1 ? sports[0] : undefined)
      ?? (sportIds.has(context.sport) ? context.sport : undefined)
      ?? (followup && sportIds.has(previous?.sport) ? previous.sport : undefined) ?? hintedSport;
    const scoped = sport && !allSports ? games.filter((game) => game.sport === sport) : games;
    const named = candidates.filter(({game}) => !sport || allSports || game.sport === sport)
      .sort((a, b) => (b.score + b.player) - (a.score + a.player) || stamp(a.game.start) - stamp(b.game.start));
    const targeted = named.length > 0;
    const fromThread = followup && previous?.gameId
      ? scoped.find((game) => String(game.id) === String(previous.gameId)) : null;
    const active = named.find(({game}) => upcoming(game, now) && (!date || dateKey(game.start) === date))?.game;
    const matchup = (here ? selected : null) ?? active ?? (targeted ? null : selected ?? fromThread);
    const fresh = !context.slateFailed && stamp(context.slate?.generated_at) <= now
      && stamp(context.slate?.generated_at) >= now - FRESH_FOR;

    if (/^(?:why (?:that|this) (?:bet|pick|play|one)|how so|what does (?:that|this) mean)$/.test(query)
        && previous?.facts?.startsWith("Highest published model edge")) {
      return reply("That pick ranked first by published edge, the gap between the model probability and the Polymarket probability for the same side. The spread or total on the linked matchup shows what needs to happen for it to win.",
        {sport: previous.sport, gameId: previous.gameId, links: previous.links});
    }

    if (bet) {
      if (!fresh) return reply("I need a fresh slate to rank qualifying picks. The latest published update is unavailable or out of date.", {sport});
      if (date && date !== today) return reply("Wayumsin ranks qualifying picks from today’s published slate. A current pregame quote for the requested date is needed.", {sport});
      const mode = /\b(props?|player props)\b/.test(query) || named.some(({player}) => player > 0) ? "props"
        : /\b(spreads?|covers?)\b/.test(query) ? "spread" : /\b(totals?|over under)\b/.test(query) ? "total"
        : /\b(game lines|lines)\b/.test(query) ? "lines" : "all";
      if (/\b(moneyline|straight up|winner)\b/.test(query)) {
        return matchup ? pregameAnswer(matchup, now, fresh)
          : reply("Straight-up forecasts are separate from qualifying spread and total picks. Which matchup’s win probabilities would you like?", {sport});
      }
      if (!here && !targeted && pickSubject(query)) {
        return reply("I couldn’t match that team, player, or market to today’s slate. Try a team, player, or league name from today’s games.", {sport});
      }
      const targets = (here || (!targeted && fromThread)) && matchup ? [matchup] : targeted ? named.map(({game}) => game) : scoped;
      const picks = recommend(targets, now, mode, query).slice(0, /\b(bets|picks|props|plays|top 3)\b/.test(query) ? 3 : 1);
      if (!picks.length) return reply("Today’s published slate has no fresh qualifying picks for that request.", {sport});
      const rows = picks.map(({game, market, side}) => {
        const edge = new Intl.NumberFormat("en-US", {maximumFractionDigits: 1}).format(side.edge * 100);
        const quote = side.execution?.quoted_at ? ` · quote ${timeLabel(side.execution.quoted_at)}` : "";
        return `• ${game.away.name} at ${game.home.name} — ${selection(market, side)} (${normalizedTier(side.tier)}). Model ${pct(side.model)} · Polymarket ${pct(side.face)} · edge +${edge} pp${quote}.`;
      });
      return reply(`Highest published model edge${picks.length > 1 ? "s" : ""} among qualifying picks for today. Slate updated ${timeLabel(context.slate.generated_at)}.\n${rows.join("\n")}`,
        {sport: sport ?? (picks.length === 1 ? picks[0].game.sport : undefined),
          gameId: picks.length === 1 ? picks[0].game.id : undefined,
          links: picks.map(({game, props}) => gameLink(game, props ? "props" : "lines"))});
    }

    if (performance || archive) {
      const scope = sport && !allSports ? [sport] : [...sportIds];
      try {
        const index = await fetchFeed("data/results.json");
        if (index?.schema !== 1 || !Array.isArray(index.summary)) throw new Error("Invalid results index");
        if (performance) {
          if (shadowProgress) return scorecardProgress(index, scope, /\bensemble\b/.test(query), sport);
          if (date) return dailyPerformance(index, scope, date, sport);
          if (/\b(win rate|record|hit rate|graded|settled)\b/.test(query)) return settledSummary(index, scope, sport);
          return reply(modelHealth(index, scope), {sport, links: resultsLinks(scope)});
        }
        if (playerMetric) {
          const requestedPlayer = followup && previous?.subject && (!sport || !previous.sport || previous.sport === sport)
            ? `${query} ${normalize(previous.subject)}` : query;
          const player = await recentPlayerStat(index, scope, requestedPlayer, date, playerMetric);
          if (player) return player;
          if (!named.some(({score}) => score > 0)) {
            return reply("I couldn’t verify that player’s game stat in the published player-prop results. Try a full name and the stat you want.", {sport});
          }
        }
        const subject = /\b(results?|final scores?|who won|beat|last game|did .+ (?:win|lose)|scores? from|scores? yesterday)\b/.test(query)
          ? archiveSubject(query) : "";
        if (targeted || selected || subject || date || /\b(final scores?|who won|beat|last game)\b/.test(query)) {
          return await recentResults(index, scope, query, date, targeted || subject ? null : selected ?? fromThread,
            Boolean(targeted || selected || subject))
            ?? reply("I don’t see a verified final for that request in the published results archive.", {sport, links: resultsLinks(scope)});
        }
        return settledSummary(index, scope, sport);
      } catch {
        return reply("The published results feed is unavailable right now.", {sport});
      }
    }

    if (schedule) {
      if (!fresh) return reply("The published schedule is unavailable or out of date right now.", {sport});
      const day = date || today;
      const scheduled = (targeted ? named.map(({game}) => game) : scoped)
        .filter((game) => dateKey(game.start) === day && upcoming(game, now))
        .sort((a, b) => stamp(a.start) - stamp(b.start));
      if (!scheduled.length) {
        const publishedDay = scoped.some((game) => dateKey(game.start) === day);
        return reply(!publishedDay && date && day !== today
          ? `I don’t have a published slate for ${dateStamp(day)} in that scope yet.`
          : `I don’t see an upcoming game matching that request in the ${dateStamp(day)} slate.`, {sport});
      }
      const shown = scheduled.slice(0, 5);
      const scopeLabel = sportName(sport) || "All sports";
      return reply(`${scopeLabel} schedule for ${dateStamp(day)}${scheduled.length > 5 ? `, next 5 of ${scheduled.length}` : ""}.\n${shown.map((game) => `• ${game.away.name} at ${game.home.name} — ${timeLabel(game.start)}`).join("\n")}`,
        {sport: sport ?? (shown.length === 1 ? shown[0].sport : undefined), gameId: shown.length === 1 ? shown[0].id : undefined,
          links: shown.map((game) => gameLink(game))});
    }

    if (injuries) {
      if (!matchup) return reply("I couldn’t match that player or team to a pregame availability report. Which matchup or league should I check?", {sport});
      const meta = {sport: matchup.sport, gameId: matchup.id, links: [gameLink(matchup, "injuries")]};
      if (!fresh || hasStarted(matchup, now) || !freshest(matchup, now)) {
        return reply("A fresh pregame availability report for that matchup is unavailable.", meta);
      }
      const reports = (matchup.injuries ?? []).filter((row) => row.name && row.status && row.source && finite(stamp(row.reported_at)) && stamp(row.reported_at) <= now);
      const matches = reports.filter((row) => nameScore(query, row));
      const asksPlayer = /\b(?:is|will) .+ (?:play|playing|available|out|sit|starting)\b/.test(query)
        && playerMatch(matchup, query) > 0;
      const shown = (matches.length || asksPlayer ? matches : reports).slice(0, 8);
      return reply(shown.length ? `Published availability for ${matchup.away.name} at ${matchup.home.name}.\n${shown.map((row) => `• ${row.name} — ${row.status}, reported ${dateStamp(row.reported_at)} at ${timeLabel(row.reported_at)}.`).join("\n")}`
        : "The site has no verified pregame availability report that answers that question.", meta);
    }

    if (nuggets && matchup) {
      const rows = (matchup.nuggets ?? []).filter(({text, source}) => text && source);
      return reply(rows.length ? `Published Broadcast Nuggets for ${matchup.away.name} at ${matchup.home.name}.\n${rows.slice(0, 4).map(({text, source}) => `• ${text} (${source})`).join("\n")}`
        : "No verified Broadcast Nuggets are published for that matchup.", {sport: matchup.sport, gameId: matchup.id, links: [gameLink(matchup, "nuggets")]});
    }

    if (intent === "stats" || (wantsSeasonStats(query) && (!matchupQuery || !/\b(this game|today|tonight|odds|spread|win chance|win probability)\b/.test(query)))) {
      return await searchSeason(query, {sport, explicitSport: explicit, previous})
        ?? reply("Which team, player, or stat should I look up?", {sport, matched: false});
    }
    if (matchupQuery) {
      return matchup ? pregameAnswer(matchup, now, fresh) : reply("Which matchup should I check? Include a team name or open its matchup page.", {sport, matched: false});
    }
    return reply("I couldn’t match that wording to the published data. Try a player and stat, a team and game date, or a league and market.", {sport, matched: false});
  }

  return answer;
}
