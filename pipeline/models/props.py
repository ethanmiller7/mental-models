"""Player opportunity forecasts conditioned on the same scenarios as game lines."""

from __future__ import annotations

from bisect import bisect_left
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from hashlib import blake2b
from itertools import accumulate
from math import exp, fsum, isfinite, log, sqrt
from random import Random
import re
import unicodedata

from .settings import SPORTS

NBA_STATS = ("points", "rebounds", "assists", "threes", "steals", "blocks")
NBA_CATEGORIES = ("points", "rebounds", "assists", "steals", "blocks")
NBA_COMPONENTS = {
    "pra": ("points", "rebounds", "assists"),
    "double_double": NBA_CATEGORIES,
    "triple_double": NBA_CATEGORIES,
}
NFL_ORDER = {"first_td", "team_first_td", "most_passing_yards"}
NFL_PASSING_FAMILIES = {
    "pass_attempts", "pass_completions", "passing_yards", "passing_tds",
    "interceptions_thrown", "most_passing_yards",
}
NFL_COMPONENTS = {
    "scrimmage_yards": ("rushing_yards", "receiving_yards"),
    "touchdowns_scored": ("rushing_tds", "receiving_tds", "return_tds", "other_tds"),
}
NFL_TD_RATES = {
    "rushing_tds": ("rushing_attempts", 0.018),
    "receiving_tds": ("receptions", 0.045),
    "passing_tds": ("pass_completions", 0.064),
}
# Forward-week scoring tests favored pooling roughly 64 opportunities. The
# prior rate itself is estimated from earlier opportunities in the current
# position group, with a league fallback when the group is sparse.
NFL_TD_PRIOR_OPPORTUNITIES = 64
NFL_RECENT_ROLE_GAMES = 4
PPR_POINTS = {
    "passing_yards": 0.04, "passing_tds": 4, "interceptions_thrown": -2,
    "rushing_yards": 0.1, "receiving_yards": 0.1, "receptions": 1,
    "touchdowns_scored": 6, "fumbles_lost": -2, "two_point_conversions": 2,
}
STAT_ALIASES = {
    "minutes": ("minutes", "min"),
    "points": ("points", "pts"),
    "rebounds": ("rebounds", "reb", "total_rebounds"),
    "assists": ("assists", "ast"),
    "threes": ("threes", "3pm", "three_points_made", "three_point_field_goals_made"),
    "steals": ("steals", "stl"),
    "blocks": ("blocks", "blk"),
    "passing_yards": ("passing_yards", "pass_yards"),
    "pass_attempts": ("pass_attempts", "passing_attempts", "attempts"),
    "pass_completions": ("pass_completions", "passing_completions", "completions"),
    "passing_tds": ("passing_tds", "passing_touchdowns"),
    "interceptions_thrown": ("interceptions_thrown", "interceptions", "passing_interceptions"),
    "rushing_yards": ("rushing_yards", "rush_yards"),
    "rushing_attempts": ("rushing_attempts", "rush_attempts", "carries"),
    "rushing_tds": ("rushing_tds", "rushing_touchdowns"),
    "receiving_yards": ("receiving_yards", "rec_yards"),
    "receiving_tds": ("receiving_tds", "receiving_touchdowns"),
    "receptions": ("receptions", "rec"),
    "targets": ("targets", "receiving_targets"),
    "longest_reception": ("longest_reception", "receiving_long", "longest_catch"),
    "return_tds": ("return_tds", "return_touchdowns"),
    "other_tds": ("other_tds", "other_touchdowns"),
    "fumbles_lost": ("fumbles_lost", "lost_fumbles"),
    "two_point_conversions": ("two_point_conversions", "two_pt_conversions"),
    "snaps": ("snaps", "total_snaps", "snap_count"),
    "touchdowns_scored": ("touchdowns_scored", "total_touchdowns", "credited_touchdowns"),
    "fantasy_ppr": ("fantasy_ppr", "espn_ppr", "fantasy_points_ppr", "fantasy_points"),
}


def number(value):
    """Read common provider number forms, including gamebook minutes."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        if isinstance(value, str) and ":" in value:
            minutes, seconds = value.split(":", 1)
            value = int(minutes) + int(seconds) / 60
        value = float(value)
        return value if isfinite(value) else None
    except (TypeError, ValueError):
        return None


def identity(name):
    folded = unicodedata.normalize("NFKD", str(name or "")).casefold()
    folded = re.sub(r"\b(jr|sr|ii|iii|iv|v)\.?$", "", folded.rstrip())
    return "".join(ch for ch in folded if ch.isascii() and ch.isalnum())


def timestamp(value):
    if isinstance(value, datetime):
        dt = value
    else:
        try:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except (ValueError, TypeError):
            return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def box_value(stats, stat, *, for_grade=False):
    """Calculate a contract statistic with explicit evidence requirements for grading."""
    for key in STAT_ALIASES.get(stat, (stat,)):
        value = number(stats.get(key))
        if value is not None:
            return value

    if stat in NBA_COMPONENTS:
        values = [box_value(stats, key, for_grade=for_grade) for key in NBA_COMPONENTS[stat]]
        if any(value is None for value in values):
            return None
        if stat == "pra":
            return sum(values)
        return int(sum(value >= 10 for value in values) >= (2 if stat == "double_double" else 3))

    if stat in NFL_COMPONENTS:
        values = [box_value(stats, key, for_grade=for_grade) for key in NFL_COMPONENTS[stat]]
        if all(value is None for value in values) or (for_grade and any(value is None for value in values)):
            return None
        return sum(value or 0 for value in values)

    if stat == "fantasy_ppr":
        values = {key: box_value(stats, key, for_grade=for_grade) for key in PPR_POINTS}
        if all(value is None for value in values.values()) or (for_grade and any(value is None for value in values.values())):
            return None
        return round(fsum((values[key] or 0) * factor for key, factor in PPR_POINTS.items()), 2)

    return None


def is_yes(side):
    return side.get("key") not in {"no", "under"} if "long" not in side else bool(side["long"])


def clears(actual, market):
    line = number(market.get("line"))
    operator = market.get("operator")
    if operator == "yes":
        return actual >= 1
    if line is None:
        return None
    if operator in {"ge", "gte", ">="}:
        return actual >= line
    if operator in {"gt", ">"}:
        return actual > line
    if operator in {"eq", "=="}:
        return actual == line
    if operator in {"le", "lte", "<="}:
        return actual <= line
    if operator in {"lt", "<"}:
        return actual < line
    return None


def _clamp(value, low, high):
    return min(high, max(low, value))


def _team_fields(game):
    teams = {}
    for side in ("away", "home"):
        team = game.get(side) or {}
        teams[side] = {str(team[key]) for key in ("id", "name", "abbr") if team.get(key)}
    return teams


def _team_side(team_id, teams):
    matches = [side for side, keys in teams.items() if str(team_id) in keys]
    return matches[0] if len(matches) == 1 else None


def _stats(player):
    nested = player.get("stats")
    return nested if isinstance(nested, dict) else player


def _stat_observed(player, sport):
    stats = _stats(player)
    if player.get("participated") is False:
        return False
    keys = NBA_STATS if sport == "NBA" else (
        "pass_attempts", "rushing_attempts", "receptions", "snaps",
        "touchdowns_scored", "targets",
    )
    return player.get("participated") is True or any(box_value(stats, key) is not None for key in keys)


def _history(game, history, sport, as_of, *, chart_markets=()):
    game_start = timestamp(game.get("start"))
    if game_start is None:
        return {}, {}, {}
    at = min(game_start, timestamp(as_of) or game_start)
    grouped, means, recent = defaultdict(list), defaultdict(list), defaultdict(list)
    chart_names = {identity(market.get("player_name")) for market in chart_markets} - {""}
    chart_ids = {str(market.get("player_id") or "") for market in chart_markets} - {""}
    seen_players = set()
    seen_games = set()
    for record in history or ():
        if str(record.get("sport", sport)).upper() != sport:
            continue
        played = timestamp(record.get("start", record.get("date")))
        if played is None or played >= at:
            continue
        final = timestamp(record.get("final_at")) or played + timedelta(hours=SPORTS[sport].final_buffer_hours)
        known = timestamp(record.get("observed_at"))
        status = str(record.get("status") or "final").casefold()
        if not played <= final <= at or (known is not None and known > at) or status not in {
            "final", "completed", "post", "status_final", "status_final_overtime",
        }:
            continue
        elapsed_days = (at - played).total_seconds() / 86400
        decay = 50 if sport == "NBA" else 150
        if elapsed_days > decay * 7:
            continue
        weight = exp(-log(2) * elapsed_days / decay)
        flat = bool(record.get("game_id") and isinstance(record.get("stats"), dict))
        group_id = str(record.get("game_id") or record.get("id") or played.isoformat())
        for player in ((record,) if flat else record.get("players") or ()):
            published = timestamp(player.get("observed_at"))
            if published is not None and published > at:
                continue
            player_id = str(player.get("id") or "")
            key = identity(player.get("name")) or player_id
            player_event = (group_id, player_id or key, str(player.get("team_id") or ""))
            if key and player_event not in seen_players and _stat_observed(player, sport):
                grouped[key].append((played, weight, player))
                seen_players.add(player_event)
            if key in chart_names or player_id in chart_ids:
                row = (played, weight, {**player, "chart_event": group_id, "chart_game": record})
                if key in chart_names:
                    recent[key].append(row)
                if player_id in chart_ids:
                    recent[("id", player_id)].append(row)
        if flat or group_id in seen_games:
            continue
        seen_games.add(group_id)
        for side in ("away", "home"):
            score = number((record.get("score") or {}).get(side))
            team = (record.get(side) or {}).get("id")
            if score is not None and team:
                means[str(team)].append((score, weight))
    return grouped, means, recent


def _weighted(values):
    weight_sum = fsum(weight for _, weight in values)
    return fsum(value * weight for value, weight in values) / weight_sum if weight_sum else None


def _average_stats(rows, keys):
    means = {}
    for key in keys:
        values = [(box_value(_stats(player), key), w) for _, w, player in rows]
        means[key] = _weighted([(value, weight) for value, weight in values if value is not None])
    return means


def _historical_player(rows, market, teams):
    player_id = str(market.get("player_id") or "")
    name = identity(market.get("player_name"))
    exact_ids = {str(player.get("id")) for _, _, player in rows if player.get("id")}
    if player_id and player_id in exact_ids:
        rows = [row for row in rows if str(row[2].get("id")) == player_id]
    elif len(exact_ids) > 1:
        current_ids = {str(row[2].get("id")) for row in rows if _team_side(row[2].get("team_id"), teams)}
        if len(current_ids) != 1:
            return []
        rows = [row for row in rows if str(row[2].get("id")) in current_ids]
    if not name and not player_id:
        return []
    return sorted(rows, key=lambda row: row[0], reverse=True)[:50]


def _chart_participation(player, stats, sport):
    flagged = player.get("participated")
    if isinstance(flagged, bool):
        return flagged
    if sport == "NBA":
        return True if (box_value(stats, "minutes") or 0) > 0 else None
    snaps = box_value(stats, "snaps")
    if snaps is not None and (snaps > 0 or player.get("snaps_complete")):
        return snaps > 0
    if any((box_value(stats, field) or 0) > 0 for field in ("pass_attempts", "rushing_attempts", "receptions", "targets")):
        return True
    return None


def _prop_recent_history(recent, market, teams, sport):
    player_id = str(market.get("player_id") or "")
    name = identity(market.get("player_name"))
    rows = recent.get(("id", player_id)) or recent.get(name, ())
    family = market.get("family")
    evidence = {"unavailable": 0, "dnp": 1, "played": 2}
    output = {}
    for played, _, player in _historical_player(rows, market, teams):
        record = player["chart_game"]
        event = player["chart_event"]
        prior = output.get(event)
        if prior is None and len(output) >= 10:
            continue
        stats = _stats(player)
        value, hit = None, None
        participated = _chart_participation(player, stats, sport)
        if participated is False:
            status = "dnp"
        else:
            # Particular rows can contain placeholder zeros before participation
            # is known. Preserve verified zeros without counting placeholders.
            if participated is True:
                actual = "passing_yards" if family == "most_passing_yards" else family
                value = box_value(stats, actual, for_grade=True)
            status = "played" if value is not None else "unavailable"
            if value is not None and family != "most_passing_yards":
                hit = clears(value, market)
        opponent = None
        side = _team_side(player.get("team_id"), _team_fields(record))
        if side:
            other = record.get("away" if side == "home" else "home") or {}
            opponent = other.get("abbr") or other.get("name")
        if prior is None or (evidence[status], bool(opponent)) > (evidence[prior["status"]], bool(prior["opponent"])):
            output[event] = {"start": played.isoformat(), "opponent": opponent, "value": value, "status": status, "hit": hit}
    return list(output.values())


def _injury_record(market, row, conditions):
    names = {identity(market.get("player_name")), identity(row.get("name"))} - {""}
    ids = {str(market.get("player_id") or ""), str(row.get("id") or "")} - {""}
    for injury in conditions.get("injuries") or ():
        if str(injury.get("id", injury.get("player_id")) or "") in ids or identity(injury.get("name", injury.get("player_name"))) in names:
            return injury
    return {}


def _participation(row, supplied):
    if isinstance(supplied, dict):
        name = str(row.get("name") or "")
        for key in (str(row.get("id") or ""), name, name.casefold(), identity(name)):
            if key and key in supplied:
                return supplied[key]
    return None


def _teammate_usage(row, conditions, sport):
    own_name = identity(row.get("name"))
    team_id = str(row.get("team_id") or "")
    vacated = 0.0
    for injury in conditions.get("injuries") or ():
        if str(injury.get("team_id") or "") != team_id or identity(injury.get("name", injury.get("player_name"))) == own_name:
            continue
        out = number(injury.get("out_probability"))
        play = number(injury.get("play_probability"))
        if out is None:
            out = 1 - play if play is not None else float(str(injury.get("status")).lower() == "out")
        opportunity = number(injury.get("minutes" if sport == "NBA" else "offensive_opportunity_share"))
        if opportunity is None:
            continue
        vacated += out * (opportunity / 240 if sport == "NBA" else opportunity)
    return 1 + min(0.13, max(0, vacated * 0.56))


def _poisson(rng, mean):
    if mean <= 0:
        return 0
    if mean >= 14:
        return max(0, round(rng.gauss(mean, sqrt(mean))))
    limit = exp(-mean)
    sample, draws = rng.random(), 0
    while sample > limit:
        sample *= rng.random()
        draws += 1
    return draws


def _binomial(rng, n, chance):
    chance = _clamp(chance, 0, 1)
    if chance == 0 or chance == 1:
        return int(n * chance)
    if n >= 18 and n * min(chance, 1 - chance) >= 3:
        mean = n * chance
        return _clamp(round(rng.gauss(mean, sqrt(mean * (1 - chance)))), 0, n)
    return sum(rng.random() < chance for _ in range(n))


def _choose_template(rng, rows, cdf):
    index = min(len(rows) - 1, bisect_left(cdf, rng.random() * cdf[-1]))
    return _stats(rows[index][2])


def _value(stats, key, default=0):
    value = box_value(stats, key)
    return default if value is None else value


def _nba_stats(rng, template, means, pace, score_scale, minutes, usage, template_share):
    historical_minutes = _value(template, "minutes", means["minutes"])
    result = {"minutes": minutes}
    for stat in NBA_STATS:
        if stat == "points" and means["threes"] is not None:
            continue
        if means[stat] is None:
            continue
        baseline_rate = means[stat] / max(1, means["minutes"])
        sampled_rate = _value(template, stat, means[stat]) / max(1, historical_minutes)
        rate = template_share * sampled_rate + (1 - template_share) * baseline_rate
        context = score_scale if stat in {"points", "assists", "threes"} else 1
        result[stat] = _poisson(rng, max(0, minutes * rate * pace * context * usage))
    if means["points"] is not None and "threes" in result:
        baseline_rate = max(0, means["points"] - 3 * means["threes"]) / max(1, means["minutes"])
        sampled_points = _value(template, "points", means["points"])
        sampled_threes = _value(template, "threes", means["threes"])
        sampled_rate = max(0, sampled_points - 3 * sampled_threes) / max(1, historical_minutes)
        non_three_rate = template_share * sampled_rate + (1 - template_share) * baseline_rate
        other_points = _poisson(rng, minutes * non_three_rate * pace * score_scale * usage)
        result["points"] = other_points + 3 * result["threes"]
    return result


def _nba_minutes(rng, template, baseline, participation, length, *, shift=0):
    historical = _value(template, "minutes", baseline)
    minutes = (0.35 * baseline + 0.65 * historical + shift) * length / 48
    return _clamp(rng.gauss(minutes, 2.1) * participation, 0, length)


def _rotation_minutes(minutes, teams, complete, length):
    """Redistribute a verified rotation's 240 regulation minutes by scenario."""
    budget = 5 * length
    for side in ("away", "home"):
        players = [key for key, value in minutes.items() if teams[key] == side and value > 0]
        scale_up = complete[side] and len(players) >= 5
        if not scale_up and sum(minutes[key] for key in players) <= budget:
            continue
        remaining = budget
        while players:
            total = sum(minutes[key] for key in players)
            factor = remaining / total
            full_time = [key for key in players if minutes[key] * factor >= length]
            if not full_time:
                for key in players:
                    minutes[key] *= factor
                break
            for key in full_time:
                minutes[key] = length
                players.remove(key)
                remaining -= length
    return minutes


def _expected_count(rng, template, means, stat, factor):
    mean = means.get(stat)
    if mean is None:
        return 0
    return _poisson(rng, max(0, factor * (0.60 * _value(template, stat, mean) + 0.40 * mean)))


def _ratio(template, means, numerator, denominator, default, upper=1):
    mean_denominator = means.get(denominator) or 0
    mean_numerator = means.get(numerator)
    anchor = mean_numerator / mean_denominator if mean_numerator is not None and mean_denominator > 0 else default
    observed_denominator = _value(template, denominator)
    observed_numerator = _value(template, numerator, observed_denominator * anchor)
    sampled = (observed_numerator + 4 * anchor) / (observed_denominator + 4)
    return min(upper, 0.62 * sampled + 0.38 * anchor)


def _yards(rng, attempts, per_attempt, variation):
    if not attempts:
        return 0
    return round(rng.gauss(attempts * per_attempt, sqrt(attempts) * variation))


def _nfl_stats(rng, template, model, pace, score_scale, margin, participation):
    means = model["means"]
    usage = model["usage"]
    role = model["nfl_role"]
    offense = role.get("offensive_snaps")
    if offense:
        projected_snaps = min(100, offense["recent"] * pace * participation)
        snap_floor = int(projected_snaps)
        expected_snaps = snap_floor + (rng.random() < projected_snaps - snap_floor)
        exposure = expected_snaps / offense["baseline"] if offense["baseline"] else 0
    elif means["snaps"]:
        base_snaps = .40 * means["snaps"] + .60 * _value(template, "snaps", means["snaps"])
        expected_snaps = _clamp(rng.gauss(base_snaps * pace * participation, 2.5), 0, 100)
        exposure = expected_snaps / max(1, base_snaps)
    else:
        expected_snaps = None
        exposure = pace * participation
    environment = exposure * usage
    # High-scoring and trailing scenarios favor passing. Leads give carriers
    # extra attempts. The same draw determines each teammate's direction.
    pass_factor = environment * _clamp(1 - margin * 0.006, 0.78, 1.24)
    rush_factor = environment * _clamp(1 + margin * 0.008, 0.72, 1.30)
    attempts = _expected_count(rng, template, means, "pass_attempts", pass_factor)
    if offense:
        attempts = min(attempts, expected_snaps)
    catches = 0
    completions = _binomial(rng, attempts, _ratio(template, means, "pass_completions", "pass_attempts", 0.62))
    interceptions = min(
        attempts - completions,
        _binomial(rng, attempts, _ratio(template, means, "interceptions_thrown", "pass_attempts", 0.025)),
    )
    carries = _expected_count(rng, template, means, "rushing_attempts", rush_factor)
    if offense:
        carries = min(carries, expected_snaps - attempts)
    if means["targets"] is not None:
        targets = _expected_count(rng, template, means, "targets", pass_factor)
        if offense:
            targets = min(targets, expected_snaps - attempts - carries)
        catches = _binomial(rng, targets, _ratio(template, means, "receptions", "targets", 0.65))
    elif means["receptions"] is not None:
        catches = _expected_count(rng, template, means, "receptions", pass_factor)
        if offense:
            catches = min(catches, expected_snaps - attempts - carries)

    rates = model["nfl_td_rates"]
    rush_rate = rates["rushing_tds"] * score_scale
    receive_rate = rates["receiving_tds"] * score_scale
    passing_rate = rates["passing_tds"] * score_scale
    rushing_tds = _binomial(rng, carries, rush_rate)
    receiving_tds = _binomial(rng, catches, receive_rate)
    receiving_yards = _yards(rng, catches, _ratio(template, means, "receiving_yards", "receptions", 10, 55), 9)
    special_teams = role.get("special_teams_snaps")
    return_exposure = pace * participation
    if special_teams:
        return_exposure *= special_teams["recent"] / special_teams["baseline"] if special_teams["baseline"] else 0
    result = {
        "pass_attempts": attempts,
        "pass_completions": completions,
        "passing_yards": _yards(rng, completions, _ratio(template, means, "passing_yards", "pass_completions", 10, 30), 7),
        "passing_tds": _binomial(rng, completions, passing_rate),
        "interceptions_thrown": interceptions,
        "rushing_attempts": carries,
        "rushing_yards": _yards(rng, carries, _ratio(template, means, "rushing_yards", "rushing_attempts", 4, 30), 5),
        "rushing_tds": rushing_tds,
        "receptions": catches,
        "receiving_yards": receiving_yards,
        "receiving_tds": receiving_tds,
        "return_tds": _poisson(rng, rates["return_tds"] * return_exposure),
        "other_tds": _poisson(rng, rates["other_tds"] * pace * participation),
        "fumbles_lost": _expected_count(rng, template, means, "fumbles_lost", environment),
        "two_point_conversions": _expected_count(rng, template, means, "two_point_conversions", environment * score_scale),
    }
    if expected_snaps is not None:
        result["snaps"] = round(expected_snaps)
    if means["longest_reception"] is not None:
        if catches == 0:
            result["longest_reception"] = 0
        elif catches == 1:
            result["longest_reception"] = receiving_yards
        else:
            prior = max(receiving_yards / catches, means["longest_reception"] * 0.61)
            sampled = _value(template, "longest_reception", means["longest_reception"])
            result["longest_reception"] = max(0, round(rng.gauss(0.58 * max(prior, sampled) + 0.42 * prior, 5)))
    return result


NFL_KEYS = (
    "pass_attempts", "pass_completions", "passing_yards", "passing_tds",
    "interceptions_thrown", "rushing_attempts", "rushing_yards", "rushing_tds",
    "targets", "receptions", "receiving_yards", "receiving_tds", "longest_reception",
    "return_tds", "other_tds", "fumbles_lost", "two_point_conversions",
    "snaps",
)


def _nfl_td_evidence(rows):
    totals = defaultdict(lambda: [0.0, 0.0])
    for _, weight, player in rows:
        position = str(player.get("position") or "").upper()
        stats = _stats(player)
        for field, (opportunity, _) in NFL_TD_RATES.items():
            count = box_value(stats, field)
            exposure = box_value(stats, opportunity)
            if count is None or not exposure or not 0 <= count <= exposure:
                continue
            for group in {position, ""}:
                total = totals[group, field]
                total[0] += weight * count
                total[1] += weight * exposure
    return totals


def _nfl_td_population(history):
    population = defaultdict(lambda: [0.0, 0.0])
    players = {}
    for key, rows in history.items():
        evidence = _nfl_td_evidence(rows)
        if not evidence:
            continue
        players[key] = evidence
        for group, (count, exposure) in evidence.items():
            total = population[group]
            total[0] += count
            total[1] += exposure
    return population, players


def _nfl_td_conversion(rows, latest, baselines):
    population, players = baselines
    key = identity(latest.get("name")) or str(latest.get("id"))
    position = str(latest.get("position") or "").upper()
    own = players.get(key, {})
    historical = _nfl_td_evidence(rows)
    rates = {}
    for field, (_, default) in NFL_TD_RATES.items():
        league_tds, league_exposure = population.get(("", field), (0.0, 0.0))
        own_tds, own_exposure = own.get(("", field), (0.0, 0.0))
        league = ((league_tds - own_tds) / (league_exposure - own_exposure)
                  if league_exposure > own_exposure else default)
        role_tds, role_exposure = population.get((position, field), (0.0, 0.0))
        own_role_tds, own_role_exposure = own.get((position, field), (0.0, 0.0))
        prior = ((role_tds - own_role_tds + NFL_TD_PRIOR_OPPORTUNITIES * league)
                 / (role_exposure - own_role_exposure + NFL_TD_PRIOR_OPPORTUNITIES))
        tds, opportunities = historical.get(("", field), (0.0, 0.0))
        rates[field] = (tds + NFL_TD_PRIOR_OPPORTUNITIES * prior) / (opportunities + NFL_TD_PRIOR_OPPORTUNITIES)

    # Rare touchdowns outside the standard rush/catch process have no reliable
    # touch denominator. Regularize known scorers' per-game rate and keep
    # unlabeled return or recovery roles at zero.
    for field in ("return_tds", "other_tds"):
        observations = [(value, weight) for _, weight, player in rows
                        if (value := box_value(_stats(player), field)) is not None and value >= 0]
        tds = fsum(value * weight for value, weight in observations)
        exposure = fsum(weight for _, weight in observations)
        rates[field] = (tds + 16 * 0.0005) / (exposure + 16) if tds else 0.0
    return rates


def _nfl_snap_roles(rows, current):
    roles = {}
    window = current[:NFL_RECENT_ROLE_GAMES]
    for field in ("offensive_snaps", "special_teams_snaps"):
        recent = [(value, weight) for _, weight, player in window
                  if (value := box_value(_stats(player), field)) is not None and 0 <= value <= 150]
        if len(recent) < 2:
            continue
        historical = [(value, weight) for _, weight, player in rows
                      if (value := box_value(_stats(player), field)) is not None and 0 <= value <= 150]
        roles[field] = {"recent": _weighted(recent), "baseline": _weighted(historical), "games": len(recent)}
    return roles


def _nfl_passing_workload(current, game_start):
    # Use recent full-game roles. Relief appearances do not teach the model
    # what to expect when a different quarterback makes a start.
    def full_workload(player):
        stats = _stats(player)
        played_share = number(stats.get("offensive_snap_share"))
        if (box_value(stats, "pass_attempts") or 0) <= 0:
            return False
        if played_share is not None:
            return 0.5 <= played_share <= 1
        return player.get("starter") is True

    recent = current[:2]
    return (len(recent) == 2 and game_start is not None
            and all(game_start - played <= timedelta(days=50) and full_workload(player)
                    for played, _, player in recent))


def _nba_role(player):
    position = str(player.get("position") or "").upper()
    if position in {"PG", "SG", "G"}:
        return "guard"
    if position in {"PF", "C", "F-C", "C-F"}:
        return "interior"
    return "wing" if position in {"SF", "F", "F-G", "G-F"} else None


def _nba_role_rates(history, teams):
    totals = defaultdict(float)
    exposure = defaultdict(float)
    for rows in history.values():
        for _, weight, player in rows:
            team = _team_side(player.get("team_id"), teams)
            role = _nba_role(player)
            if team is None or role is None:
                continue
            stats = _stats(player)
            minutes = box_value(stats, "minutes")
            if minutes is None or minutes < 5:
                continue
            # Bench and starter roles have different per-minute scoring and
            # assist demands even within the same nominal position.
            bucket = (role, minutes >= 24)
            for stat in NBA_STATS:
                value = box_value(stats, stat)
                if value is not None:
                    totals[bucket, stat] += weight * value
                    exposure[bucket, stat] += weight * minutes
    return {key: totals[key] / minutes for key, minutes in exposure.items() if minutes >= 150}


def _player_model(game, market, rows, teams, conditions, sport, nba_priors, *, nfl_baselines=None):
    rows = _historical_player(rows, market, teams)
    if len(rows) < 2:
        return None
    latest = rows[0][2]
    injury = _injury_record(market, latest, conditions)
    market_side = market.get("player_team")
    side = market_side if market_side in ("away", "home") else _team_side(
        injury.get("team_id") or market.get("player_team_id") or market_side, teams
    )
    if side is None:
        side = _team_side(latest.get("team_id"), teams)
    if side is None:
        return None
    current = [row for row in rows if _team_side(row[2].get("team_id"), teams) == side]
    if len(current) >= 4:
        rows = current
    means = _average_stats(rows, (*NBA_STATS, "minutes") if sport == "NBA" else NFL_KEYS)
    if (sport == "NBA" and not means["minutes"]) or (sport == "NFL" and not any(
        means[key] is not None for key in ("pass_attempts", "rushing_attempts", "targets", "receptions")
    )):
        return None
    mass = fsum(weight for _, weight, _ in rows)
    if sport == "NBA":
        bucket = (_nba_role(latest), means["minutes"] >= 24)
        exposure = means["minutes"] * mass
        prior_weight = 90 / (90 + exposure)
        for stat in NBA_STATS:
            prior_rate = nba_priors.get((bucket, stat))
            if means[stat] is not None and prior_rate is not None:
                means[stat] = (1 - prior_weight) * means[stat] + prior_weight * prior_rate * means["minutes"]
    player_key = identity(latest.get("name")) or str(latest.get("id"))
    seed = blake2b(f"{game.get('id')}:{game.get('start')}:{sport}:{player_key}".encode(), digest_size=8).digest()
    rng = Random(int.from_bytes(seed, "big"))
    cdf = list(accumulate(weight for _, weight, _ in rows))
    play = number(injury.get("play_probability"))
    out = number(injury.get("out_probability"))
    play = _clamp(play if play is not None else 1 - (out or 0), 0, 1)
    limited = _clamp(number(injury.get("limited_probability")) or 0, 0, play)
    half_observations = [(float(player.get("first_half_only")), w)
                         for _, w, player in rows if isinstance(player.get("first_half_only"), bool)]
    half_probability = _weighted(half_observations) or 0
    available_stats = {
        key for _, _, player in rows
        for key in (NFL_KEYS if sport == "NFL" else (*NBA_STATS, "minutes"))
        if box_value(_stats(player), key) is not None
    }
    model = {
        "rows": rows, "cdf": cdf, "rng": rng, "means": means, "latest": latest,
        "side": side, "play": play, "limited": limited,
        "usage": _teammate_usage(latest, conditions, sport), "half_probability": half_probability,
        "available_stats": available_stats, "template_share": .48 * mass / (mass + 2.5),
    }
    if nfl_baselines is not None:
        model["nfl_role"] = _nfl_snap_roles(rows, current)
        model["nfl_td_rates"] = _nfl_td_conversion(rows, latest, nfl_baselines)
        model["nfl_passing_workload"] = _nfl_passing_workload(current, timestamp(game.get("start")))
    return model


def _field_supported(model, family):
    have = model["available_stats"]
    if family in NBA_COMPONENTS:
        return all(component in have for component in NBA_COMPONENTS[family])
    if family == "scrimmage_yards":
        return "rushing_yards" in have or "receiving_yards" in have
    if family in {"touchdowns_scored", "first_td", "team_first_td"}:
        return bool(have & {"rushing_tds", "receiving_tds", "return_tds", "other_tds"})
    if family == "most_passing_yards":
        return "passing_yards" in have
    if family == "fantasy_ppr":
        return bool(have & {"passing_yards", "rushing_yards", "receiving_yards", "receptions"})
    return family in have


def _data_candidates(game, markets, history, teams, conditions, sport, *, nfl_simulator=False):
    models, market_players = {}, {}
    nba_priors = _nba_role_rates(history, teams) if sport == "NBA" else {}
    nfl_baselines = _nfl_td_population(history) if sport == "NFL" and nfl_simulator else None
    for market in markets:
        name = identity(market.get("player_name"))
        player_id = str(market.get("player_id") or "")
        rows = history.get(name, ())
        if not rows and player_id:
            rows = [row for records in history.values() for row in records if str(row[2].get("id")) == player_id]
        key = name or player_id
        market_players[str(market.get("id"))] = key
        if key and key not in models:
            models[key] = _player_model(game, market, rows, teams, conditions, sport, nba_priors,
                                        nfl_baselines=nfl_baselines)
    order_families = {market.get("family") for market in markets}
    if sport == "NBA" or (sport == "NFL" and order_families & NFL_ORDER):
        game_time = timestamp(game.get("start"))
        for key, rows in history.items():
            if key in models:
                continue
            most_recent = max(rows, key=lambda row: row[0])
            max_age = 22 if sport == "NBA" else 50
            if _team_side(most_recent[2].get("team_id"), teams) is None or (game_time - most_recent[0]).days > max_age:
                continue
            stats = _stats(most_recent[2])
            pass_eligible = (box_value(stats, "pass_attempts") or 0) > 0
            scoring_eligible = any(
                (box_value(_stats(player), "touchdowns_scored") or 0) > 0
                for _, _, player in rows
            )
            if sport == "NBA" or (pass_eligible and "most_passing_yards" in order_families) or (
                scoring_eligible and bool(order_families & {"first_td", "team_first_td"})
            ):
                models[key] = _player_model(game, {"player_name": most_recent[2].get("name")},
                                            rows, teams, conditions, sport, nba_priors, nfl_baselines=nfl_baselines)
    return {key: model for key, model in models.items() if model}, market_players


def _participation_factor(model, values, index):
    rng = model["rng"]
    supplied = number(values[index]) if values is not None and index < len(values) else None
    if supplied is not None:
        return _clamp(supplied, 0, 1)
    sample = rng.random()
    if sample >= model["play"]:
        return 0.0
    if sample >= model["play"] - model["limited"]:
        return 0.58
    return 1.0


def _protected(market):
    text = str(market.get("rules") or "").casefold()
    return bool(market.get("protected")) or ("first half" in text and "last fair" in text)


def _settles_fair(market):
    text = str(market.get("rules") or "").casefold()
    return (market.get("no_participation_rule") == "fair_market" or bool(market.get("lfmp_nonparticipation"))
            or bool(re.search(r"(?:participat\w*|take\w* (?:the court|at least one snap))"
                              r"[^.!?]{0,430}last fair market price", text)))


def _result(payout_sum, win_sum, play_sum, expected, weight, independent, model, market):
    if play_sum <= 0:
        return {"sides": {}, "training_games": len(model["rows"]), "play_probability": 0, "reason": "player_not_projected_to_play"}
    cover_given_play = win_sum / play_sum
    sides, independent_sides = {}, {}
    settled = payout_sum / weight
    for side in market.get("sides") or ():
        key = side.get("key")
        if key:
            sides[key] = _clamp(settled if is_yes(side) else 1 - settled, 0, 1)
            if independent is not None:
                independent_sides[key] = _clamp(independent if is_yes(side) else 1 - independent, 0, 1)
    result = {
        "sides": sides, "independent_sides": independent_sides, "expected": round(expected / play_sum, 3),
        "play_probability": round(play_sum / weight, 5),
        "yes_probability_given_play": round(cover_given_play, 6),
        "training_games": len(model["rows"]),
    }
    offense = model.get("nfl_role", {}).get("offensive_snaps")
    if offense:
        result["offensive_role_games"] = offense["games"]
        result["expected_offensive_snaps"] = round(offense["recent"], 2)
    return result


def _td_order(rng, samples, models, scores, touchdown_budget):
    finish = {}
    for side in ("away", "home"):
        candidates = [(key, max(0, box_value(stats, "touchdowns_scored") or 0))
                      for key, (stats, _, _) in samples.items() if models[key]["side"] == side]
        candidates = [(key, weight) for key, weight in candidates if weight > 0]
        score = scores[side]
        assigned = touchdown_budget.get(side)
        if score < 6 or assigned == 0:
            continue
        # The scorer ecosystem includes players omitted from the market,
        # defensive TDs and touchdowns missing from the historical roster.
        expected_team_tds = assigned if assigned is not None else max(0, (score - 3.4) / 7.15)
        total = sum(weight for _, weight in candidates)
        other = max(0, expected_team_tds - total) if assigned is not None else max(0.09, expected_team_tds - total)
        keys = [key for key, _ in candidates] + [None]
        weights = [weight for _, weight in candidates] + [other]
        if assigned is None and total == 0 and rng.random() > 1 - exp(-expected_team_tds):
            continue
        winner = rng.choices(keys, weights=weights)[0]
        clock = rng.expovariate(max(0.1, expected_team_tds))
        finish[side] = (winner, clock)
    first = min(finish.values(), key=lambda item: item[1])[0] if finish else None
    return first, {side: item[0] for side, item in finish.items()}


def _cap_events(rng, stats, fields, budget):
    events = [(key, field) for key, player in stats.items() for field in fields
              for _ in range(player.get(field, 0))]
    if len(events) <= budget:
        return
    for key, field in rng.sample(events, len(events) - budget):
        stats[key][field] -= 1


def _cap_scoring(rng, samples, team_sides, scores, touchdowns, sport):
    for side, score in scores.items():
        stats = {key: values for key, (values, participated, _) in samples.items()
                 if participated and team_sides[key] == side}
        if sport == "NFL":
            budget = touchdowns.get(side)
            if budget is None:
                continue
            _cap_events(rng, stats, ("rushing_tds", "receiving_tds", "return_tds", "other_tds"), budget)
            non_passing = sum(row[field] for row in stats.values() for field in ("rushing_tds", "return_tds", "other_tds"))
            _cap_events(rng, stats, ("passing_tds",), max(0, budget - non_passing))
        else:
            scoring = {key: values for key, values in stats.items() if "points" in values}
            if sum(values["points"] for values in scoring.values()) <= score:
                continue
            for values in scoring.values():
                values["points"] -= 3 * values.get("threes", 0)
            _cap_events(rng, scoring, ("threes",), score // 3)
            three_points = sum(3 * values.get("threes", 0) for values in scoring.values())
            _cap_events(rng, scoring, ("points",), score - three_points)
            for values in scoring.values():
                values["points"] += 3 * values.get("threes", 0)


def project_props(game, markets, history, conditions, score_draws=None, *, as_of=None, nba_minutes_shift=None,
                  use_nfl_outcomes=False):
    """Return contract probabilities, exact side keys, and evidence for all props.

    Missing historical inputs or unrecognized wording leave the row inspectable
    without manufacturing a price. Uses contemporaneous midpoint only as the
    neutral estimate on expressly fair-price no-action settlement branches.
    """
    markets = [market for market in markets if market.get("category") == "player_props"]
    if not markets:
        return {}
    sport = str(game.get("sport")).upper()
    if sport not in {"NBA", "NFL"}:
        return {}
    game_time = timestamp(game.get("start"))
    limit = min(game_time, timestamp(as_of) or game_time) if game_time else None
    conditions = conditions or {}
    if limit is not None:
        eligible = []
        for injury in conditions.get("injuries") or ():
            reported = injury.get("observed_at") or injury.get("published_at") or injury.get("reported_at")
            seen = timestamp(reported)
            if not reported or (seen is not None and seen <= limit):
                eligible.append(injury)
        conditions = {**conditions, "injuries": eligible}
    draws = score_draws or {}
    away, home = draws.get("away"), draws.get("home")
    teams = _team_fields(game)
    history_by_name, team_history, recent = _history(game, history, sport, as_of, chart_markets=markets)
    projected = {str(market.get("id")): {"history": _prop_recent_history(recent, market, teams, sport)}
                 for market in markets}
    if away is None or home is None or not len(away) or len(away) != len(home):
        for result in projected.values():
            result.update(sides={}, reason="shared_score_simulation_unavailable")
        return projected
    models, market_players = _data_candidates(game, markets, history_by_name, teams, conditions, sport, nfl_simulator=True)
    usable = []
    for market in markets:
        market_id = str(market.get("id"))
        key = market_players[market_id]
        family = market.get("family")
        model = models.get(key)
        if sport == "NFL" and model and family in NFL_PASSING_FAMILIES and not model["nfl_passing_workload"]:
            projected[market_id].update(sides={}, reason="nfl_passing_role_unverified",
                                        training_games=len(model["rows"]))
        elif model and _field_supported(model, family) and (family in NFL_ORDER or clears(0, market) is not None):
            usable.append((market_id, market, key, family))
        else:
            projected[market_id].update(sides={}, reason="verified_player_history_unavailable",
                                        training_games=len(model["rows"]) if model else 0)
    if not usable:
        return projected

    order_families = {family for _, _, _, family in usable} & NFL_ORDER
    tracked_players = {key for _, _, key, _ in usable}
    active_models = models if sport == "NBA" or order_families else {
        key: model for key, model in models.items() if key in tracked_players
    }
    minutes_shifts = {}
    if sport == "NBA" and nba_minutes_shift is not None:
        minutes_shifts = nba_minutes_shift(history_by_name, active_models, teams, limit)
        if not minutes_shifts:
            return projected
    team_sides = {key: model["side"] for key, model in active_models.items()}
    nfl_team_workloads, nfl_player_workloads = {}, {}
    if sport == "NFL" and use_nfl_outcomes:
        from .official_nfl_outcomes import build_nfl_outcome_models, sample_nfl_outcomes, sample_nfl_team_workload

        nfl_team_workloads, nfl_player_workloads = build_nfl_outcome_models(game, active_models, history, limit)
    complete_rotation = {side: sum(model["means"].get("minutes") or 0 for model in active_models.values()
                                  if model["side"] == side) >= 205 for side in ("away", "home")}
    # Buy-side midpoint is used only where the contract explicitly says
    # non-participation settles at a fair market value.
    market_details = []
    for market_id, market, key, family in usable:
        side = next((side for side in market.get("sides") or () if is_yes(side)), {})
        market_details.append((market_id, market, key, family, number(side.get("face")),
                               _settles_fair(market), _protected(market)))
    eligible_passers = set()
    if "most_passing_yards" in order_families:
        passers_by_side = defaultdict(set)
        for key, model in active_models.items():
            if model["nfl_passing_workload"] and model["play"] > 0:
                passers_by_side[model["side"]].add(key)
        if len(passers_by_side["away"]) != 1 or len(passers_by_side["home"]) != 1:
            for market_id, _, _, family, *_ in market_details:
                if family == "most_passing_yards":
                    projected[market_id].update(sides={}, reason="opposing_passer_history_unavailable")
            market_details = [row for row in market_details if row[3] != "most_passing_yards"]
        else:
            eligible_passers = passers_by_side["away"] | passers_by_side["home"]

    supplied_weights = draws.get("weights")
    weights = supplied_weights if supplied_weights is not None and len(supplied_weights) == len(away) else [1 / len(away)] * len(away)
    pace_values = draws.get("pace_factor")
    overtime = draws.get("overtime_periods")
    touchdown_draws = draws.get("touchdowns") or {}
    p_values = {key: _participation(model["latest"], draws.get("participation")) for key, model in active_models.items()}
    team_average = {
        side: _weighted(team_history.get(str((game.get(side) or {}).get("id")), ()))
        or (fsum(a if side == "away" else h for a, h in zip(away, home, strict=True)) / len(away))
        for side in ("away", "home")
    }
    sums = {market_id: [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0] for market_id, *_ in market_details}
    rng = Random(int.from_bytes(blake2b(str(game.get("id")).encode(), digest_size=8).digest(), "big"))
    workload_seed = blake2b(f"nfl-workload:{game.get('id')}".encode(), digest_size=8).digest()
    workload_rng = Random(int.from_bytes(workload_seed, "big"))
    for index, (a_score, h_score, weight) in enumerate(zip(away, home, weights, strict=True)):
        pace = _clamp(number(pace_values[index]) or 1, 0.75, 1.28) if pace_values is not None and index < len(pace_values) else 1
        samples = {}
        rotation = {}
        scores = {"away": a_score, "home": h_score}
        margins = {"away": a_score - h_score, "home": h_score - a_score} if nfl_team_workloads else {}
        nfl_team_volume = {side: sample_nfl_team_workload(workload_rng, workload, pace, margins[side])
                           for side, workload in nfl_team_workloads.items()}
        touchdowns = {side: int(values[index]) for side, values in touchdown_draws.items() if index < len(values)}
        length = 48 + (5 * overtime[index] if overtime is not None and index < len(overtime) else 0)
        for key, model in active_models.items():
            participation = _participation_factor(model, p_values[key], index)
            if participation <= 0:
                samples[key] = ({}, False, False)
                continue
            r = model["rng"]
            template = _choose_template(r, model["rows"], model["cdf"])
            side = model["side"]
            score = scores[side]
            score_scale = _clamp(0.62 + 0.38 * score / max(1, team_average[side]), 0.68, 1.40)
            first_half_only = r.random() < model["half_probability"]
            if first_half_only:
                participation *= 0.47
            if sport == "NBA":
                minutes = _nba_minutes(r, template, model["means"]["minutes"], participation, length,
                                       shift=minutes_shifts.get(key, 0))
                rotation[key] = minutes, template, score_scale
            else:
                margin = (a_score - h_score) if side == "away" else (h_score - a_score)
                stats = _nfl_stats(r, template, model, pace, score_scale, margin, participation)
                if workload := nfl_player_workloads.get(key):
                    stats = sample_nfl_outcomes(r, template, model, workload, nfl_team_volume[side],
                                                score_scale, participation, stats)
                samples[key] = (stats, True, first_half_only)
        if sport == "NBA":
            minutes = _rotation_minutes({key: values[0] for key, values in rotation.items()}, team_sides, complete_rotation, length)
            for key, (_, template, score_scale) in rotation.items():
                if key not in tracked_players:
                    continue
                model = active_models[key]
                stats = _nba_stats(model["rng"], template, model["means"], pace, score_scale,
                                   minutes[key], model["usage"], model["template_share"])
                samples[key] = (stats, minutes[key] > 0, False)
        _cap_scoring(rng, samples, team_sides, scores, touchdowns, sport)
        first_td, team_first = (None, {})
        if order_families & {"first_td", "team_first_td"}:
            first_td, team_first = _td_order(rng, samples, active_models, scores, touchdowns)
        leaders = set()
        if eligible_passers:
            passers = {key: stats["passing_yards"] for key, (stats, _, _) in samples.items()
                       if key in eligible_passers and stats.get("pass_attempts", 0) > 0}
            if passers:
                top = max(passers.values())
                leaders = {key for key, yards in passers.items() if yards == top}
        for market_id, market, key, family, face, fair, protected in market_details:
            stats, participated, first_half_only = samples[key]
            row = sums[market_id]
            if not participated:
                if fair and face is not None:
                    row[0] += weight * face
                    row[4] += weight
                continue
            if family == "first_td":
                actual = float(first_td == key)
                win = actual
            elif family == "team_first_td":
                actual = float(team_first.get(active_models[key]["side"]) == key)
                win = actual
            elif family == "most_passing_yards":
                actual = stats["passing_yards"]
                win = 1 / len(leaders) if key in leaders else 0
            else:
                actual = box_value(stats, family)
                if actual is None:
                    continue
                win = float(clears(actual, market))
            payout = face if protected and first_half_only and win == 0 and face is not None else win
            row[0] += payout * weight
            row[1] += win * weight
            row[2] += weight
            row[3] += actual * weight
            row[4] += weight
            if not (protected and first_half_only and win == 0):
                row[5] += win
                row[6] += 1
    verified_leader_workloads = bool(eligible_passers) and all(
        key in nfl_player_workloads and "passing_yards" in nfl_player_workloads[key].supports
        for key in eligible_passers
    )
    for market_id, market, key, family, *_ in market_details:
        payout_sum, win_sum, play_sum, expected, weight, independent_wins, independent_count = sums[market_id]
        independent = independent_wins / independent_count if independent_count else None
        projected[market_id].update(_result(payout_sum, win_sum, play_sum, expected, weight,
                                           independent, active_models[key], market))
        workload = nfl_player_workloads.get(key)
        threshold_supported = workload and family in workload.supports
        leader_supported = family == "most_passing_yards" and market.get("split_on_tie") and verified_leader_workloads
        if (threshold_supported or leader_supported) and projected[market_id]["sides"]:
            projected[market_id]["nfl_outcomes_applied"] = True
    return projected
