from datetime import timedelta

import numpy as np

from .props import identity as player_identity, number as stat_number
from .ratings import identity, number, score_pair, timestamp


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


def _nba_complete_rotation(game, side_idx, players):
    keys = [identity(player.get("id") or player.get("player_id")) for player in players]
    if len(keys) < 5 or not all(keys) or len(set(keys)) != len(keys):
        return False
    totals = [player.get("stats") or {} for player in players]
    minutes = sum(stat_number(row.get("minutes")) or 0 for row in totals)
    points = sum(number(row.get("points")) or 0 for row in totals)
    overtime = max(0, round((minutes - 240) / 25))
    # NBA box minutes are often rounded to integers. Overtime adds 25 team minutes.
    return abs(minutes - 240 - 25 * overtime) <= 5 and points == score_pair(game)[side_idx]


def historical_player_effect(injury, team_id, ratings, *, nba_season=None, nba_evidence=None):
    """Estimate offense and defense shifts using opponent-adjusted on/off games."""
    keys = _player_keys(injury)
    observations = []
    nba_rotation = []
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
            if (nba_season is not None and str(game.get("season")) == str(nba_season)
                    and _nba_complete_rotation(game, side_idx, players)):
                nba_rotation.append(present)
    if not observations:
        return None
    first_active = next((row[0] for row in observations if row[1]), None)
    if first_active is None:
        return None
    observations = [row for row in observations if row[0] >= first_active]
    on = np.asarray([row[2:5] for row in observations if row[1]])
    off = np.asarray([row[2:5] for row in observations if not row[1]])
    if len(on) < 5 or len(off) < 3:
        impact = _box_player_effect(observations, ratings.rules.football)
    else:
        on_mass, off_mass = np.sum(on[:, 0]), np.sum(off[:, 0])
        if min(on_mass, off_mass) < .7:
            return None
        on_mean = np.average(on[:, 1:], weights=on[:, 0], axis=0)
        off_mean = np.average(off[:, 1:], weights=off[:, 0], axis=0)
        effective = (on_mass * off_mass) / (on_mass + off_mass)
        effect = (on_mean - off_mean) * effective / (effective + 6.0)
        impact = np.clip(effect, -9.0, 9.0), float(on_mass / (on_mass + off_mass))
    if impact is not None and nba_evidence is not None and len(nba_rotation) >= 8 and not any(nba_rotation[-8:]):
        nba_evidence["continuing_absence"] = True
    return impact


def _college_passing_value(stats):
    yards, touchdowns, interceptions = (number(stats.get(field)) for field in
                                        ("passing_yards", "passing_tds", "interceptions"))
    if None not in (yards, touchdowns, interceptions):
        return yards + 20 * touchdowns - 45 * interceptions
    return None


def _box_player_effect(observations, football, *, unavailable=()):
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
        teammates = [alt.get("stats") or {} for alt in team if alt is not entry and not _player_keys(alt).intersection(unavailable)]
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


def _college_football_replacement(played, team_games, unavailable):
    roles = (
        ("quarterback_replacement", "pass_attempts", None, None, 12, 4, 25, 3.),
        ("rushing_replacement", "rushing_attempts", "rushing_yards", "rushing_tds", 8, 4, 25, 1.5),
        ("receiving_replacement", "receptions", "receiving_yards", "receiving_tds", 3, 2, 15, 1.5),
    )
    for method, volume, yards, scores, min_player, min_backup, total_backup, cap in roles:
        def contribution(player, minimum):
            stats = player.get("stats") or {}
            count = number(stats.get(volume)) or 0
            if count < minimum:
                return None
            if yards is None:
                value = _college_passing_value(stats)
            else:
                gain, tds = number(stats.get(yards)), number(stats.get(scores))
                value = gain + 20 * tds if gain is not None and tds is not None else None
            return (count, value) if value is not None else None

        starter, backups, backup_games = [], [], set()
        for _, _, weight, _, _, player, _ in played:
            result = contribution(player, min_player)
            if result is not None:
                starter.append((weight, *result))
        if len(starter) < 5:
            continue
        # A teammate's positive opportunities remain useful even when a
        # football box cannot verify the reported player's participation.
        for start, _, weight, _, _, _, team in team_games:
            for other in team:
                if _player_keys(other).intersection(unavailable):
                    continue
                if sample := contribution(other, min_backup):
                    backups.append((weight, *sample))
                    backup_games.add(start)
        if len(backup_games) < 2 or sum(row[1] for row in backups) < total_backup:
            # The player has this role, but the available replacement sample is too small.
            return None
        weights, chances, output = np.asarray(starter).T
        alt_weights, alt_chances, alt_output = np.asarray(backups).T
        mass = np.dot(weights, chances)
        alt_mass = np.dot(alt_weights, alt_chances)
        difference = np.dot(weights, output) / mass - np.dot(alt_weights, alt_output) / alt_mass
        shrink = min(mass / (mass + 90), alt_mass / (alt_mass + 25))
        shift = difference * np.average(chances, weights=weights) * shrink * .065
        return np.asarray([float(np.clip(shift, -cap, cap)), 0.]), method
    return None


def _college_effect(injury, game, side, ratings, cutoff, unavailable):
    """Estimate against the player's observed role on this team this season."""
    football = ratings.rules.football
    team = identity(game[side])
    player_id = identity(injury.get("id") or injury.get("player_id"))
    keys = _player_keys(injury)
    season = game.get("season")
    games = []
    observed_ids = set()
    for record, weight, index in ratings.player_matches:
        if season is not None and str(record.get("season")) not in {"None", str(season)}:
            continue
        start = timestamp(record["start"])
        if not timedelta() < cutoff - start <= timedelta(days=120):
            continue
        for side_idx, historic_side in enumerate(("away", "home")):
            if identity(record.get(historic_side)) != team:
                continue
            players = _player_box(record, historic_side) or []
            matches = [player for player in players if keys & _player_keys(player) and (
                not player_id or identity(player.get("id")) in {"", player_id}
            )]
            if len(matches) > 1:
                return None
            reference = matches[0] if matches else {}
            if match_id := identity(reference.get("id")):
                observed_ids.add(match_id)
            stats = reference.get("stats") or {}
            status = reference.get("participated")
            if status is None and reference:
                activity = (number(stats.get("snaps")) or number(stats.get("pass_attempts"))
                            if football else stat_number(stats.get("minutes")))
                if activity and activity > 0:
                    status = True
            complete_basketball_box = bool(players) and not football and all(
                player.get("participation_scope") == "complete_minutes_box" for player in players)
            if status is None and not reference and complete_basketball_box:
                status = False
            games.append((start, status, weight, ratings.residuals[index, side_idx],
                          ratings.residuals[index, 1 - side_idx], reference, players))

    if len(observed_ids) > 1:
        return None
    games.sort(key=lambda row: row[0], reverse=True)
    first_played = next((row[0] for row in reversed(games) if row[1] is True), None)
    if not first_played or not any(row[1] is not None for row in games[:3]):
        return None
    # Incomplete boxes leave unlisted players unknown, especially in football.
    known = [row for row in games if row[0] >= first_played and row[1] is not None]
    played = [row for row in known if row[1]]
    sat = [row for row in known if not row[1]]
    recent = known[:8]
    base = sum(row[2] for row in recent if row[1]) / sum(row[2] for row in recent)
    if len(played) >= 5 and len(sat) >= 3:
        on, off = (np.asarray([row[2:5] for row in group]) for group in (played, sat))
        on_mass, off_mass = np.sum(on[:, 0]), np.sum(off[:, 0])
        if min(on_mass, off_mass) < .7:
            return None
        on_mean = np.average(on[:, 1:], weights=on[:, 0], axis=0)
        off_mean = np.average(off[:, 1:], weights=off[:, 0], axis=0)
        mass = on_mass * off_mass / (on_mass + off_mass)
        limit = 5. if football else 7.
        shift = np.clip((on_mean - off_mean) * mass / (mass + 6.), -limit, limit)
        method = "games_with_and_without_player"
    elif football:
        replacement = _college_football_replacement(played, [row for row in games if row[0] >= first_played], unavailable | keys)
        if replacement is None:
            return None
        shift, method = replacement
    else:
        replacement = _box_player_effect(known, False, unavailable=unavailable)
        if replacement is None:
            return None
        shift, _ = replacement
        method = "rotation_replacement"
    return shift, base, {"method": method, "games_played": len(played), "games_missed": len(sat)}


def sample_availability(game, conditions, ratings, rng, n, *, as_of=None, nba_transfer=None):
    effects = np.zeros((n, 2))
    repeat_out_effect = np.zeros(2)
    participation = {}
    tags = {}
    teams = [identity(game[side]) for side in ("away", "home")]
    injuries = conditions.get("injuries") or []
    college = game.get("sport") in {"CFB", "CBB", "WCBB"}
    cutoff = as_of or ratings.context_as_of
    injuries = [row for row in injuries if isinstance(row, dict) and known_as_of(row, cutoff) and (
        not college or (row.get("source") and row.get("reported_at") and
                        known_as_of({"reported_at": row["reported_at"]}, cutoff))
    )]
    for injury in injuries:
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
        partial = number(injury.get("participation_fraction")) if college else None
        if partial is not None and 0 < partial < 1 and p_play == 1:
            available.fill(partial)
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
        evidence = None
        if base is not None and 0 <= base <= 1 and (offense is not None or defense is not None):
            impact = np.asarray([offense or 0., -(defense or 0.)]), base
        elif college:
            unavailable = set().union(*(_player_keys(row) for row in injuries
                                        if identity(row.get("team_id") or row.get("team")) == team
                                        and number(row.get("play_probability")) == 0))
            estimated = _college_effect(injury, game, ("away", "home")[side], ratings, cutoff, unavailable)
            if estimated is not None:
                shift, base, evidence = estimated
                impact = shift, base
            else:
                impact = None
        else:
            nba_evidence = {}
            confirmed_out = (p_play == 0 and str(injury.get("status") or "").casefold() == "out"
                             and injury.get("source") and (injury.get("reported_at") or injury.get("observed_at")))
            nba_season = game.get("season") if nba_transfer is not None and ratings.sport == "NBA" and confirmed_out else None
            impact = historical_player_effect(injury, team, ratings, nba_season=nba_season, nba_evidence=nba_evidence)
            if impact is not None and nba_evidence.get("continuing_absence"):
                # The team fit has already seen the recent complete rotation.
                # Undo the repeat absence's margin contribution once per draw.
                shift, base = impact
                repeat_out_effect[side] += base * shift[0]
                repeat_out_effect[1 - side] += base * shift[1]
        tag = {"play_probability": float(p_play), "has_estimated_score_impact": bool(impact)}
        if impact:
            shift, base = impact
            effects[:, side] += (available - base) * shift[0]
            effects[:, 1 - side] += (available - base) * shift[1]
            if evidence:
                tag["score_impact"] = {**evidence, "team_points_if_in_vs_out": float(shift[0]),
                                       "opponent_points_if_in_vs_out": float(shift[1]),
                                       "baseline_participation": float(base)}
        for key in keys:
            tags[(team, key) if college else key] = tag
    cap = 14. if ratings.rules.football else 23.
    original = np.clip(effects, -cap, cap)
    if nba_transfer is not None:
        correction = np.clip(effects + repeat_out_effect, -cap, cap) - original
        nba_transfer[:] = (correction[:, 1] - correction[:, 0]) / 2
    return original, participation, tags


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
