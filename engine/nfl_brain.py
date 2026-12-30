#!/usr/bin/env python3
"""
engine/nfl_brain.py - Mental Models V4.0 Free Quant Brain (NFL)
Zero paid APIs, zero pip dependencies (pure Python 3 stdlib), runs on free GitHub Actions.

Pulls EVERY completed regular-season (Weeks 1-18) and postseason (Weeks 1-5) NFL game
from official public ESPN NFL endpoints in 23 fast requests, then computes:
  1) Recency-weighted Ridge SOS Net Rating, Offense PPG, Defense PPG & Empirical HCA
  2) Chronological walk-forward backtest + out-of-sample OLS `marginScale` & empirical sigmas
  3) Rolling 112-Game (~7 games/team) Player Profiles blended 65% window + 35% recency for:
       - Pass Yds (QB), Rush Yds (RB/QB), Rec Yds (WR/TE/RB), Receptions (WR/TE/RB),
       - Anytime TD (strictly scrimmage TDs = rushTD + recTD; NEVER passing TDs!)
     plus `gpRecent` / `teamGpRecent` for anti-double-counting injury shocks.
Outputs compact JSON to: public/data/nfl_brain.json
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

ESPN_NFL = "https://site.api.espn.com/apis/site/v2/sports/football/nfl"
USER_AGENT = "MentalModels-QuantBrain/4.7"
OUT_PATH = Path("public/data/nfl_brain.json")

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
    "WSH": "WAS", "WAS": "WAS",
    "JAC": "JAX", "JAX": "JAX",
    "LA": "LAR",  "LAR": "LAR",
    "LV": "LV",   "LVR": "LV",
    "SD": "LAC",  "LAC": "LAC",
    "OAK": "LV",  "STL": "LAR",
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
    half_life_days: float = 56.0,
    ridge_lam: float = 1.8,
    margin_cap: float = 28.0,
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
    XtX[k][k] += 8.0
    Xty[k] += 8.0 * 1.9

    beta = solve_linear_system(XtX, Xty)
    raw_r = beta[:k]
    mean_r = sum(raw_r) / max(1, k)
    ratings = {teams[i]: raw_r[i] - mean_r for i in range(k)}
    hca = max(0.8, min(3.2, beta[k]))
    return ratings, hca


def fit_sos_off_def_ridge(
    games: list[dict],
    teams: list[str],
    ref_date: dt.date,
    half_life_days: float = 56.0,
    ridge_lam: float = 2.0,
) -> tuple[dict[str, float], dict[str, float], float]:
    idx = {t: i for i, t in enumerate(teams)}
    k = len(teams)
    if not games:
        return {t: 22.5 for t in teams}, {t: 22.5 for t in teams}, 22.5

    lg_ppg = sum((g["home_score"] + g["away_score"]) / 2.0 for g in games) / len(games)
    dim = (2 * k) + 1
    XtX = [[0.0] * dim for _ in range(dim)]
    Xty = [0.0] * dim

    def add_obs(off_i: int, def_i: int, hc: float, pts: float, w: float):
        y = max(-24.0, min(24.0, pts - lg_ppg))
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
    XtX[2 * k][2 * k] += 8.0
    Xty[2 * k] += 8.0 * 0.95

    beta = solve_linear_system(XtX, Xty)
    off_r = beta[:k]
    def_r = beta[k:2 * k]
    mo = sum(off_r) / max(1, k)
    md = sum(def_r) / max(1, k)
    return (
        {teams[i]: round(lg_ppg + (off_r[i] - mo), 2) for i in range(k)},
        {teams[i]: round(lg_ppg + (def_r[i] - md), 2) for i in range(k)},
        round(lg_ppg, 2),
    )


def run_walk_forward_backtest(games: list[dict], teams: list[str]) -> dict:
    ordered = sorted(games, key=lambda g: (g["date_iso"], g["espn_id"]))
    if len(ordered) < 80:
        return {"games": 0, "accuracy": None, "brier": None, "marginMae": None, "marginScale": 1.0, "empSigmaMargin": 13.4, "empSigmaTotal": 13.6}

    by_wk = defaultdict(list)
    for g in ordered:
        by_wk[(g["season_type"], g["week"])].append(g)
    wk_keys = sorted(by_wk.keys())

    history: list[dict] = []
    preds: list[tuple[float, float]] = []

    for wk_k in wk_keys:
        wk_g = by_wk[wk_k]
        if len(history) >= 64:
            ref_d = min(g["date_obj"] for g in wk_g) - dt.timedelta(days=1)
            sos, hca = fit_sos_margin_ridge(history, teams, ref_d)
            for g in wk_g:
                hc = 0.0 if g.get("neutral") else hca
                pm = sos.get(g["home"], 0.0) - sos.get(g["away"], 0.0) + hc
                preds.append((pm, float(g["margin"])))
        history.extend(wk_g)

    if len(preds) < 30:
        return {"games": 0, "accuracy": None, "brier": None, "marginMae": None, "marginScale": 1.0, "empSigmaMargin": 13.4, "empSigmaTotal": 13.6}

    num = sum(p * y for p, y in preds)
    den = sum(p * p for p, _ in preds)
    margin_scale = round(max(0.85, min(1.30, (num / den) if den > 1e-6 else 1.0)), 3)

    n_eval = len(preds)
    sq_m = sum((y - (p * margin_scale)) ** 2 for p, y in preds)
    mae = sum(abs(y - (p * margin_scale)) for p, y in preds) / n_eval
    emp_sig = round(max(11.0, min(15.5, math.sqrt(sq_m / n_eval))), 2)

    sq_err = 0.0
    correct = 0
    for p, y in preds:
        ph = max(0.03, min(0.97, norm_cdf((p * margin_scale) / emp_sig)))
        yb = 0.5 if y == 0 else (1.0 if y > 0 else 0.0)
        sq_err += (ph - yb) ** 2
        if (ph >= 0.5 and yb == 1.0) or (ph < 0.5 and yb == 0.0):
            correct += 1

    totals = [g["home_score"] + g["away_score"] for g in ordered]
    mean_t = sum(totals) / len(totals)
    tot_var = sum((t - mean_t) ** 2 for t in totals) / max(1, len(totals) - 1)
    emp_sig_t = round(max(11.0, min(16.0, math.sqrt(tot_var) * 0.88)), 2)

    return {
        "games": n_eval,
        "accuracy": round(correct / n_eval, 4),
        "brier": round(sq_err / n_eval, 4),
        "marginMae": round(mae, 2),
        "marginScale": margin_scale,
        "empSigmaMargin": emp_sig,
        "empSigmaTotal": emp_sig_t,
    }



def parse_cst_date(raw_iso: str, fallback: dt.date) -> dt.date:
    """Converts ESPN UTC ISO timestamps (e.g. '2026-12-29T01:15Z') to CST calendar date so primetime MNF/SNF/TNF games are never dropped."""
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

def fetch_season_games(today: dt.date) -> list[dict]:
    season_year = today.year if today.month >= 8 else today.year - 1
    targets = [(2, w) for w in range(1, 19)] + [(3, w) for w in range(1, 6)]

    def fetch_wk(pair: tuple[int, int]) -> list[dict]:
        st, wk = pair
        j = fetch_json(f"{ESPN_NFL}/scoreboard?dates={season_year}&seasontype={st}&week={wk}")
        if not j or not isinstance(j.get("events"), list):
            return []
        out = []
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
            a_ab = canon_abbr(away_c.get("team", {}).get("abbreviation", ""))
            h_ab = canon_abbr(home_c.get("team", {}).get("abbreviation", ""))
            if not a_ab or not h_ab:
                continue
            raw_date = str(ev.get("date") or comp.get("date") or "")
            d_obj = parse_cst_date(raw_date, today - dt.timedelta(days=1))
            if d_obj >= today:
                continue
            out.append({
                "espn_id": str(ev.get("id", "")),
                "season_type": st,
                "week": wk,
                "date_iso": d_obj.isoformat(),
                "date_obj": d_obj,
                "away": a_ab,
                "home": h_ab,
                "away_score": a_s,
                "home_score": h_s,
                "margin": h_s - a_s,
                "total": h_s + a_s,
                "neutral": bool(comp.get("neutralSite", False)),
            })
        return out

    games = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        for res in ex.map(fetch_wk, targets):
            games.extend(res)

    seen = {g["espn_id"]: g for g in games}
    return sorted(seen.values(), key=lambda x: (x["date_iso"], x["espn_id"]))


def parse_num(val) -> float:
    if val is None:
        return 0.0
    s = str(val).strip()
    if not s or s in ("--", "DNP"):
        return 0.0
    if "/" in s:
        s = s.split("/")[0]
    try:
        return float(s)
    except Exception:
        return 0.0


def fetch_recent_players(games: list[dict], max_games: int = 160) -> tuple[dict, dict]:
    recent = games[-max_games:]
    ir_win_ids = {g["espn_id"] for g in games[-64:]}
    team_recent_gp = defaultdict(int)
    for g in games[-64:]:
        team_recent_gp[g["home"]] += 1
        team_recent_gp[g["away"]] += 1

    def fetch_box(g: dict) -> list[dict]:
        j = fetch_json(f"{ESPN_NFL}/summary?event={g['espn_id']}", timeout=12, retries=1)
        if not j:
            return []
        per_player: dict[str, dict] = {}
        for tm in (j.get("boxscore", {}).get("players") or []):
            t_ab = canon_abbr(tm.get("team", {}).get("abbreviation", ""))
            opp_ab = g["away"] if t_ab == g["home"] else g["home"]
            for grp in (tm.get("statistics") or []):
                gname = str(grp.get("name") or "").lower()
                if gname not in ("passing", "rushing", "receiving"):
                    continue
                labels = [str(x).upper() for x in (grp.get("labels") or grp.get("keys") or [])]
                i_yds = labels.index("YDS") if "YDS" in labels else -1
                i_td = labels.index("TD") if "TD" in labels else -1
                i_rec = labels.index("REC") if "REC" in labels else -1
                i_car = labels.index("CAR") if "CAR" in labels else -1
                i_ca = labels.index("C/ATT") if "C/ATT" in labels else -1

                for row in (grp.get("athletes") or []):
                    ath = row.get("athlete") or {}
                    nm = str(ath.get("displayName") or ath.get("shortName") or "").strip()
                    st = row.get("stats") or []
                    if not nm or not st:
                        continue
                    pk = norm_name(nm)
                    rec = per_player.get(pk)
                    if not rec:
                        rec = {
                            "date_iso": g["date_iso"],
                            "in_ir_win": g["espn_id"] in ir_win_ids,
                            "id": str(ath.get("id") or ""),
                            "name": nm,
                            "key": pk,
                            "pos": str(ath.get("position", {}).get("abbreviation", "")),
                            "team": t_ab,
                            "opp": opp_ab,
                            "pass_yds": 0.0, "pass_att": 0.0, "pass_td": 0.0,
                            "rush_yds": 0.0, "rush_car": 0.0, "rush_td": 0.0,
                            "rec_yds": 0.0,  "receptions": 0.0, "rec_td": 0.0,
                        }
                        per_player[pk] = rec

                    if gname == "passing":
                        if i_yds >= 0 and i_yds < len(st):
                            rec["pass_yds"] += parse_num(st[i_yds])
                        if i_td >= 0 and i_td < len(st):
                            rec["pass_td"] += parse_num(st[i_td])
                        if i_ca >= 0 and i_ca < len(st) and "/" in str(st[i_ca]):
                            rec["pass_att"] += parse_num(str(st[i_ca]).split("/")[1])
                    elif gname == "rushing":
                        if i_yds >= 0 and i_yds < len(st):
                            rec["rush_yds"] += parse_num(st[i_yds])
                        if i_car >= 0 and i_car < len(st):
                            rec["rush_car"] += parse_num(st[i_car])
                        if i_td >= 0 and i_td < len(st):
                            rec["rush_td"] += parse_num(st[i_td])
                    elif gname == "receiving":
                        if i_yds >= 0 and i_yds < len(st):
                            rec["rec_yds"] += parse_num(st[i_yds])
                        if i_rec >= 0 and i_rec < len(st):
                            rec["receptions"] += parse_num(st[i_rec])
                        if i_td >= 0 and i_td < len(st):
                            rec["rec_td"] += parse_num(st[i_td])
        return list(per_player.values())

    logs_by_player = defaultdict(list)
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
        for rows in ex.map(fetch_box, recent):
            for r in rows:
                logs_by_player[r["key"]].append(r)

    profiles = {}
    for pk, logs in logs_by_player.items():
        logs.sort(key=lambda x: x["date_iso"])
        last = logs[-1]
        gp = len(logs)
        gp_ir = sum(1 for x in logs if x.get("in_ir_win"))
        team_gp = max(gp_ir, team_recent_gp.get(last["team"], gp_ir))
        rec_w = [math.pow(0.88, gp - 1 - i) for i in range(gp)]
        rw_sum = sum(rec_w)

        def b_avg(field: str) -> float:
            base = sum(x[field] for x in logs) / gp
            rec = sum(logs[i][field] * rec_w[i] for i in range(gp)) / rw_sum
            return (0.65 * base) + (0.35 * rec)

        pass_yds = round(b_avg("pass_yds"), 1)
        pass_att = round(b_avg("pass_att"), 1)
        rush_yds = round(b_avg("rush_yds"), 1)
        rush_car = round(b_avg("rush_car"), 1)
        rec_yds = round(b_avg("rec_yds"), 1)
        receptions = round(b_avg("receptions"), 2)
        scrim_td = round(b_avg("rush_td") + b_avg("rec_td"), 3)

        if pass_yds < 25 and rush_yds < 8 and rec_yds < 8 and receptions < 0.8 and scrim_td < 0.12:
            continue

        pos = last["pos"]
        if not pos:
            if pass_att >= 10:
                pos = "QB"
            elif rush_car >= 4:
                pos = "RB"
            else:
                pos = "WR"

        last10 = [
            {
                "d": x["date_iso"][5:],
                "o": x.get("opp", ""),
                "py": int(round(x["pass_yds"])),
                "ry": int(round(x["rush_yds"])),
                "cy": int(round(x["rec_yds"])),
                "rec": int(round(x["receptions"])),
                "td": int(round(x["rush_td"] + x["rec_td"])),
            }
            for x in logs[-10:]
        ]
        hist = [
            [int(round(x["pass_yds"])), int(round(x["rush_yds"])), int(round(x["rec_yds"])), int(round(x["receptions"])), int(round(x["rush_td"] + x["rec_td"]))]
            for x in logs
        ]
        profiles[pk] = {
            "id": last.get("id", ""),
            "name": last["name"],
            "pos": pos,
            "team": last["team"],
            "passYds": pass_yds,
            "passAtt": pass_att,
            "rushYds": rush_yds,
            "rushCar": rush_car,
            "recYds": rec_yds,
            "receptions": receptions,
            "anytimeTd": scrim_td,
            "gpTotal": gp,
            "gpRecent": gp_ir,
            "teamGpRecent": team_gp,
            "last10": last10,
            "hist": hist,
        }

    return profiles, dict(team_recent_gp)


def build_team_summary(
    games: list[dict],
    teams: list[str],
    sos_net: dict,
    sos_off: dict,
    sos_def: dict,
    m_scale: float,
    today: dt.date,
) -> dict:
    by_team = defaultdict(list)
    for g in games:
        by_team[g["home"]].append({
            "date_obj": g["date_obj"], "d": g["date_iso"][5:], "o": g["away"],
            "h": 2 if g.get("neutral") else 1, "pf": g["home_score"], "pa": g["away_score"], "m": g["margin"]
        })
        by_team[g["away"]].append({
            "date_obj": g["date_obj"], "d": g["date_iso"][5:], "o": g["home"],
            "h": 2 if g.get("neutral") else 0, "pf": g["away_score"], "pa": g["home_score"], "m": -g["margin"]
        })

    out = {}
    for t in teams:
        tg = sorted(by_team[t], key=lambda x: x["date_obj"])
        l5 = tg[-5:]
        l10 = tg[-10:]
        days_rest = (today - tg[-1]["date_obj"]).days if tg else 7
        out[t] = {
            "gp": len(tg),
            "sosNet": round(sos_net.get(t, 0.0) * m_scale, 2),
            "sosOff": sos_off.get(t, 22.5),
            "sosDef": sos_def.get(t, 22.5),
            "l5Pct": round(sum(1 for x in l5 if x["m"] > 0) / max(1, len(l5)), 3),
            "daysRest": min(16, max(3, days_rest)),
            "last10": [{"d": x["d"], "o": x["o"], "h": x["h"], "pf": x["pf"], "pa": x["pa"]} for x in l10],
        }
    return out


def main() -> int:
    now_utc = dt.datetime.now(dt.timezone.utc)
    today_cst = get_chi_today()
    print(f"[NFL Brain] Building SOS Ridge & Player Props Brain for {today_cst.isoformat()}")

    games = fetch_season_games(today_cst)
    print(f"[NFL Brain] Loaded {len(games)} completed NFL games.")
    if len(games) < 32:
        print("[NFL Brain] Not enough completed games yet; keeping existing brain file.", file=sys.stderr)
        return 0

    teams = sorted({g["home"] for g in games} | {g["away"] for g in games})
    ref_date = today_cst - dt.timedelta(days=1)

    sos_raw, hca_raw = fit_sos_margin_ridge(games, teams, ref_date)
    sos_off, sos_def, league_ppg = fit_sos_off_def_ridge(games, teams, ref_date)
    backtest = run_walk_forward_backtest(games, teams)
    m_scale = float(backtest.get("marginScale") or 1.0)
    emp_hca = round(max(0.8, min(3.2, hca_raw * m_scale)), 2)

    players, team_recent_gp = fetch_recent_players(games, max_games=160)
    team_map = build_team_summary(games, teams, sos_raw, sos_off, sos_def, m_scale, today_cst)

    payload = {
        "version": "4.7.0",
        "sport": "NFL",
        "generatedAt": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "dateIso": today_cst.isoformat(),
        "gamesAnalyzed": len(games),
        "leaguePpg": league_ppg,
        "marginScale": m_scale,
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
        f"[NFL Brain] Saved {OUT_PATH} ({OUT_PATH.stat().st_size} bytes) | "
        f"Teams={len(team_map)} Players={len(players)} | HCA={emp_hca} scale={m_scale} | "
        f"Backtest ({backtest['games']}g): Acc={backtest['accuracy']} Brier={backtest['brier']} MAE={backtest['marginMae']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
