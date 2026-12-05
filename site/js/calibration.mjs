import {finite, pct, safe, stat} from "./data.mjs";

const gameMarkets = [["moneyline", "Winner"], ["spread", "Spread"], ["total", "Total"]];
const series = [["raw", "Polymarket"], ["blend", "Model"]];
const smallSample = 10;
const axisTicks = [0, 25, 50, 75, 100];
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

function chartSample(market) {
  const count = market?.blend?.n;
  return Number.isSafeInteger(count) && count > 0 && count === market?.raw?.n ? count : 0;
}

function probability(value) {
  return finite(value) && value >= 0 && value <= 1;
}

function bucketPoint(bucket, key, name) {
  if (!probability(bucket?.predicted) || !probability(bucket?.actual) ||
      !probability(bucket?.min) || !probability(bucket?.max) || bucket.min > bucket.max ||
      !Number.isSafeInteger(bucket.n) || bucket.n <= 0) return "";
  const count = bucket.n.toLocaleString();
  const detail = `${name} · ${pct(bucket.min)}–${pct(bucket.max)} band · ${pct(bucket.predicted)} forecast · `
    + `${pct(bucket.actual)} observed · ${count} ${bucket.n === 1 ? "market" : "markets"}`;
  return `<button type="button" class="calibration-point${bucket.n < smallSample ? " small-sample" : ""}"
    data-calibration-point="${safe(detail)}" data-series="${key}" aria-label="${safe(detail)}"
    style="--forecast:${bucket.predicted * 100}%;--observed:${bucket.actual * 100}%"><span aria-hidden="true"></span></button>`;
}

function plotHtml(market) {
  const count = chartSample(market);
  const points = count ? series.map(([key, name]) => {
    const buckets = market[key].buckets;
    if (!Array.isArray(buckets) || buckets.reduce((sum, bucket) => sum + (bucket?.n ?? 0), 0) !== count) return "";
    const marks = buckets.map((bucket) => bucketPoint(bucket, key, name));
    return marks.every(Boolean) ? marks.join("") : "";
  }) : [];
  if (!count || !points.every(Boolean)) return '<p class="inline-note" role="status">No matched, settled markets yet.</p>';
  const tickLabels = (ticks) => ticks.map((tick) => `<span>${tick}%</span>`).join("");
  return `<div class="calibration-layout">
    <figure class="calibration-figure">
      <figcaption>Observed win rate</figcaption>
      <div class="calibration-axes">
        <div class="calibration-y-ticks" aria-hidden="true">${tickLabels([...axisTicks].reverse())}</div>
        <div class="calibration-plane" role="group" aria-label="Forecast probability versus observed win rate">${points.join("")}</div>
        <div class="calibration-x-ticks" aria-hidden="true">${tickLabels(axisTicks)}</div>
      </div>
      <div class="calibration-x-label">Forecast probability</div>
    </figure>
    <div class="calibration-overview">
      <p><strong>${count.toLocaleString()}</strong> matched, settled ${count === 1 ? "market" : "markets"}</p>
      <div class="calibration-legend"><span><i class="calibration-model-key"></i> Model</span>
        <span><i class="calibration-market-key"></i> Polymarket</span>
        <span><i class="calibration-line-key"></i> Forecast matches results</span></div>
      <p class="inline-note">Faded points have fewer than ${smallSample} markets. Each series groups the same markets by its own forecast probabilities.</p>
      <p class="inline-note">Brier score (lower is better) · Model ${stat(market.blend.brier)} · Polymarket ${stat(market.raw.brier)}</p>
      <p class="calibration-point-detail" role="status">Select a point to see its forecast, result and sample size.</p>
    </div>
  </div>`;
}

export function calibrationChart(data, preferredMarket, hasProps) {
  const options = marketOptions(data, hasProps);
  const active = options.some(([key]) => key === preferredMarket) ? preferredMarket : options[0][0];
  return `<section class="calibration-chart" aria-labelledby="calibration-title">
    <div class="calibration-heading"><h3 id="calibration-title">Is it getting better?</h3>
      <div class="field"><label for="calibration-market">Market</label><select id="calibration-market">
        ${options.map(([key, title]) => `<option value="${safe(key)}"${key === active ? " selected" : ""}>${safe(title)}</option>`).join("")}
      </select></div>
    </div>
    <div class="calibration-body">${plotHtml(data?.families?.[active])}</div>
  </section>`;
}

export function bindCalibration(root, data, filters) {
  const chart = root.querySelector(".calibration-chart");
  if (!chart || bound.has(chart)) return;
  bound.add(chart);
  const select = chart.querySelector("#calibration-market");
  const body = chart.querySelector(".calibration-body");
  select.addEventListener("change", () => {
    filters.calibrationMarket = select.value;
    body.innerHTML = plotHtml(data?.families?.[select.value]);
  });
  function selectPoint(event) {
    const point = event.target.closest("[data-calibration-point]");
    if (!point) return;
    body.querySelector(".calibration-point-detail").textContent = point.dataset.calibrationPoint;
    body.querySelector("[data-picked]")?.removeAttribute("data-picked");
    point.setAttribute("data-picked", "true");
  }
  for (const type of ["click", "focusin", "pointerover"]) body.addEventListener(type, selectPoint);
}
