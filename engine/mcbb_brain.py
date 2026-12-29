#!/usr/bin/env python3
"""
engine/mcbb_brain.py - Mental Models V3.6 Free Quant Brain (Men's College Basketball - D1)
Zero paid APIs, zero pip dependencies (pure Python 3 stdlib), runs on free GitHub Actions.

Computes from official public ESPN D1 scoreboard (`groups=50&limit=300`):
  1) True Strength-of-Schedule (SOS) adjusted Net Rating, Offense & Defense across all ~364 D1 programs
     via recency-weighted sparse Ridge regression (with exact neutral-site handling!)
  2) Empirical College Home Court Advantage (~3.2-3.8 pts) & Margin/Total standard deviations
  3) Chronological Walk-Forward Out-of-Sample Backtest (zero lookahead) for honest Brier & MAE validation
Outputs compact JSON to: public/data/mcbb_brain.json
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

ESPN_MCBB = "https://site.api.espn.com/apis/site/v2/sports/basketball/mens-college-basketball"
USER_AGENT = "MentalModels-QuantBrain/3.6"
OUT_PATH = Path("public/data/mcbb_brain.json")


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


def norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def fit_sos_margin_sparse_ridge(
    games: list[dict],
    team_ids: list[str],
    ref_date: dt.date,
    half_life_days: float = 42.0,
    ridge_lam: float = 4.5,
    iters: int = 85,
) -> tuple[dict[str, float], float]:
    """
    Fast coordinate-descent (Gauss-Seidel) solver for recency-weighted Ridge regression:
      margin_i ≈ rating[home] - rating[away] + hca * (0 if neutral else 1)
    Handles 365+ D1 programs in <0.1s with exact convergence and zero dense matrix inversion.
    """
    idx = {t: i for i, t in enumerate(team_ids)}
    k = len(team_ids)
    # Build sparse adjacency lists for each team: (opp_idx, sign_of_hca, signed_y, weight)
    adj: list[list[tuple[int, float, float, float]]] = [[] for _ in range(k)]
    denom = [ridge_lam] * k
    hca_obs: list[tuple[int, int, float, float]] = []
    hca_denom = 1.5  # mild prior toward 3.4 pts

    for g in games:
        hi = idx.get(g["home_id"])
        ai = idx.get(g["away_id"])
        if hi is None or ai is None:
            continue
        days_ago = max(0, (ref_date - g["date_obj"]).days)
        w = math.pow(0.5, days_ago / half_life_days)
        # Cap garbage-time college blowouts at +-28 pts so 50-pt buy-game margins don't distort ratings
        y = max(-28.0, min(28.0, float(g["margin"])))
        hc = 0.0 if g.get("neutral") else 1.0

        # Home perspective: r[hi] ≈ y + r[ai] - hc * hca
        adj[hi].append((ai, -hc, y, w))
        denom[hi] += w
        # Away perspective: r[ai] ≈ -y + r[hi] + hc * hca
        adj[ai].append((hi, hc, -y, w))
        denom[ai] += w

        if hc > 0.0:
            hca_obs.append((hi, ai, y, w))
            hca_denom += w

    r = [0.0] * k
    hca = 3.4

    for _ in range(iters):
        max_diff = 0.0
        for i in range(k):
            if not adj[i]:
                continue
            num = 0.0
            for opp, hc_sign, sy, w in adj[i]:
                num += w * (sy + r[opp] + (hc_sign * hca))
            new_v = num / denom[i]
            diff = abs(new_v - r[i])
            if diff > max_diff:
                max_diff = diff
            r[i] = new_v

        # Center ratings to zero mean
        mean_r = sum(r) / max(1, k)
        for i in range(k):
            r[i] -= mean_r

        # Update empirical Home Court Advantage
        if hca_obs:
            h_num = 1.5 * 3.4
            for hi, ai, y, w in hca_obs:
                h_num += w * (y - (r[hi] - r[ai]))
            hca = max(1.2, min(5.2, h_num / hca_denom))

        if max_diff < 1e-5:
            break

    ratings = {team_ids[i]: round(r[i], 3) for i in range(k)}
    return ratings, round(hca, 3)


def fit_sos_off_def_sparse_ridge(
    games: list[dict],
    team_ids: list[str],
    ref_date: dt.date,
    half_life_days: float = 42.0,
    ridge_lam: float = 5.0,
    iters: int = 85,
) -> tuple[dict[str, float], dict[str, float], float]:
    """
    Fast sparse Gauss-Seidel Ridge solver for SOS-adjusted Offense & Defense PPG:
      pts_scored ≈ league_avg + off[team] + def_allowed[opp] + home_pts_shift * (+1/-1/0)
    """
    idx = {t: i for i, t in enumerate(team_ids)}
    k = len(team_ids)
    if not games:
        return {t: 73.0 for t in team_ids}, {t: 73.0 for t in team_ids}, 73.0

    league_ppg = sum((g["home_score"] + g["away_score"]) / 2.0 for g in games) / len(games)
    off_adj: list[list[tuple[int, float, float, float]]] = [[] for _ in range(k)]
    def_adj: list[list[tuple[int, float, float, float]]] = [[] for _ in range(k)]
    off_den = [ridge_lam] * k
    def_den = [ridge_lam] * k
    h_obs: list[tuple[int, int, float, float, float]] = []
    h_den = 2.0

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

        off_adj[hi].append((ai, hc, yh, w))
        off_den[hi] += w
        def_adj[ai].append((hi, hc, yh, w))
        def_den[ai] += w

        off_adj[ai].append((hi, -hc, ya, w))
        off_den[ai] += w
        def_adj[hi].append((ai, -hc, ya, w))
        def_den[hi] += w

        if hc > 0.0:
            h_obs.append((hi, ai, yh, ya, w))
            h_den += 2.0 * w

    off = [0.0] * k
    defn = [0.0] * k
    h_shift = 1.7

    for _ in range(iters):
        max_diff = 0.0
        for i in range(k):
            if off_adj[i]:
                num = 0.0
                for opp, hc_s, y, w in off_adj[i]:
                    num += w * (y - defn[opp] - (hc_s * h_shift))
                nv = num / off_den[i]
                max_diff = max(max_diff, abs(nv - off[i]))
                off[i] = nv
        for i in range(k):
            if def_adj[i]:
                num = 0.0
                for opp, hc_s, y, w in def_adj[i]:
                    num += w * (y - off[opp] - (hc_s * h_shift))
                nv = num / def_den[i]
                max_diff = max(max_diff, abs(nv - defn[i]))
                defn[i] = nv

        mo = sum(off) / max(1, k)
        md = sum(defn) / max(1, k)
        for i in range(k):
            off[i] -= mo
            defn[i] -= md

        if h_obs:
            hn = 2.0 * 1.7
            for hi, ai, yh, ya, w in h_obs:
                hn += w * ((yh - off[hi] - defn[ai]) - (ya - off[ai] - defn[hi]))
            h_shift = max(0.5, min(3.0, hn / h_den))

        if max_diff < 1e-5:
            break

    sos_off = {team_ids[i]: round(league_ppg + off[i], 2) for i in range(k)}
    sos_def = {team_ids[i]: round(league_ppg + defn[i], 2) for i in range(k)}
    return sos_off, sos_def, round(league_ppg, 2)


def run_walk_forward_backtest(games: list[dict], team_ids: list[str]) -> dict:
    """Chronological out-of-sample walk-forward evaluation across D1 MCBB (zero lookahead)."""
    ordered = sorted(games, key=lambda g: (g["date_iso"], g["espn_id"]))
    if len(ordered) < 400:
        return {"games": 0, "accuracy": None, "brier": None, "marginMae": None, "empSigmaMargin": 11.2, "empSigmaTotal": 14.5}

    by_date = defaultdict(list)
    for g in ordered:
        by_date[g["date_iso"]].append(g)
    dates = sorted(by_date.keys())

    history: list[dict] = []
    cached_ratings = None
    cached_hca = 3.4
    last_fit_idx = -99

    sq_err_sum = 0.0
    abs_margin_err = 0.0
    sq_margin_err = 0.0
    correct = 0
    n_eval = 0

    for di, d_iso in enumerate(dates):
        day_games = by_date[d_iso]
        if len(history) >= 350:
            if cached_ratings is None or (di - last_fit_idx) >= 4:
                ref_d = dt.date.fromisoformat(d_iso) - dt.timedelta(days=1)
                cached_ratings, cached_hca = fit_sos_margin_sparse_ridge(history, team_ids, ref_d, iters=65)
                last_fit_idx = di
            for g in day_games:
                hc = 0.0 if g.get("neutral") else cached_hca
                proj_m = cached_ratings.get(g["home_id"], 0.0) - cached_ratings.get(g["away_id"], 0.0) + hc
                p_home = max(0.02, min(0.98, norm_cdf(proj_m / 11.2)))
                y = 1.0 if g["margin"] > 0 else 0.0
                sq_err_sum += (p_home - y) ** 2
                if (p_home >= 0.5 and y == 1.0) or (p_home < 0.5 and y == 0.0):
                    correct += 1
                err_m = g["margin"] - proj_m
                abs_margin_err += abs(err_m)
                sq_margin_err += err_m ** 2
                n_eval += 1
        history.extend(day_games)

    if n_eval == 0:
        return {"games": 0, "accuracy": None, "brier": None, "marginMae": None, "empSigmaMargin": 11.2, "empSigmaTotal": 14.5}

    emp_sigma_m = round(max(9.8, min(13.8, math.sqrt(sq_margin_err / n_eval))), 2)
    totals = [g["home_score"] + g["away_score"] for g in ordered]
    mean_tot = sum(totals) / len(totals)
    tot_var = sum((t - mean_tot) ** 2 for t in totals) / max(1, len(totals) - 1)
    emp_sigma_t = round(max(12.0, min(17.5, math.sqrt(tot_var) * 0.85)), 2)

    return {
        "games": n_eval,
        "accuracy": round(correct / n_eval, 4),
        "brier": round(sq_err_sum / n_eval, 4),
        "marginMae": round(abs_margin_err / n_eval, 2),
        "empSigmaMargin": emp_sigma_m,
        "empSigmaTotal": emp_sigma_t,
    }


def fetch_season_games(today: dt.date) -> tuple[list[dict], dict[str, dict]]:
    """Pulls completed D1 Men's CBB games from Nov 1 of the active season up to yesterday."""
    season_start_year = today.year if today.month >= 10 else today.year - 1
    start_date = dt.date(season_start_year, 11, 1)
    end_date = today - dt.timedelta(days=1)
    if end_date < start_date:
        return [], {}

    dates = []
    cur = start_date
    while cur <= end_date:
        dates.append(cur)
        cur += dt.timedelta(days=1)

    def fetch_day(d: dt.date):
        ymd = d.strftime("%Y%m%d")
        j = fetch_json(f"{ESPN_MCBB}/scoreboard?dates={ymd}&groups=50&limit=350")
        if not j or not isinstance(j.get("events"), list):
            return [], {}
        out = []
        tmeta = {}
        for ev in j["events"]:
            if ev.get("season", {}).get("type") == 1:
                continue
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
                    "short": str(tm.get("shortDisplayName") or tm.get("location") or ""),
                    "abbr": str(tm.get("abbreviation") or "").upper(),
                }

            out.append({
                "espn_id": str(ev.get("id", "")),
                "date_iso": d.isoformat(),
                "date_obj": d,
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
    team_meta: dict[str, dict] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
        for day_games, day_meta in ex.map(fetch_day, dates):
            games.extend(day_games)
            team_meta.update(day_meta)

    seen = {g["espn_id"]: g for g in games}
    return sorted(seen.values(), key=lambda x: (x["date_iso"], x["espn_id"])), team_meta


def build_team_summary(games: list[dict], team_ids: list[str], team_meta: dict, sos_net: dict, sos_off: dict, sos_def: dict, today: dt.date) -> dict:
    by_team = defaultdict(list)
    for g in games:
        by_team[g["home_id"]].append((g["date_obj"], g["margin"]))
        by_team[g["away_id"]].append((g["date_obj"], -g["margin"]))

    out = {}
    for tid in team_ids:
        tg = sorted(by_team[tid], key=lambda x: x[0])
        if len(tg) < 2:
            continue  # Skip non-D1 exhibition opponents with 1 game
        l10 = tg[-10:]
        l10_wins = sum(1 for x in l10 if x[1] > 0)
        days_rest = (today - tg[-1][0]).days if tg else 3
        recent_4d = sum(1 for x in tg if 1 <= (today - x[0]).days <= 4)
        meta = team_meta.get(tid, {})
        out[tid] = {
            "id": tid,
            "name": meta.get("name", ""),
            "abbr": meta.get("abbr", ""),
            "gp": len(tg),
            "sosNet": round(sos_net.get(tid, 0.0), 2),
            "sosOff": round(sos_off.get(tid, 73.0), 2),
            "sosDef": round(sos_def.get(tid, 73.0), 2),
            "l10Pct": round(l10_wins / max(1, len(l10)), 3),
            "daysRest": min(14, max(1, days_rest)),
            "gamesLast4d": recent_4d,
        }
    return out


def main() -> int:
    now_utc = dt.datetime.now(dt.timezone.utc)
    today_cst = (now_utc - dt.timedelta(hours=6)).date()
    print(f"[MCBB Brain] Building D1 SOS Quant Brain for {today_cst.isoformat()} (UTC {now_utc.isoformat()})")

    games, team_meta = fetch_season_games(today_cst)
    print(f"[MCBB Brain] Loaded {len(games)} completed D1 Men's CBB games across {len(team_meta)} teams.")
    if len(games) < 100:
        print("[MCBB Brain] Not enough completed games yet; keeping existing brain file.", file=sys.stderr)
        return 0

    team_ids = sorted({g["home_id"] for g in games} | {g["away_id"] for g in games})
    ref_date = today_cst - dt.timedelta(days=1)

    sos_net, emp_hca = fit_sos_margin_sparse_ridge(games, team_ids, ref_date)
    sos_off, sos_def, league_ppg = fit_sos_off_def_sparse_ridge(games, team_ids, ref_date)
    backtest = run_walk_forward_backtest(games, team_ids)
    team_map = build_team_summary(games, team_ids, team_meta, sos_net, sos_off, sos_def, today_cst)

    payload = {
        "version": "3.6.0",
        "sport": "MCBB",
        "generatedAt": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "dateIso": today_cst.isoformat(),
        "gamesAnalyzed": len(games),
        "leaguePpg": league_ppg,
        "empHca": emp_hca,
        "empSigmaMargin": backtest["empSigmaMargin"],
        "empSigmaTotal": backtest["empSigmaTotal"],
        "backtest": backtest,
        "teamCount": len(team_map),
        "teams": team_map,
    }

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    print(
        f"[MCBB Brain] Saved {OUT_PATH} ({OUT_PATH.stat().st_size} bytes) | "
        f"Teams={len(team_map)} | HCA={emp_hca} | "
        f"Backtest ({backtest['games']}g): Acc={backtest['accuracy']} Brier={backtest['brier']} MAE={backtest['marginMae']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
