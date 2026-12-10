"""Evaluate pregame forecast variants on immutable, matched receipts."""

from collections import defaultdict
from dataclasses import replace
from datetime import timedelta
import hashlib
from math import exp, log, sqrt
from statistics import mean, stdev

import numpy as np

from pipeline.common import stamp
from pipeline.ledger.journal import FREEZE_LEAD, MAX_CANDIDATE_AGE

from .joint_score import DRAWS, _basketball_scores, _build_joint_market_tilt, _football_scores
from .ratings import apply_rating_snapshot, identity, matchup_means, number, stat_value, team_stats, timestamp
from .research_inputs import sport_inputs
from .scenarios import _player_box, _player_keys, known_as_of, sample_availability, weather_shift

VERSION = "recent-pace-availability-v1"
EXPERIMENT_VERSION = "pregame-input-variants-v2"
ENSEMBLE_VERSION = "quote-blind-game-lines-v1"
MIN_GAMES = 50
MIN_OUTCOMES = 5
ONE_SIDED_95_T49 = 1.677
GAME_FAMILIES = {"moneyline", "spread", "total"}
INPUT_VARIANTS = ("pace", "availability", "both")
SPORT_STUDIES = {
    "NBA": {"rotation_roles": GAME_FAMILIES},
    "NFL": {"qb_replacement": GAME_FAMILIES, "wind_roof_totals": {"total"}},
    "CFB": {"qb_replacement": GAME_FAMILIES, "wind_roof_totals": {"total"}},
    "CBB": {"opponent_adjusted_pace": GAME_FAMILIES, "matchup_shot_mix": GAME_FAMILIES},
    "WCBB": {"opponent_adjusted_pace": GAME_FAMILIES, "matchup_shot_mix": GAME_FAMILIES},
}
EXPERIMENT_BASELINES = ("live", "polymarket", "calibrated_market", "independent_base")
RESIDUAL_WEIGHT = .10
# Fixed v1 weights for the whole joint score distribution. Use at most one
# variant from each group and give any unused weight back to the base member.
ENSEMBLE_MEMBER_WEIGHT = .15
ENSEMBLE_GROUPS = (("opponent_adjusted_pace", "pace"),
                   ("matchup_shot_mix", "rotation_roles", "qb_replacement", "availability"))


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


def _simulation(game, conditions, captured, ratings, means, pace, seed):
    rng = np.random.default_rng(seed)
    injury_rng = np.random.default_rng(seed ^ 0xCA11) if ratings.sport in {"CFB", "CBB", "WCBB"} else rng
    injury, _, _ = sample_availability(game, conditions, ratings, injury_rng, DRAWS, as_of=captured)
    weather, _ = weather_shift(game, conditions, ratings, rng, DRAWS, as_of=captured)
    simulate = _football_scores if ratings.rules.football else _basketball_scores
    away, home, _, regulation, _ = simulate(rng, means, injury + weather, pace, ratings, game)
    return away, home, regulation


def _line_ensemble(sport, captured, variants, base_evidence, pace, adjusted_pace):
    weights = {"independent_base": 1.}
    evidence = {"independent_base": base_evidence}
    for group in ENSEMBLE_GROUPS:
        selected = next((name for name in group if name in variants
                         and set(variants[name].get("families", GAME_FAMILIES)) == GAME_FAMILIES), None)
        if selected is None:
            continue
        weights[selected] = ENSEMBLE_MEMBER_WEIGHT
        evidence[selected] = variants[selected].get("evidence", {})
        if selected == "pace":
            evidence[selected] = {"baseline_pace": float(pace), "adjusted_pace": float(adjusted_pace)}
        elif selected == "availability":
            evidence[selected] = {"verified_recent_roles": True}
    weights["independent_base"] -= ENSEMBLE_MEMBER_WEIGHT * (len(weights) - 1)
    return {"version": ENSEMBLE_VERSION, "captured_at": stamp(captured), "sport": sport,
            "status": "ensemble" if len(weights) > 1 else "baseline_only",
            "weights": weights, "evidence": evidence, "markets": {}}


def _ensemble_market(ensemble, market, sides, live_sides, variants):
    market_id = str(market.get("id"))
    side_candidates = {}
    for side in sides:
        key = side["key"]
        live = live_sides.get(key, {})
        baseline = {"live": live.get("blend"), "polymarket": side.get("face"),
                    "independent_base": live.get("independent")}
        if not all(_probability(value) for value in baseline.values()):
            continue
        # The independent settlements come from uniform score draws. The
        # market tilt provides separate live and research forecasts only.
        members = {"independent_base": baseline["independent_base"], **{
            name: variants[name].get(market_id, {}).get(key, {}).get("independent")
            for name in ensemble["weights"] if name != "independent_base"
        }}
        candidate = None
        if ensemble["status"] == "ensemble" and all(_probability(value) for value in members.values()):
            candidate = sum(ensemble["weights"][name] * value for name, value in members.items())
        side_candidates[key] = {"candidate": candidate, **baseline}
    primary = sides[0]["key"]
    if primary not in side_candidates:
        return None
    return {"family": market["family"], "side": primary, "quoted_at": market.get("quoted_at"),
            **side_candidates[primary], "side_candidates": side_candidates}


def forecast_shadow(game, markets, conditions, history, calibration, captured, ratings, live_forecast,
                    *, record_ensemble=True):
    """Freeze separate changes and the original joint challenger at the same quote."""
    if ratings is None or not live_forecast:
        return None
    captured = timestamp(captured)
    cutoff = timestamp(game["start"]) - FREEZE_LEAD
    if not cutoff - MAX_CANDIDATE_AGE <= captured <= cutoff:
        return None
    markets = [market for market in markets if market.get("main") is not False and market.get("family") in GAME_FAMILIES]
    conditions = conditions or {}
    means, pace = matchup_means(game, ratings)
    means, pace, _ = apply_rating_snapshot(game, ratings, means, pace, conditions.get("ratings"), captured)
    adjusted_pace = _recent_pace(game, history, captured, ratings.rules, pace)
    availability = _recent_availability(game, conditions, captured, ratings)
    pace_changed = adjusted_pace != pace
    available_changed = availability is not ratings
    variant_inputs = {}
    if pace_changed:
        variant_inputs["pace"] = {"means": means * (adjusted_pace / pace), "pace": adjusted_pace}
    if available_changed:
        variant_inputs["availability"] = {"ratings": availability}
    if pace_changed and available_changed:
        variant_inputs["both"] = {**variant_inputs.get("pace", {}), **variant_inputs.get("availability", {})}
    legacy_variant = next((name for name in ("both", "pace", "availability") if name in variant_inputs), None)
    variant_inputs.update(sport_inputs(game, conditions, history, captured, ratings, means, pace))

    experiment = {"version": EXPERIMENT_VERSION, "captured_at": stamp(captured), "sport": ratings.sport,
                  "triggers": {name: sorted(inputs.get("families", GAME_FAMILIES))
                               for name, inputs in sorted(variant_inputs.items())},
                  "evidence": {name: inputs["evidence"] for name, inputs in variant_inputs.items() if "evidence" in inputs},
                  "markets": {}}
    legacy = {"version": VERSION, "pace": pace_changed, "availability": available_changed,
              "markets": {}, "experiment": experiment}
    if record_ensemble:
        training = live_forecast.get("training", {})
        base_evidence = {key: training[key] for key in ("games", "pace_games", "teams", "efficiency_rating") if key in training}
        ensemble = _line_ensemble(ratings.sport, captured, variant_inputs, base_evidence, pace, adjusted_pace)
        legacy["ensemble"] = ensemble
    if not markets:
        return legacy

    hashed = hashlib.sha256(f"{ratings.sport}/{game['id']}/{game['start']}/joint-v1".encode()).digest()
    seed = int.from_bytes(hashed[:8], "little")
    variants = {}
    probabilities = {}
    residual_parameters = {family: {"beta": RESIDUAL_WEIGHT} for family in GAME_FAMILIES}
    for name, inputs in variant_inputs.items():
        draws = _simulation(game, inputs.get("conditions", conditions), captured, inputs.get("ratings", ratings),
                            inputs.get("means", means), inputs.get("pace", pace), seed)
        _, predicted = _build_joint_market_tilt(markets, *draws, ratings.sport, residual_parameters)
        variants[name] = predicted
        if name == legacy_variant:
            _, probabilities = _build_joint_market_tilt(markets, *draws, ratings.sport, calibration or {})

    for market in markets:
        market_id = str(market.get("id"))
        sides = sorted(market.get("sides") or [], key=lambda side: not bool(side.get("long")))
        if not sides:
            continue
        side = sides[0]["key"]
        live_sides = live_forecast.get("markets", {}).get(market_id, {})
        live = live_sides.get(side, {})
        quote = sides[0].get("face")
        if not _probability(live.get("blend")) or not _probability(quote):
            continue
        primary = {"side": side, "family": market["family"]}
        baselines = {"live": live["blend"], "polymarket": quote, "calibrated_market": live.get("recalibrated"),
                     "independent_base": live.get("independent")}
        row = {**primary, "baselines": baselines, "variants": {}}
        for name, predicted in variants.items():
            if market["family"] not in variant_inputs[name].get("families", GAME_FAMILIES):
                continue
            values = predicted.get(market_id, {}).get(side, {})
            scores = {"independent": values.get("independent"), "market_residual": values.get("blend")}
            if all(_probability(value) for value in scores.values()):
                row["variants"][name] = scores
        experiment["markets"][market_id] = row
        if record_ensemble and (estimate := _ensemble_market(ensemble, market, sides, live_sides, variants)):
            legacy["ensemble"]["markets"][market_id] = estimate
        candidate = probabilities.get(market_id, {}).get(side, {}).get("blend")
        if _probability(candidate):
            legacy["markets"][market_id] = {**primary, "challenger": candidate,
                                             "live": live["blend"], "polymarket": quote}
    return legacy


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


def _verification(row, prediction, captured):
    """Return a decisive outcome and exchange cash, each on the exact frozen side."""
    baselines = prediction["baselines"]
    if (not row or not row.get("settled_at") or timestamp(row["settled_at"]) <= timestamp(captured)
            or row.get("face") != baselines["polymarket"] or row.get("model") != baselines["live"]
            or row.get("family") != prediction["family"]):
        return None, None, None
    grade = row.get("grade")
    outcome = int(grade == "WIN") if grade in {"WIN", "LOSS"} else None
    payout = row.get("payout")
    cash = payout if grade in {"WIN", "LOSS", "PUSH", "VOID", "SPLIT"} and _probability(payout) else None
    return timestamp(row["settled_at"]), outcome, cash


def _experiment_metrics(confirmed):
    decisive = sorted((game_id for game_id, case in confirmed.items() if case[2] is not None),
                      key=lambda game_id: (confirmed[game_id][0], game_id))
    decisive = [confirmed[game_id] for game_id in decisive]
    payouts = [case for case in confirmed.values() if case[3] is not None]
    metrics = {
        name: {"brier": mean((values[name] - outcome) ** 2 for _, values, outcome, _ in decisive) if decisive else None,
               "log_loss": mean(_loss(values[name], outcome) for _, values, outcome, _ in decisive) if decisive else None,
               "cash_mse": mean((values[name] - payout) ** 2 for _, values, _, payout in payouts) if payouts else None}
        for name in (*EXPERIMENT_BASELINES, "independent", "market_residual")
    }
    # Each paired comparison uses the same first 50 settled games. The summary
    # reports all observations separately and never changes the live model.
    cohort = decisive[:MIN_GAMES]
    versus = {}
    if len(cohort) == MIN_GAMES:
        for name in ("live", "polymarket", "calibrated_market"):
            gaps = [(values[name] - outcome) ** 2 - (values["market_residual"] - outcome) ** 2
                    for _, values, outcome, _ in cohort]
            versus[name] = {"brier_improvement": mean(gaps),
                            "lower_bound": mean(gaps) - ONE_SIDED_95_T49 * stdev(gaps) / sqrt(MIN_GAMES),
                            "log_loss_improvement": mean(_loss(values[name], outcome) - _loss(values["market_residual"], outcome)
                                                         for _, values, outcome, _ in cohort)}
    return {"games": len(decisive), "cash_games": len(payouts), "gate_games": len(cohort), "metrics": metrics,
            "versus": versus}


def shadow_experiments(entries):
    """Publish per-variant coverage and scores on one exact main contract per game."""
    eligible = defaultdict(set)
    quoted = defaultdict(set)
    triggered = defaultdict(set)
    samples = defaultdict(dict)
    for frozen, grade_rows in entries:
        captured = frozen.get("captured_at")
        experiment = ((frozen.get("game") or {}).get("shadow") or {}).get("experiment") or {}
        if (frozen.get("status") != "FROZEN" or not captured or experiment.get("version") != EXPERIMENT_VERSION
                or experiment.get("captured_at") != captured or experiment.get("sport") != frozen.get("sport")):
            continue
        sport, game_id = frozen["sport"], str(frozen["game_id"])
        eligible[sport].add(game_id)
        for variant, families in experiment["triggers"].items():
            for family in families:
                triggered[sport, family, variant].add(game_id)
        grades = {row["id"]: row for row in grade_rows if row.get("primary")}
        for market_id, prediction in sorted(experiment["markets"].items()):
            family = prediction["family"]
            if family not in GAME_FAMILIES:
                continue
            quoted[sport, family].add(game_id)
            row = grades.get(f"{game_id}:{market_id}:{prediction['side']}")
            observed, actual, cash = _verification(row, prediction, captured)
            for variant, values in prediction["variants"].items():
                forecasts = {**prediction["baselines"], **values}
                if not all(_probability(forecasts.get(name)) for name in (*EXPERIMENT_BASELINES, "independent", "market_residual")):
                    continue
                samples[sport, family, variant].setdefault(game_id, (observed, forecasts, actual, cash))

    results = []
    for sport, games in sorted(eligible.items()):
        for family in sorted(GAME_FAMILIES):
            applicable = SPORT_STUDIES.get(sport, {})
            names = set(INPUT_VARIANTS) | {name for name, families in applicable.items() if family in families}
            names.update(key[2] for key in triggered if key[:2] == (sport, family))
            variants = {}
            for variant in sorted(names):
                key = sport, family, variant
                observed = samples.get(key, {})
                variants[variant] = {"triggered_games": len(triggered.get(key, ())), "forecast_games": len(observed),
                                     **_experiment_metrics(observed)}
            results.append({"sport": sport, "family": family, "version": EXPERIMENT_VERSION,
                            "eligible_games": len(games), "quoted_games": len(quoted[sport, family]),
                            "residual_weight": RESIDUAL_WEIGHT, "variants": variants})
    return results
