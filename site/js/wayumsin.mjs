const MAX_QUESTION_LENGTH = 600;
const AI_START_TIMEOUT = 10_000;

const brain = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65"
  stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">
  <path d="M12 5.75a3.25 3.25 0 0 0-6.36-.94 3.74 3.74 0 0 0-2.31 4.5 3.89 3.89 0 0 0 .46 6.83 3.55 3.55 0 0 0 3.3 3.64A2.71 2.71 0 0 0 12 18.2V5.75Z"/>
  <path d="M12 5.75a3.25 3.25 0 0 1 6.36-.94 3.74 3.74 0 0 1 2.31 4.5 3.89 3.89 0 0 1-.46 6.83 3.55 3.55 0 0 1-3.3 3.64A2.71 2.71 0 0 1 12 18.2"/>
  <path d="M5.65 4.81a3.7 3.7 0 0 0 1.22 3.25m-3.54 1.25a3.8 3.8 0 0 1 3.16 1.45m-2.7 5.38a3.81 3.81 0 0 0 3.66-2.09m4.55 1a3.05 3.05 0 0 0-2.63-3m9-7.24a3.71 3.71 0 0 1-1.24 3.25m3.54 1.25a3.8 3.8 0 0 0-3.16 1.45m2.7 5.38a3.81 3.81 0 0 1-3.66-2.09M12 15.05a3.05 3.05 0 0 1 2.63-3"/>
</svg>`;

const suggestions = [
  ["Top model picks", "What are today’s best bets?"],
  ["Team or player stats", "Who leads in scoring this season?"],
  ["Model results", "How is the model performing?"],
];

function sourceLink(source) {
  if (typeof source?.href !== "string" || !source.href.trim()) return null;
  try {
    const base = new URL(".", document.baseURI);
    const url = new URL(source.href, document.baseURI);
    const sameSite = url.origin === base.origin && url.pathname.startsWith(base.pathname);
    if (url.username || url.password || (!sameSite && url.protocol !== "https:")) return null;
    const link = document.createElement("a");
    link.href = url.href;
    link.textContent = typeof source.label === "string" && source.label.trim() ? source.label : "View source";
    const inPage = url.origin === location.origin && url.pathname === location.pathname && url.hash.startsWith("#/");
    if (!inPage) {
      link.target = "_blank";
      link.rel = "noopener noreferrer";
    }
    return {link, inPage};
  } catch {
    return null;
  }
}

export function mountWayumsin({getContext, answer, createAI}) {
  const trigger = document.createElement("button");
  trigger.className = "wayumsin-trigger";
  trigger.type = "button";
  trigger.setAttribute("aria-label", "Ask Wayumsin");
  trigger.setAttribute("aria-haspopup", "dialog");
  trigger.setAttribute("aria-controls", "wayumsin-dialog");
  trigger.setAttribute("aria-expanded", "false");
  trigger.title = "Ask Wayumsin";
  trigger.innerHTML = brain;

  const dialog = document.createElement("dialog");
  dialog.id = "wayumsin-dialog";
  dialog.className = "wayumsin-dialog";
  dialog.setAttribute("aria-labelledby", "wayumsin-title");
  dialog.innerHTML = `<div class="wayumsin-panel">
    <header class="wayumsin-header">
      <span class="wayumsin-avatar">${brain}</span>
      <div class="wayumsin-heading">
        <h2 id="wayumsin-title">Wayumsin</h2>
        <p class="wayumsin-scope" data-wayumsin-scope></p>
      </div>
      <button type="button" class="wayumsin-close" aria-label="Close Wayumsin">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"
          stroke-linecap="round" aria-hidden="true"><path d="m6 6 12 12m0-12L6 18"/></svg>
      </button>
    </header>
    <div class="wayumsin-transcript" role="log" aria-label="Conversation with Wayumsin" aria-relevant="additions" tabindex="0"></div>
    <div class="wayumsin-composer">
      <div class="wayumsin-suggestions" aria-label="Suggested questions" role="group"></div>
      <div class="wayumsin-status" role="status" aria-live="polite"></div>
      <form class="wayumsin-form">
        <label class="sr-only" for="wayumsin-question">Your question</label>
        <textarea id="wayumsin-question" name="question" rows="2" maxlength="${MAX_QUESTION_LENGTH}"
          placeholder="Ask about a team, player, or game…" autofocus></textarea>
        <button type="submit" class="wayumsin-send">Send</button>
      </form>
      <div class="wayumsin-ai">
        <p class="wayumsin-ai-note" aria-live="polite">Uses published Mental Models data.</p>
        <button type="button" class="wayumsin-ai-enable" hidden>Enable browser AI</button>
      </div>
    </div>
  </div>`;

  const scope = dialog.querySelector("[data-wayumsin-scope]");
  const close = dialog.querySelector(".wayumsin-close");
  const transcript = dialog.querySelector(".wayumsin-transcript");
  const suggested = dialog.querySelector(".wayumsin-suggestions");
  const status = dialog.querySelector(".wayumsin-status");
  const input = dialog.querySelector("textarea");
  const form = dialog.querySelector(".wayumsin-form");
  const send = dialog.querySelector(".wayumsin-send");
  const aiNote = dialog.querySelector(".wayumsin-ai-note");
  const enableAI = dialog.querySelector(".wayumsin-ai-enable");
  const ai = createAI?.();
  let previous = null;
  let busy = false;
  let opener = null;
  let availability = null;

  function addMessage(label, text, sources = [], kind = "site") {
    const message = document.createElement("article");
    message.className = `wayumsin-message wayumsin-message--${kind}`;
    const author = document.createElement("p");
    author.className = "wayumsin-message-label";
    author.textContent = label;
    const body = document.createElement("p");
    body.className = "wayumsin-message-text";
    body.textContent = text;
    message.append(author, body);

    const links = document.createElement("ul");
    links.className = "wayumsin-sources";
    links.setAttribute("aria-label", "Sources");
    for (const source of Array.isArray(sources) ? sources.slice(0, 6) : []) {
      const valid = sourceLink(source);
      if (!valid) continue;
      const item = document.createElement("li");
      if (valid.inPage) valid.link.addEventListener("click", () => dialog.close());
      item.append(valid.link);
      links.append(item);
    }
    if (links.childElementCount) message.append(links);
    transcript.append(message);
    transcript.scrollTop = transcript.scrollHeight;
  }

  function updateForm() {
    send.disabled = busy || !input.value.trim();
    for (const button of suggested.querySelectorAll("button")) button.disabled = busy;
  }

  async function submit(value = input.value) {
    const question = value.trim().slice(0, MAX_QUESTION_LENGTH);
    if (busy || !question) return;
    busy = true;
    input.value = "";
    updateForm();
    input.focus({preventScroll: true});
    status.textContent = "Checking Mental Models data…";
    addMessage("You", question, [], "user");
    const prior = previous;
    try {
      const context = getContext();
      scope.textContent = context.sport ? `${context.sport} questions` : "All sports";
      let result = await answer(question, context, {previous: prior});
      let response = null;
      if (!result.matched && ai && !ai.enabled) {
        status.textContent = "Checking browser AI…";
        await availability;
      }
      if (!result.matched && ai?.enabled) {
        status.textContent = "Checking the wording with browser AI…";
        try {
          const interpretation = await ai.interpret(question, context, prior);
          const dataIntent = interpretation && !["concept", "unknown"].includes(interpretation.intent);
          if (dataIntent) {
            result = await answer(question, context, {previous: prior, interpretation});
          } else {
            response = await ai.reply(question, {...context, siteAnswer: result}, prior);
          }
        } catch {
          aiNote.textContent = "Browser AI could not finish that reply. Site answers are still available.";
        }
      }
      if (result.matched && result.facts) previous = {...result, question};
      if (typeof response === "string" && response.trim()) {
        addMessage("Wayumsin · Browser AI", response.trim(), [], "ai");
      } else {
        addMessage("Wayumsin · Site data", result.text, result.links);
      }
    } catch {
      addMessage("Wayumsin", "I couldn’t load an answer right now. Try again in a moment.");
    } finally {
      busy = false;
      status.textContent = "";
      updateForm();
    }
  }

  for (const [label, question] of suggestions) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = label;
    button.addEventListener("click", () => { void submit(question); });
    suggested.append(button);
  }

  function checkAI() {
    if (!ai || availability) return;
    availability = Promise.resolve().then(() => ai.availability()).then((state) => {
      if (state === "available") return startAI(true);
      if (state === "downloadable" || state === "downloading") {
        enableAI.hidden = false;
        aiNote.textContent = "Enable browser AI to set up the model on this device.";
      } else {
        aiNote.textContent = "Browser AI is unavailable here. Site answers are ready to use.";
      }
    }).catch(() => { aiNote.textContent = "Browser AI is unavailable here. Site answers are ready to use."; });
  }

  async function startAI(automatic) {
    enableAI.disabled = true;
    aiNote.textContent = "Preparing browser AI…";
    const controller = automatic ? new AbortController() : null;
    const timer = controller && setTimeout(() => controller.abort(), AI_START_TIMEOUT);
    try {
      await ai.enable((progress) => {
        if (typeof progress === "number" && Number.isFinite(progress)) {
          aiNote.textContent = `Downloading browser AI… ${Math.round(Math.min(1, Math.max(0, progress)) * 100)}%`;
        }
      }, {signal: controller?.signal});
      if (!ai.enabled) throw new Error("Browser AI unavailable");
      aiNote.textContent = "Browser AI enabled. It runs on this device.";
      enableAI.hidden = true;
    } catch {
      aiNote.textContent = "Browser AI could not start. Site answers are still available.";
      enableAI.textContent = "Retry browser AI";
      enableAI.hidden = false;
      enableAI.disabled = false;
    } finally {
      clearTimeout(timer);
    }
  }

  enableAI.addEventListener("click", () => { void startAI(false); });

  function open({question} = {}) {
    if (!dialog.open) {
      opener = document.activeElement;
      dialog.showModal();
      trigger.setAttribute("aria-expanded", "true");
    }
    const context = getContext();
    scope.textContent = context.sport ? `${context.sport} questions` : "All sports";
    if (typeof question === "string") input.value = question.slice(0, MAX_QUESTION_LENGTH);
    updateForm();
    input.focus({preventScroll: true});
    transcript.scrollTop = transcript.scrollHeight;
    checkAI();
  }

  form.addEventListener("submit", (event) => { event.preventDefault(); void submit(); });
  input.addEventListener("input", updateForm);
  input.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
    event.preventDefault();
    void submit();
  });
  trigger.addEventListener("click", () => open());
  close.addEventListener("click", () => dialog.close());
  dialog.addEventListener("close", () => {
    trigger.setAttribute("aria-expanded", "false");
    (opener?.isConnected ? opener : trigger).focus({preventScroll: true});
  });

  addMessage("Wayumsin", "Ask me about team or player stats, upcoming matchups, model picks, or past results.");
  updateForm();
  document.querySelector(".header-meta").append(trigger);
  document.body.append(dialog);
  return {open};
}
