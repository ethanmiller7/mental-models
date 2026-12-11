"""Compare the live model with Polymarket on exact frozen game lines."""

from collections import defaultdict
from datetime import timedelta
import math

from pipeline.common import SPORTS, instant, stamp
from pipeline.ledger.disagreements import GAME_LINES, VERIFIED_SOURCES
from pipeline.ledger.journal import FREEZE_LEAD, MAX_CANDIDATE_AGE
from pipeline.ledger.metrics import score

MIN_GAP_PP = 10
RECENT_LIMIT = 5
QUOTE_MAX_AGE = timedelta(minutes=10)
PRIMARY_SIDES = {"moneyline": "home", "spread": "home", "total": "over"}


def _time(value):
    try:
        return instant(value)
    except (TypeError, ValueError):
        return None


def _probabilities(sides, field):
    values = [side.get(field) for side in sides.values()]
    return (all(type(value) in (int, float) and 0 <= value <= 1 for value in values)
            and math.isclose(sum(values), 1, rel_tol=0, abs_tol=1e-9))


def _settlement(grades, market_id, sides, primary, start, *, official_stat_sources=()):
    grade = (grades.get("markets") or {}).get(market_id)
    if grade is None:
        return "pending", None, None
    source = grade.get("source")
    if ((source not in VERIFIED_SOURCES and source not in official_stat_sources)
            or str(grade.get("market_id", market_id)) != market_id
            or (source != "polymarket_us" and grades.get("verified_final") is not True)):
        return "excluded", None, None
    results = grade.get("sides") or {}
    if results.keys() != sides or {row.get("grade") for row in results.values()} != {"WIN", "LOSS"}:
        return "excluded", None, None
    if any(type(row.get("payout")) not in (int, float) or row["payout"] != int(row["grade"] == "WIN")
           for row in results.values()):
        return "excluded", None, None
    settled = _time(grade.get("recorded_at") or (grades.get("recorded_at") if source != "polymarket_us" else None))
    if settled is None or settled < start:
        return "excluded", None, None
    return "settled", stamp(settled), int(results[primary]["grade"] == "WIN")


def large_gap_entries(frozen, grades):
    """Select one unambiguous contract per family from an eligible pregame freeze."""
    if frozen.get("status") != "FROZEN":
        return []
    captured = _time(frozen.get("captured_at"))
    start = _time(frozen.get("scheduled_start"))
    cutoff = _time(frozen.get("cutoff"))
    if captured is None or start is None or cutoff is None:
        return []
    cutoff = min(cutoff, start - FREEZE_LEAD)
    if not cutoff - MAX_CANDIDATE_AGE <= captured <= cutoff:
        return []
    game = frozen["game"]
    game_id, sport = str(game.get("id") or ""), game.get("sport")
    if (sport not in SPORTS or not game_id or game_id != str(frozen.get("game_id"))
            or frozen.get("sport") != sport or _time(game.get("start")) != start):
        return []
    by_family = defaultdict(list)
    for market in game.get("markets", ()):
        family = market.get("family")
        if market.get("category") == "game_lines" and family in GAME_LINES and market.get("main") is not False:
            by_family[family].append(market)
    entries = []
    for family, markets in by_family.items():
        if len(markets) != 1:
            continue
        market, = markets
        if not market.get("id") or market.get("regulation_only") or market.get("main") is not True:
            continue
        quoted = _time(market.get("quoted_at"))
        if (quoted is None or (market.get("quote") or {}).get("status") != "two_sided"
                or not timedelta(0) <= captured - quoted.replace(microsecond=0) <= QUOTE_MAX_AGE):
            continue
        rows = market.get("sides") or ()
        sides = {row.get("key"): row for row in rows}
        if len(rows) != 2 or sides.keys() != GAME_LINES[family]:
            continue
        if not all(_probabilities(sides, field) for field in ("model", "face")):
            continue
        primary = PRIMARY_SIDES[family]
        model, polymarket = sides[primary]["model"], sides[primary]["face"]
        if abs(model - polymarket) + 1e-12 < MIN_GAP_PP / 100:
            continue
        market_id = str(market["id"])
        status, settled_at, outcome = _settlement(grades, market_id, sides.keys(), primary, start)
        entries.append({"sport": sport, "family": family, "game_id": game_id, "market_id": market_id,
                        "side": primary, "captured_at": stamp(captured), "settled_at": settled_at,
                        "outcome": outcome, "model": model, "polymarket": polymarket, "status": status})
    return entries


def large_gap_scorecard(entries):
    """Report paired scores for decisive outcomes and separate unscored counts."""
    unique = {}
    ambiguous = set()
    for row in entries:
        key = (row["sport"], row["family"], row["game_id"])
        if unique.setdefault(key, row) != row:
            ambiguous.add(key)
    groups = defaultdict(list)
    for key, row in sorted(unique.items()):
        if key in ambiguous:
            row = {**row, "status": "excluded"}
        groups[key[:2]].append(row)

    result = {}
    for sport in SPORTS:
        result[sport] = {}
        for family in GAME_LINES:
            rows = groups[(sport, family)]
            settled = [row for row in rows if row["status"] == "settled"]
            recent = sorted(settled, key=lambda row: (row["settled_at"], row["game_id"]), reverse=True)
            summaries = {}
            for source in ("model", "polymarket"):
                values = score([(row[source], row["outcome"]) for row in settled])
                summaries[source] = {field: values[field] for field in ("brier", "log_loss")}
            result[sport][family] = {
                "games": len(rows), "settled": len(settled),
                "pending": sum(row["status"] == "pending" for row in rows),
                "excluded": sum(row["status"] == "excluded" for row in rows),
                **summaries, "recent": [{key: value for key, value in row.items() if key not in {"sport", "family", "status"}}
                                         for row in recent[:RECENT_LIMIT]],
            }
    return {"min_gap_pp": MIN_GAP_PP, "by_sport": result}
