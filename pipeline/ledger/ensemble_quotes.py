"""Verify the recorded Polymarket entry price used for gross paper results."""

from datetime import timedelta
from math import isclose

from pipeline.common import instant


def gross_entry_price(market, side, captured):
    quote = market.get("quote") or {}
    quoted_at = market.get("quoted_at")
    if (market.get("quote_source") not in {"event_best_bid_offer", "market_best_bid_offer"}
            or quote.get("status") != "two_sided" or not quoted_at
            or not isinstance(side.get("long"), bool) or side.get("tradable") is not True):
        return None
    # Ledger capture timestamps are stored to whole seconds.
    try:
        observed = instant(quoted_at).replace(microsecond=0)
    except (TypeError, ValueError):
        return None
    if not timedelta(0) <= captured - observed <= timedelta(seconds=90):
        return None
    bid, ask, price = quote.get("bid"), quote.get("ask"), side.get("ask")
    if any(type(value) not in (int, float) or not 0 < value < 1 for value in (bid, ask, price)) or bid > ask:
        return None
    expected = ask if side["long"] else 1 - bid
    return price if isclose(price, expected, rel_tol=0, abs_tol=1e-9) else None
