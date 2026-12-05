import {CENTRAL, DASH, finite, pct, safe, timeLabel, validDate} from "./data.mjs";

const MINUTE = 60_000;
const GAP = 30 * MINUTE;
const TRACKS = [["model", "Model"], ["polymarket", "Polymarket"]];
const preciseTime = new Intl.DateTimeFormat("en-US", {timeZone: CENTRAL, hour: "numeric", minute: "2-digit", second: "2-digit"});

const teamName = (game, side) => game[side]?.name ?? game[side] ?? side;
const time = (value) => validDate(value) ? new Date(value).getTime() : NaN;

function observations(game, track, side) {
  const stored = game.movement?.[track];
  if (!Array.isArray(stored)) return [];
  return stored.filter((point) => Array.isArray(point) && validDate(point[0]))
    .map(([observed, home, away]) => {
      const chance = side === "home" ? home : away;
      return {at: time(observed), chance: finite(chance) && chance >= 0 && chance <= 1 ? chance : null};
    }).sort((a, b) => a.at - b.at);
}

function polyline(points, x, y) {
  const path = [];
  let previous = null;
  for (const point of points) {
    if (finite(point.chance)) {
      const segment = previous && point.at - previous.at <= GAP ? "L" : "M";
      path.push(`${segment}${x(point.at).toFixed(2)},${y(point.chance).toFixed(2)}`);
      previous = point;
    } else {
      previous = null;
    }
  }
  return path.join(" ");
}

function timeTable(data) {
  const rows = new Map();
  for (const [track, points] of data) {
    for (const {at, chance} of points) rows.set(at, {...rows.get(at), [track]: chance});
  }
  return `<details class="movement-details"><summary>Observed probabilities</summary>
    <div class="scroll-table"><table><thead><tr><th scope="col">Observed time</th>${TRACKS.map(([, name]) => `<th scope="col">${name}</th>`).join("")}</tr></thead><tbody>
    ${[...rows].sort(([first], [second]) => second - first).map(([at, row]) => `<tr>
      <th scope="row">${safe(preciseTime.format(at))} CT</th>${TRACKS.map(([track]) => `<td>${pct(row[track])}</td>`).join("")}</tr>`).join("")}
    </tbody></table></div></details>`;
}

function timeline(game, side) {
  const data = TRACKS.map(([track]) => [track, observations(game, track, side)]);
  const points = data.flatMap(([, points]) => points);
  const values = points.map(({chance}) => chance).filter(finite);
  if (!values.length) return '<p class="inline-note">No pregame win probabilities have been recorded for this team yet.</p>';

  const start = Math.min(...points.map(({at}) => at));
  const latest = Math.max(...points.map(({at}) => at));
  const cutoff = game.freeze?.cutoff ? time(game.freeze.cutoff) : time(game.start) - 15 * MINUTE;
  const nearbyCutoff = cutoff >= start && cutoff <= latest + 30 * MINUTE;
  const end = nearbyCutoff ? Math.max(latest, cutoff) : latest;
  const duration = Math.max(end - start, 1);
  const lower = Math.max(0, (Math.floor(Math.min(...values) * 10) - 1) / 10);
  const upper = Math.min(1, (Math.ceil(Math.max(...values) * 10) + 1) / 10);
  const x = (at) => duration === 1 ? 350 : 9 + (at - start) * 682 / duration;
  const y = (chance) => 9 + (upper - chance) * 182 / (upper - lower);
  const title = `${teamName(game, side)} pregame win chance`;
  const traces = data.map(([track, series]) => `<g class="movement-${track}">
    <path d="${polyline(series, x, y)}"></path>${series.filter(({chance}) => finite(chance)).map(({at, chance}) =>
    `<circle cx="${x(at).toFixed(2)}" cy="${y(chance).toFixed(2)}" r="3"><title>${safe(timeLabel(at))}, ${pct(chance)}</title></circle>`).join("")}
    </g>`).join("");

  const snapshots = data.map(([track, series], index) => {
    const recent = series.at(-1);
    return `<div class="movement-stat movement-${track}"><span>${TRACKS[index][1]}</span>
      <strong>${pct(recent?.chance)}</strong><small>${recent ? safe(timeLabel(recent.at)) : "Awaiting observation"}</small></div>`;
  }).join("");
  const yTicks = [upper, (upper + lower) / 2, lower].map((chance) => `<span>${Math.round(chance * 100)}%</span>`).join("");
  const freeze = String(game.freeze?.status ?? "").toLowerCase();
  const cutoffLabel = ["frozen", "locked"].includes(freeze) ? "Forecast cutoff" : "Scheduled forecast cutoff";
  const cutoffTime = finite(cutoff) ? safe(timeLabel(cutoff)) : DASH;

  return `<div class="movement-stats">${snapshots}</div>
    <div class="movement-plot">
      <div class="movement-y" aria-hidden="true">${yTicks}</div>
      <svg class="movement-chart" viewBox="0 0 700 200" preserveAspectRatio="none" role="img" aria-label="${safe(title)}">
        <title>${safe(title)}</title>
        ${[9, 54.5, 100, 145.5, 191].map((axis) => `<line class="movement-gridline" x1="0" x2="700" y1="${axis}" y2="${axis}"></line>`).join("")}
        ${nearbyCutoff ? `<line class="movement-cutoff" x1="${x(cutoff)}" x2="${x(cutoff)}" y1="0" y2="200"><title>${cutoffLabel} ${cutoffTime}</title></line>` : ""}
        ${traces}
      </svg>
      <div class="movement-x"><span>${safe(timeLabel(start))}</span>${end > start ? `<span>${safe(timeLabel(end))}</span>` : ""}</div>
    </div>
    <p class="movement-cutoff-note">${cutoffLabel} ${cutoffTime}</p>
    ${timeTable(data)}`;
}

export function movementPanel(game) {
  const side = ["home", "away"].find((team) => TRACKS.some(([track]) =>
    observations(game, track, team).some(({chance}) => finite(chance))));
  return `<section class="panel chart-panel chart-wide movement-panel" data-movement>
    <div class="section-title"><h2>Pregame movement</h2>
      ${side ? `<label class="movement-picker"><span class="sr-only">Team to chart</span><select class="chart-select" data-movement-team>
        ${["home", "away"].map((team) => `<option value="${team}"${side === team ? " selected" : ""}>${safe(teamName(game, team))}</option>`).join("")}
      </select></label>` : ""}
    </div>
    <div data-movement-plot>${side ? timeline(game, side) : '<p class="inline-note">Win-probability history appears after a pregame refresh records its first observation.</p>'}</div>
  </section>`;
}

export function bindMovement(root, game) {
  const picker = root.querySelector("[data-movement-team]");
  const plot = root.querySelector("[data-movement-plot]");
  if (!picker || !plot) return;
  picker.addEventListener("change", () => {
    plot.innerHTML = timeline(game, picker.value);
  });
}
