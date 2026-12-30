#!/usr/bin/env python3
"""
engine/nhl_brain.py - Mental Models V4.4 Free Quant Brain (NHL)
Zero paid APIs, zero pip dependencies (pure Python 3 stdlib), runs on free GitHub Actions.

Computes from official public ESPN NHL scoreboards & boxscores:
  1) Recency-weighted Ridge SOS Goal Differential, Offense GPG, Defense GPG & Empirical HCA
  2) Chronological walk-forward backtest (Accuracy, Brier, Goal MAE)
  3) Rolling 240-Game Skater (SOG, Goals, Assists, Points, TOI) & Goalie (Saves, GSAA/start) Profiles
  4) Team Last-10 Results (`last10`), Skater Last-10 Logs (`last10`) & Goalie Last-10 Logs (`last10`)!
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
USER_AGENT = "MentalModels-QuantBrain/4.7"
OUT_PATH = Path("public/data/nhl_brain.json")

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


ABBR_ALIAS = {
    "LA": "LAK", "LAK": "LAK",
    "NJ": "NJD", "NJD": "NJD",
    "SJ": "SJS", "SJS": "SJS",
    "TB": "TBL", "TBL": "TBL",
    "MON": "MTL", "MTL": "MTL",
    "CLB": "CBJ", "CBJ": "CBJ",
    "VEG": "VGK", "VGK": "VGK",
    "CAL": "CGY", "CGY": "CGY",
    "NAS": "NSH", "NSH": "NSH",
    "WIN": "WPG", "WPG": "WPG",
    "WAS": "WSH", "WSH": "WSH",
    "UTAH": "UTA", "UTA": "UTA",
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


def fit_sos_margin_ridge(
    games: list[dict],
    teams: list[str],
    ref_date: dt.date,
    half_life_days: float = 48.0,
    ridge_lam: float = 4.5,
    margin_cap: float = 4.0,
) -> tuple[dict[str, float], float]:
    idx = {t: i for i, t in enumerate(teams)}
    k = len(teams)
    dim = k + 1
    XtX = [[0.0] * dim for _ in range(dim)]
    Xty = [0.0] * dim

    for g in games:
        hi = idx.get(g["home"])
        ai = idx.get(g["away"])
        if hi is None or ai is None:
            continue
        days_ago = max(0, (ref_date - g["date_obj"]).days)
        w = math.pow(0.5, days_ago / half_life_days)
        y = max(-margin_cap, min(margin_cap, float(g["margin"])))
        hc = 0.0 if g.get("neutral") else 1.0
        entries = [(hi, 1.0), (ai, -1.0)]
        if hc > 0.0:
            entries.append((k, hc))
        for c1, v1 in entries:
            Xty[c1] += w * v1 * y
            for c2, v2 in entries:
                XtX[c1][c2] += w * v1 * v2

    for i in range(k):
        XtX[i][i] += ridge_lam
    XtX[k][k] += 12.0
    Xty[k] += 12.0 * 0.20

    beta = solve_linear_system(XtX, Xty)
    raw_r = beta[:k]
    mean_r = sum(raw_r) / max(1, k)
    ratings = {teams[i]: raw_r[i] - mean_r for i in range(k)}
    hca = max(0.06, min(0.40, beta[k]))
    return ratings, hca


def fit_sos_off_def_ridge(
    games: list[dict],
    teams: list[str],
    ref_date: dt.date,
    half_life_days: float = 48.0,
    ridge_lam: float = 5.0,
) -> tuple[dict[str, float], dict[str, float], float]:
    idx = {t: i for i, t in enumerate(teams)}
    k = len(teams)
    if not games:
        return {t: 3.05 for t in teams}, {t: 3.05 for t in teams}, 3.05

    lg_gpg = sum((g["home_score"] + g["away_score"]) / 2.0 for g in games) / len(games)
    dim = (2 * k) + 1
    XtX = [[0.0] * dim for _ in range(dim)]
    Xty = [0.0] * dim

    def add_obs(off_i: int, def_i: int, hc: float, gls: float, w: float):
        y = max(-4.0, min(4.0, gls - lg_gpg))
        entries = [(off_i, 1.0), (k + def_i, 1.0)]
        if hc != 0.0:
            entries.append((2 * k, hc))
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
        hc = 0.0 if g.get("neutral") else 1.0
        add_obs(hi, ai, hc, float(g["home_score"]), w)
        add_obs(ai, hi, -hc, float(g["away_score"]), w)

    for i in range(2 * k):
        XtX[i][i] += ridge_lam
    XtX[2 * k][2 * k] += 12.0
    Xty[2 * k] += 12.0 * 0.10

    beta = solve_linear_system(XtX, Xty)
    off_r = beta[:k]
    def_r = beta[k:2 * k]
    mo = sum(off_r) / max(1, k)
    md = sum(def_r) / max(1, k)
    return (
        {teams[i]: round(lg_gpg + (off_r[i] - mo), 3) for i in range(k)},
        {teams[i]: round(lg_gpg + (def_r[i] - md), 3) for i in range(k)},
        round(lg_gpg, 3),
    )


def run_walk_forward_backtest(games: list[dict], teams: list[str]) -> dict:
    ordered = sorted(games, key=lambda g: (g["date_iso"], g["espn_id"]))
    if len(ordered) < 120:
        return {"games": 0, "accuracy": None, "brier": None, "goalMae": None}

    by_date = defaultdict(list)
    for g in ordered:
        by_date[g["date_iso"]].append(g)
    dates = sorted(by_date.keys())

    history: list[dict] = []
    cached = None
    cached_hca = 0.20
    last_fit = -99
    preds: list[tuple[float, float]] = []

    for di, d_iso in enumerate(dates):
        day_g = by_date[d_iso]
        if len(history) >= 100:
            if cached is None or (di - last_fit) >= 3:
                ref_d = dt.date.fromisoformat(d_iso) - dt.timedelta(days=1)
                cached, cached_hca = fit_sos_margin_ridge(history, teams, ref_d)
                last_fit = di
            for g in day_g:
                hc = 0.0 if g.get("neutral") else cached_hca
                pm = cached.get(g["home"], 0.0) - cached.get(g["away"], 0.0) + hc
                preds.append((pm, float(g["margin"])))
        history.extend(day_g)

    if len(preds) < 50:
        return {"games": 0, "accuracy": None, "brier": None, "goalMae": None}

    n_eval = len(preds)
    mae = sum(abs(y - p) for p, y in preds) / n_eval
    sq_err = 0.0
    correct = 0
    for p, y in preds:
        ph = max(0.05, min(0.95, norm_cdf(p / 2.35)))
        yb = 1.0 if y > 0 else 0.0
        sq_err += (ph - yb) ** 2
        if (ph >= 0.5 and yb == 1.0) or (ph < 0.5 and yb == 0.0):
            correct += 1

    return {
        "games": n_eval,
        "accuracy": round(correct / n_eval, 4),
        "brier": round(sq_err / n_eval, 4),
        "goalMae": round(mae, 2),
    }


def fetch_season_games(today: dt.date) -> list[dict]:
    season_start_year = today.year if today.month >= 9 else today.year - 1
    start_date = dt.date(season_start_year, 10, 1)
    end_date = today - dt.timedelta(days=1)
    if end_date < start_date:
        return []

    dates: list[dt.date] = []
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
            st_num = int((ev.get("season") or {}).get("type") or 2)
            if st_num == 1:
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
            a_ab = canon_abbr(away_c.get("team", {}).get("abbreviation", ""))
            h_ab = canon_abbr(home_c.get("team", {}).get("abbreviation", ""))
            if not a_ab or not h_ab:
                continue
            sd = str(comp.get("status", {}).get("type", {}).get("shortDetail", "")).upper()
            is_ot = ("OT" in sd) or ("SO" in sd)
            out.append({
                "espn_id": str(ev.get("id", "")),
                "date_iso": parse_chi_date(str(ev.get("date") or comp.get("date") or ""), d).isoformat(),
                "date_obj": parse_chi_date(str(ev.get("date") or comp.get("date") or ""), d),
                "away": a_ab,
                "home": h_ab,
                "away_score": a_s,
                "home_score": h_s,
                "margin": h_s - a_s,
                "total": h_s + a_s,
                "ot": 1 if is_ot else 0,
                "neutral": bool(comp.get("neutralSite", False)),
            })
        return out

    games = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
        for res in ex.map(fetch_day, dates):
            games.extend(res)

    seen = {g["espn_id"]: g for g in games}
    return sorted(seen.values(), key=lambda x: (x["date_iso"], x["espn_id"]))


def parse_toi(v) -> float:
    s = str(v or "").strip()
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


def fetch_recent_players_and_goalies(games: list[dict], max_games: int = 240) -> tuple[dict, dict, dict, dict]:
    recent = games[-max_games:]
    ir_win_ids = {g["espn_id"] for g in games[-140:]}
    team_recent_gp = defaultdict(int)
    for g in games[-140:]:
        team_recent_gp[g["home"]] += 1
        team_recent_gp[g["away"]] += 1

    def fetch_box(g: dict):
        j = fetch_json(f"{ESPN_NHL}/summary?event={g['espn_id']}", timeout=12, retries=1)
        if not j:
            return [], []
        sk_rows, go_rows = [], []
        for tm in (j.get("boxscore", {}).get("players") or []):
            t_ab = canon_abbr(tm.get("team", {}).get("abbreviation", ""))
            opp_ab = g["away"] if t_ab == g["home"] else g["home"]
            for grp in (tm.get("statistics") or []):
                gname = str(grp.get("name") or "").lower()
                labels = [str(x).upper() for x in (grp.get("labels") or grp.get("keys") or [])]
                if "goalie" in gname or "SV" in labels or "SA" in labels:
                    i_sv = labels.index("SV") if "SV" in labels else -1
                    i_ga = labels.index("GA") if "GA" in labels else -1
                    i_sa = labels.index("SA") if "SA" in labels else -1
                    i_toi = labels.index("TOI") if "TOI" in labels else -1
                    for row in (grp.get("athletes") or []):
                        ath = row.get("athlete") or {}
                        nm = str(ath.get("displayName") or ath.get("shortName") or "").strip()
                        st = row.get("stats") or []
                        if not nm or not st:
                            continue
                        toi = parse_toi(st[i_toi]) if 0 <= i_toi < len(st) else 60.0
                        if toi < 30.0:
                            continue
                        def gn(c):
                            try:
                                return float(st[c]) if 0 <= c < len(st) else 0.0
                            except Exception:
                                return 0.0
                        sv = gn(i_sv)
                        ga = gn(i_ga)
                        sa = gn(i_sa) if i_sa >= 0 else (sv + ga)
                        if sa < 10:
                            continue
                        go_rows.append({
                            "date_iso": g["date_iso"], "in_ir_win": g["espn_id"] in ir_win_ids,
                            "id": str(ath.get("id") or ""), "name": nm, "key": norm_name(nm), "team": t_ab, "opp": opp_ab,
                            "sv": sv, "ga": ga, "sa": sa,
                        })
                else:
                    i_g = labels.index("G") if "G" in labels else -1
                    i_a = labels.index("A") if "A" in labels else -1
                    i_sog = next((k for k, lb in enumerate(labels) if lb in ("SOG", "S", "SHOTS")), -1)
                    i_toi = labels.index("TOI") if "TOI" in labels else -1
                    if i_g < 0 and i_sog < 0:
                        continue
                    for row in (grp.get("athletes") or []):
                        ath = row.get("athlete") or {}
                        nm = str(ath.get("displayName") or ath.get("shortName") or "").strip()
                        st = row.get("stats") or []
                        if not nm or not st:
                            continue
                        toi = parse_toi(st[i_toi]) if 0 <= i_toi < len(st) else 12.0
                        if toi < 4.0:
                            continue
                        def gn(c):
                            try:
                                return float(st[c]) if 0 <= c < len(st) else 0.0
                            except Exception:
                                return 0.0
                        gls = gn(i_g)
                        ast = gn(i_a)
                        sog = gn(i_sog)
                        sk_rows.append({
                            "date_iso": g["date_iso"], "in_ir_win": g["espn_id"] in ir_win_ids,
                            "id": str(ath.get("id") or ""), "name": nm, "key": norm_name(nm),
                            "pos": str(ath.get("position", {}).get("abbreviation", "")),
                            "team": t_ab, "opp": opp_ab,
                            "g": gls, "a": ast, "p": gls + ast, "sog": sog, "toi": toi,
                        })
        return sk_rows, go_rows

    sk_logs = defaultdict(list)
    go_logs = defaultdict(list)
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
        for sr, gr in ex.map(fetch_box, recent):
            for r in sr:
                sk_logs[r["key"]].append(r)
            for r in gr:
                go_logs[r["key"]].append(r)

    skaters = {}
    for pk, logs in sk_logs.items():
        logs.sort(key=lambda x: x["date_iso"])
        last = logs[-1]
        gp = len(logs)
        gp_ir = sum(1 for x in logs if x.get("in_ir_win"))
        team_gp = max(gp_ir, team_recent_gp.get(last["team"], gp_ir))
        rw = [math.pow(0.90, gp - 1 - i) for i in range(gp)]
        rws = sum(rw)
        def bavg(f):
            return 0.65 * (sum(x[f] for x in logs) / gp) + 0.35 * (sum(logs[i][f] * rw[i] for i in range(gp)) / rws)
        sog = round(bavg("sog"), 2)
        gls = round(bavg("g"), 3)
        ast = round(bavg("a"), 3)
        pts = round(bavg("p"), 3)
        toi = round(bavg("toi"), 1)
        if sog < 0.3 and pts < 0.05:
            continue
        last10 = [
            {"d": x["date_iso"][5:], "o": x["opp"], "sog": int(round(x["sog"])), "g": int(round(x["g"])), "a": int(round(x["a"])), "p": int(round(x["p"]))}
            for x in logs[-10:]
        ]
        hist = [[int(round(x["sog"])), int(round(x["g"])), int(round(x["a"])), int(round(x["p"]))] for x in logs]
        skaters[pk] = {
            "id": last.get("id", ""), "name": last["name"], "pos": last["pos"], "team": last["team"],
            "sog": sog, "goals": gls, "assists": ast, "points": pts, "toi": toi,
            "gpTotal": gp, "gpRecent": gp_ir, "teamGpRecent": team_gp,
            "last10": last10, "hist": hist,
        }

    # League save % for GSAA/start
    tot_sv = sum(x["sv"] for logs in go_logs.values() for x in logs)
    tot_sa = sum(x["sa"] for logs in go_logs.values() for x in logs)
    lg_sv_pct = (tot_sv / tot_sa) if tot_sa > 100 else 0.902

    goalies = {}
    team_goalies = defaultdict(list)
    for pk, logs in go_logs.items():
        logs.sort(key=lambda x: x["date_iso"])
        last = logs[-1]
        gp = len(logs)
        gp_ir = sum(1 for x in logs if x.get("in_ir_win"))
        team_gp = max(gp_ir, team_recent_gp.get(last["team"], gp_ir))
        avg_sv = round(sum(x["sv"] for x in logs) / gp, 1)
        sa_sum = sum(x["sa"] for x in logs)
        ga_sum = sum(x["ga"] for x in logs)
        gsaa_tot = (sa_sum * (1.0 - lg_sv_pct)) - ga_sum
        # Empirical Bayes shrinkage toward 0
        gsaa_ps = round((gsaa_tot / (gp + 5.0)), 3)
        last10 = [{"d": x["date_iso"][5:], "o": x["opp"], "sv": int(round(x["sv"])), "ga": int(round(x["ga"]))} for x in logs[-10:]]
        hist = [int(round(x["sv"])) for x in logs]
        rec = {
            "id": last.get("id", ""), "name": last["name"], "pos": "G", "team": last["team"],
            "avgSaves": avg_sv, "gsaaPerStart": gsaa_ps,
            "gpTotal": gp, "gpRecent": gp_ir, "teamGpRecent": team_gp,
            "last10": last10, "hist": hist,
        }
        goalies[pk] = rec
        team_goalies[last["team"]].append(rec)

    team_gsaa = {}
    for tm, glist in team_goalies.items():
        glist.sort(key=lambda x: x["gpTotal"], reverse=True)
        starter = glist[0]["gsaaPerStart"] if glist else 0.0
        backup = glist[1]["gsaaPerStart"] if len(glist) > 1 else -0.18
        team_gsaa[tm] = (starter, backup)

    return skaters, goalies, dict(team_recent_gp), team_gsaa


def main() -> int:
    now_utc = dt.datetime.now(dt.timezone.utc)
    today_cst = get_chi_today()
    print(f"[NHL Brain] Building Bivariate Poisson SOS, Goalie GSAA & Last-10 Brain for {today_cst.isoformat()}")

    games = fetch_season_games(today_cst)
    print(f"[NHL Brain] Loaded {len(games)} completed NHL games.")
    if len(games) < 40:
        print("[NHL Brain] Not enough completed games yet; keeping existing brain file.", file=sys.stderr)
        return 0

    teams = sorted({g["home"] for g in games} | {g["away"] for g in games})
    ref_date = today_cst - dt.timedelta(days=1)

    sos_raw, hca_raw = fit_sos_margin_ridge(games, teams, ref_date)
    sos_off, sos_def, league_gpg = fit_sos_off_def_ridge(games, teams, ref_date)
    backtest = run_walk_forward_backtest(games, teams)
    emp_hca = round(hca_raw, 3)

    skaters, goalies, team_recent_gp, team_gsaa = fetch_recent_players_and_goalies(games, max_games=240)

    by_team = defaultdict(list)
    for g in games:
        by_team[g["home"]].append({
            "date_obj": g["date_obj"], "d": g["date_iso"][5:], "o": g["away"],
            "h": 2 if g.get("neutral") else 1, "pf": g["home_score"], "pa": g["away_score"], "m": g["margin"], "ot": g["ot"]
        })
        by_team[g["away"]].append({
            "date_obj": g["date_obj"], "d": g["date_iso"][5:], "o": g["home"],
            "h": 2 if g.get("neutral") else 0, "pf": g["away_score"], "pa": g["home_score"], "m": -g["margin"], "ot": g["ot"]
        })

    team_map = {}
    for t in teams:
        tg = sorted(by_team[t], key=lambda x: x["date_obj"])
        l10 = tg[-10:]
        g4d = sum(1 for x in tg if 0 < (today_cst - x["date_obj"]).days <= 4)
        st_g, bk_g = team_gsaa.get(t, (0.0, -0.18))
        team_map[t] = {
            "gp": len(tg),
            "sosNet": round(sos_raw.get(t, 0.0), 3),
            "sosOff": sos_off.get(t, league_gpg),
            "sosDef": sos_def.get(t, league_gpg),
            "l10Pct": round(sum(1 for x in l10 if x["m"] > 0) / max(1, len(l10)), 3),
            "gamesLast4d": g4d,
            "starterGsaa": st_g,
            "backupGsaa": bk_g,
            "last10": [{"d": x["d"], "o": x["o"], "h": x["h"], "pf": x["pf"], "pa": x["pa"], "ot": x["ot"]} for x in l10],
        }

    payload = {
        "version": "4.7.0",
        "sport": "NHL",
        "generatedAt": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "dateIso": today_cst.isoformat(),
        "gamesAnalyzed": len(games),
        "leagueGpg": league_gpg,
        "empHca": emp_hca,
        "backtest": backtest,
        "teamCount": len(team_map),
        "playerCount": len(skaters) + len(goalies),
        "teamRecentGp": team_recent_gp,
        "teams": team_map,
        "players": skaters,
        "goalies": goalies,
    }

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    print(
        f"[NHL Brain] Saved {OUT_PATH} ({OUT_PATH.stat().st_size} bytes) | "
        f"Teams={len(team_map)} Skaters={len(skaters)} Goalies={len(goalies)} | HCA={emp_hca} | "
        f"Backtest ({backtest['games']}g): Acc={backtest['accuracy']} Brier={backtest['brier']} MAE={backtest['goalMae']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
