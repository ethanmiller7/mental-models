#!/usr/bin/env python3
"""
engine/nhl_brain.py - Mental Models V3.7 Free Quant Brain (NHL)
Zero paid APIs, zero pip dependencies (pure Python 3 stdlib), runs on free GitHub Actions.

Computes from official public ESPN NHL endpoints:
  1) True Strength-of-Schedule (SOS) adjusted Offense (xGF), Defense (xGA) & Net Rating via recency-weighted Ridge
  2) Empirical NHL Home-Ice Goal Advantage & Bivariate Poisson Walk-Forward Out-of-Sample Backtest (zero lookahead!)
  3) Rolling 240-Game Skater Profiles (Goals, Assists, Points, SOG, TOI) blended 65% window + 35% recency
  4) Rolling Goalie Profiles (Saves/start, SV%, Bayesian-shrunk GSAA/game, Primary Starter vs Backup per team)
Outputs compact JSON to: public/data/nhl_brain.json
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

ESPN_NHL = "https://site.api.espn.com/apis/site/v2/sports/hockey/nhl"
USER_AGENT = "MentalModels-QuantBrain/3.7"
OUT_PATH = Path("public/data/nhl_brain.json")

ABBR_ALIAS = {
    "LA": "LAK", "LAK": "LAK",
    "NJ": "NJD", "NJD": "NJD",
    "SJ": "SJS", "SJS": "SJS",
    "TB": "TBL", "TBL": "TBL",
    "MON": "MTL", "MTL": "MTL",
    "CLB": "CBJ", "CBJ": "CBJ",
    "UTAH": "UTA", "UTA": "UTA",
    "WAS": "WSH", "WSH": "WSH",
    "VEG": "VGK", "VGK": "VGK",
    "CAL": "CGY", "CGY": "CGY",
    "NAS": "NSH", "NSH": "NSH",
    "WIN": "WPG", "WPG": "WPG",
}


def canon_abbr(ab: str) -> str:
    s = str(ab or "").strip().upper()
    return ABBR_ALIAS.get(s, s)


def norm_name(s: str) -> str:
    s = unicodedata.normalize("NFD", str(s or ""))
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn").lower()
    s = s.replace("&", " and ")
    s = re.sub(r"\b(jr|sr|ii|iii|iv)\b\.?", " ", s)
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


def poisson_pmf(lam: float, k_max: int = 12) -> list[float]:
    lam = max(0.2, min(10.0, float(lam)))
    out = [0.0] * (k_max + 1)
    p = math.exp(-lam)
    out[0] = p
    for k in range(1, k_max + 1):
        p *= lam / k
        out[k] = p
    return out


def poisson_home_win_prob(lam_h: float, lam_a: float, ot_home_edge: float = 0.515) -> float:
    ph = poisson_pmf(lam_h, 12)
    pa = poisson_pmf(lam_a, 12)
    win_reg = 0.0
    tie_reg = 0.0
    for h in range(13):
        for a in range(13):
            pr = ph[h] * pa[a]
            if h > a:
                win_reg += pr
            elif h == a:
                tie_reg += pr
    return max(0.05, min(0.95, win_reg + (tie_reg * ot_home_edge)))


def solve_linear_system(A: list[list[float]], b: list[float]) -> list[float]:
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


def fit_sos_goals_ridge(
    games: list[dict],
    teams: list[str],
    ref_date: dt.date,
    half_life_days: float = 45.0,
    ridge_lam: float = 6.5,
) -> tuple[dict[str, float], dict[str, float], float, float]:
    """
    Solves recency-weighted Ridge regression for NHL expected goals:
      goals_scored ≈ league_gpg + off[team] + def_allowed[opp] + home_goal_shift * (+1 home / -1 away)
    Uses regulation-adjusted goals (strips shootout bonus goal so Poisson lambda stays pure!).
    """
    idx = {t: i for i, t in enumerate(teams)}
    k = len(teams)
    if not games:
        return {t: 3.05 for t in teams}, {t: 3.05 for t in teams}, 3.05, 0.22

    league_gpg = sum((g["reg_home_goals"] + g["reg_away_goals"]) / 2.0 for g in games) / len(games)
    dim = (2 * k) + 1  # [0..k-1]=off, [k..2k-1]=def_allowed, [2k]=home_shift
    XtX = [[0.0] * dim for _ in range(dim)]
    Xty = [0.0] * dim

    def add_obs(off_i: int, def_i: int, is_home: float, goals: float, w: float):
        y = max(-3.5, min(3.5, goals - league_gpg))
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
        add_obs(hi, ai, 1.0, float(g["reg_home_goals"]), w)
        add_obs(ai, hi, -1.0, float(g["reg_away_goals"]), w)

    for i in range(2 * k):
        XtX[i][i] += ridge_lam
    XtX[2 * k][2 * k] += 6.0
    Xty[2 * k] += 6.0 * 0.11  # prior: +0.11 goals for home, -0.11 for away -> +0.22 total home-ice edge

    beta = solve_linear_system(XtX, Xty)
    off_raw = beta[:k]
    def_raw = beta[k:2 * k]
    mean_off = sum(off_raw) / max(1, k)
    mean_def = sum(def_raw) / max(1, k)

    sos_off = {teams[i]: round(league_gpg + (off_raw[i] - mean_off), 3) for i in range(k)}
    sos_def = {teams[i]: round(league_gpg + (def_raw[i] - mean_def), 3) for i in range(k)}
    # Total home-ice goal differential = 2 * home_shift
    emp_hca = round(max(0.06, min(0.42, 2.0 * beta[2 * k])), 3)
    return sos_off, sos_def, round(league_gpg, 3), emp_hca


def run_walk_forward_backtest(games: list[dict], teams: list[str]) -> dict:
    """Chronological out-of-sample Poisson walk-forward backtest across completed NHL games."""
    ordered = sorted(games, key=lambda g: (g["date_iso"], g["espn_id"]))
    if len(ordered) < 100:
        return {"games": 0, "accuracy": None, "brier": None, "goalMae": None}

    by_date = defaultdict(list)
    for g in ordered:
        by_date[g["date_iso"]].append(g)
    dates = sorted(by_date.keys())

    history: list[dict] = []
    cached = None
    last_fit_idx = -99

    sq_err = 0.0
    abs_tot_err = 0.0
    correct = 0
    n_eval = 0

    for di, d_iso in enumerate(dates):
        day_games = by_date[d_iso]
        if len(history) >= 90:
            if cached is None or (di - last_fit_idx) >= 4:
                ref_d = dt.date.fromisoformat(d_iso) - dt.timedelta(days=1)
                cached = fit_sos_goals_ridge(history, teams, ref_d)
                last_fit_idx = di
            sos_off, sos_def, lg_gpg, emp_hca = cached
            for g in day_games:
                h_off = sos_off.get(g["home"], lg_gpg)
                h_def = sos_def.get(g["home"], lg_gpg)
                a_off = sos_off.get(g["away"], lg_gpg)
                a_def = sos_def.get(g["away"], lg_gpg)
                lam_h = max(1.4, min(5.2, lg_gpg + (h_off - lg_gpg) + (a_def - lg_gpg) + (emp_hca * 0.5)))
                lam_a = max(1.4, min(5.2, lg_gpg + (a_off - lg_gpg) + (h_def - lg_gpg) - (emp_hca * 0.5)))
                p_home = poisson_home_win_prob(lam_h, lam_a)
                y = 1.0 if g["home_score"] > g["away_score"] else 0.0
                sq_err += (p_home - y) ** 2
                if (p_home >= 0.5 and y == 1.0) or (p_home < 0.5 and y == 0.0):
                    correct += 1
                abs_tot_err += abs((g["home_score"] + g["away_score"]) - (lam_h + lam_a))
                n_eval += 1
        history.extend(day_games)

    if n_eval == 0:
        return {"games": 0, "accuracy": None, "brier": None, "goalMae": None}

    return {
        "games": n_eval,
        "accuracy": round(correct / n_eval, 4),
        "brier": round(sq_err / n_eval, 4),
        "goalMae": round(abs_tot_err / n_eval, 2),
    }


def fetch_season_games(today: dt.date) -> list[dict]:
    """Pulls completed regular-season NHL games since early October of the active season."""
    season_start_year = today.year if today.month >= 9 else today.year - 1
    start_date = dt.date(season_start_year, 10, 4)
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
        j = fetch_json(f"{ESPN_NHL}/scoreboard?dates={ymd}")
        if not j or not isinstance(j.get("events"), list):
            return []
        out = []
        for ev in j["events"]:
            if ev.get("season", {}).get("type") == 1:
                continue  # skip preseason
            comp = (ev.get("competitions") or [None])[0]
            if not comp:
                continue
            st_obj = comp.get("status") or {}
            if str(st_obj.get("type", {}).get("state", "")).lower() != "post":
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

            detail = str(st_obj.get("type", {}).get("shortDetail") or st_obj.get("type", {}).get("detail") or "").upper()
            period = int(st_obj.get("period") or 3)
            is_so = "SO" in detail or period >= 5
            is_ot = ("OT" in detail or period >= 4) and not is_so

            # Strip shootout deciding goal (not a real regulation/OT hockey goal) for pure Poisson rates
            reg_h = h_s - (1 if (is_so and h_s > a_s) else 0)
            reg_a = a_s - (1 if (is_so and a_s > h_s) else 0)

            out.append({
                "espn_id": str(ev.get("id", "")),
                "date_iso": d.isoformat(),
                "date_obj": d,
                "away": away_ab,
                "home": home_ab,
                "away_score": a_s,
                "home_score": h_s,
                "reg_away_goals": reg_a,
                "reg_home_goals": reg_h,
                "is_ot": is_ot,
                "is_so": is_so,
            })
        return out

    games = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        for res in ex.map(fetch_day, dates):
            games.extend(res)

    seen = {g["espn_id"]: g for g in games}
    return sorted(seen.values(), key=lambda x: (x["date_iso"], x["espn_id"]))


def parse_toi(raw) -> float:
    if raw is None:
        return 0.0
    s = str(raw).strip()
    if not s or s in ("--", "DNP"):
        return 0.0
    if ":" in s:
        p = s.split(":")
        try:
            return float(p[0]) + (float(p[1]) / 60.0)
        except Exception:
            return 0.0
    try:
        return float(s)
    except Exception:
        return 0.0


def fetch_recent_skaters_and_goalies(games: list[dict], max_games: int = 240) -> tuple[dict, dict, dict, dict]:
    """
    Pulls official ESPN NHL boxscores for the last ~240 games (~15 games/team) to compute:
      - Skater rolling profiles (G, A, PTS, SOG, TOI blended 65% window + 35% recency)
      - Goalie rolling profiles (SA, GA, SV, SV%, Bayesian-shrunk GSAA/start)
      - Per-team Primary Starter vs Backup goalie ratings
    """
    recent_games = games[-max_games:]
    ir_window_ids = {g["espn_id"] for g in games[-110:]}
    team_recent_gp = defaultdict(int)
    for g in games[-110:]:
        team_recent_gp[g["home"]] += 1
        team_recent_gp[g["away"]] += 1

    def fetch_box(g: dict):
        j = fetch_json(f"{ESPN_NHL}/summary?event={g['espn_id']}", timeout=12, retries=1)
        if not j:
            return [], []
        skaters = []
        goalies = []
        for tm in (j.get("boxscore", {}).get("players") or []):
            t_ab = canon_abbr(tm.get("team", {}).get("abbreviation", ""))
            for grp in (tm.get("statistics") or []):
                gname = str(grp.get("name") or grp.get("type") or "").lower()
                labels = [str(x).upper() for x in (grp.get("labels") or grp.get("names") or [])]
                is_goalie_grp = ("goalie" in gname) or ("SA" in labels and "SV" in labels)

                if is_goalie_grp:
                    i_sa = labels.index("SA") if "SA" in labels else -1
                    i_ga = labels.index("GA") if "GA" in labels else -1
                    i_sv = labels.index("SV") if "SV" in labels else -1
                    i_toi = labels.index("TOI") if "TOI" in labels else -1
                    for row in (grp.get("athletes") or []):
                        ath = row.get("athlete") or {}
                        nm = str(ath.get("displayName") or ath.get("shortName") or "").strip()
                        st = row.get("stats") or []
                        if not nm or not st or row.get("didNotPlay"):
                            continue
                        toi = parse_toi(st[i_toi]) if (i_toi >= 0 and i_toi < len(st)) else 0.0
                        if toi < 20.0:
                            continue  # ignore brief relief appearances for starter baseline
                        try:
                            sa = float(st[i_sa]) if (i_sa >= 0 and i_sa < len(st)) else 0.0
                            ga = float(st[i_ga]) if (i_ga >= 0 and i_ga < len(st)) else 0.0
                            sv = float(st[i_sv]) if (i_sv >= 0 and i_sv < len(st)) else max(0.0, sa - ga)
                        except Exception:
                            continue
                        if sa <= 0 and sv <= 0:
                            continue
                        goalies.append({
                            "date_iso": g["date_iso"],
                            "in_ir_win": g["espn_id"] in ir_window_ids,
                            "name": nm,
                            "key": norm_name(nm),
                            "team": t_ab,
                            "sa": sa,
                            "ga": ga,
                            "sv": sv,
                            "toi": toi,
                        })
                else:
                    i_g = labels.index("G") if "G" in labels else -1
                    i_a = labels.index("A") if "A" in labels else -1
                    i_sog = next((i for i, x in enumerate(labels) if x in ("SOG", "S", "SHOTS")), -1)
                    i_toi = labels.index("TOI") if "TOI" in labels else -1
                    for row in (grp.get("athletes") or []):
                        ath = row.get("athlete") or {}
                        nm = str(ath.get("displayName") or ath.get("shortName") or "").strip()
                        st = row.get("stats") or []
                        if not nm or not st or row.get("didNotPlay"):
                            continue
                        toi = parse_toi(st[i_toi]) if (i_toi >= 0 and i_toi < len(st)) else 10.0
                        if toi < 3.0:
                            continue
                        try:
                            goals = float(st[i_g]) if (i_g >= 0 and i_g < len(st)) else 0.0
                            assists = float(st[i_a]) if (i_a >= 0 and i_a < len(st)) else 0.0
                            sog = float(st[i_sog]) if (i_sog >= 0 and i_sog < len(st)) else 0.0
                        except Exception:
                            continue
                        skaters.append({
                            "date_iso": g["date_iso"],
                            "in_ir_win": g["espn_id"] in ir_window_ids,
                            "name": nm,
                            "key": norm_name(nm),
                            "pos": str(ath.get("position", {}).get("abbreviation", "")),
                            "team": t_ab,
                            "g": goals,
                            "a": assists,
                            "pts": goals + assists,
                            "sog": sog,
                            "toi": toi,
                        })
        return skaters, goalies

    skater_logs = defaultdict(list)
    goalie_logs = defaultdict(list)
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
        for sk_rows, go_rows in ex.map(fetch_box, recent_games):
            for r in sk_rows:
                skater_logs[r["key"]].append(r)
            for r in go_rows:
                goalie_logs[r["key"]].append(r)

    # Aggregate Skaters (65% full-window baseline + 35% mild recency)
    skater_profiles = {}
    for pk, logs in skater_logs.items():
        logs.sort(key=lambda x: x["date_iso"])
        last = logs[-1]
        gp = len(logs)
        gp_ir = sum(1 for x in logs if x.get("in_ir_win"))
        team_gp = max(gp_ir, team_recent_gp.get(last["team"], gp_ir))
        rec_w = [math.pow(0.92, gp - 1 - i) for i in range(gp)]
        rw_sum = sum(rec_w)

        def b_avg(field: str) -> float:
            base = sum(x[field] for x in logs) / gp
            rec = sum(logs[i][field] * rec_w[i] for i in range(gp)) / rw_sum
            return (0.65 * base) + (0.35 * rec)

        avg_toi = b_avg("toi")
        if avg_toi < 7.5:
            continue

        skater_profiles[pk] = {
            "name": last["name"],
            "pos": last["pos"],
            "team": last["team"],
            "toi": round(avg_toi, 1),
            "goals": round(b_avg("g"), 3),
            "assists": round(b_avg("a"), 3),
            "points": round(b_avg("pts"), 3),
            "sog": round(b_avg("sog"), 2),
            "gpTotal": gp,
            "gpRecent": gp_ir,
            "teamGpRecent": team_gp,
            "isGoalie": False,
        }

    # Compute League-Average Save Percentage across all goalie starts
    tot_sv = sum(r["sv"] for logs in goalie_logs.values() for r in logs)
    tot_sa = sum(r["sa"] for logs in goalie_logs.values() for r in logs)
    league_sv_pct = (tot_sv / tot_sa) if tot_sa > 100 else 0.902

    goalie_profiles = {}
    goalies_by_team = defaultdict(list)
    for gk, logs in goalie_logs.items():
        logs.sort(key=lambda x: x["date_iso"])
        last = logs[-1]
        gp = len(logs)
        sa_sum = sum(x["sa"] for x in logs)
        sv_sum = sum(x["sv"] for x in logs)
        ga_sum = sum(x["ga"] for x in logs)
        sv_pct = (sv_sum / sa_sum) if sa_sum > 0 else league_sv_pct
        # Bayesian-shrunk GSAA/start (shrinks toward 0 with prior of 220 shots against!)
        raw_gsaa_total = sv_sum - (sa_sum * league_sv_pct)
        cred = sa_sum / (sa_sum + 220.0)
        gsaa_per_start = round((raw_gsaa_total / max(1, gp)) * cred, 3)

        g_rec = {
            "name": last["name"],
            "pos": "G",
            "team": last["team"],
            "gpTotal": gp,
            "gpRecent": sum(1 for x in logs if x.get("in_ir_win")),
            "teamGpRecent": max(1, team_recent_gp.get(last["team"], gp)),
            "avgSaves": round(sv_sum / gp, 2),
            "avgSa": round(sa_sum / gp, 2),
            "svPct": round(sv_pct, 4),
            "gsaaPerStart": gsaa_per_start,
            "isGoalie": True,
        }
        goalie_profiles[gk] = g_rec
        goalies_by_team[last["team"]].append(g_rec)

    team_goalie_summary = {}
    for t_ab, glist in goalies_by_team.items():
        glist.sort(key=lambda x: (x["gpTotal"], x["avgSa"]), reverse=True)
        starter = glist[0]
        backup = glist[1] if len(glist) > 1 else None
        team_goalie_summary[t_ab] = {
            "starter": starter["name"],
            "starterGsaa": starter["gsaaPerStart"],
            "starterSvPct": starter["svPct"],
            "backup": backup["name"] if backup else "",
            "backupGsaa": backup["gsaaPerStart"] if backup else -0.22,
            "leagueSvPct": round(league_sv_pct, 4),
        }

    return skater_profiles, goalie_profiles, team_goalie_summary, dict(team_recent_gp)


def build_team_summary(
    games: list[dict],
    teams: list[str],
    sos_off: dict,
    sos_def: dict,
    team_goalies: dict,
    today: dt.date,
) -> dict:
    by_team = defaultdict(list)
    for g in games:
        by_team[g["home"]].append((g["date_obj"], g["home_score"] > g["away_score"], g["reg_home_goals"] - g["reg_away_goals"]))
        by_team[g["away"]].append((g["date_obj"], g["away_score"] > g["home_score"], g["reg_away_goals"] - g["reg_home_goals"]))

    out = {}
    for t in teams:
        tg = sorted(by_team[t], key=lambda x: x[0])
        l10 = tg[-10:]
        l10_wins = sum(1 for x in l10 if x[1])
        days_rest = (today - tg[-1][0]).days if tg else 2
        recent_4d = sum(1 for x in tg if 1 <= (today - x[0]).days <= 4)
        g_info = team_goalies.get(t, {})
        off_v = sos_off.get(t, 3.05)
        def_v = sos_def.get(t, 3.05)
        out[t] = {
            "gp": len(tg),
            "sosOff": round(off_v, 3),
            "sosDef": round(def_v, 3),
            "sosNet": round(off_v - def_v, 3),
            "l10Pct": round(l10_wins / max(1, len(l10)), 3),
            "daysRest": min(10, max(1, days_rest)),
            "gamesLast4d": recent_4d,
            "starter": g_info.get("starter", ""),
            "starterGsaa": g_info.get("starterGsaa", 0.0),
            "backupGsaa": g_info.get("backupGsaa", -0.22),
        }
    return out


def main() -> int:
    now_utc = dt.datetime.now(dt.timezone.utc)
    today_cst = (now_utc - dt.timedelta(hours=6)).date()
    print(f"[NHL Brain] Building Poisson SOS & Goalie Brain for {today_cst.isoformat()} (UTC {now_utc.isoformat()})")

    games = fetch_season_games(today_cst)
    print(f"[NHL Brain] Loaded {len(games)} completed regular-season NHL games.")
    if len(games) < 30:
        print("[NHL Brain] Not enough completed games yet; keeping existing brain file.", file=sys.stderr)
        return 0

    teams = sorted({g["home"] for g in games} | {g["away"] for g in games})
    ref_date = today_cst - dt.timedelta(days=1)

    sos_off, sos_def, league_gpg, emp_hca = fit_sos_goals_ridge(games, teams, ref_date)
    backtest = run_walk_forward_backtest(games, teams)
    skaters, goalies, team_goalies, team_recent_gp = fetch_recent_skaters_and_goalies(games, max_games=240)
    team_map = build_team_summary(games, teams, sos_off, sos_def, team_goalies, today_cst)

    payload = {
        "version": "3.7.0",
        "sport": "NHL",
        "generatedAt": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "dateIso": today_cst.isoformat(),
        "gamesAnalyzed": len(games),
        "leagueGpg": league_gpg,
        "empHca": emp_hca,
        "backtest": backtest,
        "teamCount": len(team_map),
        "playerCount": len(skaters) + len(goalies),
        "skaterCount": len(skaters),
        "goalieCount": len(goalies),
        "teamRecentGp": team_recent_gp,
        "teams": team_map,
        "players": skaters,
        "goalies": goalies,
    }

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    print(
        f"[NHL Brain] Saved {OUT_PATH} ({OUT_PATH.stat().st_size} bytes) | "
        f"Teams={len(team_map)} Skaters={len(skaters)} Goalies={len(goalies)} | "
        f"LeagueGPG={league_gpg} HCA={emp_hca} | "
        f"Backtest ({backtest['games']}g): Acc={backtest['accuracy']} Brier={backtest['brier']} GoalMAE={backtest['goalMae']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
