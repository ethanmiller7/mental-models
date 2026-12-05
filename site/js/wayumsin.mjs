import {dateStamp, finite, loadFeed, marketCategory, safe, timeLabel, validDate} from "./data.mjs";
import {deviceAvailability, enableDeviceModel, routeOnDevice} from "./wayumsin-device.mjs";
import {resolveWayumsin} from "./wayumsin-facts.mjs";

const questionLimit = 400;
const historyLimit = 12;
const askTimeout = 12_000;
const deviceTimeout = 7_000;
const starterQuestions = [
  ["score", "Explain the forecast", "How should I read the projected score and win chance?"],
  ["movement", "What changed?", "What changed in this matchup before the game?"],
  ["health", "How has the model done?", "How has the model done against Polymarket in this sport?"],
];

const markup = `<details class="wayumsin-panel panel">
  <summary>Ask Wayumsin</summary>
  <div class="wayumsin-body">
    <div class="wayumsin-starts" role="group" aria-label="Suggested questions">
      ${starterQuestions.map(([intent, label]) => `<button type="button" class="control" data-question="${intent}">${label}</button>`).join("")}
    </div>
    <div class="wayumsin-prop" hidden>
      <label class="field">Player prop<select class="wayumsin-prop-picker"></select></label>
      <button type="button" class="control wayumsin-prop-history">Ask about history</button>
    </div>
    <div class="wayumsin-chat" role="log" aria-label="Wayumsin conversation" aria-relevant="additions text"></div>
    <form class="wayumsin-form">
      <label class="field">Ask about this matchup<input class="wayumsin-question" required maxlength="${questionLimit}" autocomplete="off" placeholder="What does this line mean?"></label>
      <button type="submit" class="control wayumsin-send">Ask</button>
    </form>
    <div class="wayumsin-device" hidden>
      <button type="button" class="control wayumsin-enable">Enable on-device AI</button>
      <span class="inline-note">Chrome may need to download a model.</span>
    </div>
    <p class="wayumsin-status inline-note" role="status"></p>
  </div>
</details>`;

function safeEndpoint(input) {
  if (typeof input !== "string" || !input.startsWith("https://")) return null;
  try {
    const endpoint = new URL(input);
    return !endpoint.username && !endpoint.password && !endpoint.search && !endpoint.hash && endpoint.pathname.endsWith("/ask") ? endpoint.href : null;
  } catch {
    return null;
  }
}

function sourceUrl(input) {
  if (typeof input !== "string") return null;
  try {
    const url = new URL(input, document.baseURI);
    if (!url.username && !url.password && ((url.origin === location.origin && ["https:", "http:"].includes(url.protocol))
        || (url.protocol === "https:" && ["ethanmiller7.github.io", "polymarket.us", "www.polymarket.us", "gateway.polymarket.us"].includes(url.hostname)))) return url.href;
  } catch {
    return null;
  }
  return null;
}

function propOptions(game) {
  return (game.markets ?? []).filter((market) => market.main !== false && marketCategory(market) === "Player Props"
    && market.id != null && market.sides?.length)
    .map((market) => {
      const player = market.player?.name ?? market.player_name ?? (typeof market.player === "string" ? market.player : "");
      const side = [...market.sides].sort((a, b) => {
        const edgeA = finite(a.edge) ? a.edge : -Infinity;
        const edgeB = finite(b.edge) ? b.edge : -Infinity;
        const modelA = finite(a.model) ? a.model : -Infinity;
        const modelB = finite(b.model) ? b.model : -Infinity;
        return (edgeB - edgeA) || (modelB - modelA) || 0;
      })[0];
      return {id: String(market.id), player, label: `${player} · ${market.label ?? market.family} · ${side.label ?? side.key}`, sideKey: side.key};
    }).sort((a, b) => a.label.localeCompare(b.label));
}

async function hostedAnswer(endpoint, request, signal) {
  if (!endpoint || signal.aborted) return null;
  try {
    const response = await fetch(endpoint, {method: "POST", credentials: "omit", redirect: "error",
      signal: timedSignal(signal, askTimeout),
      headers: {"Content-Type": "application/json", Accept: "application/json"}, body: JSON.stringify(request)});
    if (!response.ok) return null;
    const result = await response.json();
    return typeof result?.answer === "string" && result.answer.trim() && ["ai", "data"].includes(result.mode) ? result : null;
  } catch {
    return null;
  }
}

function timedSignal(signal, milliseconds) {
  return AbortSignal.any && AbortSignal.timeout ? AbortSignal.any([signal, AbortSignal.timeout(milliseconds)]) : signal;
}

export function mountWayumsin(root, {getFacts, preferredMarket}) {
  root.innerHTML = markup;
  const panel = root.querySelector("details");
  const log = root.querySelector(".wayumsin-chat");
  const form = root.querySelector("form");
  const input = root.querySelector(".wayumsin-question");
  const status = root.querySelector(".wayumsin-status");
  const props = root.querySelector(".wayumsin-prop");
  const picker = root.querySelector(".wayumsin-prop-picker");
  const device = root.querySelector(".wayumsin-device");
  const enable = root.querySelector(".wayumsin-enable");
  let context = null;
  let options = [];
  let optionKey = null;
  let endpointRequest;
  let active;
  let downloading;

  function addEntry(title, text, entry = null) {
    const item = document.createElement("div");
    item.className = `wayumsin-entry ${entry ? "wayumsin-answer" : "wayumsin-user"}`;
    const heading = document.createElement("strong");
    heading.textContent = title;
    const content = document.createElement("p");
    content.textContent = text.slice(0, 3000);
    item.append(heading, content);
    if (entry) {
      const links = document.createElement("p");
      links.className = "wayumsin-sources";
      if (validDate(entry.asOf)) links.append(`Data as of ${dateStamp(entry.asOf)} · ${timeLabel(entry.asOf)}`);
      for (const source of (Array.isArray(entry.sources) ? entry.sources.slice(0, 4) : [])) {
        const href = sourceUrl(source?.url);
        if (!href || typeof source.label !== "string") continue;
        const link = document.createElement("a");
        link.href = href;
        link.textContent = source.label.slice(0, 80);
        links.append(link);
      }
      if (links.hasChildNodes()) item.append(links);
    }
    log.append(item);
    if (log.childElementCount > historyLimit) log.firstElementChild.remove();
    log.scrollTop = log.scrollHeight;
  }

  function pending(value) {
    for (const button of root.querySelectorAll("[data-question], .wayumsin-send, .wayumsin-prop-history")) button.disabled = value;
    log.setAttribute("aria-busy", String(value));
    status.textContent = value ? "Checking the matchup…" : "";
  }

  async function refreshDevice() {
    const state = await deviceAvailability();
    device.hidden = !panel.open || !context || (!downloading && !["downloadable", "downloading"].includes(state));
  }

  async function ask(text, intent, market) {
    const question = text.trim().slice(0, questionLimit);
    if (!question || !context || active) return;
    const current = context;
    const currentOptions = options;
    const request = {sport: current.game.sport, gameId: String(current.game.id), question};
    if (intent) request.intent = intent;
    if (market) {
      request.marketId = market.id;
      request.sideKey = market.sideKey;
    }
    const controller = new AbortController();
    const {signal} = controller;
    active = controller;
    addEntry("You", question);
    pending(true);
    let usedDevice = false;
    try {
      endpointRequest ??= loadFeed("data/wayumsin.json").then((config) => safeEndpoint(config?.endpoint)).catch(() => null);
      let answer = await hostedAnswer(await endpointRequest, request, signal);
      if (signal.aborted) return;
      if (!answer) {
        let guided = request;
        if (!intent) {
          const routed = await routeOnDevice(question, currentOptions, timedSignal(signal, deviceTimeout));
          if (routed) {
            guided = {...request, ...routed, marketId: request.marketId ?? routed.marketId};
            usedDevice = true;
          }
        }
        if (signal.aborted) return;
        const facts = await getFacts(current, guided);
        if (signal.aborted) return;
        answer = resolveWayumsin(guided, facts);
      }
      const mode = answer.mode === "ai" ? "AI explanation" : usedDevice ? "On-device AI with dashboard data" : "Dashboard data";
      addEntry(`Wayumsin · ${mode}`, String(answer.answer ?? "The dashboard has no matching data for that question."), answer);
    } catch {
      if (!signal.aborted) addEntry("Wayumsin · Dashboard data", "I couldn’t read fresh data for this matchup. Try again after the page updates.", {});
    } finally {
      if (active === controller) {
        active = null;
        pending(false);
        void refreshDevice();
      }
    }
  }

  panel.addEventListener("toggle", () => {
    if (!panel.open) return;
    const selected = preferredMarket?.();
    if (selected && options.some(({id}) => id === selected)) picker.value = selected;
    void refreshDevice();
  });

  root.querySelector(".wayumsin-starts").addEventListener("click", (event) => {
    const button = event.target.closest("[data-question]");
    const starter = starterQuestions.find(([intent]) => intent === button?.dataset.question);
    if (starter) void ask(starter[2], starter[0]);
  });

  root.querySelector(".wayumsin-prop-history").addEventListener("click", () => {
    const market = options.find(({id}) => id === picker.value);
    if (!market) {
      status.textContent = "Choose a prop to view its history.";
      picker.focus();
      return;
    }
    void ask(`How often did this prop clear its threshold? ${market.label}`, "prop", market);
  });

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const question = input.value.trim();
    if (!question || active) return;
    input.value = "";
    const referenced = /\b(?:this|selected)\s+(?:prop|line|player)\b/i.test(question);
    void ask(question, undefined, referenced ? options.find(({id}) => id === picker.value) : undefined);
  });

  enable.addEventListener("click", async () => {
    if (downloading) return;
    const controller = new AbortController();
    downloading = controller;
    enable.disabled = true;
    enable.textContent = "Preparing on-device AI…";
    try {
      await enableDeviceModel((percent) => { enable.textContent = `Downloading ${percent}%`; }, controller.signal);
      status.textContent = "On-device AI is ready.";
    } catch {
      if (!controller.signal.aborted) status.textContent = "On-device AI could not start. Dashboard answers are available.";
    } finally {
      downloading = null;
      enable.disabled = false;
      enable.textContent = "Enable on-device AI";
      void refreshDevice();
    }
  });

  return {
    setGame(game, generatedAt, propsAllowed = true) {
      const key = game ? `${game.sport}/${game.id}` : null;
      const optionsChanged = game !== context?.game || propsAllowed !== context?.propsAllowed;
      if (key !== (context?.key ?? null)) {
        active?.abort();
        active = null;
        log.replaceChildren();
        panel.open = false;
        input.value = "";
        optionKey = null;
        pending(false);
      }
      root.hidden = !game;
      context = game ? {key, game, generatedAt, propsAllowed} : null;
      if (!game || !optionsChanged) return;
      options = propsAllowed ? propOptions(game) : [];
      props.hidden = !options.length;
      const nextKey = JSON.stringify(options);
      if (optionKey !== nextKey) {
        const selected = optionKey !== null ? picker.value : "";
        picker.innerHTML = `<option value="">Choose a prop</option>${options.map(({id, label}) =>
          `<option value="${safe(id)}">${safe(label)}</option>`).join("")}`;
        if (options.some(({id}) => id === selected)) picker.value = selected;
        optionKey = nextKey;
      }
    },
  };
}
