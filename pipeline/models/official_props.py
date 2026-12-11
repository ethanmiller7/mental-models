"""Quote-independent NBA and NFL player forecasts with exact contract payouts."""

from collections import defaultdict
from datetime import timedelta
from math import exp, fsum, isclose, log

import numpy as np

from .nba_count_props import BLEND as NBA_COUNT_BLEND, REVISION as NBA_COUNT_REVISION, forecast_nba_count_props
from .props import (
    NFL_ORDER, _chart_participation, _historical_player, _history, _protected, _settles_fair, _stats,
    _team_fields, _team_side, box_value, clears, identity, is_yes, number, timestamp,
)
from .settings import SPORTS

VERSION = "official-player-ensemble-v1"
MIN_HISTORY = 4
HISTORY_LIMIT = 32
WEIGHT_EVALUATIONS = 6

NFL_EXPOSURES = {
    "pass_attempts": ("offensive_snaps",),
    "pass_completions": ("pass_attempts",),
    "passing_yards": ("pass_attempts",),
    "passing_tds": ("pass_attempts",),
    "interceptions_thrown": ("pass_attempts",),
    "rushing_attempts": ("offensive_snaps",),
    "rushing_yards": ("rushing_attempts",),
    "receiving_yards": ("receptions",),
    "receiving_tds": ("receptions",),
    "longest_reception": ("receptions",),
    "targets": ("offensive_snaps",),
    "receptions": ("targets",),
    "scrimmage_yards": ("rushing_attempts", "targets"),
    "touchdowns_scored": ("rushing_attempts", "targets"),
    "fantasy_ppr": ("offensive_snaps",),
}


def _player_rows(rows, market, teams, sport):
    family = market.get("family")
    exposures = ("minutes",) if sport == "NBA" else NFL_EXPOSURES.get(family, ())
    result = []
    seen = set()
    for played, _, player in _historical_player(rows, market, teams):
        event, stats = player["chart_event"], _stats(player)
        if event in seen or _chart_participation(player, stats, sport) is not True:
            continue
        stat = box_value(stats, family, for_grade=True)
        if stat is None:
            continue
        seen.add(event)
        row = player["chart_game"]
        final = timestamp(row.get("final_at")) or played + timedelta(hours=SPORTS[sport].final_buffer_hours)
        known = max(final, timestamp(row.get("observed_at")) or final, timestamp(player.get("observed_at")) or final)
        team = _team_side(player.get("team_id"), teams)
        values = [box_value(stats, field) for field in exposures]
        exposure = fsum(values) if values and all(value is not None and value >= 0 for value in values) else None
        result.append((played, known, stat, exposure, player.get("first_half_only"), team))
    current = [row for row in result if result and result[0][5] and row[5] == result[0][5]]
    selected = current if len(current) >= MIN_HISTORY else result
    return tuple(reversed(selected[:HISTORY_LIMIT]))


def _recency(played, at, half_life):
    return np.array([exp(-log(2) * (at - time).total_seconds() / (86400 * half_life))
                     for time in played], dtype=float)


def _role_distribution(rows, sport, at, family):
    """Resample actual values with greater weight on recent, similar roles."""
    if len(rows) < MIN_HISTORY:
        return None, None
    elapsed = 35 if sport == "NBA" else 105
    played, _, stats, exposure, protections, _ = zip(*rows, strict=True)
    values = np.asarray(stats, dtype=float)
    weights = _recency(played, at, elapsed)
    similar = weights.copy()
    known = np.array([value is not None for value in exposure])
    if np.count_nonzero(known) < MIN_HISTORY:
        return (values, similar / similar.sum(), protections), None

    exp_values = np.array([value if value is not None else 0 for value in exposure])
    exp_known = exp_values[known]
    exp_weights = weights[known]
    workload = float(np.average(exp_known, weights=exp_weights))
    recent = exp_known[-min(len(exp_known), 4):]
    upcoming = .65 * float(np.mean(recent)) + .35 * workload
    role_scale = max(2., workload * .40)
    similar[known] *= np.exp(-.5 * ((exp_known - upcoming) / role_scale) ** 2) + .15
    empirical = (values, similar / similar.sum(), protections)
    if workload <= 0 or np.count_nonzero(exp_known > 0) < MIN_HISTORY:
        return empirical, None

    # Independently predict opportunity volume and use a regularized regression
    # to convert a change in role into a change in the player's box score.
    production = values[known]
    mean = float(np.average(production, weights=exp_weights))
    centered = exp_known - workload
    variance = float(np.average(centered * centered, weights=exp_weights))
    covariance = float(np.average(centered * (production - mean), weights=exp_weights))
    slope = covariance / (variance + role_scale**2 / max(3., float(exp_weights.sum())))
    # Project a workload distribution, then integrate the conditional outcome
    # forecast over it. Preserve early-exit scenarios using their observed roles.
    ordered = np.argsort(exp_known)
    quantiles = np.searchsorted(np.cumsum(exp_weights[ordered]) / exp_weights.sum(),
                                [.1, .3, .5, .7, .9])
    volumes = np.maximum(0., exp_known[ordered[quantiles]] + upcoming - workload)
    flags = tuple(flag for flag, supported in zip(protections, known, strict=True) if supported)
    role = np.where([flag is True for flag in flags], np.minimum(volumes[:, None], exp_known), volumes[:, None])
    residuals = production - mean - slope * centered
    predicted = mean + slope * (role - workload) + residuals
    if family not in {"passing_yards", "rushing_yards", "receiving_yards", "scrimmage_yards", "fantasy_ppr"}:
        predicted = np.maximum(0., predicted)
    if family in {"double_double", "triple_double"}:
        predicted = np.minimum(1., predicted)
    if family in {"receptions", "pass_completions", "passing_tds", "interceptions_thrown",
                  "rushing_attempts", "receiving_tds", "pass_attempts", "targets"}:
        predicted = np.minimum(np.round(role), predicted)
    predicted = np.round(predicted, 2) if family == "fantasy_ppr" else np.round(predicted)
    mass = np.tile(exp_weights / (len(volumes) * exp_weights.sum()), len(volumes))
    return empirical, (predicted.ravel(), mass, flags * len(volumes))


def _distance(a, b):
    values, weights, _ = a
    targets, mass, _ = b
    order = np.argsort(targets)
    targets, mass = targets[order], mass[order]
    prefix_mass = np.concatenate(([0.], np.cumsum(mass)))
    prefix_total = np.concatenate(([0.], np.cumsum(targets * mass)))
    before = np.searchsorted(targets, values)
    distance = values * (2 * prefix_mass[before] - prefix_mass[-1]) + prefix_total[-1] - 2 * prefix_total[before]
    return float(weights @ distance)


def _training_losses(rows, sport, family, grid):
    """Fit a blend on genuine expanding historical forecasts of the same stat."""
    score = np.zeros(len(grid))
    snapshots = 0
    for i in range(max(MIN_HISTORY, len(rows) - WEIGHT_EVALUATIONS), len(rows)):
        played, _, actual, *_ = rows[i]
        cutoff = played - timedelta(minutes=15)
        prior = [row for row in rows[:i] if row[1] <= cutoff]
        first, second = _role_distribution(prior, sport, cutoff, family)
        if second is None:
            continue
        a, b = first[0], second[0]
        error_a = float(first[1] @ np.abs(a - actual))
        error_b = float(second[1] @ np.abs(b - actual))
        cross_a, cross_b, cross = _distance(first, first), _distance(second, second), _distance(first, second)
        total = grid * error_a + (1 - grid) * error_b
        dispersion = grid**2 * cross_a + (1 - grid)**2 * cross_b + 2 * grid * (1 - grid) * cross
        scale = max(1., float(np.median(np.abs(a))))
        score += (total - .5 * dispersion) / scale
        snapshots += 1
    return score, snapshots


def _native_sides(market, projection):
    sides = market.get("sides") or ()
    estimates = projection.get("sides") or {}
    if len(sides) != 2 or is_yes(sides[0]) == is_yes(sides[1]):
        return None
    keys = [side.get("key") for side in sides]
    if not all(key is not None for key in keys) or len(set(keys)) != len(keys):
        return None
    values = [number(estimates.get(key)) for key in keys]
    if any(value is None or not 0 <= value <= 1 for value in values) or not isclose(fsum(values), 1., abs_tol=1e-8):
        return None
    return sides, {key: value for key, value in zip(keys, values, strict=True)}


def _payout(distribution, market, face, probability, protected, fair):
    values, weights, protections = distribution
    payouts = []
    for value, protection in zip(values, protections, strict=True):
        wins = clears(value, market)
        if wins is None or (protected and not wins and protection is not True and protection is not False):
            return None
        payouts.append(face if protected and not wins and protection else float(wins))
    given_play = fsum(mass * payout for mass, payout in zip(weights, payouts, strict=True))
    return probability * given_play + (1 - probability) * face if fair else given_play


def blend_official_props(game, markets, history, projected, captured, *, conditions=None):
    """Blend verified prop distributions before applying the exchange's payout rule.

    Returns the existing evidence and statistics with separate official fields.
    The only market-price input is to a contract's explicit fair-value payout.
    """
    sport = game.get("sport")
    start, at = timestamp(game.get("start")), timestamp(captured)
    if sport not in {"NBA", "NFL"} or not start or not at:
        return projected
    at = min(start, at)
    working = [market for market in markets if market.get("category") == "player_props"
               and (projected.get(str(market.get("id"))) or {}).get("sides")]
    if not working:
        return projected
    grouped, _, recent = _history(game, history, sport, at, chart_markets=working)
    teams = _team_fields(game)
    nba_counts = forecast_nba_count_props(game, working, history, grouped, conditions, at) if sport == "NBA" else {}
    positions, terms, training = {}, {}, defaultdict(dict)
    grid = np.array([.2, .35, .5, .65, .8])
    for market in working:
        identifier = str(market.get("id"))
        projection = projected[identifier]
        native = _native_sides(market, projection)
        if native is None:
            continue
        family = market.get("family")
        sides, estimates = native
        terms[identifier] = (market, sides, estimates)
        if family in NFL_ORDER or market.get("split_on_tie") or clears(0, market) is None:
            continue
        player_id = str(market.get("player_id") or "")
        name = identity(market.get("player_name"))
        key = (player_id or name, family)
        if key not in positions:
            records = recent.get(("id", player_id)) or recent.get(name) or ()
            rows = _player_rows(records, market, teams, sport)
            current = _role_distribution(rows, sport, at, family)
            positions[key] = current
            if current[1] is not None:
                training[family][key] = _training_losses(rows, sport, family, grid)
    weights = {}
    for family, fitted in training.items():
        losses = sum((scores for scores, _ in fitted.values()), np.zeros(len(grid)))
        # Keep small samples near equal weights rather than selecting an extreme.
        risk = losses + 4. * (grid - .5)**2
        weights[family] = (float(grid[np.argmin(risk)]), sum(count for _, count in fitted.values()))

    output = dict(projected)
    for identifier, (market, sides, estimates) in terms.items():
        front = next(side for side in sides if is_yes(side))
        back = next(side for side in sides if side is not front)
        family = market.get("family")
        projection = dict(projected[identifier])
        if family == "most_passing_yards" and not market.get("split_on_tie"):
            # A tie's payout is unresolved for this contract.
            continue
        face = number(front.get("face"))
        probability = number(projection.get("play_probability"))
        protected, fair = _protected(market), _settles_fair(market)
        if (protected or fair) and (face is None or not 0 <= face <= 1 or probability is None
                                    or not 0 < probability <= 1):
            continue
        key = (str(market.get("player_id") or "") or identity(market.get("player_name")), family)
        empirical, opportunity = positions.get(key, (None, None))
        ratio, comparisons = weights.get(family, (.5, 0))
        members = {"opportunity_simulation": (1 / 3, estimates[front["key"]], number(projection.get("expected")))}
        for name, distribution, mass in (("similar_roles", empirical, ratio),
                                          ("workload_regression", opportunity, 1 - ratio)):
            if distribution is not None:
                prediction = _payout(distribution, market, face, probability, protected, fair)
                if prediction is not None:
                    values, distribution_weights, _ = distribution
                    members[name] = (2 / 3 * mass, prediction, float(values @ distribution_weights))
        mass = fsum(weight for weight, _, _ in members.values())
        official = min(1., max(0., fsum(weight * value for weight, value, _ in members.values()) / mass))
        expected = [(weight, value) for weight, _, value in members.values() if value is not None]
        revision = None
        if identifier in nba_counts:
            chance, expected_count = nba_counts[identifier]
            # Some contracts explicitly use the last fair price when the player
            # does not appear. The sports forecast is conditional on playing.
            if fair:
                chance = probability * chance + (1 - probability) * face
            official = (1 - NBA_COUNT_BLEND) * official + NBA_COUNT_BLEND * chance
            revision = NBA_COUNT_REVISION
        projection.update(
            official_sides={front["key"]: official, back["key"]: 1. - official},
            official_version=VERSION,
            official_members={name: (1 - NBA_COUNT_BLEND if revision else 1) * weight / mass
                              for name, (weight, _, _) in members.items()},
            official_weight_observations=comparisons,
        )
        if revision:
            projection["official_revision"] = revision
            projection["official_members"]["team_opportunities"] = NBA_COUNT_BLEND
        if expected:
            baseline = fsum(weight * value for weight, value in expected) / fsum(weight for weight, _ in expected)
            projection["official_expected"] = round((1 - NBA_COUNT_BLEND) * baseline + NBA_COUNT_BLEND * expected_count
                                                    if revision else baseline, 3)
        elif revision:
            projection["official_expected"] = round(expected_count, 3)
        output[identifier] = projection
    return output


def candidate_prop_probabilities(game, markets, history, conditions, captured, simulation):
    """Produce matched player candidates using the same game scenarios and rules."""
    if not simulation:
        return {}
    props = [market for market in markets if market.get("category") == "player_props"]
    if not props:
        return {}
    if game["sport"] == "NFL":
        from .props import project_props

        projected = project_props(game, props, history, conditions, simulation, as_of=captured,
                                  use_nfl_outcomes=True)
        return {key: value["sides"] for key, value in projected.items()
                if value.get("nfl_outcomes_applied") and value.get("sides")}
    if game["sport"] != "NBA":
        return {}
    from .official_nba_outcomes import forecast_nba_outcomes

    estimates = forecast_nba_outcomes(game, props, history, conditions, captured, simulation)
    output = {}
    for market in props:
        identifier = str(market["id"])
        estimate = estimates.get(identifier)
        sides = market.get("sides") or ()
        if estimate is None or len(sides) != 2 or is_yes(sides[0]) == is_yes(sides[1]):
            continue
        front = next(side for side in sides if is_yes(side))
        protected, fair = _protected(market), _settles_fair(market)
        face = number(front.get("face"))
        if (protected or fair) and (face is None or not 0 <= face <= 1):
            continue
        probability = _payout(estimate["distribution"], market, face, estimate["play_probability"], protected, fair)
        if probability is not None:
            probability = min(1., max(0., probability))
            output[identifier] = {side["key"]: probability if is_yes(side) else 1. - probability for side in sides}
    return output
