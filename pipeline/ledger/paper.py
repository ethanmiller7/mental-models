"""One-contract paper returns from immutable Polymarket US pregame quotes."""

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN

from pipeline.ledger.metrics import GRADE_KEYS, qualified_play_side

FEE_SCHEDULE = "https://docs.polymarket.us/fees"
# Standard app/web Tier 1, effective Nov 25, 2026 at 9:45 p.m. ET.
FEE_BEGINS = datetime(2026, 11, 26, 2, 45, tzinfo=timezone.utc)
TAKER_COEFFICIENT = Decimal("0.11")
CENT = Decimal("0.01")
PRICE_FLOOR, PRICE_CEILING = CENT, Decimal("0.99")
ZERO, ONE = Decimal(0), Decimal(1)
DEPTH_MAX_AGE = timedelta(seconds=90)
AFTER_COST_VERSION = 1
AFTER_COST_BUFFER = CENT
GAME_LINE_FAMILIES = {"moneyline", "spread", "total"}


def _decimal(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return parsed if parsed.is_finite() else None


def _timestamp(value):
    try:
        point = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return point.astimezone(timezone.utc) if point.utcoffset() is not None else None
    except (TypeError, ValueError, OverflowError):
        return None


def standard_taker_fee(price, quoted_at):
    """One matched straight contract, before taker rebates or funding fees."""
    price = _decimal(price)
    when = _timestamp(quoted_at)
    if price is None or not PRICE_FLOOR <= price <= PRICE_CEILING or not when or when < FEE_BEGINS:
        return None
    return (TAKER_COEFFICIENT * price * (ONE - price)).quantize(CENT, rounding=ROUND_HALF_EVEN)


def _depth_shares(market, side, evidence, captured, cutoff):
    if not evidence or not market.get("slug") or not isinstance(side.get("long"), bool):
        return None
    quote_time = _timestamp(market.get("quoted_at"))
    observed = _timestamp(evidence.get("observed_at"))
    if (quote_time is None or observed is None or not captured <= observed < cutoff
            or not timedelta() <= observed - quote_time <= DEPTH_MAX_AGE
            or evidence.get("event_quoted_at") != market.get("quoted_at")
            or evidence.get("market_slug") != market["slug"] or evidence.get("side") != side.get("key")
            or evidence.get("long") is not side["long"] or evidence.get("source") != "market_best_bid_offer"
            or evidence.get("state") != "MARKET_STATE_OPEN"):
        return None
    ask = _decimal(side.get("ask"))
    long_price = _decimal(market["quote"].get("ask" if side["long"] else "bid"))
    if (ask is None or long_price is None or _decimal(evidence.get("ask")) != ask
            or _decimal(evidence.get("long_price")) != long_price):
        return None
    shares = _decimal(evidence.get("shares"))
    return shares if shares is not None and shares >= ZERO else None


def depth_evidence(market, side, bbo, captured, cutoff):
    """Keep size only when the public book confirms the frozen side's precise price."""
    if not bbo or bbo.get("status") != "two_sided":
        return None
    direction = "ask" if side["long"] else "bid"
    evidence = {"event_quoted_at": market.get("quoted_at"), "observed_at": bbo.get("quoted_at"),
                "market_slug": bbo.get("market_slug"), "source": bbo.get("source"), "state": bbo.get("state"),
                "side": side["key"], "long": side["long"], "ask": side["ask"],
                "long_price": bbo.get(direction), "shares": bbo.get(f"{direction}_shares")}
    return evidence if _depth_shares(market, side, evidence, captured, cutoff) is not None else None


def _entry_quote(market, side, captured, cutoff, evidence=None):
    quote = market.get("quote") or {}
    source = market.get("quote_source")
    if (source not in {"event_best_bid_offer", "market_best_bid_offer"} or quote.get("status") != "two_sided"
            or not isinstance(side.get("long"), bool) or side.get("tradable") is False):
        return None
    observed = _timestamp(market.get("quoted_at"))
    bid, ask = (_decimal(quote.get(key)) for key in ("bid", "ask"))
    # Freeze timestamps keep seconds, while the source records fractional seconds.
    if (observed is None or observed.replace(microsecond=0) > captured or observed > cutoff
            or bid is None or ask is None or not ZERO < bid <= ask < ONE):
        return None
    side_ask = _decimal(side.get("ask"))
    # The short-side ask uses the long-side bid at the same observation.
    expected = ask if side["long"] else ONE - bid
    if side_ask is None or abs(side_ask - expected) > Decimal("1e-10"):
        return None
    fee = standard_taker_fee(side_ask, observed)
    if fee is None:
        return None

    size = None
    if source == "market_best_bid_offer":
        size = _decimal(quote.get("ask_shares" if side["long"] else "bid_shares"))
    elif evidence:
        size = _depth_shares(market, side, evidence, captured, cutoff)
    minimum = _decimal(market.get("minimum_trade_qty"))
    if (minimum is not None and minimum > ONE) or (size is not None and ZERO <= size < ONE):
        size_status = "insufficient"
    elif size is not None and size >= ONE and minimum is not None and ZERO < minimum <= ONE:
        size_status = "verified"
    else:
        size_status = "quote_only"
    return {"quoted_at": observed, "price": side_ask, "fee": fee, "cost": side_ask + fee, "size_status": size_status}


def _after_cost_entry(market, side, captured, cutoff, evidence=None):
    if market.get("main") is False or (market.get("family") not in GAME_LINE_FAMILIES
                                      and market.get("category") != "player_props"):
        return None
    expected = _decimal(side.get("model"))
    if expected is None or not ZERO <= expected <= ONE:
        return None
    entry = _entry_quote(market, side, captured, cutoff, evidence)
    if not entry or captured - entry["quoted_at"].replace(microsecond=0) > DEPTH_MAX_AGE:
        return None
    # The model value is expected contract payout, which can include partial settlements.
    return {**entry, "expected_payout": expected, "net_edge": expected - entry["cost"]}


def after_cost_details(market, side, captured, cutoff, evidence=None):
    """Return the published one-contract price estimate, even if it has negative value."""
    captured, cutoff = _timestamp(captured), _timestamp(cutoff)
    if not captured or not cutoff or captured > cutoff:
        return None
    entry = _after_cost_entry(market, side, captured, cutoff, evidence)
    if not entry:
        return None
    return {"ask": float(entry["price"]), "fee": float(entry["fee"]), "break_even": float(entry["cost"]),
            "expected_payout": float(entry["expected_payout"]), "net_edge": float(entry["net_edge"]),
            "status": entry["size_status"], "quoted_at": market["quoted_at"]}


def qualify_after_cost(markets, captured, cutoff):
    """Lock at most one qualifying side per exact market before observing its settlement."""
    policy = {"version": AFTER_COST_VERSION, "buffer": float(AFTER_COST_BUFFER), "entries": {}}
    captured, cutoff = _timestamp(captured), _timestamp(cutoff)
    if not captured or not cutoff or captured > cutoff:
        return policy
    for market in markets:
        identifier = market.get("id")
        if identifier is None:
            continue
        candidates = []
        for side in market.get("sides", ()):
            if not side.get("key"):
                continue
            entry = _after_cost_entry(market, side, captured, cutoff)
            if entry and entry["size_status"] != "insufficient" and entry["net_edge"] >= AFTER_COST_BUFFER:
                candidates.append((entry, side["key"]))
        if not candidates:
            continue
        best, side_key = max(candidates, key=lambda pair: pair[0]["net_edge"])
        if sum(entry["net_edge"] == best["net_edge"] for entry, _ in candidates) > 1:
            continue
        policy["entries"][str(identifier)] = {
            "side": side_key, "ask": float(best["price"]), "fee": float(best["fee"]),
            "expected_payout": float(best["expected_payout"]), "break_even": float(best["cost"]),
            "net_edge": float(best["net_edge"]), "quoted_at": market["quoted_at"],
        }
    return policy


def _prospective_entries(game):
    policy = game.get("after_cost")
    if not isinstance(policy, dict) or type(policy.get("version")) is not int:
        return {}
    entries = policy.get("entries")
    if (policy["version"] == AFTER_COST_VERSION and _decimal(policy.get("buffer")) == AFTER_COST_BUFFER
            and isinstance(entries, dict)):
        return entries
    return {}


def depth_targets(candidate, observed, cutoff):
    """Select prospective after-cost or legacy picks with a fresh event quote."""
    captured = _timestamp(candidate.get("captured_at"))
    if captured is None or not captured <= observed < cutoff:
        return
    game = candidate["game"]
    prospective = _prospective_entries(game)
    for market in game.get("markets", ()):
        minimum = _decimal(market.get("minimum_trade_qty"))
        if (not market.get("slug") or market.get("quote_source") != "event_best_bid_offer"
                or minimum is None or not ZERO < minimum <= ONE):
            continue
        selected = prospective.get(str(market.get("id"))) or {}
        side_key = selected.get("side") or qualified_play_side(market)
        if side_key is None:
            continue
        side = next(side for side in market["sides"] if side["key"] == side_key)
        entry = _entry_quote(market, side, captured, cutoff)
        if entry and timedelta() <= observed - entry["quoted_at"] <= DEPTH_MAX_AGE:
            yield market, side


def _closing_midpoint(closing, market_id, side_key, entry_at, cutoff, start):
    if not closing:
        return None
    quote = (closing.get("quotes") or {}).get(market_id) or {}
    observed = _timestamp(quote.get("captured_at"))
    boundary = _timestamp(closing.get("close_boundary")) or start
    midpoint = _decimal((quote.get("sides") or {}).get(side_key))
    if observed is None or not cutoff <= observed < min(start, boundary) or observed <= entry_at:
        return None
    return (observed, midpoint) if midpoint is not None and ZERO <= midpoint <= ONE else None


def _late_book_by_market(observations, frozen, cutoff, boundary):
    eligible = defaultdict(list)
    for observation in observations:
        if (observation.get("kind") != "book" or observation.get("sport") != frozen["game"]["sport"]
                or str(observation.get("game_id")) != str(frozen["game"]["id"])
                or observation.get("scheduled_start") != frozen["scheduled_start"]):
            continue
        received = _timestamp(observation.get("observed_at"))
        if received is None or not cutoff <= received < boundary:
            continue
        for identifier, book in (observation.get("book") or {}).items():
            quoted = _timestamp(book.get("quoted_at"))
            source_at = _timestamp(book.get("source_at"))
            if (quoted is not None and cutoff <= quoted <= received
                    and received - quoted <= DEPTH_MAX_AGE and (not book.get("source_at")
                    or source_at is not None and timedelta() <= quoted - source_at <= DEPTH_MAX_AGE)):
                eligible[identifier].append((quoted, book))
    return eligible


def _last_exact_book(market, side, entry, books):
    identifier = str(market["id"])
    direction = "long" if side["long"] else "short"
    latest = None
    for quoted, book in books.get(identifier, ()):
        bid, ask = (_decimal(book.get(key)) for key in ("bid", "ask"))
        if (quoted <= entry["quoted_at"] or latest and quoted <= latest[0]
                or str(book.get("market_id")) != identifier or not market.get("slug")
                or market["slug"] != book.get("slug") or market["family"] != book.get("family")
                or market.get("line") != book.get("line") or book.get("state") != "MARKET_STATE_OPEN"
                or book.get("quote_source") != "market_best_bid_offer"
                or (book.get("sides") or {}).get(direction) != side["key"]
                or bid is None or ask is None or not ZERO < bid <= ask < ONE):
            continue
        latest = (quoted, book, bid, ask)
    return latest


def _add_close_measurements(row, market, side, entry, midpoint, books, boundary):
    direction = "long" if side["long"] else "short"
    latest = _last_exact_book(market, side, entry, books)
    if latest:
        quoted, book, bid, ask = latest
        close_midpoint = (bid + ask) / 2
        sell = bid if side["long"] else ONE - ask
        shares = _decimal(book.get("bid_shares" if side["long"] else "ask_shares"))
        minimum = _decimal(book.get("minimum_trade_qty"))
        if midpoint is None or midpoint[0] < quoted:
            midpoint = (quoted, close_midpoint if direction == "long" else ONE - close_midpoint)
        fee = standard_taker_fee(sell, quoted)
        if shares is not None and shares >= ONE and minimum is not None and ZERO < minimum <= ONE and fee is not None:
            row["closing_bid_delta"] = sell - fee - entry["cost"]
            row["closing_bid_seconds"] = (boundary - quoted).total_seconds()
    if midpoint:
        bid, ask = (_decimal(market["quote"][key]) for key in ("bid", "ask"))
        entry_midpoint = (bid + ask) / 2
        row["midpoint_movement"] = midpoint[1] - (entry_midpoint if direction == "long" else ONE - entry_midpoint)
        row["midpoint_seconds"] = (boundary - midpoint[0]).total_seconds()


def paper_rows(frozen, grades, closing):
    """Score picks already selected on the frozen board, using the exact market and side."""
    return _paper_rows(frozen, grades, closing, after_cost=False)


def after_cost_paper_rows(frozen, grades, closing, *, book_observations=(), actual_start=None):
    """Score only the prospective decisions explicitly locked into new receipts."""
    return _paper_rows(frozen, grades, closing, after_cost=True,
                       book_observations=book_observations, actual_start=actual_start)


def _paper_rows(frozen, grades, closing, *, after_cost, book_observations=(), actual_start=None):
    if frozen.get("status") != "FROZEN":
        return []
    captured, cutoff, start = (_timestamp(frozen.get(key)) for key in ("captured_at", "cutoff", "scheduled_start"))
    if not captured or not cutoff or not start or not captured <= cutoff < start:
        return []
    game = frozen["game"]
    supplement = frozen.get("paper_depth") or {}
    evidence = (supplement.get("quotes") or {}) if (supplement.get("captured_at") == frozen["captured_at"]
                 and supplement.get("scheduled_start") == frozen["scheduled_start"]) else {}
    settled_markets = (grades or {}).get("markets", {})
    prospective = _prospective_entries(game) if after_cost else {}
    if after_cost and not prospective:
        return []
    boundary = min(start, _timestamp((closing or {}).get("close_boundary")) or start,
                   _timestamp(actual_start) or start, _timestamp(game.get("actual_start")) or start)
    books = _late_book_by_market(book_observations, frozen, cutoff, boundary) if after_cost else {}
    rows = []
    for market in game.get("markets", ()):
        market_id = str(market["id"])
        selected = prospective.get(market_id) or {}
        side_key = selected.get("side") if after_cost else qualified_play_side(market)
        if side_key is None:
            continue
        side = next((side for side in market["sides"] if side["key"] == side_key), None)
        if side is None:
            continue
        row = {"sport": game["sport"], "game_id": str(game["id"]), "family": market["family"], "tier": side.get("tier")}
        rows.append(row)
        if after_cost:
            entry = _after_cost_entry(market, side, captured, cutoff, evidence.get(market_id))
            if entry and (selected.get("quoted_at") != market.get("quoted_at")
                          or _decimal(selected.get("ask")) != entry["price"]
                          or _decimal(selected.get("fee")) != entry["fee"]
                          or _decimal(selected.get("expected_payout")) != entry["expected_payout"]
                          or _decimal(selected.get("break_even")) != entry["cost"]
                          or selected.get("net_edge") != float(entry["net_edge"])
                          or entry["net_edge"] < AFTER_COST_BUFFER):
                entry = None
        else:
            entry = _entry_quote(market, side, captured, cutoff, evidence.get(market_id))
        if not entry:
            continue
        row.update(entry)
        if entry["size_status"] == "insufficient":
            continue
        outcome = (settled_markets.get(market_id, {}).get("sides") or {}).get(side_key) or {}
        payout = _decimal(outcome.get("payout"))
        grade = outcome.get("grade")
        row["pending"] = grade not in GRADE_KEYS
        # Pushes, splits, and fair-value voids can have different cash payouts.
        # Only a recorded payout can be used as a paper settlement.
        if not row["pending"] and payout is not None and ZERO <= payout <= ONE:
            row["payout"] = payout
        midpoint = _closing_midpoint(closing, market_id, side_key, entry["quoted_at"], cutoff,
                                     boundary if after_cost else start)
        row["closing_delta"] = midpoint[1] - entry["cost"] if midpoint else None
        if after_cost:
            _add_close_measurements(row, market, side, entry, midpoint, books, boundary)
    return rows


def _cohort(rows):
    settled = [row for row in rows if "payout" in row]
    cost = sum((row["cost"] for row in settled), ZERO)
    payout = sum((row["payout"] for row in settled), ZERO)
    fees = sum((row["fee"] for row in settled), ZERO)
    return {"quotes": len(rows), "settled": len(settled), "games": len({row["game_id"] for row in settled}),
            "pending": sum(row.get("pending", False) for row in rows),
            "cost": float(cost), "payout": float(payout), "fees": float(fees),
            "roi": float((payout - cost) / cost) if cost else None}


def _at_higher_ask(rows, increase):
    for row in rows:
        price = row["price"] + increase
        fee = standard_taker_fee(price, row["quoted_at"])
        if fee is not None:
            yield {**row, "price": price, "fee": fee, "cost": price + fee}


def _movement_sample(rows, value_key, time_key):
    measured = [row for row in rows if value_key in row]
    size = len(measured)
    return {"n": size, "games": len({row["game_id"] for row in measured}),
            "mean": float(sum(row[value_key] for row in measured) / size) if size else None,
            "mean_seconds_before_start": sum(row[time_key] for row in measured) / size if size else None}


def _summary(rows, *, stress=False):
    priced = [row for row in rows if "cost" in row]
    changes = [row["closing_delta"] for row in priced if row.get("closing_delta") is not None]
    groups = {status: _cohort([row for row in priced if row["size_status"] == status])
              for status in ("verified", "quote_only", "insufficient")}
    result = {"selected": len(rows), "priced": len(priced), "missing_price_or_fee": len(rows) - len(priced),
              **groups, "closing": {"n": len(changes), "mean": float(sum(changes) / len(changes)) if changes else None}}
    if stress:
        cohorts = {status: [row for row in priced if row["size_status"] == status]
                   for status in ("verified", "quote_only")}
        result["slippage"] = [{"extra_ask": float(increase), **{
            status: _cohort(list(_at_higher_ask(sample, increase))) for status, sample in cohorts.items()
        }} for increase in (CENT, CENT * 2)]
        result["midpoint_movement"] = _movement_sample(priced, "midpoint_movement", "midpoint_seconds")
        result["closing_bid"] = {status: _movement_sample(sample, "closing_bid_delta", "closing_bid_seconds")
                                 for status, sample in cohorts.items()}
    return result


def paper_summary(rows, *, stress=False):
    """Publish cost-weighted returns and distinct-game counts by sport and market."""
    sports = defaultdict(list)
    for row in rows:
        sports[row["sport"]].append(row)
    results = {}
    for sport, cohort in sorted(sports.items()):
        markets = defaultdict(list)
        for row in cohort:
            markets[row["family"]].append(row)
        results[sport] = {"overall": _summary(cohort, stress=stress),
                          "groups": [{"family": family, **_summary(entries, stress=stress)}
                                     for family, entries in sorted(markets.items())]}
    return results
