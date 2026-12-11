"""Prospective comparisons of the independent score and player candidates."""

from collections import defaultdict
from datetime import timedelta
from statistics import mean

from pipeline.common import stamp
from pipeline.ledger.disagreements import GAME_LINES
from pipeline.ledger.journal import MAX_CANDIDATE_AGE
from pipeline.ledger.large_gaps import PRIMARY_SIDES, QUOTE_MAX_AGE, _probabilities, _settlement, _time
from pipeline.ledger.metrics import score
from pipeline.models.props import is_yes

VERSION = "independent-forecast-v2"
MIN_GAMES = 50
MIN_GAP = .10
METHODS = ("candidate", "live", "polymarket")
PROP_STAT_SOURCES = ("official_game_book", "verified_game_end_stats")


def _comparison_side(market):
    family, category = market.get("family"), market.get("category")
    sides = market.get("sides") or ()
    keys = {side.get("key") for side in sides}
    if not family or len(sides) != 2 or None in keys or market.get("main") is not True:
        return None
    if category == "game_lines" and not market.get("regulation_only") and keys == GAME_LINES.get(family):
        return PRIMARY_SIDES[family]
    if category == "player_props" and len(keys) == 2:
        yes = [side["key"] for side in sides if is_yes(side)]
        if len(yes) == 1:
            return yes[0]
    return None


def trial_receipt(markets, forecasts, captured, ready):
    """Keep the candidate on the same contract and side quoted in the live receipt."""
    if not forecasts or ready < captured:
        return None
    rows = {}
    for market in markets:
        market_id = str(market.get("id") or "")
        primary = _comparison_side(market)
        if not market_id or not primary or primary not in forecasts.get(market_id, {}):
            continue
        candidate = forecasts[market_id][primary]
        if type(candidate) in (int, float) and 0 <= candidate <= 1:
            rows[market_id] = {"side": primary, "probability": candidate}
    if rows:
        return {"version": VERSION, "captured_at": stamp(captured), "ready_at": stamp(ready), "markets": rows}
    return None


def _entries(frozen, grades, final):
    game = frozen["game"]
    receipt = game.get("independent_trial") or {}
    capture, cutoff, start = (_time(frozen.get(key)) for key in ("captured_at", "cutoff", "scheduled_start"))
    ready = _time(receipt.get("ready_at"))
    if (frozen.get("status") != "FROZEN" or receipt.get("version") != VERSION
            or capture is None or cutoff is None or ready is None or start is None
            or receipt.get("captured_at") != frozen.get("captured_at")
            or not cutoff - MAX_CANDIDATE_AGE <= capture <= ready <= cutoff < start
            or str(game.get("id")) != str(frozen.get("game_id")) or _time(game.get("start")) != start
            or game.get("sport") != frozen.get("sport")):
        return
    markets = {str(market["id"]): market for market in game.get("markets", ()) if market.get("id")}
    lines = defaultdict(int)
    for market in markets.values():
        if market.get("category") == "game_lines" and _comparison_side(market):
            lines[market["family"]] += 1
    for identifier, candidate in (receipt.get("markets") or {}).items():
        market = markets.get(identifier)
        if not market or (primary := _comparison_side(market)) is None or primary != candidate.get("side"):
            continue
        if market["category"] == "game_lines" and lines[market["family"]] != 1:
            continue
        quoted = _time(market.get("quoted_at"))
        if (quoted is None or not timedelta(0) <= capture - quoted.replace(microsecond=0) <= QUOTE_MAX_AGE
                or (market.get("quote") or {}).get("status") != "two_sided"):
            continue
        sides = {side["key"]: side for side in market["sides"]}
        if not all(_probabilities(sides, field) for field in ("model", "face")):
            continue
        probability = candidate.get("probability")
        if type(probability) not in (int, float) or not 0 <= probability <= 1:
            continue
        stat_sources = PROP_STAT_SOURCES if market["category"] == "player_props" else ()
        decisions, _, outcome = _settlement(grades, identifier, sides.keys(), primary, start,
                                            official_stat_sources=stat_sources)
        if decisions == "settled":
            if final is None:
                decisions = "pending"
            elif (str(final.get("id")) != str(game["id"]) or final.get("sport") != game["sport"]
                    or _time(final.get("start")) != start or final.get("score") != grades.get("actual")
                    or any(not (game.get(side) or {}).get("id") or
                           str((final.get(side) or {}).get("id")) != str(game[side]["id"]) for side in ("away", "home"))):
                decisions = "excluded"
        key = game["sport"], market["category"], market["family"]
        values = {"candidate": probability, "live": sides[primary]["model"], "polymarket": sides[primary]["face"]}
        yield key, str(game["id"]), identifier, decisions, outcome, values


def _summary(games):
    games = [group for group in games if group]
    metrics = {}
    for method in METHODS:
        scores = [score([(values[method], outcome) for outcome, values in group])
                  for group in games]
        metrics[method] = {name: mean(row[name] for row in scores) if scores else None
                           for name in ("brier", "log_loss")}
    return {"settled_games": len(games), "settled_contracts": sum(map(len, games)), "metrics": metrics}


def independent_trial_scorecard(entries):
    coverage = defaultdict(dict)
    settled = defaultdict(lambda: defaultdict(dict))
    for frozen, grades, final in entries:
        for key, game_id, identifier, status, outcome, values in _entries(frozen, grades, final):
            coverage[key][game_id, identifier] = status
            if status == "settled":
                settled[key][game_id][identifier] = outcome, values
    output = []
    for (sport, category, family), seen in sorted(coverage.items()):
        games = settled[sport, category, family]
        # Give each game equal weight so multiple player thresholds cannot inflate the gate.
        results = _summary(group.values() for group in games.values())
        large = _summary([row for row in group.values()
                          if abs(row[1]["candidate"] - row[1]["polymarket"]) + 1e-12 >= MIN_GAP]
                         for group in games.values())
        output.append({"version": VERSION, "sport": sport, "category": category, "family": family,
                       "status": "review" if len(games) >= MIN_GAMES else "collecting",
                       "gate_games": min(MIN_GAMES, len(games)), "min_games": MIN_GAMES,
                       "forecast_games": len({game_id for game_id, _ in seen}),
                       "forecast_contracts": len(seen), "pending_contracts": list(seen.values()).count("pending"),
                       "excluded_contracts": list(seen.values()).count("excluded"),
                       **results, "large_gaps": {"min_gap_pp": round(100 * MIN_GAP), **large}})
    return output
