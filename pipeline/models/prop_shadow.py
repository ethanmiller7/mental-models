"""Prospective role and opportunity forecasts, isolated from the live prop model."""

from collections import defaultdict
from datetime import timedelta
from hashlib import blake2b
from math import fsum, isfinite, log, sqrt
from random import Random
from statistics import mean, stdev

from pipeline.common import instant, stamp
from pipeline.ledger.journal import FREEZE_LEAD, MAX_CANDIDATE_AGE
from pipeline.ledger.metrics import calibration_logit, logistic

from .props import (
    NBA_COMPONENTS, NBA_STATS, _binomial, _cap_scoring, _clamp, _data_candidates, _field_supported, _history,
    _nba_minutes, _nba_role, _nba_stats, _participation_factor, _poisson, _protected, _rotation_minutes, _settles_fair,
    _stats, _team_fields, _team_side, _yards, box_value, clears, identity, is_yes, number, timestamp,
)
from .ratings import stat_value, team_stats

VERSION = "player-opportunity-v1"
SAMPLES = 512
NFL_FAMILIES = {"pass_attempts", "pass_completions", "passing_yards", "rushing_attempts", "rushing_yards",
                "targets", "receptions", "receiving_yards", "scrimmage_yards"}
NFL_COUNTS = ("pass_attempts", "targets", "rushing_attempts")
BASELINES = ("polymarket", "calibrated_midpoint", "live")


def _known(record, as_of):
    seen = [timestamp(record[field]) for field in ("reported_at", "published_at", "observed_at") if record.get(field)]
    if not record.get("source") or not seen or any(at is None or at > as_of for at in seen):
        return None
    return max(seen)


def _player_key(player):
    return str(player.get("id") or player.get("player_id") or ""), identity(player.get("name"))


def _confirmed_starters(game, conditions, as_of):
    teams = _team_fields(game)
    confirmations = {}
    for lineup in conditions.get("lineups") or ():
        side = _team_side(lineup.get("team_id"), teams)
        at = _known(lineup, as_of)
        players = lineup.get("starters") or ()
        ids = {_player_key(player) for player in players if isinstance(player, dict)}
        if side and at and as_of - at <= timedelta(hours=18) and lineup.get("confirmed") is True and len(ids - {("", "")}) == 5:
            if side not in confirmations or at > confirmations[side][0]:
                confirmations[side] = at, ids
    return confirmations


def _recent_rows(model, teams, captured, days):
    return [row[2] for row in model["rows"]
            if captured - row[0] <= timedelta(days=days) and row[2].get("participated") is True
            and _team_side(row[2].get("team_id"), teams) == model["side"]][:10]


def _nba_roles(game, models, conditions, teams, captured):
    confirmations = _confirmed_starters(game, conditions, captured)
    roles = {}
    for key, model in models.items():
        recent = [row for row in _recent_rows(model, teams, captured, 45)
                  if 0 < (box_value(_stats(row), "minutes") or 0) <= 65]
        if len(recent) < 3:
            continue
        role = None
        confirmation = confirmations.get(model["side"])
        if confirmation:
            player_id, name = _player_key(model["latest"])
            role = any((player_id and player_id == i) or (name and name == n) for i, n in confirmation[1])
        else:
            last = [row["starter"] for row in recent[:4] if isinstance(row.get("starter"), bool)]
            if len(last) >= 3 and max(sum(last), len(last) - sum(last)) >= 3:
                role = sum(last) >= 3
        role_rows = [row for row in recent if role is not None and row.get("starter") is role]
        templates = [_stats(row) for row in (role_rows if len(role_rows) >= 2 else recent)]
        baseline = model["means"]["minutes"]
        assumed = _clamp(.60 * mean(box_value(row, "minutes") for row in templates) + .40 * baseline,
                         max(1, baseline - 8), min(48, baseline + 8))
        roles[key] = {"minutes": assumed, "templates": templates, "games": len(recent), "role_games": len(role_rows),
                      "role": "starter" if role is True else "bench" if role is False else "mixed",
                      "position_group": _nba_role(model["latest"]),
                      "confirmed_at": stamp(confirmation[0]) if confirmation else None}
    return roles


def _nba_sample(rng, models, roles, sides, pace, scores, length, complete, expected_scores):
    rotation, templates = {}, {}
    vacancies = defaultdict(float)
    for key, role in roles.items():
        model = models[key]
        availability = _participation_factor(model, None, 0)
        group = role["position_group"]
        if availability < 1 and group:
            vacancies[sides[key], group] += (1 - availability) * role["minutes"] * length / 48
        if availability <= 0:
            continue
        template = rng.choice(role["templates"])
        early_exit = rng.random() < model["half_probability"]
        # Convert observed box minutes to today's game length, including overtime.
        rotation[key] = _nba_minutes(rng, template, role["minutes"], availability * (.47 if early_exit else 1), length)
        templates[key] = template, early_exit
    # Secondary players at the missing player's position receive a bounded
    # initial share. The remaining minutes still follow the team rotation cap.
    for (side, group), vacated in vacancies.items():
        options = [key for key, time in rotation.items() if sides[key] == side
                   and roles[key]["position_group"] == group and 0 < time < length]
        room = {key: min(6, length - rotation[key]) for key in options}
        total = fsum(room.values())
        if total:
            fill = min(1, .65 * vacated / total)
            for key, capacity in room.items():
                rotation[key] += capacity * fill
    minutes = _rotation_minutes(rotation, sides, complete, length)
    samples = {}
    for key, time in minutes.items():
        model = models[key]
        score_scale = _clamp(.62 + .38 * scores[sides[key]] / max(1, expected_scores[sides[key]]), .75, 1.30)
        template, early_exit = templates[key]
        # Thresholds share the same simulated opportunities and player box.
        stats = _nba_stats(rng, template, model["means"], pace, score_scale, time,
                           model["usage"], model["template_share"])
        samples[key] = (stats, time > 0, early_exit)
    _cap_scoring(rng, samples, sides, scores, {}, "NBA")
    return samples


def _nfl_opportunities(record, side):
    stats = team_stats(record, side)
    attempts = stat_value(stats, "passattempts", "passingattempts")
    carries = stat_value(stats, "rushingattempts", "rushingcarries")
    team_id = str((record.get(side) or {}).get("id") or "")
    players = {str(player["id"]): _stats(player) for player in record.get("players") or ()
               if team_id and str(player.get("team_id")) == team_id and player.get("id")
               and player.get("participated") is True}
    if attempts is None or carries is None:
        # Weekly NFLverse player boxes can supply counts where the team feed
        # records EPA-only play counts. Cross-check they include a real offense.
        if len(players) < 7 or not record.get("source_id"):
            return None
        attempts = sum(box_value(row, "pass_attempts") or 0 for row in players.values())
        carries = sum(box_value(row, "rushing_attempts") or 0 for row in players.values())
    targets = [box_value(player, "targets") for player in players.values()]
    target_count = sum(target for target in targets if target is not None and target > 0)
    if (not 10 <= attempts <= 70 or not 5 <= carries <= 60 or not 25 <= attempts + carries <= 100
            or not 0 < target_count <= attempts or target_count / attempts < .60):
        return None
    return attempts, target_count, carries


def _nfl_budgets(game, history, captured):
    games, seen = defaultdict(list), set()
    teams = _team_fields(game)
    for record in history:
        if not record.get("id") or str(record.get("sport", "NFL")).upper() != "NFL":
            continue
        if record.get("status") not in {"final", "completed"}:
            continue
        played = timestamp(record.get("start"))
        if not played or not timedelta(hours=5) <= captured - played <= timedelta(days=85):
            continue
        for field in ("observed_at", "final_at"):
            if record.get(field) and (timestamp(record[field]) is None or timestamp(record[field]) > captured):
                break
        else:
            for historical_side in ("away", "home"):
                side = _team_side((record.get(historical_side) or {}).get("id"), teams)
                key = (side, str(record["id"]))
                if side and key not in seen and (counts := _nfl_opportunities(record, historical_side)):
                    games[side].append((played, counts))
                    seen.add(key)
    return {side: [row[1] for row in sorted(rows, reverse=True)[:8]] for side, rows in games.items() if len(rows) >= 4}


def _allocate(rng, total, weights, expected_total):
    """Allocate all team opportunities and reserve a share for untracked players."""
    if not weights:
        return {}, total
    keys, shares = list(weights), list(weights.values())
    residual = max(0.0, expected_total - fsum(shares))
    distribution = shares + [residual]
    if not any(distribution):
        return dict.fromkeys(keys, 0), total
    draws = rng.choices(keys + [None], weights=distribution, k=total)
    allocated = dict.fromkeys(keys, 0)
    other = 0
    for key in draws:
        if key is None:
            other += 1
        else:
            allocated[key] += 1
    return allocated, other


def _rate(model, numerator, denominator, default, upper):
    means = model["means"]
    exposure = means.get(denominator)
    value = means.get(numerator)
    return _clamp(value / exposure, 0, upper) if value is not None and exposure else default


def _nfl_sample(rng, models, recent_usage, sides, pace, scores, budgets):
    samples = {}
    for side, history in budgets.items():
        players = {key: weight for key in recent_usage if sides[key] == side
                   and (weight := _participation_factor(models[key], None, 0)) > 0}
        if not players:
            continue
        historical_pass, historical_target, historical_rush = rng.choice(history)
        margin = scores[side] - scores["away" if side == "home" else "home"]
        passes = min(70, _poisson(rng, historical_pass * pace * _clamp(1 - .007 * margin, .8, 1.2)))
        runs = min(60, _poisson(rng, historical_rush * pace * _clamp(1 + .009 * margin, .8, 1.2)))
        passes = min(passes, 95 - runs)
        targets = _binomial(rng, passes, historical_target / historical_pass)
        assignments = []
        for index, (total, baseline) in enumerate(zip((passes, targets, runs),
                                                      (historical_pass, historical_target, historical_rush), strict=True)):
            weights = {key: recent_usage[key][index] * available for key, available in players.items()}
            assignments.append(_allocate(rng, total, weights, baseline))
        (throws, unknown_throws), (looks, unknown_targets), (carries, _) = assignments
        completions = {}
        catches = {key: _binomial(rng, looks[key], _rate(models[key], "receptions", "targets", .65, 1)) for key in players}
        team_completions = sum(catches.values()) + _binomial(rng, unknown_targets, .64)
        # Start with each pass attempt and remove the incomplete ones. Including
        # untracked passers keeps aggregate catches and completions consistent.
        slots = [key for key, count in throws.items() for _ in range(count)] + [None] * unknown_throws
        for key in rng.sample(slots, team_completions):
            completions[key] = completions.get(key, 0) + 1
        for key in players:
            model = models[key]
            completed = completions.get(key, 0)
            receiving = catches[key]
            stats = {"pass_attempts": throws[key], "pass_completions": completed, "targets": looks[key],
                     "rushing_attempts": carries[key], "receptions": receiving,
                     "passing_yards": _yards(rng, completed, _rate(model, "passing_yards", "pass_completions", 10, 26), 7),
                     "rushing_yards": _yards(rng, carries[key], _rate(model, "rushing_yards", "rushing_attempts", 4, 20), 5),
                     "receiving_yards": _yards(rng, receiving, _rate(model, "receiving_yards", "receptions", 10, 40), 9)}
            samples[key] = (stats, True, False)
    return samples


def _probability(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value) and 0 <= value <= 1


def _market_rows(markets, live_markets, captured, player_keys, sufficient, models, sport, *, independent=False):
    by_id = {str(market["id"]): market for market in live_markets}
    rows = []
    for market in markets:
        mid = str(market["id"])
        player = player_keys[mid]
        at = timestamp(market.get("quoted_at"))
        if player not in sufficient or not at or at > captured or captured - at > timedelta(minutes=10):
            continue
        side = next(iter((by_id.get(mid, {}).get("sides") or ())), None)
        required = ("face",) if independent else ("model", "face")
        if not side or not all(_probability(side.get(key)) for key in required):
            continue
        if (not _field_supported(models[player], market["family"]) or clears(0, market) is None
                or ((sport == "NFL" or independent) and _protected(market))):
            continue
        rows.append((mid, player, market, side, at))
    return rows


def forecast_prop_shadow(game, markets, conditions, history, captured, score_draws, live_markets, *, independent=False):
    """Record the conservative prop comparison or its unweighted decisive research member."""
    sport = game["sport"]
    start = timestamp(game.get("start"))
    captured = timestamp(captured)
    if sport not in {"NBA", "NFL"} or not start or not captured:
        return None
    cutoff = start - FREEZE_LEAD
    if not cutoff - MAX_CANDIDATE_AGE <= captured <= cutoff:
        return None
    families = set(NBA_STATS) | NBA_COMPONENTS.keys() if sport == "NBA" else NFL_FAMILIES
    markets = [market for market in markets if market.get("category") == "player_props"
               and market.get("family") in families and market.get("main") is not False]
    if not markets or not score_draws or not score_draws.get("away") or not score_draws.get("home"):
        return None
    weights = [1.] * len(score_draws["away"]) if independent else score_draws.get("weights")
    if not weights or len(weights) != len(score_draws["away"]) or len(weights) != len(score_draws["home"]):
        return None
    conditions = conditions or {}
    reports = [(_known(injury, captured), injury) for injury in conditions.get("injuries") or ()]
    verified = [report for _, report in sorted(((at, report) for at, report in reports if at is not None),
                                                key=lambda pair: pair[0], reverse=True)]
    conditions = {**conditions, "injuries": verified}
    player_history, _, _ = _history(game, history, sport, captured)
    teams = _team_fields(game)
    models, keys = _data_candidates(game, markets, player_history, teams, conditions, sport)
    sides = {key: model["side"] for key, model in models.items()}
    roles, usage, budgets = {}, {}, {}
    if sport == "NBA":
        roles = _nba_roles(game, models, conditions, teams, captured)
        complete = {side: sum(role["minutes"] for key, role in roles.items() if sides[key] == side) >= 195
                    and sum(sides[key] == side for key in roles) >= 7 for side in teams}
        sufficient = {key for key in roles if complete[sides[key]]}
    else:
        budgets = _nfl_budgets(game, history, captured)
        for key, model in models.items():
            recent = _recent_rows(model, teams, captured, 65)
            if len(recent) >= 3 and sides[key] in budgets:
                usage[key] = tuple(mean(box_value(_stats(player), stat) or 0 for player in recent) for stat in NFL_COUNTS)
        sufficient = {key for key, values in usage.items() if any(values)}
    tracked = _market_rows(markets, live_markets, captured, keys, sufficient, models, sport, independent=independent)
    if not tracked:
        return {"version": VERSION, "captured_at": stamp(captured), "markets_seen": len(markets), "markets": {}}
    rng = Random(int.from_bytes(blake2b(f"{VERSION}/{sport}/{game['id']}/{game['start']}".encode(), digest_size=8).digest(), "big"))
    pacings = score_draws.get("pace_factor") or [1.0] * len(weights)
    overtime = score_draws.get("overtime_periods") or [0] * len(weights)
    expected_scores = {side: mean(score_draws[side]) for side in ("away", "home")}
    results = {mid: [0.0, 0, 0] for mid, *_ in tracked}
    for draw in rng.choices(range(len(weights)), weights=weights, k=SAMPLES):
        pace = _clamp(number(pacings[draw]) or 1.0, .75, 1.28)
        scores = {side: score_draws[side][draw] for side in ("away", "home")}
        if sport == "NBA":
            length = 48 + 5 * overtime[draw]
            simulated = _nba_sample(rng, models, roles, sides, pace, scores, length, complete, expected_scores)
        else:
            simulated = _nfl_sample(rng, models, usage, sides, pace, scores, budgets)
        for mid, key, market, side, _ in tracked:
            stats, participated, early_exit = simulated.get(key, ({}, False, False))
            result = results[mid]
            if not participated:
                if not independent and _settles_fair(market):
                    result[0] += side["face"]
                    result[1] += 1
                continue
            value = box_value(stats, market["family"], for_grade=True)
            if value is not None:
                hit = clears(value, market)
                if early_exit and not hit and _protected(market):
                    result[0] += side["face"]
                else:
                    result[0] += float(hit if is_yes(side) else not hit)
                result[1] += 1
                result[2] += 1
    predictions = {}
    for mid, key, market, side, quoted_at in tracked:
        total, scored, appeared = results[mid]
        if appeared < SAMPLES // 4:
            continue
        raw = total / scored
        role = roles.get(key) or {}
        count = role.get("role_games", len(models[key]["rows"]))
        strength = min(.65, .25 + count / 30)
        if market["family"] == "pra":
            strength *= .72
        predictions[mid] = {"side": side["key"], "family": market["family"], "quoted_at": stamp(quoted_at),
                            "unshrunk": raw, "live": side.get("model"), "polymarket": side["face"],
                            "calibrated_midpoint": (side.get("forecasts") or {}).get("recalibrated"),
                            "role": role.get("role"), "lineup_confirmed_at": role.get("confirmed_at"),
                            "sample_games": role.get("games", len(models[key]["rows"])),
                            "team_volume_games": len(budgets.get(sides[key], ())), "played_draws": appeared}
        if not independent:
            midpoint_logit = calibration_logit(side["face"])
            predictions[mid]["challenger"] = logistic(midpoint_logit + strength * (calibration_logit(raw) - midpoint_logit))
    return {"version": VERSION, "captured_at": stamp(captured), "markets_seen": len(markets), "markets": predictions,
            "availability": sorted({stamp(_known(injury, captured)) for injury in verified})}


def _loss(p, outcome):
    p = _clamp(p, 1e-6, 1 - 1e-6)
    return -log(p if outcome else 1 - p)


def prop_shadow_scorecard(entries, *, field="prop_shadow", version=VERSION, families=None, binary_only=False,
                          baselines=BASELINES, live_forecast=None):
    """Aggregate paired outcomes by matchup so many props cannot inflate evidence."""
    cohorts, coverage = defaultdict(lambda: defaultdict(dict)), defaultdict(lambda: defaultdict(set))
    for frozen, rows in entries:
        game = frozen.get("game") or {}
        shadow = game.get(field) or {}
        if (frozen.get("status") != "FROZEN" or shadow.get("version") != version
                or not frozen.get("captured_at") or shadow.get("captured_at") != frozen["captured_at"]):
            continue
        game_id = str(game["id"])
        sport = game["sport"]
        for market in game.get("markets") or ():
            family = market.get("family")
            allowed = families if families is not None else (set(NBA_STATS) | NBA_COMPONENTS.keys()
                                                            if sport == "NBA" else NFL_FAMILIES)
            if market.get("category") == "player_props" and family in allowed:
                coverage[sport, family]["eligible"].add(game_id)
        for mid, prediction in shadow["markets"].items():
            coverage[sport, prediction["family"]]["forecast"].add(game_id)
        for row in rows:
            mid = str(row.get("market_id"))
            prediction = shadow["markets"].get(mid)
            if not prediction or not row.get("primary") or not row.get("settled_at"):
                continue
            recorded = row.get("forecasts") or {}
            live = row.get("model") if live_forecast is None else recorded.get(live_forecast)
            if live_forecast is not None and recorded.get("prop_version") != prediction.get("live_version"):
                continue
            if (instant(row["settled_at"]) <= instant(frozen["captured_at"])
                    or row["id"] != f"{game_id}:{mid}:{prediction['side']}"
                    or row.get("family") != prediction["family"] or live != prediction["live"]
                    or row.get("face") != prediction["polymarket"] or not _probability(row.get("payout"))):
                continue
            if binary_only and (row.get("grade") not in {"WIN", "LOSS"} or row["payout"] != int(row["grade"] == "WIN")):
                continue
            cohorts[sport, prediction["family"]][game_id][mid] = (prediction, row["payout"], row["grade"])
    results = []
    for (sport, family), counts in sorted(coverage.items()):
        grouped = cohorts[sport, family]
        comparison = {}
        for baseline in baselines:
            values, cash = [], []
            for markets in grouped.values():
                available = [(row, payout, grade) for row, payout, grade in markets.values() if _probability(row[baseline])]
                decisive = [(r, int(grade == "WIN")) for r, _, grade in available if grade in {"WIN", "LOSS"}]
                if decisive:
                    values.append((mean((r[baseline] - y) ** 2 - (r["challenger"] - y) ** 2 for r, y in decisive),
                                   mean(_loss(r[baseline], y) - _loss(r["challenger"], y) for r, y in decisive)))
                if available:
                    cash.append(mean((r[baseline] - payout) ** 2 - (r["challenger"] - payout) ** 2
                                     for r, payout, _ in available))
            brier = [item[0] for item in values]
            comparison[baseline] = {"games": len(brier), "brier_improvement": mean(brier) if brier else None,
                                    "lower_bound": mean(brier) - 1.677 * stdev(brier) / sqrt(len(brier)) if len(brier) >= 50 else None,
                                    "log_loss_improvement": mean(item[1] for item in values) if values else None,
                                    "cash_payout_mse_improvement": mean(cash) if cash else None}
        results.append({"sport": sport, "family": family, "version": version, "games": len(grouped),
                        "eligible_games": len(counts["eligible"]), "forecast_games": len(counts["forecast"]),
                        "settled_markets": sum(len(markets) for markets in grouped.values()), "versus": comparison})
    return results
