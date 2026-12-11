"""Estimate NBA prop statistics from shared minutes and basketball opportunities."""

from collections import defaultdict
from datetime import timedelta
from hashlib import blake2b

import numpy as np

from .props import (
    NBA_CATEGORIES, NBA_COMPONENTS, NBA_STATS, _chart_participation, _data_candidates, _history,
    _rotation_minutes, _stats, _team_fields, _team_side, box_value, identity, timestamp,
)
from .settings import SPORTS


MIN_APPEARANCES = 4
MAX_SCENARIOS = 512
STANDARD_MINUTES = 48
_SIDES = ("away", "home")
_SHOT_FIELDS = ("field_goals_attempted", "field_goals_made", "threes_attempted", "threes",
                "free_throws_attempted", "free_throws_made")
_TEAM_FIELDS = ("field_goals_attempted", "field_goals_made", "turnovers")
_SUPPORTED_FAMILIES = set(NBA_STATS) | NBA_COMPONENTS.keys()


def _contexts(draws):
    """Sample weighted score and participation scenarios together with a fixed work bound."""
    away, home = (draws.get(side) for side in _SIDES)
    if away is None or home is None or len(away) != len(home) or not len(away):
        return np.ones(MAX_SCENARIOS), np.full(MAX_SCENARIOS, STANDARD_MINUTES), {}, {}
    size = len(away)
    weights = np.asarray(draws.get("weights", ()), dtype=float)
    if weights.shape != (size,) or np.any(~np.isfinite(weights) | (weights < 0)) or weights.sum() <= 0:
        weights = np.ones(size)
    n = min(size, MAX_SCENARIOS)
    quantile = (np.arange(n) + .5) / n
    cdf = np.cumsum(weights)
    indices = np.searchsorted(cdf, cdf[-1] * quantile, side="right")

    def sampled(values, fill):
        if values is None or len(values) != size:
            return np.full(n, fill)
        values = np.asarray(values, dtype=float)[indices]
        return np.where(np.isfinite(values), values, fill)

    pace = np.clip(sampled(draws.get("pace_factor"), 1.), .75, 1.28)
    length = STANDARD_MINUTES + 5 * np.clip(sampled(draws.get("overtime_periods"), 0.), 0., 6.)
    scores = {side: sampled(draws[side], np.nan) for side in _SIDES}
    participation = {str(key): sampled(values, np.nan) for key, values in (draws.get("participation") or {}).items()}
    return pace, length, scores, participation


def _team_box(game):
    return {side: (game.get(side) or {}).get("stats") or {} for side in _SIDES}


def _safe_box(stats, field):
    value = box_value(stats, field)
    return value if value is not None and value >= 0 else np.nan


def _joined_profiles(game, history, teams, limit):
    completed = {}
    margins = {}
    recent = defaultdict(set)
    values = defaultdict(list)
    # This pass joins real team boxes to the player rows. Results are eligible
    # under the same pregame information boundary as the player history.
    for row in history:
        played = timestamp(row.get("start"))
        if not played or not timedelta() < limit - played <= timedelta(days=150):
            continue
        final = timestamp(row.get("final_at")) or played + timedelta(hours=SPORTS["NBA"].final_buffer_hours)
        known = timestamp(row.get("observed_at")) or final
        if (not played <= final <= limit or not played <= known <= limit or str(row.get("id")) == str(game.get("id"))
                or str(row.get("status") or "final").lower() not in {"final", "completed", "post", "status_final", "status_final_overtime"}):
            continue
        event = str(row.get("id") or "")
        if not event or row.get("game_id"):
            host = _team_side(row.get("team_id"), teams)
            if host and (box_value(_stats(row), "minutes") or 0) > 0:
                recent[host].add(played)
            continue
        if event in completed:
            continue
        sides = _team_fields(row)
        if not any(keys & other for keys in sides.values() for other in teams.values()):
            continue
        boxes = _team_box(row)
        scores = [_safe_box(row.get("score") or {}, side) for side in _SIDES]
        for side, opposite in (("home", "away"), ("away", "home")):
            team_id = (row.get(side) or {}).get("id")
            site = _team_side(team_id, teams)
            if site:
                recent[site].add(played)
                own = [_safe_box(boxes[side], field) for field in _TEAM_FIELDS]
                other = [_safe_box(boxes[opposite], field) for field in _TEAM_FIELDS]
                points = _safe_box(row.get("score") or {}, side)
                values[site].append((played, (*own, *other, points)))
                margins[played, str(team_id)] = abs(scores[0] - scores[1])
        completed[event] = (sides, boxes)
    profiles = {}
    for side, rows in values.items():
        times, observations = zip(*rows, strict=True)
        observations = np.asarray(observations)
        weights = np.exp2([-((limit - played).total_seconds() / 86400) / 50 for played in times])
        known = np.isfinite(observations)
        weighted = (np.where(known, observations, 0.) * weights[:, None]).sum(axis=0)
        mass = known.T @ weights
        profiles[side] = np.divide(weighted, mass, out=np.full(7, np.nan), where=known.sum(axis=0) >= MIN_APPEARANCES)
    return completed, {side: set(sorted(times, reverse=True)[:8]) for side, times in recent.items()}, profiles, margins


def _opportunities(own, other):
    own_attempts, own_made, _ = own
    opponent_attempts, opponent_made, opponent_turnovers = other
    return {"assists": own_made, "rebounds": own_attempts + opponent_attempts - own_made - opponent_made,
            "blocks": opponent_attempts, "steals": opponent_turnovers}


def _rows(model, at):
    current = []
    for played, weight, player in model["rows"]:
        stats = _stats(player)
        minutes = box_value(stats, "minutes")
        if (timedelta() < at - played <= timedelta(days=150) and minutes is not None
                and 0 < minutes <= 78 and _chart_participation(player, stats, "NBA") is True):
            current.append((played, weight, player, stats, minutes))
    return current


def _sampled_indices(quantiles, weights):
    cumulative = np.cumsum(weights)
    return np.searchsorted(cumulative, cumulative[-1] * quantiles, side="right")


def _rng(game, player):
    key = player.get("id") or identity(player.get("name"))
    seed = blake2b(f"{game.get('id')}:{game['start']}:{key}:nba-outcomes".encode(), digest_size=8).digest()
    return np.random.default_rng(int.from_bytes(seed, "big"))


def _minutes(rows, side, recent, participation, length, quantiles, observed_margins, projected_margins):
    weights = np.array([row[1] for row in rows])
    observations = np.array([row[4] for row in rows])
    typical = float(np.average(observations, weights=weights))
    active = np.array([row[0] in recent.get(side, ()) for row in rows])
    shift = 0.
    if np.count_nonzero(active) >= 3:
        # A role change moves the center but preserves the historical spread of minutes.
        recent_center = np.average(observations[active], weights=weights[active])
        recent_mass = np.count_nonzero(active)
        shift = (recent_center - typical) * recent_mass / (recent_mass + MIN_APPEARANCES)
    chosen = _sampled_indices(quantiles, weights)
    known = np.isfinite(observed_margins)
    if np.count_nonzero(known) >= 4 * MIN_APPEARANCES:
        boundary = np.quantile(observed_margins[known], .75)
        wide = known & (observed_margins >= boundary)
        close = known & (observed_margins < boundary)
        if min(np.count_nonzero(wide), np.count_nonzero(close)) >= MIN_APPEARANCES:
            for eligible, drawn in ((wide, projected_margins >= boundary), (close, projected_margins < boundary)):
                chosen[drawn] = np.flatnonzero(eligible)[_sampled_indices(quantiles[drawn], weights[eligible])]
    regulation = np.minimum(observations[chosen], STANDARD_MINUTES) + shift
    return np.clip(regulation * length / STANDARD_MINUTES * participation, 0., length)


def _score_factor(draw_scores, profile_points):
    if draw_scores is None or not np.isfinite(profile_points) or profile_points <= 0:
        return 1.
    return np.clip(np.where(np.isfinite(draw_scores), draw_scores / profile_points, 1.), .72, 1.28)


def _stat_context(profiles, side, pace, scores):
    other = "home" if side == "away" else "away"
    own = profiles.get(side, np.full(7, np.nan))
    opponent = profiles.get(other, np.full(7, np.nan))
    # Fold each team's offensive opportunities together with what its opponent has allowed.
    own_attempts, own_made, own_turnovers = np.mean([own[:3], opponent[3:6]], axis=0)
    opposing_attempts, opposing_made, opposing_turnovers = np.mean([opponent[:3], own[3:6]], axis=0)
    made = np.minimum(own_attempts * pace, own_made * _score_factor(scores.get(side), own[6]))
    opposing_made = np.minimum(opposing_attempts * pace, opposing_made * _score_factor(scores.get(other), opponent[6]))
    return _opportunities((own_attempts * pace, made, own_turnovers * pace),
                          (opposing_attempts * pace, opposing_made, opposing_turnovers * pace))


def _estimate_count(actual, old_volume, new_volume, known, weights, quantiles, rng):
    mean_rate = float(np.dot(weights[known], actual[known]) / np.dot(weights[known], old_volume[known]))
    selected = np.flatnonzero(known)[_sampled_indices(quantiles, weights[known])]
    residuals = actual[selected] - old_volume[selected] * mean_rate
    residuals = residuals * np.sqrt(new_volume / old_volume[selected])
    expected = np.maximum(new_volume * mean_rate + residuals, 0.)
    return np.floor(expected + rng.random(len(expected))).astype(int)


def _shots(rows, minutes, pace, length, weights, quantiles, rng):
    data = np.asarray([[_safe_box(row[3], field) for field in _SHOT_FIELDS] for row in rows])
    field_total, field_made, threes_total, threes_made, free_total, free_made = data.T
    attempts = np.column_stack((field_total - threes_total, threes_total, free_total))
    makes = np.column_stack((field_made - threes_made, threes_made, free_made))
    known = np.all(np.isfinite(data), axis=1) & np.all((0 <= makes) & (makes <= attempts), axis=1)
    points = np.asarray([_safe_box(row[3], "points") for row in rows])
    known &= (2 * makes[:, 0] + 3 * makes[:, 1] + makes[:, 2] == points)
    if np.count_nonzero(known) < MIN_APPEARANCES:
        return {}
    historical_minutes = np.array([row[4] for row in rows])
    # Preserve shot-type volume dependencies by sampling the same historical game.
    opportunity = minutes * pace * STANDARD_MINUTES / length
    scored = []
    for shot_attempts, shot_makes in zip(attempts.T, makes.T, strict=True):
        taken = _estimate_count(shot_attempts, historical_minutes, opportunity, known, weights, quantiles, rng)
        past_attempts = np.dot(weights[known], shot_attempts[known])
        past_makes = np.dot(weights[known], shot_makes[known])
        converted = rng.beta(past_makes + .5, past_attempts - past_makes + .5, size=len(minutes))
        scored.append(rng.binomial(taken, converted))
    twos, threes, free_throws = scored
    return {"points": 2 * twos + 3 * threes + free_throws, "threes": threes}


def _archived_context(rows, side, completed, teams):
    output = []
    for _, _, player, _, _ in rows:
        event = player.get("chart_event")
        team_id = player.get("team_id")
        event_teams, boxes = completed.get(event, ({}, {}))
        played_side = _team_side(team_id, event_teams)
        if not played_side or _team_side(team_id, teams) != side:
            output.append({})
            continue
        opposite = "home" if played_side == "away" else "away"
        output.append(_opportunities(*([_safe_box(boxes[box_side], field) for field in _TEAM_FIELDS]
                                       for box_side in (played_side, opposite))))
    return output


def _player_event_key(played, player):
    return played, str(player.get("id") or identity(player.get("name"))), str(player.get("team_id") or "")


def _count_outcomes(rows, minutes, pace, length, context, historical_context, quantiles, rng):
    historical_minutes = np.array([row[4] for row in rows])
    weights = np.array([row[1] for row in rows])
    result = _shots(rows, minutes, pace, length, weights, quantiles, rng)
    for family in NBA_STATS:
        if family in result:
            continue
        actual = np.asarray([_safe_box(row[3], family) for row in rows])
        known = np.isfinite(actual)
        if np.count_nonzero(known) < MIN_APPEARANCES:
            continue
        old, new = historical_minutes, minutes * pace
        if family in context:
            observed = np.asarray([entry.get(family, np.nan) for entry in historical_context])
            offered = context[family]
            supported = known & np.isfinite(observed) & (observed > 0)
            if np.count_nonzero(supported) >= MIN_APPEARANCES and np.all(np.isfinite(offered) & (offered >= 0)):
                old, new, known = old * (observed / STANDARD_MINUTES), minutes * (offered / length), supported
                result[family] = np.minimum(np.ceil(offered).astype(int),
                                            _estimate_count(actual, old, new, known, weights, quantiles, rng))
                continue
        result[family] = _estimate_count(actual, old, new, known, weights, quantiles, rng)
    if "points" in result and "threes" in result:
        result["points"] = np.maximum(result["points"], 3 * result["threes"])
    if all(family in result for family in NBA_COMPONENTS["pra"]):
        result["pra"] = sum(result[family] for family in NBA_COMPONENTS["pra"])
    if all(family in result for family in NBA_CATEGORIES):
        double_digits = sum((result[family] >= 10).astype(int) for family in NBA_CATEGORIES)
        result.update(double_double=(double_digits >= 2).astype(int), triple_double=(double_digits >= 3).astype(int))
    return result


def forecast_nba_outcomes(game, markets, history, conditions, captured, score_draws=None):
    """Return shared conditional outcomes and play probabilities for supported prop lines."""
    start, at = timestamp(game.get("start")), timestamp(captured)
    if game.get("sport") != "NBA" or not start or not at or at >= start:
        return {}
    offered = [row for row in markets if row.get("category") == "player_props"
               and row.get("family") in _SUPPORTED_FAMILIES and row.get("id")]
    if not offered:
        return {}
    history = tuple(row for row in history or () if row.get("verified_final") is not False
                    and str(row.get("sport", "NBA")).upper() == "NBA")
    conditions = conditions or {}
    injuries = []
    for row in conditions.get("injuries") or ():
        observed = timestamp(row.get("observed_at") or row.get("published_at") or row.get("reported_at"))
        if observed is not None and observed <= at:
            injuries.append(row)
    teams = _team_fields(game)
    grouped, _, recent = _history(game, history, "NBA", at, chart_markets=offered)
    models, players = _data_candidates(game, offered, grouped, teams, {**conditions, "injuries": injuries}, "NBA")
    if not models:
        return {}
    completed, windows, profiles, margins = _joined_profiles(game, history, teams, at)
    # Attach event IDs only to the market players; other players contribute minutes only.
    event_keys = {_player_event_key(played, player): player["chart_event"]
                  for entries in recent.values() for played, _, player in entries}
    pace, length, scores, availability = _contexts(score_draws or {})
    projected_margins = np.abs(scores["away"] - scores["home"]) if scores else np.full(len(pace), np.nan)
    rotations, training = {}, {}
    team_sides = {key: model["side"] for key, model in models.items()}
    complete = {side: sum(model["means"]["minutes"] for model in models.values()
                          if model["side"] == side) >= 205 for side in _SIDES}
    for key, model in models.items():
        rows = _rows(model, at)
        if not rows:
            continue
        rng = _rng(game, model["latest"])
        quantiles = rng.random(len(pace))
        chance = rng.random(len(pace))
        player = model["latest"]
        supplied = availability.get(str(player.get("id")), availability.get(key, np.full(len(pace), np.nan)))
        prior = np.select([chance < model["play"] - model["limited"], chance < model["play"]], [1., .58])
        participation = np.where(np.isfinite(supplied), np.clip(supplied, 0., 1.), prior)
        observed_margins = np.asarray([margins.get((played, str(row.get("team_id"))), np.nan)
                                       for played, _, row, _, _ in rows])
        rotations[key] = _minutes(rows, model["side"], windows, participation, length, quantiles,
                                  observed_margins, projected_margins)
        training[key] = rows, quantiles, rng
    if rotations:
        # Scale minutes once per player and scenario before computing any stat.
        for index, game_length in enumerate(length):
            allotted = _rotation_minutes({key: minutes[index] for key, minutes in rotations.items()},
                                         team_sides, complete, game_length)
            for key, minutes in allotted.items():
                rotations[key][index] = minutes

    forecasts = {}
    context = {side: _stat_context(profiles, side, pace, scores) for side in _SIDES}
    for key in set(players.values()) & rotations.keys():
        rows, quantiles, rng = training[key]
        minutes = rotations[key]
        if len(rows) < MIN_APPEARANCES or not np.any(minutes > 0):
            continue
        side = team_sides[key]
        attached = [(played, weight, {**player, "chart_event": event_keys.get(_player_event_key(played, player))},
                     stats, old_minutes)
                    for played, weight, player, stats, old_minutes in rows]
        archived = _archived_context(attached, side, completed, teams)
        outcomes = _count_outcomes(rows, minutes, pace, length, context[side], archived, quantiles, rng)
        played = minutes > 0
        count = int(np.count_nonzero(played))
        forecasts[key] = ({family: (values[played], np.full(count, 1 / count), (None,) * count)
                           for family, values in outcomes.items()}, count / len(pace), len(rows))
    output = {}
    for market in offered:
        identifier = str(market["id"])
        distributions, play, games = forecasts.get(players.get(identifier), ({}, None, None))
        if market["family"] in distributions:
            output[identifier] = {"distribution": distributions[market["family"]],
                                  "play_probability": play, "history_games": games}
    return output
