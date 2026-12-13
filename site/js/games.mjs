import {
  DASH, TIERS, badge, dateStamp, decimal, edgeClass, edgeLabel, externalUrl, finite, freezeView,
  marketCategory, marketFamily, normalizedTier, pct, routeLink, safe, sportName, teamLabel,
  timeLabel, valueOf, validDate,
} from "./data.mjs";
import {bettingSplits} from "./betting-splits.mjs";
import {bindMovement, movementPanel} from "./movement.mjs";
import {propHistoryHTML} from "./prop-history.mjs";
import {bindScoreMap, scoreMap} from "./score-map.mjs";

const EMPTY_MARKETS = "Polymarket US has no verified main lines for this matchup yet.";
const CONTRACT_SOURCE = "https://gateway.polymarket.us/v1/market/slug";
const collegeSports = new Set(["CFB", "CBB", "WCBB"]);
const collegeBasketball = new Set(["CBB", "WCBB"]);

export function empty(title, detail = "") {
  return `<div class="empty"><h2>${safe(title)}</h2>${detail ? `<p>${safe(detail)}</p>` : ""}</div>`;
}

const propPlayer = (market) => market.player?.name ?? market.player_name ?? (typeof market.player === "string" ? market.player : "");

function matchupTeamLabel(team, role, sport, {detail = false} = {}) {
  return teamLabel(team, role, {
    record: team?.record,
    rank: collegeSports.has(sport) ? team?.rank : undefined,
    showRecordStatus: detail && collegeBasketball.has(sport),
  });
}

function winnerChances(game, market, projection) {
  const sides = market?.sides ?? [];
  return ["away", "home"].map((key) => {
    const team = game[key];
    const side = sides.find((choice) => String(choice.key).toLowerCase() === key)
      ?? sides.find((choice) => (team?.id != null && String(choice.team_id) === String(team.id))
        || (team?.name && choice.label?.toLowerCase() === team.name.toLowerCase()));
    return {team, label: side?.label || team?.name || team || DASH,
      model: valueOf(projection?.[`${key}_win`], side?.model), market: side?.face};
  });
}

function marketWinChance(quote) {
  return finite(quote) ? pct(quote)
    : `<span title="No verified Polymarket winner price"><span aria-hidden="true">${DASH}</span><span class="sr-only">Unavailable</span></span>`;
}

function marketTotal(markets) {
  const total = markets.find((market) => marketFamily(market) === "total");
  return valueOf(total?.line, total?.threshold);
}

function displayedScore(projection) {
  if (!finite(projection?.away) || !finite(projection?.home)) return projection;
  const total = Math.round((projection.away + projection.home) * 10);
  // Round the score pair together so the displayed scores add to the displayed total.
  const away = Math.round((total + (projection.away - projection.home) * 10) / 2);
  return {away: away / 10, home: (total - away) / 10, total: total / 10};
}

export function gameCard(game, now) {
  const frozen = freezeView(game, now);
  const winner = frozen.eligible
    ? game.markets?.find((market) => market.main !== false && marketFamily(market) === "winner")
    : undefined;
  const [away, home] = winnerChances(game, winner, frozen.eligible ? game.projection : null);
  const rows = [{...home, role: "Home"}, {...away, role: "Away"}];
  const marketUnavailable = winner?.sides?.length > 0 && rows.every(({market}) => !finite(market));
  const awayName = game.away?.name || game.away;
  const homeName = game.home?.name || game.home;
  const higher = finite(home.model) && finite(away.model) && pct(home.model) !== pct(away.model)
    ? Math.max(home.model, away.model) : null;
  const accessibility = rows.map(({team, model, market}) =>
    `${team?.name || team}, model ${finite(model) ? pct(model) : "unavailable"}${finite(market) ? `, Polymarket ${pct(market)}` : ""}`
  ).join(". ");
  return `<a class="card game-card" href="${routeLink(game.sport, "game", game.id)}"
      aria-label="${safe(awayName)} at ${safe(homeName)}. Win chances. ${safe(accessibility)}.${marketUnavailable ? " Polymarket unavailable." : ""} Open matchup">
    <div class="card-head">
      <span class="card-schedule"><time class="card-clock" datetime="${safe(game.start)}">${timeLabel(game.start)}</time>
        ${frozen.label ? `<span class="freeze-state">${safe(frozen.label)}</span>` : ""}</span>
      <span class="card-win-label">Model Win %<span class="card-arrow" aria-hidden="true"></span></span>
    </div>
    <div class="card-teams">
      ${rows.map(({team, model, market, role}) => `<div class="card-team-row">
        ${matchupTeamLabel(team, role, game.sport)}
        <span class="card-probabilities">
          <span class="card-win${model === higher && finite(model) ? " card-win-lead" : ""}${finite(model) ? "" : " card-win-unavailable"}">${pct(model)}</span>
          ${finite(market) ? `<span class="card-market">Polymarket ${pct(market)}</span>`
            : marketUnavailable && role === "Home" ? '<span class="card-market">Polymarket unavailable</span>' : ""}
        </span>
      </div>`).join("")}
    </div>
  </a>`;
}

const gameTabs = (hasProps, hasInputs) => [
  ["lines", "Game Lines"], ...(hasProps ? [["props", "Player Props"]] : []),
  ["betting-splits", "Betting Splits"],
  ["visuals", "Interactive Visuals"], ["nuggets", "Broadcast Nuggets"], ["injuries", "Injuries"],
  ...(hasInputs ? [["inputs", "Input Checklist"]] : []),
];

const quoteHeadings = `<th scope="col">Model %</th><th scope="col">Polymarket %</th>
  <th scope="col" title="Model % minus Polymarket midpoint, before fees">Edge</th>`;

function quoteCells(side, showResearch = false) {
  const research = showResearch && !finite(side.model) && finite(side.research_probability);
  return `<td>${pct(research ? side.research_probability : side.model)}${research ? '<small class="prop-model-label">Research</small>' : ""}</td><td>${pct(side.face)}</td>
    <td class="choice-edge ${edgeClass(side.edge)}">${edgeLabel(side.edge)}</td>`;
}

function choiceTable(rows) {
  return `<div class="scroll-table"><table class="choice-table">
    <thead><tr><th scope="col">Selection</th>${quoteHeadings}<th scope="col">Tier</th></tr></thead>
    <tbody>${rows.map(({market, side, link}) => `<tr>
      <td><span class="contract">${safe(side.label || side.contract || market.label || market.family || DASH)}</span>${link ? marketLink(market) : ""}</td>
      ${quoteCells(side)}<td>${badge(side.tier, side.edge) || DASH}</td>
    </tr>`).join("")}</tbody>
  </table></div>`;
}

function marketLink(market) {
  const url = externalUrl(market.url || (market.slug ? `${CONTRACT_SOURCE}/${encodeURIComponent(market.slug)}` : ""));
  return url ? `<br><a class="contract-market-link" href="${url}" target="_blank" rel="noopener noreferrer">Polymarket US contract ↗</a>` : "";
}

function contractTerms(market) {
  const raw = market.rules || market.settlement_rules || market.description;
  const words = typeof raw === "string" && raw ? `<p>${safe(raw)}</p>` : "";
  const id = market.id ? `<span>Market ID ${safe(market.id)}</span>` : "";
  return id + words;
}

function priceCents(value, signed = false) {
  return finite(value) ? `${signed && value > 0 ? "+" : ""}${decimal(value * 100)}¢` : DASH;
}

function marketPricing(market, sides = market?.sides ?? []) {
  const prices = sides.filter(({execution}) => finite(execution?.break_even));
  if (!prices.length) return "";
  const status = {verified: "Size verified", quote_only: "Size unverified", insufficient: "Insufficient size"};
  const quotedAt = prices[0].execution.quoted_at;
  return `<details class="contract-rules market-pricing"><summary>Pricing and fees</summary>
    ${validDate(quotedAt) ? `<p class="inline-note">Polymarket quote recorded ${dateStamp(quotedAt)} at ${timeLabel(quotedAt)}.</p>` : ""}
    <div class="scroll-table"><table><thead><tr><th scope="col">Side</th><th scope="col">Buy price</th>
    <th scope="col">Fee</th><th scope="col">Break-even payout</th><th scope="col">Estimated edge after costs</th>
    <th scope="col">Quote size</th></tr></thead><tbody>${prices.map((side) => {
      const price = side.execution;
      return `<tr><th scope="row">${safe(side.label ?? market.label ?? DASH)}${price.paper_selected === true
        ? '<br><span class="inline-note">After-cost paper pick</span>' : ""}</th><td>${priceCents(price.ask)}</td>
        <td>${priceCents(price.fee)}</td><td>${priceCents(price.break_even)}</td>
        <td>${priceCents(price.net_edge ?? price.edge, true)}</td><td>${status[price.status] ?? "Size unverified"}</td></tr>`;
    }).join("")}</tbody></table></div>
  </details>`;
}

function rulesFor(markets) {
  return markets.map((market) => {
    const terms = contractTerms(market);
    if (!terms) return "";
    const label = [propPlayer(market), market.label ?? market.family].filter(Boolean).join(" · ");
    return `<details class="contract-rules"><summary>${safe(label)} contract terms</summary>${terms}</details>`;
  }).join("");
}

function winnerPanel(market, chances, independent) {
  const available = chances.some(({model, market}) => finite(model) || finite(market));
  return `<section class="panel"><div class="section-title"><h2>Winner</h2></div>
    ${available ? `<div class="scroll-table"><table class="choice-table winner-table">
      <thead><tr><th scope="col">Team</th><th scope="col">Model Win %</th><th scope="col">Polymarket Win %</th></tr></thead>
      <tbody>${chances.map(({label, model, market}) => `<tr>
        <td class="contract">${safe(label)}</td><td>${pct(model)}</td><td>${marketWinChance(market)}</td>
      </tr>`).join("")}</tbody>
    </table></div>` : '<p class="inline-note">Winner probabilities are currently unavailable.</p>'}
    ${market?.sides?.some((side) => finite(side.model) && finite(side.face))
      ? `<p class="inline-note winner-price-note">${independent
        ? "Model win chances come from the sports-only ensemble."
        : "Model win chances come from simulations weighted using Polymarket prices."}</p>` : ""}
    ${market ? marketPricing(market) + rulesFor([market]) + marketLink(market) : ""}
  </section>`;
}

function linesTab(game, markets, projection) {
  const winner = markets.find((market) => marketFamily(market) === "winner");
  const chances = winnerChances(game, winner, projection);
  const labels = {spread: "Point Spread", total: "Over/Under Total"};
  const groups = ["spread", "total"].map((family) => ({family, market: markets.find((item) => marketFamily(item) === family)}));
  if (!winner && !chances.some(({model}) => finite(model)) && groups.every(({market}) => !market?.sides?.length)) {
    return empty("Main lines unavailable", EMPTY_MARKETS);
  }
  const projectedTotal = displayedScore(projection)?.total;
  const hasComparison = (family, market) => family === "total" && finite(market?.line) && finite(projectedTotal);
  return winnerPanel(winner, chances, game.model_version === "independent-joint-ensemble-v1") + groups.map(({family, market}) => `<section class="panel"><div class="section-title"><h2>${labels[family]}</h2>
    ${market && finite(market.line) ? `<span class="inline-note">${family === "total" ? "Polymarket O/U" : "Main line"} ${decimal(market.line)}</span>` : ""}</div>
      ${hasComparison(family, market) ? `<p class="inline-note total-explanation"><strong>Projected total ${decimal(projectedTotal)}</strong> is the average combined score across simulations. The percentages below use the Polymarket line.</p>` : ""}
      ${market?.sides?.length ? choiceTable(market.sides.map((side, i) => ({market, side, link: i === 0}))) + marketPricing(market) + rulesFor([market])
      : '<p class="inline-note">The main market is currently unavailable.</p>'}
  </section>`).join("");
}

const PLAYABLE_TIERS = TIERS.slice(0, 4);
const PROP_THRESHOLD = /^(?:(\d+(?:\.\d+)?)\+|Over\s+(\d+(?:\.\d+)?))\s+(.+)$/i;
// Stat order follows the main Player Props groups in Polymarket US events.
const PROP_GROUPS = {
  NBA: {
    points: "Points", assists: "Assists", rebounds: "Rebounds", pra: "Points + Rebounds + Assists",
    threes: "Threes", steals: "Steals", blocks: "Blocks", double_double: "Double-Double", triple_double: "Triple-Double",
  },
  NFL: {
    touchdowns_scored: "Anytime Touchdowns", first_td: "First Touchdown", passing_tds: "Passing Touchdowns",
    passing_yards: "Passing Yards", rushing_yards: "Rushing Yards", receiving_yards: "Receiving Yards", receptions: "Receptions",
    team_first_td: "First Touchdown by Team", fantasy_ppr: "Fantasy Points (PPR)", most_passing_yards: "Most Passing Yards",
    pass_attempts: "Passing Attempts", pass_completions: "Passing Completions", rushing_attempts: "Rushing Attempts",
    longest_reception: "Longest Reception", scrimmage_yards: "Scrimmage Yards", interceptions_thrown: "Interceptions Thrown",
  },
};

function playableProp(side) {
  return finite(side.model) && finite(side.face) && finite(side.edge) && side.edge > 0
    && PLAYABLE_TIERS.includes(normalizedTier(side.tier));
}

function comparePropSides(a, b) {
  const edgeA = valueOf(a.edge) ?? -Infinity;
  const edgeB = valueOf(b.edge) ?? -Infinity;
  return (edgeB - edgeA) || ((valueOf(b.model) ?? -Infinity) - (valueOf(a.model) ?? -Infinity)) || 0;
}

function propSelection(market, side, threshold) {
  const label = market.label || market.family || DASH;
  if (threshold && side.key === "yes") return label;
  if (threshold && side.key === "no") {
    const [, inclusive, strict, stat] = threshold;
    return inclusive ? `Under ${inclusive} ${stat}` : `${strict} or fewer ${stat}`;
  }
  const selection = side.label || side.contract;
  return selection ? `${label} · ${selection}` : label;
}

function propPassReason(market, side) {
  if (market.prop_status === "calibration_pending") return "Calibration pending";
  if (market.prop_status === "large_edge_unverified") return "Large edge needs validation";
  if (market.prop_status === "quote_unavailable") return "Two-sided quote unavailable";
  if (!finite(side.model)) return "Model % unavailable";
  if (!finite(side.face)) return "Polymarket % unavailable";
  if (!finite(side.edge)) return "Edge unavailable";
  return side.edge < 0 ? "Negative edge" : "Nonqualifying";
}

function propChoiceTable(lines) {
  return `<div class="scroll-table"><table class="choice-table prop-choice-table">
    <thead><tr><th scope="col">Player and line</th>${quoteHeadings}</tr></thead>
    <tbody>${lines.map(({player, market, side, threshold, playable}) => {
      const title = `<span class="prop-player-name">${safe(player)}</span><span class="prop-pick">${safe(propSelection(market, side, threshold))}</span>`;
      const terms = contractTerms(market) + marketLink(market);
      const id = `prop-history-${safe(encodeURIComponent(market.id ?? `${player}-${market.family}`))}`;
      return `<tr class="prop-data-row"><th scope="row" class="prop-player">
        <button class="prop-row-toggle" type="button" aria-expanded="false" aria-controls="${id}">${title}</button>
        ${playable ? badge(side.tier, side.edge) : `<span class="prop-pass">${propPassReason(market, side)}</span>`}
      </th>${quoteCells(side, true)}</tr>
      <tr class="prop-expansion" id="${id}" hidden><td colspan="4">
        ${propHistoryHTML(market, side)}
        ${marketPricing(market, [side])}
        ${terms ? `<details class="contract-rules"><summary>Contract terms</summary>${terms}</details>` : ""}
      </td></tr>`;
    }).join("")}</tbody>
  </table></div>`;
}

function propsTab(markets, sport) {
  const props = new Map();
  const groups = PROP_GROUPS[sport] ?? {};
  for (const market of markets) {
    const player = propPlayer(market);
    const family = market.family || market.stat;
    if (!player || !family || market.main === false || !market.sides?.length) continue;
    const threshold = PROP_THRESHOLD.exec(market.label);
    if (!props.has(family)) {
      const label = groups[family] || threshold?.[3] || market.label || family.replaceAll("_", " ");
      props.set(family, {label, lines: new Map()});
    }
    const key = market.player?.id ?? player.trim().toLowerCase();
    const lines = props.get(family).lines;
    const side = [...market.sides].sort(comparePropSides)[0];
    const retained = lines.get(key);
    const sameLine = retained && (retained.market.line ?? retained.market.threshold ?? retained.market.label)
      === (market.line ?? market.threshold ?? market.label);
    if (!retained || (sameLine && comparePropSides(side, retained.side) < 0)) {
      lines.set(key, {player, market, side, threshold, playable: playableProp(side)});
    }
  }
  const order = [...new Set([...Object.keys(groups), ...Array.from(props.keys()).sort()])];
  const sections = order.filter((family) => props.has(family)).map((family) => {
    const {label, lines: playerLines} = props.get(family);
    const lines = [...playerLines.values()].sort((a, b) => comparePropSides(a.side, b.side) || a.player.localeCompare(b.player));
    return `<section class="panel"><div class="section-title"><h2>${safe(label)}</h2></div>
      ${propChoiceTable(lines)}
    </section>`;
  }).join("");
  if (!sections) return empty("Player props unavailable", "Polymarket US has no verified player props for this matchup yet.");
  const research = markets.some((market) => market.sides?.some((side) => finite(side.research_probability)));
  return `${research ? '<p class="inline-note">Research percentages are model estimates awaiting validation on settled games. Edges appear for validated forecasts.</p>' : ""}${sections}`;
}

function sourceLink(source, label = "Source") {
  const name = source?.name ?? source?.label ?? (typeof source === "string" && !source.startsWith("https:") ? source : "");
  const url = externalUrl(source?.url ?? source);
  return url ? `<a href="${url}" class="source-link" target="_blank" rel="noopener noreferrer">${safe(name || label)} ↗</a>` : safe(name);
}

function reportWeather(weather) {
  if (!weather || typeof weather !== "object") return "";
  const details = [];
  if (finite(weather.temp_f ?? weather.temperature)) details.push(`${decimal(weather.temp_f ?? weather.temperature)}°F`);
  if (finite(weather.wind_mph ?? weather.wind)) details.push(`Wind ${decimal(weather.wind_mph ?? weather.wind)} mph`);
  if (finite(weather.gust_mph)) details.push(`Gusts ${decimal(weather.gust_mph)} mph`);
  if (finite(weather.precip_probability ?? weather.precipitation_probability ?? weather.precip)) {
    const chance = weather.precip_probability ?? weather.precipitation_probability ?? weather.precip;
    details.push(`${pct(chance > 1 ? chance / 100 : chance)} precipitation chance`);
  }
  if (weather.roof) details.push(`Roof ${String(weather.roof).toLowerCase()}`);
  if (weather.summary || weather.short_forecast) details.push(weather.summary || weather.short_forecast);
  return details.length ? `<p class="inline-note weather">${details.map(safe).join(" · ")} ${sourceLink(weather.source)}</p>` : "";
}

function injuryTag(item) {
  const probability = item.probability ?? item.play_probability;
  const statuses = ["out", "active", "available", "confirmed out", "confirmed active", "inactive"];
  const fixed = statuses.includes(String(item.status).toLowerCase()) || probability === 0 || probability === 1;
  if (item.factored === false || item.applied === false) return "Impact unavailable";
  if (item.tag) return item.tag;
  if (!fixed && !finite(probability)) return "Model status unavailable";
  return fixed ? "Factored into model" : "Uncertain — model blends scenarios";
}

function injuryImpact(row) {
  const impact = row.score_impact;
  if (!impact || !finite(impact.team_points_if_in_vs_out) || !finite(impact.opponent_points_if_in_vs_out)) {
    return safe(injuryTag(row));
  }
  const points = (value) => `${value >= .05 ? "+" : ""}${decimal(Math.abs(value) < .05 ? 0 : value)}`;
  const methods = {
    games_with_and_without_player: `${impact.games_played} games played · ${impact.games_missed} verified absences`,
    rotation_replacement: `Rotation replacement · ${impact.games_played} games played`,
    quarterback_replacement: `Quarterback replacement · ${impact.games_played} games played`,
    rushing_replacement: `Rushing replacement · ${impact.games_played} games played`,
    receiving_replacement: `Receiving replacement · ${impact.games_played} games played`,
  };
  const swing = Math.max(Math.abs(impact.team_points_if_in_vs_out), Math.abs(impact.opponent_points_if_in_vs_out));
  const summary = swing < .05 ? "Under 0.1 point" :
    `${points(impact.team_points_if_in_vs_out)} team pts · ${points(impact.opponent_points_if_in_vs_out)} opponent pts`;
  return `<span class="injury-impact">${safe(summary)}</span>
    <small class="injury-history">${safe(methods[impact.method] || injuryTag(row))}</small>`;
}

function injuriesTab(game, visible) {
  const rows = game.injuries ?? [];
  const updates = game.injury_updates ?? [];
  const coverage = (typeof game.injury_coverage === "string" ? game.injury_coverage : game.injury_coverage?.message) || "";
  const college = collegeSports.has(game.sport);
  const official = game.injury_coverage?.state === "official";
  const latest = college && updates.length ? `<section class="panel"><div class="section-title"><h2>Availability updates since the forecast</h2></div>
    <p class="injury-head">These reports arrived after the saved forecast.</p>
    <ul>${updates.map((row) => `<li>${safe(row.name)} · ${safe(row.team)} · <strong>${safe(row.status)}</strong> · ${safe(timeLabel(row.reported_at))} ${sourceLink(row.source)}</li>`).join("")}</ul>
    </section>` : "";
  if (!rows.length) return latest + empty(college && official ? "No players flagged on the official report" : "No player availability entries",
    coverage || "No verified player availability entries are available for this matchup.");
  const note = coverage ? `<p class="injury-head">${safe(coverage)}</p>` : "";
  const modelColumn = college ? "Scoring impact if fully available vs. out" : "Model status";
  const scored = college && visible && rows.some((row) => row.score_impact);
  const impactNote = scored ? '<p class="injury-head">The forecast weighs these estimated scoring changes by each player’s reported availability.</p>' : "";
  return `${latest}<section class="panel"><div class="section-title"><h2>Player availability</h2></div>${note}${impactNote}
    <div class="scroll-table"><table>
      <thead><tr><th scope="col">Player</th><th scope="col">Team</th><th scope="col">Status</th><th scope="col">Chance to play</th><th scope="col">${safe(modelColumn)}</th><th scope="col">Source</th></tr></thead>
      <tbody>${rows.map((row) => `<tr>
        <td class="contract">${safe(row.name ?? row.player)}</td><td>${safe(row.team?.name ?? row.team?.abbr ?? row.team)}</td>
        <td>${safe(row.status)}</td><td>${pct(row.probability ?? row.play_probability)}</td>
        <td>${visible ? (college ? injuryImpact(row) : safe(injuryTag(row))) : "Freeze unavailable"}</td>
        <td>${sourceLink(row.source ?? row.url)}${college && validDate(row.reported_at) ? `<small class="injury-history">${safe(dateStamp(row.reported_at))} · ${safe(timeLabel(row.reported_at))}</small>` : ""}</td>
      </tr>`).join("")}</tbody>
    </table></div>
  </section>`;
}

const NUGGET_CATEGORIES = {
  venue: "Venue Curse", coach: "Coach Edge", weather: "Weather Shock", compound: "Compound Split",
  player: "Player Trend", injury: "Injury Ripple", schedule: "Schedule Trap", script: "Game Script",
  ref: "Ref Crew", style: "Style Clash",
};

function emptyNuggets(game) {
  switch (game.nugget_status) {
    case "none":
      return empty("No qualifying anomalies", "The pregame scan found no pattern with enough supporting evidence.");
    case "insufficient_history":
      return empty("Not enough verified team history", "The archive has too few games for one or both teams.");
    case "ready":
    case "partial":
    case "unavailable":
      return empty("Broadcast data unavailable", "The pregame scan couldn’t provide a verified result.");
    default:
      return empty(game.status === "upcoming" ? "Pregame scan pending" : "Pregame scan closed");
  }
}

function nuggetsTab(game) {
  const rows = (Array.isArray(game.nuggets) ? game.nuggets : []).filter((row) => row
    && Object.hasOwn(NUGGET_CATEGORIES, row.category) && typeof row.text === "string" && row.text.trim()
    && Number.isInteger(row.n) && row.n > 0 && typeof row.seasons === "string" && row.seasons.trim()
    && typeof row.source === "string" && row.source.trim());
  if (!rows.length) return emptyNuggets(game);
  const archived = ["live", "final"].includes(game.status) && validDate(game.nugget_as_of);
  const captured = archived ? `<p class="inline-note result-record-note">Pregame cards recorded ${dateStamp(game.nugget_as_of)} at ${timeLabel(game.nugget_as_of)}.</p>` : "";
  return `<section aria-label="Broadcast Nuggets">${captured}<ul class="broadcast-nuggets" role="list">
    ${rows.map((row) => {
      const sample = `${row.n} ${row.n === 1 ? "game" : "games"}`;
      const evidence = [typeof row.detail === "string" && row.detail.trim(), sample, row.seasons, row.source].filter(Boolean);
      return `<li class="broadcast-nugget" data-category="${safe(row.category)}">
        <span class="broadcast-nugget-pill">${safe(NUGGET_CATEGORIES[row.category])}</span>
        <h2 class="broadcast-nugget-headline">${safe(row.text)}</h2>
        <p class="broadcast-nugget-evidence">${evidence.map(safe).join(" • ")}</p>
      </li>`;
    }).join("")}
  </ul></section>`;
}

function inputChecklist(receipt, sport) {
  const checks = Object.entries(receipt?.checks ?? {});
  if (!checks.length) return empty("No pregame checklist");
  const label = (key) => key.replaceAll("_", " ").replace(/^./, (letter) => letter.toUpperCase());
  const checkLabels = {quotes: "Polymarket quotes", player_roles: sport === "NFL" ? "Props and roster reports" : "Prop inputs",
    travel: "Travel context"};
  const evidence = (key, check) => {
    const notes = [];
    if (validDate(check.observed_at)) notes.push(`Recorded ${dateStamp(check.observed_at)} at ${timeLabel(check.observed_at)}.`);
    if (key === "quotes" && check.markets) {
      notes.push(...["moneyline", "spread", "total"].map((family) => {
        const quote = check.markets[family];
        const line = finite(quote?.line) ? ` (${decimal(quote.line)})` : "";
        return `${label(family)}${line} · ${label(quote?.status ?? "missing")}`;
      }));
    }
    if (key === "travel" && check.venues) {
      const place = (venue) => [venue?.city, venue?.state].filter(Boolean).join(", ") || venue?.name || DASH;
      for (const side of ["away", "home"]) {
        const pair = check.venues[side];
        if (pair) notes.push(`${label(side)} · ${place(pair.previous)} → ${place(pair.current)}`);
      }
    }
    return notes.length ? `<p class="inline-note">${notes.map(safe).join(" • ")}</p>` : "";
  };
  return `<section class="panel"><div class="section-title"><h2>Pregame input checklist</h2></div>
    <p class="inline-note">Coverage recorded ${dateStamp(receipt.captured_at)} at ${timeLabel(receipt.captured_at)}.</p>
    <div class="scroll-table"><table><thead><tr>
      <th scope="col">Input</th><th scope="col">Status</th><th scope="col">Evidence</th>
    </tr></thead><tbody>${checks.map(([key, check]) => `<tr>
      <th scope="row">${safe(checkLabels[key] ?? label(key))}</th><td>${safe(label(check.status ?? "unknown"))}</td>
      <td>${safe(check.detail ?? "")}${(check.sources ?? []).map((source) => ` ${sourceLink(source)}`).join("")}${evidence(key, check)}</td>
    </tr>`).join("")}</tbody></table></div></section>`;
}

function strengthChart(title, rows, game) {
  if (!rows?.length) return "";
  const label = (team) => team?.abbr ?? team?.name ?? team ?? DASH;
  return `<section class="panel chart-panel">
    <h2>${safe(title)}</h2>
    <div class="chart-legend"><span><i class="legend-mark away"></i>${safe(label(game.away))}</span>
    <span><i class="legend-mark home"></i>${safe(label(game.home))}</span></div>
    ${rows.map((item) => {
      const fill = (value) => finite(value) ? Math.min(100, Math.max(0, value)) : 0;
      return `<div class="bar-metric"${item.detail ? ` title="${safe(item.detail)}"` : ""}>
        <div class="metric-label"><strong>${safe(item.label)}</strong><span>${decimal(item.away)} / ${decimal(item.home)}</span></div>
        <div class="metric-track"><span class="metric-fill away" style="--fill:${fill(item.away)}%"></span></div>
        <div class="metric-track"><span class="metric-fill home" style="--fill:${fill(item.home)}%"></span></div>
      </div>`;
    }).join("")}
  </section>`;
}

function pointsFor(kind, data) {
  const points = (data || []).map((point) => ({x: point.x ?? point.value, p: point.p ?? point.probability}))
    .filter((point) => finite(point.x) && finite(point.p) && point.p >= 0).sort((a, b) => a.x - b.x);
  if (!points.length) return [];
  const low = points[0].x;
  const high = points.at(-1).x;
  const width = Math.max(1, Math.ceil((high - low + 1) / 55));
  const bins = [];
  for (let left = low; left <= high; left += width) {
    const right = Math.min(left + width - 1, high);
    const p = points.reduce((acc, point) => point.x >= left && point.x <= right ? acc + point.p : acc, 0);
    const name = left === right ? decimal(left) : `${decimal(left)} to ${decimal(right)}`;
    bins.push({left, right, p, label: `${name} ${kind === "margin" ? "home margin" : "points"}, ${pct(p)} chance`});
  }
  return bins;
}

function distributionPanel(chartData, kind, line, game) {
  const bins = pointsFor(kind, chartData[kind]);
  if (!bins.length) return '<p class="inline-note">This score distribution is unavailable.</p>';
  const peak = Math.max(...bins.map((item) => item.p), 0.0001);
  const low = bins[0].left;
  const high = bins.at(-1).right;
  const markerAt = Math.min(100, Math.max(0, ((line - low + .5) / (high - low + 1)) * 100));
  const range = chartData.percentiles?.[kind];
  const lines = {margin: "Polymarket spread (home margin needed)", total: "Polymarket total"};
  const kindLabel = kind === "margin" ? "Home scoring margin" : kind === "total" ? "Total points" : `${game[kind]?.name ?? kind} points`;
  return `<div class="histogram-root">
    ${Array.isArray(range) && finite(range[0]) && finite(range.at(-1)) ? `<p class="inline-note">90% of model outcomes fall between ${decimal(range[0])} and ${decimal(range.at(-1))}.</p>` : ""}
    <div class="distribution" role="group" aria-label="${safe(kindLabel)} distribution">
      ${bins.map((bin, index) => `<button class="dist-bin" type="button" style="--height:${(bin.p / peak) * 100}%"
        tabindex="${index === Math.floor(bins.length / 2) ? 0 : -1}" title="${safe(bin.label)}" aria-label="${safe(bin.label)}"></button>`).join("")}
      ${finite(line) ? `<span class="line-marker" style="--at:${markerAt}%"></span>` : ""}
    </div>
    <div class="range-labels"><span>${decimal(low)}</span><span>${decimal(high)}</span></div>
    ${finite(line) ? `<div class="chart-legend"><span><i class="legend-mark" style="background:#eac587"></i>${lines[kind]} ${decimal(line)}</span></div>` : ""}
    <p class="chart-tooltip" aria-live="polite">Hover or focus a bar to see its chance.</p>
  </div>`;
}

function homeMarginLine(markets) {
  const spread = markets.find((market) => marketFamily(market) === "spread");
  if (!spread) return undefined;
  const home = spread.sides?.find((side) => String(side.key).toLowerCase() === "home");
  const spreadText = home?.label?.match(/([+\-−]\s*\d+(?:\.\d+)?)(?:\s*\))?$/u)?.[1];
  const offset = spreadText ? Number(spreadText.replace(/\s/g, "").replace("−", "-")) : undefined;
  const handicap = valueOf(home?.line, offset, spread.home_line);
  return finite(handicap) ? -handicap : undefined;
}

function visualsTab(game, markets) {
  const chart = game.visuals ?? {};
  const map = scoreMap(game);
  const movement = movementPanel(game);
  const groups = [
    ["margin", "Scoring margin"], ["total", "Total points"],
    ["away", `${game.away?.abbr ?? "Away"} points`], ["home", `${game.home?.abbr ?? "Home"} points`],
  ].filter(([key]) => Array.isArray(chart[key]) && chart[key].length);
  const chartLines = {margin: homeMarginLine(markets), total: marketTotal(markets)};
  const distributions = groups.length ? `<section class="panel chart-panel chart-wide">
    <div class="section-title"><h2>Projected scoring range</h2>
      <label class="sr-only" for="chart-kind">Score measure</label>
      <select class="chart-select" id="chart-kind">${groups.map(([key, name]) => `<option value="${key}">${safe(name)}</option>`).join("")}</select>
    </div><div id="histogram">${distributionPanel(chart, groups[0][0], chartLines[groups[0][0]], game)}</div>
  </section>` : "";
  const strengths = strengthChart("Team strength", chart.strength ?? chart.team_strength, game)
    + strengthChart("Matchup strengths", chart.matchup ?? chart.matchup_strength, game);
  if (!map && !movement && !strengths && !distributions) {
    return empty("Visuals unavailable", "Charts appear when a forecast is available.");
  }
  return `<div class="chart-grid" data-visual-game="${safe(`${game.sport}/${game.id}`)}">
    ${map}
    ${movement}
    ${strengths || distributions ? `<details class="panel chart-wide extra-charts" data-extra-charts>
      <summary>Team strengths and score ranges</summary>
      <div class="chart-grid">${strengths}${distributions}</div>
    </details>` : ""}
  </div>`;
}

export function bindChart(root, game, markets) {
  bindScoreMap(root, game);
  bindMovement(root, game);
  const picker = root.querySelector("#chart-kind");
  const histogram = root.querySelector("#histogram");
  if (!picker || !histogram) return;
  const lines = {margin: homeMarginLine(markets), total: marketTotal(markets)};
  picker.addEventListener("change", () => {
    histogram.innerHTML = distributionPanel(game.visuals, picker.value, lines[picker.value], game);
  });
  function select(button) {
    if (!button?.classList.contains("dist-bin")) return;
    histogram.querySelector(".chart-tooltip").textContent = button.getAttribute("aria-label");
    histogram.querySelector("[data-selected]")?.removeAttribute("data-selected");
    button.setAttribute("data-selected", "true");
  }
  histogram.addEventListener("pointerover", (event) => select(event.target));
  histogram.addEventListener("focusin", (event) => select(event.target));
  histogram.addEventListener("keydown", (event) => {
    if (!event.target.classList.contains("dist-bin") || !["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
    event.preventDefault();
    const buttons = Array.from(histogram.querySelectorAll(".dist-bin"));
    const here = buttons.indexOf(event.target);
    const next = event.key === "Home" ? 0 : event.key === "End" ? buttons.length - 1
      : Math.max(0, Math.min(buttons.length - 1, here + (event.key === "ArrowRight" ? 1 : -1)));
    event.target.tabIndex = -1;
    buttons[next].tabIndex = 0;
    buttons[next].focus();
  });
}

export function gameHub(game, route, now, hasProps, reveal) {
  const visible = freezeView(game, now);
  const markets = visible.eligible ? (game.markets ?? []).filter((market) => market.main !== false) : [];
  const tabs = gameTabs(hasProps, Boolean(game.pregame_inputs));
  const tab = tabs.some(([id]) => id === route.tab) ? route.tab : "lines";
  const renderTab = {
    lines: () => linesTab(game, markets.filter((market) => marketCategory(market) === "Game Lines"),
        visible.eligible ? game.projection : null),
    props: () => propsTab(markets.filter((market) => marketCategory(market) === "Player Props"), route.sport),
    "betting-splits": () => bettingSplits(game, now, reveal),
    visuals: () => visualsTab(visible.eligible ? game : {...game, visuals: {}}, markets),
    nuggets: () => nuggetsTab(game),
    injuries: () => injuriesTab(game, visible.eligible),
    inputs: () => inputChecklist(game.pregame_inputs, game.sport),
  };
  return {
    tab, markets,
    html: `<a class="back-link" href="${routeLink(route.sport, "today")}">← Today’s Games</a>
      <section class="panel detail-banner" aria-label="Matchup">
        <div class="detail-versus${collegeBasketball.has(game.sport) ? " college-basketball-matchup" : ""}">
          ${matchupTeamLabel(game.away, "Away", game.sport, {detail: true})}<div class="detail-time">${timeLabel(game.start)}
          ${visible.label ? `<br>${safe(visible.label)}` : ""}</div>${matchupTeamLabel(game.home, "Home", game.sport, {detail: true})}
        </div>
        ${reportWeather(game.weather)}
      </section>
      <nav class="detail-nav" aria-label="Matchup views">
      ${tabs.map(([id, name]) => `<a class="detail-link" href="${routeLink(route.sport, "game", game.id, id)}"${tab === id ? ' aria-current="page"' : ""}>${name}</a>`).join("")}
      </nav>
      <div class="section-stack detail-content">${renderTab[tab]()}</div>`,
  };
}
