"""Immutable, timestamped pregame quote and availability evidence."""

from collections import defaultdict
from datetime import timedelta
from statistics import mean

from pipeline.common import instant, stamp

OBSERVATION_VERSION = 1
WINDOWS = (60, 30, 15, 5)
PROP_QUOTE_SAMPLE = 24
NEWS_CAPTURE_LEAD = timedelta(hours=4)


def pregame_start(game):
    scheduled = instant(game["start"])
    actual = game.get("actual_start")
    return min(scheduled, instant(actual)) if actual else scheduled


def observation_window(game, observed):
    if game.get("status") != "upcoming" or observed >= pregame_start(game):
        return None
    lead = (instant(game["start"]) - observed).total_seconds()
    for horizon in WINDOWS:
        if (horizon - 5) * 60 < lead <= (horizon + 5) * 60:
            return horizon
    return None


def _known_timestamp(value, observed):
    if not value:
        return None
    try:
        result = instant(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if result <= observed else None


def _news(conditions, seen):
    coverage = conditions.get("injury_coverage") or {}
    reports = []
    for injury in conditions.get("injuries", ()):
        if not injury.get("source") or not injury.get("status"):
            continue
        published = _known_timestamp(injury.get("published_at") or injury.get("reported_at"), seen)
        if (injury.get("published_at") or injury.get("reported_at")) and not published:
            continue
        reports.append({"team_id": injury.get("team_id"), "player_id": injury.get("player_id") or injury.get("id"),
                        "player": injury.get("name"), "status": injury["status"], "source": injury["source"],
                        "published_at": published, "seen_at": stamp(seen)})
    return {"status": coverage.get("state") or coverage.get("status"), "source": coverage.get("source"),
            "observed_at": stamp(seen), "reports": reports}


def _base(game, observed, kind):
    horizon = observation_window(game, observed)
    if horizon is None:
        return None
    return {"version": OBSERVATION_VERSION, "kind": kind, "sport": game["sport"], "game_id": game["id"],
            "scheduled_start": game["start"], "observed_at": observed.isoformat(), "window_minutes": horizon}


def _quote(market, source, observed):
    if source.get("status") != "two_sided" or not market.get("slug"):
        return None
    sides = {"long" if side.get("long") else "short": side.get("key") for side in market.get("sides", ())}
    quote = {name: source.get(name) for name in ("bid", "ask", "midpoint", "bid_shares", "ask_shares", "state")
             if source.get(name) is not None}
    if "bid" not in quote or "ask" not in quote:
        return None
    quoted_at = source.get("quoted_at") or market.get("quoted_at")
    if quoted_at and not _known_timestamp(quoted_at, observed):
        return None
    return {**quote, "market_id": str(market["id"]), "slug": market["slug"], "family": market["family"],
            "line": market.get("line"), "sides": sides, "minimum_trade_qty": market.get("minimum_trade_qty"),
            "quoted_at": quoted_at, "source_at": _known_timestamp(source.get("source_at"), observed),
            "quote_source": source.get("source") or market.get("quote_source")}


def event_observation(game, offered, quoted_at, conditions, conditions_at, forecast_capture=None, forecast_ready=None):
    """Store event quote and news lookup clocks separately from model clocks."""
    result = _base(game, quoted_at, "event")
    if result is None:
        return None
    markets = offered or ()
    lines = [market for market in markets if market.get("category") != "player_props"]
    props = sorted((market for market in markets if market.get("category") == "player_props"),
                   key=lambda market: str(market.get("id")))
    selected = [*lines, *props[:PROP_QUOTE_SAMPLE]]
    result["offered_count"] = len(markets)
    result["source_status"] = "unavailable" if offered is None else "empty" if not offered else "available"
    result["markets"] = {str(market["id"]): quote for market in selected
                         if (quote := _quote(market, market.get("quote", {}), quoted_at))}
    if conditions is not None and observation_window(game, conditions_at) == result["window_minutes"]:
        result["availability"] = _news(conditions, conditions_at)
    if forecast_capture is not None and forecast_ready is not None and forecast_capture <= forecast_ready < pregame_start(game):
        result.update(forecast_inputs_at=stamp(forecast_capture), forecast_ready_at=stamp(forecast_ready))
    return result


def book_observation(game, market, source, observed):
    """Store both book sides at the actual local receipt time of this read."""
    result = _base(game, observed, "book")
    if (result is None or source.get("market_slug") != market.get("slug")
            or source.get("state") != "MARKET_STATE_OPEN"):
        return None
    book = _quote(market, source, observed)
    if book is None:
        return None
    return {**result, "book": {str(market["id"]): book}}


def outright_moneyline(market):
    return (market.get("family") == "moneyline" and market.get("main") is not False
            and not market.get("regulation_only") and market.get("id") is not None and market.get("slug"))


def news_observation(game, offered, quoted_at, conditions, conditions_at, forecast, *, cutoff):
    """Retain just the winner quote, availability and usable forecast from an existing refresh."""
    start = pregame_start(game)
    if game.get("status") != "upcoming" or not start - NEWS_CAPTURE_LEAD <= quoted_at < start:
        return None
    result = {"version": OBSERVATION_VERSION, "kind": "news", "sport": game["sport"], "game_id": game["id"],
              "scheduled_start": game["start"], "observed_at": quoted_at.isoformat()}
    market = next((market for market in offered or () if outright_moneyline(market)), None)
    if market and (quote := _quote(market, market.get("quote", {}), quoted_at)):
        result["markets"] = {quote["market_id"]: quote}
    if conditions is not None and quoted_at <= conditions_at < start:
        availability = _news(conditions, conditions_at)
        if availability["reports"]:
            seen_at = conditions_at.isoformat()
            result["availability"] = {**availability, "observed_at": seen_at, "reports": [
                {**report, "seen_at": seen_at} for report in availability["reports"]
            ]}
    if forecast:
        captured, ready, view = forecast
        if quoted_at <= captured <= ready <= cutoff:
            modeled = next((market for market in view["markets"] if outright_moneyline(market)), None)
            if modeled:
                result["model"] = {
                    "inputs_at": captured.isoformat(), "ready_at": ready.isoformat(),
                    "market_id": str(modeled["id"]), "slug": modeled["slug"], "family": "moneyline",
                    "sides": {"long" if side.get("long") else "short": side["key"] for side in modeled["sides"]},
                    "probabilities": {side: view["projection"].get(f"{side}_win") for side in ("home", "away")},
                }
    return result if {"markets", "availability", "model"} & result.keys() else None


def availability_key(report):
    return (report.get("source"), report.get("team_id"), report.get("player_id") or report.get("player"),
            report.get("status"), report.get("published_at"))


def observation_summary(observations, frozen_records):
    """Coverage and timing for the currently tracked games by sport and window."""
    def key(record):
        return record["sport"], str(record["game_id"]), record["scheduled_start"]

    grouped = defaultdict(lambda: defaultdict(list))
    registrations = {}
    for frozen in frozen_records:
        if frozen.get("observation_version") == OBSERVATION_VERSION:
            registrations[key(frozen)] = frozen
    for observation in observations:
        if observation.get("version") != OBSERVATION_VERSION or observation.get("kind") == "news":
            continue
        identifier = key(observation)
        grouped[identifier][observation["window_minutes"]].append(observation)
        registrations.setdefault(identifier, None)

    sports = defaultdict(list)
    for identifier, frozen in registrations.items():
        sports[identifier[0]].append((identifier, frozen))
    output = {}
    for sport, records in sorted(sports.items()):
        windows = {}
        for horizon in WINDOWS:
            quote_offsets, book_offsets = [], []
            with_news = with_reports = with_window = 0
            for identifier, frozen in records:
                found = grouped[identifier].get(horizon, ())
                start = instant(identifier[2])
                marker = start - timedelta(minutes=horizon)
                actual = ((frozen or {}).get("game") or {}).get("actual_start")
                if actual:
                    start = min(start, instant(actual))
                found = [row for row in found if instant(row["observed_at"]) < start]
                if found:
                    with_window += 1
                for field, output_offsets in (("markets", quote_offsets), ("book", book_offsets)):
                    offsets = [(instant(row["observed_at"]) - marker).total_seconds()
                               for row in found if row.get(field)]
                    if offsets:
                        output_offsets.append(min(offsets, key=abs))
                with_news += any(row.get("availability", {}).get("status") in {"official", "partial"} for row in found)
                with_reports += any(row.get("availability", {}).get("reports") for row in found)
            windows[str(horizon)] = {"games": with_window, "with_quote": len(quote_offsets),
                                     "with_availability": with_news, "with_reports": with_reports,
                                     "with_book": len(book_offsets),
                                     "mean_offset_seconds": mean(quote_offsets) if quote_offsets else None,
                                     "mean_absolute_offset_seconds": mean(abs(value) for value in quote_offsets)
                                     if quote_offsets else None}
        output[sport] = {"games": len(records),
                         "freeze_missed": sum(frozen is not None and frozen.get("status") == "MISSED"
                                              for _, frozen in records),
                         "with_market": sum(any(row.get("markets") or row.get("book")
                                                for rows in grouped[identifier].values() for row in rows)
                                            for identifier, _ in records),
                         "windows": windows}
    return output
