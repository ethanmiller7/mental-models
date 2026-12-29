#!/usr/bin/env python3
"""
engine/nba_brain.py - Mental Models V3.4 Free Quant Brain (NBA)
Zero paid APIs, zero pip dependencies (pure Python 3 stdlib), runs on free GitHub Actions.

Computes from official public ESPN endpoints:
  1) True Strength-of-Schedule (SOS) adjusted Offense, Defense & Net Rating via recency-weighted Ridge regression
  2) Empirical Home Court Advantage & Margin/Total standard deviations
  3) Chronological Walk-Forward Out-of-Sample Backtest (zero lookahead) for honest Brier & MAE validation
  4) Rolling Recent Player Minutes, Per-Minute Rates, Empirical Variance & Games-Played tracking from real boxscores
Outputs compact JSON to: public/data/nba_brain.json
"""

from __future__ import annotations

import concurrent.futures
import datetime as dt
import json
import math
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from collections import defaultdict
from pathlib import Path

ESPN_NBA = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
USER_AGENT = "MentalModels-QuantBrain/3.5"
OUT_PATH = Path("public/data/nba_brain.json")

ABBR_ALIAS = {
    "GS": "GSW", "GSW": "GSW",
    "NO": "NOP", "NOP": "NOP",
    "NY": "NYK", "NYK": "NYK",
    "SA": "SAS", "SAS": "SAS",
    "UTAH": "UTA", "UTA": "UTA",
    "WSH": "WAS", "WAS": "WAS",
    "PHX": "PHX", "PHO": "PHX",
    "BKN": "BKN", "BRK": "BKN",
}


def canon_abbr(ab: str) -> str:
    s = str(ab or "").strip().upper()
    return ABBR_ALIAS.get(s, s)


def norm_name(s: str) -> str:
    s = unicodedata.normalize("NFD", str(s or ""))
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn").lower()
    s = s.replace("&", " and ")
    s = re.sub(r"\b(jr|sr|ii|iii|iv)\b", " ", s)
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return re.sub(r"\b([a-z])\s+([a-z])\b", r"\1\2", s)


def fetch_json(url: str, timeout: int = 12, retries: int = 2):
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


def solve_linear_system(A: list[list[float]], b: list[float]) -> list[float]:
    """Gaussian elimination with partial pivoting (fast and exact for <= 65x65 Ridge systems)."""
    n = len(b)
    M = [row[:] + [b[i]] for i, row in enumerate(A)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(M[r][col]))
        if abs(M[pivot][col]) < 1e-12:
            continue
        M[col], M[pivot] = M[pivot], M[col]
        div = M[col][col]
        for j in range(col, n + 1):
            M[col][j] /= div
        for r in range(n):
            if r == col:
                continue
            factor = M[r][col]
            if factor == 0.0:
                continue
            for j in range(col, n + 1):
                M[r][j] -= factor * M[col][j]
    return [M[i][n] for i in range(n)]


def fit_sos_margin_ridge(games: list[dict], teams: list[str], ref_date: dt.date, half_life_days: float = 35.0, ridge_lam: float = 5.5):
    """
    Solves recency-weighted Ridge regression:
      margin_i ≈ rating[home] - rating[away] + hca
    with sum-to-zero centering on team ratings.
    """
    idx = {t: i for i, t in enumerate(teams)}
    k = len(teams)
    dim = k + 1  # last column is Home Court Advantage (HCA)
    XtX = [[0.0] * dim for _ in range(dim)]
    Xty = [0.0] * dim

    for g in games:
        hi = idx.get(g["home"])
        ai = idx.get(g["away"])
        if hi is None or ai is None:
            continue
        days_ago = max(0, (ref_date - g["date_obj"]).days)
        w = math.pow(0.5, days_ago / half_life_days)
        # Cap extreme blowout garbage-time margins at +-24 for cleaner predictive signal
        y = max(-24.0, min(24.0, float(g["margin"])))

        # Sparse outer product for row with +1 at hi, -1 at ai, +1 at HCA
        XtX[hi][hi] += w
        XtX[ai][ai] += w
        XtX[hi][ai] -= w
        XtX[ai][hi] -= w
        XtX[hi][k] += w
        XtX[k][hi] += w
        XtX[ai][k] -= w
        XtX[k][ai] -= w
        XtX[k][k] += w

        Xty[hi] += w * y
        Xty[ai] -= w * y
        Xty[k] += w * y

    # L2 Ridge penalty on team ratings + mild prior on HCA toward 2.2
    for i in range(k):
        XtX[i][i] += ridge_lam
    XtX[k][k] += 1.0
    Xty[k] += 1.0 * 2.2

    beta = solve_linear_system(XtX, Xty)
    raw_ratings = beta[:k]
    mean_r = sum(raw_ratings) / max(1, k)
    ratings = {teams[i]: round(raw_ratings[i] - mean_r, 3) for i in range(k)}
    hca = round(max(1.0, min(3.8, beta[k])), 3)
    return ratings, hca


def fit_sos_off_def_ridge(games: list[dict], teams: list[str], ref_date: dt.date, half_life_days: float = 35.0, ridge_lam: float = 6.0):
    """
    Solves recency-weighted Ridge regression for team Offense & Defense relative to league average PPG:
      team_pts ≈ league_avg + off[team] + def_allowed[opp] + (home_pts_boost if home else -home_pts_boost)
    """
    idx = {t: i for i, t in enumerate(teams)}
    k = len(teams)
    if not games:
        return {t: 113.5 for t in teams}, {t: 113.5 for t in teams}, 113.5

    league_ppg = sum((g["home_score"] + g["away_score"]) / 2.0 for g in games) / len(games)
    dim = (2 * k) + 1  # [0..k-1]=off, [k..2k-1]=def_allowed, [2k]=home_scoring_shift
    XtX = [[0.0] * dim for _ in range(dim)]
    Xty = [0.0] * dim

    def add_obs(off_i: int, def_i: int, is_home: float, pts: float, w: float):
        y = pts - league_ppg
        d_col = k + def_i
        h_col = 2 * k
        entries = [(off_i, 1.0), (d_col, 1.0), (h_col, is_home)]
        for c1, v1 in entries:
            Xty[c1] += w * v1 * y
            for c2, v2 in entries:
                XtX[c1][c2] += w * v1 * v2

    for g in games:
        hi = idx.get(g["home"])
        ai = idx.get(g["away"])
        if hi is None or ai is None:
            continue
        days_ago = max(0, (ref_date - g["date_obj"]).days)
        w = math.pow(0.5, days_ago / half_life_days)
        add_obs(hi, ai, 1.0, float(g["home_score"]), w)
        add_obs(ai, hi, -1.0, float(g["away_score"]), w)

    for i in range(2 * k):
        XtX[i][i] += ridge_lam
    XtX[2 * k][2 * k] += 2.0

    beta = solve_linear_system(XtX, Xty)
    off_raw = beta[:k]
    def_raw = beta[k:2 * k]
    mean_off = sum(off_raw) / max(1, k)
    mean_def = sum(def_raw) / max(1, k)

    sos_off = {teams[i]: round(league_ppg + (off_raw[i] - mean_off), 2) for i in range(k)}
    sos_def = {teams[i]: round(league_ppg + (def_raw[i] - mean_def), 2) for i in range(k)}
    return sos_off, sos_def, round(league_ppg, 2)


def run_walk_forward_backtest(games: list[dict], teams: list[str]) -> dict:
    """
    Chronological out-of-sample walk-forward evaluation:
    Refits SOS Ridge model strictly on PRIOR games every 5 calendar days (zero lookahead!).
    """
    ordered = sorted(games, key=lambda g: (g["date_iso"], g["espn_id"]))
    if len(ordered) < 90:
        return {"games": 0, "accuracy": None, "brier": None, "marginMae": None, "empSigmaMargin": 12.2, "empSigmaTotal": 14.8}

    by_date = defaultdict(list)
    for g in ordered:
        by_date[g["date_iso"]].append(g)
    dates = sorted(by_date.keys())

    history: list[dict] = []
    cached_ratings = None
    cached_hca = 2.2
    last_fit_idx = -99

    sq_err_sum = 0.0
    abs_margin_err = 0.0
    sq_margin_err = 0.0
    sq_total_err = 0.0
    correct = 0
    n_eval = 0

    for di, d_iso in enumerate(dates):
        day_games = by_date[d_iso]
        if len(history) >= 75:
            if cached_ratings is None or (di - last_fit_idx) >= 4:
                ref_d = dt.date.fromisoformat(d_iso) - dt.timedelta(days=1)
                cached_ratings, cached_hca = fit_sos_margin_ridge(history, teams, ref_d)
                last_fit_idx = di
            for g in day_games:
                proj_m = cached_ratings.get(g["home"], 0.0) - cached_ratings.get(g["away"], 0.0) + cached_hca
                p_home = max(0.03, min(0.97, norm_cdf(proj_m / 12.2)))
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
        return {"games": 0, "accuracy": None, "brier": None, "marginMae": None, "empSigmaMargin": 12.2, "empSigmaTotal": 14.8}

    emp_sigma_m = round(max(10.5, min(14.5, math.sqrt(sq_margin_err / n_eval))), 2)
    totals = [g["home_score"] + g["away_score"] for g in ordered]
    mean_tot = sum(totals) / len(totals)
    tot_var = sum((t - mean_tot) ** 2 for t in totals) / max(1, len(totals) - 1)
    emp_sigma_t = round(max(12.5, min(18.0, math.sqrt(tot_var) * 0.86)), 2)

    return {
        "games": n_eval,
        "accuracy": round(correct / n_eval, 4),
        "brier": round(sq_err_sum / n_eval, 4),
        "marginMae": round(abs_margin_err / n_eval, 2),
        "empSigmaMargin": emp_sigma_m,
        "empSigmaTotal": emp_sigma_t,
    }


def fetch_season_games(today: dt.date) -> list[dict]:
    """Pulls completed NBA regular-season games from October of the active season up to yesterday."""
    season_start_year = today.year if today.month >= 10 else today.year - 1
    start_date = dt.date(season_start_year, 10, 18)
    end_date = today - dt.timedelta(days=1)
    if end_date < start_date:
        return []

    dates = []
    cur = start_date
    while cur <= end_date:
        dates.append(cur)
        cur += dt.timedelta(days=1)

    def fetch_day(d: dt.date) -> list[dict]:
        ymd = d.strftime("%Y%m%d")
        j = fetch_json(f"{ESPN_NBA}/scoreboard?dates={ymd}")
        if not j or not isinstance(j.get("events"), list):
            return []
        out = []
        for ev in j["events"]:
            # Skip preseason (season.type == 1)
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
            away_ab = canon_abbr(away_c.get("team", {}).get("abbreviation", ""))
            home_ab = canon_abbr(home_c.get("team", {}).get("abbreviation", ""))
            if not away_ab or not home_ab:
                continue
            out.append({
                "espn_id": str(ev.get("id", "")),
                "date_iso": d.isoformat(),
                "date_obj": d,
                "away": away_ab,
                "home": home_ab,
                "away_score": a_s,
                "home_score": h_s,
                "margin": h_s - a_s,
                "total": h_s + a_s,
            })
        return out

    games = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        for res in ex.map(fetch_day, dates):
            games.extend(res)

    # Deduplicate by espn_id
    seen = {}
    for g in games:
        seen[g["espn_id"]] = g
    return sorted(seen.values(), key=lambda x: (x["date_iso"], x["espn_id"]))


def parse_minutes(raw) -> float:
    if raw is None:
        return 0.0
    s = str(raw).strip()
    if not s or s in ("--", "DNP"):
        return 0.0
    if ":" in s:
        parts = s.split(":")
        try:
            return float(parts[0]) + (float(parts[1]) / 60.0)
        except Exception:
            return 0.0
    try:
        return float(s)
    except Exception:
        return 0.0


def fetch_recent_player_profiles(games: list[dict], max_games: int = 260) -> tuple[dict, dict]:
    """
    Fetches official ESPN boxscores across the last ~260 completed NBA games (~16-18 games/team)
    and blends 65% full-window baseline + 35% mild recency form (prevents 2-3 game streaks
    from creating fake prop edges), while tracking last-10-day team games for long-term IR detection.
    """
    recent_games = games[-max_games:]
    ir_window_ids = {g["espn_id"] for g in games[-110:]}
    team_recent_games = defaultdict(int)
    for g in games[-110:]:
        team_recent_games[g["home"]] += 1
        team_recent_games[g["away"]] += 1

    def fetch_box(g: dict):
        j = fetch_json(f"{ESPN_NBA}/summary?event={g['espn_id']}", timeout=12, retries=1)
        if not j:
            return []
        rows = []
        for tm in (j.get("boxscore", {}).get("players") or []):
            t_ab = canon_abbr(tm.get("team", {}).get("abbreviation", ""))
            for grp in (tm.get("statistics") or []):
                labels = [str(x).upper() for x in (grp.get("labels") or grp.get("names") or [])]
                i_min = labels.index("MIN") if "MIN" in labels else -1
                i_pts = labels.index("PTS") if "PTS" in labels else -1
                i_reb = labels.index("REB") if "REB" in labels else -1
                i_ast = labels.index("AST") if "AST" in labels else -1
                i_3pt = next((i for i, x in enumerate(labels) if x in ("3PT", "3PM")), -1)
                for ath_row in (grp.get("athletes") or []):
                    ath = ath_row.get("athlete") or {}
                    nm = str(ath.get("displayName") or ath.get("shortName") or "").strip()
                    if not nm:
                        continue
                    st = ath_row.get("stats") or []
                    if ath_row.get("didNotPlay") or not st:
                        continue
                    mins = parse_minutes(st[i_min]) if (i_min >= 0 and i_min < len(st)) else 0.0
                    if mins < 3.0:
                        continue
                    try:
                        pts = float(st[i_pts]) if (i_pts >= 0 and i_pts < len(st)) else 0.0
                        reb = float(st[i_reb]) if (i_reb >= 0 and i_reb < len(st)) else 0.0
                        ast = float(st[i_ast]) if (i_ast >= 0 and i_ast < len(st)) else 0.0
                        raw3 = str(st[i_3pt]) if (i_3pt >= 0 and i_3pt < len(st)) else "0"
                        tpm = float(raw3.split("-")[0]) if "-" in raw3 else float(raw3)
                    except Exception:
                        continue
                    rows.append({
                        "date_iso": g["date_iso"],
                        "in_ir_win": g["espn_id"] in ir_window_ids,
                        "name": nm,
                        "key": norm_name(nm),
                        "pos": str(ath.get("position", {}).get("abbreviation", "")),
                        "team": t_ab,
                        "min": mins,
                        "pts": pts,
                        "reb": reb,
                        "ast": ast,
                        "tpm": tpm,
                    })
        return rows

    logs_by_player = defaultdict(list)
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
        for res in ex.map(fetch_box, recent_games):
            for r in res:
                logs_by_player[r["key"]].append(r)

    profiles = {}
    for pk, logs in logs_by_player.items():
        logs.sort(key=lambda x: x["date_iso"])
        last = logs[-1]
        gp = len(logs)
        gp_ir = sum(1 for x in logs if x.get("in_ir_win"))
        team_gp = max(gp_ir, team_recent_games.get(last["team"], gp_ir))

        rec_w = [math.pow(0.92, gp - 1 - i) for i in range(gp)]
        rw_sum = sum(rec_w)

        def blended_avg(field: str) -> float:
            base = sum(x[field] for x in logs) / gp
            rec = sum(logs[i][field] * rec_w[i] for i in range(gp)) / rw_sum
            return (0.65 * base) + (0.35 * rec)

        def emp_std(field: str, mu: float) -> float:
            if gp < 4:
                return round(math.sqrt(max(1.0, mu * 1.4)), 2)
            v = sum((x[field] - mu) ** 2 for x in logs) / max(1, gp - 1)
            return round(math.sqrt(max(0.35, v)), 2)

        avg_min = blended_avg("min")
        avg_pts = blended_avg("pts")
        avg_reb = blended_avg("reb")
        avg_ast = blended_avg("ast")
        avg_tpm = blended_avg("tpm")

        if avg_min < 8.0 and avg_pts < 4.0:
            continue

        profiles[pk] = {
            "name": last["name"],
            "pos": last["pos"],
            "team": last["team"],
            "min": round(avg_min, 1),
            "pts": round(avg_pts, 2),
            "reb": round(avg_reb, 2),
            "ast": round(avg_ast, 2),
            "tpm": round(avg_tpm, 2),
            "ptsStd": emp_std("pts", avg_pts),
            "rebStd": emp_std("reb", avg_reb),
            "astStd": emp_std("ast", avg_ast),
            "gpTotal": gp,
            "gpRecent": gp_ir,
            "teamGpRecent": team_gp,
            "fullStats": True,
        }

    return profiles, dict(team_recent_games)


def build_team_summary(games: list[dict], teams: list[str], sos_net: dict, sos_off: dict, sos_def: dict, today: dt.date) -> dict:
    by_team = defaultdict(list)
    for g in games:
        by_team[g["home"]].append((g["date_obj"], g["margin"], g["home_score"], g["away_score"]))
        by_team[g["away"]].append((g["date_obj"], -g["margin"], g["away_score"], g["home_score"]))

    out = {}
    for t in teams:
        t_games = sorted(by_team[t], key=lambda x: x[0])
        l10 = t_games[-10:]
        l10_wins = sum(1 for x in l10 if x[1] > 0)
        l10_margin = sum(x[1] for x in l10) / max(1, len(l10))
        # Count games in last 4 days (schedule fatigue / 3-in-4 detection)
        recent_4d = sum(1 for x in t_games if 1 <= (today - x[0]).days <= 4)
        days_rest = (today - t_games[-1][0]).days if t_games else 2
        out[t] = {
            "gp": len(t_games),
            "sosNet": round(sos_net.get(t, 0.0), 2),
            "sosOff": round(sos_off.get(t, 113.5), 2),
            "sosDef": round(sos_def.get(t, 113.5), 2),
            "l10Pct": round(l10_wins / max(1, len(l10)), 3),
            "l10Margin": round(l10_margin, 2),
            "daysRest": min(7, max(1, days_rest)),
            "gamesLast4d": recent_4d,
        }
    return out


def main() -> int:
    # Use CST date so late-night runs align cleanly with US sports calendar
    now_utc = dt.datetime.now(dt.timezone.utc)
    today_cst = (now_utc - dt.timedelta(hours=6)).date()
    print(f"[NBA Brain] Building Quant Brain for {today_cst.isoformat()} (UTC {now_utc.isoformat()})")

    games = fetch_season_games(today_cst)
    print(f"[NBA Brain] Loaded {len(games)} completed regular-season NBA games.")
    if len(games) < 20:
        print("[NBA Brain] Not enough completed games yet; keeping existing brain file.", file=sys.stderr)
        return 0

    teams = sorted({g["home"] for g in games} | {g["away"] for g in games})
    ref_date = today_cst - dt.timedelta(days=1)

    sos_net, emp_hca = fit_sos_margin_ridge(games, teams, ref_date)
    sos_off, sos_def, league_ppg = fit_sos_off_def_ridge(games, teams, ref_date)
    backtest = run_walk_forward_backtest(games, teams)
    team_map = build_team_summary(games, teams, sos_net, sos_off, sos_def, today_cst)
    players, team_recent_gp = fetch_recent_player_profiles(games, max_games=260)

    payload = {
        "version": "3.5.0",
        "sport": "NBA",
        "generatedAt": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "dateIso": today_cst.isoformat(),
        "gamesAnalyzed": len(games),
        "leaguePpg": league_ppg,
        "empHca": emp_hca,
        "empSigmaMargin": backtest["empSigmaMargin"],
        "empSigmaTotal": backtest["empSigmaTotal"],
        "backtest": backtest,
        "teamCount": len(team_map),
        "playerCount": len(players),
        "teamRecentGp": team_recent_gp,
        "teams": team_map,
        "players": players,
    }

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    print(
        f"[NBA Brain] Saved {OUT_PATH} ({OUT_PATH.stat().st_size} bytes) | "
        f"Teams={len(team_map)} Players={len(players)} | "
        f"Backtest ({backtest['games']}g): Acc={backtest['accuracy']} Brier={backtest['brier']} MAE={backtest['marginMae']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
