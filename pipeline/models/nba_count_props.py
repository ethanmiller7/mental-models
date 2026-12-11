"""Shot opportunities, recent minutes and count distributions for NBA props."""

from collections import defaultdict
from datetime import timedelta
from math import exp

import numpy as np
from scipy.stats import nbinom, poisson

from .props import _data_candidates, _protected, _stats, _team_fields, box_value, number, timestamp


FAMILIES = {"rebounds", "threes"}
REVISION = "nba-team-opportunities-v1"
BLEND = .5
MIN_APPEARANCES = 14
RECENT_APPEARANCES = 3
FINAL_STATES = {"final", "completed", "post", "status_final", "status_final_overtime"}


def _stat(row, key):
    value = number(row.get(key))
    return value if value is not None and value >= 0 else None


def _shot_misses(row, kind):
    attempts = _stat(row, f"{kind}_attempted")
    made = _stat(row, f"{kind}_made")
    return attempts - made if attempts is not None and made is not None and attempts >= made else None


def _opportunities(attack, defense):
    field_misses = [_shot_misses(row, "field_goals") for row in (attack, defense)]
    rebounds = None
    if all(misses is not None for misses in field_misses):
        free_throw_misses = [_shot_misses(row, "free_throws") for row in (attack, defense)]
        live_free_throws = .40 * sum(free_throw_misses) if all(misses is not None for misses in free_throw_misses) else 0
        rebounds = sum(field_misses) + live_free_throws
    return {"rebounds": rebounds, "threes": _stat(attack, "threes_attempted")}


def _team_history(game, history, at):
    targets = {str(game[side]["id"]) for side in ("away", "home")}
    rows = defaultdict(list)
    opportunities = {}
    for record in history or ():
        started = timestamp(record.get("start"))
        if (started is None or not at - timedelta(days=240) <= started < at
                or str(record.get("sport", "NBA")).upper() != "NBA" or record.get("verified_final") is False
                or str(record.get("status") or "final").casefold() not in FINAL_STATES):
            continue
        final = timestamp(record.get("final_at")) or started + timedelta(hours=4)
        observed = timestamp(record.get("observed_at")) or final
        if not started <= final <= at or observed > at:
            continue
        for side, opponent in (("home", "away"), ("away", "home")):
            team, other = record.get(side) or {}, record.get(opponent) or {}
            identifier = str(team.get("id") or "")
            key = (started, identifier)
            if identifier not in targets or key in opportunities:
                continue
            attack, defense = team.get("stats") or {}, other.get("stats") or {}
            provided = _opportunities(attack, defense)
            allowed = _opportunities(defense, attack)
            rows[identifier].append((started, provided, allowed))
            opportunities[key] = provided
    for team in rows:
        rows[team].sort(reverse=True, key=lambda row: row[0])
    return rows, opportunities


def _average_opportunities(rows, family, at, *, opponent=False):
    values = []
    for started, provided, allowed in rows[:35]:
        count = (allowed if opponent else provided)[family]
        if count is not None and count > 0:
            values.append((count, exp(-(at - started).total_seconds() / (86400 * 50))))
    if len(values) >= 8:
        counts, weights = zip(*values, strict=True)
        return float(np.average(counts, weights=weights))
    return None


def _forecast_distribution(rows, family, own, opposing, evidence, team, at):
    recent_games = {row[0] for row in own[:5]}
    appeared = []
    for started, _, player in rows:
        if str(player.get("team_id")) != team:
            continue
        stats = _stats(player)
        minutes, count = box_value(stats, "minutes"), box_value(stats, family)
        if minutes is not None and 0 < minutes <= 65 and count is not None and count >= 0:
            appeared.append((started, minutes, count, evidence.get((started, team), {}).get(family)))
    latest_minutes = [row[1] for row in appeared if row[0] in recent_games]
    if len(appeared) < MIN_APPEARANCES or len(latest_minutes) < RECENT_APPEARANCES:
        return None
    own_volume = _average_opportunities(own, family, at)
    opponent_volume = _average_opportunities(opposing, family, at, opponent=True)
    if own_volume is None or opponent_volume is None:
        return None

    started, minutes, counts, volume = zip(*appeared, strict=True)
    weights = np.array([exp(-(at - previous).total_seconds() / (86400 * 42)) for previous in started])
    weights /= weights.sum()
    minutes, counts = np.array(minutes), np.array(counts)
    volume = np.array([value or 0 for value in volume])
    usable = volume > 0
    if np.count_nonzero(usable) < MIN_APPEARANCES:
        return None

    season_minutes = float(weights @ minutes)
    role_minutes = .75 * np.mean(latest_minutes) + .25 * season_minutes
    ordered = np.argsort(minutes)
    quantiles = np.searchsorted(np.cumsum(weights[ordered]), [.1, .3, .5, .7, .9]).clip(0, len(minutes) - 1)
    minute_scenarios = np.clip(.65 * role_minutes + .35 * (minutes[ordered[quantiles]] + role_minutes - season_minutes),
                               1., 48.)
    fit_weights = weights[usable] / weights[usable].sum()
    reference = fit_weights @ volume[usable]
    exposure = minutes[usable] * volume[usable] / reference
    matchup_volume = np.clip((own_volume + opponent_volume) / (2 * reference), .8, 1.2)
    count_rate = (fit_weights @ counts[usable]) / (fit_weights @ exposure)
    expected = np.maximum(1e-5, minute_scenarios * matchup_volume * count_rate)
    fitted = exposure * count_rate
    extra = (fit_weights @ ((counts[usable] - fitted)**2 - fitted)) / max(.001, fit_weights @ (fitted**2))
    dispersion = np.clip(extra, 0, .4) * min(len(exposure) / 30, 1)
    if dispersion <= .001:
        return poisson(expected), float(np.mean(expected))
    size = 1 / dispersion
    return nbinom(size, size / (size + expected)), float(np.mean(expected))


def _clearing_probability(distribution, market):
    line = number(market.get("line"))
    if line is None:
        return None
    operator = market.get("operator")
    if operator in {"ge", "gte", ">="}:
        values = distribution.sf(np.ceil(line) - 1)
    elif operator in {"gt", ">"}:
        values = distribution.sf(np.floor(line))
    elif operator in {"le", "lte", "<="}:
        values = distribution.cdf(np.floor(line))
    elif operator in {"lt", "<"}:
        values = distribution.cdf(np.ceil(line) - 1)
    elif operator in {"eq", "=="} and line.is_integer():
        values = distribution.pmf(line)
    else:
        return None
    return float(np.mean(values))


def forecast_nba_count_props(game, markets, history, grouped, conditions, at):
    """Return supported conditional-on-play forecasts, before any settlement adjustment."""
    eligible = [market for market in markets if market.get("family") in FAMILIES and not _protected(market)
                and not market.get("split_on_tie") and not market.get("regulation_only")]
    if not eligible:
        return {}
    models, players = _data_candidates(game, eligible, grouped, _team_fields(game), conditions or {}, "NBA")
    team_rows, evidence = _team_history(game, history, at)
    cache, forecasts = {}, {}
    for market in eligible:
        identifier = str(market["id"])
        player = players[identifier]
        model = models.get(player)
        if not model:
            continue
        family = market["family"]
        key = (player, family)
        if key not in cache:
            side = model["side"]
            own = str(game[side]["id"])
            opposing = str(game["home" if side == "away" else "away"]["id"])
            cache[key] = _forecast_distribution(model["rows"], family, team_rows.get(own, ()),
                                                team_rows.get(opposing, ()), evidence, own, at)
        if cache[key] is not None:
            distribution, expected = cache[key]
            probability = _clearing_probability(distribution, market)
            if probability is not None:
                forecasts[identifier] = probability, expected
    return forecasts
