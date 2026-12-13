"""Pick and grade one immutable Play of the Day on the exact advertised contract."""

from collections import Counter, defaultdict
from datetime import date, timedelta
import math

from pipeline.common import CT, SPORTS, day, instant, stamp
from pipeline.ledger.journal import FREEZE_LEAD, Journal
from pipeline.ledger.observations import pregame_start
from pipeline.ledger.official_cohort import RESULT_MODEL_VERSIONS, sides_use_model
from pipeline.ledger.settlement import grade_market
from pipeline.models.props import _protected, identity

FIRST_HOUR_CT = 9
FRESHNESS = timedelta(minutes=10)
NEAR_EVEN = .05
MAX_BBO_WIDTH = .15
LINE_SIDES = {"moneyline": {"home", "away"}, "spread": {"home", "away"}, "total": {"over", "under"}}
GRADES = {"WIN": "wins", "LOSS": "losses", "PUSH": "pushes", "VOID": "voids",
          "SPLIT": "splits", "PENDING": "pending"}
MAIN_GAME_LINES = {"polymarket_main_line", "polymarket_primary_market", "single_listed_full_game_line"}
MAIN_PROPS = {"player_rung_closest_to_even", "listed_player_contract"}
TERMINAL_STATUSES = {"final", "canceled", "cancelled", "postponed"}
TEAM_FIELDS = ("id", "name", "abbr", "logo")


def _path(journal, collection, day_key):
    date_key = date.fromisoformat(day_key)
    return journal.root / "ledger" / collection / f"{date_key.year:04}" / f"{date_key:%m-%d}.json"


def _time(value):
    try:
        return instant(value) if value else None
    except (TypeError, ValueError, OverflowError):
        return None


def _fresh(value, observed):
    captured = _time(value)
    return captured is not None and timedelta() <= observed - captured <= FRESHNESS


def _valid_prices(sides, key):
    return (all(type(side.get(key)) in (int, float) and 0 <= side[key] <= 1 for side in sides)
            and math.isclose(sum(side[key] for side in sides), 1, abs_tol=1e-9, rel_tol=0))


def _credible_book(market, sides):
    quote = market.get("quote") or {}
    bid, ask = quote.get("bid"), quote.get("ask")
    if (quote.get("status") != "two_sided" or type(bid) not in (int, float) or type(ask) not in (int, float)
            or not 0 < bid <= ask < 1 or ask - bid > MAX_BBO_WIDTH + 1e-12
            or any(type(side.get("long")) is not bool for side in sides)
            or {side.get("long") for side in sides} != {True, False}):
        return False
    midpoint = (bid + ask) / 2
    return all(
        side.get("tradable") is not False and math.isclose(side["face"], midpoint if side["long"] else 1 - midpoint,
                                                         abs_tol=1e-9, rel_tol=0)
        for side in sides
    )


def _market_group(game, market, observed):
    category, family = market.get("category"), market.get("family")
    version = RESULT_MODEL_VERSIONS.get(category)
    sides = market.get("sides") or []
    keys = {side.get("key") for side in sides}
    # Ordinary cancellation and DNP fallback terms can pay a void. An active
    # protection, ranked split, or fair-price exact line has a different payoff.
    if (not version or not market.get("id") or not market.get("slug") or market.get("main") is not True
            or not sides_use_model(market, version) or market.get("regulation_only")
            or market.get("closed") or market.get("suspended") or market.get("active") is False
            or _protected(market) or market.get("split_on_tie") or market.get("exact_rule") == "fair_market"
            or not market.get("rules")
            or market.get("quote_source") not in {"event_best_bid_offer", "market_best_bid_offer"}
            or not _fresh(market.get("quoted_at"), observed)
            or len(sides) != 2 or not all(_valid_prices(sides, key) for key in ("model", "face"))
            or not _credible_book(market, sides)):
        return None
    if family in {"spread", "total"} and (
        type(market.get("line")) not in (int, float) or not math.isfinite(market["line"])
    ):
        return None
    if category == "game_lines":
        if (game.get("model_version") == version and keys == LINE_SIDES.get(family)
                and market.get("selection") in MAIN_GAME_LINES):
            return category, family
    elif (game["sport"] in {"NBA", "NFL"} and market.get("prop_status") == "ensemble"
          and keys == {"yes", "no"} and family and market.get("selection") in MAIN_PROPS
          and (player := identity(market.get("player_name")))):
        return category, family, market.get("player_team"), player
    return None


def _current_markets(game, observed):
    groups = defaultdict(list)
    for market in game.get("markets") or ():
        if (group := _market_group(game, market, observed)) is not None:
            groups[group].append(market)
    for group, markets in groups.items():
        if group[0] == "game_lines":
            if len(markets) == 1:
                yield markets[0]
        else:
            # Compare the actual offered main rungs before comparing their edge.
            yield min(markets, key=lambda row: (round(abs(row["sides"][0]["face"] - .5), 12), str(row["id"])))


def choose_daily_play(games, observed):
    """Select the biggest raw edge among official, near-even, same-day contracts."""
    observed = instant(observed)
    local = observed.astimezone(CT)
    if local.hour < FIRST_HOUR_CT:
        return None
    candidates = []
    for game in games:
        if (game.get("sport") not in SPORTS or game.get("status") != "upcoming" or not game.get("id")
                or not _fresh(game.get("captured_at"), observed) or day(game["start"]) != local.date()
                or observed >= pregame_start(game) - FREEZE_LEAD
                or not all((game.get(team) or {}).get("id") for team in ("away", "home"))):
            continue
        for market in _current_markets(game, observed):
            for side in market["sides"]:
                edge = side["model"] - side["face"]
                if abs(side["face"] - .5) <= NEAR_EVEN + 1e-12 and edge > 1e-12 and side.get("label"):
                    candidates.append((edge, game, market, side))
    if not candidates:
        return None
    edge, game, market, side = min(candidates, key=lambda row: (
        -round(row[0], 12), abs(row[3]["face"] - .5), row[1]["start"], row[1]["sport"],
        str(row[1]["id"]), str(row[2]["id"]), row[3]["key"],
    ))
    teams = {key: {field: game[key][field] for field in TEAM_FIELDS if game[key].get(field) is not None}
             for key in ("away", "home")}
    line = side.get("line")
    return {
        "date": local.date().isoformat(), "locked_at": stamp(observed), "captured_at": game["captured_at"],
        "quoted_at": market["quoted_at"], "sport": game["sport"], "game_id": str(game["id"]),
        "start": game["start"], **teams, "category": market["category"], "family": market["family"],
        "market_id": str(market["id"]), "market": market.get("label"), "side": side["key"], "label": side["label"],
        "player": market.get("player_name"), "line": line if line is not None else market.get("line"),
        "model": side["model"], "face": side["face"], "edge": edge,
        "contract": market,
    }


def lock_daily_play(journal, games, observed):
    """The serialized dashboard refresh writes at most one immutable receipt per Central date."""
    path = _path(journal, "daily_plays", day(observed).isoformat())
    if path.is_file():
        return Journal._read_record(path)
    pick = choose_daily_play(games, observed)
    return Journal._record(path, pick)["payload"] if pick else None


def daily_plays(journal):
    return journal.scan("daily_plays")


def daily_grade(journal, pick):
    return Journal._read_record(_path(journal, "daily_play_grades", pick["date"]))


def _fixture_matches(game, pick):
    return bool(game and game.get("sport") == pick["sport"] and str(game.get("id")) == pick["game_id"]
                and all(str((game.get(team) or {}).get("id")) == str(pick[team]["id"]) for team in ("away", "home")))


def _exact_time(game, pick):
    return _time(game.get("start")) == instant(pick["start"])


def _terms(contract):
    fields = ("id", "slug", "family", "category", "line", "operator", "player_id", "player_name", "player_team", "rules")
    return tuple(contract.get(field) for field in fields), {
        row.get("key"): (row.get("team_id"), row.get("line"), row.get("long")) for row in contract.get("sides", ())
    }


def _save_grade(journal, pick, grade, observed):
    if grade is None or str(grade.get("market_id")) != pick["market_id"]:
        return None
    side = (grade.get("sides") or {}).get(pick["side"]) or {}
    if side.get("grade") not in GRADES or side["grade"] == "PENDING":
        return None
    result = {"market_id": pick["market_id"], "side": pick["side"], "grade": side["grade"],
              "actual": grade.get("actual"), "source": grade.get("source"), "settled_at": stamp(observed)}
    return Journal._record(_path(journal, "daily_play_grades", pick["date"]), result)["payload"]


def grade_daily_play(journal, pick, details, settlement, observed):
    """Use an existing exact grade or independently settle today's immutable selection."""
    if already := daily_grade(journal, pick):
        return already
    fixture = {"sport": pick["sport"], "id": pick["game_id"], "start": pick["start"],
               "away": pick["away"], "home": pick["home"], "status": "upcoming"}
    market = pick["contract"]
    frozen = journal.at("frozen", fixture)
    if frozen and _fixture_matches(frozen["game"], pick) and _exact_time(frozen["game"], pick):
        exact = next((row for row in frozen["game"].get("markets", ()) if _terms(row) == _terms(market)), None)
        if exact:
            grade = (journal.grades(fixture) or {}).get("markets", {}).get(pick["market_id"])
            if saved := _save_grade(journal, pick, grade, observed):
                return saved
    game = details(fixture)
    if not _fixture_matches(game, pick) or game.get("status") not in TERMINAL_STATUSES:
        return None
    if _exact_time(game, pick):
        result = grade_market(game, market, allow_verified_box=bool(game.get("verified_final")))
        if saved := _save_grade(journal, pick, result, observed):
            return saved
    # Keep a changed start out of the real-score calculation. A settlement from
    # the exact market can still grade a contract that follows a rescheduled game.
    verified_game = game if _exact_time(game, pick) and game.get("verified_final") else {
        **fixture, "status": game["status"],
    }
    official = settlement(market["slug"])
    return _save_grade(journal, pick, grade_market(verified_game, market, official) if official else None, observed)


def daily_play_results(journal):
    plays = []
    for pick in reversed(list(daily_plays(journal))):
        grade = daily_grade(journal, pick) or {"grade": "PENDING"}
        plays.append({**{key: value for key, value in pick.items() if key != "contract"}, **grade})
    counts = Counter(row["grade"] for row in plays)
    return {"counts": {key: counts[grade] for grade, key in GRADES.items()}, "plays": plays}
