"""Gate live prop probabilities on point-in-time validation of the exact simulator."""

from math import isclose

from pipeline.ledger.metrics import calibrated_blend, calibration_logit, fit_parameters, logistic


PROP_VERSIONS = {"NBA": "nba-box-v1", "NFL": "nfl-participation-v2"}
LARGE_PROP_EDGE = .30


def _probability(value):
    return type(value) in (int, float) and 0 <= value <= 1


def _current_groups(state, key):
    versions = state.get("versions", {})
    return {sport: groups for sport, groups in state.get(key, {}).items()
            if sport in PROP_VERSIONS and versions.get(sport) == PROP_VERSIONS[sport]}


def prop_parameters(state, sport):
    return _current_groups(state, "parameters").get(sport, {})


def fit_prop_calibration(rows, *, observed, previous):
    samples = []
    for row in rows:
        forecasts = row.get("forecasts", {})
        version = PROP_VERSIONS.get(row["sport"])
        raw, estimate = forecasts.get("raw"), forecasts.get("prop_estimate")
        if (row.get("category") != "player_props" or version is None or forecasts.get("prop_version") != version
                or not _probability(raw) or not _probability(estimate)):
            continue
        blend = forecasts.get("blend")
        market_fit = forecasts.get("recalibrated")
        samples.append({**row, "forecasts": {"raw": raw, "independent": estimate,
                                             "recalibrated": market_fit if _probability(market_fit) else raw,
                                             "blend": blend if _probability(blend) else raw}})
    parameters, audits = fit_parameters(
        samples, observed=observed, previous=_current_groups(previous, "parameters"),
        previous_audits=_current_groups(previous, "audits"), large_edge_threshold=LARGE_PROP_EDGE,
    )
    return {"versions": PROP_VERSIONS, "parameters": parameters, "audits": audits}


def price_prop(market, forecast, parameters, sport):
    sides = market["sides"]
    version = PROP_VERSIONS.get(sport)
    weights = parameters.get(market["family"], {})
    simulated = forecast.get("sides", {})
    variants = {}
    for side in sides:
        key, raw = side["key"], side.get("face")
        values = {"raw": raw}
        if version is not None and _probability(simulated.get(key)):
            values.update(prop_version=version, prop_estimate=simulated[key],
                          independent=forecast.get("independent_sides", {}).get(key))
        variants[key] = values
    if version is None or len(sides) != 2 or any("prop_estimate" not in values for values in variants.values()):
        return variants, "history_unavailable"
    primary = next((side for side in sides if side.get("long")), sides[0])
    other = next(side for side in sides if side is not primary)
    front, back = variants[primary["key"]], variants[other["key"]]
    if (not all(_probability(side["raw"]) and 0 < side["raw"] < 1 for side in (front, back))
            or not isclose(front["raw"] + back["raw"], 1, rel_tol=0, abs_tol=1e-6)):
        return variants, "quote_unavailable"
    recalibrated = front["raw"]
    if {"market_intercept", "market_slope"} <= weights.keys():
        recalibrated = logistic(weights["market_intercept"] + weights["market_slope"] * calibration_logit(front["raw"]))
    front["recalibrated"], back["recalibrated"] = recalibrated, 1 - recalibrated
    if not {"alpha", "beta"} <= weights.keys():
        return variants, "calibration_pending"
    model = calibrated_blend(front["raw"], front["prop_estimate"], weights["alpha"], weights["beta"])
    if abs(model - front["raw"]) >= LARGE_PROP_EDGE and not weights.get("large_edge_validated"):
        return variants, "large_edge_unverified"
    front["blend"], back["blend"] = model, 1 - model
    return variants, "calibrated"
