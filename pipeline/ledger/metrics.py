"""Matched forecast metrics, flat-cost paper returns, and walk-forward fits."""

import math
from collections import defaultdict
from statistics import mean, stdev

from pipeline.common import instant, stamp

FORECASTS = ("raw", "recalibrated", "independent", "blend")
TIERS = ("MENTAL PLAY", "STRONG PLAY", "PLAY", "UNDERDOG VALUE", "CAUTION", "PASS")
GRADE_KEYS = {"WIN": "wins", "LOSS": "losses", "PUSH": "pushes", "VOID": "voids", "SPLIT": "splits"}
TRAINING_GAMES = 50
HOLDOUT_GAMES = 20
ONE_SIDED_95 = 1.645


def tier(model, face):
    if model is None or face is None:
        return None
    edge = round(model - face, 12)
    if model >= .5:
        if edge >= .08:
            return "MENTAL PLAY"
        if edge >= .05:
            return "STRONG PLAY"
        if edge >= .025:
            return "PLAY"
        if edge < 0:
            return "CAUTION"
    elif edge >= .04:
        return "UNDERDOG VALUE"
    return "PASS"


def bounded(value):
    return min(1 - 1e-6, max(1e-6, value))


def logit(value):
    p = bounded(value)
    return math.log(p / (1 - p))


def logistic(value):
    return 1 / (1 + math.exp(-max(-35, min(35, value))))


def _probability(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1


def model_winner_side(projection):
    """Use the frozen outright win chances shown on the matchup card."""
    projection = projection or {}
    favorites = []
    for side in ("away", "home"):
        chance = projection.get(f"{side}_win")
        if _probability(chance) and chance > .5:
            favorites.append(side)
    return favorites[0] if len(favorites) == 1 else None


def qualified_play_side(market):
    """Select one side by pregame edge before looking at any settlement."""
    if market.get("main") is False or market.get("family") == "moneyline":
        return None
    if market.get("family") not in {"spread", "total"} and market.get("category") != "player_props":
        return None
    leader = None
    best_edge = 0
    for side in market.get("sides", ()):
        edge = side.get("edge")
        if (side.get("tier") not in TIERS[:4] or not _probability(side.get("model"))
                or not _probability(side.get("face")) or not _probability(edge) or not side.get("key")):
            continue
        edge = round(edge, 12)
        if edge > best_edge:
            best_edge, leader = edge, side["key"]
        elif edge == best_edge:
            leader = None
    return leader


def summary(rows):
    records = {}
    for row in rows:
        grade = row.get("grade")
        if grade not in GRADE_KEYS or row.get("record_kind") != "play":
            continue
        key = (row["sport"], row["category"], row["tier"])
        record = records.setdefault(key, {**dict.fromkeys(GRADE_KEYS.values(), 0),
                                           "priced_count": 0, "return_sum": 0.0})
        record[GRADE_KEYS[grade]] += 1
        if row.get("roi") is not None:
            record["priced_count"] += 1
            record["return_sum"] += row["roi"]
    output = []
    for (sport, category, label), record in sorted(records.items(),
            key=lambda item: (item[0][0], item[0][1], TIERS.index(item[0][2]))):
        decided = record["wins"] + record["losses"]
        roi = record.pop("return_sum")
        output.append({"sport": sport, "category": category, "tier": label, **record,
                       "win_pct": record["wins"] / decided if decided else None,
                       "roi": roi / record["priced_count"] if record["priced_count"] else None})
    return output


def reliability(pairs):
    buckets = []
    for i in range(10):
        lower, upper = i / 10, (i + 1) / 10
        chosen = [(p, y) for p, y in pairs if lower <= p < upper or (i == 9 and p == 1)]
        if chosen:
            size = len(chosen)
            buckets.append({"min": lower, "max": upper, "n": size,
                            "predicted": sum(p for p, _ in chosen) / size,
                            "actual": sum(y for _, y in chosen) / size})
    return buckets


def score(pairs):
    size = len(pairs)
    if not size:
        return {"n": 0, "brier": None, "log_loss": None, "buckets": []}
    return {"n": size, "brier": sum((p - y) ** 2 for p, y in pairs) / size,
            "log_loss": -sum(y * math.log(bounded(p)) + (1-y) * math.log1p(-bounded(p))
                             for p, y in pairs) / size, "buckets": reliability(pairs)}


def health(rows, projections):
    sports = defaultdict(list)
    for row in rows:
        sports[row["sport"]].append(row)
    output = {}
    for sport in sorted(set(sports) | set(projections)):
        eligible = [row for row in sports[sport] if row.get("primary")
                    and row.get("grade") in {"WIN", "LOSS"}
                    and all(row.get("forecasts", {}).get(name) is not None for name in FORECASTS)]
        variants = {}
        by_family = defaultdict(list)
        for row in eligible:
            by_family[row["family"]].append(row)
        for name in FORECASTS:
            variants[name] = score([(row["forecasts"][name], int(row["grade"] == "WIN"))
                                    for row in eligible])
        closing = [row["clv"] for row in sports[sport] if row.get("clv") is not None
                   and row.get("tier") in TIERS[:4]]
        matched = projections.get(sport, [])
        margin = [abs(row["model_margin"] - row["actual_margin"]) for row in matched]
        total = [abs(row["model_total"] - row["actual_total"]) for row in matched]
        output[sport] = {"forecasts": variants, "matched": len(eligible),
                         "families": {family: {name: score([
                             (row["forecasts"][name], int(row["grade"] == "WIN"))
                             for row in sample]) for name in FORECASTS}
                             for family, sample in by_family.items()},
                         "clv": {"n": len(closing), "mean": sum(closing) / len(closing) if closing else None},
                         "margin_mae": sum(margin) / len(margin) if margin else None,
                         "total_mae": sum(total) / len(total) if total else None,
                         "score_sample": len(matched)}
    return output


def _calibration_games(rows, observed):
    groups = defaultdict(list)
    seen = set()
    for row in rows:
        forecasts = row.get("forecasts", {})
        freeze = row.get("freeze", {})
        if (not row.get("primary") or row.get("grade") not in {"WIN", "LOSS"}
                or freeze.get("status") != "FROZEN" or not freeze.get("captured_at") or not row.get("settled_at")
                or any(not isinstance(forecasts.get(name), (int, float)) or not 0 <= forecasts[name] <= 1
                       for name in FORECASTS)):
            continue
        captured, settled = instant(freeze["captured_at"]), instant(row["settled_at"])
        if not captured < settled <= observed:
            continue
        unique = (row["sport"], row["family"], row["game_id"], row["market_id"])
        if unique not in seen:
            seen.add(unique)
            groups[(row["sport"], row["family"])].append((captured, settled, row))
    return groups


def calibration_logit(value):
    return logit(min(.999, max(.001, value)))


def calibrated_blend(raw, independent, alpha, beta):
    market = calibration_logit(raw)
    return logistic(market + alpha + beta * (calibration_logit(independent) - market))


def _challengers(training):
    import numpy as np
    from scipy.optimize import minimize

    features = np.array([(calibration_logit(row["forecasts"]["raw"]),
                          calibration_logit(row["forecasts"]["independent"]),
                          int(row["grade"] == "WIN")) for row in training])
    market, independent, outcome = features.T
    games = defaultdict(int)
    for row in training:
        games[row["game_id"]] += 1
    weights = np.array([1 / games[row["game_id"]] for row in training])

    def fit(offset, predictor, start, bounds):
        def objective(coefficients):
            z = offset + coefficients[0] + coefficients[1] * predictor
            return float(np.sum(weights * (np.logaddexp(0, z) - outcome * z))
                         + 20 * np.sum((coefficients - np.asarray(start)) ** 2))

        result = minimize(objective, start, method="L-BFGS-B", bounds=bounds)
        return tuple(map(float, result.x)) if result.success else None

    return {"blend": fit(market, independent - market, (0, 0), [(-1, 1), (0, 1)]),
            "recalibrated": fit(0, market, (0, 1), [(-1, 1), (.2, 2)])}


def _loss(probability, outcome):
    return -math.log(bounded(probability if outcome else 1 - probability))


def _passes_holdout(holdout, variant, coefficients):
    if coefficients is None:
        return False
    intercept, slope = coefficients
    comparisons = {name: defaultdict(list) for name in (variant, "raw")}
    for row in holdout:
        forecasts = row["forecasts"]
        if variant == "blend":
            candidate = calibrated_blend(forecasts["raw"], forecasts["independent"], intercept, slope)
        else:
            candidate = logistic(intercept + slope * calibration_logit(forecasts["raw"]))
        actual = int(row["grade"] == "WIN")
        for baseline, games in comparisons.items():
            before = forecasts[baseline]
            games[row["game_id"]].append(((before - actual) ** 2 - (candidate - actual) ** 2,
                                          _loss(before, actual) - _loss(candidate, actual)))

    for games in comparisons.values():
        brier = [mean(loss[0] for loss in recorded) for recorded in games.values()]
        log_loss = [mean(loss[1] for loss in recorded) for recorded in games.values()]
        # Each matchup contributes one paired observation, including matchups
        # with many player props. A tiny positive average is not sufficient.
        if len(brier) < HOLDOUT_GAMES:
            return False
        margin = ONE_SIDED_95 * stdev(brier) / math.sqrt(len(brier))
        if mean(brier) <= max(1e-10, margin) or mean(log_loss) <= 0:
            return False
    return True


def fit_parameters(rows, *, observed, previous=None, previous_audits=None, large_edge_threshold=None):
    """Evaluate prospective probability calibration without using future grades."""
    observed = instant(observed)
    fitted = {sport: dict(families) for sport, families in (previous or {}).items()}
    audits = {sport: dict(families) for sport, families in (previous_audits or {}).items()}
    for (sport, family), group in _calibration_games(rows, observed).items():
        active = fitted.get(sport, {}).get(family, {})
        prior = audits.get(sport, {}).get(family, {})
        after = max(active.get("activated_at", ""), prior.get("evaluated_through", ""))
        game_times = {row["game_id"]: captured for captured, _, row in group if stamp(captured) > after}
        if len(game_times) < HOLDOUT_GAMES:
            continue
        latest_ids = set(sorted(game_times, key=lambda key: (game_times[key], str(key)))[-HOLDOUT_GAMES:])
        stop = min(game_times[key] for key in latest_ids)
        holdout = [row for _, _, row in group if row["game_id"] in latest_ids]
        training = [row for captured, settled, row in group
                    if row["game_id"] not in latest_ids and captured < stop and settled < stop]
        trained_games = len({row["game_id"] for row in training})
        if trained_games < TRAINING_GAMES or len({row["grade"] for row in training}) < 2:
            continue
        candidates = _challengers(training)
        decision = {"evaluated_through": stamp(max(game_times.values())), "training_games": trained_games,
                    "holdout_games": len(latest_ids)}
        adjustment = {}
        for variant, keys in (("blend", ("alpha", "beta")),
                              ("recalibrated", ("market_intercept", "market_slope"))):
            candidate = candidates[variant]
            promoted = len({row["grade"] for row in holdout}) == 2 and _passes_holdout(holdout, variant, candidate)
            decision[variant] = "promoted" if promoted else "retained"
            if promoted:
                adjustment.update(zip(keys, candidate, strict=True))
                if variant == "blend" and large_edge_threshold is not None:
                    tail = [row for row in holdout if abs(calibrated_blend(
                        row["forecasts"]["raw"], row["forecasts"]["independent"], *candidate
                    ) - row["forecasts"]["raw"]) >= large_edge_threshold]
                    approved = len({row["grade"] for row in tail}) == 2 and _passes_holdout(tail, variant, candidate)
                    adjustment["large_edge_validated"] = approved
                    decision["large_edge_holdout_games"] = len({row["game_id"] for row in tail})
                    decision["large_edge_validated"] = approved
        audits.setdefault(sport, {})[family] = decision
        if adjustment:
            fitted.setdefault(sport, {})[family] = {**active, **adjustment, "n": trained_games,
                                                   "activated_at": stamp(observed)}
    return fitted, audits
