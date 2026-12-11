import hashlib
from copy import deepcopy
from dataclasses import replace

import numpy as np
from scipy.optimize import minimize
from scipy.special import expit, logit, logsumexp

from .official_scores import (
    fit_score_specialists, fit_score_weights, score_member_weights, score_specialist_draws, score_validation_probs,
)
from .ratings import (
    InsufficientHistory, apply_rating_snapshot, fit_ratings, identity, matchup_means, number,
    sport_name, timestamp, weighted_strength_rows,
)
from .scenarios import sample_availability, weather_shift

DRAWS = 12_288
OFFICIAL_SCORE_VERSION = "independent-joint-ensemble-v1"
_SCORING = np.asarray([0, 2, 3, 6, 7, 8])
_SCORE_MAP_AXIS_LIMIT = 18
_SCORE_MAP_MASS_SCALE = 1_000_000
_SCORE_MAP_MIX_SCALE = 1_000


def _weighted_score_summary(away, home, weights):
    away_mean, home_mean = [float(np.dot(scores, weights)) for scores in (away, home)]
    return {"away": away_mean, "home": home_mean, "total": away_mean + home_mean, "margin": home_mean - away_mean}


def _adjusted_residuals(game, ratings):
    residuals = np.array(ratings.residuals, dtype=float)
    center = np.average(residuals, weights=ratings.residual_weights, axis=0)
    residuals -= center
    lo, hi = np.quantile(residuals, [.008, .992], axis=0)
    residuals = np.clip(residuals, lo, hi)
    residuals -= np.average(residuals, weights=ratings.residual_weights, axis=0)
    raw_sds = np.sqrt(np.average(residuals ** 2, weights=ratings.residual_weights, axis=0))
    floors = np.clip(raw_sds, ratings.rules.min_sd, ratings.rules.max_sd)
    sample_counts = [ratings.sample_counts.get(identity(game[side]), 0) for side in ("away", "home")]
    widen = 1 + .16 / (1 + np.asarray(sample_counts) / 8)
    return residuals * (floors * widen / np.maximum(1, raw_sds)), floors


def _football_drive_scores(rng, expected, drives, prior):
    n = len(drives)
    drive_mean = np.clip(expected / drives, .05, 6.4)
    prior = np.log(np.asarray(prior))
    low, high = np.full(n, -2.), np.full(n, 2.)
    for _ in range(18):
        center = (low + high) / 2
        logs = prior + center[:, None] * _SCORING
        probabilities = np.exp(logs - logsumexp(logs, axis=1, keepdims=True))
        current = probabilities @ _SCORING
        low = np.where(current < drive_mean, center, low)
        high = np.where(current < drive_mean, high, center)
    sample = rng.random((n, int(np.max(drives))))
    last_cdf = np.cumsum(probabilities, axis=1)[:, :-1]
    categories = np.sum(sample[:, :, None] > last_cdf[:, None, :], axis=2)
    scoring = _SCORING[categories]
    active = np.arange(scoring.shape[1])[None, :] < drives[:, None]
    return np.sum(scoring * active, axis=1), np.sum((scoring >= 6) & active, axis=1)


def _football_ot(rng, ascore, hscore, expected, ratings, game):
    ties = np.flatnonzero(ascore == hscore)
    if not len(ties):
        return
    postseason = str(game.get("season_type") or game.get("seasonType") or "").lower() in {"3", "postseason", "post", "playoffs"}
    tie_probability = 0 if ratings.sport == "CFB" or postseason else min(.32, ratings.tie_rate / (len(ties) / len(ascore)))
    resolved = ties[rng.random(len(ties)) >= tie_probability]
    chance_home = expit((expected[resolved, 1] - expected[resolved, 0]) / 13)
    home_wins = rng.random(len(resolved)) < chance_home
    if ratings.sport == "CFB":
        # Integer college overtime scores include field goals, touchdowns and
        # later two-point rounds. The tied team can also score in a prior round.
        extra_loser = rng.choice([0, 3, 7], size=len(resolved), p=[.75, .19, .06])
        margin = rng.choice([2, 3, 6, 7, 8], size=len(resolved), p=[.16, .42, .14, .25, .03])
    else:
        extra_loser = rng.choice([0, 3, 7], size=len(resolved), p=[.76, .20, .04])
        margin = rng.choice([2, 3, 6, 7], size=len(resolved), p=[.01, .67, .27, .05])
    ascore[resolved] += extra_loser + margin * ~home_wins
    hscore[resolved] += extra_loser + margin * home_wins


def _football_scores(rng, means, effects, pace, ratings, game, *, draws=DRAWS):
    pace_shock = rng.normal(0, 1.12 if ratings.sport == "NFL" else 1.35, draws)
    shared_drives = np.clip(np.rint(pace + pace_shock), 6, 19).astype(int)
    drive_delta = rng.choice([-1, 0, 1], size=draws, p=[.20, .60, .20])
    drives = np.column_stack([shared_drives, shared_drives + drive_delta])
    pace_factor = shared_drives / pace
    residuals, sds = _adjusted_residuals(game, ratings)
    chosen = rng.choice(len(residuals), draws, p=ratings.residual_weights / np.sum(ratings.residual_weights))
    # Drives already supply most of the football variance. A restrained
    # residual shock preserves common game and team efficiencies.
    deviation = residuals[chosen] * np.clip((sds - 8.0) / 13, .13, .58)
    expected = np.maximum(2., means + effects + deviation) * (drives / pace)
    away, away_tds = _football_drive_scores(rng, expected[:, 0], drives[:, 0], ratings.rules.base_scoring)
    home, home_tds = _football_drive_scores(rng, expected[:, 1], drives[:, 1], ratings.rules.base_scoring)
    regulation = (away.copy(), home.copy())
    _football_ot(rng, away, home, expected, ratings, game)
    # Individual props consume the shared team's actual touchdown opportunity.
    away_tds += (away - regulation[0] + 1) // 7
    home_tds += (home - regulation[1] + 1) // 7
    return away, home, pace_factor, regulation, {"touchdowns": {"away": away_tds, "home": home_tds}}


def _basketball_scores(rng, means, effects, pace, ratings, game, *, draws=DRAWS):
    residuals, _ = _adjusted_residuals(game, ratings)
    chosen = rng.choice(len(residuals), draws, p=ratings.residual_weights / np.sum(ratings.residual_weights))
    residual = residuals[chosen] * .92
    # The common residual carries observed pace and shooting covariance.
    paces = np.clip(pace * (1 + .36 * np.sum(residual, axis=1) / max(1, sum(means))), pace * .72, pace * 1.32)
    differential = means[1] - means[0]
    # Close late games have more foul possessions; large leads tend to slow.
    late_state = np.abs(differential + residual[:, 1] - residual[:, 0])
    adjustment = np.where(late_state < 4, .78, np.where(late_state > 22, -.80, 0.))
    adjustment -= np.mean(adjustment)
    expected = means + effects + residual + adjustment[:, None]
    score = np.maximum(0, np.rint(expected + rng.uniform(-.5, .5, (draws, 2)))).astype(int)
    away, home = score[:, 0].copy(), score[:, 1].copy()
    regulation = (away.copy(), home.copy())
    # This is a short overtime scoring model conditioned on the teams' expected
    # efficiencies. College overtime is five minutes of a forty-minute game.
    duration = 48 if ratings.sport == "NBA" else 40
    ot_periods = np.zeros(draws, dtype=np.int8)
    for _ in range(8):
        ties = np.flatnonzero(away == home)
        if not len(ties):
            break
        ot_periods[ties] += 1
        overtime = rng.poisson(np.clip(expected[ties] * (5 / duration), 1.5, 22.))
        away[ties] += overtime[:, 0]
        home[ties] += overtime[:, 1]
    ties = np.flatnonzero(away == home)
    home_wins = rng.random(len(ties)) < expit(differential / 12)
    away[ties] += ~home_wins
    home[ties] += home_wins
    return away, home, paces / pace, regulation, {"overtime_periods": ot_periods}


def _settlement_column(market, side, away, home, regulation, sport):
    family = market.get("family")
    key = side.get("key")
    if market.get("regulation_only"):
        away, home = regulation
    line = number(market.get("line"))
    if family == "moneyline" and key in {"away", "home"}:
        difference = (home - away) * (1 if key == "home" else -1)
        exact = number(market.get("tie_payout"))
        if exact is None and market.get("winner_without_tie") and sport == "NFL":
            exact = .5
    elif family == "total" and key in {"over", "under"} and line is not None:
        difference = (home + away - line) * (1 if key == "over" else -1)
        exact = number(market.get("exact_payout"))
    elif family == "spread" and key in {"home", "away"} and line is not None:
        difference = (home - away + line) * (1 if key == "home" else -1)
        exact = number(market.get("exact_payout"))
    else:
        return None
    if exact is None:
        rule = market.get("exact_rule")
        exact = .5 if rule in {"push", "split"} else 0. if rule == "no" else None
    equal = difference == 0
    if np.any(equal) and (exact is None or not 0 <= exact <= 1):
        return None
    exact = exact if exact is not None else 0.
    long_side = side.get("long", key in ({"home", "over"} if family != "moneyline" else {"home"}))
    if not long_side:
        exact = 1 - exact
    return np.where(difference > 0, 1., np.where(difference < 0, 0., exact)), equal


def _calibrated_prob(p, sports, parameters):
    clip = lambda value: np.clip(value, .001, .999)
    m, s = logit(clip(p)), logit(clip(sports))
    def get(key, default):
        value = number(parameters.get(key))
        return value if value is not None else default
    corrected = expit(get("market_intercept", 0.) + get("market_slope", 1.) * m)
    target = expit(m + get("alpha", 0.) + get("beta", 0.) * (s - m))
    return float(corrected), float(target)


def _build_joint_market_tilt(markets, away, home, regulation, sport, calibration):
    n = len(away)
    columns, targets, rows = [], [], {}
    for market in markets:
        identifier = str(market.get("id") or market.get("slug"))
        sides = sorted(market.get("sides") or [], key=lambda side: not bool(side.get("long")))
        if market.get("family") not in {"moneyline", "spread", "total"} or not sides:
            continue
        market_rows = {}
        for side in sides:
            probability = number(side.get("face"))
            column = _settlement_column(market, side, away, home, regulation, sport)
            if probability is None or not 0 <= probability <= 1 or column is None:
                continue
            settlement, exact = column
            market_rows[side["key"]] = (probability, settlement, exact)
        if not market_rows:
            continue
        primary = next(iter(market_rows))
        price, settle, _ = market_rows[primary]
        parameters = calibration.get(market["family"], {})
        if not isinstance(parameters, dict):
            parameters = {}
        corrected, target = _calibrated_prob(price, float(np.mean(settle)), parameters)
        if np.any(settle != settle[0]):
            columns.append(settle)
            targets.append(target)
        rows[identifier] = (market_rows, primary, corrected)
    if not columns:
        weights = np.full(n, 1 / n)
    else:
        x = np.column_stack(columns)
        target = np.asarray(targets)
        ridge = .0015

        def objective(tilt):
            shift = x @ tilt
            total = logsumexp(shift)
            values = np.exp(shift - total)
            return (float(total - np.log(n) - tilt @ target + ridge / 2 * (tilt @ tilt)),
                    values @ x - target + ridge * tilt)

        fit = minimize(objective, np.zeros(len(columns)), jac=True, method="L-BFGS-B",
                       bounds=[(-10., 10.)] * len(columns), options={"maxiter": 60, "gtol": 1e-8})
        shift = x @ fit.x
        weights = np.exp(shift - logsumexp(shift))
    output = {}
    for identifier, (market_rows, primary, corrected) in rows.items():
        output[identifier] = {}
        for key, (raw, settlement, exact) in market_rows.items():
            output[identifier][key] = {
                "raw": raw,
                "recalibrated": corrected if key == primary else 1 - corrected,
                "independent": float(np.mean(settlement)),
                "blend": float(np.dot(weights, settlement)),
                "push": float(np.dot(weights, exact)),
                "win": float(np.dot(weights, settlement == 1)),
            }
    return weights, output


def _official_markets(markets, sport, base, ensemble, weights, calibration, *, quote_metadata=True):
    output = {}
    for market in markets:
        if market.get("family") not in {"moneyline", "spread", "total"}:
            continue
        identifier = str(market.get("id") or market.get("slug"))
        rows = {}
        for side in market.get("sides", ()):
            result = _settlement_column(market, side, *ensemble, sport)
            if result is None:
                continue
            settle, exact = result
            base_result = _settlement_column(market, side, *base, sport)
            raw = number(side.get("face")) if quote_metadata else None
            parameters = calibration.get(market["family"]) or {}
            corrected = (_calibrated_prob(raw, raw, parameters)[0] if raw is not None and 0 <= raw <= 1
                         and isinstance(parameters, dict) else raw)
            rows[side["key"]] = {
                "raw": raw, "recalibrated": corrected,
                "independent": float(np.mean(base_result[0])) if base_result is not None else None,
                "blend": float(np.clip(weights @ settle, 0, 1)),
                "push": float(np.clip(weights @ exact, 0, 1)),
                "win": float(np.clip(weights @ (settle == 1), 0, 1)),
                "model_version": OFFICIAL_SCORE_VERSION,
            }
        if rows:
            output[identifier] = rows
    return output


def _official_distribution(game, specialists, rng, effects, base):
    pools = {"sports_simulator": base}
    if specialists is not None:
        pools.update(score_specialist_draws(game, specialists, rng, len(base[0]), effects=effects))
    shares = (score_member_weights(specialists, pools) if len(pools) > 1
              else {"sports_simulator": 1.})
    members = [(pools[name], weight) for name, weight in shares.items() if weight > 0]
    away = np.concatenate([pool[0] for pool, _ in members])
    home = np.concatenate([pool[1] for pool, _ in members])
    regulation = tuple(np.concatenate([pool[2][side] for pool, _ in members]) for side in range(2))
    weights = np.concatenate([np.full(len(pool[0]), weight / len(pool[0])) for pool, weight in members])
    return (away, home, regulation), weights / weights.sum(), shares


def _nba_score_transfer(scores, transfer):
    """Correct NBA score margins while preserving each simulated game total."""
    if transfer is None or not np.any(transfer):
        return scores
    away, home, (reg_away, reg_home) = scores
    transfer = np.tile(transfer, len(home) // len(transfer))
    total = away + home
    overtime = reg_away == reg_home
    # Keep overtime draws tied in regulation, with both final scores at
    # least their respective regulation scores.
    lo = np.where(overtime, reg_home, 0)
    hi = np.where(overtime, total - reg_away, total)
    target = home + transfer
    adjusted = np.clip(np.rint(target).astype(int), lo, hi)
    tie = 2 * adjusted == total
    home_leads = (2 * target > total) | ((2 * target == total) & (home > away))
    resolved = adjusted + np.where(home_leads, 1, -1)
    resolved = np.where((resolved >= lo) & (resolved <= hi), resolved, home)
    adjusted = np.where(tie, resolved, adjusted)
    adjusted_away = total - adjusted
    regulation = (np.where(overtime, reg_away, adjusted_away), np.where(overtime, reg_home, adjusted))
    return adjusted_away, adjusted, regulation


def _histogram(values, weights):
    unique, reverse = np.unique(values, return_inverse=True)
    counts = np.bincount(reverse, weights=weights)
    return [{"value": int(k), "probability": float(v)} for k, v in zip(unique, counts)]


def _score_map(away, home, regulation, weights, markets, sport):
    """Summarize paired final scores and allocate each bin using exact settlements."""
    away_min, home_min = int(away.min()), int(home.min())
    away_range = int(away.max()) - away_min
    home_range = int(home.max()) - home_min
    step = 1 + max(away_range, home_range) // _SCORE_MAP_AXIS_LIMIT
    columns, rows = 1 + away_range // step, 1 + home_range // step
    cell_indices = (home - home_min) // step * columns + (away - away_min) // step
    occupied, inverse = np.unique(cell_indices, return_inverse=True)
    cell_mass = np.bincount(inverse, weights=weights)

    def summarize(payout, line=None, *, market=None):
        positive = np.bincount(inverse, weights=weights * (payout == 1))
        partial = np.bincount(inverse, weights=weights * ((payout > 0) & (payout < 1)))
        mix = np.column_stack((positive, partial)) / cell_mass[:, None]
        market_id = (market.get("id") or market.get("slug")) if market else None
        return {
            "line": line,
            "market": str(market_id) if market_id is not None else None,
            "regulation_only": bool(market and market.get("regulation_only")),
            "probabilities": [float(positive.sum()), float(partial.sum()), float(weights[payout == 0].sum())],
            "mix": np.rint(mix * _SCORE_MAP_MIX_SCALE).astype(int).tolist(),
        }

    overlays = {"winner": summarize(np.where(home > away, 1., np.where(home < away, 0., .5)))}
    reference_sides = {"moneyline": "home", "spread": "home", "total": "over"}
    for market in markets:
        family = market.get("family")
        if market.get("main") is False or family not in reference_sides:
            continue
        side = next((side for side in market.get("sides") or () if side.get("key") == reference_sides[family]), None)
        if side is None:
            continue
        result = _settlement_column(market, side, away, home, regulation, sport)
        if result is not None:
            key = "winner" if family == "moneyline" else family
            overlays[key] = summarize(result[0], number(market.get("line")), market=market)

    return {
        "away_min": away_min, "home_min": home_min, "step": step, "columns": columns, "rows": rows,
        "cells": np.column_stack((occupied, np.rint(cell_mass * _SCORE_MAP_MASS_SCALE))).astype(int).tolist(),
        "overlays": overlays,
    }


def _quantiles(values, weights):
    ranks = np.argsort(values, kind="stable")
    cdf = np.cumsum(weights[ranks])
    quantiles = np.searchsorted(cdf, [.05, .25, .5, .75, .95])
    return [int(values[ranks[i]]) for i in quantiles]


def prepare_ratings(games, history, as_of):
    """Fit one point-in-time training snapshot for a batch of games in one sport."""
    games = list(games)
    if not games or len({sport_name(game["sport"]) for game in games}) != 1:
        raise ValueError("A ratings batch must contain games from one sport")
    cutoff = min(timestamp(as_of), *(timestamp(game["start"]) for game in games))
    return fit_ratings(games[0], history, cutoff, exclude_game_ids=[game["id"] for game in games])


def prepare_official_score_blend(games, history, as_of, *, adjusted=False):
    specialists = fit_score_specialists(games, history, as_of, adjusted=adjusted)
    if specialists is None or not specialists.validation:
        return specialists
    validation = specialists.validation
    # Reuse a ratings fit across the historical block. Every game being
    # scored here is still in the future relative to that baseline fit.
    while validation:
        try:
            ratings = prepare_ratings([row.game for row in validation], history, validation[0].as_of)
        except InsufficientHistory:
            validation = validation[len(validation) // 2 + 1:]
        else:
            break
    if not validation:
        return specialists
    draws = 512
    simulator = _football_scores if ratings.rules.football else _basketball_scores
    rng = np.random.default_rng(183)
    positions = np.linspace(0, len(validation) - 1, min(24, len(validation)), dtype=int)
    evidence = []
    for index in positions:
        row = validation[index]
        means, pace = matchup_means(row.game, ratings)
        away, home, *_ = simulator(rng, means, np.zeros((draws, 2)), pace, ratings, row.game, draws=draws)
        base = score_validation_probs(away, home, row.margin_lines, row.total_lines)
        evidence.append(replace(row, predictions={**row.predictions, "sports_simulator": base}))
    weights = fit_score_weights(evidence, specialists.weights)
    return replace(specialists, weights=weights)


def candidate_score_probabilities(game, markets, specialists, inputs):
    """Reuse the live simulation and its random state for a matched score test."""
    if specialists is None or not inputs.get("score"):
        return {}
    base, effects, rng = inputs["score"]
    ensemble, weights, members = _official_distribution(game, specialists, deepcopy(rng), effects, base)
    if len(members) < 2:
        return {}
    transfer = inputs.get("nba_transfer")
    base = _nba_score_transfer(base, transfer)
    ensemble = _nba_score_transfer(ensemble, transfer)
    prices = _official_markets(markets, specialists.sport, base, ensemble, weights, {}, quote_metadata=False)
    return {key: {side: row["blend"] for side, row in rows.items()} for key, rows in prices.items()}


def forecast_game(game, history, markets, conditions, as_of, calibration=None, *, ratings=None,
                  official=False, specialists=None, trial_inputs=None):
    """Fit inputs available as of this run and return coherent contract forecasts."""
    cutoff = min(timestamp(as_of), timestamp(game["start"]))
    if (ratings is None or ratings.sport != sport_name(game["sport"])
            or ratings.context_as_of > cutoff or str(game["id"]) not in ratings.excluded_game_ids):
        ratings = fit_ratings(game, history, cutoff)
    means, pace = matchup_means(game, ratings)
    conditions = conditions or {}
    hashed = hashlib.sha256(f"{ratings.sport}/{game['id']}/{game['start']}/joint-v1".encode()).digest()
    seed = int.from_bytes(hashed[:8], "little")
    rng = np.random.default_rng(seed)
    means, pace, rating_evidence = apply_rating_snapshot(game, ratings, means, pace, conditions.get("ratings"), cutoff)
    injury_rng = np.random.default_rng(seed ^ 0xCA11) if ratings.sport in {"CFB", "CBB", "WCBB"} else rng
    transfer = np.empty(DRAWS) if official and ratings.sport == "NBA" else None
    injury_effect, participation, injury_tags = sample_availability(game, conditions, ratings, injury_rng, DRAWS,
                                                                  as_of=cutoff, nba_transfer=transfer)
    weather_effect, weather_applied = weather_shift(game, conditions, ratings, rng, DRAWS, as_of=cutoff)
    effects = injury_effect + weather_effect
    simulator = _football_scores if ratings.rules.football else _basketball_scores
    away, home, pace_factor, regulation, extras = simulator(rng, means, effects, pace, ratings, game)
    independent_weights = np.full(DRAWS, 1 / DRAWS)
    base = (away, home, regulation)
    display_base = _nba_score_transfer(base, transfer)
    independent_scores = _weighted_score_summary(*display_base[:2], independent_weights)
    if official:
        # Keep this sports-only simulation as the existing prop model's input.
        # The official game distribution combines the complete joint draws.
        if trial_inputs is not None:
            trial_inputs["score"] = base, effects, deepcopy(rng)
            if transfer is not None:
                trial_inputs["nba_transfer"] = transfer
        ensemble, weights, members = _official_distribution(game, specialists, rng, effects, base)
        ensemble = _nba_score_transfer(ensemble, transfer)
        values = _official_markets(markets or [], ratings.sport, display_base, ensemble, weights, calibration or {})
        simulation_weights = independent_weights
        away, home, regulation = ensemble
    else:
        weights, values = _build_joint_market_tilt(markets or [], away, home, regulation, ratings.sport, calibration or {})
        simulation_weights = weights
    scores = {"away": away, "home": home, "margin": home - away, "total": home + away}
    display_effect = np.mean(effects, axis=0)
    if transfer is not None:
        display_effect += np.mean(transfer) * np.array([-1, 1])
    team_strength = weighted_strength_rows(game, ratings, means + display_effect)
    visuals = {key: _histogram(draw, weights) for key, draw in scores.items()}
    visuals["percentiles"] = {key: _quantiles(draw, weights) for key, draw in scores.items()}
    visuals["score_map"] = _score_map(away, home, regulation, weights, markets or (), ratings.sport)
    primary_labels = {"Offense", "Defense", "Tempo", "Recent form", "Matchup edge"}
    visuals["team_strength"] = [row for row in team_strength if row["label"] in primary_labels]
    visuals["matchup"] = [row for row in team_strength if row["label"] not in primary_labels or row["label"] == "Tempo"]
    return {
        "projected": _weighted_score_summary(away, home, weights),
        "independent_projected": independent_scores,
        "win": {name: float(np.dot(weights, outcome)) for name, outcome in
                (("away", away > home), ("home", home > away), ("tie", home == away))},
        "markets": values,
        "visuals": visuals,
        "training": {"games": ratings.games, "earliest_start": ratings.earliest, "latest_start": ratings.latest,
                     "fit_as_of": ratings.context_as_of.isoformat(),
                     "pace_games": ratings.pace_games, "pace_estimate": pace, "weather_applied": weather_applied,
                     "efficiency_rating": rating_evidence,
                     "injury_tags": injury_tags, "draws": len(weights), "effective_draws": float(1 / (weights @ weights)),
                     "teams": {side: ratings.sample_counts.get(identity(game[side]), 0) for side in ("away", "home")}},
        **({"model_version": OFFICIAL_SCORE_VERSION, "model_members": members} if official else {}),
        "simulation": {"away": base[0].tolist(), "home": base[1].tolist(), "weights": simulation_weights.tolist(),
                       "pace_factor": pace_factor.tolist(),
                       "participation": {key: value.tolist() for key, value in participation.items()},
                       **{key: ({side: value.tolist() for side, value in data.items()} if isinstance(data, dict)
                                else data.tolist()) for key, data in extras.items()}},
    }
