import {finite, safe} from "./data.mjs";

const gameMarkets = [["moneyline", "Winner"], ["spread", "Spread"], ["total", "Total"]];
const sources = [["blend", "Model"], ["raw", "Polymarket"]];
const smallSample = 10;
const percent = new Intl.NumberFormat("en-US", {style: "percent", maximumFractionDigits: 1});
const bound = new WeakSet();

function statLabel(key) {
  if (key === "pra") return "Points + Rebounds + Assists";
  if (key === "fantasy_ppr") return "Fantasy Points (PPR)";
  return key.replaceAll("_", " ").replace(/\btd(s?)\b/g, "touchdown$1").replace(/\b\w/g, (part) => part.toUpperCase());
}

function marketOptions(data, hasProps) {
  const gameKeys = new Set(gameMarkets.map(([key]) => key));
  const propStats = hasProps ? Object.keys(data?.families ?? {}).filter((key) => !gameKeys.has(key)).sort() : [];
  return [...gameMarkets, ...propStats.map((key) => [key, statLabel(key)])];
}

function matchedCount(market) {
  const count = market?.blend?.n;
  return Number.isSafeInteger(count) && count > 0 && count === market?.raw?.n ? count : 0;
}

function probability(value) {
  return finite(value) && value >= 0 && value <= 1;
}

function validBucket(bucket) {
  return probability(bucket?.predicted) && probability(bucket?.actual) && probability(bucket?.min)
    && probability(bucket?.max) && bucket.min <= bucket.max && Number.isSafeInteger(bucket.n) && bucket.n > 0;
}

function selectedSource(value) {
  return value === "raw" ? "raw" : "blend";
}

function rate(label, value, kind, detail = "") {
  return `<div class="calibration-rate" data-kind="${kind}">
    <div><span>${label}</span><strong>${percent.format(value)}</strong></div>
    <span class="calibration-bar" aria-hidden="true"><i style="--rate:${value * 100}%"></i></span>
    ${detail ? `<small>${detail}</small>` : ""}
  </div>`;
}

function band(bucket) {
  const actual = bucket.actual * bucket.n;
  const hits = Math.round(actual);
  const count = bucket.n.toLocaleString();
  const hitCount = Math.abs(actual - hits) <= 1e-7 ? `${hits.toLocaleString()} of ${count} hit` : "";
  return `<li class="calibration-band">
    <div class="calibration-band-heading"><strong>${percent.format(bucket.min)}–${percent.format(bucket.max)} forecast band</strong>
      <span>${count} settled${bucket.n < smallSample ? ' <span class="calibration-small">Small sample</span>' : ""}</span></div>
    <div class="calibration-rates">${rate("Predicted", bucket.predicted, "predicted")}${rate("Happened", bucket.actual, "happened", hitCount)}</div>
  </li>`;
}

function forecastHtml(market, source) {
  const count = matchedCount(market);
  const buckets = market?.[source]?.buckets;
  if (!count || !Array.isArray(buckets) || !buckets.every(validBucket) || buckets.reduce((sum, bucket) => sum + bucket.n, 0) !== count) {
    return '<p class="inline-note" role="status">No matched, settled markets yet.</p>';
  }
  return `<p class="inline-note calibration-summary">Closer numbers mean the forecast lined up with results. Both forecasts use the same <strong>${count.toLocaleString()}</strong> settled ${count === 1 ? "market" : "markets"}.</p>
    <ul class="calibration-bands">${[...buckets].sort((a, b) => a.min - b.min).map(band).join("")}</ul>`;
}

export function calibrationChart(data, filters, hasProps) {
  const options = marketOptions(data, hasProps);
  const active = options.some(([key]) => key === filters.calibrationMarket) ? filters.calibrationMarket
    : (options.find(([key]) => matchedCount(data?.families?.[key])) ?? options[0])[0];
  const source = selectedSource(filters.calibrationSource);
  return `<section class="calibration-chart" aria-labelledby="calibration-title">
    <div class="calibration-heading"><h3 id="calibration-title">Forecasts vs. results</h3>
      <div class="calibration-controls">
        <div class="field"><label for="calibration-market">Market</label><select id="calibration-market">
          ${options.map(([key, title]) => `<option value="${safe(key)}"${key === active ? " selected" : ""}>${safe(title)}</option>`).join("")}
        </select></div>
        <div class="calibration-sources" role="group" aria-label="Forecast source">
          ${sources.map(([key, label]) => `<button type="button" data-calibration-source="${key}" aria-pressed="${source === key}">${label}</button>`).join("")}
        </div>
      </div>
    </div>
    <div class="calibration-body">${forecastHtml(data?.families?.[active], source)}</div>
  </section>`;
}

export function bindCalibration(root, data, filters) {
  const chart = root.querySelector(".calibration-chart");
  if (!chart || bound.has(chart)) return;
  bound.add(chart);
  const select = chart.querySelector("#calibration-market");
  const body = chart.querySelector(".calibration-body");
  const update = () => {
    const source = selectedSource(filters.calibrationSource);
    for (const control of chart.querySelectorAll("[data-calibration-source]")) {
      control.setAttribute("aria-pressed", String(control.dataset.calibrationSource === source));
    }
    body.innerHTML = forecastHtml(data?.families?.[select.value], source);
  };
  select.addEventListener("change", () => {
    filters.calibrationMarket = select.value;
    update();
  });
  chart.addEventListener("click", (event) => {
    const button = event.target.closest("[data-calibration-source]");
    if (!button) return;
    filters.calibrationSource = button.dataset.calibrationSource;
    update();
  });
}
