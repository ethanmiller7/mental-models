"""Describe the verified result against the saved pregame score distribution."""

import math


def _points(value):
    if type(value) in (int, float) and 0 <= value < math.inf and value % 1 == 0:
        return int(value)
    return None


def _distribution(rows):
    if not isinstance(rows, list) or not rows:
        return {}
    scores = {}
    for row in rows:
        if not isinstance(row, dict):
            return {}
        points, probability = row.get("value"), row.get("probability")
        if (type(points) is not int or points in scores or type(probability) not in (int, float)
                or not 0 <= probability <= 1):
            return {}
        scores[points] = probability
    if not math.isclose(math.fsum(scores.values()), 1, abs_tol=1e-6):
        return {}
    return scores


def postgame_rarity(frozen, grades):
    """Read exact point histograms from a frozen forecast, including both teams' margins."""
    if not frozen or frozen.get("status") != "FROZEN" or not grades or grades.get("verified_final") is not True:
        return None
    actual = grades.get("actual")
    if not isinstance(actual, dict):
        return None
    away, home = (_points(actual.get(side)) for side in ("away", "home"))
    if away is None or home is None:
        return None

    visuals = (frozen.get("game") or {}).get("visuals") or {}
    readings = {}
    if margins := _distribution(visuals.get("margin")):
        margin = abs(home - away)
        if margin:
            mass = math.fsum(weight for value, weight in margins.items() if abs(value) >= margin)
        else:
            mass = margins.get(0, 0)
        readings["margin"] = {"points": margin, "probability": mass / math.fsum(margins.values())}

    totals = _distribution(visuals.get("total"))
    if totals and min(totals) >= 0:
        total = home + away
        mass = math.fsum(totals.values())
        expected = math.fsum(points * weight for points, weight in totals.items()) / mass
        if total >= expected:
            direction = "at_or_above"
            tail = math.fsum(weight for points, weight in totals.items() if points >= total)
        else:
            direction = "at_or_below"
            tail = math.fsum(weight for points, weight in totals.items() if points <= total)
        readings["total"] = {"points": total, "direction": direction, "probability": tail / mass}
    return readings or None
