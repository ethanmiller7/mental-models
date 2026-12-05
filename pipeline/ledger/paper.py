"""One-contract paper returns from immutable Polymarket US pregame quotes."""

from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN

from pipeline.ledger.metrics import GRADE_KEYS, qualified_play_side

FEE_SCHEDULE = "https://docs.polymarket.us/fees"
# Standard app/web Tier 1, effective Nov 25, 2026 at 9:45 p.m. ET.
FEE_BEGINS = datetime(2026, 11, 26, 2, 45, tzinfo=timezone.utc)
TAKER_COEFFICIENT = Decimal("0.11")
CENT = Decimal("0.01")
PRICE_FLOOR, PRICE_CEILING = CENT, Decimal("0.99")
ZERO, ONE = Decimal(0), Decimal(1)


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


def _entry_quote(market, side, captured, cutoff):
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
    minimum = _decimal(market.get("minimum_trade_qty"))
    if (minimum is not None and minimum > ONE) or (size is not None and ZERO <= size < ONE):
        size_status = "insufficient"
    elif size is not None and size >= ONE and minimum is not None and ZERO < minimum <= ONE:
        size_status = "verified"
    else:
        size_status = "quote_only"
    return {"quoted_at": observed, "price": side_ask, "fee": fee, "cost": side_ask + fee, "size_status": size_status}


def _closing_delta(closing, market_id, side_key, entry, cutoff, start):
    if not closing:
        return None
    quote = (closing.get("quotes") or {}).get(market_id) or {}
    observed = _timestamp(quote.get("captured_at"))
    boundary = _timestamp(closing.get("close_boundary")) or start
    midpoint = _decimal((quote.get("sides") or {}).get(side_key))
    if observed is None or not cutoff <= observed < min(start, boundary) or observed <= entry["quoted_at"]:
        return None
    return midpoint - entry["cost"] if midpoint is not None and ZERO <= midpoint <= ONE else None


def paper_rows(frozen, grades, closing):
    """Score picks already selected on the frozen board, using the exact market and side."""
    if frozen.get("status") != "FROZEN":
        return []
    captured, cutoff, start = (_timestamp(frozen.get(key)) for key in ("captured_at", "cutoff", "scheduled_start"))
    if not captured or not cutoff or not start or not captured <= cutoff < start:
        return []
    game = frozen["game"]
    settled_markets = (grades or {}).get("markets", {})
    rows = []
    for market in game.get("markets", ()):
        side_key = qualified_play_side(market)
        if side_key is None:
            continue
        side = next(side for side in market["sides"] if side["key"] == side_key)
        market_id = str(market["id"])
        row = {"sport": game["sport"], "game_id": str(game["id"]), "family": market["family"], "tier": side["tier"]}
        rows.append(row)
        entry = _entry_quote(market, side, captured, cutoff)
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
        row["closing_delta"] = _closing_delta(closing, market_id, side_key, entry, cutoff, start)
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


def _summary(rows):
    priced = [row for row in rows if "cost" in row]
    changes = [row["closing_delta"] for row in priced if row.get("closing_delta") is not None]
    groups = {status: _cohort([row for row in priced if row["size_status"] == status])
              for status in ("verified", "quote_only", "insufficient")}
    return {"selected": len(rows), "priced": len(priced), "missing_price_or_fee": len(rows) - len(priced),
            **groups, "closing": {"n": len(changes), "mean": float(sum(changes) / len(changes)) if changes else None}}


def paper_summary(rows):
    """Publish cost-weighted returns and distinct-game counts by sport and market."""
    sports = defaultdict(list)
    for row in rows:
        sports[row["sport"]].append(row)
    results = {}
    for sport, cohort in sorted(sports.items()):
        markets = defaultdict(list)
        for row in cohort:
            markets[row["family"]].append(row)
        results[sport] = {"overall": _summary(cohort),
                          "groups": [{"family": family, **_summary(entries)} for family, entries in sorted(markets.items())]}
    return results
