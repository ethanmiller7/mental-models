import {decimal, finite, pct, safe} from "./data.mjs";

const modes = {winner: "Winner", spread: "Spread", total: "Total"};
const massScale = 1_000_000;
const mixScale = 1_000;

function teams(game) {
  return [game.away?.abbr ?? game.away?.name ?? "Away", game.home?.abbr ?? game.home?.name ?? "Home"];
}

function scoreRange(low, step) {
  return step === 1 ? String(low) : `${low}–${low + step - 1}`;
}

function handicap(line) {
  return `${line > 0 ? "+" : ""}${decimal(line)}`;
}

function outcomeLabels(mode, overlay, away, home) {
  if (mode === "total") return [`Over ${decimal(overlay.line)}`, "Partial payout", `Under ${decimal(overlay.line)}`];
  if (mode === "spread") return [`${home} ${handicap(overlay.line)}`, "Partial payout", `${away} ${handicap(-overlay.line)}`];
  return overlay.market ? [`${home} winner`, "Partial payout", `${away} winner`] : [`${home} wins`, "Tie", `${away} wins`];
}

function spreadDescription(line) {
  if (line < 0) return `Wins by ${Math.ceil(-line)} or more`;
  return line < 1 ? "Wins or ties" : `Wins, ties, or loses by up to ${Math.floor(line)}`;
}

function outcomeDescriptions(mode, line) {
  // Whole-number lines can settle in several ways at the exact threshold.
  if (!finite(line) || Number.isInteger(line)) return [];
  if (mode === "spread") return [spreadDescription(line), "", spreadDescription(-line)];
  if (mode === "total") return [`${Math.ceil(line)} combined points or more`, "", `${Math.floor(line)} combined points or fewer`];
  return [];
}

function shownOutcomes(overlay) {
  return overlay.probabilities[1] > 0 ? [0, 2, 1] : [0, 2];
}

function scoreMapOutcomes(game, mode) {
  const overlay = game.visuals.score_map.overlays[mode];
  const [away, home] = teams(game);
  const labels = outcomeLabels(mode, overlay, away, home);
  const descriptions = outcomeDescriptions(mode, overlay.line);
  const context = mode === "spread" ? "Model chances using the Polymarket spread."
    : mode === "total" ? "Model chances using the Polymarket total."
    : overlay.market ? "Model chances for each team’s winner pick." : "Model chances from simulated games.";
  const timing = overlay.regulation_only ? " This line uses regulation only." : "";
  return `<p class="score-map-context inline-note">${context}${timing}</p>
    <ul class="score-map-outcomes">
      ${shownOutcomes(overlay).map((index) => {
        const chance = overlay.probabilities[index];
        return `<li class="score-map-outcome score-map-outcome-${index}">
          <div><strong>${safe(labels[index])}</strong><span class="score-map-chance">${pct(chance)}</span></div>
          ${descriptions[index] ? `<span class="score-map-condition">${safe(descriptions[index])}</span>` : ""}
          <span class="score-map-track" aria-hidden="true"><i style="--chance:${Math.min(100, Math.max(0, chance * 100))}%"></i></span>
        </li>`;
      }).join("")}
    </ul>`;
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
    const detail = composition ? `${description}. Within this square · ${composition}.` : description;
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
  const legend = overlay ? `<div class="score-map-legend" aria-label="Square colors">
    ${shownOutcomes(overlay).map((i) =>
      `<span><i class="score-map-swatch score-map-swatch-${i}" aria-hidden="true"></i>${safe(labels[i])}</span>`).join("")}
    </div>` : "";

  return `<div class="score-map-plot" data-score-overlay="${Boolean(overlay)}">
    <span class="score-map-axis-y">${safe(home)} points <span aria-hidden="true">↑</span></span>
    <div class="score-map-y-values" aria-hidden="true"><span>${homeMin + height * step - 1}</span><span>${homeMin}</span></div>
    <div class="score-map-grid" style="--columns:${width};--rows:${height}" role="group" aria-label="Paired final scores. Use arrow keys to explore adjacent score ranges.">
      ${cells}${marker}
    </div>
    <div class="score-map-x-values"><span aria-hidden="true">${awayMin}</span><span>${safe(away)} points <span aria-hidden="true">→</span></span><span aria-hidden="true">${awayMin + width * step - 1}</span></div>
  </div>
  ${legend}
  ${overlay?.regulation_only ? '<p class="inline-note">Colors follow the regulation-only contract. Position shows the final score.</p>' : ""}
  <p class="score-map-readout" aria-live="polite">${safe(cellReadout)}</p>`;
}

export function scoreMap(game, verifiedFinal = game.final_score) {
  const map = game.visuals?.score_map;
  if (!map?.cells?.length || !map.overlays?.winner) return "";
  const [away, home] = teams(game);
  const hasFinal = finite(verifiedFinal?.away) && finite(verifiedFinal?.home);
  return `<section class="panel chart-panel chart-wide score-map" data-score-map>
    <h2>Final Score Map</h2>
    ${hasFinal ? `<p class="score-map-final"><i aria-hidden="true"></i><strong>Verified final</strong> ${safe(away)} ${verifiedFinal.away} · ${safe(home)} ${verifiedFinal.home}</p>` : ""}
    <div class="score-map-switch" role="group" aria-label="Choose which outcome to view">
      ${Object.entries(modes).filter(([mode]) => map.overlays[mode]).map(([mode, label]) =>
        `<button type="button" data-score-mode="${mode}" aria-pressed="${mode === "winner"}">${label}</button>`).join("")}
    </div>
    <div data-score-outcomes aria-live="polite">${scoreMapOutcomes(game, "winner")}</div>
    <details class="score-map-detail" data-score-detail>
      <summary>Explore the score heatmap</summary>
      <p class="inline-note">Brighter squares show more common score pairs. Select a square to see its score ranges and chance.${hasFinal ? " The white dot marks the verified final." : ""}</p>
      <div data-score-plot>${scoreMapPlot(game, verifiedFinal, "winner")}</div>
    </details>
  </section>`;
}

export function bindScoreMap(root, game, verifiedFinal = game.final_score) {
  const panel = root.querySelector("[data-score-map]");
  if (!panel) return;
  const plot = panel.querySelector("[data-score-plot]");
  const outcomes = panel.querySelector("[data-score-outcomes]");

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
      if (mode.getAttribute("aria-pressed") === "true") return;
      panel.querySelector('[aria-pressed="true"]').setAttribute("aria-pressed", "false");
      mode.setAttribute("aria-pressed", "true");
      const active = plot.querySelector("[data-selected]");
      const selected = active ? Number(active.dataset.scoreCell) : undefined;
      outcomes.innerHTML = scoreMapOutcomes(game, mode.dataset.scoreMode);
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
