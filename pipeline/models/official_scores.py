"""Fit score-only specialists and a chronological blend without market prices."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta
from heapq import heappop, heappush

import numpy as np
from scipy.optimize import minimize

from .ratings import _game_pace, identity, score_pair, sport_name, timestamp
from .settings import SPORTS


BASE_MEMBER = "sports_simulator"
EFFICIENCY_MEMBER = "drive_possession"
DISTRIBUTION_MEMBER = "margin_total"
_FINAL_STATUSES = {"FINAL", "COMPLETED", "POST", "STATUS_FINAL", "STATUS_FINAL_OVERTIME"}
_POINTS = {"NFL": 23, "CFB": 27, "NBA": 113, "CBB": 71, "WCBB": 68}
_HISTORY_LIMIT = 12000
_VALIDATION_LIMIT = 96
_VALIDATION_DRAWS = 192
_PREGAME = timedelta(minutes=15)


@dataclass(frozen=True)
class _Game:
    game: dict
    start: object
    ready: object
    score: tuple
    pace: float | None


@dataclass(frozen=True)
class _Row:
    game: _Game
    cutoff: object
    direct: tuple
    efficiency: tuple


@dataclass(frozen=True)
class _Distribution:
    coefficients: np.ndarray
    residuals: np.ndarray
    margin_bins: np.ndarray
    bin_edges: np.ndarray
    margin_mass: np.ndarray | None = None


@dataclass(frozen=True)
class ScoreValidation:
    game: dict
    as_of: object
    margin_lines: np.ndarray
    total_lines: np.ndarray
    actual: np.ndarray
    predictions: dict


@dataclass(frozen=True)
class ScoreSpecialists:
    sport: str
    as_of: object
    state: object
    direct: _Distribution
    efficiency: _Distribution | None
    weights: dict
    validation: tuple
    history_games: int
    opportunity_games: int
    tie_rate: float


def _final_rows(history, sport, limit, excluded):
    rules = SPORTS[sport]
    versions = {}
    for game in history:
        if sport_name(game.get("sport", sport)) != sport or game.get("verified_final") is False:
            continue
        status = game.get("status")
        if isinstance(status, dict):
            kind = status.get("type") or status
            status = kind.get("name") or kind.get("state") if isinstance(kind, dict) else kind
        if status and str(status).upper() not in _FINAL_STATUSES:
            continue
        try:
            start = timestamp(game["start"])
            final = timestamp(game["final_at"]) if game.get("final_at") else start + timedelta(hours=rules.final_buffer_hours)
            observed = timestamp(game["observed_at"]) if game.get("observed_at") else final
            score = score_pair(game)
        except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
            continue
        ready = max(final, observed)
        teams = tuple(identity(game.get(side)) for side in ("away", "home"))
        key = str(game.get("id") or (start, teams))
        if (key in excluded or not all(teams) or teams[0] == teams[1] or final < start or ready > limit
                or start >= limit or any(value is None or value < 0 or not value.is_integer() for value in score)):
            continue
        earlier = versions.get(key)
        if earlier is None or earlier.ready < ready:
            versions[key] = _Game(game, start, ready, score, _game_pace(game, rules))
    return sorted(versions.values(), key=lambda row: (row.start, str(row.game.get("id", ""))))[-_HISTORY_LIMIT:]


class _TeamHistory:
    """Track point and opportunity observations only after a result is available."""

    def __init__(self, sport, *, adjusted=False):
        self.sport = sport
        self.rules = SPORTS[sport]
        self.center = _POINTS[sport]
        self.prior = 12 if sport in {"CFB", "CBB", "WCBB"} else 7
        self.adjusted = adjusted
        self.teams = {}
        self.league = np.zeros(3)
        self.venue_points = 0.
        self.venue_games = 0
        self.pending = []
        self.sequence = 0

    def _decay(self, team, at):
        if team not in self.teams:
            return np.zeros(7)
        last, values = self.teams[team]
        age = (at - last).total_seconds() / 86400
        return values * 2 ** (-age / self.rules.recency_days)

    def add(self, row):
        offsets = self._opponent_offsets(row) if self.adjusted else None
        heappush(self.pending, (row.ready, self.sequence, row, offsets))
        self.sequence += 1

    def advance(self, at):
        while self.pending and self.pending[0][0] <= at:
            ready, _, row, offsets = heappop(self.pending)
            self.league += (2, sum(row.score), 1)
            if offsets is not None:
                adjustments, venue, margin = offsets
                if venue:
                    self.venue_games += 1
                    self.venue_points += venue * (row.score[1] - row.score[0] - margin) / 2
            for index, side in enumerate(("away", "home")):
                team = identity(row.game[side])
                own, opponent = row.score[index], row.score[1 - index]
                observations = np.asarray((1, own, opponent, 1, row.pace, own, opponent) if row.pace
                                          else (1, own, opponent, 0, 0, 0, 0), dtype=float)
                if offsets is not None:
                    observations -= adjustments[index]
                self.teams[team] = ready, self._decay(team, ready) + observations

    def _league_points(self):
        n, scored, _ = self.league
        return (scored + 50 * self.center) / (n + 50)

    def _describe(self, team, at, center):
        count, points, allowed, known, pace, volume_points, volume_allowed = self._decay(team, at)
        natural = self.rules.natural_pace
        prior = self.prior
        offense = (points + center * prior) / (count + prior) / center - 1
        defense = (allowed + center * prior) / (count + prior) / center - 1
        samples = pace + natural * prior
        units = samples / (known + prior) / natural - 1
        rate = center / natural
        scoring = (volume_points + center * prior) / samples / rate - 1
        conceding = (volume_allowed + center * prior) / samples / rate - 1
        return offense, defense, units, scoring, conceding

    def _opponent_offsets(self, row):
        # Capture opponent strength as it stood before this fixture, even when
        # the result is only available after another game has finished.
        center = self._league_points()
        cutoff = row.start - _PREGAME
        ao, ad, _, ar, ac = self._describe(identity(row.game["away"]), cutoff, center)
        ho, hd, _, hr, hc = self._describe(identity(row.game["home"]), cutoff, center)
        venue = _venue(row.game)
        home_edge = venue * self.venue_points / (self.venue_games + self.rules.context_prior_samples)
        pace_points = (row.pace or 0.) * center / self.rules.natural_pace
        rate_venue = home_edge if row.pace is not None else 0.
        adjusted_away = (0., center * hd - home_edge, center * ho + home_edge,
                         0., 0., pace_points * hc - rate_venue, pace_points * hr + rate_venue)
        adjusted_home = (0., center * ad + home_edge, center * ao - home_edge,
                         0., 0., pace_points * ac + rate_venue, pace_points * ar - rate_venue)
        return (adjusted_away, adjusted_home), venue, center * (ho + ad - ao - hd)

    def features(self, game, at):
        center = self._league_points()
        ao, ad, ap, ar, ac = self._describe(identity(game["away"]), at, center)
        ho, hd, hp, hr, hc = self._describe(identity(game["home"]), at, center)
        venue = _venue(game)
        direct = (1.0, venue, ao, ad, ho, hd, abs(ho - hd - ao + ad), ap, hp, center / self.center - 1)
        efficiency = (1.0, venue, ap, hp, ar, ac, hr, hc, center / self.center - 1)
        return direct, efficiency


def _venue(game):
    host = identity((game.get("venue") or {}).get("home_team_id"))
    if host and host in {identity(game["home"]), identity(game["away"])}:
        return 1. if host == identity(game["home"]) else -1.
    return 0. if game.get("neutral") else 1.


def _build_rows(history, sport, limit, *, adjusted=False):
    state = _TeamHistory(sport, adjusted=adjusted)
    rows = []
    for row in history:
        cutoff = row.start - _PREGAME
        state.advance(cutoff)
        direct, efficiency = state.features(row.game, cutoff)
        rows.append(_Row(row, cutoff, direct, efficiency))
        state.add(row)
    state.advance(limit)
    return state, rows


def _solve(features, targets, weights, penalty):
    matrix = features.T @ (weights[:, None] * features)
    np.fill_diagonal(matrix, matrix.diagonal() + penalty)
    return np.linalg.solve(matrix, features.T @ (weights[:, None] * targets))


def _efficiency_scores(predictions, sport):
    nominal = SPORTS[sport].natural_pace
    pace_range = (6., 19.) if SPORTS[sport].football else (77., 124.) if sport == "NBA" else (42., 100.)
    pace = np.clip(nominal * predictions[..., 0], *pace_range)
    return pace[..., None] * np.clip(predictions[..., 1:], .15, 2.6) * (_POINTS[sport] / nominal)


def _direct_scores(predictions, sport):
    margin, total = np.moveaxis(predictions * _POINTS[sport], -1, 0)
    return np.stack(((total - margin) / 2, (total + margin) / 2), axis=-1)


def _train_coefficients(features, targets, weights):
    regularization = np.full(features.shape[1], .8)
    regularization[:2] = (.00001, 2.)
    coefficients = _solve(features, targets, weights, regularization)
    errors = targets - features @ coefficients
    scale = np.maximum(np.median(np.abs(errors), axis=0) * 1.48, .06)
    # Robust second pass downweights outlier games without discarding them.
    outliers = np.max(np.abs(errors / scale), axis=1)
    return _solve(features, targets, weights / np.maximum(1., outliers / 2.), regularization)


def _fit_distribution(rows, sport, at, efficiency=False, *, adjusted=False):
    if efficiency:
        rows = [row for row in rows if row.game.pace is not None]
    if len(rows) < (24 if efficiency else 36):
        return None
    center, natural = _POINTS[sport], SPORTS[sport].natural_pace
    observed = np.asarray([row.game.score for row in rows], dtype=float)
    if efficiency:
        pace = np.asarray([row.game.pace for row in rows])
        features = np.asarray([row.efficiency for row in rows])
        targets = np.column_stack((pace / natural, observed / pace[:, None] / (center / natural)))
        to_scores = _efficiency_scores
    else:
        features = np.asarray([row.direct for row in rows])
        targets = np.column_stack((observed[:, 1] - observed[:, 0], observed.sum(axis=1))) / center
        to_scores = _direct_scores
    ages = np.asarray([(at - row.game.start).total_seconds() / 86400 for row in rows])
    weights = np.exp2(-ages / SPORTS[sport].recency_days)
    coefficients = _train_coefficients(features, targets, weights)
    error_coefficients = coefficients
    error_start = 0
    if adjusted and len(rows) >= 96:
        # Estimate spread from chronological forecast errors. In-sample errors
        # for the same games that fit the mean are too optimistic.
        error_start = len(rows) - min(len(rows) // 4, 600)
        cutoff = rows[error_start].cutoff
        known = np.array([row.game.ready <= cutoff for row in rows[:error_start]])
        if np.count_nonzero(known) >= 48:
            error_coefficients = _train_coefficients(features[:error_start][known], targets[:error_start][known],
                                                     weights[:error_start][known])
        else:
            error_start = 0
    prediction = to_scores(features[error_start:] @ error_coefficients, sport)
    residuals = observed[error_start:] - prediction
    margins = np.abs(prediction[:, 1] - prediction[:, 0])
    # Sample the two errors together to preserve score correlation, with
    # separate error pools for close and lopsided matchup forecasts.
    edges = np.quantile(margins, [.33, .67])
    bins = np.searchsorted(edges, margins, side="right")
    retained = min(len(residuals), 2400)
    margin_mass = _football_margin_mass(observed, weights) if adjusted and sport == "NFL" else None
    return _Distribution(coefficients, residuals[-retained:], bins[-retained:], edges, margin_mass)


def _football_margin_mass(scores, weights):
    # Score residuals can move a football game across common winning margins.
    # Learn a correction from the sport's observed margins instead of assuming
    # adjacent integers such as 6, 7 and 8 are interchangeable.
    margins = np.abs(scores[:, 1] - scores[:, 0]).astype(int)
    counts = np.bincount(margins, weights=weights, minlength=5)
    smooth = np.convolve(counts, [.12, .23, .30, .23, .12], mode="same")
    mass = np.clip((counts + 5) / (smooth + 5), .5, 2.)
    mass[0] = 1.  # The simulator estimates ties and overtime separately.
    return mass


def _predicted_scores(model, features, sport, efficiency):
    prediction = np.asarray(features) @ model.coefficients
    return _efficiency_scores(prediction, sport) if efficiency else _direct_scores(prediction, sport)


def _score_pairs(mean, model, sport, rng, count, effects=None):
    if model is None:
        raise ValueError("A fitted score distribution is required")
    bucket = np.searchsorted(model.bin_edges, abs(mean[1] - mean[0]), side="right")
    pool = model.residuals[model.margin_bins == bucket]
    if len(pool) < 24:
        pool = model.residuals
    # Center the paired empirical errors while preserving their covariance.
    errors = pool[rng.integers(0, len(pool), count)] - np.mean(pool, axis=0)
    scores = mean + errors
    if effects is not None:
        scores += effects
    rounded = np.maximum(0, np.floor(scores + rng.random(scores.shape))).astype(int)
    # An isolated point cannot be an ordinary football score. Keep the
    # boundary integer instead of extrapolating residuals below the support.
    if SPORTS[sport].football:
        rounded[rounded == 1] = 0
    if model.margin_mass is not None:
        margins = np.abs(rounded[:, 1] - rounded[:, 0])
        weights = np.ones(count)
        supported = margins < len(model.margin_mass)
        weights[supported] = model.margin_mass[margins[supported]]
        rounded = rounded[rng.choice(count, count, p=weights / weights.sum())]
    return rounded


def _resolve_ties(scores, expectation, sport, game, tie_rate, rng):
    away, home = scores.T.copy()
    regulation = away.copy(), home.copy()
    ties = np.flatnonzero(away == home)
    if not len(ties):
        return away, home, regulation
    postseason = str(game.get("season_type") or game.get("seasonType") or "").lower() in {"3", "postseason", "post", "playoffs"}
    if sport == "NFL" and not postseason:
        ties = ties[rng.random(len(ties)) >= min(.32, tie_rate * len(away) / len(ties))]
    if not len(ties):
        return away, home, regulation
    chances = 1 / (1 + np.exp(np.clip((expectation[0] - expectation[1]) / 13, -20, 20)))
    home_win = rng.random(len(ties)) < chances
    if SPORTS[sport].football:
        extra = rng.choice([0, 3, 7], size=len(ties), p=[.76, .20, .04])
        margin = rng.choice([2, 3, 6, 7, 8], size=len(ties), p=[.15, .43, .14, .24, .04] if sport == "CFB"
                            else [.01, .66, .27, .05, .01])
    else:
        duration = 48 if sport == "NBA" else 40
        overtime = rng.poisson(np.clip(expectation * (5 / duration), 2, 22), (len(ties), 2))
        extra = overtime.min(axis=1)
        margin = np.maximum(1, np.abs(overtime[:, 1] - overtime[:, 0]))
    away[ties] += extra + margin * ~home_win
    home[ties] += extra + margin * home_win
    return away, home, regulation


def score_validation_probs(away, home, margin_lines, total_lines):
    """Return outcome/forecast summaries on preset, quote-independent thresholds."""
    away, home = np.atleast_1d(away), np.atleast_1d(home)
    margin = (home - away)[:, None] - margin_lines
    total = (home + away)[:, None] - total_lines
    return np.r_[np.mean((margin > 0) + .5 * (margin == 0), axis=0),
                 np.mean((total > 0) + .5 * (total == 0), axis=0)]


def fit_score_weights(validation, names):
    """Fit nonnegative forecast weights with shrinkage toward an even blend."""
    names = tuple(names)
    rows = [row for row in validation if all(name in row.predictions for name in names)]
    equal = np.full(len(names), 1 / len(names))
    if not rows:
        return dict(zip(names, equal))
    probabilities = np.concatenate([np.stack([row.predictions[name] for name in names], axis=-1) for row in rows])
    outcomes = np.concatenate([row.actual for row in rows])
    penalty = .006 + .9 / len(rows)

    def loss(weights):
        errors = probabilities @ weights - outcomes
        distance = weights - equal
        return (np.mean(errors ** 2) + penalty * np.dot(distance, distance),
                2 * (probabilities.T @ errors / len(outcomes) + penalty * distance))

    result = minimize(loss, equal, jac=True, method="SLSQP", bounds=[(.05, 1.)] * len(names),
                      constraints=[{"type": "eq", "fun": lambda weights: weights.sum() - 1}],
                      options={"maxiter": 32, "ftol": 1e-10})
    values = result.x if result.success else equal
    return dict(zip(names, values / values.sum()))


def _validation_rows(rows, sport, tie_rate, *, adjusted=False):
    count = min(_VALIDATION_LIMIT, len(rows) // 4)
    held_out = rows[-count:]
    boundary = held_out[0].cutoff
    earlier = [row for row in rows[:-count] if row.game.ready <= boundary]
    direct = _fit_distribution(earlier, sport, boundary, adjusted=adjusted)
    efficiency = _fit_distribution(earlier, sport, boundary, efficiency=True, adjusted=adjusted)
    if direct is None:
        return ()
    average_total = float(np.median([sum(row.game.score) for row in earlier]))
    margin_scale = 14 if SPORTS[sport].football else 12
    total_scale = 12 if SPORTS[sport].football else 15
    margin_lines = np.asarray([-margin_scale - .5, -4.5, 0, 4.5, margin_scale + .5])
    total_lines = np.floor(average_total) + np.asarray([-total_scale + .5, -4.5, .5, 5.5, total_scale + .5])
    rng = np.random.default_rng(541)
    validation = []
    for row in held_out:
        members = {
            DISTRIBUTION_MEMBER: (_predicted_scores(direct, row.direct, sport, False), direct),
        }
        if efficiency is not None:
            members[EFFICIENCY_MEMBER] = (_predicted_scores(efficiency, row.efficiency, sport, True), efficiency)
        predictions = {}
        for name, (mean, distribution) in members.items():
            scores = _score_pairs(mean, distribution, sport, rng, _VALIDATION_DRAWS)
            away, home, _ = _resolve_ties(scores, mean, sport, row.game.game, tie_rate, rng)
            predictions[name] = score_validation_probs(away, home, margin_lines, total_lines)
        actual = score_validation_probs(*row.game.score, margin_lines, total_lines)
        validation.append(ScoreValidation(row.game.game, row.cutoff, margin_lines, total_lines, actual, predictions))
    return tuple(validation)


def fit_score_specialists(games, history, as_of, *, adjusted=False):
    """Fit once per sport for a batch with a single point-in-time cutoff."""
    games = list(games)
    if not games:
        return None
    sport = sport_name(games[0]["sport"])
    if any(sport_name(game["sport"]) != sport for game in games):
        raise ValueError("A score specialist batch must contain one sport")
    limit = min(timestamp(as_of), *(timestamp(game["start"]) - _PREGAME for game in games))
    history = _final_rows(history, sport, limit, {str(game.get("id")) for game in games})
    if len(history) < 36:
        return None
    state, rows = _build_rows(history, sport, limit, adjusted=adjusted)
    direct = _fit_distribution(rows, sport, limit, adjusted=adjusted)
    efficiency = _fit_distribution(rows, sport, limit, efficiency=True, adjusted=adjusted)
    tie_rate = (sum(row.score[0] == row.score[1] for row in history) + .2) / (len(history) + 50)
    # The validation forecasts use the NFL tie prior instead of one estimated
    # from their own results.
    validation = _validation_rows(rows, sport, .004 if sport == "NFL" else 0., adjusted=adjusted)
    names = (BASE_MEMBER, DISTRIBUTION_MEMBER, EFFICIENCY_MEMBER) if efficiency is not None else (BASE_MEMBER, DISTRIBUTION_MEMBER)
    fitted = {name: 1 / len(names) for name in names}
    return ScoreSpecialists(sport, limit, state, direct, efficiency, fitted, validation, len(history),
                            sum(row.pace is not None for row in history), tie_rate)


def score_member_weights(specialists, names):
    names = tuple(names)
    if specialists is None:
        return {name: 1 / len(names) for name in names}
    weights = {name: specialists.weights.get(name, 0.) for name in names}
    total = sum(weights.values())
    return {name: value / total for name, value in weights.items()} if total else {name: 1 / len(names) for name in names}


def score_specialist_draws(game, specialists, rng, draws, effects=None):
    """Draw paired integer final and regulation scores for all fitted specialists."""
    if specialists is None or sport_name(game["sport"]) != specialists.sport:
        return {}
    sport = specialists.sport
    direct, efficiency = specialists.state.features(game, specialists.as_of)
    models = ((DISTRIBUTION_MEMBER, specialists.direct, direct, False),
              (EFFICIENCY_MEMBER, specialists.efficiency, efficiency, True))
    result = {}
    for name, model, features, is_efficiency in models:
        if model is None:
            continue
        expectation = np.maximum(0., _predicted_scores(model, features, sport, is_efficiency))
        scores = _score_pairs(expectation, model, sport, rng, draws, effects=effects)
        result[name] = _resolve_ties(scores, expectation, sport, game, specialists.tie_rate, rng)
    return result
