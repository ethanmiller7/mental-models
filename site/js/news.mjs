import {CENTRAL, externalUrl, finite, safe, timeLabel, validDate} from "./data.mjs";

const panelSelector = "details[data-news-game]";
const focusSelectors = {summary: "summary", report: "[data-news-report]", source: "[data-news-source]"};
const shortDate = new Intl.DateTimeFormat("en-US", {timeZone: CENTRAL, month: "short", day: "numeric"});
const probabilityText = new Intl.NumberFormat("en-US", {style: "percent", maximumFractionDigits: 2, minimumFractionDigits: 1});
const pointsText = new Intl.NumberFormat("en-US", {maximumFractionDigits: 2, signDisplay: "exceptZero"});

function referenceTime(event) {
  return [event.reference_at, event.reported_at, event.seen_at].find(validDate);
}

function eventsFor(game) {
  const events = game.news_movement?.events;
  return Array.isArray(events) ? events.filter((event) => event?.player && event.team && referenceTime(event)) : [];
}

function reportKey(event) {
  return String(event.id ?? `${event.player}/${referenceTime(event)}`);
}

function timestamp(value) {
  const date = new Date(value);
  return `<time datetime="${date.toISOString()}"><span>${shortDate.format(date)}</span> <span>${timeLabel(date)}</span></time>`;
}

function sample(value) {
  return validDate(value?.at) && finite(value?.probability) && value.probability >= 0 && value.probability <= 1 ? value : null;
}

function reading(value, empty = "No snapshot") {
  return value ? `<strong>${probabilityText.format(value.probability)}</strong>${timestamp(value.at)}` :
    `<span class="news-missing">${empty}</span>`;
}

function readingsRow(name, readings, locked = false) {
  const before = sample(readings?.before);
  const after = locked ? null : sample(readings?.after);
  const delta = before && after ? (after.probability - before.probability) * 100 : null;
  const change = delta === null ? '<span aria-hidden="true">—</span><span class="sr-only">Change unavailable</span>' :
    `<strong>${pointsText.format(delta)} <abbr title="percentage points">pp</abbr></strong>`;
  return `<tr><th scope="row">${name}</th><td>${reading(before)}</td>
    <td>${reading(after, locked ? "Forecast locked" : undefined)}</td><td class="news-change">${change}</td></tr>`;
}

function comparison(event, cutoff) {
  const source = externalUrl(event.source);
  const reportedAt = referenceTime(event);
  const locked = event.forecast_locked === true;
  const anchorLabel = validDate(event.reported_at) ? "Reported" : "Feed recorded";
  const status = String(event.status).toLowerCase() === "inactive" ? "inactive" : "out";
  const reachedFeedAfterLock = locked && validDate(cutoff) && validDate(event.seen_at) &&
    new Date(reportedAt) < new Date(cutoff) && new Date(event.seen_at) > new Date(cutoff);
  return `<h3>${safe(event.player)} listed ${status}</h3>
    <p class="inline-note news-report">${anchorLabel} ${timestamp(reportedAt)}${source ?
      ` <a href="${source}" data-news-source target="_blank" rel="noopener noreferrer">Injury report</a>` : ""}</p>
    <table class="news-table">
      <caption>${safe(event.team)} win chance</caption>
      <thead><tr><th scope="col" class="news-provider">Source</th><th scope="col">Before</th>
        <th scope="col">After</th><th scope="col" class="news-change">Change</th></tr></thead>
      <tbody>${readingsRow("Model", event.model, locked)}${readingsRow("Polymarket", event.polymarket)}</tbody>
    </table>
    ${locked && validDate(cutoff) ? `<p class="inline-note">Forecast locked ${timestamp(cutoff)}.${reachedFeedAfterLock ?
      ` Feed recorded ${timestamp(event.seen_at)}.` : ""}</p>` : ""}
    <p class="inline-note">Changes are shown in percentage points. Other news and trading can also affect these numbers.</p>`;
}

export function newsPanel(game) {
  const events = eventsFor(game);
  if (!events.length) return "";
  return `<details class="panel news-panel" data-news-game="${safe(game.id)}">
    <summary>Before the News</summary>
    ${events.length > 1 ? `<label class="field news-control">Injury report<select data-news-report>${events.map((event) =>
      `<option value="${safe(reportKey(event))}">${safe(event.player)} · ${shortDate.format(new Date(referenceTime(event)))} ${timeLabel(referenceTime(event))}</option>`).join("")}</select></label>` : ""}
    <div class="news-comparison" data-news-comparison aria-live="polite">${comparison(events[0], game.news_movement.cutoff)}</div>
  </details>`;
}

export function readNewsState(view, gameId) {
  const panel = view.querySelector(panelSelector);
  if (panel?.dataset.newsGame !== String(gameId)) return null;
  return {
    open: panel.open,
    report: panel.querySelector(focusSelectors.report)?.value,
    focus: Object.keys(focusSelectors).find((target) => document.activeElement === panel.querySelector(focusSelectors[target])),
  };
}

export function bindNewsPanel(view, game, saved) {
  const panel = view.querySelector(panelSelector);
  if (!panel) return;
  const select = panel.querySelector(focusSelectors.report);
  const events = eventsFor(game);
  const output = panel.querySelector("[data-news-comparison]");

  function updateComparison() {
    const event = events.find((item) => reportKey(item) === select.value) ?? events[0];
    output.innerHTML = comparison(event, game.news_movement.cutoff);
  }

  if (saved) {
    panel.open = saved.open;
    if (select && events.some((event) => reportKey(event) === saved.report)) {
      select.value = saved.report;
      if (select.selectedIndex > 0) updateComparison();
    }
    if (saved.focus) (panel.querySelector(focusSelectors[saved.focus]) ?? panel.querySelector("summary"))
      ?.focus({preventScroll: true});
  }
  select?.addEventListener("change", updateComparison);
}
