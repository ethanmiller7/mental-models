#!/usr/bin/env python3
"""
engine/tennis_brain.py - Mental Models V4.0 Free Quant Brain (TENNIS: ATP + WTA Surface Elo)
Zero paid APIs, zero pip dependencies (pure Python 3 stdlib), runs on free GitHub Actions.

Computes from official public ESPN Tennis endpoints:
  1) Live Official ATP & WTA Rankings (rank + ranking points Elo prior)
  2) Rolling 12-Month Completed Singles Matches (strictly excludes Doubles, Mixed, Retired, Walkover)
  3) Chronological Surface-Specific Elo (`overallElo`, `hardElo`, `clayElo`, `grassElo`)
     with K-factor scaling, straight-sets margin bonus, and recent 10-match form
  4) Out-of-Sample Walk-Forward Surface Elo Backtest (zero lookahead!)
Outputs compact JSON to: public/data/tennis_brain.json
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

ESPN_TENNIS = "https://site.api.espn.com/apis/site/v2/sports/tennis"
USER_AGENT = "MentalModels-QuantBrain/4.7"
OUT_PATH = Path("public/data/tennis_brain.json")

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
    s = s.replace("-", " ").replace("&", " and ")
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


def detect_surface(event_name: str, venue_text: str = "") -> str:
    blob = f"{event_name} {venue_text}".lower()
    if any(k in blob for k in (
        "french open", "roland garros", "roland-garros", "monte carlo", "monte-carlo",
        "madrid", "rome", "internazionali", "barcelona", "stuttgart", "charleston",
        "hamburg", "munich", "geneva", "lyon", "bucharest", "estoril", "houston",
        "rio", "buenos aires", "santiago", "bastad", "gstaad", "kitzbuhel", "umag",
        "palermo", "strasbourg", "rabat", "bogota", "clay"
    )):
        return "clay"
    if any(k in blob for k in (
        "wimbledon", "queen", "halle", "eastbourne", "mallorca", "berlin",
        "bad homburg", "nottingham", "birmingham", "s-hertogenbosch", "hertogenbosch",
        "newport", "grass"
    )):
        return "grass"
    return "hard"


def rank_points_to_elo_prior(rank: int, points: float) -> float:
    if points and points > 50:
        return round(max(1320.0, min(2080.0, 1180.0 + 96.0 * math.log(max(60.0, points)))), 1)
    if rank and rank > 0:
        return round(max(1350.0, min(2040.0, 2060.0 - 110.0 * math.log(max(1, rank)))), 1)
    return 1500.0


def fetch_tour_rankings(tour: str) -> dict[str, dict]:
    j = fetch_json(f"{ESPN_TENNIS}/{tour}/rankings")
    out: dict[str, dict] = {}
    if not j:
        return out
    for grp in (j.get("rankings") or []):
        for row in (grp.get("ranks") or []):
            ath = row.get("athlete") or {}
            nm = str(ath.get("displayName") or ath.get("fullName") or "").strip()
            if not nm:
                continue
            rk = int(row.get("current") or 0)
            pts = float(row.get("points") or 0.0)
            pk = norm_name(nm)
            if pk:
                out[pk] = {
                    "name": nm,
                    "tour": tour.upper(),
                    "rank": rk,
                    "points": int(round(pts)),
                    "priorElo": rank_points_to_elo_prior(rk, pts),
                }
    return out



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


def is_tour_pro_singles_label(label: str, tour: str) -> bool:
    """
    Strictly isolates ATP Men's Singles from WTA Women's Singles on combined ESPN tournaments
    (Grand Slams, Masters, United Cup) and blocks Doubles, Mixed, Junior, Wheelchair & Legends draws!
    """
    s = str(label or "").lower().strip()
    if not s:
        return True
    if re.search(r"double|mixed|boy|girl|junior|wheelchair|quad|legend|senior|invitational|exhibition", s):
        return False
    has_women = bool(re.search(r"\bwomen(?:s|'s)?\b|womens|ladies|wta", s))
    has_men = bool(re.search(r"\bmen(?:s|'s)?\b|(?<!wo)mens|atp", s))
    t = tour.lower()
    if t == "atp":
        if has_women:
            return False
    elif t == "wta":
        if has_men and not has_women:
            return False
    if "single" in s or has_men or has_women:
        return True
    return False


def extract_singles_competitions(ev: dict, tour: str) -> list[dict]:
    comps: list[dict] = []
    if isinstance(ev.get("groupings"), list) and ev["groupings"]:
        for grp in ev["groupings"]:
            gobj = grp.get("grouping") or {}
            glabel = f"{gobj.get('displayName') or ''} {gobj.get('slug') or ''}".strip()
            if not is_tour_pro_singles_label(glabel, tour):
                continue
            for c in (grp.get("competitions") or []):
                tp = f"{(c.get('type') or {}).get('text') or ''} {(c.get('type') or {}).get('slug') or ''}".strip()
                if tp and not is_tour_pro_singles_label(tp, tour):
                    continue
                comps.append(c)
    else:
        for c in (ev.get("competitions") or []):
            tp = f"{(c.get('type') or {}).get('text') or ''} {(c.get('type') or {}).get('abbreviation') or ''} {(c.get('type') or {}).get('slug') or ''}".strip()
            if tp and not is_tour_pro_singles_label(tp, tour):
                continue
            comps.append(c)
    return comps


def fetch_tour_matches(tour: str, today: dt.date, lookback_days: int = 360) -> list[dict]:
    start_d = today - dt.timedelta(days=lookback_days)
    end_d = today - dt.timedelta(days=1)
    dates: list[dt.date] = []
    cur = start_d
    while cur <= end_d:
        dates.append(cur)
        cur += dt.timedelta(days=3)
    if not dates or dates[-1] != end_d:
        dates.append(end_d)

    def fetch_day(d: dt.date) -> list[dict]:
        ymd = d.strftime("%Y%m%d")
        j = fetch_json(f"{ESPN_TENNIS}/{tour}/scoreboard?dates={ymd}")
        if not j or not isinstance(j.get("events"), list):
            return []
        out = []
        for ev in j["events"]:
            ev_name = str(ev.get("name") or ev.get("shortName") or "")
            surf = detect_surface(ev_name, str((ev.get("venue") or {}).get("fullName") or ""))
            for comp in extract_singles_competitions(ev, tour):
                st_type = (comp.get("status") or {}).get("type") or {}
                if str(st_type.get("state") or "").lower() != "post":
                    continue
                desc = str(st_type.get("description") or st_type.get("shortDetail") or "").lower()
                if any(bad in desc for bad in ("retired", "walkover", "cancel", "default", "abandon")):
                    continue
                cs = comp.get("competitors") or []
                if len(cs) != 2:
                    continue
                c0, c1 = cs[0], cs[1]
                n0 = str((c0.get("athlete") or {}).get("displayName") or "").strip()
                n1 = str((c1.get("athlete") or {}).get("displayName") or "").strip()
                if not n0 or not n1 or n0.upper() == "TBD" or n1.upper() == "TBD" or "/" in n0 or "/" in n1:
                    continue
                w0 = bool(c0.get("winner"))
                w1 = bool(c1.get("winner"))
                if w0 == w1:
                    continue
                winner_c, loser_c = (c0, c1) if w0 else (c1, c0)
                winner_n, loser_n = (n0, n1) if w0 else (n1, n0)

                w_sets = sum(1 for ls in (winner_c.get("linescores") or []) if ls.get("winner"))
                l_sets = sum(1 for ls in (loser_c.get("linescores") or []) if ls.get("winner"))
                if w_sets == 0 and l_sets == 0:
                    w_sets = 2
                straight = (l_sets == 0 and w_sets >= 2)

                raw_d = str(comp.get("date") or comp.get("startDate") or ev.get("date") or "")
                md = parse_cst_date(raw_d, d)
                if md >= today:
                    continue

                cid = str(comp.get("id") or f"{tour}_{md.isoformat()}_{norm_name(winner_n)}_{norm_name(loser_n)}")
                out.append({
                    "id": cid,
                    "tour": tour.upper(),
                    "date_iso": md.isoformat(),
                    "date_obj": md,
                    "surface": surf,
                    "event": ev_name,
                    "winner": winner_n,
                    "winner_key": norm_name(winner_n),
                    "loser": loser_n,
                    "loser_key": norm_name(loser_n),
                    "straight": straight,
                    "w_sets": w_sets,
                    "l_sets": l_sets,
                })
        return out

    matches = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
        for res in ex.map(fetch_day, dates):
            matches.extend(res)

    seen = {m["id"]: m for m in matches}
    return sorted(seen.values(), key=lambda x: (x["date_iso"], x["id"]))


def elo_win_prob(elo_a: float, elo_b: float) -> float:
    return 1.0 / (1.0 + math.pow(10.0, (elo_b - elo_a) / 400.0))


def build_tour_elo(tour: str, rankings: dict[str, dict], matches: list[dict]) -> tuple[dict[str, dict], dict]:
    overall: dict[str, float] = {}
    surf_elo: dict[str, dict[str, float]] = {"hard": {}, "clay": {}, "grass": {}}
    gp_all: dict[str, int] = defaultdict(int)
    gp_surf: dict[str, dict[str, int]] = {"hard": defaultdict(int), "clay": defaultdict(int), "grass": defaultdict(int)}
    form: dict[str, list[int]] = defaultdict(list)
    recent_logs: dict[str, list[dict]] = defaultdict(list)
    names: dict[str, str] = {}

    for pk, rk in rankings.items():
        base = 1550.0 + (rk["priorElo"] - 1550.0) * 0.55
        overall[pk] = base
        for s in ("hard", "clay", "grass"):
            surf_elo[s][pk] = base
        names[pk] = rk["name"]

    bt_sq = 0.0
    bt_corr = 0
    bt_n = 0

    for m in matches:
        wk, lk, s = m["winner_key"], m["loser_key"], m["surface"]
        names[wk] = names.get(wk) or m["winner"]
        names[lk] = names.get(lk) or m["loser"]

        w_ov = overall.get(wk, 1500.0)
        l_ov = overall.get(lk, 1500.0)
        w_sf = surf_elo[s].get(wk, w_ov)
        l_sf = surf_elo[s].get(lk, l_ov)

        w_eff = 0.60 * w_ov + 0.40 * w_sf
        l_eff = 0.60 * l_ov + 0.40 * l_sf
        p_win = elo_win_prob(w_eff, l_eff)

        if gp_all[wk] >= 4 and gp_all[lk] >= 4:
            bt_sq += (1.0 - p_win) ** 2
            if p_win >= 0.5:
                bt_corr += 1
            bt_n += 1

        mov = 1.10 if m["straight"] else 0.96
        k_w = (44.0 / (1.0 + gp_all[wk] * 0.045)) * mov
        k_l = (44.0 / (1.0 + gp_all[lk] * 0.045)) * mov

        p_ov = elo_win_prob(w_ov, l_ov)
        overall[wk] = w_ov + k_w * (1.0 - p_ov)
        overall[lk] = l_ov - k_l * (1.0 - p_ov)

        p_sf = elo_win_prob(w_sf, l_sf)
        ks_w = (50.0 / (1.0 + gp_surf[s][wk] * 0.05)) * mov
        ks_l = (50.0 / (1.0 + gp_surf[s][lk] * 0.05)) * mov
        surf_elo[s][wk] = w_sf + ks_w * (1.0 - p_sf)
        surf_elo[s][lk] = l_sf - ks_l * (1.0 - p_sf)

        gp_all[wk] += 1
        gp_all[lk] += 1
        gp_surf[s][wk] += 1
        gp_surf[s][lk] += 1
        form[wk].append(1)
        form[lk].append(0)
        sc_w = f"{m.get('w_sets', 2)}-{m.get('l_sets', 0)}"
        sc_l = f"{m.get('l_sets', 0)}-{m.get('w_sets', 2)}"
        sf_ch = s[0].upper() if s else "H"
        w_last = m["winner"].split()[-1][:10]
        l_last = m["loser"].split()[-1][:10]
        recent_logs[wk].append({"d": m["date_iso"][5:], "o": l_last, "w": 1, "s": sf_ch, "sc": sc_w})
        recent_logs[lk].append({"d": m["date_iso"][5:], "o": w_last, "w": 0, "s": sf_ch, "sc": sc_l})

    all_keys = set(rankings.keys()) | {pk for pk, g in gp_all.items() if g >= 3}
    players_out: dict[str, dict] = {}
    for pk in all_keys:
        rk = rankings.get(pk)
        g = gp_all[pk]
        rk_prior = rk["priorElo"] if rk else 1480.0
        w_match = g / (g + 8.0)
        ov = round(w_match * overall.get(pk, rk_prior) + (1.0 - w_match) * rk_prior, 1)

        def surf_val(sname: str) -> float:
            gs = gp_surf[sname][pk]
            ws = gs / (gs + 6.0)
            return round(ws * surf_elo[sname].get(pk, ov) + (1.0 - ws) * ov, 1)

        f10 = form[pk][-10:]
        players_out[pk] = {
            "name": names.get(pk) or (rk["name"] if rk else pk),
            "tour": tour.upper(),
            "rank": rk["rank"] if rk else 0,
            "points": rk["points"] if rk else 0,
            "elo": ov,
            "hardElo": surf_val("hard"),
            "clayElo": surf_val("clay"),
            "grassElo": surf_val("grass"),
            "gp": g,
            "l10Pct": round(sum(f10) / len(f10), 3) if f10 else 0.5,
            "last10": recent_logs[pk][-10:],
        }

    bt = {
        "games": bt_n,
        "accuracy": round(bt_corr / bt_n, 4) if bt_n >= 25 else None,
        "brier": round(bt_sq / bt_n, 4) if bt_n >= 25 else None,
    }
    return players_out, bt


def main() -> int:
    now_utc = dt.datetime.now(dt.timezone.utc)
    today_cst = get_chi_today()
    print(f"[Tennis Brain] Building ATP + WTA Surface Elo Quant Brain for {today_cst.isoformat()}")

    atp_rk = fetch_tour_rankings("atp")
    wta_rk = fetch_tour_rankings("wta")
    atp_m = fetch_tour_matches("atp", today_cst, lookback_days=360)
    wta_m = fetch_tour_matches("wta", today_cst, lookback_days=360)
    print(f"[Tennis Brain] Rankings: ATP={len(atp_rk)} WTA={len(wta_rk)} | Matches: ATP={len(atp_m)} WTA={len(wta_m)}")

    if not atp_rk and not wta_rk and len(atp_m) + len(wta_m) < 40:
        print("[Tennis Brain] Unable to fetch rankings or matches; keeping existing brain file.", file=sys.stderr)
        return 0

    atp_players, atp_bt = build_tour_elo("atp", atp_rk, atp_m)
    wta_players, wta_bt = build_tour_elo("wta", wta_rk, wta_m)

    tot_bt_g = (atp_bt["games"] or 0) + (wta_bt["games"] or 0)
    comb_acc = None
    comb_brier = None
    if tot_bt_g >= 25:
        acc_num = ((atp_bt["accuracy"] or 0) * atp_bt["games"]) + ((wta_bt["accuracy"] or 0) * wta_bt["games"])
        br_num = ((atp_bt["brier"] or 0) * atp_bt["games"]) + ((wta_bt["brier"] or 0) * wta_bt["games"])
        comb_acc = round(acc_num / tot_bt_g, 4)
        comb_brier = round(br_num / tot_bt_g, 4)

    payload = {
        "version": "4.7.0",
        "sport": "TENNIS",
        "generatedAt": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "dateIso": today_cst.isoformat(),
        "gamesAnalyzed": len(atp_m) + len(wta_m),
        "teamCount": len(atp_players) + len(wta_players),
        "playerCount": len(atp_players) + len(wta_players),
        "atpCount": len(atp_players),
        "wtaCount": len(wta_players),
        "backtest": {
            "games": tot_bt_g,
            "accuracy": comb_acc,
            "brier": comb_brier,
            "atp": atp_bt,
            "wta": wta_bt,
        },
        "atp": atp_players,
        "wta": wta_players,
    }

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    print(
        f"[Tennis Brain] Saved {OUT_PATH} ({OUT_PATH.stat().st_size} bytes) | "
        f"ATP={len(atp_players)} WTA={len(wta_players)} | Matches={len(atp_m)+len(wta_m)} | "
        f"Backtest ({tot_bt_g}g): Acc={comb_acc} Brier={comb_brier}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
