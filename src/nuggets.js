/**
 * src/nuggets.js - Mental Models V4.4 Broadcast Booth Nuggets Engine
 * Generates punchy, TV-broadcast-ready trivia, streak callouts, tempo/fireworks alerts,
 * schedule spots, cardiac-thriller notes, and hot player prop heaters across ALL 6 sports.
 * Kept 100% separate from model math (zero impact on probabilities or edges).
 */

function avg(arr) {
  return arr.length ? (arr.reduce((a, b) => a + b, 0) / arr.length) : 0;
}

function summarizeTeamL10(l10 = []) {
  if (!Array.isArray(l10) || !l10.length) return null;
  let wins = 0, losses = 0, streakType = "", streakN = 0;
  let closeGames = 0, blowouts = 0, otGames = 0;
  const pfs = [], pas = [], margins = [], totals = [];

  for (const g of l10) {
    const pf = Number(g.pf ?? 0), pa = Number(g.pa ?? 0);
    const m = pf - pa;
    if (m > 0) wins++; else losses++;
    pfs.push(pf); pas.push(pa); margins.push(m); totals.push(pf + pa);
    if (g.ot) otGames++;
  }
  for (let i = l10.length - 1; i >= 0; i--) {
    const w = (Number(l10[i].pf ?? 0) - Number(l10[i].pa ?? 0)) > 0 ? "W" : "L";
    if (!streakType) { streakType = w; streakN = 1; }
    else if (w === streakType) streakN++;
    else break;
  }
  return {
    n: l10.length, wins, losses, streakType, streakN, otGames,
    avgPf: avg(pfs), avgPa: avg(pas), avgMargin: avg(margins), avgTotal: avg(totals),
    margins, totals, closeGames, blowouts
  };
}

export function buildTeamBroadcastNuggets({
  sport,
  awayTeam,
  homeTeam,
  awayAbbr,
  homeAbbr,
  awayLast10 = [],
  homeLast10 = [],
  projTotal = null,
  projHomeMargin = 0,
  isNeutral = false,
  venue = "",
  awayB2b = false,
  homeB2b = false,
  awayGames4d = 0,
  homeGames4d = 0,
  awayDaysRest = null,
  homeDaysRest = null,
  shocks = [],
  propHeaters = []
}) {
  const sp = String(sport || "NBA").toUpperCase();
  const aS = summarizeTeamL10(awayLast10);
  const hS = summarizeTeamL10(homeLast10);
  const out = [];
  const push = (tag, icon, text, tone = "amethyst") => {
    if (out.length < 4 && text) out.push({ tag, icon, text, tone });
  };

  // Thresholds tuned per sport for authentic broadcast insight!
  const closeCut = sp === "NHL" ? 1 : (sp === "NFL" || sp === "CFB" ? 7 : 5);
  const blowCut = sp === "NHL" ? 3 : (sp === "NFL" || sp === "CFB" ? 14 : 15);
  const highTotCut = sp === "NHL" ? 6.6 : (sp === "NFL" ? 49 : (sp === "CFB" ? 60 : (sp === "MCBB" ? 156 : 234)));
  const lowTotCut = sp === "NHL" ? 5.2 : (sp === "NFL" ? 39 : (sp === "CFB" ? 44 : (sp === "MCBB" ? 131 : 211)));
  const unitWord = sp === "NHL" ? "goals" : "points";

  // 1) Red-hot streak or cold snap
  const candidates = [
    aS ? { team: awayTeam, abbr: awayAbbr, s: aS } : null,
    hS ? { team: homeTeam, abbr: homeAbbr, s: hS } : null
  ].filter(Boolean);

  candidates.sort((x, y) => Math.abs(y.s.wins - y.s.losses) - Math.abs(x.s.wins - x.s.losses));
  for (const c of candidates) {
    if (c.s.n >= 5 && c.s.wins >= Math.ceil(c.s.n * 0.75)) {
      const stStr = c.s.streakType === "W" && c.s.streakN >= 3 ? ` (riding a ${c.s.streakN}-game win streak)` : "";
      push("HOT HAND", "🔥", `${c.team} is buzzing: ${c.s.wins}-${c.s.losses} over their last ${c.s.n}${stStr}, outscoring foes by +${c.s.avgMargin.toFixed(1)} ${unitWord} a night.`, "mint");
      break;
    }
    if (c.s.n >= 5 && c.s.losses >= Math.ceil(c.s.n * 0.75)) {
      const stStr = c.s.streakType === "L" && c.s.streakN >= 3 ? ` (${c.s.streakN} straight losses)` : "";
      push("SKID WATCH", "❄️", `${c.team} is searching for answers: just ${c.s.wins}-${c.s.losses} in their last ${c.s.n}${stStr} with an average margin of ${c.s.avgMargin.toFixed(1)} ${unitWord}.`, "rose");
      break;
    }
  }

  // 2) Firework Shootout vs Defensive Rock Fight
  if (aS && hS) {
    const combAvg = (aS.avgTotal + hS.avgTotal) / 2;
    if (combAvg >= highTotCut) {
      push("FIREWORKS ALERT", "🎆", `Buckle up for points: ${awayAbbr} and ${homeAbbr} games have averaged a blistering ${combAvg.toFixed(1)} combined ${unitWord} over their last 10 outings.`, "gold");
    } else if (combAvg <= lowTotCut) {
      push("ROCK FIGHT", "🧱", `Defense-first grind: recent matchups for these two squads have averaged just ${combAvg.toFixed(1)} combined ${unitWord} — expect every possession to feel heavy.`, "cyan");
    }
  }

  // 3) Schedule fatigue / Back-to-Back / NFL Short Week or Bye
  if (awayB2b && !homeB2b) {
    const extra = awayGames4d >= 3 ? ` (and game #${awayGames4d} in 4 nights)` : "";
    push("HEAVY LEGS", "✈️", `Tough travel spot for ${awayTeam} — playing on the second night of a back-to-back${extra} against a rested ${homeTeam} squad.`, "gold");
  } else if (homeB2b && !awayB2b) {
    push("SCHEDULE SPOT", "⏱️", `${homeTeam} is on a back-to-back turnaround while ${awayTeam} arrives with fresh legs.`, "cyan");
  } else if (sp === "NFL" && awayDaysRest != null && homeDaysRest != null && Math.abs(homeDaysRest - awayDaysRest) >= 3) {
    const rested = homeDaysRest > awayDaysRest ? homeTeam : awayTeam;
    const dRest = Math.max(homeDaysRest, awayDaysRest);
    push("REST EDGE", "🔋", `${rested} enters with ${dRest} days of prep and recovery — a huge tactical advantage in the trenches.`, "mint");
  }

  // 4) Injury Spotlight / Next Man Up
  const hiShock = (shocks || []).find((sh) => sh.status === "OUT") || (shocks || [])[0];
  if (hiShock) {
    const tmBoost = hiShock.teammates?.[0] ? ` Keep an eye on ${hiShock.teammates[0].player} (${hiShock.teammates[0].boostLabel}) to soak up extra touches.` : "";
    push("LINEUP BUZZ", "⚡", `${hiShock.playerName} (${hiShock.status}) is the headline storyline for ${hiShock.team}.${tmBoost}`, "rose");
  }

  // 5) Red-Hot Player Prop Heater (NBA / NHL / NFL)
  if (propHeaters && propHeaters.length) {
    const topH = propHeaters[0];
    push("HEATER WATCH", "🎯", `${topH.player} has cleared ${topH.target}+ ${topH.stat} in ${topH.hits} of their last ${topH.n} games (averaging ${topH.avg} over that stretch).`, "mint");
  }

  // 6) Sport-Specific Flavor (NHL OT Magnet, NFL Key Number, CFB Bowl Stage, Cardiac Kids, Steamroller)
  if (sp === "NHL" && aS && hS && (aS.otGames + hS.otGames) >= 5) {
    push("FREE HOCKEY?", "🚨", `Overtime magnets: these two clubs have combined for ${aS.otGames + hS.otGames} OT/shootout finishes in their last 20 games.`, "amethyst");
  }
  if (sp === "NFL" && Math.abs(Math.abs(projHomeMargin) - 3) <= 0.8) {
    push("KEY NUMBER 3", "🏈", `Field-goal finish territory: our model pegs the margin right around 3 points — the single most common final margin in NFL history.`, "amethyst");
  }
  if (sp === "CFB" && isNeutral) {
    push("BOWL STAGE", "🏟️", `Neutral-site postseason atmosphere${venue ? ` at ${venue}` : ""} — zero campus home-field edge, putting coaching prep and roster depth front and center.`, "amethyst");
  }

  // Cardiac Kids or Steamroller fallback so EVERY game has at least 2 fun nuggets!
  if (out.length < 2 && (aS || hS)) {
    for (const c of candidates) {
      const closeCnt = c.s.margins.filter((m) => Math.abs(m) <= closeCut).length;
      const blowCnt = c.s.margins.filter((m) => m >= blowCut).length;
      if (closeCnt >= 4) {
        push("CARDIAC KIDS", "🫀", `Keep the remote handy: ${closeCnt} of ${c.team}'s last ${c.s.n} games were decided by ${closeCut} ${unitWord} or fewer.`, "amethyst");
        break;
      }
      if (blowCnt >= 4) {
        push("STEAMROLLER", "💥", `No mercy from ${c.team}: they've won ${blowCnt} of their last ${c.s.n} games by ${blowCut}+ ${unitWord}.`, "mint");
        break;
      }
    }
  }

  if (out.length < 2 && aS && hS) {
    const aRec = `${aS.wins}-${aS.losses}`, hRec = `${hS.wins}-${hS.losses}`;
    push("TALE OF THE TAPE", "🎙️", `Recent form clash: ${awayAbbr} (${aRec} L${aS.n}, ${aS.avgPf.toFixed(1)} scored/g) walks into ${homeAbbr}'s building (${hRec} L${hS.n}, ${hS.avgPf.toFixed(1)} scored/g).`, "cyan");
  }

  return out.slice(0, 4);
}

export function buildTennisBroadcastNuggets({
  awayTeam,
  homeTeam,
  tour,
  surface,
  bestOf,
  eventName,
  awayRank = 0,
  homeRank = 0,
  awayElo = 1500,
  homeElo = 1500,
  awaySurfElo = 1500,
  homeSurfElo = 1500,
  awayLast10 = [],
  homeLast10 = []
}) {
  const out = [];
  const push = (tag, icon, text, tone = "amethyst") => {
    if (out.length < 4 && text) out.push({ tag, icon, text, tone });
  };
  const surfLabel = String(surface || "hard").toUpperCase();
  const aWins = (awayLast10 || []).filter((x) => x.w === 1).length;
  const hWins = (homeLast10 || []).filter((x) => x.w === 1).length;

  const surfGap = Math.round(homeSurfElo - awaySurfElo);
  if (Math.abs(surfGap) >= 45) {
    const leader = surfGap > 0 ? homeTeam : awayTeam;
    push("SURFACE SPECIALIST", "🎾", `${leader} brings a +${Math.abs(surfGap)} Elo advantage specifically on ${surfLabel} courts heading into ${eventName || "this match"}.`, "mint");
  }
  if (awayLast10.length >= 5 && aWins >= Math.ceil(awayLast10.length * 0.75)) {
    push("RED-HOT FORM", "🔥", `${awayTeam} has ripped off ${aWins} wins in their last ${awayLast10.length} tour matches.`, "mint");
  } else if (homeLast10.length >= 5 && hWins >= Math.ceil(homeLast10.length * 0.75)) {
    push("RED-HOT FORM", "🔥", `${homeTeam} enters rolling at ${hWins}-${homeLast10.length - hWins} across their last ${homeLast10.length} tour matches.`, "mint");
  }
  if (bestOf >= 5) {
    push("MARATHON FORMAT", "🏆", `Best-of-5 Grand Slam tennis amplifies talent gaps — favorites convert at a noticeably higher clip over five sets than three.`, "gold");
  }
  if (awayRank > 0 && homeRank > 0) {
    push("RANKINGS CLASH", "🎙️", `${tour} showdown between World #${awayRank} ${awayTeam} and World #${homeRank} ${homeTeam} on ${surfLabel}.`, "cyan");
  }
  return out.slice(0, 4);
}
