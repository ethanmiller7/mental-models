"""Score a fixed challenger on prospective, unchanged pregame receipts."""

from collections import defaultdict
from dataclasses import replace
from datetime import timedelta
import hashlib
from math import exp, log, sqrt
from statistics import mean, stdev

import numpy as np

from pipeline.ledger.journal import FREEZE_LEAD, MAX_CANDIDATE_AGE

from .joint_score import DRAWS, _basketball_scores, _build_joint_market_tilt, _football_scores
from .ratings import apply_rating_snapshot, identity, matchup_means, number, stat_value, team_stats, timestamp
from .scenarios import _player_box, _player_keys, known_as_of, sample_availability, weather_shift

VERSION = "recent-pace-availability-v1"
MIN_GAMES = 50
MIN_OUTCOMES = 5
ONE_SIDED_95_T49 = 1.677
GAME_FAMILIES = {"moneyline", "spread", "total"}


def _game_pace(game, football):
    values = []
    for side in ("away", "home"):
        stats = team_stats(game, side)
        if football:
            value = stat_value(stats, "drives", "offensivedrives")
            lower, upper = 4, 25
        else:
            lower, upper = 38, 140
            value = stat_value(stats, "possessions", "poss", "pace")
            if value is None or not lower <= value <= upper:
                components = (
                    stat_value(stats, "fieldgoalsattempted", "fga", "fieldgoalsmadefieldgoalsattempted"),
                    stat_value(stats, "offensiverebounds", "oreb", "or"),
                    stat_value(stats, "turnovers", "totalturnovers", "tov"),
                    stat_value(stats, "freethrowsattempted", "fta", "freethrowsmadefreethrowsattempted"),
                )
                if all(part is not None and part >= 0 for part in components):
                    fga, orb, tov, fta = components
                    value = fga - orb + tov + .44 * fta
        if value is None or not lower <= value <= upper:
            return None
        values.append(value)
    return mean(values)


def _recent_pace(game, history, cutoff, rules, baseline):
    team_ids = {identity(game[side]) for side in ("away", "home")}
    samples = defaultdict(dict)
    for record in history:
        participants = team_ids.intersection(identity(record.get(side)) for side in ("away", "home"))
        if not participants or str(record.get("id")) == str(game["id"]):
            continue
        if record.get("status") not in {"final", "completed", "FINAL", "COMPLETED"} or not record.get("id"):
            continue
        try:
            start = timestamp(record.get("start"))
            ready = (timestamp(record["final_at"]) if record.get("final_at")
                     else start + timedelta(hours=rules.final_buffer_hours))
            observed = timestamp(record["observed_at"]) if record.get("observed_at") else ready
        except (ValueError, TypeError, OverflowError):
            continue
        if not start < ready <= cutoff or observed > cutoff or cutoff - start > timedelta(days=120):
            continue
        pace = _game_pace(record, rules.football)
        if pace is None:
            continue
        key = str(record["id"])
        for team in participants:
            stored = samples[team].get(key)
            if stored is None or (observed, ready) > stored[1:3]:
                samples[team][key] = (start, observed, ready, pace)
    if any(len(samples[team]) < 4 for team in team_ids):
        return baseline
    recent = [mean(row[3] for row in sorted(samples[team].values(), reverse=True)[:8])
              for team in sorted(team_ids)]
    # Keep the first candidate conservative when recent tempo differs from
    # a longer model history or a known college efficiency snapshot.
    proposed = float(np.clip((mean(recent) - baseline) * .35, -.04 * baseline, .04 * baseline))
    return baseline + proposed if abs(proposed) >= .05 else baseline


def _recent_availability(game, conditions, cutoff, ratings):
    team_ids = {identity(game[side]) for side in ("away", "home")}
    by_team = defaultdict(list)
    for report in conditions.get("injuries") or ():
        team = identity(report.get("team_id") or report.get("team"))
        observed = report.get("observed_at") or report.get("published_at") or report.get("reported_at")
        if (team in team_ids and report.get("source") and observed and known_as_of(report, cutoff)
                and _player_keys(report)):
            by_team[team].append(_player_keys(report))
    if not by_team:
        return ratings

    eligible = defaultdict(set)
    recent = []
    for record, weight, index in ratings.player_matches:
        age = (cutoff - timestamp(record["start"])).total_seconds() / 86400
        if not 0 <= age <= 60:
            continue
        matched_teams = set()
        for side in ("home", "away"):
            team = identity(record[side])
            if team not in by_team:
                continue
            boxes = _player_box(record, side) or ()
            if any(
                player.get("participated") is True and any(keys.intersection(_player_keys(player)) for keys in by_team[team])
                for player in boxes
            ):
                eligible[team].add(str(record["id"]))
                matched_teams.add(team)
        if matched_teams:
            recent.append((index, age, matched_teams))

    # Verified recent appearances inform the role. Missing personnel entries
    # and dates with no matched player never receive extra weight.
    established = {team for team, games in eligible.items() if len(games) >= 4}
    inflation = {index: 1 + .65 * exp(-age / 28) for index, age, teams in recent if teams & established}
    return replace(ratings, player_matches=[(record, weight * inflation.get(index, 1), index)
                                            for record, weight, index in ratings.player_matches]) if inflation else ratings


def _probability(value):
    return isinstance(value, (float, int)) and not isinstance(value, bool) and 0 <= value <= 1


def forecast_shadow(game, markets, conditions, history, calibration, captured, ratings, live_forecast):
    """Build one same-input, same-quote game-line challenger near the cutoff."""
    if ratings is None or not live_forecast:
        return None
    captured = timestamp(captured)
    cutoff = timestamp(game["start"]) - FREEZE_LEAD
    if not cutoff - MAX_CANDIDATE_AGE <= captured <= cutoff:
        return None
    markets = [market for market in markets if market.get("main") is not False and market.get("family") in GAME_FAMILIES]
    if not markets:
        return None
    conditions = conditions or {}
    means, pace = matchup_means(game, ratings)
    means, pace, _ = apply_rating_snapshot(game, ratings, means, pace, conditions.get("ratings"), captured)
    adjusted_pace = _recent_pace(game, history, captured, ratings.rules, pace)
    availability = _recent_availability(game, conditions, captured, ratings)
    if adjusted_pace == pace and availability is ratings:
        return None

    # Use the live model's seed, simulation, settlement and Polymarket tilt,
    # without producing a duplicate player forecast or chart payload.
    seed = hashlib.sha256(f"{ratings.sport}/{game['id']}/{game['start']}/joint-v1".encode()).digest()
    rng = np.random.default_rng(int.from_bytes(seed[:8], "little"))
    injury, _, _ = sample_availability(game, conditions, availability, rng, DRAWS, as_of=captured)
    weather, _ = weather_shift(game, conditions, ratings, rng, DRAWS, as_of=captured)
    simulate = _football_scores if ratings.rules.football else _basketball_scores
    away, home, _, regulation, _ = simulate(rng, means * (adjusted_pace / pace), injury + weather,
                                             adjusted_pace, ratings, game)
    _, probabilities = _build_joint_market_tilt(markets, away, home, regulation, ratings.sport, calibration or {})
    rows = {}
    for market in markets:
        market_id = str(market.get("id"))
        sides = sorted(market.get("sides") or [], key=lambda side: not bool(side.get("long")))
        if not sides:
            continue
        side = sides[0]["key"]
        candidate = probabilities.get(market_id, {}).get(side, {}).get("blend")
        live = live_forecast.get("markets", {}).get(market_id, {}).get(side, {}).get("blend")
        quote = sides[0].get("face")
        if all(_probability(value) for value in (candidate, live, quote)):
            rows[market_id] = {"side": side, "family": market["family"], "challenger": candidate,
                               "live": live, "polymarket": quote}
    if not rows:
        return None
    return {"version": VERSION, "pace": adjusted_pace != pace, "availability": availability is not ratings,
            "markets": rows}


def _loss(probability, outcome):
    return -log(max(1e-12, min(1 - 1e-12, probability if outcome else 1 - probability)))


def _paired(games):
    output = {}
    for baseline in ("live", "polymarket"):
        brier, log_loss = zip(*[((row[baseline] - actual) ** 2 - (row["challenger"] - actual) ** 2,
                                _loss(row[baseline], actual) - _loss(row["challenger"], actual))
                               for _, row, actual, _ in games])
        improvement = mean(brier)
        output[baseline] = {"brier_improvement": improvement,
                            "lower_bound": (improvement - ONE_SIDED_95_T49 * stdev(brier) / sqrt(len(games)))
                            if len(games) >= MIN_GAMES else None,
                            "log_loss_improvement": mean(log_loss)}
    return output


def shadow_scorecard(entries):
    """Compare frozen forecasts on identical settled, one-side games only."""
    groups = defaultdict(dict)
    for frozen, grade_rows in entries:
        shadow = frozen.get("game", {}).get("shadow") or {}
        captured = frozen.get("captured_at")
        if frozen.get("status") != "FROZEN" or not captured or shadow.get("version") != VERSION:
            continue
        for row in grade_rows:
            if not row.get("primary") or row.get("grade") not in {"WIN", "LOSS"} or not row.get("settled_at"):
                continue
            predictions = shadow.get("markets", {}).get(str(row.get("market_id"))) or {}
            family = row.get("family")
            if family not in GAME_FAMILIES or predictions.get("family") != family:
                continue
            settled = timestamp(row["settled_at"])
            if (row.get("id") != f"{row['game_id']}:{row['market_id']}:{predictions.get('side')}"
                    or settled <= timestamp(captured)
                    or row.get("model") != predictions.get("live") or row.get("face") != predictions.get("polymarket")
                    or not all(_probability(predictions.get(p)) for p in ("challenger", "live", "polymarket"))):
                continue
            key = row["sport"], family
            groups[key].setdefault(str(row["game_id"]), (settled, predictions, int(row["grade"] == "WIN"), shadow))

    records = []
    for (sport, family), matchups in sorted(groups.items()):
        ordered = [sample for _, sample in sorted(matchups.items(), key=lambda entry: (entry[1][0], entry[0]))]
        size = len(ordered)
        metrics = {name: {"brier": mean((row[name] - actual) ** 2 for _, row, actual, _ in ordered),
                          "log_loss": mean(_loss(row[name], actual) for _, row, actual, _ in ordered)}
                   for name in ("challenger", "live", "polymarket")}
        # One predeclared gate on the first 50 prospectively matched games.
        # Later games are reported but do not create repeated promotion tests.
        cohort = ordered[:MIN_GAMES]
        wins = sum(actual for _, _, actual, _ in cohort)
        comparison = _paired(cohort)
        status = "collecting"
        if size >= MIN_GAMES:
            passed = (min(wins, MIN_GAMES - wins) >= MIN_OUTCOMES and all(
                item["lower_bound"] > 1e-10 and item["log_loss_improvement"] > 0 for item in comparison.values()))
            status = "outperformed" if passed else "insufficient_evidence"
        records.append({"sport": sport, "family": family, "version": VERSION, "games": size,
                        "pace_games": sum(item.get("pace") is True for _, _, _, item in ordered),
                        "availability_games": sum(item.get("availability") is True for _, _, _, item in ordered),
                        "min_games": MIN_GAMES, "gate_games": len(cohort), "status": status,
                        "metrics": metrics, "versus": comparison})
    return records
