"""Compare opposite favorites on the same frozen main game line."""

from collections import defaultdict
import math


GAME_LINES = {"moneyline": {"away", "home"}, "spread": {"away", "home"}, "total": {"over", "under"}}
RESULTS = {
    ("WIN", "LOSS"): "model_wins",
    ("LOSS", "WIN"): "polymarket_wins",
    ("PUSH", "PUSH"): "pushes",
    ("VOID", "VOID"): "voids",
    ("SPLIT", "SPLIT"): "splits",
}
VERIFIED_SOURCES = {"verified_final_score", "polymarket_us"}
SAMPLE_SIZE = 8


def _probability(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1


def _favorite(chances):
    if not all(_probability(chance) for chance in chances.values()):
        return None
    leaders = [side for side, chance in chances.items() if chance > .5]
    return leaders[0] if len(leaders) == 1 else None


def _public_team(team):
    return {key: team[key] for key in ("id", "name", "abbr", "abbreviation", "logo", "logo_url") if team.get(key)}


def _label(game, market, side):
    key = side["key"]
    if key in {"home", "away"}:
        team = game[key]
        name = team.get("abbr") or team.get("abbreviation") or team.get("name") or key.title()
        if market["family"] == "moneyline":
            return name
        line = side.get("line")
        if isinstance(line, (int, float)) and math.isfinite(line):
            return f"{name} {line:+g}"
    return side.get("label") or key.title()


def _result(grades, market_id, family, model, polymarket):
    grade = grades.get("markets", {}).get(market_id, {})
    score = grades.get("actual")
    verified_tie = (family == "moneyline" and grades.get("verified_final") is True and isinstance(score, dict)
                    and all(isinstance(score.get(side), (int, float)) and not isinstance(score[side], bool)
                            and math.isfinite(score[side]) for side in ("home", "away"))
                    and score["home"] == score["away"])
    if verified_tie:
        return "pushes", score
    if grade.get("source") not in VERIFIED_SOURCES:
        return "pending", None
    sides = grade.get("sides", {})
    outcomes = tuple(sides.get(key, {}).get("grade") for key in (model, polymarket))
    return RESULTS.get(outcomes, "pending"), grade.get("actual") or (score if grades.get("verified_final") else None)


def disagreement_entries(frozen, grades):
    """Return at most one archived comparison per game and line family."""
    if frozen.get("status") != "FROZEN" or not frozen.get("captured_at"):
        return []
    game = frozen["game"]
    markets = defaultdict(list)
    for market in game.get("markets", ()):
        family = market.get("family")
        if family in GAME_LINES and market.get("main") is not False:
            markets[family].append(market)
    entries = []
    for family, candidates in markets.items():
        if len(candidates) != 1:
            continue
        market, = candidates
        if not market.get("id") or (family == "moneyline" and market.get("regulation_only")):
            continue
        sides = market.get("sides", ())
        by_key = {side.get("key"): side for side in sides}
        if len(sides) != 2 or by_key.keys() != GAME_LINES[family]:
            continue
        market_id = str(market["id"])
        midpoint = {key: side.get("face") for key, side in by_key.items()}
        if family == "moneyline":
            projection = game.get("projection") or {}
            model = {key: projection.get(f"{key}_win") for key in by_key}
        else:
            model = {key: side.get("model") for key, side in by_key.items()}
        model_side, market_side = _favorite(model), _favorite(midpoint)
        if not model_side or not market_side or model_side == market_side:
            continue
        result, actual = _result(grades, market_id, family, model_side, market_side)
        entries.append({
            "sport": game["sport"], "game_id": str(game["id"]), "start": frozen["scheduled_start"],
            "captured_at": frozen["captured_at"], "away": _public_team(game["away"]), "home": _public_team(game["home"]),
            "market_id": market_id, "market": market.get("label"), "family": family,
            "model": {"side": model_side, "label": _label(game, market, by_key[model_side]), "chance": model[model_side]},
            "polymarket": {"side": market_side, "label": _label(game, market, by_key[market_side]), "chance": midpoint[market_side]},
            "result": result, "actual": actual,
        })
    return entries


def disagreement_scorecard(entries):
    """Summarize coverage and sporting outcomes by sport and line family."""
    sports = {}
    seen = set()
    for entry in sorted(entries, key=lambda row: (row["start"], row["game_id"]), reverse=True):
        key = (entry["sport"], entry["game_id"], entry["family"])
        if key in seen:
            continue
        seen.add(key)
        tracks = sports.setdefault(entry["sport"], {})
        if entry["family"] not in tracks:
            tracks[entry["family"]] = {**dict.fromkeys((*RESULTS.values(), "pending", "games"), 0), "sample": []}
        track = tracks[entry["family"]]
        track["games"] += 1
        track[entry["result"]] += 1
        if len(track["sample"]) < SAMPLE_SIZE:
            track["sample"].append(entry)
    return sports
