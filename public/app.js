/**
 * public/app.js - Mental Models V5.0.0 Client (6-Sport Visuals Studio + Open ROI Results Lab)
 */

const state = {
  tab: "board",
  theta: 0.11,
  sportFilter: "ALL",
  boardViewMode: "CARDS",
  boardNuggetsOpen: true,
  catFilter: "GAME_LINE",
  subcatFilter: "ALL",
  sideFilter: "ALL",
  sortBy: "EDGE",
  propsSportFilter: "ALL",
  propsStatFilter: "ALL",
  propsSideFilter: "ALL",
  propsSortBy: "EDGE",
  propsTierFilter: "ALL",
  propsShowPass: false,
  propsSearch: "",
  f100SportFilter: "ALL",
  f100StatFilter: "ALL",
  f100MinStreak: 3,
  f100SideFilter: "ALL",
  f100SortBy: "STREAK_DESC",
  f100EdgeOnly: false,
  f100Search: "",
  prevTab: "board",
  prevScrollY: 0,
  shocksSportFilter: "ALL",
  shocksStatusFilter: "ALL",
  shocksFreshFilter: "ALL",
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
  labSubtab: "OVERVIEW",
  labAccScope: "GAMES",
  labAccMetric: "MARGIN",
  labAccSort: "NEWEST",
  labSport: "ALL",
  labDate: "ALL",
  labCat: "ALL",
  labSubcat: "ALL",
  labTier: "ALL",
  labSide: "ALL",
  labSearch: "",
  labRes: "ALL",
  labProfitMode: "CUMULATIVE",
  labCompareGroup: "SPORT",
  labGenSport: "NBA",
  labSubcatSort: "ROI",
  labLedgerSort: "NEWEST",
  boardBetReadyOnly: false,
  propsBetReadyOnly: false,
  boardSavedOnly: false,
  propsSavedOnly: false,
  savedKeys: (() => { try { return new Set(JSON.parse(localStorage.getItem("mm_saved_v1") || "[]")); } catch { return new Set(); } })(),
  bankroll: (() => { try { const v = Number(localStorage.getItem("mm_bankroll_v1") || "0"); return isFinite(v) && v > 0 ? v : 0; } catch { return 0; } })(),
  lastFetchAt: 0,
  boardLimit: 0,
  propsLimit: 0,
  f100Limit: 0,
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
  if (!b) return { matchups: [], signals: [], shocks: [], perfectForm: [] };
  const matchups = (b.matchups || []).filter((g) => isClientPreGame(g.startMs, g.status));
  const preKeys = new Set(matchups.map((g) => g.gameKey));
  const signals = (b.signals || []).filter((s) => !s.isStarted && isClientPreGame(s.startMs, "pre") && preKeys.has(s.gameKey));
  const shocks = (b.shocks || []).filter((sh) => preKeys.has(sh.gameKey));
  let perfectForm = (b.perfectForm || []).filter((pf) => !pf.isStarted && isClientPreGame(pf.startMs, "pre") && preKeys.has(pf.gameKey));
  // Fallback before first v4.6.0 scan runs: derive 3+ consecutive streaks directly from existing `signals` pLast10!
  if (!perfectForm.length && signals.length) {
    const derived = [];
    for (const s of signals) {
      if (s.marketCat !== "PROP") continue;
      const logs = Array.isArray(s.vis?.pLast10) ? s.vis.pLast10 : [];
      if (logs.length < 3) continue;
      let stk = 0;
      for (let i = logs.length - 1; i >= 0; i--) { if (logs[i].hit === 1) stk++; else break; }
      if (stk >= 3) {
        derived.push({ ...s, pfKey: `${s.sigKey}|PF`, streakLen: stk, totalGames: logs.length });
      }
    }
    perfectForm = derived;
  }
  return { matchups, signals, shocks, perfectForm };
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
    return `<span class="sp-logo-wrap"><img class="sp-logo-img" src="${esc(url)}" alt="${esc(id)}" loading="lazy" decoding="async" referrerpolicy="no-referrer" onerror="this.parentElement.innerHTML='${fb}'" /></span>`;
  }
  return `<span class="sp-logo-wrap">${sportFallbackSvg(id)}</span>`;
}

function formatBetStatePhrase(tier) {
  const t = String(tier || "").toUpperCase();
  if (t === "ABSOLUTELY MENTAL") return { phrase: "Bet The Absolutely Mental State Of This", cls: "br-abs" };
  if (t === "MENTAL") return { phrase: "Bet The Mental State Of This", cls: "br-mental" };
  if (t === "REASONABLE EDGE") return { phrase: "Bet The Reasonable State Of This", cls: "br-reas" };
  if (t === "SMALL EDGE") return { phrase: "Bet The Small State Of This", cls: "br-small" };
  return null;
}

/**
 * Returns the green-light Bet-Ready callout ONLY when a pick is:
 *  1) Pre-game and actively playable (NEVER a PASS — if price ran past Max Buy, returns null!)
 *  2) Verified inside the lock window (officially LOCKED in public_record on the same side,
 *     OR verified inside the sport's T-XXm lock window with tight live BBO when user lowered fee tier)
 */
function getBetReadyBannerInfo(s, override = null) {
  if (!s || s.isStarted) return null;
  const playable = override ? Boolean(override.playable) : Boolean(s.livePlayable);
  const tier = override ? override.tier : s.liveTier;
  if (!playable || !tier || tier === "PASS") return null;

  const phraseObj = formatBetStatePhrase(tier);
  if (!phraseObj) return null;

  const ask = override ? Number(override.ask) : Number(s.pmAsk);
  if (!isFinite(ask) || ask <= 0.01 || ask >= 0.99) return null;

  const st = String(s.lockState || "");
  if (st === "WIDE_BOOK" || st === "UNVERIFIED_BOOK" || st === "TOO_LATE" || st === "STARTED") return null;
  if (s.lockSlotSideMismatch) return null;

  const pol = state.board?.lockPolicies?.[s.sport];
  const minsToTip = s.startMs ? ((Number(s.startMs) - Date.now()) / 60000) : 999;
  const maxSp = s.marketCat === "PROP" ? (pol?.maxSpreadProp ?? 0.06) : (pol?.maxSpreadLine ?? 0.05);
  const hasTightBbo = s.pmSpread != null && isFinite(Number(s.pmSpread)) && Number(s.pmSpread) <= maxSp;
  const inWindow = Boolean(pol && minsToTip <= pol.windowOpenMin && minsToTip > pol.windowCloseMin);
  const maxBuy = calcMaxBuy(override ? override.modelProb : s.modelProb, state.theta);

  if (st === "LOCKED") {
    let sub = `Verified & Locked · Buy ≤ ${fmtPct(maxBuy, 1)}`;
    if (s.lockReason === "SHOCK_FAST_TRACK") sub = `Verified Shock Lock · Buy ≤ ${fmtPct(maxBuy, 1)}`;
    else if (s.isSlotDuplicate && s.lockedLineVal != null) sub = `Locked (${s.lockedLineVal}) · Still Playable · Buy ≤ ${fmtPct(maxBuy, 1)}`;
    return { ...phraseObj, sub };
  }

  // Lower user fee tier (e.g., API 0.0695 / Rebate 0.021) inside active lock window with tight verified BBO
  if (state.theta < 0.11 && inWindow && hasTightBbo && (!st || st === "PASS")) {
    return { ...phraseObj, sub: `Verified T-${pol.windowOpenMin}m (Tier ${state.theta}) · Buy ≤ ${fmtPct(maxBuy, 1)}` };
  }

  return null;
}

function renderBetReadyBannerHtml(s, override = null) {
  const info = getBetReadyBannerInfo(s, override);
  if (!info) return "";
  return `<div class="bet-ready-banner ${info.cls}">
    <span class="bet-ready-main"><span class="bet-ready-dot"></span>${esc(info.phrase)}</span>
    <span class="bet-ready-sub">${esc(info.sub)}</span>
  </div>`;
}

function renderLockPill(s) {
  if (!s || s.isStarted) return "";
  let st = s.lockState || "";
  let lbl = s.lockLabel || st;
  let det = s.lockDetail || "";

  // If pick locked earlier at a better ask but live price moved past Max Buy -> warn clearly!
  if (st === "LOCKED" && !s.livePlayable) {
    return `<span class="lock-pill lp-warn" title="Locked earlier into public record, but current Polymarket ask moved past Max Buy — do not chase">LOCKED EARLIER · PRICE MOVED</span>`;
  }

  // If user lowered fee tier locally so a PASS play became playable, show fee-tier watch status
  if ((!st || st === "PASS") && s.liveTier && s.liveTier !== "PASS" && s.pmAsk != null) {
    const pol = state.board?.lockPolicies?.[s.sport];
    const br = getBetReadyBannerInfo(s);
    if (br) {
      st = "LOCKED";
      lbl = `TIER ${state.theta} · VERIFIED`;
      det = "Verified inside lock window at your selected fee tier";
    } else {
      st = "WATCHING";
      lbl = pol ? `TIER ${state.theta} · LOCKS T-${pol.windowOpenMin}m` : "WATCHING";
      det = "Actionable at your selected fee tier (public record locks on App 0.11 baseline)";
    }
  }
  if (!st || st === "PASS" || st === "NO_PRICE" || st === "STARTED") return "";
  const cls = st === "LOCKED" ? "lp-locked"
    : (st === "CONFIRMING" ? "lp-confirm"
    : ((st === "WIDE_BOOK" || st === "UNVERIFIED_BOOK") ? "lp-warn" : "lp-watch"));
  return `<span class="lock-pill ${cls}" title="${esc(det)}">${esc(lbl)}</span>`;
}

function renderTimeChip(startMs, timeStr, sport = "") {
  const baseTxt = timeStr || "";
  const ms = Number(startMs || 0);
  if (!ms) return baseTxt ? `<span class="time-chip">${esc(baseTxt)}</span>` : "";
  const minsLeft = Math.round((ms - Date.now()) / 60000);
  if (minsLeft <= 0 || minsLeft > 120) {
    return `<span class="time-chip">${esc(baseTxt)}</span>`;
  }
  const pol = state.board?.lockPolicies?.[sport];
  const winOpen = pol?.windowOpenMin ?? 30;
  const inLockWin = minsLeft <= winOpen;
  const cdStr = minsLeft >= 60 ? `in ${Math.floor(minsLeft / 60)}h ${minsLeft % 60}m` : `in ${minsLeft}m`;
  const cls = inLockWin ? "in-window" : "soon-tip";
  const tipTitle = inLockWin
    ? `Inside ${sport} lock window (opens T-${winOpen}m)`
    : `Starts ${cdStr} · Lock window opens T-${winOpen}m`;
  return `<span class="time-chip ${cls}" title="${esc(tipTitle)}">${esc(baseTxt)} · ${esc(cdStr)}</span>`;
}

function logoHtml(url, name) {
  const init = String(name || "MM").split(/\s+/).map((w) => w[0] || "").join("").toUpperCase().replace(/[^A-Z0-9]/g, "").slice(0, 3) || "MM";
  if (url && /^https:\/\//i.test(url)) {
    return `<img src="${esc(url)}" alt="${esc(name)}" loading="lazy" decoding="async" referrerpolicy="no-referrer" onerror="this.replaceWith(document.createTextNode('${init}'))" />`;
  }
  return esc(init);
}

function playerHeadshotUrl(sport, playerId) {
  const id = String(playerId || "").replace(/[^0-9]/g, "");
  if (!id) return "";
  const sp = String(sport || "").toLowerCase();
  if (sp !== "nba" && sp !== "nhl" && sp !== "nfl") return "";
  return `https://a.espncdn.com/i/headshots/${sp}/players/full/${id}.png`;
}

function playerAvatarHtml(sig, sizeCls = "") {
  const name = String(sig?.playerName || "Player");
  const init = name.split(/\s+/).filter(Boolean).map((w) => w[0] || "").join("").toUpperCase().replace(/[^A-Z0-9]/g, "").slice(0, 2) || "PL";
  const directHs = (sig?.headshotUrl && /^https:\/\//i.test(sig.headshotUrl)) ? sig.headshotUrl : "";
  const url = directHs || playerHeadshotUrl(sig?.sport, sig?.playerId);
  const teamLogo = sig?.playerTeamLogo || (sig?.playerIsHome ? sig?.homeLogo : sig?.awayLogo) || "";
  const teamAbbr = sig?.playerTeam || "";
  const inner = url
    ? `<img class="player-avatar-img" src="${esc(url)}" alt="${esc(name)}" loading="lazy" decoding="async" referrerpolicy="no-referrer" onerror="this.replaceWith(Object.assign(document.createElement('span'),{className:'player-avatar-fb',textContent:'${init}'}))" />`
    : `<span class="player-avatar-fb">${esc(init)}</span>`;
  const pin = teamLogo
    ? `<span class="player-team-pin" title="${esc(teamAbbr)}">${logoHtml(teamLogo, teamAbbr)}</span>`
    : "";
  return `<div class="player-avatar-wrap ${sizeCls}"><div class="player-avatar-inner">${inner}</div>${pin}</div>`;
}

function getPropL10Stats(s) {
  const n = Number(s?.vis?.l10N ?? (Array.isArray(s?.vis?.pLast10) ? s.vis.pLast10.length : 0));
  if (!n || n <= 0) return { hasData: false, hits: 0, n: 0, rate: -1 };
  const hits = Number(s?.vis?.l10Hits ?? (Array.isArray(s?.vis?.pLast10) ? s.vis.pLast10.filter((x) => x.hit === 1).length : 0));
  return { hasData: true, hits, n, rate: hits / n };
}

function compareByL10(a, b, desc = true) {
  const la = getPropL10Stats(a);
  const lb = getPropL10Stats(b);
  if (la.hasData !== lb.hasData) return la.hasData ? -1 : 1; // Rated L10 props always rank above unrated items
  if (!la.hasData && !lb.hasData) return (b.liveEdge - a.liveEdge);
  if (Math.abs(la.rate - lb.rate) > 0.0001) return desc ? (lb.rate - la.rate) : (la.rate - lb.rate);
  if (la.n !== lb.n) return lb.n - la.n; // 10/10 ranks above 4/4!
  return (b.liveEdge - a.liveEdge);
}

function renderSteamPill(s) {
  const d = Number(s?.steamDelta);
  if (!isFinite(d) || Math.abs(d) < 0.015) return "";
  const isUp = d > 0;
  const openTxt = s.openAsk != null ? `Opened ${fmtPct(s.openAsk, 1)} → Now ${fmtPct(s.pmAsk, 1)}` : "";
  return `<span class="steam-pill ${isUp ? "up" : "down"}" title="${esc(openTxt)}">${isUp ? "📈" : "📉"} ${fmtSignedPct(d, 1)} ${isUp ? "STEAM" : "DRIFT"}</span>`;
}

let _sameGameCacheKey = "";
let _sameGameCounts = new Map();

function getSameGameActiveCount(gameKey) {
  if (!gameKey || !state.board) return 0;
  const key = `${state.board.updatedAtMs || 0}|${state.theta}|${Math.floor(Date.now() / 30000)}`;
  if (key !== _sameGameCacheKey) {
    const map = new Map();
    const sigs = getPreGameSlate().signals || [];
    for (const raw of sigs) {
      if (!raw || !raw.gameKey) continue;
      const en = enrichSignal(raw);
      if (en.lockState === "LOCKED" || Boolean(getBetReadyBannerInfo(en))) {
        map.set(raw.gameKey, (map.get(raw.gameKey) || 0) + 1);
      }
    }
    _sameGameCounts = map;
    _sameGameCacheKey = key;
  }
  return _sameGameCounts.get(gameKey) || 0;
}

function renderCorrBadge(s) {
  if (!s || (!s.livePlayable && s.lockState !== "LOCKED")) return "";
  const n = getSameGameActiveCount(s.gameKey);
  if (n < 2) return "";
  return `<span class="corr-pill" title="You have ${n} verified/locked plays on this same matchup — watch combined exposure">⚠ ${n} Picks Same Game</span>`;
}

function getWatchKey(s) {
  return s?.pmSlug ? `${s.pmSlug}|${s.side || ""}` : String(s?.sigKey || s?.pfKey || "");
}

function isSavedPick(s) {
  return state.savedKeys.has(getWatchKey(s));
}

function renderStarBtn(s) {
  const k = getWatchKey(s);
  const on = state.savedKeys.has(k);
  return `<button type="button" class="star-btn ${on ? "starred" : ""}" data-star-key="${esc(k)}" title="${on ? "Remove from My Saved Picks" : "Save to My Watchlist (browser-only)"}" aria-label="Toggle Watchlist">${on ? "★" : "☆"}</button>`;
}

function toggleSavedKey(k) {
  if (!k) return;
  if (state.savedKeys.has(k)) state.savedKeys.delete(k);
  else state.savedKeys.add(k);
  try {
    const arr = Array.from(state.savedKeys).slice(-250);
    localStorage.setItem("mm_saved_v1", JSON.stringify(arr));
  } catch {}
  updateAdvFilterBadges();
  renderActiveTab();
}

function bindClickableInspect(container) {
  if (!container) return;
  container.querySelectorAll("[data-star-key]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      toggleSavedKey(btn.dataset.starKey);
    });
  });
  container.querySelectorAll("[data-inspect]").forEach((el) => {
    const go = (e) => {
      if (e && e.target && e.target.closest("a, input, select, label, [data-star-key]")) return;
      if (window.getSelection && String(window.getSelection()).trim().length > 0) return;
      e?.stopPropagation?.();
      openSignalInVisuals(el.dataset.inspect);
    };
    el.addEventListener("click", go);
    if (el.getAttribute("tabindex") === "0") {
      el.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          go(e);
        }
      });
    }
  });
}

function getDefaultPageSize() {
  return (window.innerWidth || 1024) <= 820 ? 24 : 48;
}

function renderPaginatedGrid(box, items, limitKey, cardRenderer, onReload) {
  const step = getDefaultPageSize();
  if (!state[limitKey] || state[limitKey] < step) state[limitKey] = step;
  const shown = items.slice(0, state[limitKey]);
  const remaining = items.length - shown.length;

  let html = shown.map(cardRenderer).join("");
  if (remaining > 0) {
    const nextBatch = Math.min(step, remaining);
    html += `<div class="load-more-wrap">
      <button type="button" class="load-more-btn" data-load-more="${esc(limitKey)}">Show ${nextBatch} More (${shown.length} of ${items.length} shown)</button>
    </div>`;
  }
  box.innerHTML = html;
  bindClickableInspect(box);
  const moreBtn = box.querySelector(`[data-load-more="${limitKey}"]`);
  if (moreBtn) {
    moreBtn.addEventListener("click", () => {
      state[limitKey] = (state[limitKey] || step) + step;
      onReload();
    });
  }
}

/* ==================== NAVIGATION ==================== */

const TAB_TITLES = {
  board: "Today's Board",
  props: "Player Props",
  form100: "100% Recent Form",
  visuals: "Visuals Studio",
  shocks: "Injury & Scratch Shocks",
  lab: "Results & Lab"
};

function renderActiveTab() {
  if (state.tab === "board") renderBoard();
  else if (state.tab === "props") renderProps();
  else if (state.tab === "form100") renderForm100();
  else if (state.tab === "visuals") renderVisuals();
  else if (state.tab === "shocks") renderShocks();
  else if (state.tab === "lab") renderLab();
}

function syncQuickCmdActiveState() {
  const readyBtn = $("#qcmdBetReadyBtn");
  const isReadyFilterOn = (state.tab === "board" && state.boardBetReadyOnly) || (state.tab === "props" && state.propsBetReadyOnly);
  if (readyBtn) readyBtn.classList.toggle("is-filtering", isReadyFilterOn);

  $$("#quickCommandBar [data-qjump]").forEach((btn) => {
    const dest = btn.dataset.qjump;
    let isAct = false;
    if (dest === "accuracy") isAct = state.tab === "lab" && state.labSubtab === "ACCURACY";
    else if (dest === "props") isAct = state.tab === "props" && !state.propsBetReadyOnly;
    else isAct = state.tab === dest;
    btn.classList.toggle("active", isAct);
  });
}

function switchTab(tab, restoreScroll = null) {
  const safeTab = (tab === "matchups" || !$(`#view-${tab}`)) ? "form100" : tab;
  state.tab = safeTab;
  $("#pageTitle").textContent = TAB_TITLES[safeTab] || "Mental Models";
  $$(".rail-btn, .dock-btn").forEach((b) => {
    const active = b.dataset.tab === safeTab;
    b.classList.toggle("active", active);
    b.setAttribute("aria-selected", String(active));
  });
  $("#mobileShocksBtn")?.classList.toggle("active", safeTab === "shocks");
  $("#mobileForm100Btn")?.classList.toggle("active", safeTab === "form100");
  syncQuickCmdActiveState();
  $$(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${safeTab}`));
  renderActiveTab();
  if (restoreScroll != null) {
    requestAnimationFrame(() => window.scrollTo(0, restoreScroll));
  } else {
    window.scrollTo(0, 0);
  }
}

function openSignalInVisuals(sigKey) {
  if (state.tab !== "visuals") {
    state.prevTab = state.tab;
    state.prevScrollY = window.scrollY || 0;
  }
  state.selectedSigKey = sigKey;
  state.simAskOverride = null;
  state.whatIfActive = false;
  state.visMode = "EXPLORER";
  $$("#visModeCtrl .seg").forEach((b) => b.classList.toggle("active", b.dataset.vmode === "EXPLORER"));
  switchTab("visuals");
}

/* ==================== DATA LOADING ==================== */

async function loadAllData() {
  state.lastFetchAt = Date.now();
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

function updateAdvFilterBadges() {
  const bCnt = (state.boardViewMode !== "CARDS" ? 1 : 0) + (state.catFilter !== "GAME_LINE" ? 1 : 0) +
    (state.subcatFilter !== "ALL" ? 1 : 0) + (state.sideFilter !== "ALL" ? 1 : 0) +
    (state.sortBy !== "EDGE" ? 1 : 0) + (state.showPass ? 1 : 0);
  const bAny = bCnt > 0 || state.sportFilter !== "ALL" || state.tierFilter !== "ALL" ||
    state.boardBetReadyOnly || state.boardSavedOnly || state.search.trim().length > 0;
  const bEl = $("#boardAdvCnt");
  if (bEl) { bEl.textContent = String(bCnt); bEl.classList.toggle("hidden", bCnt === 0); }
  $("#boardResetBtn")?.classList.toggle("hidden", !bAny);

  const pCnt = (state.propsStatFilter !== "ALL" ? 1 : 0) + (state.propsSideFilter !== "ALL" ? 1 : 0) +
    (state.propsSortBy !== "EDGE" ? 1 : 0) + (state.propsShowPass ? 1 : 0);
  const pAny = pCnt > 0 || state.propsSportFilter !== "ALL" || state.propsTierFilter !== "ALL" ||
    state.propsBetReadyOnly || state.propsSavedOnly || state.propsSearch.trim().length > 0;
  const pEl = $("#propsAdvCnt");
  if (pEl) { pEl.textContent = String(pCnt); pEl.classList.toggle("hidden", pCnt === 0); }
  $("#propsResetBtn")?.classList.toggle("hidden", !pAny);

  const fCnt = (state.f100StatFilter !== "ALL" ? 1 : 0) + (state.f100SideFilter !== "ALL" ? 1 : 0) +
    (state.f100SortBy !== "STREAK_DESC" ? 1 : 0) + (state.f100EdgeOnly ? 1 : 0);
  const fAny = fCnt > 0 || state.f100SportFilter !== "ALL" || state.f100MinStreak !== 3 ||
    state.f100Search.trim().length > 0;
  const fEl = $("#f100AdvCnt");
  if (fEl) { fEl.textContent = String(fCnt); fEl.classList.toggle("hidden", fCnt === 0); }
  $("#f100ResetBtn")?.classList.toggle("hidden", !fAny);
}

function renderAll() {
  renderChrome();
  renderSportPills();
  renderActiveTab();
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
  const lineEdges = preSignals.filter((s) => s.livePlayable && s.marketCat !== "PROP");
  const propEdges = preSignals.filter((s) => s.livePlayable && s.marketCat === "PROP");
  $("#navCountBoard").textContent = String(lineEdges.length);
  if ($("#navCountProps")) $("#navCountProps").textContent = String(propEdges.length);
  if ($("#navCountForm100")) $("#navCountForm100").textContent = String(slate.perfectForm.length);
  if ($("#mobileForm100Count")) $("#mobileForm100Count").textContent = String(slate.perfectForm.length);
  const readyAll = preSignals.filter((s) => Boolean(getBetReadyBannerInfo(s)));
  const qReadyBtn = $("#qcmdBetReadyBtn");
  if ($("#qcmdBetReadyTxt")) {
    $("#qcmdBetReadyTxt").textContent = readyAll.length ? `${readyAll.length} Bet Ready Now` : "0 Bet Ready Yet";
  }
  if (qReadyBtn) qReadyBtn.classList.toggle("has-ready", readyAll.length > 0);
  if ($("#qcmdPropsCnt")) $("#qcmdPropsCnt").textContent = String(propEdges.length);
  if ($("#qcmdFormCnt")) $("#qcmdFormCnt").textContent = String(slate.perfectForm.length);
  if ($("#qcmdShockCnt")) $("#qcmdShockCnt").textContent = String(slate.shocks.length);
  $("#navCountShocks").textContent = String(slate.shocks.length);
  if ($("#mobileShockCount")) $("#mobileShockCount").textContent = String(slate.shocks.length);
  syncQuickCmdActiveState();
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

  if ($("#shocksSportPills")) $("#shocksSportPills").innerHTML = makePills(state.shocksSportFilter);
  if ($("#propsSportPills")) {
    const propSports = sports.filter((sp) => Array.isArray(sp.subcats?.props) && sp.subcats.props.length > 0);
    $("#propsSportPills").innerHTML = [
      `<button class="sp-pill ${state.propsSportFilter === "ALL" ? "active" : ""}" data-sport="ALL">All Prop Sports</button>`,
      ...propSports.map((sp) => `
        <button class="sp-pill ${state.propsSportFilter === sp.id ? "active" : ""}" data-sport="${esc(sp.id)}">
          ${sportLogoHtml(sp.id)}<span>${esc(sp.name)}</span>
        </button>`)
    ].join("");
    $$("#propsSportPills .sp-pill").forEach((btn) => btn.addEventListener("click", () => {
      state.propsSportFilter = btn.dataset.sport;
      state.propsLimit = 0;
      renderSportPills();
      renderProps();
    }));
  }
  if ($("#f100SportPills")) {
    const propSports = sports.filter((sp) => Array.isArray(sp.subcats?.props) && sp.subcats.props.length > 0);
    $("#f100SportPills").innerHTML = [
      `<button class="sp-pill ${state.f100SportFilter === "ALL" ? "active" : ""}" data-sport="ALL">All Prop Sports</button>`,
      ...propSports.map((sp) => `
        <button class="sp-pill ${state.f100SportFilter === sp.id ? "active" : ""}" data-sport="${esc(sp.id)}">
          ${sportLogoHtml(sp.id)}<span>${esc(sp.name)}</span>
        </button>`)
    ].join("");
    $$("#f100SportPills .sp-pill").forEach((btn) => btn.addEventListener("click", () => {
      state.f100SportFilter = btn.dataset.sport;
      state.f100Limit = 0;
      renderSportPills();
      renderForm100();
    }));
  }

  $$("#boardSportPills .sp-pill").forEach((btn) => btn.addEventListener("click", () => {
    state.sportFilter = btn.dataset.sport;
    state.boardLimit = 0;
    renderSportPills();
    renderBoard();
  }));

  $$("#shocksSportPills .sp-pill").forEach((btn) => btn.addEventListener("click", () => {
    state.shocksSportFilter = btn.dataset.sport;
    renderSportPills();
    renderShocks();
  }));
}

/* ==================== SHARED CARD RENDERERS (GAME LINES vs PLAYER PROFILES) ==================== */

function renderGameLineCardHtml(s) {
  const hasAsk = s.pmAsk != null && isFinite(s.pmAsk);
  const maxBuy = calcMaxBuy(s.modelProb, state.theta);
  const pillText = s.livePlayable ? s.liveTier : s.liveCatLabel;
  const pillCls = s.livePlayable ? s.tierCls : "tp-pass";

  const betReadyHtml = renderBetReadyBannerHtml(s);
  return `<article class="sig-card clickable-card ${s.cardCls} ${betReadyHtml ? "is-bet-ready" : ""}" data-inspect="${esc(s.sigKey)}" role="button" tabindex="0">
    <div class="card-head">
      <div class="card-tags">
        <span class="league-chip">${sportLogoHtml(s.sport)}<span>${esc(s.sport)}</span></span>
        <span class="cat-chip">${esc(s.marketType)}</span>
        <span class="cat-badge ${s.liveCatCls}">${esc(s.liveCatLabel)}</span>
      </div>
      <div style="display:flex;align-items:center;gap:6px;">${renderTimeChip(s.startMs, s.timeStr, s.sport)}${renderStarBtn(s)}</div>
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
        ${getProjScoreDisplay(s) ? `<span class="card-proj-pill" style="display:inline-block;margin-top:5px;">${esc(getProjScoreDisplay(s))}</span>` : ""}
      </div>
      <span class="tier-pill ${pillCls}">${esc(pillText)}</span>
    </div>

    ${betReadyHtml}

    <div class="nums-4">
      <div class="num-cell">
        <span class="num-lbl">Our Win %</span>
        <span class="num-val mono">${fmtPct(s.modelProb, 1)}</span>
      </div>
      <div class="num-cell">
        <span class="num-lbl">Market Price</span>
        <span class="num-val mono" style="color:var(--cyan)">${hasAsk ? fmtPct(s.pmAsk, 1) : "Open Soon"}</span>
      </div>
      <div class="num-cell">
        <span class="num-lbl">True Edge</span>
        <span class="num-val mono ${hasAsk && s.liveEdge > 0 ? "pos" : "muted"}">${hasAsk ? fmtSignedPct(s.liveEdge, 1) : "-"}</span>
      </div>
      <div class="num-cell">
        <span class="num-lbl">Est. Return</span>
        <span class="num-val mono ${hasAsk && s.liveRoi > 0 ? "pos" : "muted"}">${hasAsk && s.liveRoi != null ? fmtSignedPct(s.liveRoi, 1) : "-"}</span>
      </div>
    </div>

    <div class="card-foot">
      <span class="mono muted" style="font-size:12px;">Max Buy ≤ ${fmtPct(maxBuy, 1)}</span>
      ${renderSteamPill(s)}
      ${renderCorrBadge(s)}
      ${renderLockPill(s)}
      ${s.shockTag ? `<span class="shock-pill">⚡ ${esc(s.shockTag)}</span>` : ""}
      <span class="card-cta-hint">Details →</span>
    </div>
  </article>`;
}

function renderPlayerProfileCardHtml(s) {
  const hasAsk = s.pmAsk != null && isFinite(s.pmAsk);
  const maxBuy = calcMaxBuy(s.modelProb, state.theta);
  const pillText = s.livePlayable ? s.liveTier : s.liveCatLabel;
  const pillCls = s.livePlayable ? s.tierCls : "tp-pass";
  const l10 = getPropL10Stats(s);
  const logs = Array.isArray(s.vis?.pLast10) ? s.vis.pLast10 : [];
  const cleanPropCall = String(s.pickLabel || "").replace(s.playerName || "", "").trim() || s.pickLabel;
  const teamTag = s.playerTeam || "";
  const oppTag = s.playerOppAbbr ? `${s.playerIsHome ? "vs" : "@"} ${s.playerOppAbbr}` : s.matchup;

  let l10StripHtml = "";
  if (l10.hasData && logs.length) {
    const pct = Math.round(l10.rate * 100);
    const pctCls = pct >= 70 ? "pos" : (pct <= 35 ? "neg" : "muted");
    const dots = logs.map((g) => `<span class="l10-dot ${g.hit === 1 ? "hit" : "miss"}" title="${esc(`${g.d} vs ${g.o}: ${g.v} ${s.statType}`)}"></span>`).join("");
    l10StripHtml = `<div class="l10-dots-row">
      <div class="l10-dots-wrap">${dots}</div>
      <span class="l10-dots-summary ${pctCls}">L${l10.n}: ${l10.hits}/${l10.n} (${pct}%)</span>
    </div>`;
  }

  const betReadyHtml = renderBetReadyBannerHtml(s);
  return `<article class="sig-card prop-card clickable-card ${s.cardCls} ${betReadyHtml ? "is-bet-ready" : ""}" data-inspect="${esc(s.sigKey)}" role="button" tabindex="0">
    <div class="card-head">
      <div class="card-tags">
        <span class="league-chip">${sportLogoHtml(s.sport)}<span>${esc(s.sport)}</span></span>
        <span class="cat-chip prop">${esc(s.statType || s.marketType)}</span>
        <span class="cat-badge ${s.liveCatCls}">${esc(s.liveCatLabel)}</span>
      </div>
      <div style="display:flex;align-items:center;gap:6px;">${renderTimeChip(s.startMs, s.timeStr, s.sport)}${renderStarBtn(s)}</div>
    </div>

    <div class="prop-hero">
      ${playerAvatarHtml(s)}
      <div class="prop-identity">
        <div class="prop-player-name">${esc(s.playerName || s.pickLabel)}</div>
        <div class="prop-meta-line">
          ${s.playerPos ? `<span class="prop-pos-chip">${esc(s.playerPos)}</span>` : ""}
          ${teamTag ? `<strong style="color:#FFF">${esc(teamTag)}</strong>` : ""}
          <span class="muted">${esc(oppTag)}</span>
        </div>
      </div>
      <span class="tier-pill ${pillCls}">${esc(pillText)}</span>
    </div>

    <div class="pick-row" style="align-items:center;">
      <div class="pick-title">${esc(cleanPropCall)}</div>
      ${s.vis?.adjMu != null ? `<span class="card-proj-pill" style="margin-top:0;">Proj ${Number(s.vis.adjMu).toFixed(1)} ${esc(s.statType || "")}</span>` : ""}
    </div>

    ${betReadyHtml}

    ${l10StripHtml}

    <div class="nums-4">
      <div class="num-cell">
        <span class="num-lbl">Our Win %</span>
        <span class="num-val mono">${fmtPct(s.modelProb, 1)}</span>
      </div>
      <div class="num-cell">
        <span class="num-lbl">Market Price</span>
        <span class="num-val mono" style="color:var(--cyan)">${hasAsk ? fmtPct(s.pmAsk, 1) : "Open Soon"}</span>
      </div>
      <div class="num-cell">
        <span class="num-lbl">True Edge</span>
        <span class="num-val mono ${hasAsk && s.liveEdge > 0 ? "pos" : "muted"}">${hasAsk ? fmtSignedPct(s.liveEdge, 1) : "-"}</span>
      </div>
      <div class="num-cell">
        <span class="num-lbl">Est. Return</span>
        <span class="num-val mono ${hasAsk && s.liveRoi > 0 ? "pos" : "muted"}">${hasAsk && s.liveRoi != null ? fmtSignedPct(s.liveRoi, 1) : "-"}</span>
      </div>
    </div>

    <div class="card-foot">
      <span class="mono muted" style="font-size:12px;">Max Buy ≤ ${fmtPct(maxBuy, 1)}</span>
      ${renderSteamPill(s)}
      ${renderCorrBadge(s)}
      ${renderLockPill(s)}
      ${s.shockTag ? `<span class="shock-pill">⚡ ${esc(s.shockTag)}</span>` : ""}
      <span class="card-cta-hint">Details →</span>
    </div>
  </article>`;
}

function renderSignalCardHtml(s) {
  return s.marketCat === "PROP" ? renderPlayerProfileCardHtml(s) : renderGameLineCardHtml(s);
}

function sortSignalList(arr, sortKey) {
  return arr.sort((a, b) => {
    if (sortKey === "BET_READY") {
      const ra = getBetReadyBannerInfo(a) ? 0 : 1;
      const rb = getBetReadyBannerInfo(b) ? 0 : 1;
      if (ra !== rb) return ra - rb;
      return (a.liveRank !== b.liveRank ? a.liveRank - b.liveRank : b.liveEdge - a.liveEdge);
    }
    if (sortKey === "L10_DESC") return compareByL10(a, b, true);
    if (sortKey === "L10_ASC") return compareByL10(a, b, false);
    if (sortKey === "ROI") return (b.liveRoi ?? -99) - (a.liveRoi ?? -99);
    if (sortKey === "WIN_PROB") return (b.modelProb || 0) - (a.modelProb || 0);
    if (sortKey === "ASK_LOW") return (a.pmAsk ?? 9) - (b.pmAsk ?? 9);
    if (sortKey === "TIME") return (a.startMs || 9e15) - (b.startMs || 9e15) || (b.liveEdge - a.liveEdge);
    if (sortKey === "SPORT") return a.sport.localeCompare(b.sport) || (b.liveEdge - a.liveEdge);
    if (sortKey === "SUBCAT") {
      const ra = subcatRank(getSignalSubcat(a)), rb = subcatRank(getSignalSubcat(b));
      return ra !== rb ? ra - rb : (b.liveEdge - a.liveEdge);
    }
    return (a.liveRank !== b.liveRank ? a.liveRank - b.liveRank : b.liveEdge - a.liveEdge);
  });
}

/* ==================== TAB 1: BOARD (GAME LINES & OPTIONAL ALL MARKETS) ==================== */

function renderBoard() {
  updateAdvFilterBadges();
  const b = state.board;
  if (!b) return;
  const slate = getPreGameSlate();
  const allPre = slate.signals.map(enrichSignal);
  const kpiScope = state.catFilter === "ALL" ? allPre : allPre.filter((s) => s.marketCat === state.catFilter);
  const actionable = kpiScope.filter((s) => s.livePlayable);

  const cMental = actionable.filter((s) => s.liveTier === "ABSOLUTELY MENTAL" || s.liveTier === "MENTAL").length;
  const cReas = actionable.filter((s) => s.liveTier === "REASONABLE EDGE").length;
  const cSmall = actionable.filter((s) => s.liveTier === "SMALL EDGE").length;

  $("#kpiEdgeTotal").textContent = String(actionable.length);
  const cReady = actionable.filter((s) => Boolean(getBetReadyBannerInfo(s))).length;
  $("#kpiEdgeBreakdown").textContent = `${cReady ? `🟢 ${cReady} Bet Ready · ` : ""}${cMental} Mental+ · ${cReas} Reasonable · ${cSmall} Small`;
  $("#kpiGamesToday").textContent = String(slate.matchups.length);
  $("#kpiGamesMeta").textContent = "Pre-game only · Live & final hidden";
  $("#kpiShockCount").textContent = String(slate.shocks.length);

  if (state.record) {
    $("#kpiPublicRec").textContent = `${state.record.wins}-${state.record.losses}`;
    const roiTxt = state.record.flatRoi != null ? `${fmtSignedPct(state.record.flatRoi, 1)} ROI · ` : "";
    $("#kpiPublicSub").textContent = `${roiTxt}${state.record.pending} pending · Gen ${b.activeGeneration || 1}`;
  }

  state.subcatFilter = buildSubcatSelectOptions($("#boardSubcatSelect"), state.sportFilter, state.catFilter, state.subcatFilter);

  const q = state.search.trim().toLowerCase();
  const list = sortSignalList(allPre.filter((s) => {
    if (state.sportFilter !== "ALL" && s.sport !== state.sportFilter) return false;
    if (state.catFilter !== "ALL" && s.marketCat !== state.catFilter) return false;
    if (state.subcatFilter !== "ALL" && getSignalSubcat(s) !== state.subcatFilter) return false;
    if (state.sideFilter !== "ALL" && s.liveCategory !== state.sideFilter) return false;
    if (state.boardBetReadyOnly && !getBetReadyBannerInfo(s)) return false;
    if (state.boardSavedOnly && !isSavedPick(s)) return false;
    if (state.tierFilter !== "ALL") {
      if (s.liveTier !== state.tierFilter) return false;
    } else if (!state.showPass && !s.livePlayable) {
      return false;
    }
    if (q && !`${s.matchup} ${s.pickLabel} ${s.playerName} ${s.shockTag} ${s.liveCatLabel} ${getSignalSubcat(s)}`.toLowerCase().includes(q)) return false;
    return true;
  }), state.sortBy);

  // Render collapsible Broadcast Nuggets Spotlight right on the Board!
  const spotGames = slate.matchups.filter((g) => state.sportFilter === "ALL" || g.sport === state.sportFilter);
  const spotBox = $("#boardNuggetsSpotlight");
  const spotGrid = $("#boardNuggetsGrid");
  const spotBtn = $("#boardNuggetsToggle");
  if (spotBox && spotGrid) {
    const spotItems = [];
    for (const g of spotGames) {
      const nugs = Array.isArray(g.meta?.nuggets) ? g.meta.nuggets : [];
      if (nugs.length) spotItems.push({ game: g, nug: nugs[0] });
    }
    if (spotItems.length) {
      spotBox.classList.remove("hidden");
      spotGrid.classList.toggle("hidden", !state.boardNuggetsOpen);
      if (spotBtn) spotBtn.textContent = state.boardNuggetsOpen ? "Hide ▴" : "Show ▾";
      if (state.boardNuggetsOpen) {
        spotGrid.innerHTML = spotItems.slice(0, 6).map(({ game, nug }) => `
          <div class="nugget-card tone-${esc(nug.tone || "amethyst")}">
            <div class="nug-top">
              <span class="nug-tag">${esc(nug.icon || "🎙️")} ${esc(nug.tag || "NUGGET")}</span>
              <span class="league-chip" style="padding:2px 7px 2px 4px;font-size:10.5px;">${sportLogoHtml(game.sport)}<span>${esc(game.awayAbbr)} @ ${esc(game.homeAbbr)}</span></span>
            </div>
            <p class="nug-text">${esc(nug.text)}</p>
          </div>`).join("");
      }
    } else {
      spotBox.classList.add("hidden");
    }
  }

  const cardsBox = $("#boardCards");
  const byGameBox = $("#boardByGameContainer");
  const isByGame = state.boardViewMode === "BY_GAME";
  cardsBox.classList.toggle("hidden", isByGame);
  if (byGameBox) byGameBox.classList.toggle("hidden", !isByGame);

  if (isByGame && byGameBox) {
    renderBoardByGame(byGameBox, spotGames, allPre, q);
    return;
  }

  if (!list.length) {
    if (state.boardBetReadyOnly) {
      cardsBox.innerHTML = `<div class="empty-card">
        <strong style="color:var(--text);display:block;margin-bottom:6px;">No Game Lines are inside a verified lock window right now</strong>
        <p style="margin-bottom:10px;">Picks flip <strong>🟢 Bet Ready</strong> inside each sport's pre-start window (T-20m NBA/NHL · T-25m Tennis · T-30m MCBB · T-35m CFB · T-40m NFL).</p>
        <button type="button" class="ghost-btn" id="clearBoardBetReadyBtn">Show All Live Edges</button>
      </div>`;
      $("#clearBoardBetReadyBtn")?.addEventListener("click", () => {
        state.boardBetReadyOnly = false;
        if ($("#boardBetReadyToggle")) $("#boardBetReadyToggle").checked = false;
        syncQuickCmdActiveState();
        renderBoard();
      });
    } else {
      cardsBox.innerHTML = `<div class="empty-card">
        <strong style="color:var(--text);display:block;margin-bottom:6px;">No edges clear the current Polymarket US fee tier right now</strong>
        Toggle <strong>Include Pass</strong> inside <strong>⚙ Filters &amp; Sort</strong>, switch to <strong>By Game</strong> view, or open the <strong>Props</strong> / <strong>100% Form</strong> tabs.
      </div>`;
    }
    return;
  }

  renderPaginatedGrid(cardsBox, list, "boardLimit", renderSignalCardHtml, renderBoard);
}

function renderBoardByGame(box, games, allPreSignals, searchQuery = "") {
  const sigByGame = new Map();
  for (const s of allPreSignals) {
    if (state.catFilter !== "ALL" && s.marketCat !== state.catFilter) continue;
    if (state.subcatFilter !== "ALL" && getSignalSubcat(s) !== state.subcatFilter) continue;
    if (state.sideFilter !== "ALL" && s.liveCategory !== state.sideFilter) continue;
    if (!sigByGame.has(s.gameKey)) sigByGame.set(s.gameKey, []);
    sigByGame.get(s.gameKey).push(s);
  }

  const filteredGames = games
    .filter((g) => {
      if (!searchQuery) return true;
      const gSigs = sigByGame.get(g.gameKey) || [];
      const hay = `${g.awayTeam} ${g.homeTeam} ${g.sport} ${gSigs.map((s) => `${s.pickLabel} ${s.playerName}`).join(" ")}`.toLowerCase();
      return hay.includes(searchQuery);
    })
    .sort((a, b) => (a.startMs || 9e15) - (b.startMs || 9e15));

  if (!filteredGames.length) {
    box.innerHTML = `<div class="empty-card">No upcoming pre-game matchups match your filters right now.</div>`;
    return;
  }

  box.innerHTML = filteredGames.map((g) => {
    const gSigs = (sigByGame.get(g.gameKey) || []).sort((a, b) => (a.liveRank !== b.liveRank ? a.liveRank - b.liveRank : b.liveEdge - a.liveEdge));
    const edges = gSigs.filter((s) => s.livePlayable);
    const best = edges[0];
    const open = state.expandedGames.has(g.gameKey);
    const statusBadge = best
      ? `<span class="tier-pill ${best.tierCls}">${edges.length} EDGE${edges.length > 1 ? "S" : ""} · ${esc(best.liveTier)}</span>`
      : `<span class="tier-pill tp-pass">NO EDGES · PASS</span>`;

    const rowsHtml = gSigs.length ? gSigs.map((s) => {
      const hasAsk = s.pmAsk != null && isFinite(s.pmAsk);
      const maxBuy = calcMaxBuy(s.modelProb, state.theta);
      const badgeHtml = s.livePlayable
        ? `<span class="cat-badge ${s.liveCatCls}">${esc(s.liveCatLabel)}</span><span class="tier-pill ${s.tierCls}">${esc(s.liveTier)}</span>`
        : `<span class="cat-badge ${s.liveCatCls}" title="Target buy ≤ ${fmtPct(maxBuy, 1)}">${esc(s.liveCatLabel)}</span>`;
      return `<div class="gm-row clickable-card" data-inspect="${esc(s.sigKey)}" role="button" tabindex="0">
        <div class="gm-left">
          <span class="cat-chip ${s.marketCat === "PROP" ? "prop" : ""}">${esc(s.marketCat === "PROP" ? s.statType : s.marketType)}</span>
          <span class="gm-pick">${esc(s.pickLabel)}</span>
          ${(() => { const br = getBetReadyBannerInfo(s); return br ? `<span class="bet-ready-chip">🟢 ${esc(br.phrase)}</span>` : renderLockPill(s); })()}
        </div>
        <div class="gm-nums">
          <span>Model <strong style="color:var(--text)">${fmtPct(s.modelProb, 1)}</strong></span>
          <span>PM-US <strong style="color:var(--cyan)">${hasAsk ? fmtPct(s.pmAsk, 1) : "-"}</strong></span>
          <span class="${hasAsk && s.liveEdge > 0 ? "pos" : "muted"}">${hasAsk ? fmtSignedPct(s.liveEdge, 1) : "No Ask"}</span>
          ${badgeHtml}
          <span class="card-cta-hint">Details →</span>
        </div>
      </div>`;
    }).join("") : `<div class="muted" style="font-size:13px;padding:8px 0;">Awaiting Polymarket US market open for this game.</div>`;

    return `<div class="game-card ${best ? "has-edge" : ""}">
      <div class="game-summary" data-game-toggle="${esc(g.gameKey)}">
        <div class="gs-teams">
          <span class="league-chip">${sportLogoHtml(g.sport)}<span>${esc(g.sport)}</span></span>
          <div class="gs-team">
            <div class="logo-box">${logoHtml(g.awayLogo, g.awayTeam)}</div>
            <div><div class="t-name">${esc(g.awayTeam)}</div><div class="gs-rec">${esc(g.awayRecord)}${g.meta?.awayB2b ? " · B2B" : ""}</div></div>
          </div>
          <span class="at-sep">@</span>
          <div class="gs-team">
            <div class="logo-box">${logoHtml(g.homeLogo, g.homeTeam)}</div>
            <div><div class="t-name">${esc(g.homeTeam)}</div><div class="gs-rec">${esc(g.homeRecord)}${g.meta?.homeB2b ? " · B2B" : ""}</div></div>
          </div>
        </div>
        <div class="gs-right">
          ${getProjScoreDisplay(g) ? `<span class="proj-score-pill">${esc(getProjScoreDisplay(g))}</span>` : ""}
          ${renderTimeChip(g.startMs, g.timeStr, g.sport)}
          ${statusBadge}
          <span class="mono muted" style="font-size:12px;">${open ? "Hide ▴" : "Markets ▾"}</span>
        </div>
      </div>
      ${!open && g.meta?.nuggets?.[0] ? `<div class="matchup-nug-teaser"><span class="nug-tag" style="font-size:9.5px;padding:2px 7px;">${esc(g.meta.nuggets[0].icon || "🎙️")} ${esc(g.meta.nuggets[0].tag || "NUGGET")}</span><span class="teaser-txt">${esc(g.meta.nuggets[0].text)}</span></div>` : ""}
      <div class="game-drawer ${open ? "" : "hidden"}">${rowsHtml}${renderMatchupDrawerExtras(g)}</div>
    </div>`;
  }).join("");

  box.querySelectorAll("[data-game-toggle]").forEach((el) => {
    el.addEventListener("click", () => {
      const k = el.dataset.gameToggle;
      if (state.expandedGames.has(k)) state.expandedGames.delete(k);
      else state.expandedGames.add(k);
      renderBoard();
    });
  });
  bindClickableInspect(box);
}

/* ==================== TAB 1B: DEDICATED PLAYER PROPS SHOWROOM ==================== */

function renderProps() {
  updateAdvFilterBadges();
  const b = state.board;
  if (!b || !$("#propsCards")) return;
  const slate = getPreGameSlate();
  const allProps = slate.signals.filter((s) => s.marketCat === "PROP").map(enrichSignal);
  const playable = allProps.filter((s) => s.livePlayable);

  const cMental = playable.filter((s) => s.liveTier === "ABSOLUTELY MENTAL" || s.liveTier === "MENTAL").length;
  const cReas = playable.filter((s) => s.liveTier === "REASONABLE EDGE").length;
  const cSmall = playable.filter((s) => s.liveTier === "SMALL EDGE").length;
  const hotL10 = playable.filter((s) => {
    const l = getPropL10Stats(s);
    return l.hasData && l.n >= 5 && l.rate >= 0.70;
  });
  const uniqPlayers = new Set(allProps.map((s) => `${s.sport}|${s.playerName}`)).size;

  $("#propsKpiTotal").textContent = String(playable.length);
  const pReady = playable.filter((s) => Boolean(getBetReadyBannerInfo(s))).length;
  $("#propsKpiBreakdown").textContent = `${pReady ? `🟢 ${pReady} Bet Ready · ` : ""}${cMental} Mental+ · ${cReas} Reasonable · ${cSmall} Small`;
  $("#propsKpiHotL10").textContent = String(hotL10.length);
  $("#propsKpiPlayers").textContent = String(uniqPlayers);

  const topByL10 = [...playable].sort((a, b) => compareByL10(a, b, true))[0];
  if (topByL10 && getPropL10Stats(topByL10).hasData) {
    const tl = getPropL10Stats(topByL10);
    $("#propsKpiTopHit").textContent = `${tl.hits}/${tl.n} (${Math.round(tl.rate * 100)}%)`;
    $("#propsKpiTopSub").textContent = topByL10.pickLabel;
  } else {
    $("#propsKpiTopHit").textContent = "—";
    $("#propsKpiTopSub").textContent = "Tap any player card for full breakdown";
  }

  state.propsStatFilter = buildSubcatSelectOptions($("#propsStatSelect"), state.propsSportFilter, "PROP", state.propsStatFilter);

  const q = state.propsSearch.trim().toLowerCase();
  const list = sortSignalList(allProps.filter((s) => {
    if (state.propsSportFilter !== "ALL" && s.sport !== state.propsSportFilter) return false;
    if (state.propsStatFilter !== "ALL" && getSignalSubcat(s) !== state.propsStatFilter) return false;
    if (state.propsSideFilter !== "ALL" && s.liveCategory !== state.propsSideFilter) return false;
    if (state.propsBetReadyOnly && !getBetReadyBannerInfo(s)) return false;
    if (state.propsSavedOnly && !isSavedPick(s)) return false;
    if (state.propsTierFilter !== "ALL") {
      if (s.liveTier !== state.propsTierFilter) return false;
    } else if (!state.propsShowPass && !s.livePlayable) {
      return false;
    }
    if (q && !`${s.playerName} ${s.playerTeam || ""} ${s.matchup} ${s.pickLabel} ${s.statType} ${s.sport}`.toLowerCase().includes(q)) return false;
    return true;
  }), state.propsSortBy);

  const box = $("#propsCards");
  if (!list.length) {
    if (state.propsBetReadyOnly) {
      box.innerHTML = `<div class="empty-card">
        <strong style="color:var(--text);display:block;margin-bottom:6px;">No Player Props are inside a verified lock window right now</strong>
        <p style="margin-bottom:10px;">Props light up <strong>🟢 Bet Ready</strong> automatically inside T-20m (NBA/NHL) and T-40m (NFL).</p>
        <button type="button" class="ghost-btn" id="clearPropsBetReadyBtn">Show All Prop Edges</button>
      </div>`;
      $("#clearPropsBetReadyBtn")?.addEventListener("click", () => {
        state.propsBetReadyOnly = false;
        if ($("#propsBetReadyToggle")) $("#propsBetReadyToggle").checked = false;
        syncQuickCmdActiveState();
        renderProps();
      });
    } else {
      box.innerHTML = `<div class="empty-card">
        <strong style="color:var(--text);display:block;margin-bottom:6px;">No player prop edges match your current filters</strong>
        Toggle <strong>Include Pass</strong> inside <strong>⚙ Filters &amp; Sort</strong> to browse every live NBA, NHL, and NFL player profile card on today's slate.
      </div>`;
    }
    return;
  }

  renderPaginatedGrid(box, list, "propsLimit", renderPlayerProfileCardHtml, renderProps);
}

/* ==================== TAB 2: 100% RECENT FORM (LINEMATE-STYLE STREAK FINDER) ==================== */

function renderForm100CardHtml(item) {
  const hasAsk = item.pmAsk != null && isFinite(item.pmAsk);
  const maxBuy = calcMaxBuy(item.modelProb, state.theta);
  const cleanPropCall = String(item.pickLabel || "").replace(item.playerName || "", "").trim() || item.pickLabel;
  const teamTag = item.playerTeam || "";
  const oppTag = item.playerOppAbbr ? `${item.playerIsHome ? "vs" : "@"} ${item.playerOppAbbr}` : item.matchup;
  const logs = Array.isArray(item.vis?.pLast10) ? item.vis.pLast10 : [];
  const inspectKey = item.pfKey || item.sigKey;

  // Show recent game-by-game values (newest right) so user sees the streak visually!
  const recentChips = logs.slice(-Math.min(10, Math.max(5, item.streakLen))).map((g) => {
    const valStr = (item.statType === "DD" || item.statType === "TD") ? (g.v >= 1 ? "YES" : "NO") : String(g.v);
    return `<span class="stk-val-chip ${g.hit === 1 ? "" : "miss"}" title="${esc(`${g.d} vs ${g.o}: ${valStr} ${item.statType}`)}">${esc(valStr)}</span>`;
  }).join("");

  const edgeBannerHtml = item.livePlayable
    ? `<div class="form-edge-callout">
        <span>⚡ ALSO A MODEL EDGE · ${esc(item.liveCatLabel)}</span>
        <span class="tier-pill ${item.tierCls}" style="font-size:9.5px;padding:2px 7px;">${esc(item.liveTier)} (${fmtSignedPct(item.liveEdge, 1)})</span>
      </div>`
    : `<div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
        <span class="form-trend-only">100% FORM TREND · NO MODEL EDGE</span>
        <span class="mono muted" style="font-size:11px;">Model ${fmtPct(item.modelProb, 1)} vs Ask ${hasAsk ? fmtPct(item.pmAsk, 1) : "—"}</span>
      </div>`;

  const betReadyHtml = renderBetReadyBannerHtml(item);
  return `<article class="sig-card prop-card clickable-card ${item.livePlayable ? item.cardCls : ""} ${betReadyHtml ? "is-bet-ready" : ""}" data-inspect="${esc(inspectKey)}" role="button" tabindex="0">
    <div class="card-head">
      <div class="card-tags">
        <span class="league-chip">${sportLogoHtml(item.sport)}<span>${esc(item.sport)}</span></span>
        <span class="cat-chip prop">${esc(item.statType || item.marketType)}</span>
        <span class="cat-chip">${item.side === "under" ? "UNDER" : "OVER"}</span>
      </div>
      <div style="display:flex;align-items:center;gap:6px;">${renderTimeChip(item.startMs, item.timeStr, item.sport)}${renderStarBtn(item)}</div>
    </div>

    <div class="prop-hero">
      ${playerAvatarHtml(item)}
      <div class="prop-identity">
        <div class="prop-player-name">${esc(item.playerName)}</div>
        <div class="prop-meta-line">
          ${item.playerPos ? `<span class="prop-pos-chip">${esc(item.playerPos)}</span>` : ""}
          ${teamTag ? `<strong style="color:#FFF">${esc(teamTag)}</strong>` : ""}
          <span class="muted">${esc(oppTag)}</span>
        </div>
      </div>
      <span class="tier-pill tp-reas">🔥 ${item.streakLen}/${item.streakLen}</span>
    </div>

    <div class="pick-row" style="align-items:center;">
      <div class="pick-title">${esc(cleanPropCall)}</div>
      ${item.vis?.adjMu != null ? `<span class="card-proj-pill" style="margin-top:0;">Model Proj ${Number(item.vis.adjMu).toFixed(1)}</span>` : ""}
    </div>

    <div class="streak-banner">
      <span class="streak-flame">🔥 ${item.streakLen} STRAIGHT · 100%</span>
      <span class="streak-sub">${item.totalGames ? `Out of ${item.totalGames}g logged` : "Consecutive games"}</span>
    </div>

    ${recentChips ? `<div class="streak-vals-row">${recentChips}</div>` : ""}

    ${betReadyHtml}

    ${edgeBannerHtml}

    <div class="nums-4">
      <div class="num-cell">
        <span class="num-lbl">Our Win %</span>
        <span class="num-val mono">${fmtPct(item.modelProb, 1)}</span>
      </div>
      <div class="num-cell">
        <span class="num-lbl">Market Price</span>
        <span class="num-val mono" style="color:var(--cyan)">${hasAsk ? fmtPct(item.pmAsk, 1) : "Open Soon"}</span>
      </div>
      <div class="num-cell">
        <span class="num-lbl">True Edge</span>
        <span class="num-val mono ${hasAsk && item.livePlayable ? "pos" : "muted"}">${hasAsk ? fmtSignedPct(item.liveEdge, 1) : "-"}</span>
      </div>
      <div class="num-cell">
        <span class="num-lbl">Est. Return</span>
        <span class="num-val mono ${hasAsk && item.livePlayable && item.liveRoi > 0 ? "pos" : "muted"}">${hasAsk && item.liveRoi != null ? fmtSignedPct(item.liveRoi, 1) : "-"}</span>
      </div>
    </div>

    <div class="card-foot">
      <span class="mono muted" style="font-size:12px;">Max Buy ≤ ${fmtPct(maxBuy, 1)}</span>
      ${renderSteamPill(item)}
      <span class="card-cta-hint">Inspect Visuals →</span>
    </div>
  </article>`;
}

function renderForm100() {
  updateAdvFilterBadges();
  const b = state.board;
  if (!b || !$("#f100Cards")) return;
  const slate = getPreGameSlate();
  const allPf = slate.perfectForm.map(enrichSignal);

  state.f100StatFilter = buildSubcatSelectOptions($("#f100StatSelect"), state.f100SportFilter, "PROP", state.f100StatFilter);

  const q = state.f100Search.trim().toLowerCase();
  const filtered = allPf
    .filter((item) => {
      if (Number(item.streakLen || 0) < state.f100MinStreak) return false;
      if (state.f100SportFilter !== "ALL" && item.sport !== state.f100SportFilter) return false;
      if (state.f100StatFilter !== "ALL" && getSignalSubcat(item) !== state.f100StatFilter) return false;
      if (state.f100SideFilter !== "ALL" && item.side !== state.f100SideFilter) return false;
      if (state.f100EdgeOnly && !item.livePlayable) return false;
      if (q && !`${item.playerName} ${item.playerTeam || ""} ${item.matchup} ${item.pickLabel} ${item.statType} ${item.sport}`.toLowerCase().includes(q)) return false;
      return true;
    })
    .sort((a, b) => {
      if (state.f100SortBy === "EDGE") return (b.liveEdge - a.liveEdge) || (b.streakLen - a.streakLen);
      if (state.f100SortBy === "WIN_PROB") return (b.modelProb - a.modelProb) || (b.streakLen - a.streakLen);
      if (state.f100SortBy === "ASK_LOW") return (a.pmAsk ?? 9) - (b.pmAsk ?? 9) || (b.streakLen - a.streakLen);
      if (state.f100SortBy === "TIME") return (a.startMs || 9e15) - (b.startMs || 9e15) || (b.streakLen - a.streakLen);
      if (state.f100SortBy === "SPORT") return a.sport.localeCompare(b.sport) || (b.streakLen - a.streakLen);
      return (b.streakLen - a.streakLen) || (b.liveEdge - a.liveEdge);
    });

  // Update KPIs
  const best = [...filtered].sort((a, b) => b.streakLen - a.streakLen)[0];
  const withEdges = filtered.filter((x) => x.livePlayable).length;
  const fivePlus = filtered.filter((x) => x.streakLen >= 5).length;

  if ($("#f100CountPill")) $("#f100CountPill").textContent = `${filtered.length} active streak${filtered.length === 1 ? "" : "s"}`;
  $("#f100KpiTotal").textContent = String(filtered.length);
  $("#f100KpiSub").textContent = `${state.f100MinStreak}+ consecutive games at 100%`;
  $("#f100KpiBest").textContent = best ? `${best.streakLen} in a row` : "—";
  $("#f100KpiBestSub").textContent = best ? best.pickLabel : "Consecutive 100% games";
  $("#f100KpiEdges").textContent = String(withEdges);
  $("#f100KpiFivePlus").textContent = String(fivePlus);

  const box = $("#f100Cards");
  if (!filtered.length) {
    box.innerHTML = `<div class="empty-card">
      <strong style="color:var(--text);display:block;margin-bottom:6px;">No 100% streaks match your current filters</strong>
      Try lowering the minimum streak (e.g. <strong>3+ Row</strong>), clearing <strong>Model Edge Only</strong>, or tapping <strong>Sync Now</strong> after updating your Quant Brains.
    </div>`;
    return;
  }

  renderPaginatedGrid(box, filtered, "f100Limit", renderForm100CardHtml, renderForm100);
}

/* ==================== TAB 3: VISUALS STUDIO ==================== */

function renderVisuals() {
  const slate = getPreGameSlate();
  const sigsEnriched = slate.signals.map(enrichSignal);
  const byDedupe = new Map();
  const aliasMap = new Map();
  const dedupeId = (x) => x.pmSlug ? `${x.pmSlug}|${x.side || ""}` : (x.sigKey || x.pfKey);

  for (const s of sigsEnriched) {
    const dId = dedupeId(s);
    byDedupe.set(dId, { ...s });
    aliasMap.set(s.sigKey, s.sigKey);
  }
  for (const pf of slate.perfectForm.map(enrichSignal)) {
    const dId = dedupeId(pf);
    const pfK = pf.pfKey || pf.sigKey;
    if (byDedupe.has(dId)) {
      const existing = byDedupe.get(dId);
      existing.streakLen = Math.max(Number(existing.streakLen || 0), Number(pf.streakLen || 0));
      existing.totalGames = pf.totalGames || existing.totalGames;
      aliasMap.set(pfK, existing.sigKey);
    } else {
      byDedupe.set(dId, { ...pf, sigKey: pfK });
      aliasMap.set(pfK, pfK);
    }
  }
  if (state.selectedSigKey && aliasMap.has(state.selectedSigKey)) {
    state.selectedSigKey = aliasMap.get(state.selectedSigKey);
  }
  const all = Array.from(byDedupe.values())
    .sort((a, b) => (a.liveRank - b.liveRank) || (b.liveEdge - a.liveEdge));
  const sel = $("#visPickSelect");

  if (!all.length) {
    sel.innerHTML = `<option value="">No picks loaded yet</option>`;
    $("#visTitle").textContent = "Awaiting live pre-game data";
    $("#visPriceNumbers").innerHTML = "";
    $("#visSimChart").innerHTML = `<div class="empty-card">No pre-game markets available right now.</div>`;
    if ($("#visHeroBanner")) $("#visHeroBanner").innerHTML = "";
    if ($("#visBetReadyBanner")) $("#visBetReadyBanner").classList.add("hidden");
    if ($("#visProsCons")) $("#visProsCons").innerHTML = "";
    if ($("#visDeepBody")) $("#visDeepBody").innerHTML = "";
    $("#visFactorsList").innerHTML = "";
    return;
  }

  if (!state.selectedSigKey || !all.some((s) => s.sigKey === state.selectedSigKey)) {
    state.selectedSigKey = all[0].sigKey;
    state.simAskOverride = null;
    state.whatIfActive = false;
  }

  state.visOrderedKeys = all.map((s) => s.sigKey);
  const curIdx = Math.max(0, state.visOrderedKeys.indexOf(state.selectedSigKey));
  if ($("#visPickCounter")) {
    $("#visPickCounter").textContent = all.length ? `· ${curIdx + 1} of ${all.length}` : "";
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

  const backBtn = $("#visBackBtn");
  if (backBtn) {
    const prevLbl = TAB_TITLES[state.prevTab] || "Board";
    backBtn.textContent = `← Back to ${prevLbl}`;
    backBtn.classList.toggle("hidden", !state.prevTab || state.prevTab === "visuals");
  }
  if ($("#visSportLogo")) {
    $("#visSportLogo").innerHTML = sig.marketCat === "PROP" ? playerAvatarHtml(sig, "sm") : sportLogoHtml(sig.sport);
  }
  if ($("#visMarketEyebrow")) {
    const sub = sig.marketCat === "PROP" ? `PLAYER PROP · ${sig.statType || sig.marketType}` : `GAME LINE · ${sig.marketType}`;
    $("#visMarketEyebrow").textContent = `1 · ${sig.sport} ${sub} · LIVE PRICE CHECK`;
  }
  $("#visTitle").textContent = `${sig.pickLabel} · ${sig.matchup}`;
  const psEl = $("#visProjScorePill");
  const psText = getProjScoreDisplay(sig);
  if (psEl) {
    const stkTxt = sig.streakLen >= 3 ? `🔥 ${sig.streakLen} Straight` : "";
    const stmTxt = (sig.steamDelta != null && Math.abs(sig.steamDelta) >= 0.015) ? `${sig.steamDelta > 0 ? "📈" : "📉"} ${fmtSignedPct(sig.steamDelta, 1)}` : "";
    const combinedPill = [psText, stkTxt, stmTxt].filter(Boolean).join(" · ");
    psEl.textContent = combinedPill;
    psEl.classList.toggle("hidden", !combinedPill);
  }
  const tp = $("#visTierPill");
  tp.textContent = vCls.playable ? `${vCls.catLabel} · ${vCls.tier}` : vCls.catLabel;
  tp.className = `tier-pill ${vCls.playable ? vCls.cls : "tp-pass"}`;

  const visBrEl = $("#visBetReadyBanner");
  if (visBrEl) {
    const visBrHtml = renderBetReadyBannerHtml(sig, { playable: vCls.playable, tier: vCls.tier, ask: activeAsk, modelProb: adjProb });
    visBrEl.innerHTML = visBrHtml;
    visBrEl.classList.toggle("hidden", !visBrHtml);
  }
  $("#visPriceNumbers").innerHTML = `
    <div class="num-cell"><span class="num-lbl">Our Win %</span><span class="num-val mono">${fmtPct(adjProb, 1)}</span></div>
    <div class="num-cell"><span class="num-lbl">Ask + Fee (${(feeOnly * 100).toFixed(1)}%)</span><span class="num-val mono" style="color:var(--cyan)">${fmtPct(effCost, 1)}</span></div>
    <div class="num-cell"><span class="num-lbl">Net Edge / ROI</span><span class="num-val mono ${vCls.playable ? "pos" : "neg"}">${fmtSignedPct(netEdge, 1)} <span style="font-size:12px;opacity:0.85">(${vCls.roi != null ? fmtSignedPct(vCls.roi, 0) : "-"})</span></span></div>
  `;

  $("#visAskSlider").value = String((activeAsk * 100).toFixed(1));
  $("#visSliderReadout").textContent = fmtPct(activeAsk, 1);
  $("#visMaxBuyLabel").textContent = `Max Buy: ${fmtPct(maxBuy, 1)}`;

  const heroBox = $("#visHeroBanner");
  if (heroBox) {
    if (sig.marketCat === "PROP") {
      const oppTag = sig.playerOppAbbr ? `${sig.playerIsHome ? "vs" : "@"} ${sig.playerOppAbbr}` : sig.matchup;
      heroBox.innerHTML = `<div class="vh-clash">
        <div class="vh-side">
          ${playerAvatarHtml(sig)}
          <div style="min-width:0;">
            <div class="vh-team-name">${esc(sig.playerName || sig.pickLabel)}</div>
            <div class="muted" style="font-size:12px;">${esc(sig.playerPos ? `${sig.playerPos} · ` : "")}${esc(sig.playerTeam || "")} ${esc(oppTag)} · ${esc(sig.timeStr || "")}</div>
          </div>
        </div>
        <div class="vh-center-score">
          <span class="vh-score-lbl">MODEL PROJECTION</span>
          <span class="vh-score-big">${sig.vis?.adjMu != null ? `${Number(sig.vis.adjMu).toFixed(1)} ${esc(sig.statType || "")}` : fmtPct(adjProb, 1)}</span>
        </div>
      </div>`;
    } else {
      const ps = sig.projScore;
      const scStr = (ps && ps.away != null && ps.home != null) ? `${ps.away} – ${ps.home}` : (psText || "—");
      heroBox.innerHTML = `<div class="vh-clash">
        <div class="vh-side">
          <div class="logo-box" style="width:36px;height:36px;">${logoHtml(sig.awayLogo, sig.awayTeam)}</div>
          <div style="min-width:0;"><div class="vh-team-name">${esc(sig.awayTeam)}</div><div class="muted" style="font-size:11px;">Away</div></div>
        </div>
        <div class="vh-center-score">
          <span class="vh-score-lbl">PROJECTED FINAL</span>
          <span class="vh-score-big">${esc(scStr)}</span>
        </div>
        <div class="vh-side home">
          <div style="min-width:0;"><div class="vh-team-name">${esc(sig.homeTeam)}</div><div class="muted" style="font-size:11px;">Home</div></div>
          <div class="logo-box" style="width:36px;height:36px;">${logoHtml(sig.homeLogo, sig.homeTeam)}</div>
        </div>
      </div>`;
    }
  }

  $("#visThermoBar").innerHTML = `<div class="edge-meter-wrap">
    <div class="edge-meter-labels">
      <span style="color:var(--cyan)">Market ${fmtPct(activeAsk, 1)}</span>
      <span class="pos">Max Buy ≤ ${fmtPct(maxBuy, 1)}</span>
      <span style="color:#FFF">Fair Value ${fmtPct(adjProb, 1)}</span>
    </div>
    <div class="edge-meter-track">
      <div class="edge-meter-buyzone" style="width:${(maxBuy * 100).toFixed(1)}%"></div>
      <div class="edge-meter-fair" style="left:${(adjProb * 100).toFixed(1)}%" title="Model Fair Value ${fmtPct(adjProb, 1)}"></div>
      <div class="edge-meter-ask ${vCls.playable ? "" : "bad"}" style="left:${(activeAsk * 100).toFixed(1)}%" title="Market Price ${fmtPct(activeAsk, 1)}"></div>
    </div>
  </div>`;

  $("#visPricePlain").textContent = vCls.playable
    ? `Plain English: You are paying ${fmtPct(effCost, 1)} (including the ${(feeOnly * 100).toFixed(1)}% Polymarket fee) for a pick the model wins ${fmtPct(adjProb, 1)} of the time — a ${fmtSignedPct(netEdge, 1)} net edge (${fmtSignedPct(vCls.roi, 1)} est. ROI). Stop buying above ${fmtPct(maxBuy, 1)}.`
    : `Plain English: At ${fmtPct(activeAsk, 1)}, your all-in cost is ${fmtPct(effCost, 1)} vs. model win chance of ${fmtPct(adjProb, 1)}. Pass unless the price dips to ${fmtPct(maxBuy, 1)} or better.`;

  // Update Local Browser-Only Quarter-Kelly Sizer
  const kInp = $("#visBankrollInput");
  const kOut = $("#visKellyReadout");
  if (kInp && document.activeElement !== kInp && state.bankroll > 0) {
    kInp.value = String(state.bankroll);
  }
  if (kOut) {
    if (!state.bankroll || state.bankroll <= 0) {
      kOut.textContent = "Enter bankroll (browser-only)";
    } else if (!vCls.playable || effCost <= 0.01 || effCost >= 0.99) {
      kOut.innerHTML = `<span class="muted">PASS ($0.00 suggested)</span>`;
    } else {
      const fullKelly = Math.max(0, (adjProb - effCost) / (1 - effCost));
      const qKelly = Math.min(0.05, fullKelly * 0.25); // Capped safely at 5% of bankroll
      const stake = state.bankroll * qKelly;
      const toWin = stake * ((1 / effCost) - 1);
      kOut.innerHTML = `<strong class="pos">$${stake.toFixed(2)}</strong> <span class="muted">(${(qKelly * 100).toFixed(1)}% · to win $${toWin.toFixed(2)})</span>`;
    }
  }

  renderBespokePrimaryVisual(sig, adjMu, adjProb, activeAsk);
  renderBespokeDeepVisual(sig, adjMu, adjProb, activeAsk);
  renderPlainEnglishFactors(sig, adjProb, activeAsk, effCost, vCls);
  renderLast10Section(sig);
  renderBroadcastNuggetsSection(sig);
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
      return `<g class="pmf-bar-g" data-pmf-k="${k}" style="cursor:pointer;">
        <rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${bw.toFixed(1)}" height="${h.toFixed(1)}" rx="5"
          fill="${isHit ? "url(#hitGrad)" : "#252D3D"}" stroke="${isHit ? "#34D399" : "rgba(255,255,255,0.08)"}" stroke-opacity="0.65"/>
        ${pctTxt ? `<text x="${(x + bw / 2).toFixed(1)}" y="${(y - 5).toFixed(1)}" text-anchor="middle" fill="${isHit ? "#34D399" : "#94A3B8"}" font-size="10" font-weight="700" font-family="IBM Plex Mono">${pctTxt}</text>` : ""}
        <text x="${(x + bw / 2).toFixed(1)}" y="${H - 12}" text-anchor="middle" fill="${isHit ? "#FFF" : "#7C8CA3"}" font-size="11" font-weight="700" font-family="IBM Plex Mono">${k}</text>
      </g>`;
    }).join("");

    const cutX = padL + (wholeTarget - 0.5 + 0.5) * stepW;
    const simWrap = $("#visSimChart");
    simWrap.innerHTML = `<svg viewBox="0 0 ${W} ${H}">
      <defs><linearGradient id="hitGrad" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="#34D399"/><stop offset="100%" stop-color="#059669" stop-opacity="0.72"/></linearGradient></defs>
      ${bars}
      <line x1="${cutX.toFixed(1)}" y1="14" x2="${cutX.toFixed(1)}" y2="${H - padB + 4}" stroke="#FBBF24" stroke-width="2" stroke-dasharray="4 3"/>
      <text x="${Math.min(W - 65, Math.max(65, cutX)).toFixed(1)}" y="11" text-anchor="middle" fill="#FBBF24" font-size="10.5" font-weight="800" font-family="IBM Plex Mono">${winOver ? `Needs ${wholeTarget}+` : `Needs 0–${wholeTarget - 1}`}</text>
    </svg><div class="chart-tooltip hidden" id="visSimTip"></div>`;
    const tip = simWrap.querySelector("#visSimTip");
    simWrap.querySelectorAll("[data-pmf-k]").forEach((gEl) => {
      const show = (ev) => {
        const k = Number(gEl.dataset.pmfK);
        const exactP = pmf[k] || 0;
        const cumGe = pmf.slice(k).reduce((a, b) => a + b, 0);
        const isHit = winOver ? (k >= wholeTarget) : (k < wholeTarget);
        if (!tip) return;
        tip.innerHTML = `
          <div class="ct-head"><span class="mono" style="font-weight:800;color:#FFF">Exactly ${k} ${esc(sig.statType)}</span><span class="acc-pill ${isHit ? "bullseye" : "off"}">${isHit ? "CASHES" : "MISSES"}</span></div>
          <div class="ct-grid">
            <div class="ct-stat"><span class="ct-stat-lbl">Exact Chance</span><span class="ct-stat-val">${(exactP * 100).toFixed(1)}%</span></div>
            <div class="ct-stat"><span class="ct-stat-lbl">${k}+ Chance</span><span class="ct-stat-val" style="color:var(--mint)">${(cumGe * 100).toFixed(1)}%</span></div>
          </div>`;
        tip.classList.remove("hidden");
        const rect = simWrap.getBoundingClientRect();
        const cxEv = ev.touches?.[0]?.clientX ?? ev.clientX;
        const rx = cxEv - rect.left;
        tip.style.left = `${Math.max(8, Math.min(rect.width - 210, rx > rect.width * 0.55 ? rx - 205 : rx + 12))}px`;
        tip.style.top = "8px";
      };
      gEl.addEventListener("mouseenter", show);
      gEl.addEventListener("touchstart", show, { passive: true });
      gEl.addEventListener("mouseleave", () => tip?.classList.add("hidden"));
    });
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
        keyMarkersSvg += `<line x1="${kx.toFixed(1)}" y1="${baseY}" x2="${kx.toFixed(1)}" y2="${baseY - hSpike}" stroke="#38BDF8" stroke-width="2" opacity="0.75"/>
          <text x="${kx.toFixed(1)}" y="${baseY + 12}" text-anchor="middle" fill="#7DD3FC" font-size="9" font-family="IBM Plex Mono">${kn > 0 ? `+${kn}` : kn}</text>`;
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

  const simWrap = $("#visSimChart");
  simWrap.innerHTML = `<svg viewBox="0 0 ${W} ${H}" id="visSmoothSvg">
    <defs>
      <linearGradient id="areaHit" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="#34D399" stop-opacity="0.58"/><stop offset="100%" stop-color="#34D399" stop-opacity="0.05"/></linearGradient>
      <linearGradient id="areaMiss" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="#64748B" stop-opacity="0.34"/><stop offset="100%" stop-color="#1E293B" stop-opacity="0.04"/></linearGradient>
    </defs>
    <path d="${areaPath(missPts)}" fill="url(#areaMiss)"/>
    <path d="${areaPath(hitPts)}" fill="url(#areaHit)"/>
    <path d="${strokePath}" fill="none" stroke="#F8FAFC" stroke-width="2.1" stroke-opacity="0.90"/>
    ${keyMarkersSvg}
    <line x1="${cx.toFixed(1)}" y1="${padT}" x2="${cx.toFixed(1)}" y2="${baseY}" stroke="#38BDF8" stroke-width="1.6" stroke-dasharray="3 3" opacity="0.88"/>
    <line x1="${tx.toFixed(1)}" y1="15" x2="${tx.toFixed(1)}" y2="${baseY + 3}" stroke="#FBBF24" stroke-width="2.2" stroke-dasharray="4 3"/>
    <line id="visSmoothCross" x1="0" y1="${padT}" x2="0" y2="${baseY}" stroke="#F8FAFC" stroke-width="1.2" stroke-dasharray="3 3" opacity="0"/>
    <circle id="visSmoothDot" cx="0" cy="0" r="4.5" fill="#F8FAFC" stroke="#090B10" stroke-width="1.5" opacity="0"/>
    <text x="${Math.min(W - 60, Math.max(60, tx)).toFixed(1)}" y="11" text-anchor="middle" fill="#FBBF24" font-size="10.5" font-weight="800" font-family="IBM Plex Mono">${esc(targetLabel)}</text>
    <text x="${padL}" y="${H - 6}" fill="#8B97AD" font-size="10.5" font-family="IBM Plex Mono">${lo.toFixed(0)}</text>
    <text x="${Math.min(W - 60, Math.max(60, cx)).toFixed(1)}" y="${H - 6}" text-anchor="middle" fill="#38BDF8" font-size="10.5" font-weight="700" font-family="IBM Plex Mono">Proj ${center.toFixed(1)}</text>
    <text x="${W - padR}" y="${H - 6}" text-anchor="end" fill="#8B97AD" font-size="10.5" font-family="IBM Plex Mono">${hi.toFixed(0)}</text>
    <rect id="visSmoothHit" x="${padL}" y="${padT}" width="${plotW}" height="${plotH}" fill="transparent" style="cursor:crosshair;"/>
  </svg><div class="chart-tooltip hidden" id="visSimTip"></div>`;
  const hitRect = simWrap.querySelector("#visSmoothHit");
  const crossLn = simWrap.querySelector("#visSmoothCross");
  const crossDot = simWrap.querySelector("#visSmoothDot");
  const tip = simWrap.querySelector("#visSimTip");
  if (hitRect && tip) {
    const onMove = (ev) => {
      const rect = simWrap.getBoundingClientRect();
      const svgEl = simWrap.querySelector("#visSmoothSvg");
      const sRect = svgEl.getBoundingClientRect();
      const clientX = ev.touches?.[0]?.clientX ?? ev.clientX;
      const svgX = ((clientX - sRect.left) / Math.max(1, sRect.width)) * W;
      const frac = Math.max(0, Math.min(1, (svgX - padL) / plotW));
      const idx = Math.min(pts.length - 1, Math.max(0, Math.round(frac * (pts.length - 1))));
      const pt = pts[idx];
      if (!pt) return;
      const px = sx(pt.x), py = sy(pt.d);
      const isCash = winAbove ? (pt.x >= targetThreshold) : (pt.x <= targetThreshold);
      const z = (pt.x - center) / sigma;
      const tailP = 0.5 * (1 - (z / Math.sqrt(1 + z * z * 0.42))); // fast visual tail estimate
      const clearPct = Math.max(1, Math.min(99, Math.round((winAbove ? tailP : (1 - tailP)) * 100)));
      crossLn.setAttribute("x1", px.toFixed(1)); crossLn.setAttribute("x2", px.toFixed(1)); crossLn.setAttribute("opacity", "0.75");
      crossDot.setAttribute("cx", px.toFixed(1)); crossDot.setAttribute("cy", py.toFixed(1)); crossDot.setAttribute("opacity", "1");
      tip.innerHTML = `
        <div class="ct-head"><span class="mono" style="font-weight:800;color:#FFF">Outcome: ${pt.x >= 0 && isSpreadOrMl ? "+" : ""}${pt.x.toFixed(1)}</span><span class="acc-pill ${isCash ? "bullseye" : "off"}">${isCash ? "CASHES" : "MISSES"}</span></div>
        <div class="ct-sub mono">${winAbove ? "≥" : "≤"} ${pt.x.toFixed(1)} approx. ~${clearPct}% · Target ${targetThreshold.toFixed(1)}</div>`;
      tip.classList.remove("hidden");
      const rx = clientX - rect.left;
      tip.style.left = `${Math.max(8, Math.min(rect.width - 215, rx > rect.width * 0.55 ? rx - 210 : rx + 12))}px`;
      tip.style.top = "8px";
    };
    hitRect.addEventListener("mousemove", onMove);
    hitRect.addEventListener("touchstart", onMove, { passive: true });
    hitRect.addEventListener("touchmove", onMove, { passive: true });
    hitRect.addEventListener("mouseleave", () => {
      tip.classList.add("hidden");
      crossLn?.setAttribute("opacity", "0");
      crossDot?.setAttribute("opacity", "0");
    });
  }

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
  if (sig.sport === "TENNIS") return " rating pts";
  if (sig.sport === "NHL" && sig.marketCat !== "PROP") return " goals";
  if (sig.marketCat === "PROP") {
    if (lbl.includes("market anchor")) return " impact";
    return ` ${sig.statType || ""}`;
  }
  return " pts";
}

function renderPlainEnglishFactors(sig, adjProb, activeAsk, effCost, vCls) {
  const hasWhatIf = Boolean(sig.whatIf && sig.whatIf.label);
  $("#visWhatIfWrap").classList.toggle("hidden", !hasWhatIf);
  if (hasWhatIf) {
    $("#visWhatIfLabel").textContent = sig.whatIf.label;
    $("#visWhatIfToggle").checked = state.whatIfActive;
  }

  let facs = Array.isArray(sig.factors) && sig.factors.length ? sig.factors : [];
  if (!facs.length && sig.marketCat === "PROP" && sig.vis) {
    const sDir = sig.side === "under" ? -1 : 1;
    const avgV = Number(sig.vis.playerAvg ?? sig.projMu ?? 0);
    const ln = Number(sig.lineVal ?? 0.5);
    facs = [
      { label: "Rolling Player Baseline", impactPts: Number(((avgV - ln) * sDir).toFixed(2)), detail: `${sig.playerName} averages ${avgV.toFixed(1)} ${sig.statType} (line ${ln})` },
      { label: "Matchup-Adjusted Projection", impactPts: Number(((Number(sig.vis.adjMu ?? avgV) - avgV) * sDir).toFixed(2)), detail: `Facing ${sig.vis.oppName || "opponent"}` }
    ];
  }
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

  const pcBox = $("#visProsCons");
  if (pcBox) {
    const proItems = helpers.slice(0, 3).map((f) => `<li><strong>${esc(f.label)}:</strong> ${esc(f.detail || "")}</li>`).join("")
      || `<li>Balanced model numbers supporting ${esc(sig.pickLabel)}.</li>`;
    const conItems = hurters.slice(0, 3).map((f) => `<li><strong>${esc(f.label)}:</strong> ${esc(f.detail || "")}</li>`).join("")
      || `<li>No major opposing model drag detected — watch live price vs Max Buy (${fmtPct(calcMaxBuy(adjProb, state.theta), 1)}).</li>`;
    pcBox.innerHTML = `
      <div class="pc-box pros"><div class="pc-head pos">✓ WHY WE LIKE THIS PICK</div><ul class="pc-list">${proItems}</ul></div>
      <div class="pc-box cons"><div class="pc-head neg">⚠ MAIN WATCHOUTS</div><ul class="pc-list">${conItems}</ul></div>`;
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

/* ---------- Last-10 Results Widgets (Player Props + Both Teams) & Broadcast Nuggets ---------- */

function findMatchupForSignal(sig) {
  const list = state.board?.matchups || [];
  return list.find((g) => g.gameKey === sig?.gameKey) || null;
}

function renderTeamL10BoxHtml(teamName, teamLogo, games, sport, sig = null) {
  const list = Array.isArray(games) ? games : [];
  if (!list.length) {
    return `<div class="l10-team-box">
      <div class="l10-team-head">
        <div class="l10-team-title"><div class="logo-box" style="width:24px;height:24px;">${logoHtml(teamLogo, teamName)}</div><span>${esc(teamName)}</span></div>
        <span class="muted mono" style="font-size:11px;">Run Quant Brain to populate Last 10</span>
      </div>
    </div>`;
  }

  if (sport === "TENNIS") {
    const wins = list.filter((x) => x.w === 1).length;
    const losses = list.length - wins;
    return `<div class="l10-team-box">
      <div class="l10-team-head">
        <div class="l10-team-title"><div class="logo-box" style="width:24px;height:24px;">${logoHtml(teamLogo, teamName)}</div><span>${esc(teamName)}</span></div>
        <span class="mono" style="font-size:12px;"><strong>${wins}-${losses}</strong> in last ${list.length}</span>
      </div>
      <div class="l10-chips-grid">
        ${[...list].reverse().map((m) => `
          <div class="l10-game-chip ${m.w ? "is-rel-hit" : ""}">
            <div style="display:flex;align-items:center;gap:6px;min-width:0;">
              <span class="l10-wl ${m.w ? "w" : "l"}">${m.w ? "W" : "L"}</span>
              <span style="color:#FFF;font-weight:700;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">vs ${esc(m.o)}</span>
            </div>
            <span class="muted">${esc(m.sc || "")} · ${esc(m.s || "H")} · ${esc(m.d || "")}</span>
          </div>`).join("")}
      </div>
    </div>`;
  }

  const wins = list.filter((g) => Number(g.pf) > Number(g.pa)).length;
  const losses = list.length - wins;
  const avgPf = (list.reduce((a, b) => a + Number(b.pf || 0), 0) / list.length).toFixed(1);
  const avgPa = (list.reduce((a, b) => a + Number(b.pa || 0), 0) / list.length).toFixed(1);
  const isTotalPick = sig && sig.marketType === "Total" && isFinite(Number(sig.lineVal));
  const totLine = isTotalPick ? Number(sig.lineVal) : null;
  const wantOver = sig?.side !== "under";

  let relNote = `Avg ${avgPf}–${avgPa}`;
  if (isTotalPick) {
    const relHits = list.filter((g) => {
      const t = Number(g.pf) + Number(g.pa);
      return wantOver ? (t > totLine) : (t < totLine);
    }).length;
    relNote = `${relHits}/${list.length} ${wantOver ? "Over" : "Under"} ${totLine} · Avg ${avgPf}–${avgPa}`;
  }

  return `<div class="l10-team-box">
    <div class="l10-team-head">
      <div class="l10-team-title"><div class="logo-box" style="width:24px;height:24px;">${logoHtml(teamLogo, teamName)}</div><span>${esc(teamName)}</span></div>
      <span class="mono" style="font-size:11.5px;"><strong>${wins}-${losses}</strong> · <span class="muted">${esc(relNote)}</span></span>
    </div>
    <div class="l10-chips-grid">
      ${[...list].reverse().map((g) => {
        const pf = Number(g.pf || 0), pa = Number(g.pa || 0);
        const diff = pf - pa;
        const win = diff > 0;
        const tot = pf + pa;
        const loc = g.h === 1 ? "vs" : (g.h === 2 ? "N" : "@");
        const relHit = isTotalPick ? (wantOver ? tot > totLine : tot < totLine) : win;
        const rightTxt = isTotalPick
          ? `${pf}-${pa} (T:${tot})`
          : `${pf}-${pa} (${diff >= 0 ? "+" : ""}${diff}${g.ot ? " OT" : ""})`;
        return `<div class="l10-game-chip ${relHit ? "is-rel-hit" : ""}" title="${esc(`${g.d}: ${teamName} ${pf}-${pa} ${loc} ${g.o}`)}">
          <div style="display:flex;align-items:center;gap:6px;min-width:0;">
            <span class="l10-wl ${win ? "w" : "l"}">${win ? "W" : "L"}</span>
            <span style="color:#FFF;font-weight:700;">${esc(loc)} ${esc(g.o)}</span>
          </div>
          <span class="${win ? "pos" : "muted"}" style="font-weight:700;">${esc(rightTxt)}</span>
        </div>`;
      }).join("")}
    </div>
  </div>`;
}

function renderMatchupDrawerExtras(g) {
  const nugs = Array.isArray(g.meta?.nuggets) ? g.meta.nuggets : [];
  const aL10 = Array.isArray(g.meta?.awayLast10) ? g.meta.awayLast10 : [];
  const hL10 = Array.isArray(g.meta?.homeLast10) ? g.meta.homeLast10 : [];
  if (!nugs.length && !aL10.length && !hL10.length) return "";

  const nugsHtml = nugs.length ? `
    <div>
      <div class="mini-lbl" style="margin-bottom:7px;">🎙️ BROADCAST BOOTH NUGGETS (FUN CONTEXT · SEPARATE FROM MODEL)</div>
      <div class="nug-grid">
        ${nugs.map((n) => `
          <div class="nugget-card tone-${esc(n.tone || "amethyst")}">
            <div class="nug-top"><span class="nug-tag">${esc(n.icon || "🎙️")} ${esc(n.tag || "NUGGET")}</span></div>
            <p class="nug-text">${esc(n.text)}</p>
          </div>`).join("")}
      </div>
    </div>` : "";

  const l10Html = (aL10.length || hL10.length) ? `
    <div>
      <div class="mini-lbl" style="margin-bottom:7px;">LAST 10 GAMES RESULTS</div>
      <div class="l10-teams-grid">
        ${renderTeamL10BoxHtml(g.awayTeam, g.awayLogo, aL10, g.sport)}
        ${renderTeamL10BoxHtml(g.homeTeam, g.homeLogo, hL10, g.sport)}
      </div>
    </div>` : "";

  return `<div class="drawer-extras">${nugsHtml}${l10Html}</div>`;
}

function renderLast10Section(sig) {
  const body = $("#visLast10Body");
  const ey = $("#visLast10Eyebrow");
  const ttl = $("#visLast10Title");
  const badge = $("#visLast10Badge");
  if (!body) return;

  const g = findMatchupForSignal(sig);

  if (sig.marketCat === "PROP") {
    const logs = Array.isArray(sig.vis?.pLast10) ? sig.vis.pLast10 : [];
    const stat = sig.statType || sig.marketType || "Stat";
    const line = Number(sig.lineVal || 0.5);
    const wholeT = sig.vis?.wholeTarget || Math.ceil(line);
    const pickOver = sig.side !== "under";

    if (ey) ey.textContent = `5 · ${sig.sport} PLAYER LAST 10 GAMES (${stat.toUpperCase()})`;
    if (ttl) ttl.textContent = `${sig.playerName} — Last ${logs.length || 10} Games vs. ${sig.pickLabel}`;

    if (!logs.length) {
      if (badge) badge.textContent = "AWAITING BRAIN REFRESH";
      body.innerHTML = `<div class="empty-card" style="padding:18px;">Run the updated <strong>${esc(sig.sport)} Quant Brain</strong> workflow in GitHub Actions once to populate ${esc(sig.playerName)}'s exact Last-10 game log.</div>`;
      return;
    }

    const hits = logs.filter((x) => x.hit === 1).length;
    const hitPct = Math.round((hits / logs.length) * 100);
    const avgVal = (logs.reduce((a, b) => a + Number(b.v || 0), 0) / logs.length).toFixed(1);
    const maxV = Math.max(line * 1.25, 1, ...logs.map((x) => Number(x.v || 0)));

    if (badge) badge.textContent = `${sig.streakLen >= 3 ? `🔥 ${sig.streakLen} STRAIGHT · ` : ""}${hits}/${logs.length} L${logs.length} (${hitPct}%) · AVG ${avgVal}`;

    body.innerHTML = `<div class="l10-prop-wrap">
      <div class="l10-prop-summary">
        <span class="plain-note">Green bars show games where <strong>${esc(sig.playerName)}</strong> would have cashed <strong>${esc(sig.pickLabel)}</strong> (${pickOver ? `${wholeT}+` : `Under ${wholeT}`} ${esc(stat)}).</span>
        <span class="mono" style="font-size:12.5px;">L${logs.length} Avg: <strong style="color:var(--amethyst-hi)">${avgVal} ${esc(stat)}</strong> · Line: <strong style="color:var(--gold)">${line}</strong></span>
      </div>
      <div class="l10-bars-grid">
        ${(() => {
          const showCut = stat !== "DD" && stat !== "TD" && isFinite(line) && line > 0;
          const linePct = showCut ? Math.max(6, Math.min(94, Math.round((line / maxV) * 100))) : 0;
          return logs.map((x) => {
            const v = Number(x.v || 0);
            const pctH = Math.max(8, Math.round((v / maxV) * 100));
            const isHit = x.hit === 1;
            const lblVal = (stat === "DD" || stat === "TD") ? (v >= 1 ? "YES" : "NO") : String(v);
            return `<div class="l10-bar-col" title="${esc(`${x.d} vs ${x.o}: ${v} ${stat} (${isHit ? "HIT" : "MISS"})`)}">
              <span class="l10-bar-val ${isHit ? "pos" : "muted"}">${esc(lblVal)}</span>
              <div class="l10-bar-track">${showCut ? `<div class="l10-bar-cut" style="bottom:${linePct}%"></div>` : ""}<div class="l10-bar-fill ${isHit ? "hit" : "miss"}" style="height:${pctH}%"></div></div>
              <span class="l10-bar-opp">${esc(x.o || "OPP")}</span>
              <span class="l10-bar-date">${esc(x.d || "")}</span>
            </div>`;
          }).join("");
        })()}
      </div>
    </div>`;
    return;
  }

  const aL10 = Array.isArray(g?.meta?.awayLast10) ? g.meta.awayLast10 : [];
  const hL10 = Array.isArray(g?.meta?.homeLast10) ? g.meta.homeLast10 : [];
  if (ey) ey.textContent = `5 · ${sig.sport} LAST 10 GAMES RESULTS`;
  if (ttl) ttl.textContent = `${sig.awayTeam} vs. ${sig.homeTeam} — Recent 10-Game Scores`;
  if (badge) badge.textContent = sig.marketType === "Total" ? `HIGHLIGHTED VS ${sig.side.toUpperCase()} ${sig.lineVal}` : "W/L & FINAL SCORES";

  body.innerHTML = `<div class="l10-teams-grid">
    ${renderTeamL10BoxHtml(sig.awayTeam, sig.awayLogo, aL10, sig.sport, sig)}
    ${renderTeamL10BoxHtml(sig.homeTeam, sig.homeLogo, hL10, sig.sport, sig)}
  </div>`;
}

function renderBroadcastNuggetsSection(sig) {
  const body = $("#visNuggetsBody");
  const ttl = $("#visNuggetsTitle");
  if (!body) return;
  const g = findMatchupForSignal(sig);
  const nugs = Array.isArray(g?.meta?.nuggets) ? g.meta.nuggets : [];
  if (ttl) ttl.textContent = `Broadcast Booth — ${sig.matchup}`;
  if (!nugs.length) {
    body.innerHTML = `<div class="empty-card" style="padding:18px;">Run the updated Quant Brain + Sync Now to generate live TV-booth nuggets for this matchup.</div>`;
    return;
  }
  body.innerHTML = nugs.map((n) => `
    <div class="nugget-card tone-${esc(n.tone || "amethyst")}">
      <div class="nug-top"><span class="nug-tag">${esc(n.icon || "🎙️")} ${esc(n.tag || "NUGGET")}</span></div>
      <p class="nug-text">${esc(n.text)}</p>
    </div>`).join("");
}

/* ---------- Settled Results Final Score + Exact Margin/Stat Difference Formatter ---------- */

function formatSettledScoreDetail(p) {
  const raw = String(p?.finalScore || "").trim();
  if (!raw) return { main: "—", diff: "", tone: "muted" };

  const parenM = raw.match(/^(.+?)\s*\(([^)]+)\)$/);
  if (parenM && /won by|lost by|covered by|missed by|vs\s+\d|push|tie|sets|void/i.test(parenM[2])) {
    const tone = p.result === "Win" ? "pos" : (p.result === "Loss" ? "neg" : "muted");
    return { main: parenM[1].trim(), diff: parenM[2].trim(), tone };
  }

  const tone = p.result === "Win" ? "pos" : (p.result === "Loss" ? "neg" : "muted");
  const line = (p.lineVal != null && isFinite(Number(p.lineVal))) ? Number(p.lineVal) : null;

  const totM = raw.match(/^Total\s+(\d+(?:\.\d+)?)\s*\(([^)]+)\)/i);
  if (totM) {
    const tot = Number(totM[1]);
    const ln = line || Number((String(p.pickLabel || "").match(/(?:Over|Under)\s+(\d+(?:\.\d+)?)/i) || [])[1]);
    if (isFinite(ln) && ln > 0) {
      const d = Math.round((tot - ln) * 10) / 10;
      return { main: `${totM[2]} (Tot ${tot})`, diff: `${d >= 0 ? "+" : ""}${d} vs ${ln}`, tone };
    }
    return { main: `${totM[2]}`, diff: `Total ${tot}`, tone };
  }

  const scM = raw.match(/^([A-Z0-9]+)\s+(\d+)\s*-\s*([A-Z0-9]+)\s+(\d+)$/i);
  if (scM) {
    const aS = Number(scM[2]), hS = Number(scM[4]);
    const side = String(p.side || "").toLowerCase();
    const teamDiff = side === "home" ? (hS - aS) : (side === "away" ? (aS - hS) : Math.abs(hS - aS));
    const spM = String(p.pickLabel || "").match(/([+-]\d+(?:\.\d+)?)$/);
    const spLine = spM ? Number(spM[1]) : (line && line !== 0 ? line : null);
    if (p.marketType === "Spread" && spLine != null && isFinite(spLine)) {
      const cov = Math.round((teamDiff + spLine) * 10) / 10;
      const verdict = cov > 0 ? `Covered by ${Math.abs(cov)}` : (cov < 0 ? `Missed by ${Math.abs(cov)}` : "Push");
      return { main: raw, diff: `${teamDiff >= 0 ? "+" : ""}${teamDiff} · ${verdict}`, tone };
    }
    const absD = Math.abs(hS - aS);
    return { main: raw, diff: p.result === "Win" ? `Won by ${absD}` : (p.result === "Loss" ? `Lost by ${absD}` : `Diff ${absD}`), tone };
  }

  const prM = raw.match(/^(\d+(?:\.\d+)?)\s+(.+)$/);
  if (prM && p.marketCat === "PROP" && line != null && isFinite(line)) {
    const act = Number(prM[1]);
    const d = Math.round((act - line) * 10) / 10;
    return { main: raw, diff: `${d >= 0 ? "+" : ""}${d} vs ${line}`, tone };
  }

  return { main: raw, diff: "", tone };
}

function renderSlateMap(signals) {
  const plotted = signals.filter((s) => s.pmAsk != null && isFinite(s.pmAsk));
  $("#visMapMeta").textContent = `${plotted.length} priced markets plotted · Hover any dot for details`;
  const box = $("#visMapSvg");
  if (!plotted.length) {
    box.innerHTML = `<div class="empty-card">No live Polymarket US asks available to plot yet.</div>`;
    return;
  }

  const W = 760, H = 315, padL = 56, padR = 24, padT = 20, padB = 38;
  const maxE = Math.max(0.12, ...plotted.map((s) => Math.abs(s.liveEdge)));
  const minE = -Math.min(0.08, maxE);
  const sx = (p) => padL + ((Math.max(0.05, Math.min(0.95, p)) - 0.05) / 0.9) * (W - padL - padR);
  const sy = (e) => padT + (1 - ((Math.max(minE, Math.min(maxE, e)) - minE) / (maxE - minE))) * (H - padT - padB);
  const yZero = sy(0);
  const yPlay = sy(0.015);

  const dots = plotted.map((s, idx) => {
    const col = s.liveTier === "ABSOLUTELY MENTAL" ? "#FACC15" : (s.liveTier === "MENTAL" ? "#A855F7" : (s.liveTier === "REASONABLE EDGE" ? "#34D399" : (s.liveTier === "SMALL EDGE" ? "#38BDF8" : "#64748B")));
    return `<g class="map-dot" data-map-idx="${idx}" data-map-pick="${esc(s.sigKey)}" style="cursor:pointer">
      <circle cx="${sx(s.modelProb).toFixed(1)}" cy="${sy(s.liveEdge).toFixed(1)}" r="${s.liveTier === "PASS" ? 5 : 7.8}" fill="${col}" stroke="#070911" stroke-width="1.5"/>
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
  </svg>
  <div class="chart-tooltip hidden" id="visMapTooltip"></div>`;

  const tip = box.querySelector("#visMapTooltip");
  box.querySelectorAll("[data-map-pick]").forEach((g) => {
    g.addEventListener("click", () => openSignalInVisuals(g.dataset.mapPick));
    g.addEventListener("mouseenter", (ev) => {
      const s = plotted[Number(g.dataset.mapIdx)];
      if (!s || !tip) return;
      tip.innerHTML = `
        <div class="ct-head">
          <span class="league-chip">${sportLogoHtml(s.sport)}<span>${esc(s.sport)}</span></span>
          <span class="tier-pill ${s.livePlayable ? s.tierCls : "tp-pass"}" style="font-size:9.5px;padding:2px 6px;">${esc(s.livePlayable ? s.liveTier : "PASS")}</span>
        </div>
        <div class="ct-title">${esc(s.pickLabel)}</div>
        <div class="ct-sub">${esc(s.matchup)}</div>
        <div class="ct-grid">
          <div class="ct-stat"><span class="ct-stat-lbl">Model Win %</span><span class="ct-stat-val">${fmtPct(s.modelProb, 1)}</span></div>
          <div class="ct-stat"><span class="ct-stat-lbl">PM-US Ask</span><span class="ct-stat-val" style="color:var(--cyan)">${fmtPct(s.pmAsk, 1)}</span></div>
          <div class="ct-stat"><span class="ct-stat-lbl">Net Edge</span><span class="ct-stat-val ${s.liveEdge >= 0.015 ? "pos" : "neg"}">${fmtSignedPct(s.liveEdge, 1)}</span></div>
          <div class="ct-stat"><span class="ct-stat-lbl">Est. ROI</span><span class="ct-stat-val ${(s.liveRoi || 0) >= 0 ? "pos" : "neg"}">${s.liveRoi != null ? fmtSignedPct(s.liveRoi, 1) : "—"}</span></div>
        </div>
        <div class="ct-sub" style="color:var(--amethyst-hi);margin-top:2px;">Click dot to inspect in Pick Explorer →</div>
      `;
      tip.classList.remove("hidden");
      const rect = box.getBoundingClientRect();
      const relX = ev.clientX - rect.left;
      const relY = ev.clientY - rect.top;
      const flipLeft = relX > rect.width * 0.56;
      tip.style.left = `${Math.max(10, flipLeft ? relX - 255 : relX + 16)}px`;
      tip.style.top = `${Math.max(8, Math.min(rect.height - 155, relY - 30))}px`;
    });
    g.addEventListener("mouseleave", () => tip?.classList.add("hidden"));
  });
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
      if (state.shocksFreshFilter === "FRESH" && sh.isFreshShock === false) return false;
      if (state.shocksFreshFilter === "PRICED" && sh.isFreshShock !== false) return false;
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

    return `<article class="sig-card ${sh.severity === "HIGH" ? "is-mental" : ""} ${sh.linkedSigKey ? "clickable-card" : ""}" ${sh.linkedSigKey ? `data-inspect="${esc(sh.linkedSigKey)}" role="button" tabindex="0"` : ""}>
      <div class="card-head">
        <div class="card-tags">
          <span class="league-chip">${sportLogoHtml(sh.sport)}<span>${esc(sh.sport)}</span></span>
          <span class="cat-chip">${esc(sh.team)}</span>
          ${sh.timeStr ? renderTimeChip(sh.startMs, sh.timeStr, sh.sport) : ""}
        </div>
        <span class="tier-pill ${sevCls}">${esc(sh.status)}</span>
      </div>

      <div class="prop-hero">
        ${playerAvatarHtml({ sport: sh.sport, playerId: sh.playerId, headshotUrl: sh.headshotUrl, playerName: sh.playerName, playerTeamLogo: sh.teamLogo, playerTeam: sh.team }, "sm")}
        <div class="prop-identity">
          <div class="prop-player-name">${esc(sh.playerName)}</div>
          <div class="prop-meta-line">
            ${sh.position ? `<span class="prop-pos-chip">${esc(sh.position)}</span>` : ""}
            <span class="shock-fresh-pill ${sh.isFreshShock !== false ? "fresh" : "priced"}">${sh.isFreshShock !== false ? "⚡ FRESH LINE SHOCK" : "📋 PRICED INTO SOS"}</span>
          </div>
        </div>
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
        ${sh.linkedSigKey ? `<span class="card-cta-hint">Inspect Game →</span>` : ""}
      </div>
    </article>`;
  }).join("");

  bindClickableInspect(box);
}

/* ==================== TAB 5: OPEN RESULTS STUDIO & ENGINE LAB (100% ROI % · LIVE HOVER) ==================== */

function pickReturnRate(p, theta) {
  if (!p || (p.result !== "Win" && p.result !== "Loss")) return 0;
  const eff = effectiveCost(Number(p.entryAsk), theta);
  if (!isFinite(eff) || eff <= 0) return 0;
  return p.result === "Win" ? ((1 / eff) - 1) : -1;
}

function getPickSideCategory(p) {
  if (p?.signalCategory === "FAVORITE_EDGE" || p?.signalCategory === "UNDERDOG_VALUE") return p.signalCategory;
  return Number(p?.modelProb || 0.5) >= 0.50 ? "FAVORITE_EDGE" : "UNDERDOG_VALUE";
}

function getClientCstDateIso() {
  try {
    return new Intl.DateTimeFormat("en-CA", { timeZone: "America/Chicago", year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date());
  } catch {
    return new Date().toISOString().slice(0, 10);
  }
}

function getLabFilteredPicks(r) {
  const all = Array.isArray(r?.recentPicks) ? r.recentPicks : [];
  const todayIso = state.board?.dateIso || getClientCstDateIso();
  const nowMs = Date.now();
  const q = state.labSearch.trim().toLowerCase();

  return all.filter((p) => {
    if (state.labSport !== "ALL" && p.sport !== state.labSport) return false;
    if (state.labCat !== "ALL" && p.marketCat !== state.labCat) return false;
    const sub = p.marketCat === "PROP" ? (p.statType || p.marketType) : p.marketType;
    if (state.labSubcat !== "ALL" && sub !== state.labSubcat) return false;
    if (state.labTier !== "ALL" && p.tier !== state.labTier) return false;
    if (state.labSide !== "ALL" && getPickSideCategory(p) !== state.labSide) return false;

    if (state.labDate === "TODAY" && p.date !== todayIso) return false;
    if (state.labDate === "7D" || state.labDate === "30D") {
      const days = state.labDate === "7D" ? 7 : 30;
      const pMs = p.lockedAt || Date.parse(`${p.date}T12:00:00Z`) || 0;
      if (pMs && (nowMs - pMs) > days * 86400000) return false;
    }

    if (q) {
      const hay = `${p.pickLabel} ${p.matchup} ${p.playerName || ""} ${p.sport} ${sub}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
}

function summarizeSlice(picks, theta) {
  let wins = 0, losses = 0, voids = 0, pending = 0;
  let roiSum = 0, clvSum = 0, clvCnt = 0, clvBeat = 0, edgeSum = 0, edgeCnt = 0;
  const settledChrono = [];

  for (const p of picks) {
    if (p.netEdge != null && isFinite(p.netEdge)) { edgeSum += p.netEdge; edgeCnt++; }
    if (p.result === "Pending") { pending++; continue; }
    if (p.result === "Void") { voids++; continue; }
    if (p.result === "Win" || p.result === "Loss") {
      if (p.result === "Win") wins++; else losses++;
      const ret = pickReturnRate(p, theta);
      roiSum += ret;
      if (p.clv != null && isFinite(p.clv)) {
        clvSum += p.clv; clvCnt++;
        if (p.clv > 0.0005) clvBeat++;
      }
      settledChrono.push({ ...p, retRate: ret });
    }
  }

  settledChrono.sort((a, b) => Number(a.gradedAt || a.lockedAt || 0) - Number(b.gradedAt || b.lockedAt || 0));

  let streakType = "", streakN = 0;
  for (let i = settledChrono.length - 1; i >= 0; i--) {
    const res = settledChrono[i].result;
    if (!streakType) { streakType = res; streakN = 1; }
    else if (res === streakType) streakN++;
    else break;
  }

  const settled = wins + losses;
  return {
    wins, losses, voids, pending, settled, roiSum,
    winPct: settled ? (wins / settled) : null,
    flatRoi: settled ? (roiSum / settled) : null,
    avgClv: clvCnt ? (clvSum / clvCnt) : null,
    clvBeatPct: clvCnt ? (clvBeat / clvCnt) : null,
    avgEdge: edgeCnt ? (edgeSum / edgeCnt) : null,
    streakLabel: streakN ? `${streakN}${streakType === "Win" ? "W" : "L"}` : "-",
    streakPos: streakType === "Win",
    settledChrono
  };
}

function buildPlainCalBadge(cal) {
  if (!cal || !cal.settledN || cal.settledN < 15) {
    return `<span class="cal-pill cal-learn" title="Auto-tuning turns on at 15 settled picks in this stat">Building (${cal?.settledN || 0}/15)</span>`;
  }
  if (cal.status === "TRUSTED") {
    return `<span class="cal-pill cal-trust" title="Beating closing market · Model trusted slightly more">Outperforming Market</span>`;
  }
  if (cal.status === "DAMPENED") {
    return `<span class="cal-pill cal-damp" title="Trailing closing market · Guardrail tightened automatically">Tightened Guardrail</span>`;
  }
  return `<span class="cal-pill cal-neutral" title="Calibrated on ${cal.settledN} settled picks">Balanced (${cal.settledN}g)</span>`;
}

function lookupSubcatCal(r, sport, marketCat, sub) {
  const b = r?.sportBreakdown?.[sport];
  if (!b) return null;
  const list = marketCat === "PROP" ? (b.propSubs || []) : (b.lineSubs || []);
  const hit = list.find((x) => x.key === sub || x.label === sub);
  return hit?.calibration || null;
}

/* ---------- Interactive Crosshair + Instant Floating Tooltip ROI Timeline ---------- */

function renderLabProfitChart(stats) {
  const box = $("#labEquitySvg");
  const meta = $("#labEquityMeta");
  const head = $("#labProfitHeadline");
  if (!box) return;

  const chrono = stats.settledChrono;
  if (state.labProfitMode === "DAILY") {
    if (head) head.textContent = "Daily ROI % by Date";
    if (!chrono.length) {
      if (meta) meta.textContent = `0 settled · ${stats.pending} pending`;
      box.innerHTML = `<div style="padding:30px 12px;text-align:center;color:var(--muted);font-size:13px;">Daily ROI % bars will appear here as picks in this slice settle.</div>`;
      return;
    }
    const byDay = new Map();
    for (const p of chrono) {
      const d = p.date || "Unknown";
      if (!byDay.has(d)) byDay.set(d, { date: d, roiSum: 0, wins: 0, losses: 0, sports: new Set() });
      const row = byDay.get(d);
      row.roiSum += p.retRate;
      if (p.result === "Win") row.wins++; else row.losses++;
      row.sports.add(p.sport);
    }
    const days = Array.from(byDay.values())
      .map((d) => {
        const n = d.wins + d.losses;
        return { ...d, n, roi: n ? (d.roiSum / n) : 0, winPct: n ? (d.wins / n) : 0 };
      })
      .sort((a, b) => a.date.localeCompare(b.date));

    const maxAbs = Math.max(0.15, ...days.map((d) => Math.abs(d.roi)));
    if (meta) {
      meta.innerHTML = `${days.length} day${days.length === 1 ? "" : "s"} · Overall <strong class="${(stats.flatRoi || 0) >= 0 ? "pos" : "neg"}">${stats.flatRoi != null ? fmtSignedPct(stats.flatRoi, 1) : "0.0%"} ROI</strong>`;
    }

    const W = 760, H = 225, padL = 56, padR = 22, padT = 24, padB = 34;
    const midY = padT + (H - padT - padB) / 2;
    const halfH = (H - padT - padB) / 2;
    const slotW = (W - padL - padR) / Math.max(1, days.length);
    const bw = Math.min(58, Math.max(12, slotW * 0.62));

    const barsSvg = days.map((d, i) => {
      const cx = padL + (i + 0.5) * slotW;
      const h = Math.max(4, (Math.abs(d.roi) / maxAbs) * (halfH - 14));
      const y = d.roi >= 0 ? (midY - h) : midY;
      const col = d.roi >= 0 ? "#34D399" : "#F43F5E";
      const valY = d.roi >= 0 ? (y - 6) : (y + h + 13);
      return `<g data-day-bar="${i}">
        <rect x="${(cx - bw / 2).toFixed(1)}" y="${y.toFixed(1)}" width="${bw.toFixed(1)}" height="${h.toFixed(1)}" rx="5" fill="${col}" opacity="0.88" class="roi-bar"/>
        <text x="${cx.toFixed(1)}" y="${valY.toFixed(1)}" text-anchor="middle" fill="${col}" font-size="10.5" font-weight="700" font-family="IBM Plex Mono">${fmtSignedPct(d.roi, 0)}</text>
        <text x="${cx.toFixed(1)}" y="${H - 10}" text-anchor="middle" fill="#8492A8" font-size="10" font-family="IBM Plex Mono">${esc(d.date.slice(5))}</text>
      </g>`;
    }).join("");

    box.innerHTML = `<svg viewBox="0 0 ${W} ${H}" id="labChartSvgEl">
      <line x1="${padL}" y1="${midY.toFixed(1)}" x2="${W - padR}" y2="${midY.toFixed(1)}" stroke="#475569" stroke-width="1.2" stroke-dasharray="4 3"/>
      <text x="${padL - 8}" y="${(midY + 4).toFixed(1)}" text-anchor="end" fill="#94A3B8" font-size="10.5" font-family="IBM Plex Mono">0%</text>
      <text x="${padL - 8}" y="${padT + 4}" text-anchor="end" fill="#34D399" font-size="10.5" font-family="IBM Plex Mono">${fmtSignedPct(maxAbs, 0)}</text>
      <text x="${padL - 8}" y="${H - padB + 4}" text-anchor="end" fill="#F43F5E" font-size="10.5" font-family="IBM Plex Mono">${fmtSignedPct(-maxAbs, 0)}</text>
      ${barsSvg}
      <line id="labCrossLine" x1="0" y1="${padT}" x2="0" y2="${H - padB}" stroke="#C084FC" stroke-width="1.5" stroke-dasharray="3 3" opacity="0"/>
      <rect id="labChartOverlay" x="${padL}" y="${padT}" width="${W - padL - padR}" height="${H - padT - padB}" fill="transparent" style="cursor:crosshair"/>
    </svg>
    <div class="chart-tooltip hidden" id="labChartTooltip"></div>`;

    const svgEl = box.querySelector("#labChartSvgEl");
    const overlay = box.querySelector("#labChartOverlay");
    const cross = box.querySelector("#labCrossLine");
    const tip = box.querySelector("#labChartTooltip");

    const showDay = (clientX) => {
      const rect = svgEl.getBoundingClientRect();
      const svgX = ((clientX - rect.left) / rect.width) * W;
      const idx = Math.max(0, Math.min(days.length - 1, Math.floor((svgX - padL) / slotW)));
      const d = days[idx];
      const cx = padL + (idx + 0.5) * slotW;
      cross.setAttribute("x1", cx.toFixed(1));
      cross.setAttribute("x2", cx.toFixed(1));
      cross.setAttribute("opacity", "0.85");

      tip.innerHTML = `
        <div class="ct-head">
          <strong style="color:#FFF" class="mono">${esc(d.date)}</strong>
          <span class="cal-pill ${d.roi >= 0 ? "cal-trust" : "cal-damp"}">${fmtSignedPct(d.roi, 1)} ROI</span>
        </div>
        <div class="ct-grid">
          <div class="ct-stat"><span class="ct-stat-lbl">Record</span><span class="ct-stat-val">${d.wins}-${d.losses}</span></div>
          <div class="ct-stat"><span class="ct-stat-lbl">Win Rate</span><span class="ct-stat-val">${fmtPct(d.winPct, 1)}</span></div>
        </div>
        <div class="ct-sub">Sports graded: ${esc(Array.from(d.sports).join(" · "))}</div>
      `;
      tip.classList.remove("hidden");
      const boxRect = box.getBoundingClientRect();
      const relX = clientX - boxRect.left;
      const flipLeft = relX > boxRect.width * 0.55;
      tip.style.left = `${Math.max(10, Math.min(boxRect.width - 250, flipLeft ? relX - 246 : relX + 16))}px`;
      tip.style.top = "14px";
    };

    const hideTip = () => { cross.setAttribute("opacity", "0"); tip.classList.add("hidden"); };
    overlay.addEventListener("mousemove", (e) => showDay(e.clientX));
    overlay.addEventListener("touchstart", (e) => { if (e.touches[0]) showDay(e.touches[0].clientX); }, { passive: true });
    overlay.addEventListener("touchmove", (e) => { if (e.touches[0]) showDay(e.touches[0].clientX); }, { passive: true });
    overlay.addEventListener("mouseleave", hideTip);
    return;
  }

  // Rolling ROI % Curve (Instant Crosshair + Floating Card!)
  if (head) head.textContent = "Rolling ROI % Over Time";
  if (chrono.length < 1) {
    if (meta) meta.textContent = `0 settled · ${stats.pending} pending`;
    box.innerHTML = `<div style="padding:30px 12px;text-align:center;color:var(--muted);font-size:13px;">
      No settled picks in this filter slice yet (<strong>${stats.pending}</strong> pending). Once games finish, your live interactive ROI % curve plots here.
    </div>`;
    return;
  }

  let runSum = 0, runW = 0, runL = 0, peakRoi = 0;
  const pts = [{ n: 0, roi: 0, isStart: true }];
  for (let i = 0; i < chrono.length; i++) {
    const p = chrono[i];
    runSum += p.retRate;
    if (p.result === "Win") runW++; else runL++;
    const curRoi = runSum / (i + 1);
    if (curRoi > peakRoi) peakRoi = curRoi;
    pts.push({
      n: i + 1,
      roi: curRoi,
      runW, runL,
      pick: p
    });
  }

  const finalRoi = pts[pts.length - 1].roi;
  if (meta) {
    meta.innerHTML = `Current <strong class="${finalRoi >= 0 ? "pos" : "neg"}">${fmtSignedPct(finalRoi, 1)} ROI</strong> · Peak ${fmtSignedPct(peakRoi, 1)} · ${chrono.length} settled`;
  }

  const W = 760, H = 225, padL = 58, padR = 24, padT = 22, padB = 34;
  const rawVals = pts.map((p) => p.roi);
  const minY = Math.min(-0.08, ...rawVals) - 0.04;
  const maxY = Math.max(0.08, ...rawVals) + 0.04;
  const sx = (i) => padL + (i / Math.max(1, chrono.length)) * (W - padL - padR);
  const sy = (v) => padT + (1 - (v - minY) / (maxY - minY || 1)) * (H - padT - padB);
  const y0 = sy(0);

  const linePath = pts.map((p, i) => `${i === 0 ? "M" : "L"} ${sx(i).toFixed(1)} ${sy(p.roi).toFixed(1)}`).join(" ");
  const fillPath = `${linePath} L ${sx(chrono.length).toFixed(1)} ${y0.toFixed(1)} L ${sx(0).toFixed(1)} ${y0.toFixed(1)} Z`;
  const col = finalRoi >= 0 ? "#34D399" : "#F43F5E";

  const showDots = chrono.length <= 55;
  const dotsSvg = showDots ? pts.slice(1).map((p, i) => `
    <circle cx="${sx(i + 1).toFixed(1)}" cy="${sy(p.roi).toFixed(1)}" r="3.8" fill="${p.pick.result === "Win" ? "#34D399" : "#F43F5E"}" stroke="#070911" stroke-width="1.3"/>`).join("") : "";

  box.innerHTML = `<svg viewBox="0 0 ${W} ${H}" id="labChartSvgEl">
    <defs><linearGradient id="eqGrad" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="${col}" stop-opacity="0.30"/><stop offset="100%" stop-color="${col}" stop-opacity="0.02"/></linearGradient></defs>
    <line x1="${padL}" y1="${padT}" x2="${W - padR}" y2="${padT}" stroke="rgba(148,163,184,0.08)"/>
    <line x1="${padL}" y1="${y0.toFixed(1)}" x2="${W - padR}" y2="${y0.toFixed(1)}" stroke="#475569" stroke-width="1.2" stroke-dasharray="5 4"/>
    <path d="${fillPath}" fill="url(#eqGrad)"/>
    <path d="${linePath}" fill="none" stroke="${col}" stroke-width="2.5" stroke-linejoin="round"/>
    ${dotsSvg}
    <line id="labCrossLine" x1="0" y1="${padT}" x2="0" y2="${H - padB}" stroke="#C084FC" stroke-width="1.5" stroke-dasharray="3 3" opacity="0"/>
    <circle id="labActiveHalo" cx="0" cy="0" r="9" fill="#A855F7" opacity="0"/>
    <circle id="labActiveDot" cx="0" cy="0" r="4.8" fill="#FFF" stroke="#A855F7" stroke-width="2.2" opacity="0"/>
    <text x="${padL - 8}" y="${(y0 + 4).toFixed(1)}" text-anchor="end" fill="#94A3B8" font-size="10.5" font-family="IBM Plex Mono">0.0%</text>
    <text x="${padL - 8}" y="${padT + 4}" text-anchor="end" fill="#34D399" font-size="10.5" font-family="IBM Plex Mono">${fmtSignedPct(maxY, 0)}</text>
    <text x="${padL - 8}" y="${H - padB + 4}" text-anchor="end" fill="#F43F5E" font-size="10.5" font-family="IBM Plex Mono">${fmtSignedPct(minY, 0)}</text>
    <text x="${(W / 2).toFixed(1)}" y="${H - 8}" text-anchor="middle" fill="#8492A8" font-size="10.5" font-family="IBM Plex Mono">Settled Picks (1 → ${chrono.length}) · Move mouse or tap anywhere to inspect</text>
    <rect id="labChartOverlay" x="${padL}" y="${padT}" width="${W - padL - padR}" height="${H - padT - padB}" fill="transparent" style="cursor:crosshair"/>
  </svg>
  <div class="chart-tooltip hidden" id="labChartTooltip"></div>`;

  const svgEl = box.querySelector("#labChartSvgEl");
  const overlay = box.querySelector("#labChartOverlay");
  const cross = box.querySelector("#labCrossLine");
  const halo = box.querySelector("#labActiveHalo");
  const dot = box.querySelector("#labActiveDot");
  const tip = box.querySelector("#labChartTooltip");

  const showPoint = (clientX) => {
    const rect = svgEl.getBoundingClientRect();
    const svgX = ((clientX - rect.left) / rect.width) * W;
    const ratio = Math.max(0, Math.min(1, (svgX - padL) / (W - padL - padR)));
    const idx = Math.max(1, Math.min(chrono.length, Math.round(ratio * chrono.length)));
    const pt = pts[idx];
    const p = pt.pick;
    const px = sx(idx), py = sy(pt.roi);

    cross.setAttribute("x1", px.toFixed(1));
    cross.setAttribute("x2", px.toFixed(1));
    cross.setAttribute("opacity", "0.85");
    halo.setAttribute("cx", px.toFixed(1));
    halo.setAttribute("cy", py.toFixed(1));
    halo.setAttribute("opacity", "0.28");
    dot.setAttribute("cx", px.toFixed(1));
    dot.setAttribute("cy", py.toFixed(1));
    dot.setAttribute("fill", p.result === "Win" ? "#34D399" : "#F43F5E");
    dot.setAttribute("opacity", "1");

    const rCls = p.result === "Win" ? "cal-trust" : "cal-damp";
    tip.innerHTML = `
      <div class="ct-head">
        <span class="league-chip">${sportLogoHtml(p.sport)}<span>${esc(p.sport)} · #${idx}</span></span>
        <span class="cal-pill ${rCls}">${esc(p.result.toUpperCase())}</span>
      </div>
      <div class="ct-title">${esc(p.pickLabel)}</div>
      <div class="ct-sub">${esc(p.matchup)} · ${esc(p.date)}</div>
      <div class="ct-grid">
        <div class="ct-stat"><span class="ct-stat-lbl">This Pick Return</span><span class="ct-stat-val ${p.retRate >= 0 ? "pos" : "neg"}">${fmtSignedPct(p.retRate, 1)}</span></div>
        <div class="ct-stat"><span class="ct-stat-lbl">Running ROI</span><span class="ct-stat-val ${pt.roi >= 0 ? "pos" : "neg"}">${fmtSignedPct(pt.roi, 1)}</span></div>
        <div class="ct-stat"><span class="ct-stat-lbl">Entry Ask</span><span class="ct-stat-val" style="color:var(--cyan)">${fmtPct(p.entryAsk, 1)}</span></div>
        <div class="ct-stat"><span class="ct-stat-lbl">Record Through #${idx}</span><span class="ct-stat-val">${pt.runW}-${pt.runL}</span></div>
      </div>
      ${p.finalScore ? (() => {
        const sd = formatSettledScoreDetail(p);
        return `<div class="ct-sub mono" style="color:#FFF">${esc(sd.main)}${sd.diff ? ` · <span class="${sd.tone}">${esc(sd.diff)}</span>` : ""}</div>`;
      })() : ""}
    `;
    tip.classList.remove("hidden");

    const boxRect = box.getBoundingClientRect();
    const relX = clientX - boxRect.left;
    const flipLeft = relX > boxRect.width * 0.54;
    tip.style.left = `${Math.max(10, Math.min(boxRect.width - 270, flipLeft ? relX - 272 : relX + 18))}px`;
    tip.style.top = "12px";
  };

  const hidePoint = () => {
    cross.setAttribute("opacity", "0");
    halo.setAttribute("opacity", "0");
    dot.setAttribute("opacity", "0");
    tip.classList.add("hidden");
  };

  overlay.addEventListener("mousemove", (e) => showPoint(e.clientX));
  overlay.addEventListener("touchstart", (e) => { if (e.touches[0]) showPoint(e.touches[0].clientX); }, { passive: true });
  overlay.addEventListener("touchmove", (e) => { if (e.touches[0]) showPoint(e.touches[0].clientX); }, { passive: true });
  overlay.addEventListener("mouseleave", hidePoint);
}

function renderLabCompareExplorer(picks) {
  const box = $("#labCompareBars");
  const ttl = $("#labCompareTitle");
  if (!box) return;

  const grp = state.labCompareGroup;
  const titles = {
    SPORT: "ROI % & Win Rate by Sport",
    SUBCAT: "ROI % & Win Rate by Exact Line / Stat",
    TIER: "ROI % & Win Rate by Edge Tier",
    SIDE: "Favorite Edges vs. Underdog Values"
  };
  if (ttl) ttl.textContent = titles[grp] || titles.SPORT;

  const buckets = new Map();
  const addBucket = (key, label, filterType, filterVal, logoSport = "") => {
    if (!buckets.has(key)) buckets.set(key, { key, label, filterType, filterVal, logoSport, wins: 0, losses: 0, pending: 0, roiSum: 0 });
    return buckets.get(key);
  };

  if (grp === "SPORT") {
    for (const sp of (state.board?.sports || [])) addBucket(sp.id, sp.name, "SPORT", sp.id, sp.id);
  } else if (grp === "TIER") {
    ["ABSOLUTELY MENTAL", "MENTAL", "REASONABLE EDGE", "SMALL EDGE"].forEach((t) => addBucket(t, t, "TIER", t));
  } else if (grp === "SIDE") {
    addBucket("FAVORITE_EDGE", "Favorite Edges (50%+)", "SIDE", "FAVORITE_EDGE");
    addBucket("UNDERDOG_VALUE", "Underdog Values (22–49%)", "SIDE", "UNDERDOG_VALUE");
  }

  for (const p of picks) {
    let b;
    if (grp === "SPORT") {
      b = addBucket(p.sport, p.sport, "SPORT", p.sport, p.sport);
    } else if (grp === "SUBCAT") {
      const sub = p.marketCat === "PROP" ? (p.statType || p.marketType) : p.marketType;
      const tag = p.marketCat === "PROP" ? `${sub} (Prop)` : `${sub} (Line)`;
      b = addBucket(sub, tag, "SUBCAT", sub);
    } else if (grp === "TIER") {
      b = addBucket(p.tier, p.tier, "TIER", p.tier);
    } else {
      const sc = getPickSideCategory(p);
      const lbl = sc === "UNDERDOG_VALUE" ? "Underdog Values (22–49%)" : "Favorite Edges (50%+)";
      b = addBucket(sc, lbl, "SIDE", sc);
    }
    if (p.result === "Win") { b.wins++; b.roiSum += pickReturnRate(p, state.theta); }
    else if (p.result === "Loss") { b.losses++; b.roiSum += pickReturnRate(p, state.theta); }
    else if (p.result === "Pending") { b.pending++; }
  }

  const rows = Array.from(buckets.values())
    .filter((b) => grp === "SPORT" || grp === "SIDE" || (b.wins + b.losses + b.pending) > 0)
    .sort((a, b) => {
      const na = a.wins + a.losses, nb = b.wins + b.losses;
      const ra = na ? a.roiSum / na : -99, rb = nb ? b.roiSum / nb : -99;
      return (rb - ra) || (nb - na);
    });

  if (!rows.length) {
    box.innerHTML = `<div class="empty-card" style="padding:20px;">No picks in this slice yet.</div>`;
    return;
  }

  box.innerHTML = rows.map((row) => {
    const n = row.wins + row.losses;
    const wp = n ? (row.wins / n) : null;
    const roi = n ? (row.roiSum / n) : null;
    const barW = wp != null ? Math.max(6, wp * 100) : 0;
    const col = wp == null ? "#334155" : (roi >= 0 ? "var(--mint)" : "var(--rose)");
    return `<button class="cmp-row" data-drill-type="${esc(row.filterType)}" data-drill-val="${esc(row.filterVal)}" title="Click to filter Results to ${esc(row.label)}">
      <div class="cmp-label">
        ${row.logoSport ? sportLogoHtml(row.logoSport) : ""}
        <span>${esc(row.label)}</span>
      </div>
      <div class="cmp-bar-wrap">
        <div class="cmp-meta-line mono">
          <span>${n ? `${row.wins}-${row.losses} (${fmtPct(wp, 1)})` : `0-0`}</span>
          <span>${row.pending ? `${row.pending} pending` : `${n} settled`}</span>
        </div>
        <div class="sp-perf-bar-bg"><div class="sp-perf-bar-fill" style="width:${barW.toFixed(1)}%;background:${col}"></div></div>
      </div>
      <div class="cmp-right mono">
        <strong class="${roi != null ? (roi >= 0 ? "pos" : "neg") : "muted"}" style="font-size:13.5px;">${roi != null ? `${fmtSignedPct(roi, 1)}` : "—"}</strong>
        <span class="muted" style="font-size:11px;">${roi != null ? "Flat ROI" : "Awaiting finals"}</span>
      </div>
    </button>`;
  }).join("");

  box.querySelectorAll("[data-drill-type]").forEach((btn) => btn.addEventListener("click", () => {
    const t = btn.dataset.drillType, v = btn.dataset.drillVal;
    if (t === "SPORT") state.labSport = state.labSport === v ? "ALL" : v;
    else if (t === "SUBCAT") state.labSubcat = state.labSubcat === v ? "ALL" : v;
    else if (t === "TIER") state.labTier = state.labTier === v ? "ALL" : v;
    else if (t === "SIDE") state.labSide = state.labSide === v ? "ALL" : v;
    renderLab();
  }));
}

function renderLabAccuracyCheck(stats) {
  const box = $("#labCalSvg");
  if (!box) return;

  const bands = [
    { label: "Underdogs (22–49%)", lo: 0, hi: 0.50, pred: 0, wins: 0, n: 0 },
    { label: "Slight Favorites (50–59%)", lo: 0.50, hi: 0.60, pred: 0, wins: 0, n: 0 },
    { label: "Solid Favorites (60–71%)", lo: 0.60, hi: 0.72, pred: 0, wins: 0, n: 0 },
    { label: "Heavy Favorites (72%+)", lo: 0.72, hi: 1.01, pred: 0, wins: 0, n: 0 }
  ];

  for (const p of stats.settledChrono) {
    const mp = Number(p.modelProb || 0.5);
    const b = bands.find((x) => mp >= x.lo && mp < x.hi) || bands[1];
    b.pred += mp;
    if (p.result === "Win") b.wins++;
    b.n++;
  }

  box.innerHTML = bands.map((b) => {
    if (!b.n) {
      return `<div class="acc-band">
        <div class="acc-band-head"><strong style="color:#FFF">${esc(b.label)}</strong><span class="cal-pill cal-learn">No settled picks yet</span></div>
      </div>`;
    }
    const predP = b.pred / b.n;
    const actP = b.wins / b.n;
    const diff = actP - predP;
    let badgeHtml = `<span class="cal-pill cal-learn">Small sample (${b.n})</span>`;
    if (b.n >= 5) {
      if (Math.abs(diff) <= 0.05) badgeHtml = `<span class="cal-pill cal-neutral">Spot On (${b.n} picks)</span>`;
      else if (diff > 0.05) badgeHtml = `<span class="cal-pill cal-trust">Beating Forecast (+${(diff * 100).toFixed(0)}%)</span>`;
      else badgeHtml = `<span class="cal-pill cal-damp">Running Cold (${(diff * 100).toFixed(0)}%)</span>`;
    }
    return `<div class="acc-band">
      <div class="acc-band-head">
        <strong style="color:#FFF">${esc(b.label)}</strong>
        <div style="display:flex;align-items:center;gap:8px;">
          <span class="mono muted" style="font-size:11.5px;">${b.wins}-${b.n - b.wins}</span>
          ${badgeHtml}
        </div>
      </div>
      <div class="acc-bar-pair">
        <div class="acc-bar-line mono">
          <span class="muted">Predicted</span>
          <div class="acc-track"><div class="acc-fill" style="width:${(predP * 100).toFixed(1)}%;background:var(--amethyst)"></div></div>
          <span style="text-align:right;color:var(--amethyst-hi)">${fmtPct(predP, 0)}</span>
        </div>
        <div class="acc-bar-line mono">
          <span class="muted">Actual</span>
          <div class="acc-track"><div class="acc-fill" style="width:${(actP * 100).toFixed(1)}%;background:${actP >= predP - 0.03 ? "var(--mint)" : "var(--rose)"}"></div></div>
          <span style="text-align:right;font-weight:800;color:${actP >= predP - 0.03 ? "var(--mint)" : "var(--rose)"}">${fmtPct(actP, 0)}</span>
        </div>
      </div>
    </div>`;
  }).join("");
}

function renderLabBreakdownPane(r, picks) {
  const favStats = summarizeSlice(picks.filter((p) => getPickSideCategory(p) === "FAVORITE_EDGE"), state.theta);
  const dogStats = summarizeSlice(picks.filter((p) => getPickSideCategory(p) === "UNDERDOG_VALUE"), state.theta);
  const favDogHtml = (lbl, st, badgeCls) => `
    <div class="roster-row" style="flex:1;min-width:250px;">
      <span class="cat-badge ${badgeCls}">${esc(lbl)}</span>
      <span class="mono">${st.wins}-${st.losses}${st.pending ? ` (${st.pending}p)` : ""} ·
        <strong class="${st.flatRoi != null ? (st.flatRoi >= 0 ? "pos" : "neg") : "muted"}">${st.flatRoi != null ? `${fmtSignedPct(st.flatRoi, 1)} ROI` : "—"}</strong>
        ${st.winPct != null ? ` (${fmtPct(st.winPct, 1)} Win)` : ""}
      </span>
    </div>`;
  $("#labFavDogStrip").innerHTML = favDogHtml("FAVORITE EDGES (50%+)", favStats, "cb-fav") + favDogHtml("UNDERDOG VALUES (22–49%)", dogStats, "cb-dog");

  const lineMap = new Map(), propMap = new Map();
  for (const p of picks) {
    const isProp = p.marketCat === "PROP";
    const sub = isProp ? (p.statType || p.marketType || "Prop") : (p.marketType || "ML");
    const target = isProp ? propMap : lineMap;
    if (!target.has(sub)) target.set(sub, { label: sub, marketCat: p.marketCat, sport: p.sport, wins: 0, losses: 0, pending: 0, roiSum: 0, clvSum: 0, clvCnt: 0 });
    const row = target.get(sub);
    if (p.result === "Win") { row.wins++; row.roiSum += pickReturnRate(p, state.theta); }
    else if (p.result === "Loss") { row.losses++; row.roiSum += pickReturnRate(p, state.theta); }
    else if (p.result === "Pending") { row.pending++; }
    if ((p.result === "Win" || p.result === "Loss") && p.clv != null && isFinite(p.clv)) { row.clvSum += p.clv; row.clvCnt++; }
  }

  const sortRows = (arr) => arr.sort((a, b) => {
    const na = a.wins + a.losses, nb = b.wins + b.losses;
    const ra = na ? a.roiSum / na : -99, rb = nb ? b.roiSum / nb : -99;
    const wa = na ? a.wins / na : -1, wb = nb ? b.wins / nb : -1;
    const ca = a.clvCnt ? a.clvSum / a.clvCnt : -99, cb = b.clvCnt ? b.clvSum / b.clvCnt : -99;
    if (state.labSubcatSort === "WIN_PCT") return (wb - wa) || (nb - na);
    if (state.labSubcatSort === "VOLUME") return ((nb + b.pending) - (na + a.pending));
    if (state.labSubcatSort === "CLV") return (cb - ca) || (nb - na);
    if (state.labSubcatSort === "DEFAULT") return subcatRank(a.label) - subcatRank(b.label);
    return (rb - ra) || (nb - na);
  });

  const renderBox = (el, title, mapObj) => {
    const list = sortRows(Array.from(mapObj.values()));
    const tot = summarizeSlice(picks.filter((p) => (title.includes("Props") ? p.marketCat === "PROP" : p.marketCat === "GAME_LINE")), state.theta);
    el.innerHTML = `
      <div class="subcat-parent">
        <span>${esc(title)}</span>
        <span class="mono" style="font-size:12.5px;">${tot.wins}-${tot.losses} · <strong class="${tot.flatRoi != null ? (tot.flatRoi >= 0 ? "pos" : "neg") : "muted"}">${tot.flatRoi != null ? `${fmtSignedPct(tot.flatRoi, 1)} ROI` : "—"}</strong></span>
      </div>
      ${list.length ? list.map((row) => {
        const n = row.wins + row.losses;
        const roi = n ? (row.roiSum / n) : null;
        const wp = n ? (row.wins / n) : null;
        const cal = state.labSport !== "ALL" ? lookupSubcatCal(r, state.labSport, row.marketCat, row.label) : null;
        return `<div class="subcat-row is-clickable" data-sub-drill="${esc(row.label)}" title="Click to filter to ${esc(row.label)}">
          <div class="subcat-left">
            <strong style="color:#FFF">${esc(row.label)}</strong>
            ${cal ? buildPlainCalBadge(cal) : ""}
          </div>
          <div class="subcat-right mono">
            <span>${row.wins}-${row.losses}${row.pending ? ` <span class="muted">(${row.pending}p)</span>` : ""}</span>
            <strong class="${roi != null ? (roi >= 0 ? "pos" : "neg") : "muted"}">${roi != null ? `${fmtSignedPct(roi, 1)} ROI` : "—"}</strong>
            <span class="muted" style="font-size:11px;">${wp != null ? `${fmtPct(wp, 0)} Win` : ""}</span>
          </div>
        </div>`;
      }).join("") : `<div class="plain-note" style="padding:10px 0;">No picks in this category for your current filter.</div>`}`;

    el.querySelectorAll("[data-sub-drill]").forEach((row) => row.addEventListener("click", () => {
      const val = row.dataset.subDrill;
      state.labSubcat = state.labSubcat === val ? "ALL" : val;
      renderLab();
    }));
  };

  renderBox($("#labLinesSubBox"), "Game Lines (ML · Spread · Total)", lineMap);
  renderBox($("#labPropsSubBox"), "Player Props (Every Stat)", propMap);

  const spBox = $("#labBreakSportsBox");
  if (spBox) {
    const sports = state.board?.sports || [];
    spBox.innerHTML = sports.map((sp) => {
      const st = summarizeSlice(picks.filter((p) => p.sport === sp.id), state.theta);
      const barW = st.winPct != null ? Math.max(8, st.winPct * 100) : 0;
      const barCol = st.winPct == null ? "#334155" : (st.flatRoi >= 0 ? "var(--mint)" : "var(--rose)");
      return `<div class="sp-perf-row" style="cursor:pointer;" data-sp-drill="${esc(sp.id)}">
        <div style="display:flex;align-items:center;gap:7px;font-weight:700;">${sportLogoHtml(sp.id)}<span>${esc(sp.name)}</span></div>
        <div class="sp-perf-bar-bg"><div class="sp-perf-bar-fill" style="width:${barW.toFixed(1)}%;background:${barCol}"></div></div>
        <div class="mono" style="font-size:11.5px;text-align:right;">
          ${st.settled ? `${st.wins}-${st.losses} · <strong class="${st.flatRoi >= 0 ? "pos" : "neg"}">${fmtSignedPct(st.flatRoi, 1)} ROI</strong>` : `<span class="muted">0-0 (${st.pending}p)</span>`}
        </div>
      </div>`;
    }).join("");
    spBox.querySelectorAll("[data-sp-drill]").forEach((row) => row.addEventListener("click", () => {
      const sp = row.dataset.spDrill;
      state.labSport = state.labSport === sp ? "ALL" : sp;
      renderLab();
    }));
  }

  const tierOrder = ["ABSOLUTELY MENTAL", "MENTAL", "REASONABLE EDGE", "SMALL EDGE"];
  $("#labTierStats").innerHTML = tierOrder.map((t) => {
    const st = summarizeSlice(picks.filter((p) => p.tier === t), state.theta);
    const cls = t === "ABSOLUTELY MENTAL" ? "tp-abs" : (t === "MENTAL" ? "tp-mental" : (t === "REASONABLE EDGE" ? "tp-reas" : "tp-small"));
    return `<div class="roster-row" style="cursor:pointer;" data-tier-drill="${esc(t)}">
      <span class="tier-pill ${cls}">${esc(t)}</span>
      <span class="mono">${st.wins}-${st.losses}${st.pending ? ` (${st.pending}p)` : ""} ·
        <strong class="${st.flatRoi != null ? (st.flatRoi >= 0 ? "pos" : "neg") : "muted"}">${st.flatRoi != null ? `${fmtSignedPct(st.flatRoi, 1)} ROI` : "—"}</strong>
        ${st.winPct != null ? ` (${fmtPct(st.winPct, 1)} Win)` : ""}
      </span>
    </div>`;
  }).join("");
  $("#labTierStats").querySelectorAll("[data-tier-drill]").forEach((row) => row.addEventListener("click", () => {
    const t = row.dataset.tierDrill;
    state.labTier = state.labTier === t ? "ALL" : t;
    renderLab();
  }));
}

function renderLabLedgerPane(picks) {
  const list = picks
    .filter((p) => {
      if (state.labRes === "ALL") return true;
      if (state.labRes === "SETTLED") return p.result === "Win" || p.result === "Loss";
      return p.result === state.labRes;
    })
    .map((p) => ({ ...p, retRate: pickReturnRate(p, state.theta) }))
    .sort((a, b) => {
      if (state.labLedgerSort === "OLDEST") return (a.lockedAt - b.lockedAt) || a.date.localeCompare(b.date);
      if (state.labLedgerSort === "ROI_DESC") return b.retRate - a.retRate;
      if (state.labLedgerSort === "ROI_ASC") return a.retRate - b.retRate;
      if (state.labLedgerSort === "EDGE_DESC") return (b.netEdge || -9) - (a.netEdge || -9);
      if (state.labLedgerSort === "PROB_DESC") return (b.modelProb || 0) - (a.modelProb || 0);
      if (state.labLedgerSort === "CLV_DESC") return (b.clv ?? -9) - (a.clv ?? -9);
      return (b.lockedAt - a.lockedAt) || b.date.localeCompare(a.date);
    });

  if ($("#labLedgerCount")) $("#labLedgerCount").textContent = `${list.length} pick${list.length === 1 ? "" : "s"}`;

  $("#labLedgerBody").innerHTML = list.length ? list.map((p) => {
    const rCls = p.result === "Win" ? "res-win" : (p.result === "Loss" ? "res-loss" : (p.result === "Void" ? "res-void" : "res-pend"));
    const tCls = p.tier === "ABSOLUTELY MENTAL" ? "tp-abs" : (p.tier === "MENTAL" ? "tp-mental" : (p.tier === "REASONABLE EDGE" ? "tp-reas" : "tp-small"));
    const sub = p.marketCat === "PROP" ? (p.statType || p.marketType) : p.marketType;
    const isSettled = p.result === "Win" || p.result === "Loss";
    const retHtml = isSettled
      ? `<strong class="${p.retRate >= 0 ? "pos" : "neg"}">${fmtSignedPct(p.retRate, 1)}</strong>`
      : `<span class="muted">—</span>`;
    return `<tr>
      <td><span class="league-chip">${sportLogoHtml(p.sport)}<span>${esc(p.sport)}</span></span></td>
      <td class="mono">${esc(p.date)}</td>
      <td><strong class="ledger-pick-link" data-ledger-q="${esc(p.playerName || p.pickLabel.split(" ")[0])}" style="color:#FFF" title="Click to filter history">${esc(p.pickLabel)}</strong><div class="muted" style="font-size:11.5px;">${esc(p.matchup)}</div></td>
      <td><span class="cat-chip ${p.marketCat === "PROP" ? "prop" : ""}">${esc(sub)}</span></td>
      <td><span class="tier-pill ${tCls}" style="font-size:9.5px;padding:3px 6px;">${esc(p.tier)}</span></td>
      <td class="num mono">${fmtPct(p.modelProb, 1)}</td>
      <td class="num mono">${fmtPct(p.entryAsk, 1)}${p.closeAsk != null ? ` → ${fmtPct(p.closeAsk, 1)}` : ""}</td>
      <td class="num mono ${p.clv != null ? (p.clv >= 0 ? "pos" : "neg") : "muted"}">${p.clv != null ? fmtSignedPct(p.clv, 1) : "—"}</td>
      <td class="mono">${(() => {
        const sd = formatSettledScoreDetail(p);
        let projLine = "";
        if (p.projMu != null && isFinite(p.projMu)) {
          if (p.marketCat === "PROP") projLine = `Proj ${p.projMu.toFixed(1)} ${p.statType || ""}`.trim();
          else if (p.marketType === "Total") projLine = `Proj Tot ${p.projMu.toFixed(1)}`;
          else projLine = p.projScore || `Proj ${p.projMu >= 0 ? "+" : ""}${p.projMu.toFixed(1)}`;
        } else if (p.projScore) {
          projLine = p.projScore;
        }
        return `<div class="score-cell-wrap"><span class="score-main">${esc(sd.main)}</span>${sd.diff ? `<span class="score-diff-pill ${sd.tone}">${esc(sd.diff)}</span>` : ""}${projLine ? `<span class="proj-inline-sub">${esc(projLine)}</span>` : ""}</div>`;
      })()}</td>
      <td class="${rCls}">${esc(p.result)}</td>
      <td class="num mono">${retHtml}</td>
    </tr>`;
  }).join("") : `<tr><td colspan="11" class="muted" style="text-align:center;padding:28px;">No locked picks match your current filters.</td></tr>`;
  $("#labLedgerBody")?.querySelectorAll("[data-ledger-q]").forEach((el) => el.addEventListener("click", () => {
    state.labSearch = el.dataset.ledgerQ || "";
    if ($("#labSearchInput")) $("#labSearchInput").value = state.labSearch;
    renderLab();
  }));
}

/* ---------- SUB-TAB 1B: HOW CLOSE WAS IT? (PROJECTION ACCURACY STUDIO) ---------- */

function getAccuracyThresholds(sport, metric, statType = "") {
  const sp = String(sport || "NBA").toUpperCase();
  const st = String(statType || "").toUpperCase();
  if (metric === "PROP") {
    if (st === "PASS YDS") return { bull: 20, close: 40, unit: "yds" };
    if (st === "RUSH YDS" || st === "REC YDS") return { bull: 10, close: 22, unit: "yds" };
    if (st === "PRA") return { bull: 3.5, close: 7.0, unit: "PRA" };
    if (st === "PTS") return { bull: 2.5, close: 5.5, unit: "pts" };
    if (st === "SAVES") return { bull: 2.5, close: 5.0, unit: "sv" };
    if (st === "REB" || st === "AST" || st === "RECEPTIONS") return { bull: 1.2, close: 2.5, unit: statType || "stat" };
    return { bull: 0.75, close: 1.5, unit: statType || "stat" };
  }
  if (sp === "NHL") return { bull: 1.0, close: 2.0, unit: "goals" };
  if (sp === "TENNIS") return { bull: 0.5, close: 1.5, unit: "sets" };
  if (sp === "CFB") return { bull: 4.5, close: 9.5, unit: "pts" };
  if (sp === "NFL") return { bull: 3.5, close: 7.5, unit: "pts" };
  return { bull: 3.5, close: 7.5, unit: "pts" };
}

function renderAccScatterPlot(points, xLabel, yLabel, unitStr) {
  const box = $("#accScatterSvg");
  const meta = $("#accScatterMeta");
  if (!box) return;
  if (!points.length) {
    if (meta) meta.textContent = "0 graded points";
    box.innerHTML = `<div style="padding:28px 12px;text-align:center;color:var(--muted);font-size:13px;">
      Projected vs. Actual points will appear here automatically as games and props finish!
    </div>`;
    return;
  }

  const shown = points.slice(0, 260);
  if (meta) meta.textContent = `${shown.length} graded · Dashed line = exact hit · Hover any dot`;

  const allVals = shown.flatMap((p) => [p.proj, p.actual]);
  const loRaw = Math.min(...allVals);
  const hiRaw = Math.max(...allVals);
  const span = Math.max(2, hiRaw - loRaw);
  const lo = loRaw - span * 0.08;
  const hi = hiRaw + span * 0.08;

  const W = 540, H = 240, padL = 48, padR = 20, padT = 18, padB = 34;
  const sx = (v) => padL + ((v - lo) / (hi - lo || 1)) * (W - padL - padR);
  const sy = (v) => padT + (1 - ((v - lo) / (hi - lo || 1))) * (H - padT - padB);

  const dotsSvg = shown.map((p, idx) => {
    const col = p.tier === "bullseye" ? "#34D399" : (p.tier === "close" ? "#A855F7" : "#64748B");
    const rad = p.tier === "bullseye" ? 5.2 : 4.2;
    return `<circle class="acc-dot" data-acc-idx="${idx}" cx="${sx(p.proj).toFixed(1)}" cy="${sy(p.actual).toFixed(1)}" r="${rad}" fill="${col}" fill-opacity="0.88" stroke="#070911" stroke-width="1.2"/>`;
  }).join("");

  box.innerHTML = `<svg viewBox="0 0 ${W} ${H}">
    <line x1="${sx(lo).toFixed(1)}" y1="${sy(lo).toFixed(1)}" x2="${sx(hi).toFixed(1)}" y2="${sy(hi).toFixed(1)}" stroke="#34D399" stroke-width="1.6" stroke-dasharray="5 4" opacity="0.78"/>
    <text x="${(W - padR - 4).toFixed(1)}" y="${(padT + 12).toFixed(1)}" text-anchor="end" fill="#34D399" font-size="10" font-family="IBM Plex Mono">Exact Hit (Proj = Actual)</text>
    ${dotsSvg}
    <text x="${padL - 6}" y="${padT + 4}" text-anchor="end" fill="#7C8CA3" font-size="10" font-family="IBM Plex Mono">${hi.toFixed(0)}</text>
    <text x="${padL - 6}" y="${H - padB + 4}" text-anchor="end" fill="#7C8CA3" font-size="10" font-family="IBM Plex Mono">${lo.toFixed(0)}</text>
    <text x="${(W / 2).toFixed(1)}" y="${H - 8}" text-anchor="middle" fill="#8492A8" font-size="10.5" font-family="IBM Plex Mono">${esc(xLabel)} → (Actual on Vertical Axis)</text>
  </svg>
  <div class="chart-tooltip hidden" id="accScatterTooltip"></div>`;

  const tip = box.querySelector("#accScatterTooltip");
  box.querySelectorAll("[data-acc-idx]").forEach((dot) => {
    const show = (ev) => {
      const p = shown[Number(dot.dataset.accIdx)];
      if (!p || !tip) return;
      const errSigned = p.actual - p.proj;
      tip.innerHTML = `
        <div class="ct-head">
          <span class="league-chip">${sportLogoHtml(p.sport)}<span>${esc(p.sport)}</span></span>
          <span class="acc-pill ${p.tier}">${p.tier === "bullseye" ? "🎯 BULLSEYE" : (p.tier === "close" ? "✓ CLOSE" : "OFF")}</span>
        </div>
        <div class="ct-title">${esc(p.title)}</div>
        <div class="ct-sub">${esc(p.sub || p.date)}</div>
        <div class="ct-grid">
          <div class="ct-stat"><span class="ct-stat-lbl">Projected</span><span class="ct-stat-val" style="color:var(--amethyst-hi)">${esc(p.projDisp)}</span></div>
          <div class="ct-stat"><span class="ct-stat-lbl">Actual</span><span class="ct-stat-val">${esc(p.actDisp)}</span></div>
        </div>
        <div class="ct-sub mono">Miss: <strong class="${p.tier === "bullseye" ? "pos" : "muted"}">${errSigned >= 0 ? "+" : ""}${errSigned.toFixed(1)} ${esc(p.unit || unitStr)}</strong> (abs ${Math.abs(errSigned).toFixed(1)})</div>
      `;
      tip.classList.remove("hidden");
      const rect = box.getBoundingClientRect();
      const clientX = ev.touches?.[0]?.clientX ?? ev.clientX;
      const relX = clientX - rect.left;
      const flipLeft = relX > rect.width * 0.52;
      tip.style.left = `${Math.max(8, Math.min(rect.width - 240, flipLeft ? relX - 236 : relX + 14))}px`;
      tip.style.top = "10px";
    };
    dot.addEventListener("mouseenter", show);
    dot.addEventListener("touchstart", show, { passive: true });
    dot.addEventListener("mouseleave", () => tip?.classList.add("hidden"));
  });
}

function renderLabAccuracyPane(r, filteredPicks) {
  const isGames = state.labAccScope === "GAMES";
  $$("#labAccScopeCtrl .seg").forEach((b) => b.classList.toggle("active", b.dataset.accscope === state.labAccScope));
  $$("#labAccMetricCtrl .seg").forEach((b) => b.classList.toggle("active", b.dataset.accmetric === state.labAccMetric));
  $("#labAccMetricCtrl")?.classList.toggle("hidden", !isGames);
  if ($("#labAccSort")) $("#labAccSort").value = state.labAccSort;

  const todayIso = state.board?.dateIso || getClientCstDateIso();
  const nowMs = Date.now();
  const q = state.labSearch.trim().toLowerCase();
  const qbs = r.quantBrains || {};

  // ==================== MODE A: ALL GAMES (FULL SLATE — INCLUDING PASS GAMES!) ====================
  const renderBullseyeShowcase = (rows) => {
    const strip = $("#accBullseyeShowcase");
    if (!strip) return;
    const top3 = [...rows].sort((a, b) => a.absErr - b.absErr).slice(0, 3);
    if (!top3.length) {
      strip.classList.add("hidden");
      strip.innerHTML = "";
      return;
    }
    strip.classList.remove("hidden");
    strip.innerHTML = top3.map((x, idx) => `
      <div class="bullseye-card">
        <div class="bullseye-top">
          <span class="league-chip">${sportLogoHtml(x.sport)}<span>#${idx + 1} CLOSEST · ${esc(x.sport)}</span></span>
          <span class="acc-pill bullseye">±${x.absErr.toFixed(1)} ${esc(x.unit || "")}</span>
        </div>
        <div class="bullseye-title" title="${esc(x.title)}">${esc(x.title)}</div>
        <div class="bullseye-nums">Proj <strong>${esc(x.projDisp)}</strong> → Final <strong class="pos">${esc(x.actDisp)}</strong></div>
      </div>`).join("");
  };

  if (isGames) {
    const rawGames = Array.isArray(r.gradedGames) ? r.gradedGames : [];
    const wantTotal = state.labAccMetric === "TOTAL";
    const wantScore = state.labAccMetric === "SCORE";
    const games = rawGames.filter((g) => {
      if (state.labSport !== "ALL" && g.sport !== state.labSport) return false;
      if (state.labDate === "TODAY" && g.date !== todayIso) return false;
      if (state.labDate === "7D" || state.labDate === "30D") {
        const days = state.labDate === "7D" ? 7 : 30;
        const gMs = g.gradedAt || Date.parse(`${g.date}T12:00:00Z`) || 0;
        if (gMs && (nowMs - gMs) > days * 86400000) return false;
      }
      if (q && !`${g.matchup} ${g.homeTeam} ${g.awayTeam} ${g.sport}`.toLowerCase().includes(q)) return false;
      if (wantScore) {
        return g.projAwayScore != null && g.projHomeScore != null && g.actualAwayScore != null && g.actualHomeScore != null && g.sport !== "TENNIS";
      }
      if (wantTotal) {
        return g.projTotal != null && g.actualTotal != null && g.sport !== "TENNIS";
      }
      return g.projHomeMargin != null && g.actualHomeMargin != null;
    });

    const evalRows = games.map((g) => {
      const th = getAccuracyThresholds(g.sport, wantTotal ? "TOTAL" : "MARGIN");
      const hasScores = g.projAwayScore != null && g.projHomeScore != null && g.actualAwayScore != null && g.actualHomeScore != null;
      let proj, actual, absErr, signedErr;
      if (wantScore && hasScores) {
        const errA = Math.abs(Number(g.actualAwayScore) - Number(g.projAwayScore));
        const errH = Math.abs(Number(g.actualHomeScore) - Number(g.projHomeScore));
        proj = (Number(g.projAwayScore) + Number(g.projHomeScore)) / 2;
        actual = (Number(g.actualAwayScore) + Number(g.actualHomeScore)) / 2;
        absErr = (errA + errH) / 2; // Avg per-team score miss!
        signedErr = actual - proj;
      } else {
        proj = wantTotal ? Number(g.projTotal) : Number(g.projHomeMargin);
        actual = wantTotal ? Number(g.actualTotal) : Number(g.actualHomeMargin);
        absErr = Math.abs(actual - proj);
        signedErr = actual - proj;
      }
      const tier = absErr <= th.bull ? "bullseye" : (absErr <= th.close ? "close" : "off");
      const favWon = (g.calHomeProb >= 0.5 && g.homeWon === 1) || (g.calHomeProb < 0.5 && g.homeWon === 0);
      const projDisp = wantScore && hasScores
        ? `${g.projAwayScore}–${g.projHomeScore}`
        : (wantTotal ? `${proj.toFixed(1)}` : (hasScores ? `${g.projAwayScore}–${g.projHomeScore} (${proj >= 0 ? "+" : ""}${proj.toFixed(1)})` : `${proj >= 0 ? "+" : ""}${proj.toFixed(1)} HME`));
      const actDisp = wantScore && hasScores
        ? `${g.actualAwayScore}–${g.actualHomeScore}`
        : (wantTotal ? `${actual}` : (hasScores ? `${g.actualAwayScore}–${g.actualHomeScore} (${actual >= 0 ? "+" : ""}${actual})` : `${actual >= 0 ? "+" : ""}${actual} HME`));
      return {
        ...g, proj, actual, absErr, signedErr, tier, favWon, unit: th.unit,
        title: g.matchup, sub: `${g.date} · ${wantScore ? "Exact Team Score Avg" : (wantTotal ? "Game Total" : "Home Margin")}`,
        projDisp, actDisp
      };
    });
    renderBullseyeShowcase(evalRows);

    const n = evalRows.length;
    const mae = n ? (evalRows.reduce((a, b) => a + b.absErr, 0) / n) : null;
    const bias = n ? (evalRows.reduce((a, b) => a + (b.proj - b.actual), 0) / n) : null;
    const bullN = evalRows.filter((x) => x.tier === "bullseye").length;
    const closeN = evalRows.filter((x) => x.tier === "bullseye" || x.tier === "close").length;
    const suWins = evalRows.filter((x) => x.favWon).length;
    const unitLbl = state.labSport === "NHL" ? "goals" : (state.labSport === "TENNIS" ? "sets" : "pts");
    const brainMae = state.labSport !== "ALL" ? (qbs[state.labSport]?.backtest?.marginMae ?? qbs[state.labSport]?.backtest?.goalMae ?? null) : null;

    $("#accKpiMae").textContent = mae != null ? `${mae.toFixed(2)} ${unitLbl}` : "—";
    $("#accKpiMaeSub").textContent = !n
      ? (wantTotal ? "Populates on games graded starting with v4.8" : "No graded games in this slice")
      : (brainMae != null && !wantTotal ? `Backtest benchmark: ${brainMae} ${unitLbl} (${n} live games)` : `Across ${n} full-slate games (incl. PASS)`);

    $("#accKpiBias").innerHTML = bias != null
      ? `<span class="${Math.abs(bias) <= 1.2 ? "pos" : "muted"}">${bias >= 0 ? "+" : ""}${bias.toFixed(2)} ${unitLbl}</span>`
      : "—";
    $("#accKpiBiasSub").textContent = bias == null
      ? "Checks if projections skew high or low"
      : (Math.abs(bias) <= 1.2 ? "Spot-on unbiased center" : (bias > 0 ? "Projecting slightly higher than actual" : "Projecting slightly lower than actual"));

    $("#accKpiClose").textContent = n ? `${fmtPct(closeN / n, 1)}` : "—";
    $("#accKpiCloseSub").textContent = n ? `${bullN} 🎯 Bullseyes (${fmtPct(bullN / n, 0)}) · ${closeN}/${n} Close` : "Bullseye & Close hit rate";

    $("#accKpiFourthLbl").textContent = "Straight-Up Winner %";
    $("#accKpiFourth").textContent = n ? fmtPct(suWins / n, 1) : "—";
    $("#accKpiFourthSub").textContent = n ? `${suWins}-${n - suWins} picking outright game winners` : "Full-slate winner accuracy";

    $("#accScatterEyebrow").textContent = wantTotal ? "FULL-SLATE PROJECTED VS. ACTUAL TOTAL" : "FULL-SLATE PROJECTED VS. ACTUAL MARGIN";
    $("#accScatterTitle").textContent = wantTotal ? "Projected Total vs. Final Combined Score" : "Projected Home Margin vs. Actual Margin";
    renderAccScatterPlot(evalRows, wantTotal ? "Projected Total" : "Projected Margin", "Actual", unitLbl);

    // Group by Sport
    $("#accGroupEyebrow").textContent = "ACCURACY BY LEAGUE · CLICK TO FILTER";
    $("#accGroupTitle").textContent = wantTotal ? "Avg Total Miss by Sport" : "Avg Margin Miss & Winner % by Sport";
    const bySp = new Map();
    for (const row of evalRows) {
      if (!bySp.has(row.sport)) bySp.set(row.sport, { sport: row.sport, errSum: 0, suW: 0, n: 0, bull: 0, unit: row.unit });
      const b = bySp.get(row.sport);
      b.errSum += row.absErr; b.n++;
      if (row.favWon) b.suW++;
      if (row.tier === "bullseye") b.bull++;
    }
    const spRows = Array.from(bySp.values()).sort((a, b) => b.n - a.n);
    const gBox = $("#accGroupBars");
    if (gBox) {
      gBox.innerHTML = spRows.length ? spRows.map((s) => {
        const sMae = s.errSum / s.n;
        const wp = s.suW / s.n;
        const btMae = qbs[s.sport]?.backtest?.marginMae ?? qbs[s.sport]?.backtest?.goalMae ?? null;
        return `<button class="cmp-row" data-acc-sp="${esc(s.sport)}">
          <div class="cmp-label">${sportLogoHtml(s.sport)}<span>${esc(s.sport)}</span></div>
          <div class="cmp-bar-wrap">
            <div class="cmp-meta-line mono">
              <span>Winner ${fmtPct(wp, 1)} (${s.suW}-${s.n - s.suW})</span>
              <span>${s.bull} 🎯 bullseyes</span>
            </div>
            <div class="sp-perf-bar-bg"><div class="sp-perf-bar-fill" style="width:${Math.max(10, wp * 100).toFixed(1)}%;background:${wp >= 0.58 ? "var(--mint)" : "var(--amethyst)"}"></div></div>
          </div>
          <div class="cmp-right mono">
            <strong style="color:#FFF;font-size:13px;">±${sMae.toFixed(2)} ${esc(s.unit)}</strong>
            <span class="muted" style="font-size:11px;">${btMae != null && !wantTotal ? `BT ±${btMae}` : `${s.n} games`}</span>
          </div>
        </button>`;
      }).join("") : `<div class="empty-card" style="padding:18px;">${wantTotal ? "Total score accuracy builds automatically on games graded after v4.8 deploy." : "No graded full-slate games in this slice yet."}</div>`;
      gBox.querySelectorAll("[data-acc-sp]").forEach((btn) => btn.addEventListener("click", () => {
        const sp = btn.dataset.accSp;
        state.labSport = state.labSport === sp ? "ALL" : sp;
        renderLab();
      }));
    }

    // Side-by-side table
    const sorted = [...evalRows].sort((a, b) => {
      if (state.labAccSort === "CLOSEST") return a.absErr - b.absErr;
      if (state.labAccSort === "BIGGEST_MISS") return b.absErr - a.absErr;
      return (Number(b.gradedAt || 0) - Number(a.gradedAt || 0)) || b.date.localeCompare(a.date);
    });
    $("#accTableTitle").textContent = wantTotal ? "Projected Total vs. Actual Final Total" : "Projected Score / Margin vs. Final Result";
    $("#accTableCount").textContent = `${sorted.length} graded game${sorted.length === 1 ? "" : "s"}`;
    $("#accTableBody").innerHTML = sorted.length ? sorted.slice(0, 120).map((row) => `
      <tr>
        <td><span class="league-chip">${sportLogoHtml(row.sport)}<span>${esc(row.sport)}</span></span></td>
        <td class="mono">${esc(row.date)}</td>
        <td><strong style="color:#FFF">${esc(row.matchup)}</strong><div class="muted" style="font-size:11px;">Model Fav ${row.favWon ? "Won ✓" : "Lost"} · Home Win ${fmtPct(row.calHomeProb, 0)}</div></td>
        <td class="num mono" style="color:var(--amethyst-hi)">${esc(row.projDisp)}</td>
        <td class="num mono" style="color:#FFF;font-weight:700;">${esc(row.actDisp)}</td>
        <td class="num mono ${row.tier === "bullseye" ? "pos" : "muted"}">±${row.absErr.toFixed(1)} ${esc(row.unit)}</td>
        <td><span class="acc-pill ${row.tier}">${row.tier === "bullseye" ? "🎯 BULLSEYE" : (row.tier === "close" ? "✓ CLOSE" : "OFF")}</span></td>
      </tr>`).join("") : `<tr><td colspan="7" class="muted" style="text-align:center;padding:24px;">${wantTotal ? "Full projected & final totals start populating automatically on every game graded after v4.8 deploy. Switch to <strong>Margin Accuracy</strong> to view existing graded games now!" : "No graded games match your filters yet."}</td></tr>`;
    return;
  }

  // ==================== MODE B: LOCKED PICKS & PLAYER PROPS ACCURACY ====================
  const extractActualFallback = (p) => {
    if (p.actualVal != null && isFinite(p.actualVal)) return Number(p.actualVal);
    const raw = String(p.finalScore || "");
    if (p.marketCat === "PROP") {
      const m = raw.match(/^(\d+(?:\.\d+)?)\s+/);
      return m ? Number(m[1]) : null;
    }
    if (p.marketType === "Total") {
      const m = raw.match(/^Total\s+(\d+(?:\.\d+)?)/i);
      return m ? Number(m[1]) : null;
    }
    return null;
  };

  const propRows = filteredPicks
    .filter((p) => (p.result === "Win" || p.result === "Loss") && p.projMu != null && isFinite(p.projMu) && p.statType !== "DD" && p.statType !== "TD")
    .map((p) => {
      const actual = extractActualFallback(p);
      if (actual == null || !isFinite(actual)) return null;
      const isProp = p.marketCat === "PROP";
      const sub = isProp ? (p.statType || p.marketType) : p.marketType;
      const th = getAccuracyThresholds(p.sport, isProp ? "PROP" : (sub === "Total" ? "TOTAL" : "MARGIN"), sub);
      const proj = Number(p.projMu);
      const absErr = Math.abs(actual - proj);
      const tier = absErr <= th.bull ? "bullseye" : (absErr <= th.close ? "close" : "off");
      return {
        ...p, sub, proj, actual, absErr, tier, unit: th.unit,
        title: p.pickLabel, subLabel: `${p.date} · ${p.matchup}`,
        projDisp: `${proj.toFixed(1)} ${th.unit}`,
        actDisp: `${actual} ${th.unit}`
      };
    })
    .filter(Boolean);

  renderBullseyeShowcase(propRows);
  const n = propRows.length;
  const mae = n ? (propRows.reduce((a, b) => a + b.absErr, 0) / n) : null;
  const bias = n ? (propRows.reduce((a, b) => a + (b.proj - b.actual), 0) / n) : null;
  const bullN = propRows.filter((x) => x.tier === "bullseye").length;
  const closeN = propRows.filter((x) => x.tier === "bullseye" || x.tier === "close").length;
  const winN = propRows.filter((x) => x.result === "Win").length;

  $("#accKpiMae").textContent = mae != null ? `±${mae.toFixed(2)}` : "—";
  $("#accKpiMaeSub").textContent = n ? `Avg miss across ${n} locked picks with saved projections` : "Populates automatically on picks locked starting v4.8";
  $("#accKpiBias").innerHTML = bias != null
    ? `<span class="${Math.abs(bias) <= 1.0 ? "pos" : "muted"}">${bias >= 0 ? "+" : ""}${bias.toFixed(2)}</span>`
    : "—";
  $("#accKpiBiasSub").textContent = bias == null ? "Projected minus Actual" : (bias > 0.5 ? "Projections running slightly high" : (bias < -0.5 ? "Projections running slightly low" : "Well-centered projections"));
  $("#accKpiClose").textContent = n ? fmtPct(closeN / n, 1) : "—";
  $("#accKpiCloseSub").textContent = n ? `${bullN} 🎯 Bullseyes · ${closeN}/${n} Close` : "Bullseye & Close hit rate";
  $("#accKpiFourthLbl").textContent = "Locked Pick Win %";
  $("#accKpiFourth").textContent = n ? fmtPct(winN / n, 1) : "—";
  $("#accKpiFourthSub").textContent = n ? `${winN}-${n - winN} on tracked picks` : "Win rate on projection-tracked picks";

  $("#accScatterEyebrow").textContent = "LOCKED PICKS & PROPS · PROJECTED VS. ACTUAL";
  $("#accScatterTitle").textContent = "Player Prop & Game Line Projection Accuracy";
  renderAccScatterPlot(propRows.map((x) => ({ ...x, sub: x.subLabel })), "Model Projection", "Actual", "");

  // Group by exact Stat / Market Type
  $("#accGroupEyebrow").textContent = "ACCURACY BY STAT / MARKET · CLICK TO FILTER";
  $("#accGroupTitle").textContent = "Avg Miss by Prop Stat & Game Line";
  const byStat = new Map();
  for (const row of propRows) {
    const k = `${row.sport}|${row.sub}`;
    if (!byStat.has(k)) byStat.set(k, { key: k, sport: row.sport, sub: row.sub, errSum: 0, closeN: 0, n: 0, unit: row.unit });
    const b = byStat.get(k);
    b.errSum += row.absErr; b.n++;
    if (row.tier === "bullseye" || row.tier === "close") b.closeN++;
  }
  const stRows = Array.from(byStat.values()).sort((a, b) => b.n - a.n);
  const gBox = $("#accGroupBars");
  if (gBox) {
    gBox.innerHTML = stRows.length ? stRows.map((s) => {
      const sMae = s.errSum / s.n;
      const cr = s.closeN / s.n;
      return `<button class="cmp-row" data-acc-sub="${esc(s.sub)}">
        <div class="cmp-label">${sportLogoHtml(s.sport)}<span>${esc(s.sport)} ${esc(s.sub)}</span></div>
        <div class="cmp-bar-wrap">
          <div class="cmp-meta-line mono"><span>${fmtPct(cr, 0)} Close/Bullseye</span><span>${s.n} picks</span></div>
          <div class="sp-perf-bar-bg"><div class="sp-perf-bar-fill" style="width:${Math.max(10, cr * 100).toFixed(1)}%;background:${cr >= 0.6 ? "var(--mint)" : "var(--amethyst)"}"></div></div>
        </div>
        <div class="cmp-right mono">
          <strong style="color:#FFF;font-size:13px;">±${sMae.toFixed(2)} ${esc(s.unit)}</strong>
          <span class="muted" style="font-size:11px;">Avg Miss</span>
        </div>
      </button>`;
    }).join("") : `<div class="empty-card" style="padding:18px;">Player prop &amp; locked line projections save automatically on every new pick locked starting with <strong>v4.8</strong>. Switch to <strong>All Games (Full Slate)</strong> to view your existing graded games right now!</div>`;
    gBox.querySelectorAll("[data-acc-sub]").forEach((btn) => btn.addEventListener("click", () => {
      const sub = btn.dataset.accSub;
      state.labSubcat = state.labSubcat === sub ? "ALL" : sub;
      renderLab();
    }));
  }

  const sorted = [...propRows].sort((a, b) => {
    if (state.labAccSort === "CLOSEST") return a.absErr - b.absErr;
    if (state.labAccSort === "BIGGEST_MISS") return b.absErr - a.absErr;
    return (Number(b.gradedAt || b.lockedAt || 0) - Number(a.gradedAt || a.lockedAt || 0));
  });
  $("#accTableTitle").textContent = "Locked Picks & Player Props — Projected vs. Actual";
  $("#accTableCount").textContent = `${sorted.length} tracked pick${sorted.length === 1 ? "" : "s"}`;
  $("#accTableBody").innerHTML = sorted.length ? sorted.slice(0, 120).map((row) => `
    <tr>
      <td><span class="league-chip">${sportLogoHtml(row.sport)}<span>${esc(row.sport)}</span></span></td>
      <td class="mono">${esc(row.date)}</td>
      <td><strong style="color:#FFF">${esc(row.pickLabel)}</strong><div class="muted" style="font-size:11px;">${esc(row.matchup)} · <span class="${row.result === "Win" ? "pos" : "neg"}">${esc(row.result)}</span></div></td>
      <td class="num mono" style="color:var(--amethyst-hi)">${esc(row.projDisp)}</td>
      <td class="num mono" style="color:#FFF;font-weight:700;">${esc(row.actDisp)}</td>
      <td class="num mono ${row.tier === "bullseye" ? "pos" : "muted"}">±${row.absErr.toFixed(1)} ${esc(row.unit)}</td>
      <td><span class="acc-pill ${row.tier}">${row.tier === "bullseye" ? "🎯 BULLSEYE" : (row.tier === "close" ? "✓ CLOSE" : "OFF")}</span></td>
    </tr>`).join("") : `<tr><td colspan="7" class="muted" style="text-align:center;padding:24px;">Every player prop &amp; game line locked after deploying v4.8 will automatically appear here with its exact Projected vs. Actual stat miss!</td></tr>`;
}

function renderLabEnginePane(r) {
  const reg = state.board?.sports || [];
  const fbs = r.fullSlateBySport || {};
  const qd = r.quota;
  const qbs = r.quantBrains || {};

  if (r.modelBrier != null && r.polyBrier != null && r.settled >= 5) {
    const better = r.modelBrier < r.polyBrier;
    const bss = r.brierSkillScore != null ? r.brierSkillScore : (r.polyBrier > 0 ? (1 - r.modelBrier / r.polyBrier) : null);
    const bssTxt = bss != null ? ` · Skill ${fmtSignedPct(bss, 1)}` : "";
    $("#labBrier").innerHTML = `<span class="${better ? "pos" : "neg"}">${r.modelBrier.toFixed(4)}</span>`;
    $("#labBrierSub").textContent = `vs. Polymarket ${r.polyBrier.toFixed(4)}${bssTxt} (${better ? "Sharper than market" : "Calibrating"})`;
  } else {
    $("#labBrier").textContent = "BUILDING";
    $("#labBrierSub").textContent = `${r.settled || 0} / 5 graded picks needed`;
  }

  if ($("#labQuotaBadge") && qd) {
    const pct = Math.round((Number(qd.estWrites || 0) / 100000) * 1000) / 10;
    $("#labQuotaBadge").textContent = `${pct}% OF FREE D1 CAP`;
  }
  const slateBytes = r.telemetry?.slateBytes || {};
  const fmtBrainRow = (sp, qb) => {
    const kb = slateBytes[sp]?.kb;
    const kbBadge = kb != null ? ` · <span class="${kb > 1400 ? "neg" : "muted"}">${kb} KB</span>` : "";
    return `
    <div class="roster-row">
      <div style="display:flex;align-items:center;gap:8px;">${sportLogoHtml(sp)}<strong>${esc(sp)} Quant Brain</strong></div>
      <span class="mono">${qb?.active
        ? `<span class="pos">ACTIVE</span> · ${qb.gamesAnalyzed}g · ${qb.backtest?.accuracy != null ? `${fmtPct(qb.backtest.accuracy, 1)} acc · Brier ${qb.backtest.brier}` : "Active"}${kbBadge}`
        : `<span class="muted">PENDING RUN</span>${kbBadge}`}</span>
    </div>`;
  };
  $("#labQuotaStats").innerHTML = `
    <div class="roster-row">
      <span><strong>Daily Cloudflare D1 Writes (Free Cap: 100,000/day)</strong></span>
      <span class="mono">${qd ? `${Number(qd.estWrites || 0).toLocaleString()} / 100,000 (${qd.scans} scans today)` : "Awaiting scan"}</span>
    </div>
    ${fmtBrainRow("NBA", qbs.NBA || r.quantBrain)}
    ${fmtBrainRow("MCBB", qbs.MCBB)}
    ${fmtBrainRow("NHL", qbs.NHL)}
    ${fmtBrainRow("CFB", qbs.CFB)}
    ${fmtBrainRow("NFL", qbs.NFL)}
    ${fmtBrainRow("TENNIS", qbs.TENNIS)}
  `;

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
    if (!state.selectedGen || !gens.some((g) => g.genNum === state.selectedGen)) state.selectedGen = latest.genNum;
    $("#labActiveGenTag").textContent = `${state.labGenSport} GEN ${latest.genNum} ACTIVE`;

    $("#labGenButtons").innerHTML = gens.map((g) =>
      `<button class="gen-btn ${g.genNum === state.selectedGen ? "active" : ""}" data-gen="${g.genNum}">Gen ${g.genNum} (${g.settledN}g)</button>`
    ).join("");
    $$("#labGenButtons .gen-btn").forEach((b) => b.addEventListener("click", () => {
      state.selectedGen = Number(b.dataset.gen);
      renderLab();
    }));

    const gObj = gens.find((g) => g.genNum === state.selectedGen) || latest;
    const w = gObj.weights || {};
    const fsSp = fbs[state.labGenSport] || { gradedGames: 0 };
    const reqBatch = state.labGenSport === "MCBB" ? 25 : (state.labGenSport === "TENNIS" ? 20 : ((state.labGenSport === "CFB" || state.labGenSport === "NFL") ? 12 : 15));
    const remToNext = Math.max(0, (latest.settledN + reqBatch) - (fsSp.gradedGames || 0));

    const deltasHtml = (gObj.deltas || []).length
      ? gObj.deltas.map((d) => `
          <div class="roster-row">
            <span><strong>${esc(d.label)}</strong> · ${d.from} → ${d.to}</span>
            <span class="mono ${d.delta >= 0 ? "pos" : "neg"}">${d.delta >= 0 ? "+" : ""}${d.delta} (${esc(d.direction)})</span>
          </div>`).join("")
      : `<div class="roster-row">
          <span class="muted">${esc(state.labGenSport)} Priors: SOS Net ×${w.w_net_rating ?? 0.95} · Home/Surface ${w.w_home_court ?? 2.20} · Form ×${w.w_recent_form ?? 0.25}</span>
          <span class="mono muted">${fsSp.gradedGames || 0} graded · ${remToNext} more to Gen ${latest.genNum + 1}</span>
        </div>`;

    $("#labGenDetail").innerHTML = `
      <div class="card-head">
        <strong>${esc(state.labGenSport)} Generation ${gObj.genNum}</strong>
        <span class="mono muted">${gObj.settledN} settled full-slate games · Brier: ${gObj.modelBrier != null ? gObj.modelBrier.toFixed(4) : "Baseline"}${gObj.avgClv != null ? ` · CLV ${fmtSignedPct(gObj.avgClv, 2)}` : ""}</span>
      </div>
      <p class="plain-note">${esc(gObj.summary || "")}</p>
      ${deltasHtml}
    `;
  }

  $("#labSportRoster").innerHTML = (r.sportSummary || []).map((s) => {
    const meta = reg.find((x) => x.id === s.sport) || { name: s.sport, markets: [] };
    return `<div class="roster-row">
      <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
        ${sportLogoHtml(s.sport)}
        <strong>${esc(meta.name)}</strong>
        <span class="cat-chip">${esc((meta.markets || []).join(" · "))}</span>
      </div>
      <div class="mono" style="font-size:12px;">
        <span class="pos">ACTIVE</span> · ${s.wins}-${s.losses} (${s.pending} pend)
      </div>
    </div>`;
  }).join("");
}

function exportLabCsv() {
  const r = state.record;
  if (!r) return;
  let picks = getLabFilteredPicks(r);
  if (state.labSubtab === "LEDGER" && state.labRes !== "ALL") {
    picks = picks.filter((p) => state.labRes === "SETTLED" ? (p.result === "Win" || p.result === "Loss") : p.result === state.labRes);
  }
  if (!picks.length) { toast("No picks in current filter to export", "err"); return; }
  const headers = ["Date", "Sport", "Category", "Stat", "Matchup", "Pick", "Tier", "SideType", "ModelProb", "EntryAsk", "CloseAsk", "CLV", "NetEdge", "FinalScore", "Result", "ReturnPct"];
  const escCsv = (v) => `"${String(v ?? "").replace(/"/g, '""')}"`;
  const lines = [
    headers.join(","),
    ...picks.map((p) => [
      p.date, p.sport, p.marketCat, p.statType || p.marketType, p.matchup, p.pickLabel,
      p.tier, getPickSideCategory(p), p.modelProb, p.entryAsk, p.closeAsk ?? "", p.clv ?? "",
      p.netEdge, p.finalScore, p.result, (p.result === "Win" || p.result === "Loss") ? `${(pickReturnRate(p, state.theta) * 100).toFixed(1)}%` : ""
    ].map(escCsv).join(","))
  ];
  const blob = new Blob([lines.join("\n")], { type: "text/csv;charset=utf-8;" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `mental-models-results-${state.labSport.toLowerCase()}-${getClientCstDateIso()}.csv`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
  toast(`Exported ${picks.length} picks to CSV`);
}

function renderLab() {
  const r = state.record;
  if (!r) return;

  const isEngine = state.labSubtab === "ENGINE";
  const isAccuracy = state.labSubtab === "ACCURACY";
  $$("#labSubtabCtrl .lab-subtab").forEach((b) => b.classList.toggle("active", b.dataset.labtab === state.labSubtab));
  ["OVERVIEW", "ACCURACY", "BREAKDOWN", "LEDGER", "ENGINE"].forEach((t) => {
    const el = $(`#labPane-${t}`);
    if (el) el.classList.toggle("hidden", t !== state.labSubtab);
  });
  $("#labFilterPanel")?.classList.toggle("hidden", isEngine);
  $("#labKpiStrip")?.classList.toggle("hidden", isEngine || isAccuracy);

  const sports = state.board?.sports || [];
  if ($("#labSportPills")) {
    $("#labSportPills").innerHTML = [
      `<button class="sp-pill ${state.labSport === "ALL" ? "active" : ""}" data-lsport="ALL">All Sports</button>`,
      ...sports.map((sp) => `<button class="sp-pill ${state.labSport === sp.id ? "active" : ""}" data-lsport="${esc(sp.id)}">${sportLogoHtml(sp.id)}<span>${esc(sp.name)}</span></button>`)
    ].join("");
    $$("#labSportPills .sp-pill").forEach((btn) => btn.addEventListener("click", () => {
      state.labSport = btn.dataset.lsport;
      renderLab();
    }));
  }

  state.labSubcat = buildSubcatSelectOptions($("#labSubcatFilter"), state.labSport, state.labCat, state.labSubcat);
  if ($("#labTierFilter")) $("#labTierFilter").value = state.labTier;
  if ($("#labSideFilter")) $("#labSideFilter").value = state.labSide;
  $$("#labDateCtrl .seg").forEach((b) => b.classList.toggle("active", b.dataset.labdate === state.labDate));
  $$("#labCatCtrl .seg").forEach((b) => b.classList.toggle("active", b.dataset.labcat === state.labCat));
  $$("#labResCtrl .seg").forEach((b) => b.classList.toggle("active", b.dataset.labres === state.labRes));
  $$("#labProfitModeCtrl .seg").forEach((b) => b.classList.toggle("active", b.dataset.pmode === state.labProfitMode));
  $$("#labGroupCtrl .seg").forEach((b) => b.classList.toggle("active", b.dataset.lgroup === state.labCompareGroup));

  const filteredPicks = getLabFilteredPicks(r);
  const stats = summarizeSlice(filteredPicks, state.theta);

  const parts = [
    state.labSport === "ALL" ? "All Sports" : state.labSport,
    state.labSubcat !== "ALL" ? state.labSubcat : (state.labCat === "ALL" ? "All Markets" : (state.labCat === "PROP" ? "Player Props" : "Game Lines")),
    state.labTier !== "ALL" ? state.labTier : null,
    state.labSide !== "ALL" ? (state.labSide === "FAVORITE_EDGE" ? "Favorites" : "Underdogs") : null,
    state.labDate === "ALL" ? "All Time" : state.labDate
  ].filter(Boolean);
  if ($("#labSliceSummary")) $("#labSliceSummary").textContent = `Viewing: ${parts.join(" · ")}${state.labSearch ? ` · "${state.labSearch}"` : ""}`;
  if ($("#labSliceCountPill")) $("#labSliceCountPill").textContent = `${stats.settled} settled · ${stats.pending} pending`;

  $("#labRecord").textContent = `${stats.wins}-${stats.losses}${stats.voids ? `-${stats.voids}` : ""}`;
  $("#labWinMeta").textContent = `${stats.winPct != null ? `${fmtPct(stats.winPct, 1)} Win Rate` : "No finals yet"} · ${stats.pending} Pending`;

  $("#labRoi").innerHTML = stats.flatRoi != null
    ? `<span class="${stats.flatRoi >= 0 ? "pos" : "neg"}">${fmtSignedPct(stats.flatRoi, 1)}</span>`
    : "0.0%";
  $("#labRoiSub").textContent = stats.settled
    ? `Across ${stats.settled} settled picks (net of ${state.theta} fee)`
    : `Equal-stake return net of ${state.theta} fee`;

  $("#labClv").innerHTML = stats.avgClv != null
    ? `<span class="${stats.avgClv >= 0 ? "pos" : "neg"}">${fmtSignedPct(stats.avgClv, 2)}</span>`
    : "-";
  if ($("#labClvSub")) {
    $("#labClvSub").textContent = stats.clvBeatPct != null
      ? `Beat closing price on ${fmtPct(stats.clvBeatPct, 0)} of graded picks`
      : "Compares entry ask vs. pre-game close";
  }

  if ($("#labStreak")) {
    $("#labStreak").innerHTML = stats.streakLabel !== "-"
      ? `<span class="${stats.streakPos ? "pos" : "neg"}">${esc(stats.streakLabel)}</span>`
      : "-";
  }
  if ($("#labStreakSub")) {
    $("#labStreakSub").textContent = stats.avgEdge != null
      ? `Avg locked net edge: ${fmtSignedPct(stats.avgEdge, 1)}`
      : "Current settled streak & avg edge";
  }

  if (state.labSubtab === "OVERVIEW") {
    renderLabProfitChart(stats);
    renderLabCompareExplorer(filteredPicks);
    renderLabAccuracyCheck(stats);
  } else if (state.labSubtab === "ACCURACY") {
    renderLabAccuracyPane(r, filteredPicks);
  } else if (state.labSubtab === "BREAKDOWN") {
    renderLabBreakdownPane(r, filteredPicks);
  } else if (state.labSubtab === "LEDGER") {
    renderLabLedgerPane(filteredPicks);
  } else {
    renderLabEnginePane(r);
  }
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
      let cachedCnt = 0;
      let maxCooldown = 0;
      for (const sp of targets) {
        try {
          const resp = await fetch(`/api/refresh?sport=${encodeURIComponent(sp)}&grade=0`, { method: "POST" });
          if (!resp.ok) {
            let reason = `HTTP ${resp.status}`;
            try { const ej = await resp.json(); if (ej?.error) reason = String(ej.error).slice(0, 60); } catch {}
            failed.push(`${sp} (${reason})`);
          } else {
            try {
              const sj = await resp.json();
              if (sj?.cached) { cachedCnt++; maxCooldown = Math.max(maxCooldown, Number(sj.cooldownSec || 0)); }
            } catch {}
          }
        } catch {
          failed.push(sp);
        }
      }
      try {
        const gResp = await fetch("/api/refresh?gradeOnly=1", { method: "POST" });
        if (!gResp.ok) failed.push("grading");
      } catch {
        failed.push("grading");
      }
      await loadAllData();
      if (failed.length > 0) {
        toast(`Partial sync (issue: ${failed.join(", ")})`, "err");
      } else if (cachedCnt === targets.length && maxCooldown > 0) {
        toast(`Fresh cache active — next live pull in ${maxCooldown}s`, "ok");
      } else {
        toast(`Synced ${targets.join(" + ")} & grades`, "ok");
      }
    } finally {
      if (b1) { b1.disabled = false; b1.textContent = "Sync Now"; }
      if (b2) { b2.disabled = false; b2.textContent = "Sync"; }
    }
  };
  $("#refreshBtn").addEventListener("click", onSyncClick);
  $("#refreshBtnMobile")?.addEventListener("click", onSyncClick);

  $("#mobileShocksBtn")?.addEventListener("click", () => switchTab("shocks"));
  $("#mobileForm100Btn")?.addEventListener("click", () => switchTab("form100"));

  const stepVisualsPick = (delta) => {
    const keys = state.visOrderedKeys || [];
    if (keys.length < 2) return;
    const idx = keys.indexOf(state.selectedSigKey);
    const nextIdx = (idx < 0 ? 0 : (idx + delta + keys.length) % keys.length);
    state.selectedSigKey = keys[nextIdx];
    state.simAskOverride = null;
    state.whatIfActive = false;
    renderVisuals();
  };
  $("#visPrevPickBtn")?.addEventListener("click", () => stepVisualsPick(-1));
  $("#visNextPickBtn")?.addEventListener("click", () => stepVisualsPick(1));

  // 1-Click Reset Filters buttons for Board, Props, and 100% Form
  $("#boardResetBtn")?.addEventListener("click", () => {
    state.sportFilter = "ALL";
    state.boardViewMode = "CARDS";
    state.catFilter = "GAME_LINE";
    state.subcatFilter = "ALL";
    state.sideFilter = "ALL";
    state.sortBy = "EDGE";
    state.tierFilter = "ALL";
    state.showPass = false;
    state.boardBetReadyOnly = false;
    state.boardSavedOnly = false;
    state.search = "";
    state.boardLimit = 0;
    if ($("#showPassToggle")) $("#showPassToggle").checked = false;
    if ($("#boardBetReadyToggle")) $("#boardBetReadyToggle").checked = false;
    if ($("#boardSavedOnlyToggle")) $("#boardSavedOnlyToggle").checked = false;
    if ($("#boardSearch")) $("#boardSearch").value = "";
    if ($("#boardSortSelect")) $("#boardSortSelect").value = "EDGE";
    $$("#boardViewModeCtrl .seg").forEach((x) => x.classList.toggle("active", x.dataset.bview === "CARDS"));
    $$("#boardCatCtrl .seg").forEach((x) => x.classList.toggle("active", x.dataset.cat === "GAME_LINE"));
    $$("#boardSideCtrl .seg").forEach((x) => x.classList.toggle("active", x.dataset.side === "ALL"));
    $$("#tierGuideBar .tg-chip, #boardMobileTierBar .tg-chip").forEach((x) => x.classList.toggle("active", x.dataset.tierFilter === "ALL"));
    renderSportPills();
    syncQuickCmdActiveState();
    renderBoard();
    toast("Board filters reset", "ok");
  });

  $("#propsResetBtn")?.addEventListener("click", () => {
    state.propsSportFilter = "ALL";
    state.propsStatFilter = "ALL";
    state.propsSideFilter = "ALL";
    state.propsSortBy = "EDGE";
    state.propsTierFilter = "ALL";
    state.propsShowPass = false;
    state.propsBetReadyOnly = false;
    state.propsSavedOnly = false;
    state.propsSearch = "";
    state.propsLimit = 0;
    if ($("#propsShowPassToggle")) $("#propsShowPassToggle").checked = false;
    if ($("#propsBetReadyToggle")) $("#propsBetReadyToggle").checked = false;
    if ($("#propsSavedOnlyToggle")) $("#propsSavedOnlyToggle").checked = false;
    if ($("#propsSearch")) $("#propsSearch").value = "";
    if ($("#propsSortSelect")) $("#propsSortSelect").value = "EDGE";
    $$("#propsSideCtrl .seg").forEach((x) => x.classList.toggle("active", x.dataset.pside === "ALL"));
    $$("#propsMobileTierBar .tg-chip").forEach((x) => x.classList.toggle("active", x.dataset.propsTier === "ALL"));
    renderSportPills();
    syncQuickCmdActiveState();
    renderProps();
    toast("Props filters reset", "ok");
  });

  $("#f100ResetBtn")?.addEventListener("click", () => {
    state.f100SportFilter = "ALL";
    state.f100StatFilter = "ALL";
    state.f100MinStreak = 3;
    state.f100SideFilter = "ALL";
    state.f100SortBy = "STREAK_DESC";
    state.f100EdgeOnly = false;
    state.f100Search = "";
    state.f100Limit = 0;
    if ($("#f100EdgeOnlyToggle")) $("#f100EdgeOnlyToggle").checked = false;
    if ($("#f100Search")) $("#f100Search").value = "";
    if ($("#f100SortSelect")) $("#f100SortSelect").value = "STREAK_DESC";
    $$("#f100MinStreakCtrl .seg").forEach((x) => x.classList.toggle("active", x.dataset.minstk === "3"));
    $$("#f100SideCtrl .seg").forEach((x) => x.classList.toggle("active", x.dataset.fside === "ALL"));
    renderSportPills();
    renderForm100();
    toast("100% Form filters reset", "ok");
  });

  // Desktop Power Keyboard Shortcuts ('/' search, 'Esc' back from Visuals, Arrows in Visuals, '1'-'6' tabs)
  document.addEventListener("keydown", (e) => {
    const tag = String(e.target?.tagName || "").toUpperCase();
    const isTyping = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || e.target?.isContentEditable;
    if (isTyping || e.metaKey || e.ctrlKey || e.altKey) return;
    if (e.key === "/") {
      const inp = state.tab === "props" ? $("#propsSearch")
        : (state.tab === "form100" ? $("#f100Search")
        : (state.tab === "lab" ? $("#labSearchInput") : $("#boardSearch")));
      if (inp) { e.preventDefault(); inp.focus(); }
      return;
    }
    if (e.key === "Escape" && state.tab === "visuals") {
      const target = (state.prevTab && state.prevTab !== "visuals") ? state.prevTab : "board";
      switchTab(target, state.prevScrollY || 0);
      return;
    }
    if (state.tab === "visuals" && state.visMode === "EXPLORER") {
      if (e.key === "ArrowLeft") { e.preventDefault(); stepVisualsPick(-1); return; }
      if (e.key === "ArrowRight") { e.preventDefault(); stepVisualsPick(1); return; }
    }
    const tabMap = { "1": "board", "2": "props", "3": "form100", "4": "visuals", "5": "shocks", "6": "lab" };
    if (tabMap[e.key]) switchTab(tabMap[e.key]);
  });

  $("#visBackBtn")?.addEventListener("click", () => {
    const target = (state.prevTab && state.prevTab !== "visuals") ? state.prevTab : "board";
    switchTab(target, state.prevScrollY || 0);
  });

  const syncTierChips = (tierVal) => {
    $$("#tierGuideBar .tg-chip, #boardMobileTierBar .tg-chip").forEach((x) =>
      x.classList.toggle("active", x.dataset.tierFilter === tierVal)
    );
  };
  $$("#tierGuideBar .tg-chip, #boardMobileTierBar .tg-chip").forEach((btn) => btn.addEventListener("click", () => {
    const tv = btn.dataset.tierFilter;
    if (state.tab === "props") {
      state.propsTierFilter = tv;
      $$("#propsMobileTierBar .tg-chip").forEach((x) => x.classList.toggle("active", x.dataset.propsTier === tv));
      syncTierChips(tv);
      renderProps();
    } else {
      state.tierFilter = tv;
      syncTierChips(tv);
      if (state.tab !== "board") switchTab("board");
      renderBoard();
    }
  }));

  $$("#propsMobileTierBar .tg-chip").forEach((btn) => btn.addEventListener("click", () => {
    state.propsTierFilter = btn.dataset.propsTier;
    $$("#propsMobileTierBar .tg-chip").forEach((x) => x.classList.toggle("active", x === btn));
    renderProps();
  }));

  $("#propsStatSelect")?.addEventListener("change", (e) => {
    state.propsStatFilter = e.target.value;
    renderProps();
  });
  $$("#propsSideCtrl .seg").forEach((btn) => btn.addEventListener("click", () => {
    $$("#propsSideCtrl .seg").forEach((x) => x.classList.remove("active"));
    btn.classList.add("active");
    state.propsSideFilter = btn.dataset.pside;
    renderProps();
  }));
  $("#propsSortSelect")?.addEventListener("change", (e) => {
    state.propsSortBy = e.target.value;
    renderProps();
  });
  $("#propsShowPassToggle")?.addEventListener("change", (e) => {
    state.propsShowPass = e.target.checked;
    renderProps();
  });
  $("#propsSearch")?.addEventListener("input", (e) => {
    state.propsSearch = e.target.value;
    renderProps();
  });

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
  $$("#boardViewModeCtrl .seg").forEach((btn) => btn.addEventListener("click", () => {
    $$("#boardViewModeCtrl .seg").forEach((x) => x.classList.remove("active"));
    btn.classList.add("active");
    state.boardViewMode = btn.dataset.bview;
    renderBoard();
  }));
  $("#boardNuggetsToggle")?.addEventListener("click", () => {
    state.boardNuggetsOpen = !state.boardNuggetsOpen;
    renderBoard();
  });

  $("#f100StatSelect")?.addEventListener("change", (e) => {
    state.f100StatFilter = e.target.value;
    state.f100Limit = 0;
    renderForm100();
  });
  $$("#f100MinStreakCtrl .seg").forEach((btn) => btn.addEventListener("click", () => {
    $$("#f100MinStreakCtrl .seg").forEach((x) => x.classList.remove("active"));
    btn.classList.add("active");
    state.f100MinStreak = Number(btn.dataset.minstk) || 3;
    state.f100Limit = 0;
    renderForm100();
  }));
  $$("#f100SideCtrl .seg").forEach((btn) => btn.addEventListener("click", () => {
    $$("#f100SideCtrl .seg").forEach((x) => x.classList.remove("active"));
    btn.classList.add("active");
    state.f100SideFilter = btn.dataset.fside;
    state.f100Limit = 0;
    renderForm100();
  }));
  $("#f100SortSelect")?.addEventListener("change", (e) => {
    state.f100SortBy = e.target.value;
    renderForm100();
  });
  $("#f100EdgeOnlyToggle")?.addEventListener("change", (e) => {
    state.f100EdgeOnly = e.target.checked;
    state.f100Limit = 0;
    renderForm100();
  });
  $("#f100Search")?.addEventListener("input", (e) => {
    state.f100Search = e.target.value;
    state.f100Limit = 0;
    renderForm100();
  });
  $$("#shocksFreshCtrl .seg").forEach((btn) => btn.addEventListener("click", () => {
    $$("#shocksFreshCtrl .seg").forEach((x) => x.classList.remove("active"));
    btn.classList.add("active");
    state.shocksFreshFilter = btn.dataset.shfresh;
    renderShocks();
  }));
  $$("#labAccScopeCtrl .seg").forEach((btn) => btn.addEventListener("click", () => {
    state.labAccScope = btn.dataset.accscope;
    renderLab();
  }));
  $$("#labAccMetricCtrl .seg").forEach((btn) => btn.addEventListener("click", () => {
    state.labAccMetric = btn.dataset.accmetric;
    renderLab();
  }));
  $("#labAccSort")?.addEventListener("change", (e) => {
    state.labAccSort = e.target.value;
    renderLab();
  });
  $$("#labSubtabCtrl .lab-subtab").forEach((btn) => btn.addEventListener("click", () => {
    state.labSubtab = btn.dataset.labtab;
    syncQuickCmdActiveState();
    renderLab();
  }));
  $$("#labDateCtrl .seg").forEach((btn) => btn.addEventListener("click", () => {
    state.labDate = btn.dataset.labdate;
    renderLab();
  }));
  $$("#labCatCtrl .seg").forEach((btn) => btn.addEventListener("click", () => {
    state.labCat = btn.dataset.labcat;
    state.labSubcat = "ALL";
    renderLab();
  }));
  $$("#labResCtrl .seg").forEach((btn) => btn.addEventListener("click", () => {
    state.labRes = btn.dataset.labres;
    renderLab();
  }));
  $$("#labProfitModeCtrl .seg").forEach((btn) => btn.addEventListener("click", () => {
    state.labProfitMode = btn.dataset.pmode;
    renderLab();
  }));
  $$("#labGroupCtrl .seg").forEach((btn) => btn.addEventListener("click", () => {
    state.labCompareGroup = btn.dataset.lgroup;
    renderLab();
  }));
  $("#labSubcatFilter")?.addEventListener("change", (e) => {
    state.labSubcat = e.target.value;
    renderLab();
  });
  $("#labTierFilter")?.addEventListener("change", (e) => {
    state.labTier = e.target.value;
    renderLab();
  });
  $("#labSideFilter")?.addEventListener("change", (e) => {
    state.labSide = e.target.value;
    renderLab();
  });
  $("#labSearchInput")?.addEventListener("input", (e) => {
    state.labSearch = e.target.value;
    renderLab();
  });
  $("#labResetFiltersBtn")?.addEventListener("click", () => {
    state.labSport = "ALL"; state.labDate = "ALL"; state.labCat = "ALL";
    state.labSubcat = "ALL"; state.labTier = "ALL"; state.labSide = "ALL";
    state.labRes = "ALL"; state.labSearch = "";
    if ($("#labSearchInput")) $("#labSearchInput").value = "";
    renderLab();
  });
  $("#labExportCsvBtn")?.addEventListener("click", exportLabCsv);
  $("#labSubcatSort")?.addEventListener("change", (e) => {
    state.labSubcatSort = e.target.value;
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

  // Global Quick-Jump Command Strip (Bulletproof Event Delegation + Reversible Smart Toggle!)
  $("#quickCommandBar")?.addEventListener("click", (e) => {
    const btn = e.target?.closest?.("button");
    if (!btn) return;

    if (btn.id === "qcmdBetReadyBtn") {
      const currentlyFiltering = (state.tab === "board" && state.boardBetReadyOnly) || (state.tab === "props" && state.propsBetReadyOnly);
      if (currentlyFiltering) {
        state.boardBetReadyOnly = false;
        state.propsBetReadyOnly = false;
        if ($("#boardBetReadyToggle")) $("#boardBetReadyToggle").checked = false;
        if ($("#propsBetReadyToggle")) $("#propsBetReadyToggle").checked = false;
        syncQuickCmdActiveState();
        renderActiveTab();
        toast("Showing all actionable edges", "ok");
        return;
      }

      const preSigs = getPreGameSlate().signals.map(enrichSignal);
      const hasLineReady = preSigs.some((s) => s.marketCat !== "PROP" && Boolean(getBetReadyBannerInfo(s)));
      const hasPropReady = preSigs.some((s) => s.marketCat === "PROP" && Boolean(getBetReadyBannerInfo(s)));

      if (!hasLineReady && !hasPropReady) {
        state.boardBetReadyOnly = false;
        state.propsBetReadyOnly = false;
        if ($("#boardBetReadyToggle")) $("#boardBetReadyToggle").checked = false;
        if ($("#propsBetReadyToggle")) $("#propsBetReadyToggle").checked = false;
        if (state.tab !== "board" && state.tab !== "props") switchTab("board");
        else { syncQuickCmdActiveState(); renderActiveTab(); }
        toast("0 picks inside a lock window right now — showing live edges", "ok");
        return;
      }

      if (!hasLineReady && hasPropReady) {
        // Clear blocking Props filters so ready props are GUARANTEED visible!
        state.propsSportFilter = "ALL";
        state.propsStatFilter = "ALL";
        state.propsSideFilter = "ALL";
        state.propsTierFilter = "ALL";
        state.propsSavedOnly = false;
        state.propsSearch = "";
        state.propsBetReadyOnly = true;
        state.propsLimit = 0;
        if ($("#propsSavedOnlyToggle")) $("#propsSavedOnlyToggle").checked = false;
        if ($("#propsSearch")) $("#propsSearch").value = "";
        if ($("#propsBetReadyToggle")) $("#propsBetReadyToggle").checked = true;
        $$("#propsSideCtrl .seg").forEach((x) => x.classList.toggle("active", x.dataset.pside === "ALL"));
        $$("#propsMobileTierBar .tg-chip").forEach((x) => x.classList.toggle("active", x.dataset.propsTier === "ALL"));
        renderSportPills();
        switchTab("props");
      } else {
        // Clear blocking Board filters; show ALL markets if BOTH lines & props are ready!
        state.sportFilter = "ALL";
        state.subcatFilter = "ALL";
        state.sideFilter = "ALL";
        state.tierFilter = "ALL";
        state.boardSavedOnly = false;
        state.search = "";
        state.boardViewMode = "CARDS";
        state.catFilter = (hasLineReady && hasPropReady) ? "ALL" : "GAME_LINE";
        state.boardBetReadyOnly = true;
        state.boardLimit = 0;
        if ($("#boardSavedOnlyToggle")) $("#boardSavedOnlyToggle").checked = false;
        if ($("#boardSearch")) $("#boardSearch").value = "";
        if ($("#boardBetReadyToggle")) $("#boardBetReadyToggle").checked = true;
        $$("#boardCatCtrl .seg").forEach((x) => x.classList.toggle("active", x.dataset.cat === state.catFilter));
        $$("#boardSideCtrl .seg").forEach((x) => x.classList.toggle("active", x.dataset.side === "ALL"));
        $$("#boardViewModeCtrl .seg").forEach((x) => x.classList.toggle("active", x.dataset.bview === "CARDS"));
        $$("#tierGuideBar .tg-chip, #boardMobileTierBar .tg-chip").forEach((x) => x.classList.toggle("active", x.dataset.tierFilter === "ALL"));
        renderSportPills();
        switchTab("board");
      }
      return;
    }

    const dest = btn.dataset.qjump;
    if (!dest) return;
    if (dest === "accuracy") {
      state.labSubtab = "ACCURACY";
      switchTab("lab");
    } else {
      if (dest === "props") {
        state.propsBetReadyOnly = false;
        if ($("#propsBetReadyToggle")) $("#propsBetReadyToggle").checked = false;
      }
      switchTab(dest);
    }
  });

  // Collapsible 2-Tier Filter Drawers (Board, Props, 100% Form)
  const wireDrawer = (btnId, drawerId) => {
    const btn = $(btnId);
    const drw = $(drawerId);
    if (!btn || !drw) return;
    btn.addEventListener("click", () => {
      const opening = drw.classList.contains("hidden");
      drw.classList.toggle("hidden", !opening);
      btn.classList.toggle("open", opening);
      btn.setAttribute("aria-expanded", String(opening));
    });
  };
  wireDrawer("#boardAdvBtn", "#boardAdvFilters");
  wireDrawer("#propsAdvBtn", "#propsAdvFilters");
  wireDrawer("#f100AdvBtn", "#f100AdvFilters");

  $("#boardBetReadyToggle")?.addEventListener("change", (e) => {
    state.boardBetReadyOnly = e.target.checked;
    state.boardLimit = 0;
    syncQuickCmdActiveState();
    renderBoard();
  });
  $("#propsBetReadyToggle")?.addEventListener("change", (e) => {
    state.propsBetReadyOnly = e.target.checked;
    state.propsLimit = 0;
    syncQuickCmdActiveState();
    renderProps();
  });
  $("#boardSavedOnlyToggle")?.addEventListener("change", (e) => {
    state.boardSavedOnly = e.target.checked;
    state.boardLimit = 0;
    renderBoard();
  });
  $("#propsSavedOnlyToggle")?.addEventListener("change", (e) => {
    state.propsSavedOnly = e.target.checked;
    state.propsLimit = 0;
    renderProps();
  });
  $("#visBankrollInput")?.addEventListener("input", (e) => {
    const v = Number(e.target.value);
    state.bankroll = (isFinite(v) && v > 0) ? v : 0;
    try { localStorage.setItem("mm_bankroll_v1", String(state.bankroll)); } catch {}
    renderVisuals();
  });
  $("#visCopyPickBtn")?.addEventListener("click", async () => {
    const title = $("#visTitle")?.textContent || "Mental Models Pick";
    const tier = $("#visTierPill")?.textContent || "";
    const plain = $("#visPricePlain")?.textContent || "";
    const txt = `Mental Models · ${title} [${tier}]\n${plain}`;
    try {
      if (navigator.clipboard?.writeText) await navigator.clipboard.writeText(txt);
      toast("Pick summary copied to clipboard!", "ok");
    } catch {
      toast("Copy unavailable on this browser", "err");
    }
  });
  $$("#labPane-LEDGER .th-sort").forEach((th) => th.addEventListener("click", () => {
    const target = th.dataset.lsort;
    if (target === "NEWEST") state.labLedgerSort = state.labLedgerSort === "NEWEST" ? "OLDEST" : "NEWEST";
    else if (target === "ROI_DESC") state.labLedgerSort = state.labLedgerSort === "ROI_DESC" ? "ROI_ASC" : "ROI_DESC";
    else state.labLedgerSort = target;
    if ($("#labLedgerSort")) $("#labLedgerSort").value = state.labLedgerSort;
    renderLab();
  }));

  $("#mathToggleBtn").addEventListener("click", () => {
    state.showMath = !state.showMath;
    $("#mathToggleBtn").textContent = state.showMath ? "Hide Math Formula" : "Show Math Formula";
    renderVisuals();
  });

  // Visibility-Aware Polling: ZERO wasted quota while phone is locked or tab is hidden!
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && (Date.now() - state.lastFetchAt) >= 15000) {
      loadAllData();
    }
  });
}

bindEvents();
loadAllData();
setInterval(() => { if (!document.hidden) loadAllData(); }, 90000);
setInterval(() => { if (!document.hidden && state.board) renderAll(); }, 30000);
