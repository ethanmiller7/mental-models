"""Quote-independent NFL workload and production draws from completed games."""

from bisect import bisect_left
from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta
from itertools import accumulate
from math import exp2, sqrt

from .props import _binomial, _clamp, _ratio, _stats, _weighted, _yards, box_value, number, timestamp
from .settings import SPORTS


MIN_TEAM_GAMES = 4
MIN_ROLE_GAMES = 4
HALF_LIFE_DAYS = 150
FINAL = {"final", "completed", "post", "status_final", "status_final_overtime"}
ROLE_FIELDS = ("pass_attempts", "rushing_attempts", "targets")
BOX_FIELDS = (*ROLE_FIELDS, "pass_completions", "receptions")
PASS_FAMILIES = {"pass_attempts", "pass_completions", "passing_yards", "passing_tds", "interceptions_thrown"}
RUSH_FAMILIES = {"rushing_attempts", "rushing_yards"}
RECEIVE_FAMILIES = {"receptions", "receiving_yards"}


@dataclass(frozen=True)
class _TeamBox:
    start: object
    attempts: int
    carries: int
    margin: float

    @property
    def pass_share(self):
        return self.attempts / (self.attempts + self.carries)


@dataclass(frozen=True)
class TeamWorkload:
    pass_slope: float
    volumes_and_shares: tuple
    cumulative_weights: tuple


@dataclass(frozen=True)
class PlayerWorkload:
    pass_share: tuple | None
    rush_share: tuple | None
    target_share: tuple | None
    catch_profiles: tuple
    cumulative_catch_weights: tuple
    supports: frozenset


def _team_box(players):
    # Keep only joined player boxes in which catches reconcile to QB
    # completions, targets fit the passing budget, and both units are covered.
    values = [tuple(box_value(_stats(player), field) for field in BOX_FIELDS) for player in players]
    if any(value is not None and (value < 0 or not value.is_integer()) for row in values for value in row):
        return None
    attempts, carries, targets, completions, catches = (
        int(sum(value or 0 for value in column)) for column in zip(*values)
    ) if values else (0, 0, 0, 0, 0)
    if (not 25 <= attempts + carries <= 115 or not 8 <= attempts <= 85 or not 3 <= carries <= 75
            or not 0 < completions == catches <= targets <= attempts):
        return None
    return attempts, carries


def _known_history(history, at):
    by_team, indexed = defaultdict(list), {}
    ambiguous = set()
    for game in history:
        key = str(game.get("id") or "")
        if (not key or str(game.get("sport", "NFL")).upper() != "NFL" or game.get("verified_final") is False
                or str(game.get("status") or "").lower() not in FINAL):
            continue
        start = timestamp(game.get("start"))
        if start is None or not timedelta() < at - start <= timedelta(days=2 * 366):
            continue
        final = (timestamp(game["final_at"]) if game.get("final_at")
                 else start + timedelta(hours=SPORTS["NFL"].final_buffer_hours))
        known = timestamp(game["observed_at"]) if game.get("observed_at") else final
        if final is None or known is None or not start <= final <= at or not start <= known <= at:
            continue
        home, away = ((game.get(side) or {}).get("id") for side in ("home", "away"))
        scores = [number((game.get("score") or {}).get(side)) for side in ("home", "away")]
        if not home or not away or str(home) == str(away) or any(score is None or score < 0 for score in scores):
            continue
        players = defaultdict(dict)
        for player in game.get("players") or ():
            team, player_id = (str(player.get(field) or "") for field in ("team_id", "id"))
            seen = timestamp(player["observed_at"]) if player.get("observed_at") else known
            if (not player_id or team not in {str(home), str(away)} or seen is None or not start <= seen <= at
                    or player.get("participated") is False):
                continue
            old = players[team].get(player_id)
            if old and _stats(old) != _stats(player):
                ambiguous.add((key, team))
            players[team][player_id] = player
        for team, margin in ((str(home), scores[0] - scores[1]), (str(away), scores[1] - scores[0])):
            totals = _team_box(players[team].values())
            fixture = (key, team)
            if totals is None or fixture in ambiguous:
                continue
            box = _TeamBox(start, *totals, _clamp(margin, -35, 35))
            if fixture in indexed and indexed[fixture] != box:
                ambiguous.add(fixture)
            indexed[fixture] = box
    for fixture in ambiguous:
        indexed.pop(fixture, None)
    for (_, team), box in indexed.items():
        by_team[team].append(box)
    return by_team, indexed


def _weight(start, at):
    return exp2(-(at - start).total_seconds() / (86400 * HALF_LIFE_DAYS))


def _script_slope(by_team, at):
    league = [(row.pass_share, row.margin, _weight(row.start, at)) for rows in by_team.values() for row in rows]
    if len(league) < 32:
        return 0.0
    average = _weighted([(share, weight) for share, _, weight in league])
    center = _weighted([(margin, weight) for _, margin, weight in league])
    covariance = sum(weight * (share - average) * (margin - center) for share, margin, weight in league)
    variation = sum(weight * (margin - center) ** 2 for _, margin, weight in league)
    return _clamp(covariance / variation, -.02, 0.0) if variation else 0.0


def _roles(model, team, indexed):
    observations = defaultdict(list)
    for played, weight, player in model["rows"]:
        if str(player.get("team_id")) != team:
            continue
        box = indexed.get((str(player.get("game_id") or ""), team))
        if box is None or box.start != played:
            continue
        stats = _stats(player)
        for field, total in zip(ROLE_FIELDS, (box.attempts, box.carries, box.attempts), strict=True):
            value = box_value(stats, field)
            if value is None or not value.is_integer() or not 0 <= value <= total:
                continue
            # Backup QB relief appearances must stay out of a verified
            # starting role's opportunity distribution.
            if field == "pass_attempts":
                snap_share = number(stats.get("offensive_snap_share"))
                if not model["nfl_passing_workload"] or (
                    (snap_share is None and player.get("starter") is not True)
                    or (snap_share is not None and not .5 <= snap_share <= 1)
                ):
                    continue
            observations[field].append((value / total, total, weight))
    roles = {}
    for field, rows in observations.items():
        if len(rows) < MIN_ROLE_GAMES:
            continue
        recent = rows[:8]
        mean = _weighted([(fraction, weight) for fraction, _, weight in recent])
        variance = _weighted([((fraction - mean) ** 2 - mean * (1 - mean) / total, weight)
                              for fraction, total, weight in recent])
        concentration = mean * (1 - mean) / variance - 1 if variance > 0 else None
        roles[field] = mean, max(2.0, concentration) if concentration is not None else None
    return roles


def _catch_profiles(model, team):
    histories = []
    for _, weight, player in model["rows"]:
        if str(player.get("team_id")) != team:
            continue
        stats = _stats(player)
        values = player.get("receiving_play_yards")
        if not isinstance(values, (tuple, list)) or not values:
            continue
        receptions = box_value(stats, "receptions")
        total = box_value(stats, "receiving_yards")
        longest = box_value(stats, "longest_reception")
        if (receptions == len(values) and all(type(value) is int and -99 <= value <= 99 for value in values)
                and total == sum(values) and (longest is None or longest == max(values))):
            histories.append((tuple(values), weight))
    if len(histories) < MIN_ROLE_GAMES:
        return (), ()
    # Sample observed catches rather than entire games, preserving both short
    # gains and the tail that determines a longest-reception contract.
    values, weights = zip(*[(value, weight) for events, weight in histories for value in events], strict=True)
    return values, tuple(accumulate(weights))


def build_nfl_outcome_models(game, active_models, history, at):
    """Fit team opportunity distributions and player shares before kickoff."""
    if at is None:
        return {}, {}
    by_team, indexed = _known_history(history or (), at)
    slope = _script_slope(by_team, at)
    teams, players = {}, {}
    for side in ("away", "home"):
        team = str((game.get(side) or {}).get("id") or "")
        rows = sorted(by_team[team], key=lambda row: row.start, reverse=True)[:24]
        if len(rows) < MIN_TEAM_GAMES:
            continue
        workload = tuple((row.attempts + row.carries, row.pass_share - slope * row.margin) for row in rows)
        teams[side] = TeamWorkload(slope, workload, tuple(accumulate(_weight(row.start, at) for row in rows)))
        for key, model in active_models.items():
            if model["side"] != side:
                continue
            shares = _roles(model, team, indexed)
            if not shares:
                continue
            passing, rushing, targets = (shares.get(field) for field in ROLE_FIELDS)
            catches, weights = _catch_profiles(model, team) if targets else ((), ())
            supports = set()
            if passing:
                supports.update(PASS_FAMILIES)
            if rushing:
                supports.update(RUSH_FAMILIES)
            if targets:
                supports.update(RECEIVE_FAMILIES)
            if catches:
                supports.add("longest_reception")
            if rushing and targets:
                supports.add("scrimmage_yards")
            if passing or rushing or targets:
                supports.update({"fantasy_ppr", "touchdowns_scored"})
            players[key] = PlayerWorkload(passing, rushing, targets, catches, weights, frozenset(supports))
    return teams, players


def _sample_index(rng, weights):
    return bisect_left(weights, rng.random() * weights[-1])


def sample_nfl_team_workload(rng, workload, pace, margin):
    volume, neutral_share = workload.volumes_and_shares[_sample_index(rng, workload.cumulative_weights)]
    # Blend pace with the observed team draw, which already contains pace
    # variation. The teams share the scenario pace and opposite score margins.
    plays = round(volume * sqrt(pace))
    share = _clamp(neutral_share + workload.pass_slope * _clamp(margin, -35, 35), .05, .95)
    attempts = _clamp(round(plays * share), 0, plays)
    return attempts, plays - attempts


def _volume(rng, maximum, role, exposure):
    mean, concentration = role
    if concentration is not None and 0 < mean < 1:
        mean = rng.betavariate(mean * concentration, (1 - mean) * concentration)
    return _binomial(rng, maximum, mean * exposure)


def sample_nfl_outcomes(rng, template, model, workload, team_volume, score_scale, participation, legacy):
    """Return a joint box score, retaining evidence-backed legacy categories."""
    attempts, carries = team_volume
    means, rates = model["means"], model["nfl_td_rates"]
    offensive = model["nfl_role"].get("offensive_snaps")
    exposure = participation * model["usage"] if not offensive or offensive["recent"] > 0 else 0.0
    result = dict(legacy)
    if workload.pass_share:
        attempts = _volume(rng, attempts, workload.pass_share, exposure)
        completion_rate = _ratio(template, means, "pass_completions", "pass_attempts", .62)
        completions = _binomial(rng, attempts, completion_rate)
        noncompletions = 1 - completion_rate
        interception_rate = _ratio(template, means, "interceptions_thrown", "pass_attempts", .025)
        interceptions = _binomial(rng, attempts - completions, interception_rate / noncompletions) if noncompletions else 0
        result.update(pass_attempts=attempts, pass_completions=completions, interceptions_thrown=interceptions,
                      passing_tds=_binomial(rng, completions, rates["passing_tds"] * score_scale),
                      passing_yards=_yards(rng, completions, _ratio(template, means, "passing_yards", "pass_completions", 10, 30), 7))
    if workload.rush_share:
        carries = _volume(rng, carries, workload.rush_share, exposure)
        result.update(rushing_attempts=carries,
                      rushing_tds=_binomial(rng, carries, rates["rushing_tds"] * score_scale),
                      rushing_yards=_yards(rng, carries, _ratio(template, means, "rushing_yards", "rushing_attempts", 4, 30), 5))
    if workload.target_share:
        targets = _volume(rng, team_volume[0], workload.target_share, exposure)
        catches = _binomial(rng, targets, _ratio(template, means, "receptions", "targets", .65))
        result.update(targets=targets, receptions=catches,
                      receiving_tds=_binomial(rng, catches, rates["receiving_tds"] * score_scale))
        if workload.catch_profiles:
            lengths = [workload.catch_profiles[_sample_index(rng, workload.cumulative_catch_weights)] for _ in range(catches)]
            result.update(receiving_yards=sum(lengths), longest_reception=max(lengths, default=0))
        else:
            result["receiving_yards"] = _yards(rng, catches, _ratio(template, means, "receiving_yards", "receptions", 10, 55), 9)
    return result
