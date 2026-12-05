import {finite, safe} from "./data.mjs";

const percent = new Intl.NumberFormat("en-US", {style: "percent", maximumFractionDigits: 1});

function validReading(reading) {
  return Number.isSafeInteger(reading?.points) && reading.points >= 0
    && finite(reading.probability) && reading.probability >= 0 && reading.probability <= 1;
}

function rarityRow(label, probability) {
  const chance = probability > 0 && probability < .001 ? "Less than 0.1%"
    : probability < 1 && probability > .999 ? "More than 99.9%" : percent.format(probability);
  return `<li class="score-map-outcome">
    <div><strong>${safe(label)}</strong><span class="score-map-chance">${chance}</span></div>
    <span class="score-map-track" aria-hidden="true"><i style="--chance:${probability * 100}%"></i></span>
  </li>`;
}

export function postgameRarityPanel(rarity, {compact = false} = {}) {
  const {margin, total} = rarity ?? {};
  const rows = [];
  if (validReading(margin)) {
    rows.push(rarityRow(margin.points ? `${margin.points}-point margin or larger` : "A tie", margin.probability));
  }
  if (validReading(total) && ["at_or_above", "at_or_below"].includes(total.direction)) {
    const direction = total.direction === "at_or_above" ? "more" : "fewer";
    rows.push(rarityRow(`${total.points} total points or ${direction}`, total.probability));
  }
  if (!rows.length) return "";
  const list = `<ul class="score-map-outcomes" aria-label="Pregame simulation frequencies" style="--score-positive:var(--purple)">${rows.join("")}</ul>`;
  if (compact) return list;
  return `<section class="panel chart-panel chart-wide postgame-rarity">
    <h2>Was That Weird?</h2>
    <p class="score-map-context inline-note">How often outcomes like the verified final appeared in the pregame model.</p>
    ${list}
  </section>`;
}
