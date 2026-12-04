"""Matched forecast metrics, flat-cost paper returns, and walk-forward fits."""

import math
from collections import defaultdict

FORECASTS = ("raw", "recalibrated", "independent", "blend")
TIERS = ("MENTAL PLAY", "STRONG PLAY", "PLAY", "UNDERDOG VALUE", "CAUTION", "PASS")
GRADE_KEYS = {"WIN": "wins", "LOSS": "losses", "PUSH": "pushes", "VOID": "voids", "SPLIT": "splits"}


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


def summary(rows):
    records = {}
    for row in rows:
        grade = row.get("grade")
        if grade not in GRADE_KEYS or not row.get("tier"):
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


def fit_parameters(rows, previous=None):
    from scipy.optimize import minimize
    import numpy as np

    groups = defaultdict(list)
    seen = set()
    for row in rows:
        forecasts = row.get("forecasts", {})
        if (not row.get("primary") or row.get("grade") not in {"WIN", "LOSS"}
                or forecasts.get("raw") is None or forecasts.get("independent") is None):
            continue
        unique = (row["sport"], row["family"], row["game_id"], row["market_id"])
        if unique not in seen:
            seen.add(unique)
            groups[(row["sport"], row["family"])].append(row)
    fitted = {sport: dict(families) for sport, families in (previous or {}).items()}
    for (sport, family), group in groups.items():
        event_ids = {row["game_id"] for row in group}
        if len(event_ids) < 50:
            continue
        features = np.array([(logit(row["forecasts"]["raw"]),
                              logit(row["forecasts"]["independent"]),
                              int(row["grade"] == "WIN")) for row in group])
        market, independent, outcome = features.T
        games = defaultdict(int)
        for row in group:
            games[row["game_id"]] += 1
        weights = np.array([1 / games[row["game_id"]] for row in group])

        def fit(offset, predictor, start, bounds):
            intercept, slope = start

            def objective(coefs):
                z = offset + coefs[0] + coefs[1] * predictor
                return float(np.sum(weights * (np.logaddexp(0, z) - outcome * z))
                             + 20 * ((coefs[0] - intercept) ** 2 + (coefs[1] - slope) ** 2))

            outcome_fit = minimize(objective, start, method="L-BFGS-B", bounds=bounds)
            return outcome_fit.x if outcome_fit.success else start

        alpha, beta = fit(market, independent - market, (0, 0), [(-1, 1), (0, 1)])
        offset, slope = fit(0, market, (0, 1), [(-1, 1), (.2, 2)])
        fitted.setdefault(sport, {})[family] = {"alpha": float(alpha), "beta": float(beta),
                                               "market_intercept": float(offset),
                                               "market_slope": float(slope),
                                               "n": len(event_ids)}
    return fitted
