"""Shadow-only blend of two unweighted prop forecasts on decisive participation outcomes."""

from collections import defaultdict
from datetime import timedelta
from math import isclose

from pipeline.common import stamp
from pipeline.ledger.ensemble_quotes import gross_entry_price
from pipeline.ledger.journal import FREEZE_LEAD, MAX_CANDIDATE_AGE
from pipeline.ledger.prop_calibration import PROP_VERSIONS

from .prop_shadow import SAMPLES, forecast_prop_shadow, prop_shadow_scorecard
from .props import _protected, _settles_fair, clears, is_yes, timestamp

VERSION = "independent-prop-ensemble-v1"
SETTLEMENT_BASIS = "decisive_given_participation"
# Fix the research design up front. These weights have not been fitted.
MEMBER_WEIGHT = .5
GAP = .05
PROP_TERMS = ("category", "player_id", "player_name", "family", "line", "operator", "rules", "quoted_at")


def _probability(value):
    return type(value) in (int, float) and 0 <= value <= 1


def _interior(value):
    return _probability(value) and 0 < value < 1


def _binary_input(raw, shown, version):
    if (any(raw.get(field) != shown.get(field) for field in PROP_TERMS) or _protected(raw)
            or raw.get("split_on_tie") or clears(0, raw) is None or not raw.get("rules")):
        return None
    sides = shown.get("sides") or []
    original = {side["key"]: side for side in raw.get("sides") or () if side.get("key")}
    if (len(sides) != 2 or set(original) != {side.get("key") for side in sides}
            or is_yes(sides[0]) == is_yes(sides[1])):
        return None
    estimates = []
    for side in sides:
        source = original[side["key"]]
        forecast = side.get("forecasts") or {}
        value = forecast.get("independent")
        if (forecast.get("prop_version") != version or not _probability(value) or not _interior(side.get("face"))
                or any(source.get(field) != side.get(field) for field in ("id", "face", "long"))):
            return None
        estimates.append(value)
    if (not isclose(sum(estimates), 1, rel_tol=0, abs_tol=1e-6)
            or not isclose(sum(side["face"] for side in sides), 1, rel_tol=0, abs_tol=1e-6)):
        return None
    return sides[0], sides[1], estimates[0]


def _paper_selection(market, sides, candidate, captured, conditions, role, shown):
    coverage = (conditions or {}).get("injury_coverage") or {}
    projected_play = (shown.get("prop_projection") or {}).get("play_probability")
    # Retain probabilities for validation with incomplete news. Paper picks
    # require sourced availability and agreement on a likely game appearance.
    if (coverage.get("state") != "official" or not coverage.get("source") or not _probability(projected_play)
            or projected_play < .95 or role["played_draws"] < .95 * SAMPLES):
        return None
    for side, fair in zip(sides, (candidate, 1 - candidate), strict=True):
        gap = fair - side["face"]
        if gap < GAP - 1e-12:
            continue
        price = gross_entry_price(market, side, captured)
        if price is not None and fair > price:
            return {"side": side["key"], "face": side["face"], "entry_price": price, "gap": gap}
    return None


def forecast_prop_ensemble(game, markets, conditions, history, captured, score_draws, live_markets):
    """Mix box and opportunity members without market-weighted scores or partial payouts."""
    sport = game.get("sport")
    start, captured = timestamp(game.get("start")), timestamp(captured)
    actual = timestamp(game.get("actual_start"))
    if sport not in PROP_VERSIONS or not start or not captured:
        return None
    cutoff = min(start, actual) - FREEZE_LEAD if actual else start - FREEZE_LEAD
    if not cutoff - MAX_CANDIDATE_AGE <= captured <= cutoff:
        return None

    displayed = {str(market["id"]): market for market in live_markets if market.get("id") is not None}
    props = [market for market in markets if market.get("category") == "player_props"
             and market.get("main") is not False and market.get("id") is not None]
    if not props:
        return None
    supported = {}
    for market in props:
        mid = str(market["id"])
        shown = displayed.get(mid)
        if shown and (inputs := _binary_input(market, shown, PROP_VERSIONS[sport])):
            supported[mid] = (market, shown, inputs)

    trial = forecast_prop_shadow(game, [market for market, _, _ in supported.values()], conditions, history,
                                 captured, score_draws, live_markets, independent=True) if supported else None
    predictions = {}
    for mid, role in (trial or {}).get("markets", {}).items():
        market, shown, (front, back, box) = supported[mid]
        opportunity = role.get("unshrunk")
        if role.get("side") != front["key"] or not _probability(opportunity):
            continue
        candidate = MEMBER_WEIGHT * box + (1 - MEMBER_WEIGHT) * opportunity
        live = front.get("model")
        comparable = live if _probability(live) and not _settles_fair(market) else None
        predictions[mid] = {
            "side": front["key"], "family": market["family"], "quoted_at": role["quoted_at"],
            "challenger": candidate, "independent": box, "opportunity": opportunity,
            "polymarket": front["face"], "live": live, "live_comparable": comparable,
            "played_draws": role["played_draws"], "sample_games": role["sample_games"],
            "paper_selection": _paper_selection(market, (front, back), candidate, captured, conditions, role, shown),
        }
    return {"version": VERSION, "captured_at": stamp(captured), "settlement_basis": SETTLEMENT_BASIS,
            "research_only": True, "markets_seen": len(props), "eligible_markets": len(supported),
            "markets": predictions}


def _gross_results(entries):
    results = defaultdict(dict)
    for frozen, rows in entries:
        game = frozen["game"]
        capture = frozen["captured_at"]
        predictions = game["prop_ensemble"]["markets"]
        game_id = str(game["id"])
        for row in rows:
            mid = str(row.get("market_id"))
            candidate = predictions.get(mid) or {}
            paper = candidate.get("paper_selection")
            price = row.get("entry_price")
            observed = timestamp(row.get("settled_at"))
            payout = row.get("payout")
            decisive = (_probability(payout) and row.get("grade") in {"WIN", "LOSS"}
                        and payout == int(row["grade"] == "WIN"))
            if (not paper or not observed or observed <= timestamp(capture)
                    or row.get("id") != f"{game_id}:{mid}:{paper['side']}" or row.get("face") != paper["face"]
                    or row.get("family") != candidate["family"] or price != paper["entry_price"]
                    or not _interior(price) or not decisive):
                continue
            results[game["sport"], row["family"]][game_id, mid] = (price, payout)
    return results


def prop_ensemble_scorecard(entries):
    """Score matched props by unique matchup and report gross paper returns on decisive contracts."""
    valid = [(frozen, rows) for frozen, rows in entries if frozen.get("status") == "FROZEN"
             and frozen.get("captured_at")
             and (receipt := (frozen.get("game") or {}).get("prop_ensemble") or {}).get("version") == VERSION
             and receipt.get("captured_at") == frozen["captured_at"]
             and receipt.get("settlement_basis") == SETTLEMENT_BASIS]
    result = prop_shadow_scorecard(valid, field="prop_ensemble", version=VERSION, binary_only=True,
                                  baselines=("polymarket", "live_comparable", "independent"))
    gross = _gross_results(valid)
    for record in result:
        prices = gross[record["sport"], record["family"]]
        risk = sum(price for price, _ in prices.values())
        payout = sum(payout for _, payout in prices.values())
        record["versus"]["live"] = record["versus"].pop("live_comparable")
        record.update(settlement_basis=SETTLEMENT_BASIS, research_only=True,
                      gross_paper={"min_gap": GAP, "games": len({game_id for game_id, _ in prices}),
                                   "decisive_contracts": len(prices), "stake": risk, "payout": payout,
                                   "roi": (payout - risk) / risk if risk else None})
    return result
