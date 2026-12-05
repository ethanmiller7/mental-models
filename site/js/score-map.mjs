import {decimal, finite, pct, safe} from "./data.mjs";

const modes = {scores: "Scores", winner: "Winner", spread: "Spread", total: "Total"};
const massScale = 1_000_000;
const mixScale = 1_000;

function teams(game) {
  return [game.away?.abbr ?? game.away?.name ?? "Away", game.home?.abbr ?? game.home?.name ?? "Home"];
}

function scoreRange(low, step) {
  return step === 1 ? String(low) : `${low}–${low + step - 1}`;
}

function outcomeLabels(mode, overlay, away, home) {
  if (mode === "total") return [`Over ${decimal(overlay.line)}`, "Partial payout", `Under ${decimal(overlay.line)}`];
  if (mode === "spread") {
    const handicap = (line) => `${line > 0 ? "+" : ""}${decimal(line)}`;
    return [`${home} ${handicap(overlay.line)}`, "Partial payout", `${away} ${handicap(-overlay.line)}`];
  }
  return overlay.market ? [`${home} winner`, "Partial payout", `${away} winner`] : [`${home} wins`, "Tie", `${away} wins`];
}

function scoreMapPlot(game, final, mode, selected) {
  const map = game.visuals.score_map;
  const overlay = map.overlays?.[mode];
  const [away, home] = teams(game);
  const labels = overlay ? outcomeLabels(mode, overlay, away, home) : [];
  const {step, columns, rows} = map;
  const awayFinal = final?.away;
  const homeFinal = final?.home;
  const hasFinal = finite(awayFinal) && finite(homeFinal);
  // Extend the same scale if the verified score falls outside the simulated range.
  const lowColumn = hasFinal ? Math.min(0, Math.floor((awayFinal - map.away_min) / step)) : 0;
  const highColumn = hasFinal ? Math.max(columns - 1, Math.floor((awayFinal - map.away_min) / step)) : columns - 1;
  const lowRow = hasFinal ? Math.min(0, Math.floor((homeFinal - map.home_min) / step)) : 0;
  const highRow = hasFinal ? Math.max(rows - 1, Math.floor((homeFinal - map.home_min) / step)) : rows - 1;
  const width = 1 + highColumn - lowColumn;
  const height = 1 + highRow - lowRow;
  const awayMin = map.away_min + lowColumn * step;
  const homeMin = map.home_min + lowRow * step;
  const peak = map.cells.reduce((largest, cell) => cell[1] > largest[1] ? cell : largest);
  const selectedIndex = selected ?? peak[0];
  let cellReadout = "";

  const cells = map.cells.map(([index, mass], at) => {
    const column = index % columns;
    const row = Math.floor(index / columns);
    const awayScores = scoreRange(map.away_min + column * step, step);
    const homeScores = scoreRange(map.home_min + row * step, step);
    const probability = mass / massScale;
    const description = `${away} ${awayScores}, ${home} ${homeScores} · ${probability < .001 ? "Less than 0.1%" : pct(probability)} of simulations`;
    const [positive = 0, partial = 0] = overlay?.mix?.[at] ?? [];
    const mixed = [positive, partial, Math.max(0, mixScale - positive - partial)];
    const composition = overlay ? mixed.map((fraction, i) => fraction ? `${labels[i]} ${pct(fraction / mixScale)}` : "").filter(Boolean).join(" · ") : "";
    const detail = composition ? `${description}. In this cell · ${composition}` : description;
    const isSelected = index === selectedIndex;
    if (isSelected) cellReadout = detail;
    const density = .12 + .88 * Math.sqrt(mass / Math.max(peak[1], 1));
    return `<button class="score-map-cell" type="button" data-score-cell="${index}" data-column="${column}" data-row="${row}"
      style="grid-column:${column - lowColumn + 1};grid-row:${highRow - row + 1};--density:${density};--positive:${positive / 10}%;--partial-end:${Math.min(mixScale, positive + partial) / 10}%"
      tabindex="${isSelected ? 0 : -1}" ${isSelected ? 'data-selected="true"' : ""} aria-label="${safe(detail)}" title="${safe(detail)}"></button>`;
  }).join("");

  const markerX = (awayFinal - awayMin + .5) / (width * step) * 100;
  const markerY = (homeFinal - homeMin + .5) / (height * step) * 100;
  const marker = hasFinal ? `<span class="score-map-final-marker" style="left:${markerX}%;bottom:${markerY}%" aria-hidden="true"></span>` : "";
  const legend = overlay ? `<div class="score-map-legend" aria-label="Share of all simulations">
    ${[0, 2, 1].filter((i) => i !== 1 || overlay.probabilities[i] > 0).map((i) =>
      `<span><i class="score-map-swatch score-map-swatch-${i}" aria-hidden="true"></i>${safe(labels[i])} <strong>${pct(overlay.probabilities[i])}</strong></span>`).join("")}
    </div>` : `<div class="score-map-legend"><span>Less likely <i class="score-map-scale" aria-hidden="true"></i> More likely</span></div>`;

  return `<div class="score-map-plot" data-score-overlay="${Boolean(overlay)}">
    <span class="score-map-axis-y">${safe(home)} score</span>
    <div class="score-map-y-values" aria-hidden="true"><span>${homeMin + height * step - 1}</span><span>${homeMin}</span></div>
    <div class="score-map-grid" style="--columns:${width};--rows:${height}" role="group" aria-label="Paired final scores. Use arrow keys to explore adjacent score ranges.">
      ${cells}${marker}
    </div>
    <div class="score-map-x-values"><span aria-hidden="true">${awayMin}</span><span>${safe(away)} score</span><span aria-hidden="true">${awayMin + width * step - 1}</span></div>
  </div>
  ${legend}
  ${overlay?.regulation_only ? '<p class="inline-note">Colors follow the regulation-only contract. Position shows the final score.</p>' : ""}
  ${hasFinal ? `<p class="score-map-final"><i aria-hidden="true"></i><strong>Final score</strong> ${safe(away)} ${awayFinal} · ${safe(home)} ${homeFinal}</p>` : ""}
  <p class="score-map-readout" aria-live="polite">${safe(cellReadout)}</p>`;
}

export function scoreMap(game, verifiedFinal = game.final_score) {
  const map = game.visuals?.score_map;
  if (!map?.cells?.length) return "";
  return `<section class="panel chart-panel chart-wide score-map" data-score-map>
    <div class="section-title score-map-header">
      <h2>Final Score Map</h2>
      <div class="score-map-switch" role="group" aria-label="Show scoring or contract outcomes">
        ${Object.entries(modes).filter(([mode]) => mode === "scores" || map.overlays?.[mode]).map(([mode, label]) =>
          `<button type="button" data-score-mode="${mode}" aria-pressed="${mode === "scores"}">${label}</button>`).join("")}
      </div>
    </div>
    <p class="inline-note score-map-intro">Each square shows how often a pair of scores appeared in the simulations.</p>
    <div data-score-plot>${scoreMapPlot(game, verifiedFinal, "scores")}</div>
  </section>`;
}

export function bindScoreMap(root, game, verifiedFinal = game.final_score) {
  const panel = root.querySelector("[data-score-map]");
  if (!panel) return;
  const plot = panel.querySelector("[data-score-plot]");

  function selectCell(cell) {
    const prior = plot.querySelector("[data-selected]");
    if (prior && prior !== cell) {
      prior.removeAttribute("data-selected");
      prior.tabIndex = -1;
    }
    cell.dataset.selected = "true";
    cell.tabIndex = 0;
    plot.querySelector(".score-map-readout").textContent = cell.getAttribute("aria-label");
  }

  panel.addEventListener("click", (event) => {
    const mode = event.target.closest("[data-score-mode]");
    if (mode) {
      panel.querySelector('[aria-pressed="true"]').setAttribute("aria-pressed", "false");
      mode.setAttribute("aria-pressed", "true");
      const active = plot.querySelector("[data-selected]");
      const selected = active ? Number(active.dataset.scoreCell) : undefined;
      plot.innerHTML = scoreMapPlot(game, verifiedFinal, mode.dataset.scoreMode, selected);
      return;
    }
    const cell = event.target.closest("[data-score-cell]");
    if (cell) selectCell(cell);
  });
  plot.addEventListener("focusin", (event) => {
    if (event.target.matches("[data-score-cell]")) selectCell(event.target);
  });
  plot.addEventListener("keydown", (event) => {
    if (!event.target.matches("[data-score-cell]")) return;
    const cells = [...plot.querySelectorAll("[data-score-cell]")];
    if (event.key === "Home" || event.key === "End") {
      event.preventDefault();
      cells[event.key === "Home" ? 0 : cells.length - 1]?.focus();
      return;
    }
    const directions = {ArrowLeft: ["column", -1], ArrowRight: ["column", 1], ArrowDown: ["row", -1], ArrowUp: ["row", 1]};
    const direction = directions[event.key];
    if (!direction) return;
    event.preventDefault();
    const [axis, sign] = direction;
    const other = axis === "column" ? "row" : "column";
    const distance = (cell) => sign * (Number(cell.dataset[axis]) - Number(event.target.dataset[axis]));
    const offset = (cell) => Math.abs(Number(cell.dataset[other]) - Number(event.target.dataset[other]));
    cells.filter((cell) => distance(cell) > 0)
      .sort((first, second) => offset(first) - offset(second) || distance(first) - distance(second))[0]?.focus();
  });
}
