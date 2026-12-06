"""Test recent NBA team rotations on the production simulator's score scenarios."""

from bisect import bisect_right
from datetime import timedelta
from itertools import accumulate
from statistics import mean

from pipeline.common import stamp
from pipeline.ledger.journal import FREEZE_LEAD, MAX_CANDIDATE_AGE
from pipeline.ledger.prop_calibration import PROP_VERSIONS

from .prop_shadow import BASELINES, _probability, prop_shadow_scorecard
from .props import NBA_COMPONENTS, NBA_STATS, _stats, _team_side, box_value, identity, project_props, timestamp


VERSION = "nba-recent-minutes-v1"
FIELD = "nba_minutes_shadow"
FAMILIES = set(NBA_STATS) | NBA_COMPONENTS.keys()
SAMPLES = 2048
RECENT_TEAM_GAMES = 5
MIN_APPEARANCES = 3
RECENT_WINDOW = timedelta(days=22)


def _recent_team_minutes(history, models, teams, as_of):
    """Use the last five team games, conditional on the player appearing."""
    games = {side: set() for side in teams}
    for rows in history.values():
        for at, _, player in rows:
            side = _team_side(player.get("team_id"), teams)
            if side and as_of - RECENT_WINDOW <= at < as_of and 0 < (box_value(_stats(player), "minutes") or 0) <= 65:
                games[side].add(at)
    windows = {side: set(sorted(times, reverse=True)[:RECENT_TEAM_GAMES]) for side, times in games.items()}
    recent = {}
    for key, model in models.items():
        side = model["side"]
        samples = [minutes for at, _, player in model["rows"]
                   if at in windows[side] and _team_side(player.get("team_id"), teams) == side
                   and 0 < (minutes := box_value(_stats(player), "minutes") or 0) <= 65]
        if len(samples) < MIN_APPEARANCES:
            continue
        baseline = model["means"]["minutes"]
        recent[key] = {"games": len(samples), "minutes": mean([baseline, *samples]), "baseline": baseline}
    return recent


def _matched_draw_sample(draws):
    """Select deterministic weighted quantiles and retain each draw's context."""
    away = draws.get("away") or []
    home = draws.get("home") or []
    size = len(away)
    if not size or len(home) != size:
        return None
    if size <= SAMPLES:
        return draws
    weights = draws.get("weights")
    if weights is None or len(weights) != size:
        weights = [1 / size] * size
    if any(not _probability(weight) for weight in weights):
        return None
    cumulative = list(accumulate(weights))
    if cumulative[-1] <= 0:
        return None
    selected = [bisect_right(cumulative, cumulative[-1] * (i + .5) / SAMPLES) for i in range(SAMPLES)]

    def subset(values):
        return [values[i] for i in selected] if values is not None and len(values) == size else None

    sample = {field: subset(draws.get(field)) for field in ("away", "home", "pace_factor", "overtime_periods")}
    sample["weights"] = [1 / SAMPLES] * SAMPLES
    sample["participation"] = {key: sampled for key, values in (draws.get("participation") or {}).items()
                               if (sampled := subset(values)) is not None}
    return sample


def forecast_nba_minutes_shadow(game, markets, conditions, history, captured, score_draws, live_markets):
    """Save paired estimates for the exact versioned, quoted contracts before tipoff."""
    start, captured = timestamp(game.get("start")), timestamp(captured)
    if game.get("sport") != "NBA" or not start or not captured:
        return None
    cutoff = start - FREEZE_LEAD
    if not cutoff - MAX_CANDIDATE_AGE <= captured <= cutoff:
        return None
    sample = _matched_draw_sample(score_draws or {})
    if sample is None:
        return None
    tracked = {}
    for market in live_markets:
        if (market.get("category") != "player_props" or market.get("family") not in FAMILIES
                or market.get("main") is False or not market.get("sides")):
            continue
        quoted_at = timestamp(market.get("quoted_at"))
        side = market["sides"][0]
        recorded = side.get("forecasts") or {}
        if (not quoted_at or not timedelta() <= captured - quoted_at <= timedelta(minutes=10)
                or recorded.get("prop_version") != PROP_VERSIONS["NBA"]
                or not _probability(side.get("face")) or not _probability(recorded.get("prop_estimate"))):
            continue
        tracked[str(market["id"])] = market, side, recorded, quoted_at

    forecasts = {}
    roles = {}

    def shifts(grouped, models, teams, as_of):
        roles.update(_recent_team_minutes(grouped, models, teams, as_of))
        return {key: role["minutes"] - role["baseline"] for key, role in roles.items()}

    if tracked:
        test = project_props(game, markets, history, conditions, sample, as_of=captured, nba_minutes_shift=shifts)
        if roles:
            control = project_props(game, markets, history, conditions, sample, as_of=captured)
            for mid, (market, side, recorded, quoted_at) in tracked.items():
                role = roles.get(identity(market.get("player_name")) or str(market.get("player_id") or ""))
                candidate = test.get(mid, {}).get("sides", {}).get(side["key"])
                paired = control.get(mid, {}).get("sides", {}).get(side["key"])
                if role and _probability(candidate) and _probability(paired):
                    forecasts[mid] = {"family": market["family"], "side": side["key"], "quoted_at": stamp(quoted_at),
                                      "challenger": candidate, "paired_control": paired, "polymarket": side["face"],
                                      "calibrated_midpoint": recorded.get("recalibrated"), "live": recorded["prop_estimate"],
                                      "live_version": recorded["prop_version"], "minutes_games": role["games"],
                                      "minutes_baseline": role["baseline"], "minutes_research": role["minutes"]}
    return {"version": VERSION, "captured_at": stamp(captured), "markets": forecasts,
            "paired_draws": len(sample["away"]), "production_draws": len(score_draws["away"])}


def nba_minutes_scorecard(entries):
    return prop_shadow_scorecard(entries, field=FIELD, version=VERSION, families=FAMILIES, binary_only=True,
                                 baselines=(*BASELINES, "paired_control"), live_forecast="prop_estimate")
