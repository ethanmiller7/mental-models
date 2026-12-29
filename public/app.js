/**
 * public/app.js - Mental Models V3 Client (Zero-API + Visuals Studio + Self-Learning Lab)
 */

const state = {
  tab: "board",
  theta: 0.11,
  sportFilter: "ALL",
  matchupSportFilter: "ALL",
  catFilter: "ALL",
  subcatFilter: "ALL",
  sideFilter: "ALL",
  sortBy: "EDGE",
  matchupSubcatFilter: "ALL",
  matchupSortBy: "TIME",
  tierFilter: "ALL",
  showPass: false,
  search: "",
  visMode: "EXPLORER",
  selectedSigKey: "",
  simAskOverride: null,
  whatIfActive: false,
  showMath: false,
  selectedGen: null,
  labBreakdownSport: "NBA",
  labGenSport: "NBA",
  labSubcatSort: "DEFAULT",
  labLedgerSport: "ALL",
  labLedgerCat: "ALL",
  labLedgerSubcat: "ALL",
  labLedgerRes: "ALL",
  labLedgerSort: "NEWEST",
  expandedGames: new Set(),
  board: null,
  record: null
};

const $ = (s) => document.querySelector(s);
const $$ = (s) => Array.from(document.querySelectorAll(s));
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;" }[c]));

const fmtPct = (v, d = 1) => (v == null || !isFinite(Number(v))) ? "-" : `${(Number(v) * 100).toFixed(d)}%`;
const fmtSignedPct = (v, d = 1) => {
  if (v == null || !isFinite(Number(v))) return "-";
  const n = Number(v) * 100;
  return `${n >= 0 ? "+" : ""}${n.toFixed(d)}%`;
};

function effectiveCost(ask, theta) {
  const p = Number(ask);
  if (!isFinite(p) || p <= 0 || p >= 1) return NaN;
  return p + (Number(theta) * p * (1 - p));
}

function calcEdge(modelProb, ask, theta) {
  const c = effectiveCost(ask, theta);
  if (!isFinite(Number(modelProb)) || !isFinite(c)) return -9;
  return Number(modelProb) - c;
}

function calcExpectedRoi(modelProb, ask, theta) {
  const c = effectiveCost(ask, theta);
  if (!isFinite(Number(modelProb)) || !isFinite(c) || c <= 0) return null;
  return (Number(modelProb) / c) - 1;
}

function calcMaxBuy(modelProb, theta, minEdge = null) {
  const mp = Number(modelProb);
  const req = minEdge != null ? Number(minEdge) : (mp < 0.50 ? 0.025 : 0.015);
  const target = mp - req;
  if (!isFinite(target) || target <= 0.01) return 0.01;
  if (target >= 0.98) return 0.98;
  const th = Number(theta);
  if (th <= 0) return target;
  const b = 1 + th;
  const disc = (b * b) - (4 * th * target);
  if (disc < 0) return 0.01;
  return Math.max(0.01, Math.min(0.98, (b - Math.sqrt(disc)) / (2 * th)));
}

function classifyTier(edge, minEdge = 0.015) {
  if (!isFinite(edge) || edge < minEdge) return { tier: "PASS", rank: 5, cls: "tp-pass", cardCls: "" };
  if (edge >= 0.095) return { tier: "ABSOLUTELY MENTAL", rank: 1, cls: "tp-abs", cardCls: "is-abs" };
  if (edge >= 0.060) return { tier: "MENTAL", rank: 2, cls: "tp-mental", cardCls: "is-mental" };
  if (edge >= 0.035) return { tier: "REASONABLE EDGE", rank: 3, cls: "tp-reas", cardCls: "is-reas" };
  return { tier: "SMALL EDGE", rank: 4, cls: "tp-small", cardCls: "" };
}

function classifyFull(modelProb, ask, theta) {
  const mp = Number(modelProb);
  const hasAsk = ask != null && isFinite(Number(ask)) && Number(ask) > 0.01 && Number(ask) < 0.99;
  const edge = hasAsk ? calcEdge(mp, ask, theta) : -9;
  const roi = hasAsk ? calcExpectedRoi(mp, ask, theta) : null;

  if (!hasAsk) {
    return { edge: -9, roi: null, playable: false, tier: "PASS", rank: 5, cls: "tp-pass", cardCls: "",
      category: mp >= 0.55 ? "LIKELY_WINNER_NO_ASK" : "NO_ASK",
      catLabel: mp >= 0.55 ? "MODEL FAVORITE · NO ASK" : "AWAITING MARKET", catCls: "cb-flip" };
  }
  if (mp >= 0.50 && edge >= 0.015) {
    const t = classifyTier(edge, 0.015);
    return { edge, roi, playable: true, ...t, category: "FAVORITE_EDGE", catLabel: "FAVORITE EDGE", catCls: "cb-fav" };
  }
  if (mp >= 0.22 && mp < 0.50 && edge >= 0.025) {
    const t = classifyTier(edge, 0.025);
    return { edge, roi, playable: true, ...t, category: "UNDERDOG_VALUE", catLabel: "UNDERDOG VALUE", catCls: "cb-dog" };
  }
  if (mp < 0.22 && edge >= 0.015) {
    return { edge, roi, playable: false, tier: "PASS", rank: 5, cls: "tp-pass", cardCls: "",
      category: "LONGSHOT_WATCH", catLabel: "LONGSHOT · WATCH", catCls: "cb-long" };
  }
  if (mp >= 0.55) {
    return { edge, roi, playable: false, tier: "PASS", rank: 5, cls: "tp-pass", cardCls: "",
      category: "LIKELY_WINNER_OVERPRICED", catLabel: "LIKELY WINNER · OVERPRICED", catCls: "cb-over" };
  }
  if (mp >= 0.45) {
    return { edge, roi, playable: false, tier: "PASS", rank: 5, cls: "tp-pass", cardCls: "",
      category: "COIN_FLIP_PASS", catLabel: "COIN FLIP · PASS", catCls: "cb-flip" };
  }
  return { edge, roi, playable: false, tier: "PASS", rank: 5, cls: "tp-pass", cardCls: "",
    category: "PASS_NO_EDGE", catLabel: "PASS · NO EDGE", catCls: "cb-flip" };
}

function enrichSignal(s) {
  const c = classifyFull(s.modelProb, s.pmAsk, state.theta);
  return {
    ...s,
    liveEdge: c.edge,
    liveRoi: c.roi,
    livePlayable: c.playable,
    liveTier: c.tier,
    liveRank: c.rank,
    tierCls: c.cls,
    cardCls: c.cardCls,
    liveCategory: c.category,
    liveCatLabel: c.catLabel,
    liveCatCls: c.catCls
  };
}

function toast(msg, type = "ok") {
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = msg;
  $("#toastStack").appendChild(el);
  setTimeout(() => el.remove(), 3400);
}

function isClientPreGame(startMs, status = "pre") {
  if (String(status || "pre").toLowerCase() !== "pre") return false;
  const sm = Number(startMs || 0);
  if (sm > 0 && Date.now() >= sm) return false;
  return true;
}

function getPreGameSlate() {
  const b = state.board;
  if (!b) return { matchups: [], signals: [], shocks: [] };
  const matchups = (b.matchups || []).filter((g) => isClientPreGame(g.startMs, g.status));
  const preKeys = new Set(matchups.map((g) => g.gameKey));
  const signals = (b.signals || []).filter((s) => !s.isStarted && isClientPreGame(s.startMs, "pre") && preKeys.has(s.gameKey));
  const shocks = (b.shocks || []).filter((sh) => preKeys.has(sh.gameKey));
  return { matchups, signals, shocks };
}

const SUBCAT_ORDER = ["ML", "Spread", "Total", "PTS", "REB", "AST", "3PM", "PRA", "DD", "TD", "SOG", "Goals", "Assists", "Points", "Saves", "Pass Yds", "Rush Yds", "Rec Yds", "Receptions", "Anytime TD"];

function getSignalSubcat(s) {
  if (!s) return "";
  return s.marketCat === "PROP" ? String(s.statType || s.marketType || "") : String(s.marketType || "ML");
}

function subcatRank(sub) {
  const i = SUBCAT_ORDER.indexOf(sub);
  return i >= 0 ? i : 99;
}

function buildSubcatSelectOptions(selectEl, sportFilter, catFilter, currentVal) {
  if (!selectEl) return "ALL";
  const sports = state.board?.sports || [];
  const relevant = sportFilter === "ALL"
    ? sports.filter((s) => s.active)
    : sports.filter((s) => s.id === sportFilter);

  const lineSet = new Set();
  const propSet = new Set();
  for (const sp of relevant) {
    for (const ln of (sp.subcats?.lines || ["ML", "Spread", "Total"])) lineSet.add(ln);
    for (const pr of (sp.subcats?.props || [])) propSet.add(pr);
  }
  if (!lineSet.size) ["ML", "Spread", "Total"].forEach((x) => lineSet.add(x));

  const showLines = catFilter !== "PROP";
  const showProps = catFilter !== "GAME_LINE" && propSet.size > 0;
  const validVals = new Set(["ALL"]);

  let html = `<option value="ALL">All Lines &amp; Props</option>`;
  if (showLines) {
    const arr = Array.from(lineSet).sort((a, b) => subcatRank(a) - subcatRank(b));
    arr.forEach((x) => validVals.add(x));
    html += `<optgroup label="Game Lines">${arr.map((x) => `<option value="${esc(x)}">${esc(x)}</option>`).join("")}</optgroup>`;
  }
  if (showProps) {
    const arr = Array.from(propSet).sort((a, b) => subcatRank(a) - subcatRank(b));
    arr.forEach((x) => validVals.add(x));
    html += `<optgroup label="Player Props">${arr.map((x) => `<option value="${esc(x)}">${esc(x)}</option>`).join("")}</optgroup>`;
  }

  const nextVal = validVals.has(currentVal) ? currentVal : "ALL";
  selectEl.innerHTML = html;
  selectEl.value = nextVal;
  return nextVal;
}

function getProjScoreDisplay(obj) {
  if (!obj) return "";
  if (obj.projScore && obj.projScore.display) return obj.projScore.display;
  if (obj.meta?.projScore?.display) return obj.meta.projScore.display;
  if (obj.meta?.projAwayScore != null && obj.meta?.projHomeScore != null) {
    return `Proj ${obj.awayAbbr || "AWY"} ${obj.meta.projAwayScore} – ${obj.homeAbbr || "HME"} ${obj.meta.projHomeScore}`;
  }
  return "";
}

function sportColor(sportId) {
  const sp = (state.board?.sports || []).find((x) => x.id === sportId);
  return sp?.color || "#F97316";
}

function renderLockPill(s) {
  if (!s || s.isStarted) return "";
  let st = s.lockState || "";
  let lbl = s.lockLabel || st;
  let det = s.lockDetail || "";

  // If user lowered fee tier locally so a PASS play became playable, show fee-tier watch status
  if ((!st || st === "PASS") && s.liveTier && s.liveTier !== "PASS" && s.pmAsk != null) {
    const pol = state.board?.lockPolicies?.[s.sport];
    st = "WATCHING";
    lbl = pol ? `TIER ${state.theta} · LOCKS T-${pol.windowOpenMin}m` : "WATCHING";
    det = "Actionable at your selected fee tier (public record locks on App 0.11 baseline)";
  }
  if (!st || st === "PASS" || st === "NO_PRICE" || st === "STARTED") return "";
  const cls = st === "LOCKED" ? "lp-locked"
    : (st === "CONFIRMING" ? "lp-confirm"
    : ((st === "WIDE_BOOK" || st === "UNVERIFIED_BOOK") ? "lp-warn" : "lp-watch"));
  return `<span class="lock-pill ${cls}" title="${esc(det)}">${esc(lbl)}</span>`;
}

function logoHtml(url, name) {
  const init = String(name || "MM").split(/\s+/).map((w) => w[0]).join("").slice(0, 3).toUpperCase();
  if (url && /^https:\/\//i.test(url)) {
    return `<img src="${esc(url)}" alt="${esc(name)}" loading="lazy" referrerpolicy="no-referrer" onerror="this.replaceWith(document.createTextNode('${esc(init)}'))" />`;
  }
  return esc(init);
}

/* ==================== NAVIGATION ==================== */

const TAB_TITLES = {
  board: "Today's Board",
  matchups: "All Matchups Today",
  visuals: "Visuals Studio",
  shocks: "Injury & Scratch Shocks",
  lab: "Public Record & Self-Learning Lab"
};

function switchTab(tab) {
  state.tab = tab;
  $("#pageTitle").textContent = TAB_TITLES[tab] || "Mental Models";
  $$(".rail-btn, .dock-btn").forEach((b) => {
    const active = b.dataset.tab === tab;
    b.classList.toggle("active", active);
    b.setAttribute("aria-selected", String(active));
  });
  $$(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${tab}`));
  if (tab === "visuals") renderVisuals();
}

function openSignalInVisuals(sigKey) {
  state.selectedSigKey = sigKey;
  state.simAskOverride = null;
  state.whatIfActive = false;
  state.visMode = "EXPLORER";
  $$("#visModeCtrl .seg").forEach((b) => b.classList.toggle("active", b.dataset.vmode === "EXPLORER"));
  switchTab("visuals");
}

/* ==================== DATA LOADING ==================== */

async function loadAllData() {
  try {
    const [bResp, rResp] = await Promise.all([
      fetch("/api/board"),
      fetch(`/api/record?theta=${encodeURIComponent(state.theta)}`)
    ]);
    if (bResp.ok) state.board = await bResp.json();
    if (rResp.ok) state.record = await rResp.json();
    renderAll();
    let tries = 0;
    while (state.board?.missingSports && state.board.missingSports.length > 0 && tries < 6) {
      tries++;
      const bNext = await fetch("/api/board");
      if (!bNext.ok) break;
      state.board = await bNext.json();
      renderAll();
    }
  } catch (err) {
    toast("Failed to reach Worker API", "err");
  }
}

function renderAll() {
  renderChrome();
  renderSportPills();
  renderBoard();
  renderMatchups();
  renderVisuals();
  renderShocks();
  renderLab();
}

function renderChrome() {
  const b = state.board;
  if (!b) return;
  $("#genBadge").textContent = `GEN ${b.activeGeneration || 1} · ZERO-API`;
  $("#slateDatePill").textContent = `${b.dateIso || "Today"} · ${b.pmSummary || "Public Gateway"}`;
  $("#syncStamp").textContent = b.pTime ? `${b.pTime} CST` : "LIVE";
  $("#liveDot").classList.toggle("idle", !b.ready);
  $("#maintBanner").classList.toggle("hidden", !b.maintenance);

  const slate = getPreGameSlate();
  const preSignals = slate.signals.map(enrichSignal);
  const edges = preSignals.filter((s) => s.livePlayable);
  $("#navCountBoard").textContent = String(edges.length);
  $("#navCountMatchups").textContent = String(slate.matchups.length);
  $("#navCountShocks").textContent = String(slate.shocks.length);
}

function renderSportPills() {
  const sports = state.board?.sports || [];
  const makePills = (activeVal) => [
    `<button class="sp-pill ${activeVal === "ALL" ? "active" : ""}" data-sport="ALL">All Sports</button>`,
    ...sports.map((sp) => `
      <button class="sp-pill ${activeVal === sp.id ? "active" : ""} ${sp.active ? "" : "soon"}" data-sport="${esc(sp.id)}" title="${esc(sp.modelDesc)}">
        <span class="sp-dot" style="background:${esc(sp.color)}"></span>${esc(sp.name)}${sp.active ? "" : " · Next"}
      </button>
    `)
  ].join("");

  $("#boardSportPills").innerHTML = makePills(state.sportFilter);
  $("#matchupSportPills").innerHTML = makePills(state.matchupSportFilter);

  $$("#boardSportPills .sp-pill").forEach((btn) => btn.addEventListener("click", () => {
    state.sportFilter = btn.dataset.sport;
    renderSportPills();
    renderBoard();
  }));
  $$("#matchupSportPills .sp-pill").forEach((btn) => btn.addEventListener("click", () => {
    state.matchupSportFilter = btn.dataset.sport;
    renderSportPills();
    renderMatchups();
  }));
}

/* ==================== TAB 1: BOARD ==================== */

function renderBoard() {
  const b = state.board;
  if (!b) return;
  const slate = getPreGameSlate();
  const allPre = slate.signals.map(enrichSignal);
  const actionable = allPre.filter((s) => s.livePlayable);

  const cMental = actionable.filter((s) => s.liveTier === "ABSOLUTELY MENTAL" || s.liveTier === "MENTAL").length;
  const cReas = actionable.filter((s) => s.liveTier === "REASONABLE EDGE").length;
  const cSmall = actionable.filter((s) => s.liveTier === "SMALL EDGE").length;

  $("#kpiEdgeTotal").textContent = String(actionable.length);
  $("#kpiEdgeBreakdown").textContent = `${cMental} Mental+ · ${cReas} Reasonable · ${cSmall} Small`;
  $("#kpiGamesToday").textContent = String(slate.matchups.length);
  $("#kpiGamesMeta").textContent = "Pre-game only · Live & final hidden";
  $("#kpiShockCount").textContent = String(slate.shocks.length);

  if (state.record) {
    $("#kpiPublicRec").textContent = `${state.record.wins}-${state.record.losses}`;
    $("#kpiPublicSub").textContent = `Gen ${b.activeGeneration || 1} · ${state.record.pending} pending`;
  }

  state.subcatFilter = buildSubcatSelectOptions($("#boardSubcatSelect"), state.sportFilter, state.catFilter, state.subcatFilter);

  const q = state.search.trim().toLowerCase();
  const list = allPre
    .filter((s) => {
      if (state.sportFilter !== "ALL" && s.sport !== state.sportFilter) return false;
      if (state.catFilter !== "ALL" && s.marketCat !== state.catFilter) return false;
      if (state.subcatFilter !== "ALL" && getSignalSubcat(s) !== state.subcatFilter) return false;
      if (state.sideFilter !== "ALL" && s.liveCategory !== state.sideFilter) return false;
      if (state.tierFilter !== "ALL") {
        if (s.liveTier !== state.tierFilter) return false;
      } else if (!state.showPass && !s.livePlayable) {
        return false;
      }
      if (q && !`${s.matchup} ${s.pickLabel} ${s.playerName} ${s.shockTag} ${s.liveCatLabel} ${getSignalSubcat(s)}`.toLowerCase().includes(q)) return false;
      return true;
    })
    .sort((a, b) => {
      if (state.sortBy === "ROI") return (b.liveRoi ?? -99) - (a.liveRoi ?? -99);
      if (state.sortBy === "WIN_PROB") return (b.modelProb || 0) - (a.modelProb || 0);
      if (state.sortBy === "ASK_LOW") return (a.pmAsk ?? 9) - (b.pmAsk ?? 9);
      if (state.sortBy === "TIME") return (a.startMs || 9e15) - (b.startMs || 9e15) || (b.liveEdge - a.liveEdge);
      if (state.sortBy === "SPORT") return a.sport.localeCompare(b.sport) || (b.liveEdge - a.liveEdge);
      if (state.sortBy === "SUBCAT") {
        const ra = subcatRank(getSignalSubcat(a)), rb = subcatRank(getSignalSubcat(b));
        return ra !== rb ? ra - rb : (b.liveEdge - a.liveEdge);
      }
      return (a.liveRank !== b.liveRank ? a.liveRank - b.liveRank : b.liveEdge - a.liveEdge);
    });

  const box = $("#boardCards");
  if (!list.length) {
    box.innerHTML = `<div class="empty-card">
      <strong style="color:var(--text);display:block;margin-bottom:6px;">No edges clear the current Polymarket US fee tier right now</strong>
      Toggle <strong>Include Pass</strong> above or open the <strong>Matchups</strong> tab to inspect every scheduled game and live model price.
    </div>`;
    return;
  }

  box.innerHTML = list.map((s) => {
    const hasAsk = s.pmAsk != null && isFinite(s.pmAsk);
    const maxBuy = calcMaxBuy(s.modelProb, state.theta);
    const pillText = s.livePlayable ? s.liveTier : s.liveCatLabel;
    const pillCls = s.livePlayable ? s.tierCls : "tp-pass";
    return `<article class="sig-card ${s.cardCls}">
      <div class="card-head">
        <div class="card-tags">
          <span class="league-chip"><span class="sp-dot" style="background:${esc(sportColor(s.sport))}"></span>${esc(s.sport)}</span>
          <span class="cat-chip ${s.marketCat === "PROP" ? "prop" : ""}">${esc(s.marketCat === "PROP" ? `PROP · ${s.statType}` : s.marketType)}</span>
          <span class="cat-badge ${s.liveCatCls}">${esc(s.liveCatLabel)}</span>
        </div>
        <span class="time-chip">${esc(s.timeStr)}</span>
      </div>

      <div class="matchup-bar">
        <div class="t-side ${s.side === "away" ? "backed" : ""}">
          <div class="logo-box">${logoHtml(s.awayLogo, s.awayTeam)}</div>
          <div style="min-width:0"><div class="t-name">${esc(s.awayTeam)}</div><div class="t-role">Away</div></div>
        </div>
        <span class="at-sep">@</span>
        <div class="t-side home ${s.side === "home" ? "backed" : ""}">
          <div class="logo-box">${logoHtml(s.homeLogo, s.homeTeam)}</div>
          <div style="min-width:0"><div class="t-name">${esc(s.homeTeam)}</div><div class="t-role">Home</div></div>
        </div>
      </div>

      <div class="pick-row">
        <div>
          <div class="pick-title">${esc(s.pickLabel)}</div>
          ${s.marketCat === "GAME_LINE" && getProjScoreDisplay(s) ? `<span class="card-proj-pill" style="display:inline-block;margin-top:5px;">${esc(getProjScoreDisplay(s))}</span>` : ""}
        </div>
        <span class="tier-pill ${pillCls}">${esc(pillText)}</span>
      </div>

      <div class="nums-4">
        <div class="num-cell">
          <span class="num-lbl">Model Win %</span>
          <span class="num-val mono">${fmtPct(s.modelProb, 1)}</span>
        </div>
        <div class="num-cell">
          <span class="num-lbl">PM-US Ask</span>
          <span class="num-val mono" style="color:var(--cyan)">${hasAsk ? fmtPct(s.pmAsk, 1) : "Open Soon"}</span>
        </div>
        <div class="num-cell">
          <span class="num-lbl">Net Edge</span>
          <span class="num-val mono ${hasAsk && s.liveEdge > 0 ? "pos" : "muted"}">${hasAsk ? fmtSignedPct(s.liveEdge, 1) : "-"}</span>
        </div>
        <div class="num-cell">
          <span class="num-lbl">Est. ROI</span>
          <span class="num-val mono ${hasAsk && s.liveRoi > 0 ? "pos" : "muted"}">${hasAsk && s.liveRoi != null ? fmtSignedPct(s.liveRoi, 1) : "-"}</span>
        </div>
      </div>

      <div class="card-foot">
        <span class="mono muted" style="font-size:12px;">Max Buy ≤ ${fmtPct(maxBuy, 1)}</span>
        ${renderLockPill(s)}
        ${s.shockTag ? `<span class="shock-pill">⚡ ${esc(s.shockTag)}</span>` : ""}
        <button class="inspect-btn" data-inspect="${esc(s.sigKey)}">Inspect in Visuals →</button>
      </div>
    </article>`;
  }).join("");

  box.querySelectorAll("[data-inspect]").forEach((btn) =>
    btn.addEventListener("click", () => openSignalInVisuals(btn.dataset.inspect))
  );
}

/* ==================== TAB 2: MATCHUPS (EVERY GAME TODAY) ==================== */

function renderMatchups() {
  const b = state.board;
  if (!b) return;
  state.matchupSubcatFilter = buildSubcatSelectOptions($("#matchupSubcatSelect"), state.matchupSportFilter, "ALL", state.matchupSubcatFilter);
  const slate = getPreGameSlate();
  const sigByGame = new Map();
  for (const raw of slate.signals) {
    const s = enrichSignal(raw);
    if (state.matchupSubcatFilter !== "ALL" && getSignalSubcat(s) !== state.matchupSubcatFilter) continue;
    if (!sigByGame.has(s.gameKey)) sigByGame.set(s.gameKey, []);
    sigByGame.get(s.gameKey).push(s);
  }
  const games = slate.matchups
    .filter((g) => state.matchupSportFilter === "ALL" || g.sport === state.matchupSportFilter)
    .filter((g) => state.matchupSubcatFilter === "ALL" || (sigByGame.get(g.gameKey) || []).length > 0)
    .sort((a, b) => {
      if (state.matchupSortBy === "SPORT") return a.sport.localeCompare(b.sport) || ((a.startMs || 0) - (b.startMs || 0));
      if (state.matchupSortBy === "CLOSEST") return Math.abs(a.meta?.projHomeMargin ?? 99) - Math.abs(b.meta?.projHomeMargin ?? 99);
      if (state.matchupSortBy === "TOTAL_HI") return (b.meta?.projTotal ?? 0) - (a.meta?.projTotal ?? 0);
      if (state.matchupSortBy === "EDGE") {
        const bestE = (gk) => Math.max(-9, ...(sigByGame.get(gk) || []).map((x) => x.liveEdge));
        return bestE(b.gameKey) - bestE(a.gameKey);
      }
      return (a.startMs || 9e15) - (b.startMs || 9e15);
    });

  const box = $("#matchupsContainer");
  if (!games.length) {
    box.innerHTML = `<div class="empty-card">No upcoming pre-game matchups left today. Live &amp; settled games are hidden — check <strong>Record &amp; Lab</strong> for any verified locked picks.</div>`;
    return;
  }

  box.innerHTML = games.map((g) => {
    const gSigs = (sigByGame.get(g.gameKey) || []).sort((a, b) => (a.liveRank !== b.liveRank ? a.liveRank - b.liveRank : b.liveEdge - a.liveEdge));
    const edges = gSigs.filter((s) => s.liveTier !== "PASS");
    const best = edges[0];
    const open = state.expandedGames.has(g.gameKey);
    const statusLabel = g.status === "post" ? "FINAL" : (g.status === "in" ? "LIVE" : g.timeStr);

    const statusBadge = best
      ? `<span class="tier-pill ${best.tierCls}">${edges.length} EDGE${edges.length > 1 ? "S" : ""} · ${esc(best.liveTier)}</span>`
      : `<span class="tier-pill tp-pass">NO EDGES · PASS</span>`;

    const rowsHtml = gSigs.length
      ? gSigs.map((s) => {
          const hasAsk = s.pmAsk != null && isFinite(s.pmAsk);
          const maxBuy = calcMaxBuy(s.modelProb, state.theta);
          const badgeHtml = s.livePlayable
            ? `<span class="cat-badge ${s.liveCatCls}">${esc(s.liveCatLabel)}</span><span class="tier-pill ${s.tierCls}">${esc(s.liveTier)}</span>`
            : `<span class="cat-badge ${s.liveCatCls}" title="Target buy price ≤ ${fmtPct(maxBuy, 1)}">${esc(s.liveCatLabel)}</span>`;
          return `<div class="gm-row">
            <div class="gm-left">
              <span class="cat-chip ${s.marketCat === "PROP" ? "prop" : ""}">${esc(s.marketCat === "PROP" ? s.statType : s.marketType)}</span>
              <span class="gm-pick">${esc(s.pickLabel)}</span>
              ${renderLockPill(s)}
            </div>
            <div class="gm-nums">
              <span>Model <strong style="color:var(--text)">${fmtPct(s.modelProb, 1)}</strong></span>
              <span>PM-US <strong style="color:var(--cyan)">${hasAsk ? fmtPct(s.pmAsk, 1) : "-"}</strong></span>
              <span class="${hasAsk && s.liveEdge > 0 ? "pos" : "muted"}">${hasAsk ? fmtSignedPct(s.liveEdge, 1) : "No Ask"}</span>
              ${!s.livePlayable && s.liveCategory === "LIKELY_WINNER_OVERPRICED" ? `<span class="muted">Buy ≤ ${fmtPct(maxBuy, 1)}</span>` : ""}
              ${badgeHtml}
              <button class="inspect-btn" data-inspect="${esc(s.sigKey)}">Visuals →</button>
            </div>
          </div>`;
        }).join("")
      : `<div class="muted" style="font-size:13px;">Awaiting Polymarket US market open for this game.</div>`;

    return `<div class="game-card ${best ? "has-edge" : ""}">
      <div class="game-summary" data-game-toggle="${esc(g.gameKey)}">
        <div class="gs-teams">
          <span class="league-chip"><span class="sp-dot" style="background:${esc(sportColor(g.sport))}"></span>${esc(g.sport)}</span>
          <div class="gs-team">
            <div class="logo-box">${logoHtml(g.awayLogo, g.awayTeam)}</div>
            <div>
              <div class="t-name">${esc(g.awayTeam)}</div>
              <div class="gs-rec">${esc(g.awayRecord)}${g.meta?.awayB2b ? " · B2B" : ""}</div>
            </div>
            ${g.awayScore != null && g.status !== "pre" ? `<span class="gs-score">${g.awayScore}</span>` : ""}
          </div>
          <span class="at-sep">@</span>
          <div class="gs-team">
            <div class="logo-box">${logoHtml(g.homeLogo, g.homeTeam)}</div>
            <div>
              <div class="t-name">${esc(g.homeTeam)}</div>
              <div class="gs-rec">${esc(g.homeRecord)}${g.meta?.homeB2b ? " · B2B" : ""}</div>
            </div>
            ${g.homeScore != null && g.status !== "pre" ? `<span class="gs-score">${g.homeScore}</span>` : ""}
          </div>
        </div>

        <div class="gs-right">
          ${getProjScoreDisplay(g) ? `<span class="proj-score-pill">${esc(getProjScoreDisplay(g))}</span>` : ""}
          <span class="time-chip">${esc(statusLabel)}</span>
          ${statusBadge}
          <span class="mono muted" style="font-size:12px;">${open ? "Hide ▴" : "Markets ▾"}</span>
        </div>
      </div>
      <div class="game-drawer ${open ? "" : "hidden"}">${rowsHtml}</div>
    </div>`;
  }).join("");

  box.querySelectorAll("[data-game-toggle]").forEach((el) => {
    el.addEventListener("click", () => {
      const k = el.dataset.gameToggle;
      if (state.expandedGames.has(k)) state.expandedGames.delete(k);
      else state.expandedGames.add(k);
      renderMatchups();
    });
  });
  box.querySelectorAll("[data-inspect]").forEach((btn) =>
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      openSignalInVisuals(btn.dataset.inspect);
    })
  );
}

/* ==================== TAB 3: VISUALS STUDIO ==================== */

function renderVisuals() {
  const slate = getPreGameSlate();
  if (!slate.signals.length) {
    $("#visPickSelect").innerHTML = `<option value="">No upcoming pre-game markets right now</option>`;
    $("#visTitle").textContent = "No pre-game markets available (live & settled games hidden)";
    $("#visPriceNumbers").innerHTML = "";
    $("#visSimChart").innerHTML = `<div class="empty-card">All today's games have tipped off or finished. Check back when tomorrow's pre-game slate opens.</div>`;
    $("#visFactorsList").innerHTML = "";
    return;
  }

  const all = slate.signals.map(enrichSignal).sort((a, b) => (a.liveRank !== b.liveRank ? a.liveRank - b.liveRank : b.liveEdge - a.liveEdge));
  const sel = $("#visPickSelect");
  if (!state.selectedSigKey || !all.some((x) => x.sigKey === state.selectedSigKey)) {
    state.selectedSigKey = all[0].sigKey;
  }

  sel.innerHTML = all.map((s) => {
    const tag = s.pmAsk != null ? `${fmtSignedPct(s.liveEdge, 1)} · ${s.liveTier}` : "Model Only";
    return `<option value="${esc(s.sigKey)}" ${s.sigKey === state.selectedSigKey ? "selected" : ""}>${esc(s.sport)} · ${esc(s.pickLabel)} (${esc(tag)})</option>`;
  }).join("");

  $("#visExplorerPane").classList.toggle("hidden", state.visMode !== "EXPLORER");
  $("#visMapPane").classList.toggle("hidden", state.visMode !== "MAP");

  if (state.visMode === "MAP") {
    renderSlateMap(all);
    return;
  }

  const sig = all.find((x) => x.sigKey === state.selectedSigKey) || all[0];
  const baseAsk = (sig.pmAsk != null && isFinite(sig.pmAsk)) ? sig.pmAsk : Math.max(0.05, Math.min(0.95, sig.modelProb - 0.02));
  const activeAsk = state.simAskOverride != null ? state.simAskOverride : baseAsk;

  let adjProb = sig.modelProb;
  let adjMu = sig.projMu;
  if (state.whatIfActive && sig.whatIf) {
    adjProb = Math.max(0.03, Math.min(0.97, sig.modelProb + Number(sig.whatIf.deltaProb || 0)));
    if (adjMu != null) adjMu = adjMu + Number(sig.whatIf.deltaMargin || 0);
  }

  const effCost = effectiveCost(activeAsk, state.theta);
  const feeOnly = effCost - activeAsk;
  const vCls = classifyFull(adjProb, activeAsk, state.theta);
  const netEdge = vCls.edge;
  const maxBuy = calcMaxBuy(adjProb, state.theta);

  $("#visTitle").textContent = `${sig.pickLabel} · ${sig.matchup}`;
  const psEl = $("#visProjScorePill");
  const psText = getProjScoreDisplay(sig);
  if (psEl) {
    psEl.textContent = psText;
    psEl.classList.toggle("hidden", !psText);
  }
  const tp = $("#visTierPill");
  tp.textContent = vCls.playable ? `${vCls.catLabel} · ${vCls.tier}` : vCls.catLabel;
  tp.className = `tier-pill ${vCls.playable ? vCls.cls : "tp-pass"}`;

  $("#visPriceNumbers").innerHTML = `
    <div class="num-cell"><span class="num-lbl">Model Win %</span><span class="num-val mono">${fmtPct(adjProb, 1)}</span></div>
    <div class="num-cell"><span class="num-lbl">Ask + Fee (${(feeOnly * 100).toFixed(1)}%)</span><span class="num-val mono" style="color:var(--cyan)">${fmtPct(effCost, 1)}</span></div>
    <div class="num-cell"><span class="num-lbl">Net Edge / ROI</span><span class="num-val mono ${vCls.playable ? "pos" : "neg"}">${fmtSignedPct(netEdge, 1)} <span style="font-size:13px;opacity:0.8">(${vCls.roi != null ? fmtSignedPct(vCls.roi, 0) : "-"})</span></span></div>
  `;

  $("#visAskSlider").value = String((activeAsk * 100).toFixed(1));
  $("#visSliderReadout").textContent = fmtPct(activeAsk, 1);
  $("#visMaxBuyLabel").textContent = `Max Buy: ${fmtPct(maxBuy, 1)}`;

  $("#visThermoBar").innerHTML = `
    <div class="thermo-track">
      <div class="thermo-buyzone" style="width:${(maxBuy * 100).toFixed(1)}%"></div>
      <div class="thermo-pin" style="left:${(activeAsk * 100).toFixed(1)}%" title="Simulated Ask"></div>
    </div>
  `;

  $("#visPricePlain").textContent = vCls.playable
    ? `[${vCls.catLabel}] Buying a ${fmtPct(adjProb, 1)} chance for ${fmtPct(effCost, 1)} (including ${(feeOnly * 100).toFixed(1)}% fee) yields ${fmtSignedPct(netEdge, 1)} Net Edge (${fmtSignedPct(vCls.roi, 1)} Est. ROI). Stop buying above ${fmtPct(maxBuy, 1)}.`
    : `[${vCls.catLabel}] At ${fmtPct(activeAsk, 1)}, your fee-adjusted cost is ${fmtPct(effCost, 1)} vs model ${fmtPct(adjProb, 1)}. Wait for the ask to dip to ${fmtPct(maxBuy, 1)} or lower.`;

  renderSimChart(sig, adjMu, adjProb);

  // Factors + What-If
  const hasWhatIf = Boolean(sig.whatIf && sig.whatIf.label);
  $("#visWhatIfWrap").classList.toggle("hidden", !hasWhatIf);
  if (hasWhatIf) {
    $("#visWhatIfLabel").textContent = sig.whatIf.label;
    $("#visWhatIfToggle").checked = state.whatIfActive;
  }

  const facs = Array.isArray(sig.factors) ? sig.factors : [];
  const maxAbs = Math.max(2.5, ...facs.map((f) => Math.abs(Number(f.impactPts || 0))));
  $("#visFactorsList").innerHTML = facs.map((f) => {
    const v = Number(f.impactPts || 0);
    const w = Math.min(100, Math.max(6, (Math.abs(v) / maxAbs) * 100));
    return `<div class="fac-row">
      <div class="fac-top">
        <span><strong style="color:var(--text)">${esc(f.label)}</strong> <span class="muted">· ${esc(f.detail || "")}</span></span>
        <span class="mono ${v >= 0 ? "pos" : "neg"}">${v >= 0 ? "+" : ""}${v.toFixed(2)} pts</span>
      </div>
      <div class="fac-bar-bg"><div class="fac-bar-fill" style="width:${w.toFixed(1)}%;background:${v >= 0 ? "var(--mint)" : "var(--rose)"}"></div></div>
    </div>`;
  }).join("");
}

function renderSimChart(sig, mu, prob) {
  // Clean 2-bar Probability Split SVG for binary Yes/No props (Double-Double / Triple-Double)
  if (sig.distType === "normal_prop" || sig.distType === "elo_tennis") {
    const pHit = Math.max(0.02, Math.min(0.98, Number(prob || 0.5)));
    const pMiss = 1 - pHit;
    const W = 540, H = 190, barY1 = 42, barY2 = 104, barH = 38, padL = 92, maxW = 390;
    const wHit = Math.max(14, pHit * maxW);
    const wMiss = Math.max(14, pMiss * maxW);
    const askPx = (sig.pmAsk != null && isFinite(Number(sig.pmAsk))) ? Number(sig.pmAsk) : null;
    const askX = askPx != null ? (padL + Math.max(0.02, Math.min(0.98, askPx)) * maxW) : null;

    $("#visSimHeadline").textContent = `${fmtPct(pHit, 1)} Chance to Cash (${sig.pickLabel})`;
    $("#visRangeText").textContent = `Binary Outcome · Hit ${fmtPct(pHit, 1)} vs Miss ${fmtPct(pMiss, 1)}`;
    $("#visSimChart").innerHTML = `<svg viewBox="0 0 ${W} ${H}">
      <text x="${padL - 10}" y="${barY1 + 24}" text-anchor="end" fill="#F4F7FB" font-size="12" font-family="IBM Plex Mono">HIT</text>
      <rect x="${padL}" y="${barY1}" width="${wHit.toFixed(1)}" height="${barH}" rx="6" fill="#34D399" opacity="0.9"/>
      <text x="${(padL + wHit + 8).toFixed(1)}" y="${barY1 + 24}" fill="#34D399" font-size="12" font-weight="700" font-family="IBM Plex Mono">${fmtPct(pHit, 1)}</text>

      <text x="${padL - 10}" y="${barY2 + 24}" text-anchor="end" fill="#94A3B8" font-size="12" font-family="IBM Plex Mono">MISS</text>
      <rect x="${padL}" y="${barY2}" width="${wMiss.toFixed(1)}" height="${barH}" rx="6" fill="#253145" opacity="0.85"/>
      <text x="${(padL + wMiss + 8).toFixed(1)}" y="${barY2 + 24}" fill="#94A3B8" font-size="12" font-family="IBM Plex Mono">${fmtPct(pMiss, 1)}</text>

      ${askX != null ? `<line x1="${askX.toFixed(1)}" y1="22" x2="${askX.toFixed(1)}" y2="156" stroke="#FACC15" stroke-width="2" stroke-dasharray="4 3"/>
      <text x="${askX.toFixed(1)}" y="15" text-anchor="middle" fill="#FACC15" font-size="11" font-family="IBM Plex Mono">PM Ask ${fmtPct(askPx, 1)}</text>` : ""}
    </svg>`;
    $("#visMathFormula").classList.toggle("hidden", !state.showMath);
    $("#visMathFormula").textContent = sig.distType === "elo_tennis" ? `Distribution: Surface Elo + Markov Set Model (${sig.shockTag || "ML"}) · P(Win) = ${fmtPct(pHit, 2)} · Fee Curve: C(p) = p + ${state.theta}·p·(1-p)` : `Distribution: Binary Compound Event (${sig.statType}) · P(Hit) = ${fmtPct(pHit, 2)} · Fee Curve: C(p) = p + ${state.theta}·p·(1-p)`;
    return;
  }

  const sigma = Math.max(1.5, Number(sig.projSigma || 11.8));
  const center = isFinite(Number(mu)) ? Number(mu) : 0;
  const line = isFinite(Number(sig.lineVal)) ? Number(sig.lineVal) : 0;
  const isSpreadOrMl = sig.distType === "normal_margin";
  const targetThreshold = isSpreadOrMl ? -line : line;
  const winAbove = isSpreadOrMl ? true : (sig.side !== "under");

  const isDiscreteSkew = (sig.distType === "negbin" || sig.distType === "poisson" || sig.distType === "gamma") && center > 0;
  const bins = 28;
  const lo = isDiscreteSkew ? Math.max(0, center - (2.1 * sigma)) : (center - (2.6 * sigma));
  const hi = isDiscreteSkew ? (center + (3.1 * sigma)) : (center + (2.6 * sigma));
  const step = Math.max(0.15, (hi - lo) / bins);
  const bars = [];
  let maxD = 0;

  for (let i = 0; i < bins; i++) {
    const x = lo + (i + 0.5) * step;
    let d = 0;
    if (isDiscreteSkew && x >= 0) {
      // Smooth Gamma/Negative-Binomial right-skewed density matching mean=center, variance=sigma^2
      const shape = Math.max(1.2, (center * center) / (sigma * sigma));
      const scale = (sigma * sigma) / Math.max(0.25, center);
      const logD = (shape - 1) * Math.log(Math.max(0.05, x)) - (x / scale);
      d = Math.exp(Math.max(-40, Math.min(40, logD - ((shape - 1) * Math.log(Math.max(0.05, center)) - (center / scale)))));
    } else {
      const z = (x - center) / sigma;
      d = Math.exp(-0.5 * z * z);
    }
    if (d > maxD) maxD = d;
    const isHit = winAbove ? (x >= targetThreshold) : (x <= targetThreshold);
    bars.push({ x, d, isHit });
  }

  const W = 540, H = 190, padL = 16, padR = 16, padT = 18, padB = 28;
  const bw = (W - padL - padR) / bins;
  const barSvg = bars.map((b, i) => {
    const h = Math.max(4, (b.d / maxD) * (H - padT - padB));
    const x = padL + i * bw + 1.5;
    const y = H - padB - h;
    return `<rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${Math.max(2, bw - 3).toFixed(1)}" height="${h.toFixed(1)}" rx="3" fill="${b.isHit ? "#34D399" : "#253145"}" opacity="${b.isHit ? "0.9" : "0.75"}"/>`;
  }).join("");

  const threshPct = Math.max(0.03, Math.min(0.97, (targetThreshold - lo) / (hi - lo)));
  const tx = padL + threshPct * (W - padL - padR);
  const low80 = (center - 1.28 * sigma).toFixed(1);
  const high80 = (center + 1.28 * sigma).toFixed(1);

  $("#visSimHeadline").textContent = `${fmtPct(prob, 1)} Chance to Cash (Proj ${center >= 0 && isSpreadOrMl ? "+" : ""}${center.toFixed(1)})`;
  $("#visRangeText").textContent = `80% Likely Range: ${low80} to ${high80}`;

  $("#visSimChart").innerHTML = `<svg viewBox="0 0 ${W} ${H}">
    ${barSvg}
    <line x1="${tx.toFixed(1)}" y1="${padT - 6}" x2="${tx.toFixed(1)}" y2="${H - padB + 4}" stroke="#FACC15" stroke-width="2" stroke-dasharray="4 3"/>
    <text x="${tx.toFixed(1)}" y="11" text-anchor="middle" fill="#FACC15" font-size="11" font-family="IBM Plex Mono">Target ${targetThreshold.toFixed(1)}</text>
    <text x="${padL}" y="${H - 8}" fill="#7C8CA3" font-size="11" font-family="IBM Plex Mono">${lo.toFixed(0)}</text>
    <text x="${(W / 2).toFixed(1)}" y="${H - 8}" text-anchor="middle" fill="#F4F7FB" font-size="11" font-family="IBM Plex Mono">Proj ${center.toFixed(1)}</text>
    <text x="${W - padR}" y="${H - 8}" text-anchor="end" fill="#7C8CA3" font-size="11" font-family="IBM Plex Mono">${hi.toFixed(0)}</text>
  </svg>`;

  $("#visMathFormula").classList.toggle("hidden", !state.showMath);
  $("#visMathFormula").textContent = sig.distType === "poisson"
    ? `Distribution: Poisson(λ = ${center.toFixed(2)}) · Right-Skewed Count Model · Fee Curve: C(p) = p + ${state.theta}·p·(1-p)`
    : (sig.distType === "negbin"
      ? `Distribution: Negative Binomial (μ = ${center.toFixed(2)}, σ = ${sigma.toFixed(2)}) · Right-Skewed Stat Model · Fee Curve: C(p) = p + ${state.theta}·p·(1-p)`
      : (sig.distType === "gamma"
        ? `Distribution: Gamma Yards Model (μ = ${center.toFixed(1)}, σ = ${sigma.toFixed(1)}) · Right-Skewed Yardage · Fee Curve: C(p) = p + ${state.theta}·p·(1-p)`
        : `Distribution: Normal(μ = ${center.toFixed(2)}, σ = ${sigma.toFixed(2)}) · P(Hit) = ${fmtPct(prob, 2)} · Fee Curve: C(p) = p + ${state.theta}·p·(1-p)`));
}

function renderSlateMap(signals) {
  const plotted = signals.filter((s) => s.pmAsk != null && isFinite(s.pmAsk));
  $("#visMapMeta").textContent = `${plotted.length} priced markets plotted`;
  const box = $("#visMapSvg");
  if (!plotted.length) {
    box.innerHTML = `<div class="empty-card">No live Polymarket US asks available to plot yet.</div>`;
    return;
  }

  const W = 760, H = 300, padL = 56, padR = 24, padT = 20, padB = 34;
  const maxE = Math.max(0.12, ...plotted.map((s) => Math.abs(s.liveEdge)));
  const minE = -Math.min(0.08, maxE);
  const sx = (p) => padL + ((Math.max(0.05, Math.min(0.95, p)) - 0.05) / 0.9) * (W - padL - padR);
  const sy = (e) => padT + (1 - ((Math.max(minE, Math.min(maxE, e)) - minE) / (maxE - minE))) * (H - padT - padB);
  const yZero = sy(0);
  const yPlay = sy(0.015);

  const dots = plotted.map((s) => {
    const col = s.liveTier === "ABSOLUTELY MENTAL" ? "#FACC15" : (s.liveTier === "MENTAL" ? "#A78BFA" : (s.liveTier === "REASONABLE EDGE" ? "#34D399" : (s.liveTier === "SMALL EDGE" ? "#38BDF8" : "#64748B")));
    return `<g class="map-dot" data-map-pick="${esc(s.sigKey)}" style="cursor:pointer">
      <circle cx="${sx(s.modelProb).toFixed(1)}" cy="${sy(s.liveEdge).toFixed(1)}" r="${s.liveTier === "PASS" ? 5 : 7.5}" fill="${col}" stroke="#07090D" stroke-width="1.5"/>
      <title>${esc(`${s.pickLabel} · Win ${fmtPct(s.modelProb, 1)} · Edge ${fmtSignedPct(s.liveEdge, 1)} (${s.liveTier})`)}</title>
    </g>`;
  }).join("");

  box.innerHTML = `<svg viewBox="0 0 ${W} ${H}">
    <rect x="${padL}" y="${padT}" width="${W - padL - padR}" height="${Math.max(0, yPlay - padT).toFixed(1)}" fill="rgba(52,211,153,0.06)"/>
    <line x1="${padL}" y1="${yPlay.toFixed(1)}" x2="${W - padR}" y2="${yPlay.toFixed(1)}" stroke="#34D399" stroke-width="1" stroke-dasharray="5 4"/>
    <line x1="${padL}" y1="${yZero.toFixed(1)}" x2="${W - padR}" y2="${yZero.toFixed(1)}" stroke="#28354D" stroke-width="1"/>
    <text x="${padL - 8}" y="${(yPlay + 4).toFixed(1)}" text-anchor="end" fill="#34D399" font-size="11" font-family="IBM Plex Mono">+1.5%</text>
    <text x="${padL - 8}" y="${(yZero + 4).toFixed(1)}" text-anchor="end" fill="#7C8CA3" font-size="11" font-family="IBM Plex Mono">0.0%</text>
    <text x="${(W / 2).toFixed(1)}" y="${H - 8}" text-anchor="middle" fill="#7C8CA3" font-size="11" font-family="IBM Plex Mono">Model Win Probability (5% → 95%)</text>
    ${dots}
  </svg>`;

  box.querySelectorAll("[data-map-pick]").forEach((g) =>
    g.addEventListener("click", () => openSignalInVisuals(g.dataset.mapPick))
  );
}

/* ==================== TAB 4: SHOCKS ==================== */

function renderShocks() {
  const list = getPreGameSlate().shocks;
  const box = $("#shocksContainer");
  if (!list.length) {
    box.innerHTML = `<div class="empty-card">No high-impact pre-game injury or rotation shocks flagged across active sports right now.</div>`;
    return;
  }

  box.innerHTML = list.map((sh) => {
    const sevCls = sh.status === "OUT" ? "tp-abs" : (sh.status === "DOUBTFUL" ? "tp-mental" : "tp-small");
    const tmHtml = (sh.teammates || []).map((t) => `<span class="tm-chip">${esc(t.player)} ${esc(t.boostLabel)}</span>`).join("");
    return `<article class="sig-card ${sh.severity === "HIGH" ? "is-mental" : ""}">
      <div class="card-head">
        <div class="card-tags">
          <span class="league-chip"><span class="sp-dot" style="background:${esc(sportColor(sh.sport))}"></span>${esc(sh.sport)}</span>
          <span class="cat-chip">${esc(sh.team)}</span>
        </div>
        <span class="tier-pill ${sevCls}">${esc(sh.status)}</span>
      </div>

      <div class="pick-row">
        <div class="pick-title">${esc(sh.playerName)} <span class="muted" style="font-size:14px;">${esc(sh.position)}</span></div>
        <span class="mono ${sh.spreadDelta < 0 ? "neg" : "pos"}" style="font-weight:700;">${sh.spreadDelta > 0 ? "+" : ""}${sh.spreadDelta} pts</span>
      </div>

      <p class="plain-note">${esc(sh.summary)}</p>

      ${tmHtml ? `<div><div class="mini-lbl" style="margin-bottom:6px;">EXPECTED TEAMMATE BOOSTS</div><div class="teammate-list">${tmHtml}</div></div>` : ""}

      <div class="card-foot">
        <span class="muted" style="font-size:12.5px;">${esc(sh.matchup)}</span>
        ${sh.linkedSigKey ? `<button class="inspect-btn" data-inspect="${esc(sh.linkedSigKey)}">Inspect Game in Visuals →</button>` : ""}
      </div>
    </article>`;
  }).join("");

  box.querySelectorAll("[data-inspect]").forEach((btn) =>
    btn.addEventListener("click", () => openSignalInVisuals(btn.dataset.inspect))
  );
}

/* ==================== TAB 5: RECORD & SELF-LEARNING LAB ==================== */

function renderLab() {
  const r = state.record;
  if (!r) return;

  $("#labRecord").textContent = `${r.wins}-${r.losses}${r.voids ? `-${r.voids}` : ""}`;
  $("#labWinMeta").textContent = `Win ${r.winPct != null ? fmtPct(r.winPct, 1) : "-"} · Pending: ${r.pending}`;
  $("#labRoi").innerHTML = r.flatRoi != null
    ? `<span class="${r.flatRoi >= 0 ? "pos" : "neg"}">${fmtSignedPct(r.flatRoi, 1)}</span>`
    : "-";
  $("#labRoiSub").textContent = `Net of ${state.theta} Polymarket fee`;
  $("#labClv").innerHTML = r.avgClv != null
    ? `<span class="${r.avgClv >= 0 ? "pos" : "neg"}">${fmtSignedPct(r.avgClv, 2)}</span>`
    : "-";

  if (r.modelBrier != null && r.polyBrier != null && r.settled >= 5) {
    const better = r.modelBrier < r.polyBrier;
    $("#labBrier").innerHTML = `<span class="${better ? "pos" : "neg"}">${r.modelBrier.toFixed(4)}</span>`;
    $("#labBrierSub").textContent = `vs Poly ${r.polyBrier.toFixed(4)} (${better ? "Model sharper" : "Calibrating"})`;
  } else {
    $("#labBrier").textContent = "BUILDING";
    $("#labBrierSub").textContent = `${r.settled} / 5 graded picks needed`;
  }

  // 1) Granular Per-Sport Category & Subcategory Breakdown (strictly separated by sport!)
  const reg = state.board?.sports || [];
  const breakdownMap = r.sportBreakdown || {};
  const sportList = reg.length ? reg : Object.values(breakdownMap).map((x) => ({ id: x.sport, name: x.name, color: "#64748B", active: x.active }));

  if (!breakdownMap[state.labBreakdownSport]) state.labBreakdownSport = "NBA";
  $("#labBreakdownSports").innerHTML = sportList.map((sp) => `
    <button class="sp-pill ${state.labBreakdownSport === sp.id ? "active" : ""} ${sp.active ? "" : "soon"}" data-lab-sport="${esc(sp.id)}">
      <span class="sp-dot" style="background:${esc(sp.color || "#64748B")}"></span>${esc(sp.name)}${sp.active ? "" : " · Soon"}
    </button>
  `).join("");

  $$("#labBreakdownSports [data-lab-sport]").forEach((btn) => btn.addEventListener("click", () => {
    state.labBreakdownSport = btn.dataset.labSport;
    renderLab();
  }));

  const sb = breakdownMap[state.labBreakdownSport];
  const renderCalPill = (cal) => {
    if (!cal) return `<span class="cal-pill cal-learn">LEARN 0/15</span>`;
    const st = cal.status || "LEARNING";
    if (st === "TRUSTED") {
      return `<span class="cal-pill cal-trust" title="Beating PM-US Brier · Anchor ${cal.mktAnchorDelta >= 0 ? "+" : ""}${(cal.mktAnchorDelta * 100).toFixed(1)}% · Bias ${cal.probBias >= 0 ? "+" : ""}${(cal.probBias * 100).toFixed(1)}%">AUTO: TRUSTED</span>`;
    }
    if (st === "DAMPENED") {
      return `<span class="cal-pill cal-damp" title="Trailing PM-US Brier · Tightened Anchor +${(cal.mktAnchorDelta * 100).toFixed(1)}% · Bias ${cal.probBias >= 0 ? "+" : ""}${(cal.probBias * 100).toFixed(1)}%">AUTO: DAMPENED</span>`;
    }
    if (st === "NEUTRAL") {
      return `<span class="cal-pill cal-neutral" title="Calibrated on ${cal.settledN} settled picks">AUTO: TUNED</span>`;
    }
    return `<span class="cal-pill cal-learn" title="Category auto-tuning activates at 15 settled picks">LEARN ${cal.settledN || 0}/15</span>`;
  };

  const renderSubRow = (row) => {
    const pendTxt = row.pending ? ` <span class="muted">(${row.pending}p)</span>` : "";
    const roiTxt = row.flatRoi != null
      ? `<strong class="${row.flatRoi >= 0 ? "pos" : "neg"}">${fmtSignedPct(row.flatRoi, 1)}</strong>`
      : `<span class="muted">-</span>`;
    const clvTxt = row.avgClv != null
      ? `<span class="${row.avgClv >= 0 ? "pos" : "neg"}">${fmtSignedPct(row.avgClv, 1)}</span>`
      : `<span class="muted">-</span>`;
    return `<div class="subcat-row">
      <div class="subcat-left">
        <strong style="color:var(--text);">${esc(row.label)}</strong>
        ${renderCalPill(row.cal)}
      </div>
      <div class="subcat-right mono">
        <span>${row.wins}-${row.losses}${pendTxt}</span>
        <span>Win ${row.winPct != null ? fmtPct(row.winPct, 1) : "-"}</span>
        <span>ROI ${roiTxt}</span>
        <span>CLV ${clvTxt}</span>
      </div>
    </div>`;
  };

  const sortSubcatRows = (arr) => {
    const copy = [...arr];
    const mode = state.labSubcatSort || "DEFAULT";
    if (mode === "ROI") return copy.sort((a, b) => (b.flatRoi ?? -99) - (a.flatRoi ?? -99));
    if (mode === "WIN_PCT") return copy.sort((a, b) => (b.winPct ?? -1) - (a.winPct ?? -1));
    if (mode === "VOLUME") return copy.sort((a, b) => ((b.wins + b.losses + b.pending) - (a.wins + a.losses + a.pending)));
    if (mode === "CLV") return copy.sort((a, b) => (b.avgClv ?? -99) - (a.avgClv ?? -99));
    return copy;
  };

  if (sb) {
    const renderFavCard = (obj) => `
      <div class="roster-row">
        <strong style="color:var(--text);font-size:13px;">${esc(sb.name)} · ${esc(obj.label)}</strong>
        <span class="mono">${obj.wins}-${obj.losses} · Win ${obj.winPct != null ? fmtPct(obj.winPct, 1) : "-"} · ROI <strong class="${(obj.flatRoi || 0) >= 0 ? "pos" : "neg"}">${obj.flatRoi != null ? fmtSignedPct(obj.flatRoi, 1) : "-"}</strong></span>
      </div>`;
    $("#labFavDogStrip").innerHTML = renderFavCard(sb.favorites) + renderFavCard(sb.underdogs);

    const gl = sb.gameLines;
    $("#labLinesSubBox").innerHTML = `
      <div class="subcat-parent">
        <div>
          <div class="mini-lbl">${esc(sb.name)} GAME LINES</div>
          <strong>${gl.wins}-${gl.losses}${gl.pending ? ` (${gl.pending} pending)` : ""}</strong>
        </div>
        <div class="mono" style="font-size:12.5px;">
          ROI <strong class="${(gl.flatRoi || 0) >= 0 ? "pos" : "neg"}">${gl.flatRoi != null ? fmtSignedPct(gl.flatRoi, 1) : "-"}</strong>
        </div>
      </div>
      ${sortSubcatRows(sb.lineSubs || []).map(renderSubRow).join("")}
    `;

    if (sb.hasProps && sb.playerProps) {
      const pp = sb.playerProps;
      $("#labPropsSubBox").innerHTML = `
        <div class="subcat-parent">
          <div>
            <div class="mini-lbl">${esc(sb.name)} PLAYER PROPS</div>
            <strong>${pp.wins}-${pp.losses}${pp.pending ? ` (${pp.pending} pending)` : ""}</strong>
          </div>
          <div class="mono" style="font-size:12.5px;">
            ROI <strong class="${(pp.flatRoi || 0) >= 0 ? "pos" : "neg"}">${pp.flatRoi != null ? fmtSignedPct(pp.flatRoi, 1) : "-"}</strong>
          </div>
        </div>
        ${sortSubcatRows(sb.propSubs || []).map(renderSubRow).join("")}
      `;
    } else {
      $("#labPropsSubBox").innerHTML = `
        <div class="subcat-parent">
          <div>
            <div class="mini-lbl">${esc(sb.name)} PLAYER PROPS</div>
            <strong class="muted">Game Lines Only</strong>
          </div>
        </div>
        <div class="muted" style="font-size:13px;padding:12px 4px;line-height:1.5;">
          ${esc(sb.name)} strictly tracks Game Lines (${esc((sb.lineSubs || []).map((x) => x.label).join(" · "))}) — no Player Props are listed or modeled for this sport.
        </div>
      `;
    }
  }

  // 2) $0 Quota Health & Multi-Sport Python Quant Brains Telemetry
  const qd = r.quota || state.board?.quota || null;
  const estWrites = qd ? Number(qd.estWrites || 0) : 0;
  const writePct = ((estWrites / 100000) * 100).toFixed(2);
  const fbs = r.fullSlateBySport || {};
  const qbs = r.quantBrains || {};
  const fmtBrainRow = (sp, bObj) => {
    const fs = fbs[sp] || { totalTracked: 0, gradedGames: 0 };
    const statusHtml = bObj?.active
      ? `ACTIVE · ${bObj.gamesAnalyzed}g · ${bObj.teamCount}t${bObj.playerCount ? ` · ${bObj.playerCount}p` : ""} · Backtest ${bObj.backtest?.accuracy != null ? fmtPct(bObj.backtest.accuracy, 1) : "-"} (Brier ${bObj.backtest?.brier != null ? bObj.backtest.brier.toFixed(4) : "-"})`
      : `READY · Run ${sp} GitHub Action once to activate`;
    return `<div class="roster-row">
      <span>${esc(sp)} Quant Brain &amp; Full-Slate Log (${fs.gradedGames}/${fs.totalTracked} graded)</span>
      <span class="mono ${bObj?.active ? "pos" : "muted"}">${statusHtml}</span>
    </div>`;
  };

  $("#labQuotaBadge").textContent = estWrites < 50000 ? `$0 SAFE · ${writePct}% D1` : `WATCH QUOTA · ${writePct}%`;
  $("#labQuotaStats").innerHTML = `
    <div class="roster-row">
      <span>D1 Daily Writes (Free Cap: 100,000 · 1-Row Snapshots)</span>
      <span class="mono pos">${estWrites.toLocaleString()} / 100,000 (${writePct}%)</span>
    </div>
    <div class="roster-row">
      <span>Last Scan Subrequests (Cap: 50 · Round-Robin 1 Sport/Tick)</span>
      <span class="mono">${qd ? `${qd.lastSubreqs} / 50 (${qd.lastSport || "NBA"} · ${qd.scans} scans today)` : "Awaiting scan"}</span>
    </div>
    ${fmtBrainRow("NBA", qbs.NBA || r.quantBrain)}
    ${fmtBrainRow("MCBB", qbs.MCBB)}
    ${fmtBrainRow("NHL", qbs.NHL)}
    ${fmtBrainRow("CFB", qbs.CFB)}
    ${fmtBrainRow("NFL", qbs.NFL)}
    ${fmtBrainRow("TENNIS", qbs.TENNIS)}
  `;

  // 3) Model Generations (Per-Sport Switcher: NBA / MCBB)
  const activeSportIds = reg.filter((x) => x.active).map((x) => x.id);
  const genSports = activeSportIds.length ? activeSportIds : ["NBA", "MCBB", "NHL", "CFB", "NFL", "TENNIS"];
  if (!genSports.includes(state.labGenSport)) state.labGenSport = genSports[0];

  $("#labGenSportCtrl").innerHTML = genSports.map((sp) =>
    `<button class="seg ${state.labGenSport === sp ? "active" : ""}" data-gen-sport="${esc(sp)}">${esc(sp)}</button>`
  ).join("");
  $$("#labGenSportCtrl [data-gen-sport]").forEach((btn) => btn.addEventListener("click", () => {
    state.labGenSport = btn.dataset.genSport;
    state.selectedGen = null;
    renderLab();
  }));

  const gens = (r.generations || []).filter((g) => g.sport === state.labGenSport);
  if (gens.length) {
    const latest = gens[gens.length - 1];
    $("#labActiveGenTag").textContent = `${state.labGenSport} GEN ${latest.genNum} ACTIVE`;
    if (!state.selectedGen || !gens.some((g) => g.genNum === state.selectedGen)) {
      state.selectedGen = latest.genNum;
    }

    $("#labGenButtons").innerHTML = gens.map((g) =>
      `<button class="gen-btn ${g.genNum === state.selectedGen ? "active" : ""}" data-gen="${g.genNum}">Gen ${g.genNum}${g.genNum === latest.genNum ? " · Active" : ""}</button>`
    ).join("");

    $$("#labGenButtons .gen-btn").forEach((b) => b.addEventListener("click", () => {
      state.selectedGen = Number(b.dataset.gen);
      renderLab();
    }));

    const gObj = gens.find((g) => g.genNum === state.selectedGen) || latest;
    const w = gObj.weights || {};
    const fsSp = fbs[state.labGenSport] || { gradedGames: 0 };
    const reqBatch = state.labGenSport === "MCBB" ? 25 : (state.labGenSport === "TENNIS" ? 20 : ((state.labGenSport === "CFB" || state.labGenSport === "NFL") ? 12 : 15));
    const deltasHtml = (gObj.deltas || []).length
      ? gObj.deltas.map((d) => `<div class="roster-row">
          <span><strong>${esc(d.label)}</strong> <span class="muted mono">${d.from} → ${d.to}</span></span>
          <span class="tier-pill ${d.delta > 0 ? "tp-reas" : "tp-pass"}">${esc(d.direction)}</span>
        </div>`).join("")
      : `<div class="roster-row">
          <span class="muted">${esc(state.labGenSport)} Priors: SOS Net ×${w.w_net_rating ?? 0.72} · HCA +${w.w_home_court ?? 2.20} · Form ×${w.w_recent_form ?? 0.30} · Rest +${w.w_rest_fatigue ?? 1.40}</span>
          <span class="mono muted">${fsSp.gradedGames}/${reqBatch} full-slate games to Gen ${latest.genNum + 1}</span>
        </div>`;

    $("#labGenDetail").innerHTML = `
      <div style="font-size:14px;color:var(--text);font-weight:600;">${esc(gObj.summary)}</div>
      ${deltasHtml}
    `;
  }

  // 4) 6-Sport Modular Roster
  $("#labSportRoster").innerHTML = (r.sportSummary || []).map((s) => {
    const meta = reg.find((x) => x.id === s.sport) || { name: s.sport, color: "#64748B", markets: [] };
    return `<div class="roster-row">
      <div>
        <div style="display:flex;align-items:center;gap:8px;">
          <span class="sp-dot" style="background:${esc(meta.color)}"></span>
          <strong>${esc(meta.name)}</strong>
          <span class="cat-chip">${esc((meta.markets || []).join(" · "))}</span>
        </div>
      </div>
      <div class="mono" style="font-size:12.5px;">
        ${s.active
          ? `<span class="pos">ACTIVE</span> · ${s.wins}-${s.losses} (${s.pending} pend)`
          : `<span class="muted">PLUG-IN READY</span>`}
      </div>
    </div>`;
  }).join("");

  // 5) Tier Accuracy
  $("#labTierStats").innerHTML = (r.tierSummary || []).map((t) => {
    const cls = t.tier === "ABSOLUTELY MENTAL" ? "tp-abs" : (t.tier === "MENTAL" ? "tp-mental" : (t.tier === "REASONABLE EDGE" ? "tp-reas" : "tp-small"));
    return `<div class="roster-row">
      <span class="tier-pill ${cls}">${esc(t.tier)}</span>
      <span class="mono">${t.wins}-${t.losses} · ROI <strong class="${(t.flatRoi || 0) >= 0 ? "pos" : "neg"}">${t.flatRoi != null ? fmtSignedPct(t.flatRoi, 1) : "-"}</strong></span>
    </div>`;
  }).join("");

  // 6) Public Validation Ledger (Full Sport + Category + Subcategory + Result Filtering & Sorting)
  state.labLedgerSubcat = buildSubcatSelectOptions($("#labLedgerSubcatFilter"), state.labLedgerSport, state.labLedgerCat, state.labLedgerSubcat);
  const allPicks = r.recentPicks || [];
  const picks = allPicks
    .filter((p) => {
      if (state.labLedgerSport !== "ALL" && p.sport !== state.labLedgerSport) return false;
      if (state.labLedgerCat !== "ALL" && p.marketCat !== state.labLedgerCat) return false;
      if (state.labLedgerSubcat !== "ALL" && getSignalSubcat(p) !== state.labLedgerSubcat) return false;
      if (state.labLedgerRes !== "ALL" && p.result !== state.labLedgerRes) return false;
      return true;
    })
    .sort((a, b) => {
      const m = state.labLedgerSort || "NEWEST";
      if (m === "EDGE") return (b.netEdge ?? -9) - (a.netEdge ?? -9);
      if (m === "MODEL") return (b.modelProb ?? 0) - (a.modelProb ?? 0);
      if (m === "CLV") return (b.clv ?? -9) - (a.clv ?? -9);
      if (m === "SPORT") return a.sport.localeCompare(b.sport) || ((b.netEdge ?? -9) - (a.netEdge ?? -9));
      if (m === "SUBCAT") return subcatRank(getSignalSubcat(a)) - subcatRank(getSignalSubcat(b)) || ((b.netEdge ?? -9) - (a.netEdge ?? -9));
      return 0; // default server order is locked_at DESC (newest first)
    });
  $("#labLedgerCount").textContent = `${picks.length} locked picks`;
  $("#labLedgerBody").innerHTML = picks.length
    ? picks.map((p) => {
        const tCls = p.tier === "ABSOLUTELY MENTAL" ? "tp-abs" : (p.tier === "MENTAL" ? "tp-mental" : (p.tier === "REASONABLE EDGE" ? "tp-reas" : "tp-small"));
        const resCls = p.result === "Win" ? "pos" : (p.result === "Loss" ? "neg" : "muted");
        const subTag = p.marketCat === "PROP" ? (p.statType || p.marketType) : p.marketType;
        return `<tr>
          <td class="mono">${esc(p.date)}</td>
          <td class="mono">${esc(p.sport)} <span class="muted" style="font-size:11px;">· ${esc(subTag)}</span></td>
          <td style="color:var(--text);font-weight:600;">${esc(p.pickLabel)} <span class="muted" style="font-weight:400;">(${esc(p.matchup)})</span></td>
          <td><span class="tier-pill ${tCls}">${esc(p.tier)}</span></td>
          <td class="num">${fmtPct(p.modelProb, 1)}</td>
          <td class="num" style="color:var(--cyan)">${fmtPct(p.entryAsk, 1)}</td>
          <td class="num">${fmtPct(p.closeAsk, 1)}</td>
          <td class="num ${p.clv != null ? (p.clv >= 0 ? "pos" : "neg") : ""}">${p.clv != null ? fmtSignedPct(p.clv, 1) : "-"}</td>
          <td class="mono">G${p.generation} <span class="muted" style="font-size:11px;">· ${esc(String(p.lockReason || "LINEUP").split("_")[0])}</span></td>
          <td class="mono ${resCls}" style="font-weight:700;">${esc(p.result)}${p.finalScore ? ` · ${esc(p.finalScore)}` : ""}</td>
        </tr>`;
      }).join("")
    : `<tr><td colspan="10" style="text-align:center;padding:24px;" class="muted">Locked pre-tip edges will appear here automatically as each sport enters its lock window.</td></tr>`;
}

/* ==================== EVENTS & BOOT ==================== */

function bindEvents() {
  $$(".rail-btn, .dock-btn").forEach((b) => b.addEventListener("click", () => switchTab(b.dataset.tab)));

  const onFeeChange = async (val) => {
    state.theta = Number(val);
    if ($("#feeTierSelect")) $("#feeTierSelect").value = String(val);
    if ($("#feeTierSelectMobile")) $("#feeTierSelectMobile").value = String(val);
    const rResp = await fetch(`/api/record?theta=${encodeURIComponent(state.theta)}`);
    if (rResp.ok) state.record = await rResp.json();
    renderAll();
    toast(`Fee tier switched to ${state.theta}`, "ok");
  };
  $("#feeTierSelect").addEventListener("change", (e) => onFeeChange(e.target.value));
  $("#feeTierSelectMobile")?.addEventListener("change", (e) => onFeeChange(e.target.value));

  const onSyncClick = async () => {
    const b1 = $("#refreshBtn"), b2 = $("#refreshBtnMobile");
    if (b1) { b1.disabled = true; b1.textContent = "Syncing..."; }
    if (b2) { b2.disabled = true; b2.textContent = "..."; }
    try {
      const activeIds = (state.board?.sports || []).filter((x) => x.active).map((x) => x.id);
      const targets = activeIds.length ? activeIds : ["NBA", "MCBB", "NHL", "CFB", "NFL", "TENNIS"];
      const failed = [];
      for (const sp of targets) {
        try {
          const resp = await fetch(`/api/refresh?sport=${encodeURIComponent(sp)}&grade=0`, { method: "POST" });
          if (!resp.ok) failed.push(sp);
        } catch {
          failed.push(sp);
        }
      }
      // Run grading & category self-learning in its own clean Worker invocation (prevents >50 subrequest overflow!)
      try {
        const gResp = await fetch("/api/refresh?gradeOnly=1", { method: "POST" });
        if (!gResp.ok) failed.push("grading");
      } catch {
        failed.push("grading");
      }
      await loadAllData();
      toast(
        failed.length === 0 ? `Synced ${targets.join(" + ")} & grades` : `Partial sync (issue: ${failed.join(", ")})`,
        failed.length === 0 ? "ok" : "err"
      );
    } finally {
      if (b1) { b1.disabled = false; b1.textContent = "Sync Now"; }
      if (b2) { b2.disabled = false; b2.textContent = "Sync"; }
    }
  };
  $("#refreshBtn").addEventListener("click", onSyncClick);
  $("#refreshBtnMobile")?.addEventListener("click", onSyncClick);

  $$("#tierGuideBar .tg-chip").forEach((btn) => btn.addEventListener("click", () => {
    state.tierFilter = btn.dataset.tierFilter;
    $$("#tierGuideBar .tg-chip").forEach((x) => x.classList.toggle("active", x === btn));
    if (state.tab !== "board") switchTab("board");
    renderBoard();
  }));

  $$("#boardCatCtrl .seg").forEach((btn) => btn.addEventListener("click", () => {
    $$("#boardCatCtrl .seg").forEach((x) => x.classList.remove("active"));
    btn.classList.add("active");
    state.catFilter = btn.dataset.cat;
    renderBoard();
  }));

  $$("#boardSideCtrl .seg").forEach((btn) => btn.addEventListener("click", () => {
    $$("#boardSideCtrl .seg").forEach((x) => x.classList.remove("active"));
    btn.classList.add("active");
    state.sideFilter = btn.dataset.side;
    renderBoard();
  }));

  $("#boardSubcatSelect")?.addEventListener("change", (e) => {
    state.subcatFilter = e.target.value;
    renderBoard();
  });
  $("#boardSortSelect")?.addEventListener("change", (e) => {
    state.sortBy = e.target.value;
    renderBoard();
  });
  $("#matchupSubcatSelect")?.addEventListener("change", (e) => {
    state.matchupSubcatFilter = e.target.value;
    renderMatchups();
  });
  $("#matchupSortSelect")?.addEventListener("change", (e) => {
    state.matchupSortBy = e.target.value;
    renderMatchups();
  });
  $("#labSubcatSort")?.addEventListener("change", (e) => {
    state.labSubcatSort = e.target.value;
    renderLab();
  });
  $("#labLedgerSportFilter")?.addEventListener("change", (e) => {
    state.labLedgerSport = e.target.value;
    renderLab();
  });
  $("#labLedgerCatFilter")?.addEventListener("change", (e) => {
    state.labLedgerCat = e.target.value;
    renderLab();
  });
  $("#labLedgerSubcatFilter")?.addEventListener("change", (e) => {
    state.labLedgerSubcat = e.target.value;
    renderLab();
  });
  $("#labLedgerResFilter")?.addEventListener("change", (e) => {
    state.labLedgerRes = e.target.value;
    renderLab();
  });
  $("#labLedgerSort")?.addEventListener("change", (e) => {
    state.labLedgerSort = e.target.value;
    renderLab();
  });

  $("#showPassToggle").addEventListener("change", (e) => {
    state.showPass = e.target.checked;
    renderBoard();
  });

  $("#boardSearch").addEventListener("input", (e) => {
    state.search = e.target.value;
    renderBoard();
  });

  $("#visPickSelect").addEventListener("change", (e) => {
    state.selectedSigKey = e.target.value;
    state.simAskOverride = null;
    state.whatIfActive = false;
    renderVisuals();
  });

  $$("#visModeCtrl .seg").forEach((btn) => btn.addEventListener("click", () => {
    $$("#visModeCtrl .seg").forEach((x) => x.classList.remove("active"));
    btn.classList.add("active");
    state.visMode = btn.dataset.vmode;
    renderVisuals();
  }));

  $("#visAskSlider").addEventListener("input", (e) => {
    state.simAskOverride = Number(e.target.value) / 100;
    renderVisuals();
  });

  $("#visWhatIfToggle").addEventListener("change", (e) => {
    state.whatIfActive = e.target.checked;
    renderVisuals();
  });

  $("#mathToggleBtn").addEventListener("click", () => {
    state.showMath = !state.showMath;
    $("#mathToggleBtn").textContent = state.showMath ? "Hide Math Formula" : "Show Math Formula";
    renderVisuals();
  });
}

bindEvents();
loadAllData();
setInterval(loadAllData, 90000);
setInterval(() => { if (state.board) renderAll(); }, 30000);
