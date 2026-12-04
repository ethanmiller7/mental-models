import numpy as np

from .props import identity as player_identity, number as stat_number
from .ratings import identity, number, timestamp


def _player_box(game, side):
    players = (game.get(side) or {}).get("players")
    if players is None:
        players = game.get("players") or game.get("player_stats") or (game.get("details") or {}).get("players")
        if isinstance(players, dict):
            players = players.get(side, players.get(identity(game.get(side))))
    if not isinstance(players, list):
        return None
    team_id = identity(game.get(side))
    return [player for player in players if isinstance(player, dict)
            and identity(player.get("team_id") or player.get("team")) in {"", team_id}]


def _player_keys(player):
    names = [player.get(field) for field in ("name", "full_name", "displayName", "player_name")]
    return {identity(player.get("id")), identity(player.get("player_id")),
            *(identity(name) for name in names), *(player_identity(name) for name in names)} - {""}


def known_as_of(record, limit):
    observed = record.get("observed_at") or record.get("published_at") or record.get("reported_at")
    if not observed:
        return True
    try:
        return timestamp(observed) <= limit
    except (ValueError, OverflowError):
        return False


def historical_player_effect(injury, team_id, ratings):
    """Estimate offense and defense shifts using opponent-adjusted on/off games."""
    keys = _player_keys(injury)
    observations = []
    for game, weight, index in ratings.player_matches:
        for side, side_idx in (("away", 0), ("home", 1)):
            if identity(game.get(side)) != team_id:
                continue
            players = _player_box(game, side)
            if not players:
                continue
            reference = next((player for player in players if keys.intersection(_player_keys(player))), None)
            stats = (reference or {}).get("stats") or {}
            status = (reference or {}).get("participated")
            minutes = stat_number(stats.get("minutes"))
            present = bool(reference) and (status is True or (status is None and (minutes or 0) > 0))
            if ratings.rules.football:
                snaps = number(stats.get("snaps")) or 0
                present |= bool(reference) and snaps > 0
            observations.append((timestamp(game["start"]), present, weight,
                                 ratings.residuals[index, side_idx], ratings.residuals[index, 1 - side_idx],
                                 reference, players))
    if not observations:
        return None
    first_active = next((row[0] for row in observations if row[1]), None)
    if first_active is None:
        return None
    observations = [row for row in observations if row[0] >= first_active]
    on = np.asarray([row[2:5] for row in observations if row[1]])
    off = np.asarray([row[2:5] for row in observations if not row[1]])
    if len(on) < 5 or len(off) < 3:
        return _box_player_effect(observations, ratings.rules.football)
    on_mass, off_mass = np.sum(on[:, 0]), np.sum(off[:, 0])
    if min(on_mass, off_mass) < .7:
        return None
    on_mean = np.average(on[:, 1:], weights=on[:, 0], axis=0)
    off_mean = np.average(off[:, 1:], weights=off[:, 0], axis=0)
    effective = (on_mass * off_mass) / (on_mass + off_mass)
    effect = (on_mean - off_mean) * effective / (effective + 6.0)
    return np.clip(effect, -9.0, 9.0), float(on_mass / (on_mass + off_mass))


def _box_player_effect(observations, football):
    # Replacement estimates shrink per-opportunity performance, then compare
    # against the role players who can absorb missing opportunities.
    player, replacements = [], []
    for _, present, weight, _, _, entry, team in observations:
        if not present or not entry:
            continue
        stats = entry.get("stats") or {}
        if football:
            chances = number(stats.get("pass_attempts")) or 0
            impact = number(stats.get("passing_epa"))
            label = "pass_attempts"
            if chances < 6 or impact is None:
                continue
        else:
            chances = stat_number(stats.get("minutes")) or 0
            impact = _basketball_box_points(stats)
            label = "minutes"
            if chances < 6:
                continue
        player.append((weight, impact, chances))
        teammates = [alt.get("stats") or {} for alt in team if alt is not entry]
        for other in teammates:
            alternatives = stat_number(other.get(label)) or 0
            if football and alternatives >= 2:
                performance = number(other.get("passing_epa"))
            elif not football and 3 <= alternatives <= 30:
                performance = _basketball_box_points(other)
            else:
                continue
            if performance is not None:
                replacements.append((weight, performance, alternatives))
    if len(player) < 5 or not replacements:
        return None
    weight, performance, opportunities = np.asarray(player).T
    alt_weight, alt_performance, alt_opportunities = np.asarray(replacements).T
    own_rate = np.dot(weight, performance) / np.dot(weight, opportunities)
    alt_rate = np.dot(alt_weight, alt_performance) / np.dot(alt_weight, alt_opportunities)
    scarcity = 90 if football else 260
    shrink = np.dot(weight, opportunities) / (np.dot(weight, opportunities) + scarcity)
    minutes_or_attempts = float(np.average(opportunities, weights=weight))
    scoring_effect = (own_rate - alt_rate) * minutes_or_attempts * shrink * (.75 if football else .34)
    baseline = sum(row[2] for row in observations if row[1]) / sum(row[2] for row in observations)
    return np.asarray([float(np.clip(scoring_effect, -5., 8.)), 0.]), baseline


def _basketball_box_points(stats):
    points = number(stats.get("points")) or 0.
    assists = number(stats.get("assists")) or 0.
    turnovers = number(stats.get("turnovers")) or 0.
    return points + .62 * assists - .65 * turnovers


def sample_availability(game, conditions, ratings, rng, n, *, as_of=None):
    effects = np.zeros((n, 2))
    participation = {}
    tags = {}
    teams = [identity(game[side]) for side in ("away", "home")]
    injuries = conditions.get("injuries") or []
    for injury in injuries:
        if not isinstance(injury, dict) or not known_as_of(injury, as_of or ratings.context_as_of):
            continue
        team = identity(injury.get("team_id") or injury.get("team"))
        keys = _player_keys(injury)
        p_play = number(injury.get("play_probability"))
        p_out = number(injury.get("out_probability"))
        p_limited = number(injury.get("limited_probability")) or 0
        if p_play is None and p_out is None:
            continue
        p_play = np.clip(p_play if p_play is not None else 1 - p_out, 0, 1)
        p_limited = np.clip(p_limited, 0, p_play)
        scenario = rng.random(n)
        available = np.where(scenario < 1 - p_play, 0., np.where(scenario < 1 - p_play + p_limited, .62, 1.))
        for key in keys:
            participation[key] = available
        if team not in teams or not keys:
            continue
        side = teams.index(team)
        # A provider can supply explicitly fitted and sourced player impacts.
        # Otherwise estimate the relative effect from complete historical boxes.
        offense = number(injury.get("offense_impact"))
        defense = number(injury.get("defense_impact"))
        base = number(injury.get("baseline_availability"))
        if base is not None and 0 <= base <= 1 and (offense is not None or defense is not None):
            impact = np.asarray([offense or 0., -(defense or 0.)]), base
        else:
            impact = historical_player_effect(injury, team, ratings)
        if impact:
            shift, base = impact
            effects[:, side] += (available - base) * shift[0]
            effects[:, 1 - side] += (available - base) * shift[1]
        for key in keys:
            tags[key] = {"play_probability": float(p_play), "has_estimated_score_impact": bool(impact)}
    cap = 14. if ratings.rules.football else 23.
    return np.clip(effects, -cap, cap), participation, tags


def weather_shift(game, conditions, ratings, rng, n, *, as_of=None):
    weather = conditions.get("weather") or {}
    venue = game.get("venue") or {}
    roof = str(weather.get("roof") or venue.get("roof") or "").lower()
    outdoors = roof in {"outdoor", "outdoors", "open", "open air", "open-air", "retractable open"}
    if not ratings.rules.football or not outdoors or not known_as_of(weather, as_of or ratings.context_as_of):
        return np.zeros((n, 2)), False
    wind = number(weather.get("wind_mph"))
    gust = number(weather.get("gust_mph"))
    precip = number(weather.get("precip_probability"))
    temp = number(weather.get("temperature_f"))
    if all(value is None for value in (wind, gust, precip, temp)):
        return np.zeros((n, 2)), False
    precip = precip or 0.
    precip = np.clip(precip / 100 if precip > 1 else precip, 0, 1)
    gust = gust if gust is not None else wind
    wind = wind or 0.
    wind_scenarios = np.maximum(0, wind + rng.normal(0, 2., n))
    precip_scenarios = rng.random(n) < precip
    gust_add = .035 * max(0, (gust or 0.) - 20)
    wind_penalty = .105 * np.maximum(0, wind_scenarios - 10) + gust_add
    temp_penalty = .027 * max(0, 24 - temp) if temp is not None else 0.
    total_penalty = wind_penalty + .55 * precip_scenarios + temp_penalty
    splits = [ratings.split_by_team.get(identity(game[side])) for side in ("away", "home")]
    shares = [pair[0] / max(1., sum(pair)) if pair else .57 for pair in splits]
    penalties = np.column_stack([total_penalty * (.55 + .8 * share) for share in shares])
    return -np.clip(penalties, 0, 4.5), True
