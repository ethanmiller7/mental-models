"""Grade the separate game-line ensemble on the exact frozen contracts."""

from collections import defaultdict
from datetime import timedelta
from math import log
from statistics import mean

from pipeline.common import SPORTS, instant
from pipeline.ledger.ensemble_quotes import gross_entry_price
from pipeline.ledger.journal import FREEZE_LEAD, MAX_CANDIDATE_AGE

VERSION = "quote-blind-game-lines-v1"
FAMILIES = ("moneyline", "spread", "total")
CHECKPOINT = 50
GAP = .05
METHODS = ("candidate", "independent_base", "live", "polymarket")


def _probability(value):
    return type(value) in (int, float) and 0 <= value <= 1


def _settled(row, prediction, captured):
    if (not row or not row.get("settled_at") or instant(row["settled_at"]) <= captured
            or row.get("face") != prediction.get("polymarket") or row.get("model") != prediction.get("live")
            or (row.get("forecasts") or {}).get("independent") != prediction.get("independent_base")):
        return False
    return True


def _scores(games):
    metrics = {}
    for name in METHODS:
        errors = [(values[name], actual) for values, actual in games if _probability(values.get(name))]
        metrics[name] = {
            "brier": mean((p - y) ** 2 for p, y in errors) if errors else None,
            "log_loss": mean(-log(max(1e-6, p if y else 1 - p)) for p, y in errors) if errors else None,
        }
    return metrics


def _gross(flags):
    priced = [(row["payout"], row["entry_price"]) for row in flags
              if row.get("grade") in {"WIN", "LOSS", "PUSH", "SPLIT"}
              and _probability(row.get("payout")) and _probability(row.get("entry_price")) and row["entry_price"] > 0]
    cost = sum(price for _, price in priced)
    return {"settled_priced_games": len(priced),
            "roi": sum(payout - price for payout, price in priced) / cost if cost else None}


def line_ensemble_scorecard(entries):
    """Count one main contract per family and game, with a separate fixed gap subset."""
    coverage = defaultdict(lambda: defaultdict(set))
    matched = defaultdict(dict)
    flagged = defaultdict(dict)
    for frozen, rows in entries:
        game = frozen["game"]
        receipt = (game.get("shadow") or {}).get("ensemble") or {}
        capture = frozen.get("captured_at")
        if (frozen.get("status") != "FROZEN" or not capture or receipt.get("version") != VERSION
                or receipt.get("captured_at") != capture or receipt.get("sport") != frozen["sport"]):
            continue
        captured = instant(capture)
        cutoff = min(instant(frozen["scheduled_start"]) - FREEZE_LEAD, instant(frozen["cutoff"]))
        if not cutoff - MAX_CANDIDATE_AGE <= captured <= cutoff:
            continue
        game_id = str(frozen["game_id"])
        market_rows = {(str(row.get("market_id")), row["id"].rsplit(":", 1)[-1]): row for row in rows
                       if row.get("category") == "game_lines" and row.get("family") in FAMILIES and row.get("id")}
        seen = set()
        for market in game.get("markets", ()):
            mid, family = str(market.get("id")), market.get("family")
            if family not in FAMILIES or market.get("main") is False or family in seen:
                continue
            seen.add(family)
            key = frozen["sport"], family
            counts = coverage[key]
            counts["offered"].add(game_id)
            prediction = receipt.get("markets", {}).get(mid) or {}
            if not prediction or prediction.get("family") != family:
                continue
            quote_time = prediction.get("quoted_at")
            if (not quote_time or quote_time != market.get("quoted_at")
                    or not timedelta(0) <= captured - instant(quote_time).replace(microsecond=0) <= timedelta(minutes=10)):
                continue
            if not _probability(prediction.get("polymarket")):
                continue
            counts["quoted"].add(game_id)
            if receipt.get("status") == "baseline_only":
                counts["baseline_only"].add(game_id)
            if receipt.get("status") != "ensemble" or not all(_probability(prediction.get(name)) for name in METHODS):
                continue
            counts["forecast"].add(game_id)
            side = prediction["side"]
            primary = market_rows.get((mid, side))
            if (primary and primary.get("primary") and _settled(primary, prediction, captured)
                    and primary.get("grade") in {"WIN", "LOSS"}
                    and primary.get("payout") == int(primary["grade"] == "WIN")):
                matched[key].setdefault(game_id, (instant(primary["settled_at"]), prediction,
                                                  int(primary["grade"] == "WIN")))
            side_values = prediction.get("side_candidates") or {side: prediction}
            opportunities = [(value["candidate"] - value["polymarket"], side_key, value)
                             for side_key, value in side_values.items()
                             if all(_probability(value.get(name)) for name in METHODS)]
            if not opportunities:
                continue
            gap, best_side, best = max(opportunities, key=lambda value: (value[0], value[1]))
            if gap + 1e-12 >= GAP:
                counts["flagged"].add(game_id)
                row = market_rows.get((mid, best_side))
                if _settled(row, best, captured):
                    side = next((side for side in market.get("sides", ()) if side.get("key") == best_side), {})
                    price = gross_entry_price(market, side, captured)
                    priced = price is not None and price == row.get("entry_price") and price < best["candidate"]
                    flagged[key].setdefault(game_id, (row, best, priced))

    output = []
    for sport in SPORTS:
        for family in FAMILIES:
            key = sport, family
            counts = coverage[key]
            ordered = sorted(matched[key].items(), key=lambda item: (item[1][0], item[0]))
            games = [(value[1], value[2]) for _, value in ordered]
            flags = list(flagged[key].values())
            decisive = [(values, int(row["grade"] == "WIN")) for row, values, _ in flags
                        if row.get("grade") in {"WIN", "LOSS"} and row.get("payout") == int(row["grade"] == "WIN")]
            output.append({"sport": sport, "family": family, "version": VERSION, "status": "collecting" if len(games) < CHECKPOINT else "review",
                           "quoted_games": len(counts["quoted"]), "forecast_games": len(counts["forecast"]),
                           "baseline_only_games": len(counts["baseline_only"]),
                           "eligible_games": len(counts["offered"]), "games": len(games),
                           "gate_games": min(CHECKPOINT, len(games)), "min_games": CHECKPOINT,
                           "metrics": _scores(games), "checkpoint_metrics": _scores(games[:CHECKPOINT]),
                           "flags": {"minimum_gap": GAP, "forecast_games": len(counts["flagged"]),
                                     "settled_games": len(decisive), "metrics": _scores(decisive),
                                     **_gross([row for row, _, priced in flags if priced])}})
    return output
