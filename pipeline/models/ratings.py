from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from heapq import heappop, heappush
from math import isfinite, log

import numpy as np
from scipy.sparse import coo_matrix, diags, vstack
from scipy.sparse.linalg import lsqr

from .settings import SPORTS, SPORT_ALIASES

_BASE_FEATURES = 8
_FOOTBALL_SIGNALS = (
    ("passingepa", 0.05, 0.25), ("rushingepa", -0.05, 0.20),
    ("passingsuccessrate", 0.44, 0.10), ("rushingsuccessrate", 0.42, 0.10),
    ("passingexplosiverate", 0.10, 0.08), ("rushingexplosiverate", 0.12, 0.08),
    ("averagestartyardline", 29, 10), ("finishingdrivepoints", 4, 1.2),
)
_COLLEGE_FOOTBALL_SIGNALS = (
    ("passingppa", 0.15, 0.25), ("rushingppa", 0.05, 0.20),
    ("passingsuccessrate", 0.44, 0.10), ("rushingsuccessrate", 0.42, 0.10),
    ("passingexplosiveness", 1.2, 0.40), ("rushingexplosiveness", .9, 0.35),
    ("averagestartyardline", 29, 10), ("finishingdrivepoints", 4, 1.2),
)
_BASKETBALL_SIGNALS = (
    ("three_share", 0.36, 0.12), ("offensive_rebound_share", 0.28, 0.10),
    ("turnover_share", 0.17, 0.07), ("free_throw_rate", 0.30, 0.12),
)


class InsufficientHistory(ValueError):
    """There is no verified sample large enough to fit a sport model."""


def timestamp(value):
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, timezone.utc)
    if not value:
        raise ValueError("timestamp is missing")
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def number(value):
    try:
        n = float(value)
        return n if isfinite(n) else None
    except (ValueError, TypeError):
        return None


def identity(value):
    if isinstance(value, dict):
        value = value.get("id") or value.get("name") or value.get("abbr")
    return str(value or "").strip().casefold()


def score_pair(game):
    value = game.get("score") or game.get("scores") or {}
    if isinstance(value, (list, tuple)) and len(value) == 2:
        return tuple(number(item) for item in value)
    return tuple(
        number(value.get(side, (game.get(side) or {}).get("score")))
        for side in ("away", "home")
    )


def sport_name(value):
    value = str(value).upper()
    return SPORT_ALIASES.get(value, value)


def _numeric_stats(stats):
    if isinstance(stats, list):
        stats = {row.get("name", row.get("label", "")): row.get("value", row.get("displayValue"))
                 for row in stats if isinstance(row, dict)}
    if not isinstance(stats, dict):
        return {}
    return {"".join(ch for ch in str(key).lower() if ch.isalnum()): value
            for key, value in stats.items()}


def team_stats(game, side):
    value = game.get(side) or {}
    stats = value.get("stats") or (game.get("team_stats") or {}).get(side) or {}
    return _numeric_stats(stats)


def stat_value(stats, *names):
    for name in names:
        value = stats.get(name)
        if isinstance(value, str) and not value.startswith("-") and value.count("-") == 1:
            value = value.split("-")[-1]
        value = number(value)
        if value is not None:
            return value
    return None


def _team_pace(stats, rules):
    if rules.football:
        return stat_value(stats, "drives", "offensivedrives", "possessions")
    college = rules in (SPORTS["CBB"], SPORTS["WCBB"])
    if college:
        for field in ("possessions", "poss", "pace"):
            pace = stat_value(stats, field)
            if pace is not None and 38 <= pace <= 140:
                return pace
    else:
        pace = stat_value(stats, "possessions", "poss", "pace")
        if pace:
            return pace
    # Some provider box scores contain a partial possession count. Recover
    # full-game pace from the complete box before using it for efficiency.
    fga = stat_value(stats, "fieldgoalsattempted", "fga", "fieldgoalsmadefieldgoalsattempted")
    orb = stat_value(stats, "offensiverebounds", "oreb", "or")
    tov = stat_value(stats, "turnovers", "totalturnovers", "tov")
    fta = stat_value(stats, "freethrowsattempted", "fta", "freethrowsmadefreethrowsattempted")
    components = (fga, orb, tov, fta)
    if all(value is not None for value in components):
        estimated = fga - orb + tov + .44 * fta
        if not college or (38 <= estimated <= 140 and all(value >= 0 for value in components)):
            return estimated
    return None


def _game_pace(game, rules):
    pace = [_team_pace(team_stats(game, side), rules) for side in ("away", "home")]
    lower, upper = ((4, 25) if rules.football else (38, 140))
    known = [value for value in pace if value is not None and lower <= value <= upper]
    return float(np.mean(known)) if known else None


def _is_non_d1(team):
    if not isinstance(team, dict):
        return False
    if team.get("division") == 1 or team.get("is_d1") is True:
        return False
    division = str(team.get("division", team.get("classification", ""))).lower()
    return (team.get("is_d1") is False or division in {"2", "3", "d2", "d3", "naia"}
            or any(key in division for key in ("division ii", "fcs", "non-d1")))


def _location(game):
    venue = game.get("venue") or {}
    if not isinstance(venue, dict):
        return None
    location = venue.get("location") or venue.get("address") or {}
    if not isinstance(location, dict):
        location = {}
    lat = number(venue.get("lat", venue.get("latitude", location.get("lat", location.get("latitude")))))
    lon = number(venue.get("lon", venue.get("longitude", location.get("lon", location.get("longitude")))))
    if lat is not None and lon is not None:
        return lat, lon
    return None


def _rest(previous, current, football, rest_days=None):
    if previous is None and rest_days is None:
        return 0.0, 0.0
    since = rest_days if rest_days is not None else (current - previous[0]).total_seconds() / 86400
    if football:
        return max(-2.0, min(2.0, (since - 7) / 2.5)), 0.0
    return max(-2.0, min(2.0, since - 2.0)), float(since < 1.55)


def _travel(previous, location):
    if previous is None or previous[1] is None or location is None:
        return 0.0, 0.0
    dlat = location[0] - previous[1][0]
    dlon = location[1] - previous[1][1]
    mean_lat = (location[0] + previous[1][0]) / 2
    # Great-circle approximation in thousands of km and longitude change in
    # timezone-width units are adequate for these regularized context terms.
    distance = np.hypot(dlat * .111, dlon * .111 * np.cos(np.radians(mean_lat)))
    return float(min(distance, 5)), float(min(abs(dlon) / 15, 4))


def _context(g, side, previous, time, location, rules, pace, pace_center):
    team = identity(g.get(side))
    other_side = "away" if side == "home" else "home"
    other = identity(g.get(other_side))
    team_rest, back_to_back = _rest(previous.get(team), time, rules.football, number(g[side].get("rest_days")))
    opp_rest, _ = _rest(previous.get(other), time, rules.football, number(g[other_side].get("rest_days")))
    travel, zones = _travel(previous.get(team), location)
    site_host = identity((g.get("venue") or {}).get("home_team_id"))
    if site_host and site_host in {team, other}:
        side_adjustment = float(site_host == team) * 2 - 1
    else:
        side_adjustment = (1 if side == "home" else -1) if not g.get("neutral") else 0
    return [side_adjustment, team_rest, opp_rest, back_to_back, travel, zones,
            ((pace or pace_center) - pace_center) / (2 if rules.football else 8)]


def _performance_signals(stats, opponent, sport, specs):
    if SPORTS[sport].football:
        values = [stat_value(stats, key) for key, _, _ in specs]
    else:
        attempts = stat_value(stats, "fieldgoalsattempted", "fga", "fieldgoalsmadefieldgoalsattempted")
        three_attempts = stat_value(stats, "threesattempted", "threepointfieldgoalsattempted", "fg3a")
        offensive_rebounds = stat_value(stats, "offensiverebounds", "oreb", "or")
        defensive_rebounds = stat_value(opponent, "defensiverebounds", "dreb", "dr")
        possessions = _team_pace(stats, SPORTS[sport])
        turnovers = stat_value(stats, "turnovers", "totalturnovers", "tov")
        free_throws = stat_value(stats, "freethrowsattempted", "fta", "freethrowsmadefreethrowsattempted")

        def ratio(numerator, denominator):
            return numerator / denominator if numerator is not None and denominator else None

        rebound_pool = (offensive_rebounds + defensive_rebounds
                        if offensive_rebounds is not None and defensive_rebounds is not None else None)
        values = [ratio(three_attempts, attempts), ratio(offensive_rebounds, rebound_pool),
                  ratio(turnovers, possessions), ratio(free_throws, attempts)]
    return np.asarray([np.clip((value - baseline) / scale, -3, 3) if value is not None else np.nan
                       for value, (_, baseline, scale) in zip(values, specs, strict=True)])


class _RollingPerformance:
    """Weighted team attack and allowed-attack figures known before tipoff."""

    def __init__(self, sport):
        self.values = {}
        self.pending = []
        self.sport = sport
        self.rules = SPORTS[sport]
        self.specs = {"NFL": _FOOTBALL_SIGNALS, "CFB": _COLLEGE_FOOTBALL_SIGNALS}.get(sport, _BASKETBALL_SIGNALS)
        self.width = len(self.specs)
        self.sequence = 0

    def add(self, ready, game):
        self.sequence += 1
        sides = [team_stats(game, side) for side in ("away", "home")]
        signals = [_performance_signals(stats, other, self.sport, self.specs)
                   for stats, other in (sides, sides[::-1])]
        keys = [identity(game[side]) for side in ("away", "home")]
        heappush(self.pending, (ready, self.sequence, keys, signals))

    def advance(self, at):
        while self.pending and self.pending[0][0] <= at:
            ready, _, keys, signals = heappop(self.pending)
            for index, key in enumerate(keys):
                observed = np.asarray([signals[index], signals[1 - index]])
                present = np.isfinite(observed)
                previous, mass = self._decayed(key, ready)
                self.values[key] = ready, previous + np.where(present, observed, 0), mass + present

    def _decayed(self, key, at):
        prior = self.values.get(key)
        if prior is None:
            return np.zeros((2, self.width)), np.zeros((2, self.width))
        then, totals, mass = prior
        days = max(0, (at - then).total_seconds() / 86400)
        decay = 2 ** (-days / (self.rules.recency_days / 2))
        return totals * decay, mass * decay

    def context(self, team, opponent, at):
        own, own_mass = self._decayed(team, at)
        other, other_mass = self._decayed(opponent, at)
        prior = 4 if self.rules.football else 8
        return [*(own[0] / (own_mass[0] + prior)), *(other[1] / (other_mass[1] + prior))]


@dataclass
class Ratings:
    sport: str
    rules: object
    teams: dict
    parameters: np.ndarray
    residuals: np.ndarray
    residual_weights: np.ndarray
    previous: dict
    performance: _RollingPerformance
    context_as_of: datetime
    excluded_game_ids: frozenset
    pace_center: float
    pace_by_team: dict
    split_by_team: dict
    form_by_team: dict
    sample_counts: dict
    player_matches: list
    tie_rate: float
    games: int
    pace_games: int
    earliest: str
    latest: str

    def strength(self, index, side):
        team = self.teams.get(side)
        if team is None:
            return 0.0
        offset = _BASE_FEATURES + 2 * self.performance.width
        return float(self.parameters[offset + index * len(self.teams) + team])


def _plays_contain_stats(game):
    return bool(game.get("players") or game.get("player_stats") or (game.get("details") or {}).get("players")
                or any((game.get(side) or {}).get("players") for side in ("away", "home")))


def fit_ratings(game, history, as_of, *, exclude_game_ids=()):
    sport = sport_name(game["sport"])
    rules = SPORTS[sport]
    as_of = timestamp(as_of)
    forecast_start = timestamp(game["start"])
    limit = min(as_of, forecast_start)
    excluded = frozenset(str(value) for value in (*exclude_game_ids, game.get("id")) if value)
    versions = {}
    for historical in history:
        if historical is game or str(historical.get("id") or "") in excluded:
            continue
        if sport_name(historical.get("sport", sport)) != sport:
            continue
        away, home = score_pair(historical)
        if away is None or home is None or min(away, home) < 0:
            continue
        status = historical.get("status")
        if isinstance(status, dict):
            status = status.get("type", status)
            status = status.get("name", status.get("state", status.get("description", "")))
        if status and str(status).upper() not in {"FINAL", "COMPLETED", "POST", "STATUS_FINAL", "STATUS_FINAL_OVERTIME"}:
            continue
        try:
            start = timestamp(historical["start"])
            final_at = timestamp(historical.get("final_at")) if historical.get("final_at") else start + timedelta(hours=rules.final_buffer_hours)
            stats_at = timestamp(historical["observed_at"]) if historical.get("observed_at") else final_at
        except (ValueError, KeyError):
            continue
        if start >= limit or final_at > limit or final_at < start or stats_at > limit:
            continue
        identifier = str(historical.get("id") or (start.isoformat(), identity(historical["away"]), identity(historical["home"])))
        if not all(identity(historical.get(side)) for side in ("away", "home")):
            continue
        age_days = (limit - start).total_seconds() / 86400
        weight = np.exp(-log(2) * age_days / rules.recency_days)
        if weight < .007:
            continue
        pace = _game_pace(historical, rules)
        ready = max(final_at, stats_at)
        previous_version = versions.get(identifier)
        if previous_version is None or ready > previous_version[-1]:
            versions[identifier] = (start, historical, away, home, weight, pace, ready)

    rows = list(versions.values())
    if len(rows) < rules.minimum_history:
        raise InsufficientHistory(f"{sport} needs {rules.minimum_history} verified games before {limit.isoformat()}; found {len(rows)}")

    rows.sort(key=lambda row: row[0])
    team_ids = sorted({identity(h[side]) for _, h, *_ in rows for side in ("away", "home")})
    teams = dict(zip(team_ids, range(len(team_ids))))
    team_count = len(teams)
    pace_rows = [(row[4], row[5]) for row in rows if row[5] is not None]
    pace_center = (float(np.average([p for _, p in pace_rows], weights=[w for w, _ in pace_rows]))
                   if len(pace_rows) >= 12 else rules.natural_pace)
    pace_track = {}
    splits_track = {}
    form_track = {}
    sample_counts = {}
    subgroup = set()
    previous = {}
    performance = _RollingPerformance(sport)
    context_count = _BASE_FEATURES + 2 * performance.width
    player_matches = []
    x_rows, x_columns, x_values, outcomes, weights = [], [], [], [], []

    for start, historical, away, home, weight, pace, ready in rows:
        performance.advance(start)
        location = _location(historical)
        for side, other, points in (("away", "home", away), ("home", "away", home)):
            own_id = identity(historical[side])
            opponent_id = identity(historical[other])
            indices = [*range(context_count), context_count + teams[own_id],
                       context_count + team_count + teams[opponent_id]]
            contextual = _context(historical, side, previous, start, location, rules, pace, pace_center)
            signals = performance.context(own_id, opponent_id, start)
            values = [1, *contextual, *signals, 1, 1]
            row_index = len(outcomes)
            for column, value in zip(indices, values):
                if value:
                    x_rows.append(row_index)
                    x_columns.append(column)
                    x_values.append(value)
            outcomes.append(points)
            weights.append(weight)
            sample_counts[own_id] = sample_counts.get(own_id, 0) + 1
            if _is_non_d1(historical[side]):
                subgroup.add(own_id)
            if pace is not None:
                pace_track.setdefault(own_id, []).append((weight, pace - pace_center))
            stats = team_stats(historical, side)
            if rules.football:
                passing = stat_value(stats, "netpassingyards", "passingyards", "passing")
                rushing = stat_value(stats, "rushingyards", "rushing")
                primary = passing
                secondary = rushing
            else:
                primary = stat_value(stats, "threepointfieldgoalsattempted", "threepointfieldgoalsmadethreepointfieldgoalsattempted", "fg3a", "threepointattempts", "threesattempted")
                secondary = stat_value(stats, "offensiverebounds", "oreb", "or")
            if primary is not None and secondary is not None:
                splits_track.setdefault(own_id, []).append((weight, primary, secondary))

        previous[identity(historical["away"])] = start, location
        previous[identity(historical["home"])] = start, location
        performance.add(ready, historical)
        if _plays_contain_stats(historical):
            player_matches.append((historical, weight, len(outcomes) // 2 - 1))

    performance.advance(limit)
    matrix = coo_matrix((x_values, (x_rows, x_columns)), shape=(len(outcomes), context_count + 2 * team_count)).tocsr()
    outcomes = np.asarray(outcomes)
    weights = np.asarray(weights)
    regularization = np.array([0, 10, rules.context_prior_samples / 2, rules.context_prior_samples / 2,
                               rules.context_prior_samples / 2, rules.context_prior_samples,
                               rules.context_prior_samples, rules.context_prior_samples / 3,
                               *([rules.context_prior_samples / 2] * (2 * performance.width)),
                               *([rules.team_penalty] * (2 * team_count))], dtype=float)
    for key in subgroup:
        regularization[context_count + teams[key]] += rules.sparse_conference_penalty
        regularization[context_count + team_count + teams[key]] += rules.sparse_conference_penalty
    root_weight = np.sqrt(weights)
    fit_matrix = vstack([matrix.multiply(root_weight[:, None]), diags(np.sqrt(regularization))]).tocsr()
    fitted = lsqr(fit_matrix, np.concatenate([outcomes * root_weight, np.zeros(len(regularization))]),
                  atol=1e-6, btol=1e-6, iter_lim=220)[0]
    residuals = (outcomes - matrix @ fitted).reshape(-1, 2)
    residual_weights = weights[::2].copy()

    for index, (start, historical, *_rest) in enumerate(rows):
        for side_index, side in enumerate(("away", "home")):
            key = identity(historical[side])
            own_delta = residuals[index, side_index] - residuals[index, 1 - side_index]
            form_track.setdefault(key, []).append(float(own_delta))

    pace_by_team = {key: sum(w * p for w, p in values) / (sum(w for w, _ in values) + 8.0)
                    for key, values in pace_track.items()}
    split_by_team = {key: tuple(float(np.average([row[col] for row in values], weights=[row[0] for row in values]))
                               for col in (1, 2)) for key, values in splits_track.items()}
    tie_observations = sum(w for _, _, a, h, w, _, _ in rows if a == h)
    tie_rate = (tie_observations + .004 * 50) / (float(np.sum(residual_weights)) + 50) if sport == "NFL" else 0
    return Ratings(sport, rules, teams, fitted, residuals, residual_weights, previous, performance, limit, excluded, pace_center,
                   pace_by_team, split_by_team, form_track, sample_counts, player_matches, float(tie_rate),
                   len(rows), len(pace_rows), rows[0][0].isoformat(), rows[-1][0].isoformat())


def matchup_means(game, ratings):
    away_id, home_id = (identity(game[side]) for side in ("away", "home"))
    plausible = (6.0, 18.0) if ratings.rules.football else (82.0, 118.0) if ratings.sport == "NBA" else (48., 94.)
    pace_estimate = ratings.pace_center + ratings.pace_by_team.get(away_id, 0.) + ratings.pace_by_team.get(home_id, 0.)
    estimated_pace = np.clip(pace_estimate, *plausible)
    previous = ratings.previous
    start, venue = timestamp(game["start"]), _location(game)
    points = []
    for side, own, opponent in (("away", away_id, home_id), ("home", home_id, away_id)):
        context = _context(game, side, previous, start, venue, ratings.rules, estimated_pace, ratings.pace_center)
        context.extend(ratings.performance.context(own, opponent, ratings.context_as_of))
        expected = ratings.parameters[0] + np.dot(ratings.parameters[1:1 + len(context)], context)
        expected += ratings.strength(0, own) + ratings.strength(1, opponent)
        points.append(max(4.0, float(expected)))
    return np.asarray(points), float(estimated_pace)


def apply_rating_snapshot(game, ratings, points, pace, snapshot, as_of):
    """Blend a dated college efficiency snapshot with the historical game fit."""
    if ratings.sport not in {"CBB", "WCBB"} or not isinstance(snapshot, dict) or not snapshot.get("source"):
        return points, pace, None
    try:
        observed = timestamp(snapshot.get("observed_at"))
    except (ValueError, OverflowError):
        return points, pace, None
    if observed > as_of or (as_of - observed).days > 21:
        return points, pace, None
    by_side = [[number((snapshot.get(side) or {}).get(key)) for key in ("offense", "defense", "tempo")]
               for side in ("away", "home")]
    if any(any(value is None for value in row) for row in by_side):
        return points, pace, None
    values = np.asarray(by_side)
    if np.any((values[:, :2] < 50) | (values[:, :2] > 170)) or np.any((values[:, 2] < 45) | (values[:, 2] > 100)):
        return points, pace, None
    efficiency_center = number(snapshot.get("efficiency_center"))
    if not efficiency_center or not 75 <= efficiency_center <= 128:
        mass = np.sum(ratings.residual_weights)
        efficiency_center = float(np.clip(100 * ratings.parameters[0] / ratings.pace_center, 82, 123))
        if mass < 10:
            return points, pace, None
    pace_center = number(snapshot.get("pace_center")) or ratings.pace_center
    if not 50 <= pace_center <= 95:
        return points, pace, None
    rating_pace = float(np.clip(np.sum(values[:, 2]) - pace_center, 49, 92))
    rating_total = values[:, 0] * values[::-1, 1] * rating_pace / (100 * efficiency_center)
    context_adjustment = points - np.asarray([
        ratings.parameters[0] + ratings.strength(0, identity(game[side])) + ratings.strength(1, identity(game[other]))
        for side, other in (("away", "home"), ("home", "away"))
    ])
    # Official tempo ratings already contain the matchup pace. Keep only
    # pregame home, rest and travel context when incorporating that estimate.
    context_adjustment -= ratings.parameters[7] * (pace - ratings.pace_center) / 8
    learned_games = min(ratings.sample_counts.get(identity(game[side]), 0) for side in ("away", "home"))
    weight = .28 + .30 * 8 / (8 + learned_games)
    return ((1 - weight) * points + weight * (rating_total + context_adjustment),
            (1 - weight) * pace + weight * rating_pace,
            {"source": snapshot["source"], "observed_at": observed.isoformat(), "weight": weight})


def weighted_strength_rows(game, ratings, expected):
    away, home = (identity(game[side]) for side in ("away", "home"))
    keys = list(ratings.teams)
    values = []

    def append(label, population, a, h, detail):
        population = np.array(population)
        if not population.size:
            return
        def rank(value):
            return round(float(100 * (np.mean(population < value) + .5 * np.mean(population == value))), 1)
        values.append({"label": label, "away": rank(a), "home": rank(h), "detail": detail})

    append("Offense", [ratings.strength(0, k) for k in keys], ratings.strength(0, away),
           ratings.strength(0, home), "Scoring strength after accounting for opponents.")
    append("Defense", [-ratings.strength(1, k) for k in keys], -ratings.strength(1, away),
           -ratings.strength(1, home), "Preventing points after accounting for opponents.")
    append("Tempo", list(ratings.pace_by_team.values()), ratings.pace_by_team.get(away, 0),
           ratings.pace_by_team.get(home, 0), "How many scoring opportunities each team tends to create.")
    forms = {k: float(np.mean(v[-5:])) * len(v[-5:]) / (len(v[-5:]) + 3) for k, v in ratings.form_by_team.items()}
    append("Recent form", list(forms.values()), forms.get(away, 0), forms.get(home, 0),
           "Scoring margin in the last five games, adjusted for expectations.")
    strength = [ratings.strength(0, k) - ratings.strength(1, k) for k in keys]
    margin = float(expected[0] - expected[1])
    append("Matchup edge", strength, margin / 2, -margin / 2, "Expected margin from this matchup and venue.")
    if away in ratings.split_by_team and home in ratings.split_by_team:
        for index, label in enumerate(("Passing yards", "Rushing yards") if ratings.rules.football else
                                      ("Three-point attempts", "Offensive rebounds")):
            append(label, [v[index] for v in ratings.split_by_team.values()],
                   ratings.split_by_team[away][index], ratings.split_by_team[home][index],
                   "Historical matchup profile for games with recorded stats.")
    return values
