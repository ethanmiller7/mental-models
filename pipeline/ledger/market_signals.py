"""Study observable Polymarket US quotes on exact, frozen contracts."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from statistics import mean

from pipeline.common import SPORTS, stamp
from pipeline.ledger.disagreements import GAME_LINES
from pipeline.ledger.independent_trials import PROP_STAT_SOURCES
from pipeline.ledger.journal import FREEZE_LEAD, MAX_CANDIDATE_AGE
from pipeline.ledger.large_gaps import _settlement
from pipeline.ledger.observations import OBSERVATION_VERSION
from pipeline.ledger.paper import DEPTH_MAX_AGE, _decimal, _timestamp
from pipeline.ledger.settlement import _game_outcome


VERSION = 1
SOURCE = "polymarket_us"
MIDPOINT_MOVE = _decimal(".03")
SIZE_IMBALANCE = _decimal(".20")
MAX_SPREAD = _decimal(".15")
LOOKBACK = timedelta(minutes=60)
NEAR_CUTOFF = timedelta(minutes=10)
MIN_PRICE_INTERVAL = timedelta(minutes=2)


@dataclass(frozen=True)
class Quote:
    observed: datetime
    quoted: datetime
    bid: Decimal
    ask: Decimal
    sizes: tuple[Decimal, Decimal] | None

    @property
    def midpoint(self):
        return (self.bid + self.ask) / 2


def _contract(market):
    sides = market.get("sides") or ()
    if (not market.get("id") or not market.get("slug") or len(sides) != 2
            or {side.get("long") for side in sides if type(side.get("long")) is bool} != {True, False}):
        return None
    orientation = {"long" if side["long"] else "short": side.get("key") for side in sides}
    if len(set(orientation.values())) != 2 or not all(orientation.values()):
        return None
    return str(market["id"]), market["slug"], market.get("family"), market.get("line"), orientation


def _point(quote, observed, contract, kind):
    identifier, slug, family, line, sides = contract
    if (str(quote.get("market_id")) != identifier or quote.get("slug") != slug or quote.get("family") != family
            or quote.get("line") != line or quote.get("sides") != sides):
        return None
    source = quote.get("quote_source")
    state = quote.get("state")
    book = kind == "book"
    if (source not in {"event_best_bid_offer", "market_best_bid_offer"}
            or (book and (source != "market_best_bid_offer" or state != "MARKET_STATE_OPEN"))
            or state not in {None, "MARKET_STATE_OPEN"}):
        return None
    bid, ask = (_decimal(quote.get(field)) for field in ("bid", "ask"))
    quoted, source_at = (_timestamp(quote.get(field)) for field in ("quoted_at", "source_at"))
    if (bid is None or ask is None or not 0 < bid <= ask < 1 or ask - bid > MAX_SPREAD
            or quoted is None or not timedelta() <= observed - quoted <= DEPTH_MAX_AGE
            or (quote.get("source_at") and (source_at is None or not timedelta() <= quoted - source_at <= DEPTH_MAX_AGE))):
        return None
    sizes = tuple(_decimal(quote.get(field)) for field in ("bid_shares", "ask_shares")) if book else ()
    return Quote(observed, quoted, bid, ask, sizes if sizes and all(size is not None and size > 0 for size in sizes) else None)


def _timeline(records, contract):
    indexed = {}
    conflicts = set()
    for observed, kind, markets in records:
        quote = markets.get(contract[0])
        point = _point(quote, observed, contract, kind) if quote else None
        if point is None:
            continue
        prior = indexed.setdefault(point.quoted, point)
        if ((prior.bid, prior.ask) != (point.bid, point.ask)
                or (prior.sizes is not None and point.sizes is not None and prior.sizes != point.sizes)):
            conflicts.add(point.quoted)
        elif prior.sizes is None and point.sizes is not None:
            indexed[point.quoted] = point
    return sorted((point for key, point in indexed.items() if key not in conflicts), key=lambda point: point.quoted)


def _archived_close(closing, boundary, contract, late):
    # Older closing rows omit the slug and line. Match the side-only record
    # to an independently saved quote with full contract identity.
    if not closing or (closing.get("close_boundary") and _timestamp(closing["close_boundary"]) != boundary):
        return None
    snapshot = (closing.get("quotes") or {}).get(contract[0]) or {}
    observed = _timestamp(snapshot.get("captured_at"))
    values = snapshot.get("sides") or {}
    sides = contract[4]
    if not observed or values.keys() != set(sides.values()):
        return None
    long, short = _decimal(values[sides["long"]]), _decimal(values[sides["short"]])
    if long is None or short is None or abs(long + short - 1) > _decimal(".000001"):
        return None
    matches = [point for point in late if point.quoted.replace(microsecond=0) == observed]
    if matches and all(abs(point.midpoint - long) <= _decimal(".000001") for point in matches):
        return matches[-1]
    return None


def _signal(direction, point, late, outcome):
    midpoint = point.midpoint if direction > 0 else 1 - point.midpoint
    return {
        "side": "long" if direction > 0 else "short",
        "midpoint": float(midpoint), "observed_at": stamp(point.observed),
        "late_move_pp": float(100 * direction * (late.midpoint - point.midpoint)) if late else None,
        "outcome_minus_midpoint_pp": float(100 * ((outcome if direction > 0 else 1 - outcome) - midpoint))
        if outcome is not None else None,
    }


def matches_verified_final(game, grades, final, start):
    if not final or not grades or grades.get("verified_final") is not True or final.get("status") != "final":
        return False
    observed = _timestamp(final.get("observed_at"))
    if observed is None or observed < start or _timestamp(final.get("start")) != start:
        return False
    identity = game.get("sport"), str(game.get("id"))
    score = final.get("score") or {}
    return (
        (final.get("sport"), str(final.get("id"))) == identity
        and (grades.get("sport"), str(grades.get("game_id"))) == identity
        and score == grades.get("actual")
        and all(type(score.get(side)) is int and score[side] >= 0 and (game.get(side) or {}).get("id")
                and str(game[side]["id"]) == str((final.get(side) or {}).get("id"))
                for side in ("home", "away"))
    )


def _verified_outcome(market, contract, grades, final, boundary, prop):
    market_id, _, _, _, sides = contract
    source = ((grades.get("markets") or {}).get(market_id) or {}).get("source")
    if prop and source not in {"polymarket_us", *PROP_STAT_SOURCES}:
        return None
    _, _, outcome = _settlement(grades, market_id, set(sides.values()), sides["long"], boundary,
                                official_stat_sources=PROP_STAT_SOURCES if prop else ())
    if outcome is not None and not prop:
        _, expected, _ = _game_outcome(final, market)
        if expected is None or expected[sides["long"]] != outcome:
            return None
    return outcome


def market_signal_entries(frozen, grades, observations=(), closing=None, actual_start=None, *, verified_final=None):
    """Evaluate fixed pre-cutoff signals, using later evidence only for grading."""
    if frozen.get("status") != "FROZEN" or frozen.get("sport") not in SPORTS:
        return []
    game = frozen.get("game") or {}
    sport, identifier = frozen["sport"], str(frozen.get("game_id") or "")
    scheduled, captured, cutoff = (_timestamp(frozen.get(field)) for field in ("scheduled_start", "captured_at", "cutoff"))
    if (not all((scheduled, captured, cutoff, identifier)) or game.get("sport") != sport
            or str(game.get("id")) != identifier or _timestamp(game.get("start")) != scheduled):
        return []
    if closing and (str(closing.get("game_id")) != identifier or closing.get("sport") != sport):
        closing = None
    close_boundary = _timestamp((closing or {}).get("close_boundary"))
    boundary = min(scheduled, close_boundary or scheduled, _timestamp(actual_start) or scheduled,
                   _timestamp(game.get("actual_start")) or scheduled)
    cutoff = min(cutoff, boundary - FREEZE_LEAD)
    if not cutoff - MAX_CANDIDATE_AGE <= captured <= cutoff:
        return []
    records = []
    for row in observations:
        if (row.get("version") != OBSERVATION_VERSION or row.get("sport") != sport
                or str(row.get("game_id")) != identifier or _timestamp(row.get("scheduled_start")) != scheduled):
            continue
        at, kind = _timestamp(row.get("observed_at")), row.get("kind")
        if at and cutoff - LOOKBACK <= at < boundary and kind in {"event", "book", "news"}:
            records.append((at, kind, row.get("book" if kind == "book" else "markets") or {}))
    if not records:
        return []
    pre_records = [row for row in records if row[0] <= cutoff]
    late_records = [row for row in records if row[0] > cutoff]
    markets = [market for market in game.get("markets", ()) if market.get("main") is True]
    market_ids = Counter(str(market.get("id")) for market in markets)
    line_families = Counter(market.get("family") for market in markets if market.get("category") == "game_lines")
    final_matches = matches_verified_final(game, grades, verified_final, scheduled)
    entries = []
    for market in markets:
        contract = _contract(market)
        if not contract or market_ids[contract[0]] != 1 or market.get("regulation_only"):
            continue
        market_id, _, family, _, sides = contract
        category = market.get("category")
        prop = category == "player_props" and sport in {"NBA", "NFL"} and family
        line = category == "game_lines" and line_families[family] == 1 and set(sides.values()) == GAME_LINES.get(family)
        if not (prop or line):
            continue
        pre = [point for point in _timeline(pre_records, contract) if cutoff - LOOKBACK <= point.quoted]
        near = [point for point in pre if point.quoted >= cutoff - NEAR_CUTOFF]
        if not near:
            continue
        latest = near[-1]
        prior = next((point for point in pre if point.observed <= latest.quoted - MIN_PRICE_INTERVAL), None)
        book = next((point for point in reversed(near) if point.sizes is not None), None)
        late_quotes = [point for point in _timeline(late_records, contract) if cutoff < point.quoted]
        archived = _archived_close(closing, boundary, contract, late_quotes)
        late = late_quotes[-1] if late_quotes else None
        outcome = _verified_outcome(market, contract, grades, verified_final, boundary, prop) if final_matches else None
        signals = {}
        if prior is not None and abs(move := latest.midpoint - prior.midpoint) >= MIDPOINT_MOVE:
            signals["midpoint_move"] = _signal(1 if move > 0 else -1, latest, late, outcome)
        if book is not None:
            bids, asks = book.sizes
            imbalance = (bids - asks) / (bids + asks)
            if abs(imbalance) >= SIZE_IMBALANCE:
                signals["displayed_size"] = _signal(1 if imbalance > 0 else -1, book, late, outcome)
        entries.append({"sport": sport, "game_id": identifier, "market_id": market_id, "family": family,
                        "price_history": prior is not None, "displayed_size": book is not None,
                        "late_quote": late is not None, "archived_close": archived is not None,
                        "settled": outcome is not None, "signals": signals})
    return entries


def _mean(name, rows):
    by_game = defaultdict(list)
    for identifier, signal in rows:
        if signal[name] is not None:
            by_game[identifier].append(signal[name])
    return round(mean(mean(values) for values in by_game.values()), 4) if by_game else None


def _summarize(rows):
    output = {"games": len({row["game_id"] for row in rows}), "contracts": len(rows)}
    for field in ("price_history", "displayed_size", "late_quote", "archived_close", "settled"):
        matched = [row for row in rows if row[field]]
        output[f"with_{field}"] = len(matched)
        output[f"games_with_{field}"] = len({row["game_id"] for row in matched})
    signals = {}
    for name in ("midpoint_move", "displayed_size"):
        eligible = [(row["game_id"], row["signals"][name]) for row in rows if name in row["signals"]]
        late = [game for game, signal in eligible if signal["late_move_pp"] is not None]
        settled = [game for game, signal in eligible if signal["outcome_minus_midpoint_pp"] is not None]
        signals[name] = {"games": len({game for game, _ in eligible}), "contracts": len(eligible),
                         "late_games": len(set(late)), "late_contracts": len(late),
                         "settled_games": len(set(settled)), "settled_contracts": len(settled),
                         "mean_late_move_pp": _mean("late_move_pp", eligible),
                         "mean_outcome_minus_midpoint_pp": _mean("outcome_minus_midpoint_pp", eligible)}
    return {**output, "signals": signals}


def market_signal_summary(entries):
    """Group quote evidence by exact contract and count independent games."""
    unique, conflicting = {}, set()
    for row in entries:
        key = row["sport"], row["game_id"], row["market_id"]
        if unique.setdefault(key, row) != row:
            conflicting.add(key)
    groups, rows = defaultdict(list), []
    for key, row in unique.items():
        if key not in conflicting:
            rows.append(row)
            groups[row["sport"], row["family"]].append(row)
    by_sport = {sport: {} for sport in SPORTS}
    for (sport, family), matched in sorted(groups.items()):
        by_sport[sport][family] = _summarize(matched)
    totals = _summarize([{**row, "game_id": (row["sport"], row["game_id"])} for row in rows])
    return {"version": VERSION, "source": SOURCE, "ticket_handle_splits": {"status": "unavailable"},
            "totals": totals, "by_sport": by_sport,
            "definitions": {"midpoint_move_min_pp": float(100 * MIDPOINT_MOVE),
                            "size_imbalance_min_pct": float(100 * SIZE_IMBALANCE),
                            "maximum_spread_pp": float(100 * MAX_SPREAD),
                            "last_quote_window_minutes": int(NEAR_CUTOFF.total_seconds() / 60)}}
