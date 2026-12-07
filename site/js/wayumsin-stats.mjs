import {SPORTS, dateStamp, finite, pct, sportName} from "./data.mjs";

const sportIds = SPORTS.map(({id}) => id);
const known = (sport) => sportIds.includes(sport) ? sport : undefined;
const normalize = (value) => String(value ?? "").normalize("NFD").replace(/\p{Diacritic}/gu, "").toLowerCase().replace(/[^\p{L}\p{N}]+/gu, " ").trim();
const contains = (query, name) => name && ` ${query} `.includes(` ${name} `);
const number = new Intl.NumberFormat("en-US", {maximumFractionDigits: 2});
const common = new Set("the this that had has for from with at on to in of or as is he she it be by if no we us vs you me how did who all and per last most best team game player stats points rank teams state college university north east west south jr sr ii iii iv".split(" "));
const aliases = new Map([
  ["lebron james", ["lebron"]], ["victor wembanyama", ["wemby"]], ["luka doncic", ["luka"]],
  ["shai gilgeous alexander", ["sga", "shai"]], ["stephen curry", ["steph", "steph curry"]],
  ["giannis antetokounmpo", ["giannis"]], ["nikola jokic", ["joker"]], ["kevin durant", ["kd"]],
  ["anthony edwards", ["ant man"]], ["philadelphia 76ers", ["sixers"]],
  ["portland trail blazers", ["blazers"]], ["new england patriots", ["pats"]],
  ["tampa bay buccaneers", ["bucs"]], ["san francisco 49ers", ["niners"]],
  ["north carolina tar heels", ["north carolina", "tar heels"]], ["duke blue devils", ["blue devils"]],
]);
const footballProfiles = {
  QB: ["passing_yards", "passing_yards_per_game", "passing_tds", "passing_interceptions", "completion_pct"],
  RB: ["rushing_yards", "rushing_yards_per_game", "rushing_tds", "yards_per_carry", "receiving_yards"],
  WR: ["receiving_yards", "receiving_yards_per_game", "receiving_tds", "receptions", "targets"],
  TE: ["receiving_yards", "receiving_yards_per_game", "receiving_tds", "receptions", "targets"],
  DL: ["def_sacks", "def_qb_hits", "def_tackles_for_loss", "def_tackles_solo", "def_fumbles_forced"],
  LB: ["def_tackles_solo", "def_tackle_assists", "def_sacks", "def_tackles_for_loss", "def_interceptions"],
  DB: ["def_interceptions", "def_pass_defended", "def_tackles_solo", "def_fumbles_forced", "def_tds"],
  OL: ["games", "offensive_snaps", "penalties", "penalty_yards"],
  LS: ["games", "special_teams_snaps", "penalties", "penalty_yards"],
  K: ["fg_made", "fg_att", "fg_pct", "pat_made", "pat_pct"],
  P: ["pt_att", "pt_yards", "yards_per_punt", "net_yards_per_punt", "pt_inside_20"],
};

export function wantsSeasonStats(query) {
  return /\b(stats?|statistics|(?:this|the|current) season|averag\w*|scoring|points|assists?|rebounds?|steals?|blocks?|turnovers?|yards|touchdowns?|tds?|interceptions?|catches|completions?|shooting|(?:three|3) point(?:ers?)?|3pt|3s|threes|free throws?|sacks?|tackles?|ppg|rpg|apg|bpg|spg|mpg|record|standings|offense|defense|offensive (?:rating|efficiency)|defensive (?:rating|efficiency)|top scorers?|leaders?|leading|leads|rankings?|compare|comparison)\b/.test(query)
    || /^(who (is|are)|tell me about|how good (is|are)|what about)\b/.test(query);
}

const requestedMetrics = [
  [/\b(defensive rating|defensive efficiency)\b/, [/^points allowed per 100/]],
  [/\b(offensive rating|offensive efficiency)\b/, [/^points (?:scored )?per 100/]],
  [/\b(defenses?|defense ranking)\b/, [/^points allowed per game$/]],
  [/\b(offenses?)\b/, [/^points per game$/]],
  [/\b(passing touchdowns?|passing tds?)\b/, [/^passing tds$/]],
  [/\b(rushing touchdowns?|rushing tds?)\b/, [/^rushing tds$/]],
  [/\b(receiving touchdowns?|receiving tds?)\b/, [/^receiving tds$/]],
  [/\b(completion rate|completion percentage)\b/, [/^completion %$/]],
  [/\bcatches\b/, [/^receptions$/]],
  [/\b(win percentage|winning percentage|win rate|standings)\b/, [/^win %$/]],
  [/\b((?:three|3) point(?: shooting)? percentage|(?:three|3) point shooting|3pt percentage|shooting from deep)\b/, [/^(3pt|three-pointers|three point field goals?) %$/]],
  [/\b(free throw(?: shooting)? percentage|free throw shooting|ft percentage)\b/, [/^(ft|free throws?) %$/]],
  [/\b(field goal(?: shooting)? percentage|fg percentage)\b/, [/^(fg|field goals?) %$/]],
  [/\b(three pointers|3s|threes)\b/, [/^(three pointers made|threes made|three point field goals made)$/]],
  [/\b(ppg|scoring|top scorers?|points per game|averag\w* (?:in )?(?:scoring|points)|(?:scoring|points) averag\w*)\b/, [/^points per game$/]],
  [/\b(rpg|rebounds? per game|averag\w* (?:in )?rebounds?|rebounding)\b/, [/^rebounds per game$/]],
  [/\b(apg|assists? per game|averag\w* (?:in )?assists?)\b/, [/^assists per game$/]],
  [/\b(bpg|blocks? per game)\b/, [/^blocks per game$/]],
  [/\b(spg|steals? per game)\b/, [/^steals per game$/]],
  [/\b(mpg|minutes per game|averag\w* (?:in )?minutes)\b/, [/^minutes per game$/]],
  [/\b(points)\b/, [/^(?:total )?points$/]],
  [/\b(assists?)\b/, [/^(?:total )?assists$/]],
  [/\b(rebounds?)\b/, [/^(?:total )?rebounds$/]],
  [/\b(steals?)\b/, [/^(?:total )?steals$/]],
  [/\b(blocks?)\b/, [/^(?:total )?blocks$/]],
];

function metricFor(group, query, position) {
  const exact = group.metrics.map((metric) => ({metric, label: normalize(metric.label)}))
    .filter(({label}) => label.length >= 3 && contains(query, label)).sort((a, b) => b.label.length - a.label.length)[0];
  if (exact && /\b(total|per game|per attempt|per carry|per 100|game started)\b/.test(exact.label)) return exact.metric;
  if (/\baverag\w*\b/.test(query)) {
    const average = group.metrics.find(({label}) => / per game$/.test(label) && contains(query, normalize(label).replace(/ per game$/, "")));
    if (average) return average;
  }
  for (const [pattern, priorities] of requestedMetrics) {
    if (!pattern.test(query)) continue;
    for (const label of priorities) {
      const match = group.metrics.find(({label: name}) => label.test(name.toLowerCase()));
      if (match) return match;
    }
  }
  if (position && /\b(touchdowns?|tds?)\b/.test(query)) {
    const key = (footballProfiles[position] ?? []).find((name) => name.endsWith("_tds"));
    return group.metrics.find((metric) => metric.key === key);
  }
  if (position && !exact && /\binterceptions?\b/.test(query)) {
    const key = position === "QB" ? "passing_interceptions" : "def_interceptions";
    return group.metrics.find((metric) => metric.key === key);
  }
  return exact?.metric;
}

function defaultMetric(group, kind) {
  return group.metrics.find(({key}) => key === (group.default_metric ?? (kind === "teams" ? "win_pct" : undefined))) ?? group.metrics[0];
}

function matchName(query, row, kind) {
  const full = normalize(row.name);
  if (!full) return null;
  if (contains(query, full)) return {term: full, score: 300 + full.length};
  const alias = aliases.get(full)?.find((value) => contains(query, value));
  if (alias) return {term: alias, score: 250 + alias.length};
  const parts = full.replace(/\s(?:jr|sr|ii|iii|iv)$/, "").split(" ");
  const location = parts.slice(0, -1).join(" ");
  if (kind === "teams" && parts.length > 2 && contains(query, location)) return {term: location, score: 225 + location.length};
  const abbr = normalize(row.abbr);
  if (kind === "teams" && abbr.length >= 2 && !common.has(abbr) && contains(query, abbr)) return {term: abbr, score: 180 + abbr.length};
  if (parts.length < 2) return null;
  const short = [parts.at(-1), parts[0]]
    .filter((name) => name.length >= 4 && !common.has(name) && contains(query, name));
  const term = short.sort((a, b) => b.length - a.length)[0];
  return term ? {term, score: 100 + term.length} : null;
}

function candidates(query, rows, sport, options) {
  return options.kinds.flatMap((kind) => rows[kind].flatMap((row) => {
    const hit = matchName(query, row, kind);
    return hit ? [{...hit, row, sport, kind}] : [];
  }));
}

function optionsFor(query) {
  const player = /\b(players?|quarterbacks?|qb)\b/.test(query);
  const team = !player && /\b(teams?|defenses?|offenses?|defensive (?:rating|efficiency)|offensive (?:rating|efficiency)|standings|record)\b/.test(query);
  const leaders = /\b(leads?|leading|leaderboards?|leaders|rankings?|top (?:\d+|teams|players|scorers?|three|five|ten)|most|highest|lowest|best|worst)\b/.test(query);
  return {player, team, leaders, kinds: player ? ["players"] : team ? ["teams"] : ["teams", "players"],
    compare: /\b(compare|comparison|versus|vs|stack up|better)\b/.test(query)};
}

function decide(hits, sport, compare) {
  hits.sort((a, b) => b.score - a.score);
  if (!hits.length) return [];
  const terms = [];
  for (const hit of hits) {
    if (!terms.some((term) => contains(term, hit.term))) terms.push(hit.term);
  }
  const byTerm = terms.slice(0, compare ? 2 : 1).map((term) => {
    const rows = hits.filter((hit) => hit.term === term);
    return rows.filter(({score}) => score === rows[0].score);
  });
  const group = (hit) => `${hit.sport}|${hit.kind}`;
  const shared = byTerm.length === 2
    ? [...new Set(byTerm[0].map(group))].filter((key) => byTerm[1].some((hit) => group(hit) === key))
    : [];
  return byTerm.flatMap((best) => {
    const preferred = best.filter((hit) => hit.sport === sport);
    const winners = shared.length === 1 ? best.filter((hit) => group(hit) === shared[0]) : preferred.length ? preferred : best;
    return [...new Map(winners.map((hit) => [`${group(hit)}|${hit.row.name}|${hit.row.team ?? ""}`, hit])).values()];
  });
}

function snapshot(feed) {
  return `published season stats (updated ${dateStamp(feed.as_of)})`;
}

function display(value, metric) {
  return metric.format === "percent" ? pct(value) : number.format(value);
}

function entityLabel(row) {
  return `${row.name}${row.team ? ` (${row.team})` : ""}`;
}

function statsLink(sport) {
  return [{label: `${sportName(sport)} season stats`, href: `data/stats/${sport.toLowerCase()}.json`}];
}

function unusableRating(feed, metric) {
  return feed.sport === "NBA" && /^(off|def|net)_rating$/.test(metric.key)
    && feed.teams.rows.some((row) => Math.abs(row.stats?.[metric.key]) > 250);
}

function describe(feed, query, {row, kind, sport}, reply) {
  const group = feed[kind];
  const heading = entityLabel(row);
  const options = {sport, subject: row.name, links: statsLink(sport)};
  if (/\b(record|standings)\b/.test(query) && kind === "teams" && finite(row.stats?.wins) && finite(row.stats?.losses)) {
    const ties = row.stats.ties > 0 ? `–${row.stats.ties}` : "";
    return reply(`The record for ${heading} is ${row.stats.wins}–${row.stats.losses}${ties} in the ${snapshot(feed)}.`, options);
  }
  const position = sport === "NFL" && kind === "players" ? row.position : undefined;
  const profile = footballProfiles[position]?.map((key) => group.metrics.find((item) => item.key === key));
  const primary = profile?.[0] ?? defaultMetric(group, kind);
  const average = primary && (group.metrics.find(({label}) => label.toLowerCase() === `${primary.label.toLowerCase()} per game`)
    ?? (/per game/.test(primary.label.toLowerCase()) ? primary : null));
  const metric = metricFor(group, query, position) ?? (/\baverag\w*\b/.test(query) ? average : null);
  if (metric && unusableRating(feed, metric)) return reply("The published NBA possession estimates do not support a reliable rating. You can ask for points scored or allowed per game.", options);
  if (metric && !finite(row.stats?.[metric.key])) {
    return reply(`The ${snapshot(feed)} do not include ${metric.label.toLowerCase()} for ${heading}.`, options);
  }
  const values = (metric ? [metric] : (profile ?? group.metrics).filter((stat) => finite(row.stats?.[stat?.key])).slice(0, 5)).map((stat) => {
    const value = row.stats[stat.key];
    const ordered = group.rows.filter((other) => (!position || other.position === position) && finite(other.stats?.[stat.key]));
    const rank = 1 + ordered.filter((other) => (stat.direction === "asc" ? other.stats[stat.key] < value : other.stats[stat.key] > value)).length;
    return `• ${stat.label} — ${display(value, stat)} (rank ${rank} of ${ordered.length}${position ? ` ${position}s` : ""})`;
  });
  return reply(`${heading} in the ${snapshot(feed)}.${values.length ? `\n${values.join("\n")}` : ""}`, options);
}

function leaders(feed, query, options, reply) {
  const kind = options.team ? "teams" : "players";
  const teamMetric = !options.player && metricFor(feed.teams, query);
  const playerMetric = !options.team && metricFor(feed.players, query);
  const group = options.team || (!playerMetric && teamMetric) ? feed.teams : feed.players;
  const metric = (group === feed.teams ? teamMetric : playerMetric) ?? defaultMetric(group, kind);
  if (!metric) return null;
  if (unusableRating(feed, metric)) return reply("The published NBA possession estimates do not support reliable ratings. You can ask for points scored or allowed per game.",
    {sport: feed.sport, links: statsLink(feed.sport)});
  const naturalOrder = metric.direction === "asc" ? 1 : -1;
  const order = /\blowest\b/.test(query) ? 1 : /\b(most|highest)\b/.test(query) ? -1 : /\bworst\b/.test(query) ? -naturalOrder : naturalOrder;
  const rows = group.rows.filter((row) => finite(row.stats?.[metric.key])).sort((a, b) => order * (a.stats[metric.key] - b.stats[metric.key]));
  if (!rows.length) return null;
  const limit = /\btop three\b/.test(query) ? 3 : /\btop ten\b/.test(query) ? 10 : Math.min(10, Number(/\btop (\d+)\b/.exec(query)?.[1] || 5));
  let rank = 1;
  const lines = rows.slice(0, limit).map((row, index) => {
    if (index && rows[index - 1].stats[metric.key] !== row.stats[metric.key]) rank = index + 1;
    return `${rank}. ${row.name} — ${display(row.stats[metric.key], metric)}`;
  });
  return reply(`${sportName(feed.sport)} ${metric.label.toLowerCase()} leaders in the ${snapshot(feed)}.\n${lines.join("\n")}`,
    {sport: feed.sport, links: statsLink(feed.sport)});
}

export function createSeasonSearch(fetchFeed, reply) {
  async function fetchSport(sport) {
    const feed = await fetchFeed(`data/stats/${sport.toLowerCase()}.json`).catch(() => null);
    return feed?.schema === 1 && feed.sport === sport && [feed.teams, feed.players].every((group) =>
      Array.isArray(group?.rows) && Array.isArray(group.metrics)) ? feed : null;
  }

  async function indexCandidates(query, options) {
    const index = await fetchFeed("data/stats/entities.json").catch(() => null);
    if (index?.schema === 1 && index.sports) {
      return sportIds.flatMap((sport) => {
        const data = index.sports[sport];
        if (!Array.isArray(data?.teams) || !Array.isArray(data?.players)) return [];
        return candidates(query, {
          teams: data.teams.map(([name, abbr]) => ({name, abbr})), players: data.players.map((name) => ({name})),
        }, sport, options);
      });
    }
    // Older published builds lack a compact directory. Check the two pro feeds only.
    const feeds = await Promise.all(["NBA", "NFL"].map(fetchSport));
    return feeds.filter(Boolean).flatMap((feed) => candidates(query,
      {teams: feed.teams.rows, players: feed.players.rows}, feed.sport, options));
  }

  return async function seasonSearch(query, {sport, explicitSport, previous} = {}) {
    if (/\b(yesterday|last night|last game|last week|last (?:\d+|three|five|ten) games|this game|tonight|tomorrow|all time|career|postseason|playoffs)\b/.test(query)) return null;
    const explicit = known(explicitSport);
    const preferred = explicit ?? known(sport) ?? known(previous?.sport);
    const options = optionsFor(query);
    let feed = preferred ? await fetchSport(preferred) : null;
    const localRows = () => ({teams: feed.teams.rows, players: feed.players.rows});
    let hits = feed ? candidates(query, localRows(), feed.sport, options) : [];
    const onlyWeak = !hits.some(({score}) => score >= 180);
    const shouldSearch = !explicit && ((!options.leaders && onlyWeak) || (options.compare && hits.length < 2));
    if (shouldSearch) hits.push(...await indexCandidates(query, options));
    if (!hits.length && previous?.subject && preferred && previous.sport === preferred && !options.leaders
        && /^(and\b|what about\b|how about\b)|^(assists?|rebounds?|points|ppg|apg|rpg|mpg|record)$/.test(query)) {
      const lastWasAverage = /\baverag\w*\b/.test(normalize(previous.question))
        || (previous.facts?.split("\n").length === 2 && / per game — /.test(previous.facts));
      if (lastWasAverage && !/\b(total|season|averag\w*)\b/.test(query)) query += " averaging";
      query = `${query} ${normalize(previous.subject)}`;
      if (feed) hits = candidates(query, localRows(), feed.sport, options);
    }
    const selected = decide(hits, preferred, options.compare);
    if (!selected.length) {
      if (feed && options.leaders) return leaders(feed, query, options, reply);
      if (explicit && !feed) return reply(`The published ${sportName(explicit)} season-stats snapshot is unavailable right now.`, {sport: explicit});
      return null;
    }
    if ((options.compare ? selected.length > 2 : selected.length > 1)
        || new Set(selected.map(({sport, kind}) => `${sport}|${kind}`)).size > 1) {
      return reply(`Which one did you mean? ${selected.slice(0, 5).map(({row, sport}) => `${entityLabel(row)} (${sportName(sport)})`).join(" · ")}.`);
    }
    const {sport: resolved, kind} = selected[0];
    if (feed?.sport !== resolved) feed = await fetchSport(resolved);
    if (!feed) return reply(`The published ${sportName(resolved)} season stats are unavailable right now.`, {sport: resolved});
    const group = feed[kind];
    const matches = selected.map(({row}) => row.stats ? [row] : group.rows.filter((item) => normalize(item.name) === normalize(row.name)));
    if (matches.some((rows) => !rows.length)) return null;
    if (matches.some((rows) => rows.length > 1)) {
      const labels = [...new Set(matches.flat().map(entityLabel))].slice(0, 5);
      return reply(`Which one did you mean? ${labels.join(" · ")}.`, {sport: resolved, links: statsLink(resolved)});
    }
    if (options.compare) {
      if (matches.length < 2) return reply(`Who should I compare with ${matches[0][0].name}?`,
        {sport: resolved, subject: matches[0][0].name, matched: false});
      const metric = metricFor(group, query) ?? defaultMetric(group, kind);
      if (!metric) return null;
      if (unusableRating(feed, metric)) return reply("The published NBA possession estimates do not support a reliable rating comparison. You can compare points scored or allowed per game.",
        {sport: resolved, links: statsLink(resolved)});
      const lines = matches.map(([row]) => `• ${entityLabel(row)} — ${finite(row.stats?.[metric.key]) ? display(row.stats[metric.key], metric) : "unavailable"}`);
      return reply(`${metric.label} comparison in the ${snapshot(feed)}.\n${lines.join("\n")}`,
        {sport: resolved, links: statsLink(resolved)});
    }
    return describe(feed, query, {row: matches[0][0], kind, sport: resolved}, reply);
  };
}
