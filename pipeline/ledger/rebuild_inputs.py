"""Coverage of sources and immutable forecast captures used in the rebuild."""

from collections import Counter, defaultdict
from datetime import timedelta

from pipeline.common import SPORTS, day, instant, stamp
from pipeline.ledger.journal import FREEZE_LEAD

FREEZE_DAYS = 7
CHECKS = ("schedule", "venue", "team_history", "pace", "efficiency", "availability", "rest", "travel",
          "roof", "weather", "quotes", "player_roles")
LINE_FAMILIES = ("moneyline", "spread", "total")
STATUSES = {"verified", "partial", "missing", "stale", "conflicting", "not_applicable"}
FREEZE_STATUSES = ("cutoff_elapsed", "frozen", "missed", "unrecorded", "rescheduled")
REMOVED = {"canceled", "cancelled", "postponed"}


def _time(value):
    try:
        return instant(value) if value else None
    except (TypeError, ValueError, OverflowError):
        return None


def _fixture(row, identifier, start_field):
    sport = row.get("sport")
    game_id = str(row.get(identifier) or "")
    start = _time(row.get(start_field))
    return (sport, game_id, start) if sport in SPORTS and game_id and start else None


def _status(value):
    return value if isinstance(value, str) and value in STATUSES else "unobserved"


def _probability(value):
    return type(value) in (int, float) and 0 <= value <= 1


def _two_sides(market, field):
    sides = market.get("sides") or ()
    return (len(sides) == 2 and len({side.get("key") for side in sides if side.get("key")}) == 2
            and all(_probability(side.get(field)) for side in sides))


def _quoted(market, capture):
    quoted = _time(market.get("quoted_at"))
    # Forecast capture is stored in whole seconds, while quotes keep fractions.
    if capture is None or quoted is None or not timedelta() <= capture - quoted.replace(microsecond=0) <= timedelta(minutes=10):
        return False
    return (market.get("quote") or {}).get("status") == "two_sided" and _two_sides(market, "face")


def _slate_coverage(fixtures, as_of):
    checks, lines, props = (defaultdict(Counter) for _ in range(3))
    upcoming = Counter()
    latest_capture = {}
    for (sport, _, start), game in fixtures.items():
        if game.get("status") != "upcoming" or as_of and start <= as_of:
            continue
        upcoming[sport] += 1
        report = game.get("pregame_inputs") or {}
        capture = _time(report.get("captured_at"))
        observed = (report.get("checks") or {}) if capture and capture < start and (not as_of or capture <= as_of) else {}
        if capture and observed and (sport not in latest_capture or capture > latest_capture[sport]):
            latest_capture[sport] = capture
        for name in CHECKS:
            status = (observed.get(name) or {}).get("status")
            if status is None and (name in {"roof", "weather"} and sport not in {"NFL", "CFB"}
                                  or name == "player_roles" and sport not in {"NBA", "NFL"}):
                status = "not_applicable"
            checks[sport, name][_status(status)] += 1
        quotes = (observed.get("quotes") or {}).get("markets") or {}
        for family in LINE_FAMILIES:
            lines[sport, family][_status((quotes.get(family) or {}).get("status"))] += 1
        if sport not in {"NBA", "NFL"}:
            continue
        forecast_at = _time(game.get("captured_at")) or capture
        forecast_observed = forecast_at is not None and forecast_at < start and (as_of is None or forecast_at <= as_of)
        seen = set()
        families = set()
        for market in game.get("markets") or ():
            market_id, family = market.get("id"), market.get("family")
            if (market.get("category") != "player_props" or market.get("main") is False
                    or not market_id or not isinstance(family, str) or not family or str(market_id) in seen):
                continue
            seen.add(str(market_id))
            families.add(family)
            counts = props[sport, family]
            counts["offered"] += 1
            counts["forecast_available"] += forecast_observed and market.get("prop_status") == "ensemble" and _two_sides(market, "model")
            counts["priced"] += _quoted(market, capture) if observed else False
        for family in families:
            props[sport, family]["games"] += 1
    return {sport: {
        "upcoming_games": upcoming[sport],
        "latest_input_at": stamp(latest_capture[sport]) if sport in latest_capture else None,
        "checks": {name: dict(checks[sport, name]) for name in CHECKS},
        "game_lines": {family: dict(lines[sport, family]) for family in LINE_FAMILIES},
        "props": {family: dict(counts) for (league, family), counts in sorted(props.items()) if league == sport},
    } for sport in SPORTS}


def _freeze_coverage(fixtures, frozen_records, as_of):
    sports = defaultdict(Counter)
    if as_of is None:
        return None, sports
    through = day(as_of)
    first = through - timedelta(days=FREEZE_DAYS - 1)

    def due(start):
        return first <= day(start) <= through and start - FREEZE_LEAD <= as_of

    current = defaultdict(set)
    records = defaultdict(set)
    for sport, game_id, start in fixtures:
        current[sport, game_id].add(start)
    changed = set()
    for row in frozen_records:
        key = _fixture(row, "game_id", "scheduled_start")
        if key is None or not due(key[2]):
            continue
        sport, game_id, start = key
        if current[sport, game_id] and start not in current[sport, game_id]:
            changed.add((sport, game_id))
            continue
        if row.get("status") in {"FROZEN", "MISSED"}:
            records[key].add(row["status"])
    keys = {key for key, game in fixtures.items() if due(key[2]) and game.get("status") not in REMOVED}
    keys.update(key for key in records if fixtures.get(key, {}).get("status") not in REMOVED)
    for sport, _ in changed:
        sports[sport]["rescheduled"] += 1
    for key in keys:
        counts = sports[key[0]]
        counts["cutoff_elapsed"] += 1
        statuses = records[key]
        result = next(iter(statuses)).lower() if len(statuses) == 1 else "unrecorded"
        counts[result] += 1
    return {"from": first.isoformat(), "through": through.isoformat()}, sports


def rebuild_input_report(slate_games, frozen_records, *, generated_at=None, checked_at=None):
    """Summarize verified inputs and every due fixture in the last seven Central dates.

    Take raw slate games so the per-contract quote timestamp and status remain available.
    Frozen records include missed captures even when those games have no Results rows.
    """
    generated, checked = _time(generated_at), _time(checked_at)
    as_of = max((value for value in (generated, checked) if value), default=None)
    fixtures = {key: game for game in slate_games if (key := _fixture(game, "id", "start")) is not None}
    by_sport = _slate_coverage(fixtures, as_of)
    window, freezes = _freeze_coverage(fixtures, frozen_records, as_of)
    for sport in SPORTS:
        by_sport[sport]["freeze"] = {key: freezes[sport][key] for key in FREEZE_STATUSES}
    if window is not None:
        window.update({key: sum(freezes[sport][key] for sport in SPORTS) for key in FREEZE_STATUSES})
    return {
        "as_of": stamp(as_of) if as_of else None,
        "freshness": {
            "slate_generated_at": stamp(generated) if generated else None,
            "broad_checked_at": stamp(checked) if checked else None,
            "broad_age_minutes": round((as_of - checked).total_seconds() / 60, 1) if checked else None,
            "freeze_lead_minutes": int(FREEZE_LEAD.total_seconds() / 60),
        },
        "freeze_window": window,
        "sports": by_sport,
    }
