#!/usr/bin/env python3
"""
engine/cfb_brain.py - Mental Models V4.4.0 Free Quant Brain (CFB - FBS Game Lines)
Zero paid APIs, zero pip dependencies (pure Python 3 stdlib), runs on free GitHub Actions.

Fixes V3.8.0 Saturday-only sampling bug:
  1) Pulls EVERY date from Aug 22 through yesterday across official ESPN FBS scoreboards
     (capturing Week 0, Labor Day, Tue/Wed MACtion, Thu/Fri, Black Friday, Conf Champ, and Bowls/CFP).
  2) Filters strictly to official FBS-vs-FBS games via ESPN's FBS teams directory (drops FCS buy games).
  3) Solves recency-weighted Sparse Ridge SOS Margin, Offense & Defense PPG with neutral-site awareness.
  4) Runs chronological out-of-sample walk-forward backtest + OLS `marginScale` calibration.
Outputs compact JSON to: public/data/cfb_brain.json
"""

from __future__ import annotations

import concurrent.futures
import datetime as dt
import json
import math
import re
import sys
import time
import unicodedata
import urllib.request
from collections import defaultdict
from pathlib import Path

ESPN_CFB = "https://site.api.espn.com/apis/site/v2/sports/football/college-football"
USER_AGENT = "MentalModels-QuantBrain/4.7"
OUT_PATH = Path("public/data/cfb_brain.json")

try:
    from zoneinfo import ZoneInfo
    CHI_TZ = ZoneInfo("America/Chicago")
except Exception:
    CHI_TZ = dt.timezone(dt.timedelta(hours=-6))


def get_chi_today() -> dt.date:
    return dt.datetime.now(CHI_TZ).date()


def parse_chi_date(raw_iso: str, fallback: dt.date) -> dt.date:
    """DST-proof UTC ISO -> America/Chicago calendar date converter."""
    s = str(raw_iso or "").strip()
    if not s:
        return fallback
    try:
        if "T" in s:
            ts = s.replace("Z", "+00:00")
            dto = dt.datetime.fromisoformat(ts)
            if dto.tzinfo is None:
                dto = dto.replace(tzinfo=dt.timezone.utc)
            return dto.astimezone(CHI_TZ).date()
        return dt.date.fromisoformat(s[:10])
    except Exception:
        return fallback



def norm_name(s: str) -> str:
    s = unicodedata.normalize("NFD", str(s or ""))
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn").lower()
    s = s.replace("&", " and ")
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def fetch_json(url: str, timeout: int = 14, retries: int = 2):
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": USER_AGENT})
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status == 200:
                    return json.loads(resp.read().decode("utf-8"))
        except Exception:
            if attempt < retries:
                time.sleep(0.35 * (attempt + 1))
    return None


def _collect_team_ids_recursive(node, out: set[str]) -> None:
    if isinstance(node, dict):
        tm = node.get("team")
        if isinstance(tm, dict) and tm.get("id"):
            out.add(str(tm["id"]))
        for k in ("sports", "leagues", "groups", "children", "teams"):
            v = node.get(k)
            if isinstance(v, (list, dict)):
                _collect_team_ids_recursive(v, out)
    elif isinstance(node, list):
        for item in node:
            _collect_team_ids_recursive(item, out)


def fetch_official_fbs_ids() -> set[str]:
    """
    Fetches official FBS (~138 programs in 2026) via ESPN's conference-grouped web endpoint.
    NOTE: site.api.espn.com `/teams?groups=80&limit=300` ignores `groups=80` and returns 300
    alphabetical FBS+FCS+D2+D3 teams (cutting off O-Z FBS schools!). We strictly validate
    125 <= len(ids) <= 145 and otherwise return empty so the bulletproof `gp >= 5` filter runs.
    """
    url = "https://site.web.api.espn.com/apis/site/v2/sports/football/college-football/teams?groups=80&groupType=conference&enable=groups"
    j = fetch_json(url)
    if not j:
        return set()
    ids: set[str] = set()
    _collect_team_ids_recursive(j, ids)
    if 125 <= len(ids) <= 145:
        return ids
    print(f"[CFB Brain] Conference endpoint returned {len(ids)} teams (expected 125-145); using schedule-based FBS filter.")
    return set()


def norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def fit_sos_margin_ridge(
    games: list[dict],
    team_ids: list[str],
    ref_date: dt.date,
    half_life_days: float = 65.0,
    ridge_lam: float = 1.6,
    margin_cap: float = 40.0,
    iters: int = 120,
) -> tuple[dict[str, float], float]:
    idx = {t: i for i, t in enumerate(team_ids)}
    k = len(team_ids)
    adj: list[list[tuple[int, float, float, float]]] = [[] for _ in range(k)]
    denom = [ridge_lam] * k
    hca_obs: list[tuple[int, int, float, float]] = []
    hca_denom = 8.0

    for g in games:
        hi = idx.get(g["home_id"])
        ai = idx.get(g["away_id"])
        if hi is None or ai is None:
            continue
        days_ago = max(0, (ref_date - g["date_obj"]).days)
        w = math.pow(0.5, days_ago / half_life_days)
        y = max(-margin_cap, min(margin_cap, float(g["margin"])))
        hc = 0.0 if g.get("neutral") else 1.0

        adj[hi].append((ai, -hc, y, w))
        denom[hi] += w
        adj[ai].append((hi, hc, -y, w))
        denom[ai] += w
        if hc > 0.0:
            hca_obs.append((hi, ai, y, w))
            hca_denom += w

    r = [0.0] * k
    hca = 2.4

    for _ in range(iters):
        max_d = 0.0
        for i in range(k):
            if not adj[i]:
                continue
            nv = sum(w * (sy + r[opp] + (hc_s * hca)) for opp, hc_s, sy, w in adj[i]) / denom[i]
            if abs(nv - r[i]) > max_d:
                max_d = abs(nv - r[i])
            r[i] = nv
        mean_r = sum(r) / max(1, k)
        for i in range(k):
            r[i] -= mean_r
        if hca_obs:
            hn = 8.0 * 2.4 + sum(w * (y - (r[hi] - r[ai])) for hi, ai, y, w in hca_obs)
            hca = max(1.2, min(3.8, hn / hca_denom))
        if max_d < 1e-5:
            break

    return {team_ids[i]: r[i] for i in range(k)}, hca


def fit_sos_off_def_ridge(
    games: list[dict],
    team_ids: list[str],
    ref_date: dt.date,
    half_life_days: float = 65.0,
    ridge_lam: float = 2.0,
    iters: int = 120,
) -> tuple[dict[str, float], dict[str, float], float]:
    idx = {t: i for i, t in enumerate(team_ids)}
    k = len(team_ids)
    if not games:
        return {t: 27.5 for t in team_ids}, {t: 27.5 for t in team_ids}, 27.5

    league_ppg = sum((g["home_score"] + g["away_score"]) / 2.0 for g in games) / len(games)
    off_adj: list[list[tuple[int, float, float, float]]] = [[] for _ in range(k)]
    def_adj: list[list[tuple[int, float, float, float]]] = [[] for _ in range(k)]
    off_den = [ridge_lam] * k
    def_den = [ridge_lam] * k
    h_obs: list[tuple[int, int, float, float, float]] = []
    h_den = 8.0

    for g in games:
        hi = idx.get(g["home_id"])
        ai = idx.get(g["away_id"])
        if hi is None or ai is None:
            continue
        days_ago = max(0, (ref_date - g["date_obj"]).days)
        w = math.pow(0.5, days_ago / half_life_days)
        hc = 0.0 if g.get("neutral") else 1.0
        yh = float(g["home_score"]) - league_ppg
        ya = float(g["away_score"]) - league_ppg

        off_adj[hi].append((ai, hc, yh, w)); off_den[hi] += w
        def_adj[ai].append((hi, hc, yh, w)); def_den[ai] += w
        off_adj[ai].append((hi, -hc, ya, w)); off_den[ai] += w
        def_adj[hi].append((ai, -hc, ya, w)); def_den[hi] += w
        if hc > 0.0:
            h_obs.append((hi, ai, yh, ya, w))
            h_den += 2.0 * w

    off = [0.0] * k
    defn = [0.0] * k
    h_shift = 1.2

    for _ in range(iters):
        max_d = 0.0
        for i in range(k):
            if off_adj[i]:
                nv = sum(w * (y - defn[opp] - (hc_s * h_shift)) for opp, hc_s, y, w in off_adj[i]) / off_den[i]
                max_d = max(max_d, abs(nv - off[i])); off[i] = nv
        for i in range(k):
            if def_adj[i]:
                nv = sum(w * (y - off[opp] - (hc_s * h_shift)) for opp, hc_s, y, w in def_adj[i]) / def_den[i]
                max_d = max(max_d, abs(nv - defn[i])); defn[i] = nv
        mo = sum(off) / max(1, k)
        md = sum(defn) / max(1, k)
        for i in range(k):
            off[i] -= mo; defn[i] -= md
        if h_obs:
            hn = 8.0 * 1.2 + sum(w * ((yh - off[hi] - defn[ai]) - (ya - off[ai] - defn[hi])) for hi, ai, yh, ya, w in h_obs)
            h_shift = max(0.5, min(2.0, hn / h_den))
        if max_d < 1e-5:
            break

    return (
        {team_ids[i]: round(league_ppg + off[i], 2) for i in range(k)},
        {team_ids[i]: round(league_ppg + defn[i], 2) for i in range(k)},
        round(league_ppg, 2),
    )


def run_walk_forward_backtest(games: list[dict], team_ids: list[str]) -> dict:
    ordered = sorted(games, key=lambda g: (g["date_iso"], g["espn_id"]))
    if len(ordered) < 220:
        return {"games": 0, "accuracy": None, "brier": None, "marginMae": None, "marginScale": 1.0, "empSigmaMargin": 13.8, "empSigmaTotal": 14.2}

    by_date = defaultdict(list)
    for g in ordered:
        by_date[g["date_iso"]].append(g)
    dates = sorted(by_date.keys())

    history: list[dict] = []
    cached = None
    cached_hca = 2.4
    last_fit = -99
    preds: list[tuple[float, float]] = []

    for di, d_iso in enumerate(dates):
        day_g = by_date[d_iso]
        if len(history) >= 200:
            if cached is None or (di - last_fit) >= 4:
                ref_d = dt.date.fromisoformat(d_iso) - dt.timedelta(days=1)
                cached, cached_hca = fit_sos_margin_ridge(history, team_ids, ref_d, iters=80)
                last_fit = di
            for g in day_g:
                hc = 0.0 if g.get("neutral") else cached_hca
                pm = cached.get(g["home_id"], 0.0) - cached.get(g["away_id"], 0.0) + hc
                preds.append((pm, float(g["margin"])))
        history.extend(day_g)

    if len(preds) < 80:
        return {"games": 0, "accuracy": None, "brier": None, "marginMae": None, "marginScale": 1.0, "empSigmaMargin": 13.8, "empSigmaTotal": 14.2}

    num = sum(p * y for p, y in preds)
    den = sum(p * p for p, _ in preds)
    margin_scale = round(max(0.85, min(1.30, (num / den) if den > 1e-6 else 1.0)), 3)

    n_eval = len(preds)
    sq_m = sum((y - (p * margin_scale)) ** 2 for p, y in preds)
    mae = sum(abs(y - (p * margin_scale)) for p, y in preds) / n_eval
    emp_sig = round(max(11.5, min(16.5, math.sqrt(sq_m / n_eval))), 2)

    sq_err = 0.0
    correct = 0
    for p, y in preds:
        ph = max(0.02, min(0.98, norm_cdf((p * margin_scale) / emp_sig)))
        yb = 1.0 if y > 0 else 0.0
        sq_err += (ph - yb) ** 2
        if (ph >= 0.5 and yb == 1.0) or (ph < 0.5 and yb == 0.0):
            correct += 1

    totals = [g["home_score"] + g["away_score"] for g in ordered]
    mean_t = sum(totals) / len(totals)
    tot_var = sum((t - mean_t) ** 2 for t in totals) / max(1, len(totals) - 1)
    emp_sig_t = round(max(12.0, min(17.5, math.sqrt(tot_var) * 0.85)), 2)

    return {
        "games": n_eval,
        "accuracy": round(correct / n_eval, 4),
        "brier": round(sq_err / n_eval, 4),
        "marginMae": round(mae, 2),
        "marginScale": margin_scale,
        "empSigmaMargin": emp_sig,
        "empSigmaTotal": emp_sig_t,
    }


def fetch_season_games(today: dt.date) -> tuple[list[dict], dict[str, dict]]:
    """Pulls EVERY date from Aug 22 through yesterday (captures Week 0, MACtion, Thu/Fri, Sat, Bowls, CFP)."""
    season_start_year = today.year if today.month >= 7 else today.year - 1
    start_date = dt.date(season_start_year, 8, 22)
    end_date = today - dt.timedelta(days=1)
    if end_date < start_date:
        return [], {}

    dates: list[dt.date] = []
    cur = start_date
    while cur <= end_date:
        dates.append(cur)
        cur += dt.timedelta(days=1)

    def fetch_day(d: dt.date):
        ymd = d.strftime("%Y%m%d")
        j = fetch_json(f"{ESPN_CFB}/scoreboard?dates={ymd}&groups=80&limit=200")
        if not j or not isinstance(j.get("events"), list):
            return [], {}
        out = []
        tmeta = {}
        for ev in j["events"]:
            comp = (ev.get("competitions") or [None])[0]
            if not comp:
                continue
            if str(comp.get("status", {}).get("type", {}).get("state", "")).lower() != "post":
                continue
            comps = comp.get("competitors") or []
            away_c = next((c for c in comps if c.get("homeAway") == "away"), None)
            home_c = next((c for c in comps if c.get("homeAway") == "home"), None)
            if not away_c or not home_c:
                continue
            try:
                a_s = int(float(away_c.get("score")))
                h_s = int(float(home_c.get("score")))
            except Exception:
                continue
            a_tm = away_c.get("team") or {}
            h_tm = home_c.get("team") or {}
            a_id = str(a_tm.get("id") or "")
            h_id = str(h_tm.get("id") or "")
            if not a_id or not h_id:
                continue
            for tid, tm in ((a_id, a_tm), (h_id, h_tm)):
                tmeta[tid] = {
                    "id": tid,
                    "name": str(tm.get("displayName") or tm.get("name") or ""),
                    "abbr": str(tm.get("abbreviation") or "").upper(),
                }
            out.append({
                "espn_id": str(ev.get("id", "")),
                "date_iso": parse_chi_date(str(ev.get("date") or comp.get("date") or ""), d).isoformat(),
                "date_obj": parse_chi_date(str(ev.get("date") or comp.get("date") or ""), d),
                "away_id": a_id,
                "home_id": h_id,
                "away_score": a_s,
                "home_score": h_s,
                "margin": h_s - a_s,
                "total": h_s + a_s,
                "neutral": bool(comp.get("neutralSite", False)),
            })
        return out, tmeta

    games = []
    tmeta: dict[str, dict] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
        for dg, dm in ex.map(fetch_day, dates):
            games.extend(dg)
            tmeta.update(dm)

    seen = {g["espn_id"]: g for g in games}
    return sorted(seen.values(), key=lambda x: (x["date_iso"], x["espn_id"])), tmeta


def main() -> int:
    now_utc = dt.datetime.now(dt.timezone.utc)
    today_cst = get_chi_today()
    print(f"[CFB Brain] Building Full-Season FBS SOS Quant Brain for {today_cst.isoformat()}")

    all_games, tmeta = fetch_season_games(today_cst)
    fbs_ids = fetch_official_fbs_ids()
    if 125 <= len(fbs_ids) <= 145:
        games = [g for g in all_games if g["home_id"] in fbs_ids and g["away_id"] in fbs_ids]
        print(f"[CFB Brain] Filtered strictly to FBS-vs-FBS: {len(games)}/{len(all_games)} games across {len(fbs_ids)} official FBS teams.")
    else:
        gp_cnt = defaultdict(int)
        for g in all_games:
            gp_cnt[g["home_id"]] += 1
            gp_cnt[g["away_id"]] += 1
        max_gp = max(gp_cnt.values()) if gp_cnt else 0
        min_fbs_gp = min(5, max(2, int(max_gp * 0.4)))
        fbs_fb = {tid for tid, c in gp_cnt.items() if c >= min_fbs_gp}
        games = [g for g in all_games if g["home_id"] in fbs_fb and g["away_id"] in fbs_fb]
        print(f"[CFB Brain] Schedule-verified FBS-vs-FBS filter (>={min_fbs_gp}g): {len(games)}/{len(all_games)} games across {len(fbs_fb)} FBS teams.")

    if len(games) < 80:
        print("[CFB Brain] Not enough FBS-vs-FBS games yet; keeping existing brain file.", file=sys.stderr)
        return 0

    team_ids = sorted({g["home_id"] for g in games} | {g["away_id"] for g in games})
    ref_date = today_cst - dt.timedelta(days=1)

    sos_raw, hca_raw = fit_sos_margin_ridge(games, team_ids, ref_date)
    sos_off, sos_def, league_ppg = fit_sos_off_def_ridge(games, team_ids, ref_date)
    backtest = run_walk_forward_backtest(games, team_ids)
    m_scale = float(backtest.get("marginScale") or 1.0)
    emp_hca = round(max(1.2, min(3.8, hca_raw * m_scale)), 2)

    by_team = defaultdict(list)
    for g in games:
        h_ab = tmeta.get(g["home_id"], {}).get("abbr", "")
        a_ab = tmeta.get(g["away_id"], {}).get("abbr", "")
        by_team[g["home_id"]].append({
            "date_obj": g["date_obj"], "d": g["date_iso"][5:], "o": a_ab,
            "h": 2 if g.get("neutral") else 1, "pf": g["home_score"], "pa": g["away_score"], "m": g["margin"]
        })
        by_team[g["away_id"]].append({
            "date_obj": g["date_obj"], "d": g["date_iso"][5:], "o": h_ab,
            "h": 2 if g.get("neutral") else 0, "pf": g["away_score"], "pa": g["home_score"], "m": -g["margin"]
        })

    teams_out = {}
    for tid in team_ids:
        tg = sorted(by_team[tid], key=lambda x: x["date_obj"])
        if len(tg) < 4:
            continue
        l6 = tg[-6:]
        l10 = tg[-10:]
        meta = tmeta.get(tid, {})
        teams_out[tid] = {
            "id": tid,
            "name": meta.get("name", ""),
            "abbr": meta.get("abbr", ""),
            "gp": len(tg),
            "sosNet": round(sos_raw.get(tid, 0.0) * m_scale, 2),
            "sosOff": sos_off.get(tid, league_ppg),
            "sosDef": sos_def.get(tid, league_ppg),
            "l6Pct": round(sum(1 for x in l6 if x["m"] > 0) / len(l6), 3),
            "last10": [{"d": x["d"], "o": x["o"], "h": x["h"], "pf": x["pf"], "pa": x["pa"]} for x in l10],
        }

    payload = {
        "version": "4.7.0",
        "sport": "CFB",
        "generatedAt": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "dateIso": today_cst.isoformat(),
        "gamesAnalyzed": len(games),
        "leaguePpg": league_ppg,
        "marginScale": m_scale,
        "empHca": emp_hca,
        "empSigmaMargin": backtest["empSigmaMargin"],
        "empSigmaTotal": backtest["empSigmaTotal"],
        "backtest": backtest,
        "teamCount": len(teams_out),
        "playerCount": 0,
        "teams": teams_out,
    }

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    print(
        f"[CFB Brain] Saved {OUT_PATH} ({OUT_PATH.stat().st_size} bytes) | "
        f"Teams={len(teams_out)} | scale={m_scale} | HCA={emp_hca} | "
        f"Backtest ({backtest['games']}g): Acc={backtest['accuracy']} Brier={backtest['brier']} MAE={backtest['marginMae']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
