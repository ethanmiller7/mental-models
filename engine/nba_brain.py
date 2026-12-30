#!/usr/bin/env python3
"""
engine/nba_brain.py - Mental Models V4.4 Free Quant Brain (NBA)
Zero paid APIs, zero pip dependencies (pure Python 3 stdlib), runs on free GitHub Actions.

Computes from official public ESPN NBA scoreboards & boxscores:
  1) Recency-weighted Ridge SOS Net Rating, Offense PPG, Defense PPG & Empirical HCA
  2) Chronological out-of-sample walk-forward backtest + empirical margin/total sigmas
  3) Rolling 260-Game Player Profiles (PTS, REB, AST, 3PM, StdDevs, gpRecent/teamGpRecent)
  4) Team Last-10 Results (`last10`) + Player Last-10 Stat Logs (`last10`) for every prop!
Outputs compact JSON to: public/data/nba_brain.json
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

ESPN_NBA = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
USER_AGENT = "MentalModels-QuantBrain/4.7"
OUT_PATH = Path("public/data/nba_brain.json")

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
    "GS": "GSW", "GSW": "GSW",
    "NY": "NYK", "NYK": "NYK",
    "NO": "NOP", "NOP": "NOP",
    "SA": "SAS", "SAS": "SAS",
    "UTAH": "UTA", "UTA": "UTA",
    "WSH": "WAS", "WAS": "WAS",
    "PHO": "PHX", "PHX": "PHX",
    "BRK": "BKN", "BKN": "BKN",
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
    half_life_days: float = 42.0,
    ridge_lam: float = 3.5,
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
    XtX[k][k] += 10.0
    Xty[k] += 10.0 * 2.2

    beta = solve_linear_system(XtX, Xty)
    raw_r = beta[:k]
    mean_r = sum(raw_r) / max(1, k)
    ratings = {teams[i]: raw_r[i] - mean_r for i in range(k)}
    hca = max(0.8, min(3.8, beta[k]))
    return ratings, hca


def fit_sos_off_def_ridge(
    games: list[dict],
    teams: list[str],
    ref_date: dt.date,
    half_life_days: float = 42.0,
    ridge_lam: float = 4.0,
) -> tuple[dict[str, float], dict[str, float], float]:
    idx = {t: i for i, t in enumerate(teams)}
    k = len(teams)
    if not games:
        return {t: 113.5 for t in teams}, {t: 113.5 for t in teams}, 113.5

    lg_ppg = sum((g["home_score"] + g["away_score"]) / 2.0 for g in games) / len(games)
    dim = (2 * k) + 1
    XtX = [[0.0] * dim for _ in range(dim)]
    Xty = [0.0] * dim

    def add_obs(off_i: int, def_i: int, hc: float, pts: float, w: float):
        y = max(-30.0, min(30.0, pts - lg_ppg))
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
    XtX[2 * k][2 * k] += 10.0
    Xty[2 * k] += 10.0 * 1.1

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
    if len(ordered) < 100:
        return {"games": 0, "accuracy": None, "brier": None, "marginMae": None, "empSigmaMargin": 12.6, "empSigmaTotal": 15.2}

    by_date = defaultdict(list)
    for g in ordered:
        by_date[g["date_iso"]].append(g)
    dates = sorted(by_date.keys())

    history: list[dict] = []
    cached = None
    cached_hca = 2.2
    last_fit = -99
    preds: list[tuple[float, float]] = []

    for di, d_iso in enumerate(dates):
        day_g = by_date[d_iso]
        if len(history) >= 80:
            if cached is None or (di - last_fit) >= 3:
                ref_d = dt.date.fromisoformat(d_iso) - dt.timedelta(days=1)
                cached, cached_hca = fit_sos_margin_ridge(history, teams, ref_d)
                last_fit = di
            for g in day_g:
                hc = 0.0 if g.get("neutral") else cached_hca
                pm = cached.get(g["home"], 0.0) - cached.get(g["away"], 0.0) + hc
                preds.append((pm, float(g["margin"])))
        history.extend(day_g)

    if len(preds) < 40:
        return {"games": 0, "accuracy": None, "brier": None, "marginMae": None, "empSigmaMargin": 12.6, "empSigmaTotal": 15.2}

    n_eval = len(preds)
    sq_m = sum((y - p) ** 2 for p, y in preds)
    mae = sum(abs(y - p) for p, y in preds) / n_eval
    emp_sig = round(max(10.5, min(16.0, math.sqrt(sq_m / n_eval))), 2)

    sq_err = 0.0
    correct = 0
    for p, y in preds:
        ph = max(0.03, min(0.97, norm_cdf(p / emp_sig)))
        yb = 1.0 if y > 0 else 0.0
        sq_err += (ph - yb) ** 2
        if (ph >= 0.5 and yb == 1.0) or (ph < 0.5 and yb == 0.0):
            correct += 1

    totals = [g["home_score"] + g["away_score"] for g in ordered]
    mean_t = sum(totals) / len(totals)
    tot_var = sum((t - mean_t) ** 2 for t in totals) / max(1, len(totals) - 1)
    emp_sig_t = round(max(12.5, min(18.0, math.sqrt(tot_var) * 0.90)), 2)

    return {
        "games": n_eval,
        "accuracy": round(correct / n_eval, 4),
        "brier": round(sq_err / n_eval, 4),
        "marginMae": round(mae, 2),
        "empSigmaMargin": emp_sig,
        "empSigmaTotal": emp_sig_t,
    }


def fetch_season_games(today: dt.date) -> list[dict]:
    season_start_year = today.year if today.month >= 10 else today.year - 1
    start_date = dt.date(season_start_year, 10, 18)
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
        j = fetch_json(f"{ESPN_NBA}/scoreboard?dates={ymd}")
        if not j or not isinstance(j.get("events"), list):
            return []
        out = []
        for ev in j["events"]:
            st_num = int((ev.get("season") or {}).get("type") or 2)
            if st_num == 1:  # skip preseason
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
                "neutral": bool(comp.get("neutralSite", False)),
            })
        return out

    games = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
        for res in ex.map(fetch_day, dates):
            games.extend(res)

    seen = {g["espn_id"]: g for g in games}
    return sorted(seen.values(), key=lambda x: (x["date_iso"], x["espn_id"]))


def parse_min(v) -> float:
    s = str(v or "").strip()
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


def parse_made(v) -> float:
    s = str(v or "").strip()
    if not s or s == "--":
        return 0.0
    if "-" in s:
        s = s.split("-")[0]
    try:
        return float(s)
    except Exception:
        return 0.0


def fetch_recent_players(games: list[dict], max_games: int = 260) -> tuple[dict, dict]:
    recent = games[-max_games:]
    ir_win_ids = {g["espn_id"] for g in games[-140:]}
    team_recent_gp = defaultdict(int)
    for g in games[-140:]:
        team_recent_gp[g["home"]] += 1
        team_recent_gp[g["away"]] += 1

    def fetch_box(g: dict) -> list[dict]:
        j = fetch_json(f"{ESPN_NBA}/summary?event={g['espn_id']}", timeout=12, retries=1)
        if not j:
            return []
        rows_out = []
        for tm in (j.get("boxscore", {}).get("players") or []):
            t_ab = canon_abbr(tm.get("team", {}).get("abbreviation", ""))
            opp_ab = g["away"] if t_ab == g["home"] else g["home"]
            for grp in (tm.get("statistics") or []):
                labels = [str(x).upper() for x in (grp.get("labels") or grp.get("names") or [])]
                i_min = labels.index("MIN") if "MIN" in labels else -1
                i_pts = labels.index("PTS") if "PTS" in labels else -1
                i_reb = labels.index("REB") if "REB" in labels else -1
                i_ast = labels.index("AST") if "AST" in labels else -1
                i_stl = labels.index("STL") if "STL" in labels else -1
                i_blk = labels.index("BLK") if "BLK" in labels else -1
                i_3pt = next((k for k, lb in enumerate(labels) if lb in ("3PT", "3PM")), -1)
                if i_pts < 0:
                    continue

                for row in (grp.get("athletes") or []):
                    if row.get("didNotPlay"):
                        continue
                    ath = row.get("athlete") or {}
                    nm = str(ath.get("displayName") or ath.get("shortName") or "").strip()
                    st = row.get("stats") or []
                    if not nm or not st:
                        continue
                    mins = parse_min(st[i_min]) if 0 <= i_min < len(st) else 0.0
                    if mins < 4.0:
                        continue
                    def get_n(idx_c: int) -> float:
                        if idx_c < 0 or idx_c >= len(st):
                            return 0.0
                        try:
                            return float(st[idx_c])
                        except Exception:
                            return 0.0
                    pts = get_n(i_pts)
                    reb = get_n(i_reb)
                    ast = get_n(i_ast)
                    stl = get_n(i_stl)
                    blk = get_n(i_blk)
                    tpm = parse_made(st[i_3pt]) if 0 <= i_3pt < len(st) else 0.0
                    cats10 = sum(1 for v in (pts, reb, ast, stl, blk) if v >= 10)
                    rows_out.append({
                        "date_iso": g["date_iso"],
                        "in_ir_win": g["espn_id"] in ir_win_ids,
                        "id": str(ath.get("id") or ""),
                        "name": nm,
                        "key": norm_name(nm),
                        "pos": str(ath.get("position", {}).get("abbreviation", "")),
                        "team": t_ab,
                        "opp": opp_ab,
                        "min": mins,
                        "pts": pts,
                        "reb": reb,
                        "ast": ast,
                        "tpm": tpm,
                        "dd": 1 if cats10 >= 2 else 0,
                        "td": 1 if cats10 >= 3 else 0,
                    })
        return rows_out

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

        def s_std(field: str, floor_v: float) -> float:
            vals = [x[field] for x in logs]
            m = sum(vals) / gp
            v = sum((x - m) ** 2 for x in vals) / max(1, gp - 1)
            return round(max(floor_v, math.sqrt(v)), 2)

        pts = round(b_avg("pts"), 1)
        reb = round(b_avg("reb"), 1)
        ast = round(b_avg("ast"), 1)
        tpm = round(b_avg("tpm"), 2)
        if pts < 2.0 and reb < 1.5 and ast < 1.0:
            continue

        last10 = [
            {
                "d": x["date_iso"][5:],
                "o": x["opp"],
                "pts": int(round(x["pts"])),
                "reb": int(round(x["reb"])),
                "ast": int(round(x["ast"])),
                "tpm": int(round(x["tpm"])),
                "pra": int(round(x["pts"] + x["reb"] + x["ast"])),
                "dd": x["dd"],
                "td": x["td"],
            }
            for x in logs[-10:]
        ]

        hist = [
            [int(round(x["pts"])), int(round(x["reb"])), int(round(x["ast"])), int(round(x["tpm"])), x["dd"], x["td"]]
            for x in logs
        ]
        profiles[pk] = {
            "id": last.get("id", ""),
            "name": last["name"],
            "pos": last["pos"],
            "team": last["team"],
            "min": round(sum(x.get("min", 0.0) for x in logs) / gp, 1),
            "pts": pts,
            "reb": reb,
            "ast": ast,
            "tpm": tpm,
            "ptsStd": s_std("pts", 4.5),
            "rebStd": s_std("reb", 2.0),
            "astStd": s_std("ast", 1.8),
            "gpTotal": gp,
            "gpRecent": gp_ir,
            "teamGpRecent": team_gp,
            "last10": last10,
            "hist": hist,
        }

    return profiles, dict(team_recent_gp)


def build_team_summary(games: list[dict], teams: list[str], sos_net: dict, sos_off: dict, sos_def: dict, today: dt.date) -> dict:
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
        l10 = tg[-10:]
        g4d = sum(1 for x in tg if 0 < (today - x["date_obj"]).days <= 4)
        out[t] = {
            "gp": len(tg),
            "sosNet": round(sos_net.get(t, 0.0), 2),
            "sosOff": sos_off.get(t, 113.5),
            "sosDef": sos_def.get(t, 113.5),
            "l10Pct": round(sum(1 for x in l10 if x["m"] > 0) / max(1, len(l10)), 3),
            "gamesLast4d": g4d,
            "last10": [{"d": x["d"], "o": x["o"], "h": x["h"], "pf": x["pf"], "pa": x["pa"]} for x in l10],
        }
    return out


def main() -> int:
    now_utc = dt.datetime.now(dt.timezone.utc)
    today_cst = get_chi_today()
    print(f"[NBA Brain] Building SOS Ridge, Player Props & Last-10 Brain for {today_cst.isoformat()}")

    games = fetch_season_games(today_cst)
    print(f"[NBA Brain] Loaded {len(games)} completed NBA games.")
    if len(games) < 40:
        print("[NBA Brain] Not enough completed games yet; keeping existing brain file.", file=sys.stderr)
        return 0

    teams = sorted({g["home"] for g in games} | {g["away"] for g in games})
    ref_date = today_cst - dt.timedelta(days=1)

    sos_raw, hca_raw = fit_sos_margin_ridge(games, teams, ref_date)
    sos_off, sos_def, league_ppg = fit_sos_off_def_ridge(games, teams, ref_date)
    backtest = run_walk_forward_backtest(games, teams)
    emp_hca = round(hca_raw, 2)

    players, team_recent_gp = fetch_recent_players(games, max_games=260)
    team_map = build_team_summary(games, teams, sos_raw, sos_off, sos_def, today_cst)

    payload = {
        "version": "4.7.0",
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
        f"Teams={len(team_map)} Players={len(players)} | HCA={emp_hca} | "
        f"Backtest ({backtest['games']}g): Acc={backtest['accuracy']} Brier={backtest['brier']} MAE={backtest['marginMae']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
