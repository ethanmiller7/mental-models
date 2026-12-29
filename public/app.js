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
  shocksSportFilter: "ALL",
  shocksStatusFilter: "ALL",
  shocksSortBy: "IMPACT",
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

const OFFICIAL_SPORT_LOGOS = {
  NBA:    "https://a.espncdn.com/i/teamlogos/leagues/500/nba.png",
  NFL:    "https://a.espncdn.com/i/teamlogos/leagues/500/nfl.png",
  NHL:    "https://a.espncdn.com/i/teamlogos/leagues/500/nhl.png",
  MCBB:   "https://a.espncdn.com/i/teamlogos/ncaa/500/ncaa.png",
  CFB:    "https://a.espncdn.com/redesign/assets/img/icons/NCAASports_Football.png",
  TENNIS: ""
};

function sportFallbackSvg(sportId) {
  const id = String(sportId || "").toUpperCase();
  if (id === "TENNIS") {
    return `<svg class="sp-logo-svg" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9.5" fill="#BEF264" stroke="#65A30D" stroke-width="1.5"/><path d="M5.2 6.8C8.4 9.2 8.4 14.8 5.2 17.2M18.8 6.8C15.6 9.2 15.6 14.8 18.8 17.2" fill="none" stroke="#FFFFFF" stroke-width="1.8" stroke-linecap="round"/></svg>`;
  }
  if (id === "CFB" || id === "NFL") {
    return `<svg class="sp-logo-svg" viewBox="0 0 24 24" aria-hidden="true"><ellipse cx="12" cy="12" rx="9.5" ry="6.2" transform="rotate(-25 12 12)" fill="#92400E" stroke="#F59E0B" stroke-width="1.4"/><path d="M8.5 13.6L15.5 10.4M10.4 10.7L11.7 13.5M12.3 9.8L13.6 12.6" stroke="#FFF" stroke-width="1.5" stroke-linecap="round"/></svg>`;
  }
  if (id === "NHL") {
    return `<svg class="sp-logo-svg" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3L20 6.5V12.5C20 17 16.5 20 12 21.5C7.5 20 4 17 4 12.5V6.5L12 3Z" fill="#1E293B" stroke="#94A3B8" stroke-width="1.5"/><text x="12" y="14.5" text-anchor="middle" fill="#FFF" font-size="7.5" font-weight="800" font-family="Inter,sans-serif">NHL</text></svg>`;
  }
  if (id === "MCBB" || id === "NBA") {
    return `<svg class="sp-logo-svg" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9.5" fill="#EA580C" stroke="#FDBA74" stroke-width="1.4"/><path d="M2.8 12H21.2M12 2.8V21.2M5.5 5.8C8.5 8.8 8.5 15.2 5.5 18.2M18.5 5.8C15.5 8.8 15.5 15.2 18.5 18.2" fill="none" stroke="#1E1B4B" stroke-width="1.3"/></svg>`;
  }
  return `<svg class="sp-logo-svg" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9" fill="#A855F7"/></svg>`;
}

function sportLogoHtml(sportId) {
  const id = String(sportId || "").toUpperCase();
  const spObj = (state.board?.sports || []).find((x) => x.id === id);
  const url = spObj?.logo || OFFICIAL_SPORT_LOGOS[id] || "";
  if (url && /^https:\/\//i.test(url)) {
    const fb = sportFallbackSvg(id).replace(/"/g, "&quot;");
    return `<span class="sp-logo-wrap"><img class="sp-logo-img" src="${esc(url)}" alt="${esc(id)}" loading="lazy" referrerpolicy="no-referrer" onerror="this.parentElement.innerHTML='${fb}'" /></span>`;
  }
  return `<span class="sp-logo-wrap">${sportFallbackSvg(id)}</span>`;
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
        ${sportLogoHtml(sp.id)}<span>${esc(sp.name)}</span>${sp.active ? "" : " · Next"}
      </button>
    `)
  ].join("");

  $("#boardSportPills").innerHTML = makePills(state.sportFilter);
  $("#matchupSportPills").innerHTML = makePills(state.matchupSportFilter);
  if ($("#shocksSportPills")) $("#shocksSportPills").innerHTML = makePills(state.shocksSportFilter);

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
  $$("#shocksSportPills .sp-pill").forEach((btn) => btn.addEventListener("click", () => {
    state.shocksSportFilter = btn.dataset.sport;
    renderSportPills();
    renderShocks();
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
          <span class="league-chip">${sportLogoHtml(s.sport)}<span>${esc(s.sport)}</span></span>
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
          <span class="league-chip">${sportLogoHtml(g.sport)}<span>${esc(g.sport)}</span></span>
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
  const all = getPreGameSlate().signals.map(enrichSignal)
    .sort((a, b) => (a.liveRank - b.liveRank) || (b.liveEdge - a.liveEdge));
  const sel = $("#visPickSelect");

  if (!all.length) {
    sel.innerHTML = `<option value="">No picks loaded yet</option>`;
    $("#visTitle").textContent = "Awaiting live pre-game data";
    $("#visPriceNumbers").innerHTML = "";
    $("#visSimChart").innerHTML = `<div class="empty-card">No pre-game markets available right now.</div>`;
    if ($("#visDeepBody")) $("#visDeepBody").innerHTML = "";
    $("#visFactorsList").innerHTML = "";
    return;
  }

  if (!state.selectedSigKey || !all.some((s) => s.sigKey === state.selectedSigKey)) {
    state.selectedSigKey = all[0].sigKey;
    state.simAskOverride = null;
    state.whatIfActive = false;
  }

  sel.innerHTML = all.map((s) => {
    const tag = s.liveEdge > -5 ? `${fmtSignedPct(s.liveEdge, 1)} · ${s.liveTier}` : "No Ask";
    return `<option value="${esc(s.sigKey)}" ${s.sigKey === state.selectedSigKey ? "selected" : ""}>[${esc(s.sport)}] ${esc(s.pickLabel)} (${tag})</option>`;
  }).join("");

  const isMap = state.visMode === "MAP";
  $("#visExplorerPane").classList.toggle("hidden", isMap);
  $("#visMapPane").classList.toggle("hidden", !isMap);

  if (isMap) {
    renderSlateMap(all);
    return;
  }

  const sig = all.find((s) => s.sigKey === state.selectedSigKey) || all[0];
  const baseAsk = (sig.pmAsk != null && isFinite(sig.pmAsk)) ? sig.pmAsk : Math.max(0.10, Math.min(0.90, sig.modelProb));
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

  if ($("#visSportLogo")) $("#visSportLogo").innerHTML = sportLogoHtml(sig.sport);
  if ($("#visMarketEyebrow")) {
    const sub = sig.marketCat === "PROP" ? `PLAYER PROP · ${sig.statType || sig.marketType}` : `GAME LINE · ${sig.marketType}`;
    $("#visMarketEyebrow").textContent = `1 · ${sig.sport} ${sub} · LIVE PRICE CHECK`;
  }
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
    <div class="num-cell"><span class="num-lbl">Net Edge / ROI</span><span class="num-val mono ${vCls.playable ? "pos" : "neg"}">${fmtSignedPct(netEdge, 1)} <span style="font-size:12px;opacity:0.85">(${vCls.roi != null ? fmtSignedPct(vCls.roi, 0) : "-"})</span></span></div>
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
    ? `Plain English: You are paying ${fmtPct(effCost, 1)} (including the ${(feeOnly * 100).toFixed(1)}% Polymarket fee) for a pick the model wins ${fmtPct(adjProb, 1)} of the time — a ${fmtSignedPct(netEdge, 1)} net edge (${fmtSignedPct(vCls.roi, 1)} est. ROI). Stop buying above ${fmtPct(maxBuy, 1)}.`
    : `Plain English: At ${fmtPct(activeAsk, 1)}, your all-in cost is ${fmtPct(effCost, 1)} vs. model win chance of ${fmtPct(adjProb, 1)}. Pass unless the price dips to ${fmtPct(maxBuy, 1)} or better.`;

  renderBespokePrimaryVisual(sig, adjMu, adjProb, activeAsk);
  renderBespokeDeepVisual(sig, adjMu, adjProb, activeAsk);
  renderPlainEnglishFactors(sig, adjProb, activeAsk, effCost, vCls);
}

/* ---------- Bespoke Primary Visual per Sport & Market Type ---------- */

function exactPoissonPmf(lam, kMax) {
  const l = Math.max(0.05, Number(lam) || 1);
  const out = [];
  let p = Math.exp(-l);
  out.push(p);
  for (let k = 1; k <= kMax; k++) { p *= l / k; out.push(p); }
  return out;
}

function exactNegBinPmf(mu, r, kMax) {
  const m = Math.max(0.1, Number(mu) || 1);
  const rv = Math.max(1.0, Number(r) || 6.0);
  const p = rv / (rv + m), q = 1 - p;
  const out = [];
  let pmf = Math.pow(p, rv);
  out.push(pmf);
  for (let k = 1; k <= kMax; k++) { pmf *= ((k + rv - 1) / k) * q; out.push(pmf); }
  return out;
}

function renderDonutWinGauge(pHit, askPx, labelA, labelB, subtitle, formulaTxt) {
  const pct = Math.max(0.02, Math.min(0.98, Number(pHit || 0.5)));
  const ask = (askPx != null && isFinite(askPx)) ? Math.max(0.02, Math.min(0.98, askPx)) : null;
  const r1 = 62, c1 = 2 * Math.PI * r1;
  const r2 = 46, c2 = 2 * Math.PI * r2;
  const W = 540, H = 200;
  $("#visSimChart").innerHTML = `<svg viewBox="0 0 ${W} ${H}">
    <g transform="translate(132,102)">
      <circle r="${r1}" fill="none" stroke="#1E293B" stroke-width="14"/>
      <circle r="${r1}" fill="none" stroke="#34D399" stroke-width="14" stroke-linecap="round"
        stroke-dasharray="${(pct * c1).toFixed(1)} ${c1.toFixed(1)}" transform="rotate(-90)"/>
      ${ask != null ? `<circle r="${r2}" fill="none" stroke="#1E293B" stroke-width="8"/>
      <circle r="${r2}" fill="none" stroke="#A855F7" stroke-width="8" stroke-linecap="round"
        stroke-dasharray="${(ask * c2).toFixed(1)} ${c2.toFixed(1)}" transform="rotate(-90)"/>` : ""}
      <text y="-2" text-anchor="middle" fill="#FFF" font-size="22" font-weight="800" font-family="IBM Plex Mono">${fmtPct(pct, 1)}</text>
      <text y="16" text-anchor="middle" fill="#94A3B8" font-size="10.5" font-weight="700" font-family="Inter,sans-serif">MODEL WIN %</text>
    </g>
    <g transform="translate(242,46)">
      <text y="0" fill="#A855F7" font-size="10.5" font-weight="800" font-family="IBM Plex Mono">HEAD-TO-HEAD PROBABILITY</text>
      <text y="26" fill="#34D399" font-size="14" font-weight="800" font-family="Inter,sans-serif">● ${esc(labelA)}: ${fmtPct(pct, 1)}</text>
      <text y="50" fill="#94A3B8" font-size="13.5" font-weight="700" font-family="Inter,sans-serif">● ${esc(labelB)}: ${fmtPct(1 - pct, 1)}</text>
      ${ask != null ? `<text y="78" fill="#C084FC" font-size="12.5" font-weight="700" font-family="IBM Plex Mono">Inner Ring · PM-US Ask: ${fmtPct(ask, 1)}</text>` : ""}
      <text y="106" fill="#94A3B8" font-size="11.5" font-family="Inter,sans-serif">${esc(subtitle)}</text>
    </g>
  </svg>`;
  $("#visRangeText").textContent = subtitle;
  $("#visMathFormula").classList.toggle("hidden", !state.showMath);
  $("#visMathFormula").textContent = formulaTxt;
}

function renderBespokePrimaryVisual(sig, mu, prob, activeAsk) {
  const sp = String(sig.sport || "NBA").toUpperCase();
  const isProp = sig.marketCat === "PROP";
  const eyebrow = $("#visSimEyebrow");

  // 1) TENNIS ML OR BINARY MILESTONES (DD / TD) -> Precision Dual-Ring Donut Gauge
  if (sig.distType === "elo_tennis" || sig.distType === "normal_prop") {
    const pickName = sig.pickLabel;
    const oppName = sig.distType === "elo_tennis"
      ? (sig.side === "home" ? sig.awayTeam : sig.homeTeam)
      : "Does Not Hit";
    if (eyebrow) eyebrow.textContent = sig.distType === "elo_tennis" ? "2 · MATCH WINNER PROBABILITY GAUGE" : "2 · BINARY MILESTONE GAUGE";
    $("#visSimHeadline").textContent = `${fmtPct(prob, 1)} Chance — ${pickName}`;
    renderDonutWinGauge(
      prob, activeAsk, pickName, oppName,
      sig.distType === "elo_tennis" ? `${sig.shockTag || "Singles"} · Win Probability vs Market` : `${sig.statType} Compound Event Probability`,
      sig.distType === "elo_tennis"
        ? `Surface Elo + Markov Best-of-${sig.vis?.bestOf || 3} · P(Win) = ${fmtPct(prob, 2)} · Fee Curve C(p) = p + ${state.theta}·p·(1-p)`
        : `Compound Binary Milestone (${sig.statType}) · P(Hit) = ${fmtPct(prob, 2)}`
    );
    return;
  }

  // 2) DISCRETE COUNT PROPS (3PM, SOG, Goals, Assists, Points, Receptions, Anytime TD, low-count REB/AST) -> Exact Integer Lollipop/Bar PMF!
  const isSmallDiscreteProp = isProp && (sig.distType === "poisson" || (sig.distType === "negbin" && Number(mu) <= 13));
  if (isSmallDiscreteProp) {
    const lam = Math.max(0.12, Number(mu || 1));
    const line = Number(sig.lineVal || 0.5);
    const wholeTarget = Math.ceil(line);
    const winOver = sig.side !== "under";
    const kMax = Math.max(wholeTarget + 3, Math.min(18, Math.ceil(lam + 3.4 * Math.sqrt(lam) + 2)));
    const pmf = sig.distType === "poisson" ? exactPoissonPmf(lam, kMax) : exactNegBinPmf(lam, 6.5, kMax);
    const maxP = Math.max(0.08, ...pmf);

    if (eyebrow) eyebrow.textContent = `2 · EXACT ${sig.statType.toUpperCase()} COUNT PROBABILITIES`;
    $("#visSimHeadline").textContent = `${fmtPct(prob, 1)} Chance · Proj ${lam.toFixed(2)} ${sig.statType}`;

    const W = 540, H = 205, padL = 22, padR = 22, padT = 26, padB = 34;
    const stepW = (W - padL - padR) / (kMax + 1);
    const bars = pmf.map((p, k) => {
      const h = Math.max(4, (p / maxP) * (H - padT - padB));
      const x = padL + k * stepW + stepW * 0.14;
      const bw = Math.max(8, stepW * 0.72);
      const y = H - padB - h;
      const isHit = winOver ? (k >= wholeTarget) : (k < wholeTarget);
      const pctTxt = p >= 0.045 ? `${Math.round(p * 100)}%` : "";
      return `<g>
        <rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${bw.toFixed(1)}" height="${h.toFixed(1)}" rx="5"
          fill="${isHit ? "url(#hitGrad)" : "#263248"}" stroke="${isHit ? "#34D399" : "none"}" stroke-opacity="0.5"/>
        ${pctTxt ? `<text x="${(x + bw / 2).toFixed(1)}" y="${(y - 5).toFixed(1)}" text-anchor="middle" fill="${isHit ? "#34D399" : "#94A3B8"}" font-size="10" font-weight="700" font-family="IBM Plex Mono">${pctTxt}</text>` : ""}
        <text x="${(x + bw / 2).toFixed(1)}" y="${H - 12}" text-anchor="middle" fill="${isHit ? "#FFF" : "#7C8CA3"}" font-size="11" font-weight="700" font-family="IBM Plex Mono">${k}</text>
      </g>`;
    }).join("");

    const cutX = padL + (wholeTarget - 0.5 + 0.5) * stepW;
    $("#visSimChart").innerHTML = `<svg viewBox="0 0 ${W} ${H}">
      <defs><linearGradient id="hitGrad" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="#34D399"/><stop offset="100%" stop-color="#059669" stop-opacity="0.7"/></linearGradient></defs>
      ${bars}
      <line x1="${cutX.toFixed(1)}" y1="14" x2="${cutX.toFixed(1)}" y2="${H - padB + 4}" stroke="#FACC15" stroke-width="2" stroke-dasharray="4 3"/>
      <text x="${Math.min(W - 65, Math.max(65, cutX)).toFixed(1)}" y="11" text-anchor="middle" fill="#FACC15" font-size="10.5" font-weight="800" font-family="IBM Plex Mono">${winOver ? `Needs ${wholeTarget}+` : `Needs 0–${wholeTarget - 1}`}</text>
    </svg>`;
    $("#visRangeText").textContent = `Exact ${sig.distType === "poisson" ? "Poisson" : "NegBin"} Count Model · Avg ${lam.toFixed(2)} ${sig.statType}`;
    $("#visMathFormula").classList.toggle("hidden", !state.showMath);
    $("#visMathFormula").textContent = `Exact Discrete ${sig.distType.toUpperCase()}(μ = ${lam.toFixed(2)}) · Target: ${winOver ? `>= ${wholeTarget}` : `<= ${wholeTarget - 1}`} ${sig.statType}`;
    return;
  }

  // 3) SMOOTH AREA DENSITY CURVE (Spreads, Totals, ML Margins, High-Volume Props, NFL Gamma Yards)
  const sigma = Math.max(1.5, Number(sig.projSigma || 11.8));
  const center = isFinite(Number(mu)) ? Number(mu) : 0;
  const line = isFinite(Number(sig.lineVal)) ? Number(sig.lineVal) : 0;
  const isSpreadOrMl = sig.distType === "normal_margin";
  const targetThreshold = isSpreadOrMl ? -line : line;
  const winAbove = isSpreadOrMl ? true : (sig.side !== "under");
  const isSkew = (sig.distType === "negbin" || sig.distType === "poisson" || sig.distType === "gamma") && center > 0;

  if (eyebrow) {
    if (sp === "NFL" && sig.marketType === "Spread") eyebrow.textContent = "2 · NFL KEY-NUMBER SPREAD CURVE (±3, ±7, ±6, ±10)";
    else if (sig.distType === "gamma") eyebrow.textContent = `2 · GAMMA ${sig.statType.toUpperCase()} DISTRIBUTION (FLOOR / MEDIAN / CEILING)`;
    else if (sig.marketType === "Total") eyebrow.textContent = `2 · ${sp} COMBINED SCORING DISTRIBUTION`;
    else if (sig.marketType === "ML") eyebrow.textContent = `2 · ${sp} PROJECTED MARGIN CURVE`;
    else eyebrow.textContent = `2 · ${sp} ${sig.marketType.toUpperCase()} OUTCOME CURVE`;
  }

  const N = 84;
  const lo = isSkew ? Math.max(0, center - 2.2 * sigma) : (center - 2.7 * sigma);
  const hi = isSkew ? (center + 3.0 * sigma) : (center + 2.7 * sigma);
  const pts = [];
  let maxD = 0;
  for (let i = 0; i <= N; i++) {
    const x = lo + (i / N) * (hi - lo);
    let d = 0;
    if (isSkew && x > 0.05) {
      const kShape = Math.max(1.3, (center * center) / (sigma * sigma));
      const thScale = (sigma * sigma) / Math.max(0.25, center);
      const logD = (kShape - 1) * Math.log(x) - (x / thScale);
      const modeX = Math.max(0.1, (kShape - 1) * thScale);
      const peakLog = (kShape - 1) * Math.log(modeX) - (modeX / thScale);
      d = Math.exp(Math.max(-35, Math.min(2, logD - peakLog)));
    } else {
      const z = (x - center) / sigma;
      d = Math.exp(-0.5 * z * z);
    }
    if (d > maxD) maxD = d;
    pts.push({ x, d });
  }

  const W = 540, H = 205, padL = 20, padR = 20, padT = 26, padB = 34;
  const plotW = W - padL - padR, plotH = H - padT - padB;
  const sx = (x) => padL + Math.max(0, Math.min(1, (x - lo) / (hi - lo))) * plotW;
  const sy = (d) => padT + plotH - (d / (maxD || 1)) * plotH;
  const baseY = padT + plotH;

  const hitPts = pts.filter((p) => winAbove ? p.x >= targetThreshold : p.x <= targetThreshold);
  const missPts = pts.filter((p) => winAbove ? p.x <= targetThreshold : p.x >= targetThreshold);

  const areaPath = (arr) => {
    if (arr.length < 2) return "";
    const first = arr[0], last = arr[arr.length - 1];
    return `M ${sx(first.x).toFixed(1)} ${baseY} ` +
      arr.map((p) => `L ${sx(p.x).toFixed(1)} ${sy(p.d).toFixed(1)}`).join(" ") +
      ` L ${sx(last.x).toFixed(1)} ${baseY} Z`;
  };
  const strokePath = pts.map((p, i) => `${i === 0 ? "M" : "L"} ${sx(p.x).toFixed(1)} ${sy(p.d).toFixed(1)}`).join(" ");

  // NFL Key-Number Spikes (±3, ±7, ±6, ±10) when inspecting NFL Spread/ML!
  let keyMarkersSvg = "";
  if (sp === "NFL" && isSpreadOrMl) {
    for (const kn of [-10, -7, -6, -3, 3, 6, 7, 10]) {
      if (kn > lo + 1 && kn < hi - 1) {
        const kx = sx(kn);
        const hSpike = (Math.abs(kn) === 3 || Math.abs(kn) === 7) ? 16 : 9;
        keyMarkersSvg += `<line x1="${kx.toFixed(1)}" y1="${baseY}" x2="${kx.toFixed(1)}" y2="${baseY - hSpike}" stroke="#A855F7" stroke-width="2" opacity="0.75"/>
          <text x="${kx.toFixed(1)}" y="${baseY + 12}" text-anchor="middle" fill="#C084FC" font-size="9" font-family="IBM Plex Mono">${kn > 0 ? `+${kn}` : kn}</text>`;
      }
    }
  }

  const tx = sx(targetThreshold);
  const cx = sx(center);
  const low80 = Math.max(isSkew ? 0 : -999, center - 1.28 * sigma).toFixed(1);
  const high80 = (center + 1.28 * sigma).toFixed(1);
  const targetLabel = isSpreadOrMl
    ? (targetThreshold === 0 ? "Win by 1+" : `Need ${targetThreshold > 0 ? `+${targetThreshold.toFixed(1)}` : targetThreshold.toFixed(1)}`)
    : `${winAbove ? "Over" : "Under"} ${targetThreshold.toFixed(1)}`;

  $("#visSimHeadline").textContent = `${fmtPct(prob, 1)} Chance to Cash · Proj ${center >= 0 && isSpreadOrMl ? "+" : ""}${center.toFixed(1)}`;
  $("#visRangeText").textContent = `80% Likely Range: ${low80} to ${high80}`;

  $("#visSimChart").innerHTML = `<svg viewBox="0 0 ${W} ${H}">
    <defs>
      <linearGradient id="areaHit" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="#34D399" stop-opacity="0.62"/><stop offset="100%" stop-color="#34D399" stop-opacity="0.06"/></linearGradient>
      <linearGradient id="areaMiss" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="#475569" stop-opacity="0.40"/><stop offset="100%" stop-color="#1E293B" stop-opacity="0.05"/></linearGradient>
    </defs>
    <path d="${areaPath(missPts)}" fill="url(#areaMiss)"/>
    <path d="${areaPath(hitPts)}" fill="url(#areaHit)"/>
    <path d="${strokePath}" fill="none" stroke="#E2E8F0" stroke-width="2" stroke-opacity="0.82"/>
    ${keyMarkersSvg}
    <line x1="${cx.toFixed(1)}" y1="${padT}" x2="${cx.toFixed(1)}" y2="${baseY}" stroke="#A855F7" stroke-width="1.5" stroke-dasharray="3 3" opacity="0.8"/>
    <line x1="${tx.toFixed(1)}" y1="15" x2="${tx.toFixed(1)}" y2="${baseY + 3}" stroke="#FACC15" stroke-width="2.2" stroke-dasharray="4 3"/>
    <text x="${Math.min(W - 60, Math.max(60, tx)).toFixed(1)}" y="11" text-anchor="middle" fill="#FACC15" font-size="10.5" font-weight="800" font-family="IBM Plex Mono">${esc(targetLabel)}</text>
    <text x="${padL}" y="${H - 6}" fill="#7C8CA3" font-size="10.5" font-family="IBM Plex Mono">${lo.toFixed(0)}</text>
    <text x="${Math.min(W - 60, Math.max(60, cx)).toFixed(1)}" y="${H - 6}" text-anchor="middle" fill="#C084FC" font-size="10.5" font-weight="700" font-family="IBM Plex Mono">Proj ${center.toFixed(1)}</text>
    <text x="${W - padR}" y="${H - 6}" text-anchor="end" fill="#7C8CA3" font-size="10.5" font-family="IBM Plex Mono">${hi.toFixed(0)}</text>
  </svg>`;

  $("#visMathFormula").classList.toggle("hidden", !state.showMath);
  $("#visMathFormula").textContent = `${sig.distType.toUpperCase()} (μ = ${center.toFixed(2)}, σ = ${sigma.toFixed(2)}) · P(Cash) = ${fmtPct(prob, 2)} · Fee Curve C(p) = p + ${state.theta}·p·(1-p)`;
}

/* ---------- Card 3: Sport-Native Deep Visual (NHL 7x7 Matrix, Tennis 3-Surface Court, Team Clash, Prop Yardage/Baseline) ---------- */

function renderBespokeDeepVisual(sig, adjMu, adjProb) {
  const box = $("#visDeepBody");
  const ey = $("#visDeepEyebrow");
  const ttl = $("#visDeepTitle");
  const badge = $("#visDeepBadge");
  if (!box) return;

  const sp = String(sig.sport || "NBA").toUpperCase();
  const v = sig.vis || {};

  // A) NHL GAME LINES -> Live 7x7 Bivariate Poisson Scoreline Probability Heatmap + Reg/OT Split!
  if (sp === "NHL" && sig.marketCat === "GAME_LINE" && v.lamHome && v.lamAway) {
    ey.textContent = "3 · NHL EXACT BIVARIATE POISSON SCORELINE MATRIX";
    ttl.textContent = `Exact Regulation Scoreline Heatmap (${v.awayAbbr || "AWY"} vs ${v.homeAbbr || "HME"})`;
    badge.textContent = `λ ${v.awayAbbr} ${Number(v.lamAway).toFixed(2)} · ${v.homeAbbr} ${Number(v.lamHome).toFixed(2)}`;

    const ph = exactPoissonPmf(v.lamHome, 6);
    const pa = exactPoissonPmf(v.lamAway, 6);
    let maxCell = 0;
    const grid = [];
    for (let h = 0; h <= 6; h++) {
      for (let a = 0; a <= 6; a++) {
        const pr = ph[h] * pa[a];
        if (pr > maxCell) maxCell = pr;
        let cashes = false;
        if (sig.marketType === "ML") {
          cashes = sig.side === "home" ? (h > a) : (a > h);
        } else if (sig.marketType === "Spread") {
          const margin = sig.side === "home" ? (h - a) : (a - h);
          cashes = (h !== a) ? (margin + Number(sig.lineVal) > 0) : (Number(sig.lineVal) > 1.0);
        } else {
          const finalTot = h + a + (h === a ? 1 : 0);
          cashes = sig.side === "over" ? (finalTot > Number(sig.lineVal)) : (finalTot < Number(sig.lineVal));
        }
        grid.push({ h, a, pr, cashes, isTie: h === a });
      }
    }

    let cellsHtml = `<div class="nhl-cell nhl-hdr">${esc(v.homeAbbr)}↓ ${esc(v.awayAbbr)}→</div>`;
    for (let a = 0; a <= 6; a++) cellsHtml += `<div class="nhl-cell nhl-hdr">${a}G</div>`;
    for (let h = 0; h <= 6; h++) {
      cellsHtml += `<div class="nhl-cell nhl-hdr">${h}G</div>`;
      for (let a = 0; a <= 6; a++) {
        const c = grid[h * 7 + a];
        const intensity = Math.min(0.88, 0.14 + (c.pr / (maxCell || 0.1)) * 0.74);
        const bg = c.cashes
          ? `rgba(52, 211, 153, ${intensity.toFixed(2)})`
          : (c.isTie && sig.marketType === "ML" ? `rgba(168, 85, 247, ${(intensity * 0.85).toFixed(2)})` : `rgba(30, 41, 59, ${(0.35 + intensity * 0.45).toFixed(2)})`);
        const fg = intensity > 0.48 ? "#070911" : "#E2E8F0";
        cellsHtml += `<div class="nhl-cell" style="background:${bg};color:${fg}" title="${v.homeAbbr} ${h} - ${v.awayAbbr} ${a}${c.isTie ? " (+1 OT/SO)" : ""}: ${(c.pr * 100).toFixed(1)}%">${(c.pr * 100).toFixed(1)}%</div>`;
      }
    }

    const pTie = Number(v.pTieReg || 0.21);
    const pHomeReg = Math.max(0.05, Math.min(0.90, grid.filter((x) => x.h > x.a).reduce((acc, x) => acc + x.pr, 0)));
    const pAwayReg = Math.max(0.05, 1 - pHomeReg - pTie);

    box.innerHTML = `
      <div class="deep-panel">
        <div class="deep-panel-title">Green Cells = Exact Scorelines That Cash "${esc(sig.pickLabel)}"</div>
        <div class="nhl-grid">${cellsHtml}</div>
      </div>
      <div class="deep-panel">
        <div class="deep-panel-title">60-Minute Regulation vs. OT/Shootout Breakdown</div>
        <div class="num-cell"><span class="num-lbl">${esc(sig.awayTeam)} Win in Regulation</span><span class="num-val mono">${fmtPct(pAwayReg, 1)}</span></div>
        <div class="num-cell"><span class="num-lbl">Tied After 60 Min (Goes to OT/SO · +1 Goal)</span><span class="num-val mono" style="color:var(--amethyst-hi)">${fmtPct(pTie, 1)}</span></div>
        <div class="num-cell"><span class="num-lbl">${esc(sig.homeTeam)} Win in Regulation</span><span class="num-val mono">${fmtPct(pHomeReg, 1)}</span></div>
        <p class="plain-note">Remember: NHL games tied after 3 periods ALWAYS end with a 1-goal margin (so -1.5 Puck Lines never cash in OT/SO, while Totals get +1 guaranteed goal).</p>
      </div>`;
    return;
  }

  // B) TENNIS ML -> 3-Surface Court Arena + Exact Markov Set-Score Probabilities!
  if (sp === "TENNIS" && v.surface) {
    ey.textContent = "3 · TENNIS 3-SURFACE COURT ADVANTAGE & SET MATRIX";
    ttl.textContent = `${sig.awayTeam} vs. ${sig.homeTeam} (${String(v.surface).toUpperCase()} · Best of ${v.bestOf || 3})`;
    badge.textContent = `${v.tour || "TOUR"} · ${String(v.surface).toUpperCase()}`;

    const surfaces = [
      { key: "hard", label: "HARD COURT", col: "#38BDF8", a: v.awayHard || v.awayElo, h: v.homeHard || v.homeElo },
      { key: "clay", label: "CLAY COURT", col: "#F97316", a: v.awayClay || v.awayElo, h: v.homeClay || v.homeElo },
      { key: "grass", label: "GRASS COURT", col: "#22C55E", a: v.awayGrass || v.awayElo, h: v.homeGrass || v.homeElo }
    ];
    const courtsHtml = surfaces.map((sf) => {
      const act = sf.key === v.surface;
      const diff = sf.h - sf.a;
      const edgeHolder = diff >= 0 ? sig.homeTeam.split(" ").pop() : sig.awayTeam.split(" ").pop();
      return `<div class="court-box ${act ? "is-active" : ""}">
        <div class="court-name" style="color:${sf.col}">${sf.label}${act ? " ★ ACTIVE" : ""}</div>
        <div class="mono" style="font-size:12.5px;">${esc(sig.awayTeam.split(" ").pop())}: <strong>${sf.a}</strong></div>
        <div class="mono" style="font-size:12.5px;">${esc(sig.homeTeam.split(" ").pop())}: <strong>${sf.h}</strong></div>
        <div class="muted" style="font-size:11px;">Edge: <strong style="color:#FFF">${esc(edgeHolder)} +${Math.abs(diff)} Elo</strong></div>
      </div>`;
    }).join("");

    // Exact Markov set-score distribution from calibrated match win prob
    const pMatch = Math.max(0.05, Math.min(0.95, Number(adjProb)));
    const isBo5 = Number(v.bestOf || 3) >= 5;
    let lo = 0.01, hi = 0.99;
    for (let i = 0; i < 28; i++) {
      const ps = 0.5 * (lo + hi);
      const val = isBo5 ? (ps * ps * ps * (10 - 15 * ps + 6 * ps * ps)) : (ps * ps * (3 - 2 * ps));
      if (val < pMatch) lo = ps; else hi = ps;
    }
    const ps = 0.5 * (lo + hi);
    const qs = 1 - ps;
    const setRows = isBo5
      ? [
          { lbl: `${sig.pickLabel.replace(" ML", "")} wins 3–0`, p: ps ** 3, hit: true },
          { lbl: `${sig.pickLabel.replace(" ML", "")} wins 3–1`, p: 3 * (ps ** 3) * qs, hit: true },
          { lbl: `${sig.pickLabel.replace(" ML", "")} wins 3–2`, p: 6 * (ps ** 3) * (qs ** 2), hit: true },
          { lbl: `Opponent wins`, p: 1 - pMatch, hit: false }
        ]
      : [
          { lbl: `${sig.pickLabel.replace(" ML", "")} wins 2–0 (Straight Sets)`, p: ps * ps, hit: true },
          { lbl: `${sig.pickLabel.replace(" ML", "")} wins 2–1 (3-Set Thriller)`, p: 2 * ps * ps * qs, hit: true },
          { lbl: `Opponent wins 2–1`, p: 2 * qs * qs * ps, hit: false },
          { lbl: `Opponent wins 2–0`, p: qs * qs, hit: false }
        ];

    box.innerHTML = `
      <div class="deep-panel">
        <div class="deep-panel-title">Surface Elo Comparison Across All 3 Court Types</div>
        <div class="court-grid">${courtsHtml}</div>
      </div>
      <div class="deep-panel">
        <div class="deep-panel-title">Exact Markov Set-Score Probabilities (Best of ${v.bestOf || 3})</div>
        ${setRows.map((r) => `
          <div style="display:flex;flex-direction:column;gap:4px;">
            <div style="display:flex;justify-content:space-between;font-size:12.5px;"><span>${esc(r.lbl)}</span><strong class="mono ${r.hit ? "pos" : "muted"}">${fmtPct(r.p, 1)}</strong></div>
            <div class="sp-perf-bar-bg"><div class="sp-perf-bar-fill" style="width:${(r.p * 100).toFixed(1)}%;background:${r.hit ? "var(--mint)" : "#475569"}"></div></div>
          </div>`).join("")}
      </div>`;
    return;
  }

  // C) PLAYER PROPS (NBA, NHL, NFL) -> Baseline vs Adjusted Target + Floor/Median/Ceiling Yardage/Stat Card!
  if (sig.marketCat === "PROP") {
    ey.textContent = `3 · ${sp} PLAYER PROP MATCHUP & RANGE PROFILE`;
    ttl.textContent = `${sig.playerName} — ${sig.statType} Projection vs. Target`;
    badge.textContent = `${v.sampleGames || "Rolling"}g SAMPLE`;

    const avg = Number(v.playerAvg ?? adjMu ?? 0);
    const proj = Number(adjMu ?? avg);
    const sigVal = Math.max(0.4, Number(sig.projSigma || 1));
    const floor25 = Math.max(0, proj - 0.67 * sigVal);
    const ceil85 = proj + 1.04 * sigVal;
    const wholeT = v.wholeTarget || Math.ceil(Number(sig.lineVal || 0.5));

    box.innerHTML = `
      <div class="deep-panel">
        <div class="deep-panel-title">Recent Average → Matchup-Adjusted Projection</div>
        <div class="nums-4" style="grid-template-columns:repeat(3,1fr);">
          <div class="num-cell"><span class="num-lbl">Rolling Avg</span><span class="num-val mono">${avg.toFixed(1)}</span></div>
          <div class="num-cell"><span class="num-lbl">Model Proj</span><span class="num-val mono" style="color:var(--amethyst-hi)">${proj.toFixed(1)}</span></div>
          <div class="num-cell"><span class="num-lbl">Target Line</span><span class="num-val mono" style="color:var(--gold)">${sig.side === "over" ? `${wholeT}+` : `< ${wholeT}`}</span></div>
        </div>
        <p class="plain-note">Facing <strong>${esc(v.oppName || "opponent")}</strong>${v.injBoost ? ` with an extra <strong>+${v.injBoost} ${esc(sig.statType)}</strong> teammate-out usage boost` : ""}. The model compares this adjusted expectation against the Polymarket ask with a 56%–84% market anchor.</p>
      </div>
      <div class="deep-panel">
        <div class="deep-panel-title">Expected Stat Percentiles (Floor · Median · Ceiling)</div>
        <div class="nums-4" style="grid-template-columns:repeat(3,1fr);">
          <div class="num-cell"><span class="num-lbl">25th Floor</span><span class="num-val mono muted">${floor25.toFixed(1)}</span></div>
          <div class="num-cell"><span class="num-lbl">Expected</span><span class="num-val mono pos">${proj.toFixed(1)}</span></div>
          <div class="num-cell"><span class="num-lbl">85th Ceiling</span><span class="num-val mono" style="color:var(--cyan)">${ceil85.toFixed(1)}</span></div>
        </div>
        <p class="plain-note">At a <strong>${fmtPct(adjProb, 1)}</strong> win chance, this prop cashes roughly <strong>${Math.round(adjProb * 10)} out of every 10</strong> times under identical conditions.</p>
      </div>`;
    return;
  }

  // D) TEAM GAME LINES (NBA, MCBB, CFB, NFL) -> Head-to-Head Offense vs Defense Clash + Scoreboard Duel!
  ey.textContent = `3 · ${sp} HEAD-TO-HEAD TEAM STRENGTH & SCORING CLASH`;
  ttl.textContent = `${sig.awayTeam} @ ${sig.homeTeam} — Offense vs. Defense Matchup`;
  badge.textContent = sig.projScore?.display || `${sp} ${sig.marketType}`;

  const aOff = Number(v.awayOff || 0), hOff = Number(v.homeOff || 0);
  const aDef = Number(v.awayDef || 0), hDef = Number(v.homeDef || 0);
  const aNet = Number(v.awayNet || 0), hNet = Number(v.homeNet || 0);
  const maxStat = Math.max(10, aOff, hOff, aDef, hDef);

  const statBar = (lbl, val, col) => `
    <div style="display:flex;flex-direction:column;gap:3px;">
      <div style="display:flex;justify-content:space-between;font-size:12px;"><span>${esc(lbl)}</span><strong class="mono">${val.toFixed(1)}</strong></div>
      <div class="sp-perf-bar-bg"><div class="sp-perf-bar-fill" style="width:${Math.min(100, (val / maxStat) * 100).toFixed(1)}%;background:${col}"></div></div>
    </div>`;

  box.innerHTML = `
    <div class="deep-panel">
      <div class="deep-panel-title">Offense vs. Defense Scoring Profile (PPG)</div>
      ${aOff > 0 ? statBar(`${sig.awayTeam} Offense`, aOff, "var(--cyan)") : ""}
      ${hDef > 0 ? statBar(`${sig.homeTeam} Defense Allowed`, hDef, "rgba(148,163,184,0.65)") : ""}
      ${hOff > 0 ? statBar(`${sig.homeTeam} Offense`, hOff, "var(--amethyst)") : ""}
      ${aDef > 0 ? statBar(`${sig.awayTeam} Defense Allowed`, aDef, "rgba(148,163,184,0.65)") : ""}
    </div>
    <div class="deep-panel">
      <div class="deep-panel-title">SOS Net Rating &amp; Projected Final Score</div>
      <div class="nums-4" style="grid-template-columns:repeat(2,1fr);">
        <div class="num-cell"><span class="num-lbl">${esc(v.awayAbbr || "Away")} SOS Net</span><span class="num-val mono ${aNet >= 0 ? "pos" : "neg"}">${aNet >= 0 ? "+" : ""}${aNet.toFixed(1)}</span></div>
        <div class="num-cell"><span class="num-lbl">${esc(v.homeAbbr || "Home")} SOS Net</span><span class="num-val mono ${hNet >= 0 ? "pos" : "neg"}">${hNet >= 0 ? "+" : ""}${hNet.toFixed(1)}</span></div>
      </div>
      <div class="num-cell" style="align-items:center;text-align:center;padding:12px;">
        <span class="num-lbl">CALIBRATED SCOREBOARD PROJECTION</span>
        <span class="num-val mono" style="font-size:17px;color:var(--cyan);margin-top:3px;">${esc(sig.projScore?.display || `${sig.awayTeam} @ ${sig.homeTeam}`)}</span>
      </div>
    </div>`;
}

/* ---------- Card 4: Plain-English Tug-of-War Factor Breakdown ---------- */

function factorUnitForSignal(sig, label) {
  const lbl = String(label || "").toLowerCase();
  if (lbl.includes("market anchor")) return "% pull";
  if (sig.marketCat === "PROP") return ` ${sig.statType || ""}`;
  if (sig.sport === "NHL") return " goals";
  if (sig.sport === "TENNIS") return " Elo pts";
  return " pts";
}

function renderPlainEnglishFactors(sig, adjProb, activeAsk, effCost, vCls) {
  const hasWhatIf = Boolean(sig.whatIf && sig.whatIf.label);
  $("#visWhatIfWrap").classList.toggle("hidden", !hasWhatIf);
  if (hasWhatIf) {
    $("#visWhatIfLabel").textContent = sig.whatIf.label;
    $("#visWhatIfToggle").checked = state.whatIfActive;
  }

  const facs = Array.isArray(sig.factors) ? sig.factors : [];
  const helpers = facs.filter((f) => Number(f.impactPts || 0) > 0.05).sort((a, b) => b.impactPts - a.impactPts);
  const hurters = facs.filter((f) => Number(f.impactPts || 0) < -0.05).sort((a, b) => a.impactPts - b.impactPts);

  const storyEl = $("#visEdgeStory");
  if (storyEl) {
    const mainPro = helpers[0] ? `<strong>${esc(helpers[0].label)}</strong> (${esc(helpers[0].detail || "")})` : "balanced matchup numbers";
    const mainCon = hurters[0] ? ` The main counter-force is <strong>${esc(hurters[0].label)}</strong> (${esc(hurters[0].detail || "")}).` : "";
    storyEl.innerHTML = vCls.playable
      ? `<strong>Why ${esc(sig.pickLabel)} is a ${esc(vCls.tier)}:</strong> The model prices this at <strong>${fmtPct(adjProb, 1)}</strong> vs. Polymarket's <strong>${fmtPct(activeAsk, 1)}</strong> ask (${fmtSignedPct(vCls.edge, 1)} after fees), driven primarily by ${mainPro}.${mainCon}`
      : `<strong>Why ${esc(sig.pickLabel)} is a PASS right now:</strong> Even though ${mainPro} leans this way, the model's <strong>${fmtPct(adjProb, 1)}</strong> win chance isn't high enough to beat the <strong>${fmtPct(effCost, 1)}</strong> fee-adjusted cost.${mainCon}`;
  }

  if ($("#visEdgeHeadline")) {
    $("#visEdgeHeadline").textContent = `What Helps vs. Hurts "${sig.pickLabel}"`;
  }

  const maxAbs = Math.max(1.5, ...facs.map((f) => Math.abs(Number(f.impactPts || 0))));
  $("#visFactorsList").innerHTML = facs.map((f) => {
    const v = Number(f.impactPts || 0);
    const halfPct = Math.min(50, Math.max(3, (Math.abs(v) / maxAbs) * 50));
    const isPos = v > 0.04;
    const isNeg = v < -0.04;
    const dirCls = isPos ? "help" : (isNeg ? "hurt" : "flat");
    const dirTxt = isPos ? "HELPS YOUR PICK" : (isNeg ? "HURTS YOUR PICK" : "NEUTRAL");
    const unit = factorUnitForSignal(sig, f.label);
    const magStr = Math.abs(v) < 0.05 ? "0.0" : `${v > 0 ? "+" : ""}${v.toFixed(2)}${unit}`;

    return `<div class="fac-row">
      <div class="fac-top">
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
          <span class="fac-dir-pill ${dirCls}">${dirTxt}</span>
          <strong style="color:#FFF">${esc(f.label)}</strong>
          <span class="muted">· ${esc(f.detail || "")}</span>
        </div>
        <span class="mono ${isPos ? "pos" : (isNeg ? "neg" : "muted")}" style="font-weight:800;">${esc(magStr)}</span>
      </div>
      <div class="tug-track">
        <div class="tug-center"></div>
        ${isPos ? `<div class="tug-fill-pos" style="width:${halfPct.toFixed(1)}%"></div>` : ""}
        ${isNeg ? `<div class="tug-fill-neg" style="width:${halfPct.toFixed(1)}%"></div>` : ""}
      </div>
    </div>`;
  }).join("");
}

function renderSlateMap(signals) {
  const plotted = signals.filter((s) => s.pmAsk != null && isFinite(s.pmAsk));
  $("#visMapMeta").textContent = `${plotted.length} priced markets plotted`;
  const box = $("#visMapSvg");
  if (!plotted.length) {
    box.innerHTML = `<div class="empty-card">No live Polymarket US asks available to plot yet.</div>`;
    return;
  }

  const W = 760, H = 310, padL = 56, padR = 24, padT = 20, padB = 36;
  const maxE = Math.max(0.12, ...plotted.map((s) => Math.abs(s.liveEdge)));
  const minE = -Math.min(0.08, maxE);
  const sx = (p) => padL + ((Math.max(0.05, Math.min(0.95, p)) - 0.05) / 0.9) * (W - padL - padR);
  const sy = (e) => padT + (1 - ((Math.max(minE, Math.min(maxE, e)) - minE) / (maxE - minE))) * (H - padT - padB);
  const yZero = sy(0);
  const yPlay = sy(0.015);

  const dots = plotted.map((s) => {
    const col = s.liveTier === "ABSOLUTELY MENTAL" ? "#FACC15" : (s.liveTier === "MENTAL" ? "#A855F7" : (s.liveTier === "REASONABLE EDGE" ? "#34D399" : (s.liveTier === "SMALL EDGE" ? "#38BDF8" : "#64748B")));
    return `<g class="map-dot" data-map-pick="${esc(s.sigKey)}" style="cursor:pointer">
      <circle cx="${sx(s.modelProb).toFixed(1)}" cy="${sy(s.liveEdge).toFixed(1)}" r="${s.liveTier === "PASS" ? 4.5 : 7.5}" fill="${col}" stroke="#070911" stroke-width="1.5"/>
      <title>${esc(`[${s.sport}] ${s.pickLabel} · Win ${fmtPct(s.modelProb, 1)} · Edge ${fmtSignedPct(s.liveEdge, 1)} (${s.liveTier})`)}</title>
    </g>`;
  }).join("");

  box.innerHTML = `<svg viewBox="0 0 ${W} ${H}">
    <rect x="${padL}" y="${padT}" width="${W - padL - padR}" height="${Math.max(0, yPlay - padT).toFixed(1)}" fill="rgba(52,211,153,0.07)"/>
    <line x1="${padL}" y1="${yPlay.toFixed(1)}" x2="${W - padR}" y2="${yPlay.toFixed(1)}" stroke="#34D399" stroke-width="1.2" stroke-dasharray="5 4"/>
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

/* ==================== TAB 4: CATEGORIZED & SORTABLE SHOCKS ==================== */

function renderShocks() {
  const allShocks = getPreGameSlate().shocks;
  const statusRank = (st) => st === "OUT" ? 1 : (st === "DOUBTFUL" ? 2 : 3);
  const normImpact = (sh) => {
    const raw = Math.abs(Number(sh.impactMag ?? sh.spreadDelta ?? 0));
    return sh.sport === "NHL" ? raw * 7.5 : raw; // Normalize NHL goals vs NBA/NFL points for cross-sport sorting!
  };

  const filtered = allShocks
    .filter((sh) => {
      if (state.shocksSportFilter !== "ALL" && sh.sport !== state.shocksSportFilter) return false;
      if (state.shocksStatusFilter !== "ALL" && sh.status !== state.shocksStatusFilter) return false;
      return true;
    })
    .sort((a, b) => {
      if (state.shocksSortBy === "OUT_FIRST") {
        return (statusRank(a.status) - statusRank(b.status)) || (normImpact(b) - normImpact(a));
      }
      if (state.shocksSortBy === "TIME") {
        return (Number(a.startMs || 9e15) - Number(b.startMs || 9e15)) || (normImpact(b) - normImpact(a));
      }
      if (state.shocksSortBy === "SPORT") {
        return String(a.sport).localeCompare(String(b.sport)) || (normImpact(b) - normImpact(a));
      }
      return (normImpact(b) - normImpact(a)) || (statusRank(a.status) - statusRank(b.status));
    });

  if ($("#shocksCountPill")) {
    $("#shocksCountPill").textContent = `${filtered.length} of ${allShocks.length} shocks`;
  }

  const box = $("#shocksContainer");
  if (!filtered.length) {
    box.innerHTML = `<div class="empty-card">${allShocks.length ? "No shocks match your current sport/status filter." : "No high-impact pre-game injury or rotation shocks flagged across active sports right now."}</div>`;
    return;
  }

  box.innerHTML = filtered.map((sh) => {
    const sevCls = sh.status === "OUT" ? "tp-abs" : (sh.status === "DOUBTFUL" ? "tp-mental" : "tp-small");
    const mag = Math.abs(Number(sh.impactMag ?? sh.spreadDelta ?? 0));
    const unit = sh.impactUnit || (sh.sport === "NHL" ? "goals" : "pts");
    const winPct = Math.abs(Number(sh.winShiftPct ?? sh.mlDelta ?? 0)) * 100;
    const oppName = sh.oppTeam || String(sh.matchup || "").replace(sh.team || "", "").replace(/\s*(at|vs\.?|@)\s*/i, "").trim() || "Opponent";
    const tmHtml = (sh.teammates || []).map((t) => `<span class="tm-chip">${esc(t.player)} ${esc(t.boostLabel)}</span>`).join("");

    return `<article class="sig-card ${sh.severity === "HIGH" ? "is-mental" : ""}">
      <div class="card-head">
        <div class="card-tags">
          <span class="league-chip">${sportLogoHtml(sh.sport)}<span>${esc(sh.sport)}</span></span>
          <span class="cat-chip">${esc(sh.team)}</span>
          ${sh.timeStr ? `<span class="time-chip">${esc(sh.timeStr)}</span>` : ""}
        </div>
        <span class="tier-pill ${sevCls}">${esc(sh.status)}</span>
      </div>

      <div class="pick-row">
        <div class="pick-title">${esc(sh.playerName)} <span class="muted" style="font-size:13.5px;">${esc(sh.position)}</span></div>
        <span class="mono neg" style="font-weight:800;font-size:13.5px;">-${mag.toFixed(unit === "goals" ? 2 : 1)} ${esc(unit)}</span>
      </div>

      <div class="shock-impact-box">
        <div class="shock-side hurt">
          <span class="shock-side-lbl neg">TEAM HURT</span>
          <span class="shock-side-val">${esc(sh.team)} (-${mag.toFixed(unit === "goals" ? 2 : 1)} ${esc(unit)})</span>
        </div>
        <div class="shock-side help">
          <span class="shock-side-lbl pos">OPPONENT BOOST</span>
          <span class="shock-side-val">${esc(oppName)} (+${winPct.toFixed(1)}% win)</span>
        </div>
      </div>

      <p class="plain-note">${esc(sh.summary)}</p>

      ${tmHtml ? `<div><div class="mini-lbl" style="margin-bottom:6px;">TEAMMATES EXPECTED TO GAIN USAGE</div><div class="teammate-list">${tmHtml}</div></div>` : ""}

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

/* ==================== RESULTS TAB VISUALS SUITE ==================== */

function renderLabVisuals(r) {
  // 1) Cumulative Flat-Unit Equity Curve
  const eqBox = $("#labEquitySvg");
  const eqMeta = $("#labEquityMeta");
  const curve = Array.isArray(r.equityCurve) ? r.equityCurve : [];
  if (eqBox) {
    if (curve.length < 2) {
      if (eqMeta) eqMeta.textContent = `${curve.length} settled · Builds automatically overnight`;
      eqBox.innerHTML = `<div style="padding:26px 12px;text-align:center;color:var(--muted);font-size:13px;">
        Your cumulative flat-unit P&amp;L curve will plot here automatically as locked picks grade overnight (<strong>${r.pending || 0}</strong> pending).
      </div>`;
    } else {
      const lastU = curve[curve.length - 1].cumUnits;
      if (eqMeta) eqMeta.innerHTML = `<strong class="${lastU >= 0 ? "pos" : "neg"}">${lastU >= 0 ? "+" : ""}${lastU.toFixed(2)}u</strong> across ${curve.length} settled`;
      const W = 540, H = 195, padL = 44, padR = 16, padT = 18, padB = 26;
      const ys = [0, ...curve.map((p) => p.cumUnits)];
      const minY = Math.min(-0.5, ...ys), maxY = Math.max(0.5, ...ys);
      const sx = (i) => padL + (i / curve.length) * (W - padL - padR);
      const sy = (v) => padT + (1 - (v - minY) / (maxY - minY || 1)) * (H - padT - padB);
      const y0 = sy(0);
      const pts = [{ n: 0, cumUnits: 0 }, ...curve];
      const linePath = pts.map((p, i) => `${i === 0 ? "M" : "L"} ${sx(i).toFixed(1)} ${sy(p.cumUnits).toFixed(1)}`).join(" ");
      const fillPath = `${linePath} L ${sx(curve.length).toFixed(1)} ${y0.toFixed(1)} L ${sx(0).toFixed(1)} ${y0.toFixed(1)} Z`;
      const col = lastU >= 0 ? "#34D399" : "#F43F5E";
      eqBox.innerHTML = `<svg viewBox="0 0 ${W} ${H}">
        <line x1="${padL}" y1="${y0.toFixed(1)}" x2="${W - padR}" y2="${y0.toFixed(1)}" stroke="#334155" stroke-dasharray="4 3"/>
        <path d="${fillPath}" fill="${col}" opacity="0.16"/>
        <path d="${linePath}" fill="none" stroke="${col}" stroke-width="2.4"/>
        <circle cx="${sx(curve.length).toFixed(1)}" cy="${sy(lastU).toFixed(1)}" r="4.5" fill="${col}"/>
        <text x="${padL - 6}" y="${(y0 + 4).toFixed(1)}" text-anchor="end" fill="#94A3B8" font-size="10.5" font-family="IBM Plex Mono">0u</text>
        <text x="${padL - 6}" y="${padT + 4}" text-anchor="end" fill="#34D399" font-size="10.5" font-family="IBM Plex Mono">+${maxY.toFixed(1)}u</text>
        <text x="${padL - 6}" y="${H - padB + 4}" text-anchor="end" fill="#F43F5E" font-size="10.5" font-family="IBM Plex Mono">${minY.toFixed(1)}u</text>
        <text x="${(W / 2).toFixed(1)}" y="${H - 6}" text-anchor="middle" fill="#7C8CA3" font-size="10.5" font-family="IBM Plex Mono">Settled Picks (1 → ${curve.length})</text>
      </svg>`;
    }
  }

  // 2) Sport-by-Sport Performance Bars (with Official League Logos!)
  const spBox = $("#labSportPerfSvg");
  if (spBox) {
    const list = r.sportSummary || [];
    spBox.innerHTML = list.map((s) => {
      const tot = Number(s.wins || 0) + Number(s.losses || 0);
      const wp = tot ? (s.wins / tot) : null;
      const barW = wp != null ? Math.max(8, wp * 100) : 0;
      const barCol = wp == null ? "#334155" : (wp >= 0.54 ? "var(--mint)" : (wp >= 0.48 ? "var(--amethyst)" : "var(--rose)"));
      const roiStr = s.flatRoi != null ? fmtSignedPct(s.flatRoi, 1) : "—";
      return `<div class="sp-perf-row">
        <div style="display:flex;align-items:center;gap:7px;font-weight:700;">${sportLogoHtml(s.sport || s.id)}<span>${esc(s.sport || s.id)}</span></div>
        <div class="sp-perf-bar-bg"><div class="sp-perf-bar-fill" style="width:${barW.toFixed(1)}%;background:${barCol}"></div></div>
        <div class="mono" style="font-size:11.5px;text-align:right;">
          ${tot ? `${s.wins}-${s.losses} · <strong class="${(s.flatRoi || 0) >= 0 ? "pos" : "neg"}">${roiStr}</strong>` : `<span class="muted">0-0 (${s.pending || 0}p)</span>`}
        </div>
      </div>`;
    }).join("");
  }

  // 3) Model Calibration Reliability Curve (Predicted Win % vs Actual Win %)
  const calBox = $("#labCalSvg");
  const buckets = Array.isArray(r.calibrationBuckets) ? r.calibrationBuckets : [];
  if (calBox) {
    const populated = buckets.filter((b) => b.n >= 1);
    const W = 760, H = 205, padL = 54, padR = 26, padT = 18, padB = 34;
    const sx = (p) => padL + ((Math.max(0.20, Math.min(0.90, p)) - 0.20) / 0.70) * (W - padL - padR);
    const sy = (p) => padT + (1 - (Math.max(0.0, Math.min(1.0, p)))) * (H - padT - padB);
    const ptsSvg = populated.map((b) => {
      const cx = sx(b.avgPred), cy = sy(b.actualWin);
      const rDot = Math.min(11, 5 + Math.sqrt(b.n));
      return `<g>
        <circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="${rDot.toFixed(1)}" fill="#A855F7" stroke="#FFF" stroke-width="1.5"/>
        <text x="${cx.toFixed(1)}" y="${(cy - rDot - 5).toFixed(1)}" text-anchor="middle" fill="#E2E8F0" font-size="10.5" font-weight="700" font-family="IBM Plex Mono">${fmtPct(b.actualWin, 0)} (n=${b.n})</text>
      </g>`;
    }).join("");
    const connectPath = populated.length >= 2
      ? `<path d="${populated.map((b, i) => `${i === 0 ? "M" : "L"} ${sx(b.avgPred).toFixed(1)} ${sy(b.actualWin).toFixed(1)}`).join(" ")}" fill="none" stroke="#C084FC" stroke-width="2"/>`
      : "";

    calBox.innerHTML = `<svg viewBox="0 0 ${W} ${H}">
      <line x1="${sx(0.20).toFixed(1)}" y1="${sy(0.20).toFixed(1)}" x2="${sx(0.90).toFixed(1)}" y2="${sy(0.90).toFixed(1)}" stroke="#34D399" stroke-width="1.5" stroke-dasharray="6 4" opacity="0.7"/>
      <text x="${(W - padR - 4).toFixed(1)}" y="${(sy(0.90) + 14).toFixed(1)}" text-anchor="end" fill="#34D399" font-size="10.5" font-family="IBM Plex Mono">Perfect 45° Calibration</text>
      ${connectPath}${ptsSvg}
      ${!populated.length ? `<text x="${(W / 2).toFixed(1)}" y="${(H / 2).toFixed(1)}" text-anchor="middle" fill="#8492A8" font-size="13" font-family="Inter,sans-serif">Calibration dots appear automatically once locked picks settle across probability tiers.</text>` : ""}
      <text x="${padL - 8}" y="${padT + 4}" text-anchor="end" fill="#7C8CA3" font-size="10.5" font-family="IBM Plex Mono">100%</text>
      <text x="${padL - 8}" y="${sy(0.50).toFixed(1)}" text-anchor="end" fill="#7C8CA3" font-size="10.5" font-family="IBM Plex Mono">50%</text>
      <text x="${padL - 8}" y="${H - padB + 4}" text-anchor="end" fill="#7C8CA3" font-size="10.5" font-family="IBM Plex Mono">0%</text>
      <text x="${(W / 2).toFixed(1)}" y="${H - 8}" text-anchor="middle" fill="#7C8CA3" font-size="11" font-family="IBM Plex Mono">Model Predicted Win Probability (20% → 90%)</text>
    </svg>`;
  }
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

  renderLabVisuals(r);

  // 1) Granular Per-Sport Category & Subcategory Breakdown (strictly separated by sport!)
  const reg = state.board?.sports || [];
  const breakdownMap = r.sportBreakdown || {};
  const sportList = reg.length ? reg : Object.values(breakdownMap).map((x) => ({ id: x.sport, name: x.name, color: "#64748B", active: x.active }));

  if (!breakdownMap[state.labBreakdownSport]) state.labBreakdownSport = "NBA";
  $("#labBreakdownSports").innerHTML = sportList.map((sp) => `
    <button class="sp-pill ${state.labBreakdownSport === sp.id ? "active" : ""} ${sp.active ? "" : "soon"}" data-lab-sport="${esc(sp.id)}">
      ${sportLogoHtml(sp.id)}<span>${esc(sp.name)}</span>${sp.active ? "" : " · Soon"}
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
          ${sportLogoHtml(s.sport)}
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

  $$("#shocksStatusCtrl .seg").forEach((btn) => btn.addEventListener("click", () => {
    $$("#shocksStatusCtrl .seg").forEach((x) => x.classList.remove("active"));
    btn.classList.add("active");
    state.shocksStatusFilter = btn.dataset.shstatus;
    renderShocks();
  }));

  $("#shocksSortSelect")?.addEventListener("change", (e) => {
    state.shocksSortBy = e.target.value;
    renderShocks();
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
