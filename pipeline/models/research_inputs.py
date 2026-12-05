"""As-of feature changes for prospective game-line tests."""

from collections import Counter, defaultdict
from datetime import timedelta
from statistics import mean

import numpy as np

from .ratings import _BASE_FEATURES, _performance_signals, _team_pace, identity, number, sport_name, team_stats, timestamp
from .scenarios import _basketball_box_points, _player_box, _player_keys, historical_player_effect


SIDES = ("away", "home")
FINAL = {"final", "completed", "post", "status_final", "status_final_overtime"}
CONFIRMED_OUT = {"out", "inactive", "suspended", "suspension", "injured reserve"}
OUTDOOR = {"outdoor", "outdoors", "open", "open-air", "open air", "retractable open"}
COLLEGE_SETTINGS = {"CBB": (12, 4.), "WCBB": (16, 3.)}


def _dated(value):
    try:
        return timestamp(value)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _recent_games(game, records, captured, ratings, days):
    """Yield one eligible source version per game from a recent history window."""
    latest = {}
    target_season = number(game.get("season"))
    for record in records:
        key = str(record.get("id") or "")
        if (not key or key == str(game["id"]) or record.get("verified_final") is False
                or str(record.get("status") or "").casefold() not in FINAL
                or not (record.get("source") or record.get("verified_final") is True)
                or sport_name(record.get("sport", ratings.sport)) != ratings.sport
                or (target_season is not None and number(record.get("season")) not in {None, target_season})):
            continue
        start = _dated(record.get("start"))
        if start is None or not timedelta() < captured - start <= timedelta(days=days):
            continue
        final = _dated(record.get("final_at")) if record.get("final_at") else start + timedelta(hours=ratings.rules.final_buffer_hours)
        observed = _dated(record.get("observed_at")) if record.get("observed_at") else final
        if final is None or observed is None or not start < final <= captured or observed > captured:
            continue
        known = max(final, observed)
        if key not in latest or known >= latest[key][0]:
            latest[key] = known, start, record
    return [(start, record) for _, start, record in sorted(latest.values(), key=lambda row: row[1], reverse=True)]


def _college(game, history, captured, ratings, means, pace):
    prior, cap = COLLEGE_SETTINGS[ratings.sport]
    teams = {identity(game[side]) for side in SIDES}
    samples = defaultdict(list)
    for start, record in _recent_games(game, history, captured, ratings, 65):
        participants = [identity(record.get(side)) for side in SIDES]
        if not teams.intersection(participants) or not all(participants):
            continue
        stats = [team_stats(record, side) for side in SIDES]
        tempos = [_team_pace(team, ratings.rules) for team in stats]
        tempo = mean(tempos) if all(value is not None and 40 <= value <= 110 for value in tempos) else None
        for i, team in enumerate(participants):
            if team in teams and len(samples[team]) < 8:
                opponent = participants[1 - i]
                samples[team].append((start, tempo, opponent, stats[i], stats[1 - i]))
        if all(len(samples[team]) >= 8 for team in teams):
            break

    output = {}
    by_side = {side: identity(game[side]) for side in SIDES}
    pace_changes, pace_counts = [], {}
    for side, team in by_side.items():
        own = ratings.pace_by_team.get(team, 0.)
        observations = [(2 ** (-(captured - start).days / 28), tempo - ratings.pace_center - own
                         - ratings.pace_by_team[opponent])
                        for start, tempo, opponent, _, _ in samples[team]
                        if tempo is not None and opponent in ratings.pace_by_team]
        pace_counts[side] = len(observations)
        if len(observations) >= 4:
            pace_changes.append(sum(weight * change for weight, change in observations)
                                / (prior + sum(weight for weight, _ in observations)))
    if len(pace_changes) == 2:
        proposed = float(np.clip(pace + sum(pace_changes), max(48., pace - cap), min(94., pace + cap)))
        if abs(proposed - pace) >= .05:
            output["opponent_adjusted_pace"] = {
                "means": means * (proposed / pace), "pace": proposed,
                "evidence": {"sample_games": pace_counts, "neutral_site": game.get("neutral") is True},
            }

    performance = ratings.performance
    mix = defaultdict(list)
    for team in teams:
        for start, _, _, own, other in samples[team]:
            offsets = [_performance_signals(a, b, ratings.sport, performance.specs) for a, b in ((own, other), (other, own))]
            if np.all(np.isfinite(offsets)):
                mix[team].append((2 ** (-(captured - start).days / 28), np.concatenate(offsets)))
    if all(len(mix[team]) >= 4 for team in teams):
        changes = []
        # Use the production fit's shot-profile coefficients and test a shorter input window.
        coefficients = ratings.parameters[_BASE_FEATURES:_BASE_FEATURES + 2 * performance.width]
        width = performance.width
        for side in SIDES:
            team, opponent = by_side[side], by_side["home" if side == "away" else "away"]
            old = performance.context(team, opponent, ratings.context_as_of)
            samples_by_effect = ((team, slice(0, width)), (opponent, slice(width, 2 * width)))
            adjusted = []
            for sample_team, key in samples_by_effect:
                weighted = mix[sample_team]
                base = np.asarray(old[key])
                adjusted.extend(sum(weight * (values[key] - base) for weight, values in weighted)
                                / (prior + sum(weight for weight, _ in weighted)))
            changes.append(float(np.clip(np.dot(coefficients, adjusted), -1.5, 1.5)))
        if max(map(abs, changes)) >= .05:
            output["matchup_shot_mix"] = {
                "means": means + changes, "pace": pace,
                "evidence": {"sample_games": {side: len(mix[team]) for side, team in by_side.items()},
                             "neutral_site": game.get("neutral") is True},
            }
    return output


def _verified_reports(conditions, captured):
    for report in conditions.get("injuries") or ():
        if not isinstance(report, dict):
            continue
        published = report.get("published_at") or report.get("reported_at") or report.get("observed_at")
        dates = (_dated(published), _dated(report.get("observed_at") or published))
        if (report.get("source") and all(at and timedelta() <= captured - at <= timedelta(days=7) for at in dates)
                and _player_keys(report)):
            yield report


def _nba_rotation(game, conditions, captured, ratings, means, pace):
    confirmed = [row for row in _verified_reports(conditions, captured)
                 if str(row.get("status") or "").casefold() in CONFIRMED_OUT]
    if not confirmed:
        return None
    side_ids = {identity(game[side]): side for side in SIDES}
    boxes = defaultdict(list)
    for start, record in _recent_games(game, (item[0] for item in ratings.player_matches), captured, ratings, 42):
        for side in SIDES:
            team = identity(record.get(side))
            if team not in side_ids:
                continue
            rows = [(player, number((player.get("stats") or {}).get("minutes")) or 0.)
                    for player in (_player_box(record, side) or ()) if player.get("participated") is True]
            if 228 <= sum(minutes for _, minutes in rows) <= 290:
                boxes[team].append((start, rows))

    replacements, evidence = [], []
    for report in confirmed:
        team = identity(report.get("team_id") or report.get("team"))
        keys = _player_keys(report)
        matched, bench, missing = [], [], []
        present_starts = Counter()
        for start, rows in boxes[team]:
            starter = next(((player, minutes) for player, minutes in rows if keys & _player_keys(player)), None)
            if starter is None:
                missing.append((start, rows))
                continue
            player, minutes = starter
            if player.get("starter") is True and 18 <= minutes <= 48:
                matched.append((player, minutes, start))
                present_starts.update(identity(row["id"]) for row, _ in rows if row.get("id") and row.get("starter") is True)
        missing = [rows for start, rows in missing if matched and start > matched[-1][2]]
        if len(matched) < 4 or len(missing) < 2:
            continue
        # Prefer same-position players who became starters only when the absent player sat out.
        positions = set(str(matched[0][0].get("position") or "").upper()) & set("GFC")
        absent_starts = Counter()
        for rows in missing:
            for player, minutes in rows:
                role = set(str(player.get("position") or "").upper()) & set("GFC")
                player_id = identity(player.get("id"))
                if player_id and positions & role and player.get("starter") is True and 12 <= minutes <= 48:
                    bench.append((player, minutes))
                    absent_starts[player_id] += 1
        bench = [(player, minutes) for player, minutes in bench
                 if absent_starts[identity(player["id"])] / len(missing) - present_starts[identity(player["id"])] / len(matched) >= .25]
        if len(bench) < 2:
            continue

        def creation_rate(rows):
            return sum(_basketball_box_points(player["stats"]) for player, _ in rows) / sum(minutes for _, minutes in rows)

        mass = sum(minutes for _, minutes in bench)
        incumbent = [(player, minutes) for player, minutes, _ in matched]
        impact = (creation_rate(incumbent) - creation_rate(bench)) * mean(minutes for _, minutes in incumbent)
        impact = float(np.clip(impact * .35 * mass / (mass + 170), -3., 4.))
        if abs(impact) >= .05:
            defense, availability = number(report.get("defense_impact")), number(report.get("baseline_availability"))
            if availability is None or not 0 <= availability <= 1:
                prior = historical_player_effect(report, team, ratings)
                defense, availability = (-float(prior[0][1]), prior[1]) if prior else (0., len(matched) / (len(matched) + len(missing)))
            replacements.append((report, {**report, "offense_impact": impact, "defense_impact": defense or 0.,
                                          "baseline_availability": availability}))
            evidence.append({"side": side_ids[team], "starter_games": len(matched), "replacement_games": len(missing)})
    if not replacements:
        return None
    intervals = {id(original): candidate for original, candidate in replacements}
    injuries = [intervals.get(id(report), report) for report in conditions.get("injuries") or ()]
    return {"means": means, "pace": pace, "conditions": {**conditions, "injuries": injuries},
            "evidence": {"recent_rotations": evidence}}


def _weather(game, conditions, captured, ratings, means, pace):
    weather = conditions.get("weather") or {}
    roof = str(weather.get("roof") or "").casefold()
    observed, forecast, period = (_dated(weather.get(key)) for key in ("observed_at", "forecast_at", "forecast_for"))
    kickoff = _dated(game.get("start"))
    if (roof not in OUTDOOR or not weather.get("source") or not all((observed, forecast, period, kickoff))
            or not forecast <= observed <= captured
            or captured - observed > timedelta(hours=3)
            or not timedelta() <= kickoff - period < timedelta(hours=1)):
        return None
    wind, gust = (number(weather.get(key)) for key in ("wind_mph", "gust_mph"))
    if wind is None or not 0 <= wind <= 80 or (gust is not None and not 0 <= gust <= 120):
        return None
    created = min(1.6, .08 * max(0., wind - 14.) + .035 * max(0., (gust or wind) - 22.))
    if created < .10:
        return None
    changes = []
    for side in SIDES:
        split = ratings.split_by_team.get(identity(game[side]))
        share = split[0] / sum(split) if split and sum(split) > 0 else .55
        changes.append(created * (.6 + .7 * float(np.clip(share, .25, .8))))
    return {"means": means - changes, "pace": pace, "families": {"total"},
            "evidence": {"wind_mph": wind, "gust_mph": gust, "roof": roof, "forecast_at": forecast.isoformat()}}


def _passing_rows(record, side, nfl):
    samples = []
    for player in _player_box(record, side) or ():
        stats = player.get("stats") or {}
        attempts = number(stats.get("pass_attempts"))
        if not attempts or not 4 <= attempts <= 90 or player.get("participated") is False:
            continue
        # A published box with recorded pass attempts is direct participation evidence.
        if nfl:
            output = number(stats.get("passing_epa"))
        else:
            yards, touchdowns, interceptions = (number(stats.get(key)) for key in ("passing_yards", "passing_tds", "interceptions"))
            output = yards + 20 * touchdowns - 45 * interceptions if None not in (yards, touchdowns, interceptions) else None
        identifiers = _player_keys(player)
        player_id = identity(player.get("id") or player.get("player_id") or player.get("name"))
        if player_id and identifiers and output is not None:
            samples.append((player_id, identifiers, attempts, output))
    return samples


def _qb_change(game, conditions, captured, ratings, means, pace):
    absences = [report for report in _verified_reports(conditions, captured)
                if str(report.get("status") or "").casefold() in CONFIRMED_OUT
                and str(report.get("position") or "").upper() in {"", "QB"}]
    if not absences:
        return None
    nfl = ratings.sport == "NFL"
    teams = {identity(game[side]) for side in SIDES}
    passed, allowed = defaultdict(list), defaultdict(list)
    league_output = league_attempts = 0.
    for start, record in _recent_games(game, (item[0] for item in ratings.player_matches), captured, ratings, 120):
        for side, other in (("away", "home"), ("home", "away")):
            team, opponent = identity(record.get(side)), identity(record.get(other))
            if not team or not opponent:
                continue
            samples = _passing_rows(record, side, nfl)
            attempts, output = sum(row[2] for row in samples), sum(row[3] for row in samples)
            if attempts < 12:
                continue
            league_attempts += attempts
            league_output += output
            # Exclude the team under test from its opponents' defensive estimates.
            if team not in teams:
                allowed[opponent].append((attempts, output))
            if team in teams:
                passed[team].append((start, opponent, samples))
    if league_attempts < 100:
        return None
    league = league_output / league_attempts
    points = [0., 0.]
    evidence, replaced_qbs = {}, {}
    for index, side in enumerate(SIDES):
        team = identity(game[side])
        games = passed[team][:10]
        keys_out = set().union(*[_player_keys(report) for report in absences
                                 if identity(report.get("team_id") or report.get("team")) == team])
        if len(games) < 4 or not keys_out:
            continue
        recent_leaders = [max(samples, key=lambda sample: sample[2])[0] for _, _, samples in games[:6]]
        starter, appearances = Counter(recent_leaders).most_common(1)[0]
        if appearances < 3:
            continue
        player_games = defaultdict(list)
        for start, opponent, samples in games:
            defense = allowed[opponent]
            opponent_attempts = sum(row[0] for row in defense)
            residual = sum(result - league * attempts for attempts, result in defense) / (opponent_attempts + 100)
            weight = 2 ** (-(captured - start).days / (35 if nfl else 28))
            for player, keys, attempts, output in samples:
                player_games[player].append((keys, attempts, output / attempts - residual, weight, opponent_attempts > 0))
        first = player_games[starter]
        starter_keys = set().union(*(row[0] for row in first))
        if not starter_keys & keys_out:
            continue
        candidates = {player: rows for player, rows in player_games.items() if player != starter and len(rows) >= 2
                      and sum(g[1] for g in rows) >= 25 and not any(g[0] & keys_out for g in rows)}
        starter_report = (conditions.get("starting_qbs") or {}).get(side) or {}
        seen = _dated(starter_report.get("observed_at"))
        known_starter = bool(starter_report.get("source") and seen and timedelta() <= captured - seen <= timedelta(days=2))
        if known_starter:
            starters = _player_keys(starter_report)
            candidates = {player: rows for player, rows in candidates.items() if any(row[0] & starters for row in rows)}
        if not candidates:
            continue
        second = max(candidates.values(), key=lambda rows: sum(g[1] * g[3] for g in rows))
        if nfl and not all(any(row[4] for row in group) for group in (first, second)):
            continue

        def estimate(rows):
            mass = sum(attempts * weight for _, attempts, _, weight, _ in rows)
            result = sum((rate - league) * attempts * weight for _, attempts, rate, weight, _ in rows)
            return result / (mass + (80 if nfl else 65))

        opportunities = min(42., mean(row[1] for row in first if row[1] >= 12)) if any(row[1] >= 12 for row in first) else 0.
        # A conservative yardage-efficiency conversion is used when college player EPA is unavailable.
        points[index] = float(np.clip((estimate(second) - estimate(first)) * opportunities * (.60 if nfl else .065), -3., 2.))
        if abs(points[index]) >= .05:
            replaced_qbs[team] = starter_keys
            evidence[side] = {"starter_games": len(first), "replacement_games": len(second),
                              "replacement_confirmed": known_starter,
                              "metric": "epa_per_attempt" if nfl else "adjusted_yards_per_attempt"}
    if not evidence:
        return None
    # Replacing the already modeled QB injury effect prevents scoring the same absence twice.
    injuries = [{**report, "offense_impact": 0., "defense_impact": 0., "baseline_availability": 0.}
                if replaced_qbs.get(identity(report.get("team_id") or report.get("team")), set()) & _player_keys(report)
                else report for report in conditions.get("injuries") or ()]
    return {"means": means + points, "pace": pace, "conditions": {**conditions, "injuries": injuries}, "evidence": evidence}


def sport_inputs(game, conditions, history, captured, ratings, means, pace):
    """Return only research scenarios supported by available pregame evidence."""
    if ratings.sport in COLLEGE_SETTINGS:
        return _college(game, history, captured, ratings, means, pace)
    if ratings.sport == "NBA":
        rotation = _nba_rotation(game, conditions, captured, ratings, means, pace)
        return {"rotation_roles": rotation} if rotation else {}
    if ratings.sport in {"NFL", "CFB"}:
        qb = _qb_change(game, conditions, captured, ratings, means, pace)
        weather = _weather(game, conditions, captured, ratings, means, pace)
        return {name: scenario for name, scenario in (("qb_replacement", qb), ("wind_roof_totals", weather)) if scenario}
    return {}
