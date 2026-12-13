"""An exact-contract market-flow challenger with a rolling, game-weighted fit."""

from collections import defaultdict
from datetime import timedelta
from math import isclose, isfinite
from statistics import mean

from pipeline.common import SPORTS, stamp
from pipeline.ledger.journal import FREEZE_LEAD, MAX_CANDIDATE_AGE
from pipeline.ledger.large_gaps import QUOTE_MAX_AGE, _probabilities, _settlement, _time
from pipeline.ledger.market_signals import LOOKBACK, MIN_PRICE_INTERVAL, _contract, _timeline, matches_verified_final
from pipeline.ledger.observations import OBSERVATION_VERSION
from pipeline.ledger.rebuild_learning import _losses, _markets, _passes_replay, _summary
from pipeline.ledger.settlement import _game_outcome
from pipeline.ledger.independent_trials import PROP_STAT_SOURCES

VERSION = "market-flow-v1"
MIN_TRAINING_GAMES = 20
MIN_TEST_GAMES = 50
TRAINING_WINDOW = 250
MAX_ADJUSTMENT = .03
MOVE_SCALE = .10
RIDGE = .5
FEATURES = ("move", "size")
ZERO = dict.fromkeys(FEATURES, 0.)
META = ("category", "family", "slug", "line")


def _number(value, lo, hi):
    return type(value) in (int, float) and isfinite(value) and lo <= value <= hi


def _clip(value, cap):
    return max(-cap, min(cap, value))


def _adjust(base, features, weights):
    correction = sum((features.get(name) or 0.) * weights[name] for name in FEATURES)
    return max(0., min(1., base + _clip(correction, MAX_ADJUSTMENT)))


def _weights(fit, captured):
    if not isinstance(fit, dict):
        return None
    known = _time(fit.get("trained_through"))
    games, weights = fit.get("games"), fit.get("weights")
    if (known is None or known >= captured or type(games) is not int or not MIN_TRAINING_GAMES <= games <= TRAINING_WINDOW
            or not isinstance(weights, dict) or weights.keys() != ZERO.keys()
            or not all(_number(value, -MAX_ADJUSTMENT, MAX_ADJUSTMENT) for value in weights.values())):
        return None
    return weights


def _in_window(game, capture, start):
    actual = _time(game.get("actual_start"))
    cutoff = min(start, actual or start) - FREEZE_LEAD
    return cutoff - MAX_CANDIDATE_AGE <= capture <= cutoff


def _records(game, observations, capture, start):
    for row in observations:
        if (row.get("version") != OBSERVATION_VERSION or row.get("sport") != game["sport"]
                or str(row.get("game_id")) != str(game["id"]) or _time(row.get("scheduled_start")) != start):
            continue
        observed, kind = _time(row.get("observed_at")), row.get("kind")
        if observed and capture - LOOKBACK <= observed <= capture and kind in {"event", "book", "news"}:
            yield observed, kind, row.get("book" if kind == "book" else "markets") or {}


def _features(records, contract, primary, capture):
    available = _timeline(records, contract)
    if not available or available[-1].quoted < capture - QUOTE_MAX_AGE:
        return None
    newest = available[-1]
    direction = 1 if contract[4]["long"] == primary else -1
    previous = next((point for point in available if point.observed <= newest.quoted - MIN_PRICE_INTERVAL), None)
    book = next((point for point in reversed(available)
                 if point.sizes is not None and point.quoted >= capture - QUOTE_MAX_AGE), None)
    signals = {}
    if previous is not None:
        shift = direction * float(newest.midpoint - previous.midpoint)
        signals["move"] = {"value": _clip(shift / MOVE_SCALE, 1.), "observed_at": newest.observed.isoformat(),
                           "prior_observed_at": previous.observed.isoformat()}
    if book is not None:
        bids, asks = book.sizes
        signals["size"] = {"value": direction * float((bids - asks) / (bids + asks)),
                           "observed_at": book.observed.isoformat()}
    return signals or None


def _baseline(market, sides, primary, capture):
    quote_at = _time(market.get("quoted_at"))
    if (quote_at is None or not timedelta() <= capture - quote_at <= QUOTE_MAX_AGE
            or (market.get("quote") or {}).get("status") != "two_sided" or not _probabilities(sides, "face")):
        return None
    return {"live": sides[primary]["model"], "polymarket": sides[primary]["face"]}


def flow_forecast(game, observations, fit, captured):
    """Capture observed quote movement and displayed size as of a pregame forecast.

    Missing or insufficient fit history yields a zero adjustment and still
    records available inputs for later training. The official model is untouched.
    """
    capture, start = _time(captured), _time(game.get("start"))
    if (capture is None or start is None or game.get("sport") not in SPORTS or not game.get("id")
            or not _in_window(game, capture, start)):
        return None
    records = list(_records(game, observations, capture, start))
    if not records:
        return None
    groups = (fit.get("sports", {}).get(game["sport"], {}).get("groups", ())
              if fit and fit.get("version") == VERSION else ())
    fitted = {(group["category"], group["family"], group["revision"]): group["latest_fit"] for group in groups}
    receipts = {}
    for market, primary, sides, _, revision in _markets(game):
        baseline, contract = _baseline(market, sides, primary, capture), _contract(market)
        if baseline is None or contract is None:
            continue
        signals = _features(records, contract, primary, capture)
        if not signals:
            continue
        fit = fitted.get((market["category"], market["family"], revision))
        weights = _weights(fit, capture)
        values = {name: signal["value"] for name, signal in signals.items()}
        receipts[contract[0]] = {**{key: market.get(key) for key in META}, **baseline, "side": primary,
                                 "long_side": contract[4]["long"], "revision": revision, "signals": signals,
                                 "fit": fit if weights is not None else None,
                                 "candidate": _adjust(baseline["live"], values, weights or ZERO)}
    if receipts:
        return {"version": VERSION, "captured_at": stamp(capture), "observation_cutoff": capture.isoformat(),
                "scheduled_start": stamp(start), "game_id": str(game["id"]), "sport": game["sport"],
                "team_ids": {side: str((game.get(side) or {}).get("id") or "") for side in ("away", "home")},
                "markets": receipts}
    return None


def archived_flow_entry(frozen, grades, final, observations):
    """Rebuild training inputs from genuine observations preceding an older freeze."""
    game = frozen.get("game") or {}
    start = _time(frozen.get("scheduled_start"))
    if (frozen.get("status") != "FROZEN" or start is None or game.get("flow_candidate") is not None
            or game.get("flow_receipt_version") == VERSION or not matches_verified_final(game, grades, final, start)):
        return None
    receipt = flow_forecast(game, observations, {}, frozen.get("captured_at"))
    if receipt is not None:
        return {**frozen, "game": {**game, "flow_candidate": receipt}}, grades, final
    return None


def _signal_values(signals, capture):
    if not isinstance(signals, dict) or not signals or not signals.keys() <= ZERO.keys():
        return None
    output = {}
    for name, row in signals.items():
        observed = _time(row.get("observed_at"))
        if (observed is None or not capture - QUOTE_MAX_AGE <= observed <= capture
                or not _number(row.get("value"), -1., 1.)):
            return None
        if name == "move":
            prior = _time(row.get("prior_observed_at"))
            if prior is None or not capture - LOOKBACK <= prior <= observed - MIN_PRICE_INTERVAL:
                return None
        output[name] = row["value"]
    return output


def _accept(saved, market, primary, sides, revision, capture):
    if not isinstance(saved, dict) or saved.get("side") != primary or saved.get("revision") != revision:
        return None
    baseline, contract = _baseline(market, sides, primary, capture), _contract(market)
    if (baseline is None or contract is None or saved.get("long_side") != contract[4]["long"]
            or any(saved.get(key) != market.get(key) for key in META)
            or any(saved.get(key) != probability for key, probability in baseline.items())):
        return None
    values, fit = _signal_values(saved.get("signals"), capture), saved.get("fit")
    weights = _weights(fit, capture)
    candidate = saved.get("candidate")
    if (values is None or (fit is not None and weights is None) or not _number(candidate, 0., 1.)
            or not isclose(candidate, _adjust(baseline["live"], values, weights or ZERO), rel_tol=0, abs_tol=1e-12)):
        return None
    return {**baseline, "candidate": candidate, "features": values, "trained": weights is not None}


def _settled(game, market, primary, sides, grades, final, start, observed):
    if not matches_verified_final(game, grades, final, start):
        return None
    prop = market["category"] == "player_props"
    status, settled, outcome = _settlement(grades, str(market["id"]), set(sides), primary, start,
                                            official_stat_sources=PROP_STAT_SOURCES if prop else ())
    if status != "settled":
        return None
    if not prop:
        _, expected, _ = _game_outcome(final, market)
        if expected is None or expected[primary] != outcome:
            return None
    known = max(_time(settled), _time(final["observed_at"]))
    return (known, outcome) if observed is None or known <= observed else None


def _frozen_entries(frozen, grades, final, *, observed):
    game = frozen.get("game") or {}
    receipt = game.get("flow_candidate") or {}
    scheduled, frozen_capture, cutoff = (_time(frozen.get(key)) for key in ("scheduled_start", "captured_at", "cutoff"))
    capture = _time(receipt.get("observation_cutoff"))
    identifier = str(frozen.get("game_id") or "")
    sport = frozen.get("sport")
    team_ids = {side: str((game.get(side) or {}).get("id") or "") for side in ("away", "home")}
    if (frozen.get("status") != "FROZEN" or receipt.get("version") != VERSION
            or sport not in SPORTS or game.get("sport") != sport or receipt.get("sport") != sport
            or not identifier or str(game.get("id")) != identifier or receipt.get("game_id") != identifier
            or not all(team_ids.values()) or receipt.get("team_ids") != team_ids
            or capture is None or scheduled is None or frozen_capture is None or cutoff is None
            or _time(game.get("start")) != scheduled or _time(receipt.get("scheduled_start")) != scheduled
            or _time(receipt.get("captured_at")) != frozen_capture or _time(stamp(capture)) != frozen_capture
            or cutoff > scheduled - FREEZE_LEAD or not cutoff - MAX_CANDIDATE_AGE <= capture <= cutoff
            or not _in_window(game, capture, scheduled) or (observed is not None and capture > observed)):
        return
    markets = receipt.get("markets") or {}
    for market, primary, sides, _, revision in _markets(game):
        market_id = str(market["id"])
        if (row := _accept(markets.get(market_id), market, primary, sides, revision, capture)) is not None:
            known = _settled(game, market, primary, sides, grades, final, scheduled, observed)
            group = sport, market["category"], market["family"], revision
            yield group, identifier, market_id, row, known


def _fit(games):
    # Each game contributes equally regardless of sampled prop count. Shrink the
    # regression coefficients towards zero and keep the base model as the offset.
    rows = [(known, rows, archived) for known, _, rows, archived in games
            if any(any(row["features"].values()) for row, _ in rows)]
    rows = rows[-TRAINING_WINDOW:]
    archive_count = sum(archived for _, _, archived in rows)
    if len(rows) < MIN_TRAINING_GAMES or len({outcome for _, group, _ in rows for _, outcome in group}) < 2:
        return len(rows), archive_count, None
    mm, ss, ms, ym, ys = (0.,) * 5
    for _, group, _ in rows:
        weight = 1 / len(group)
        for row, outcome in group:
            residual = outcome - row["live"]
            move, size = (row["features"].get(name, 0.) for name in FEATURES)
            mm += weight * move * move
            ss += weight * size * size
            ms += weight * move * size
            ym += weight * move * residual
            ys += weight * size * residual
    regularization = RIDGE * len(rows)
    mm, ss = mm + regularization, ss + regularization
    determinant = mm * ss - ms * ms
    move, size = (ym * ss - ys * ms) / determinant, (ys * mm - ym * ms) / determinant
    weights = {key: _clip(value, MAX_ADJUSTMENT) for key, value in zip(FEATURES, (move, size))}
    return len(rows), archive_count, {"games": len(rows), "trained_through": stamp(rows[-1][0]), "weights": weights}


def _ordered(games, archived):
    return [(max(known[0] for _, known in rows), game, [(row, known[1]) for row, known in rows], archived)
            for game, rows in games.items()]


def _report(games, archive):
    ordered = sorted([*_ordered(games, False), *_ordered(archive, True)])
    count, archive_count, latest = _fit(ordered)
    scores = {}
    for _, game, rows, archived in ordered:
        if archived:
            continue
        losses = [tuple(_losses(row[method], outcome) for method in ("live", "candidate", "polymarket"))
                  for row, outcome in rows if row["trained"]]
        if losses:
            scores[game] = losses
    gate = list(scores.values())[:MIN_TEST_GAMES]
    status = ("collecting" if latest is None else "testing" if len(gate) < MIN_TEST_GAMES
              else "eligible_for_review" if _passes_replay(gate) else "insufficient_evidence")
    return latest, count, archive_count, scores, {"status": status, "gate_games": len(gate),
                                                  "prospective": _summary(scores.values())}


def _collect(entries, cutoff, *, archive=False, exclude=frozenset()):
    groups = defaultdict(dict)
    for frozen, grades, final in entries:
        for group, game, contract, row, known in _frozen_entries(frozen, grades, final, observed=cutoff):
            if archive and (known is None or row["trained"] or (group[0], game) in exclude):
                continue
            address = game, contract
            value = row, known
            if groups[group].setdefault(address, value) != value:
                groups[group][address] = None
    return groups


def _settled_games(contracts):
    conflicts = {game for (game, _), value in contracts.items() if value is None}
    captured = {game for game, _ in contracts} - conflicts
    settled = defaultdict(list)
    for (game, _), value in sorted(contracts.items()):
        if game in captured and value[1] is not None:
            settled[game].append(value)
    return captured, settled


def flow_learning(entries, *, observed=None, training_entries=()):
    """Learn from verified outcomes and score only genuine frozen forecasts.

    Historical inputs reconstructed as of their original frozen clock may
    seed the weights. They never count towards live collection or evaluation.
    """
    cutoff = _time(observed)
    groups = _collect(entries, cutoff)
    exclude = {(group[0], game) for group, contracts in groups.items() for game, _ in contracts}
    archive = _collect(training_entries, cutoff, archive=True, exclude=exclude)
    by_sport = {sport: {"candidate_games": 0, "matched_games": 0, "evaluated_games": 0, "groups": []} for sport in SPORTS}
    coverage = {sport: defaultdict(set) for sport in SPORTS}
    for key in sorted(groups.keys() | archive.keys()):
        sport, category, family, revision = key
        captured, settled = _settled_games(groups.get(key, {}))
        _, historical = _settled_games(archive.get(key, {}))
        fitted, training, archive_count, evaluated, metrics = _report(settled, historical)
        for field, values in (("candidate_games", captured), ("matched_games", settled), ("evaluated_games", evaluated)):
            coverage[sport][field].update(values)
        by_sport[sport]["groups"].append({"category": category, "family": family, "revision": revision,
                                         "candidate_games": len(captured), "matched_games": len(settled),
                                         "training_games": training, "archive_training_games": archive_count,
                                         "latest_fit": fitted, **metrics})
    for sport, sets in coverage.items():
        by_sport[sport].update({field: len(values) for field, values in sets.items()})
    return {"version": VERSION, "source": "polymarket_us", "minimum_training_games": MIN_TRAINING_GAMES,
            "minimum_test_games": MIN_TEST_GAMES, "adjustment_cap_pp": round(100 * MAX_ADJUSTMENT), "sports": by_sport}
