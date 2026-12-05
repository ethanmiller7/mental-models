import {dateStamp, decimal, externalUrl, finite, safe, timeLabel, validDate} from "./data.mjs";

const modes = ["sits", "plays"];
const panelSelector = "details[data-rotation-game]";
const focusSelectors = {
  summary: "summary", player: "[data-rotation-player]",
  sits: '[data-rotation-mode="sits"]', plays: '[data-rotation-mode="plays"]',
};

function scenarios(game) {
  const data = game.rotation_preview?.scenarios;
  return Array.isArray(data) ? data.filter((scenario) => scenario.player_id != null && scenario.player &&
    Array.isArray(scenario.players) && scenario.players.length) : [];
}

function change(player, stat) {
  const sits = player.sits?.[stat];
  const plays = player.plays?.[stat];
  return finite(sits) && finite(plays) ? Math.round((sits - plays) * 10) / 10 : 0;
}

function statCell(player, stat, mode) {
  const other = mode === "sits" ? "plays" : "sits";
  const delta = (mode === "sits" ? 1 : -1) * change(player, stat);
  return `<td><span>${decimal(player[mode]?.[stat])}</span>${delta
    ? `<small class="rotation-change${delta > 0 ? " rotation-gain" : ""}">${delta > 0 ? "+" : ""}${decimal(delta)}<span class="sr-only"> versus ${other}</span></small>` : ""}</td>`;
}

function comparison(game, scenario, mode) {
  const id = String(scenario.player_id);
  const focal = scenario.players.find((player) => String(player.player_id) === id);
  const gains = scenario.players.filter((player) => String(player.player_id) !== id &&
    (change(player, "minutes") > 0 || change(player, "shots") > 0))
    .sort((a, b) => change(b, "minutes") - change(a, "minutes") || change(b, "shots") - change(a, "shots"));
  const players = [...(focal ? [focal] : []), ...gains.slice(0, 5)];
  const shots = players.some((player) => modes.some((option) => finite(player[option]?.shots)));
  const reference = mode === "sits" ? "Plays" : "Sits";
  const heading = `If ${scenario.player} ${mode}`;
  const availability = scenario.availability ? `Reported ${String(scenario.availability).toLowerCase()}` : "";
  const source = externalUrl(scenario.source);
  const report = [availability, validDate(scenario.observed_at) ?
    `${dateStamp(scenario.observed_at)} at ${timeLabel(scenario.observed_at)}` : ""].filter(Boolean).join(" · ");
  const team = game[scenario.team]?.name;
  return `<h3>${safe(heading)}</h3>
    ${report || source ? `<p class="inline-note rotation-source">${safe(report)}${source ? ` <a class="source-link" href="${source}" target="_blank" rel="noopener noreferrer">Availability report</a>` : ""}</p>` : ""}
    ${players.length ? `<table class="rotation-table"><caption class="sr-only">${safe(team ? `${team} projections` : "Rotation projections")}, ${safe(heading)}</caption>
      <thead><tr><th scope="col">Player</th><th scope="col">Minutes</th>${shots ? '<th scope="col">Shot attempts</th>' : ""}</tr></thead>
      <tbody>${players.map((player) => `<tr${player === focal ? ' class="rotation-focal"' : ""}>
        <th scope="row">${safe(player.name)}</th>${statCell(player, "minutes", mode)}${shots ? statCell(player, "shots", mode) : ""}</tr>`).join("")}</tbody>
    </table>` : ""}
    <p class="inline-note">48-minute game projections. Changes vs. ${reference}.${gains.length > 5 ? " Shows the five teammates with the biggest minutes gains." : ""}</p>`;
}

export function rotationPanel(game) {
  const choices = scenarios(game);
  const first = choices[0];
  return `<details class="panel rotation-panel" data-rotation-game="${safe(game.id)}">
    <summary>Who Gets the Minutes?</summary>
    ${first ? `<div class="rotation-controls">
      ${choices.length > 1 ? `<label class="field">Player to compare<select data-rotation-player>${choices.map((scenario) =>
        `<option value="${safe(scenario.player_id)}">${safe(scenario.player)}</option>`).join("")}</select></label>` : ""}
      <div class="rotation-toggle" role="group" aria-label="Player availability scenario">
        <button type="button" data-rotation-mode="plays" aria-pressed="false">Plays</button>
        <button type="button" data-rotation-mode="sits" aria-pressed="true">Sits</button>
      </div>
    </div>
    <div class="rotation-comparison" data-rotation-comparison aria-live="polite">${comparison(game, first, "sits")}</div>`
    : '<p class="inline-note">Rotation projections need a current availability report and enough recent team minutes.</p>'}
  </details>`;
}

export function readRotationState(view, gameId) {
  const panel = view.querySelector(panelSelector);
  if (panel?.dataset.rotationGame !== String(gameId)) return null;
  return {
    open: panel.open,
    player: panel.querySelector("[data-rotation-player]")?.value ?? panel.dataset.savedRotationPlayer,
    mode: panel.querySelector('[data-rotation-mode][aria-pressed="true"]')?.dataset.rotationMode ?? panel.dataset.savedRotationMode,
    focus: Object.keys(focusSelectors).find((target) => document.activeElement === panel.querySelector(focusSelectors[target])),
  };
}

export function bindRotationPanel(view, game, saved) {
  const panel = view.querySelector(panelSelector);
  if (!panel) return;
  if (saved) {
    panel.open = saved.open;
    if (saved.focus) (panel.querySelector(focusSelectors[saved.focus]) ?? panel.querySelector("summary"))
      ?.focus({preventScroll: true});
  }
  const choices = scenarios(game);
  const select = panel.querySelector("[data-rotation-player]");
  const controls = [...panel.querySelectorAll("[data-rotation-mode]")];
  const output = panel.querySelector("[data-rotation-comparison]");
  if (!output || !choices.length) {
    // New slate data can arrive before its versioned matchup detail.
    if (saved?.player) panel.dataset.savedRotationPlayer = saved.player;
    if (saved?.mode) panel.dataset.savedRotationMode = saved.mode;
    return;
  }
  const selectedPlayerExists = choices.some((scenario) => String(scenario.player_id) === saved?.player);
  let mode = modes.includes(saved?.mode) ? saved.mode : "sits";
  if (select && selectedPlayerExists) select.value = saved.player;

  function updateComparison() {
    const selected = choices.find((scenario) => String(scenario.player_id) === select?.value) ?? choices[0];
    for (const control of controls) control.setAttribute("aria-pressed", String(control.dataset.rotationMode === mode));
    output.innerHTML = comparison(game, selected, mode);
  }

  for (const control of controls) control.addEventListener("click", () => {
    if (mode === control.dataset.rotationMode) return;
    mode = control.dataset.rotationMode;
    updateComparison();
  });
  select?.addEventListener("change", updateComparison);
  if (mode !== "sits" || selectedPlayerExists) updateComparison();
}
