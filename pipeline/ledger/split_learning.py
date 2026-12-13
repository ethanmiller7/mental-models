"""Evaluate sportsbook splits with and without exact-contract price movement."""

from collections import defaultdict
from datetime import timedelta
from math import isfinite

from pipeline.common import SPORTS, stamp
from pipeline.ledger.flow_learning import VERSION as FLOW_VERSION, _accept as _accept_flow, _baseline, _in_window, _settled
from pipeline.ledger.journal import FREEZE_LEAD, MAX_CANDIDATE_AGE
from pipeline.ledger.large_gaps import MIN_GAP_PP, _probabilities, _time
from pipeline.ledger.propline_evidence import FIELD as PRIVATE_PROPLINE_SPLITS, SOURCE as PROPLINE_SOURCE
from pipeline.ledger.rebuild_learning import _losses, _markets, _passes_replay, _summary


VERSION = "sportsbook-splits-v1"
JOINT_VERSION = "sportsbook-splits-and-price-move-v1"
MIN_TRAINING_GAMES = 20
MIN_TEST_GAMES = 50
TRAINING_WINDOW = 250
MAX_ADJUSTMENT = .03
MAX_SPLIT_AGE = timedelta(minutes=15)
FULL_SCALE_GAP = .25
RIDGE = .5
METHODS = ("live", "candidate", "polymarket")
JOINT_METHODS = (*METHODS, "split_only")


def _team_ids(game):
    return {side: str((game.get(side) or {}).get("id") or "") for side in ("home", "away")}


def _fresh(value, capture):
    at = _time(value)
    return at is not None and timedelta() <= capture - at <= MAX_SPLIT_AGE


def _imbalance(row, sides, primary):
    values = row.get("sides") or ()
    by_side = {side.get("key"): side for side in values}
    if len(values) != 2 or by_side.keys() != sides.keys():
        return None
    if not all(_probabilities(by_side, share) for share in ("tickets", "handle")):
        return None
    return by_side[primary]["handle"] - by_side[primary]["tickets"]


def _feature(gap):
    return max(-1., min(1., gap / FULL_SCALE_GAP))


def _adjust(base, gap, weight):
    return max(0., min(1., base + weight * _feature(gap)))


def _bound(value):
    return max(-MAX_ADJUSTMENT, min(MAX_ADJUSTMENT, value))


def _eligible_fit(fit, source, capture):
    if not isinstance(fit, dict) or fit.get("source") != source:
        return False
    known, games = _time(fit.get("trained_through")), fit.get("games")
    return known is not None and known < capture and type(games) is int and MIN_TRAINING_GAMES <= games <= TRAINING_WINDOW


def _valid_weight(weight):
    return type(weight) in (int, float) and isfinite(weight) and abs(weight) <= MAX_ADJUSTMENT


def _weight(fit, source, capture):
    if _eligible_fit(fit, source, capture) and _valid_weight(fit.get("weight")):
        return fit["weight"]


def _joint_fit_is_valid(fit, source, capture):
    return (_eligible_fit(fit, source, capture) and fit.get("version") == JOINT_VERSION
            and all(_valid_weight(fit.get(key)) for key in ("split_weight", "move_weight", "split_only_weight")))


def _snapshot(game, capture):
    split = game.get("betting_splits") or {}
    source = split.get("source")
    observed = split.get("observed_at")
    if (split.get("status") != "verified" or not isinstance(source, str) or not source
            or not _fresh(observed, capture) or not _fresh(split.get("as_of"), capture)
            or _time(split["as_of"]) > _time(observed)):
        return None
    by_contract = defaultdict(list)
    for row in split.get("markets") or ():
        identifier = row.get("matched_market_id")
        as_of = row.get("as_of", row.get("quoted_at", split["as_of"]))
        eligible = row.get("consensus") is True or (
            source == PROPLINE_SOURCE and game.get(PRIVATE_PROPLINE_SPLITS) and row.get("kind") == "book"
            and row.get("provider_id") == "draftkings")
        if (eligible and row.get("comparable") is True and identifier and _fresh(as_of, capture)
                and _time(as_of) <= _time(observed)):
            by_contract[str(identifier)].append({**row, "as_of": as_of})
    return source, observed, {key: rows[0] for key, rows in by_contract.items() if len(rows) == 1}


def _movement(game, market, primary, sides, revision, capture, checked):
    receipt = game.get("flow_candidate") or {}
    if (receipt.get("version") != FLOW_VERSION or receipt.get("sport") != game["sport"]
            or receipt.get("game_id") != str(game["id"]) or receipt.get("team_ids") != _team_ids(game)
            or _time(receipt.get("scheduled_start")) != _time(game["start"])
            or _time(receipt.get("observation_cutoff")) != capture
            or receipt.get("captured_at") != stamp(capture)):
        return None
    row = (receipt.get("markets") or {}).get(str(market["id"])) or {}
    signals = row.get("signals")
    if not isinstance(signals, dict) or not signals or not all(isinstance(signal, dict) for signal in signals.values()):
        return None
    move = signals.get("move")
    if (move is None or not _fresh(move.get("observed_at"), checked)
            or _accept_flow(row, market, primary, sides, revision, capture) is None):
        return None
    return {key: move[key] for key in ("value", "observed_at", "prior_observed_at")}


def _fits(report, version, sport, source):
    if isinstance(report, dict) and report.get("version") == version:
        groups = report.get("sports", {}).get(sport, {}).get("groups", ())
        return {(group["family"], group["revision"]): group["latest_fit"] for group in groups
                if (group.get("latest_fit") or {}).get("source") == source}
    return {}


def _comparison(baseline, gap, movement, fit):
    live = baseline["live"]
    scaled = _feature(gap)
    split_only = _adjust(live, gap, fit["split_only_weight"]) if fit is not None else live
    correction = _bound(fit["split_weight"] * scaled + fit["move_weight"] * movement["value"]) if fit else 0.
    return {**baseline, "movement": movement, "fit": fit, "split_only": split_only,
            "candidate": max(0., min(1., live + correction))}


def split_forecast(game, fit, captured, *, available_at=None):
    """Freeze paper forecasts using splits available before the official cutoff."""
    return _forecast(game, fit, captured, available_at=available_at, joint=True)


def _forecast(game, fit, captured, *, available_at, joint):
    capture, start = _time(captured), _time(game.get("start"))
    checked = capture if available_at is None else _time(available_at)
    sport, identifier, teams = game.get("sport"), str(game.get("id") or ""), _team_ids(game)
    if (capture is None or checked is None or start is None or checked < capture
            or sport not in SPORTS or not identifier or not all(teams.values())
            or not _in_window(game, capture, start) or not _in_window(game, checked, start)
            or (snapshot := _snapshot(game, checked)) is None):
        return None
    source, observed, splits = snapshot
    fitted = _fits(fit, VERSION, sport, source)
    joint_fits = _fits((fit or {}).get("split_and_move"), JOINT_VERSION, sport, source) if joint else {}
    markets = {}
    for market, primary, sides, _, revision in _markets(game):
        if market["category"] != "game_lines" or not market.get("slug"):
            continue
        market_id, family = str(market["id"]), market["family"]
        row = splits.get(market_id)
        line = market.get("line")
        if (row is None or row.get("family") != family or row.get("line") != line
                or (family != "moneyline" and (type(line) not in (int, float) or not isfinite(line)
                                               or type(row.get("line")) not in (int, float)))
                or (family == "moneyline" and line is not None)):
            continue
        gap, baseline = _imbalance(row, sides, primary), _baseline(market, sides, primary, checked)
        if gap is None or baseline is None:
            continue
        estimate = fitted.get((family, revision))
        weight = _weight(estimate, source, capture)
        markets[market_id] = {"family": family, "revision": revision, "line": line, "slug": market["slug"],
                              "side": primary, **baseline, "gap": gap, "split_as_of": row["as_of"],
                              "fit": estimate if weight is not None else None,
                              "candidate": _adjust(baseline["live"], gap, weight or 0.)}
        if joint and (move := _movement(game, market, primary, sides, revision, capture, checked)):
            joint_fit = joint_fits.get((family, revision))
            if not _joint_fit_is_valid(joint_fit, source, capture):
                joint_fit = None
            markets[market_id]["joint"] = _comparison(baseline, gap, move, joint_fit)
    if markets:
        return {"version": VERSION, "sport": sport, "game_id": identifier, "team_ids": teams,
                "scheduled_start": stamp(start), "captured_at": stamp(capture), "observation_cutoff": capture.isoformat(),
                "observed_at": observed, "source": source, "markets": markets,
                **({"available_at": checked.isoformat()} if checked != capture else {}),
                **({"joint_version": JOINT_VERSION} if joint else {})}
    return None


def _frozen_entries(frozen, grades, final, observed):
    game = frozen.get("game") or {}
    receipt = game.get("split_candidate") or {}
    sport = game.get("sport")
    capture, start, cutoff = (_time(value) for value in (receipt.get("observation_cutoff"), frozen.get("scheduled_start"),
                                                        frozen.get("cutoff")))
    checked = _time(receipt.get("available_at")) if "available_at" in receipt else capture
    if (frozen.get("status") != "FROZEN" or receipt.get("version") != VERSION or sport not in SPORTS
            or capture is None or checked is None or start is None or cutoff is None
            or (observed is not None and checked > observed)
            or _time(game.get("start")) != start or str(game.get("id")) != str(frozen.get("game_id"))
            or sport != frozen.get("sport") or stamp(capture) != frozen.get("captured_at")
            or not cutoff - MAX_CANDIDATE_AGE <= capture <= checked <= cutoff <= start - FREEZE_LEAD):
        return
    market_rows = receipt.get("markets") or {}
    groups = [{"family": row["family"], "revision": row["revision"], "latest_fit": row["fit"]}
              for row in market_rows.values() if row.get("fit") is not None]
    joint_groups = [{"family": row["family"], "revision": row["revision"], "latest_fit": row["joint"]["fit"]}
                    for row in market_rows.values() if (row.get("joint") or {}).get("fit") is not None]
    carried_fit = {"version": VERSION, "sports": {sport: {"groups": groups}},
                   "split_and_move": {"version": JOINT_VERSION, "sports": {sport: {"groups": joint_groups}}}}
    joint = receipt.get("joint_version") == JOINT_VERSION
    if _forecast(game, carried_fit, capture, available_at=checked, joint=joint) != receipt:
        return
    for market, primary, sides, _, revision in _markets(game):
        if (row := market_rows.get(str(market["id"]))) is None:
            continue
        yield ((sport, market["family"], revision, receipt["source"]), receipt["game_id"], row,
               _settled(game, market, primary, sides, grades, final, start, observed))


def _fit(settled, source):
    rows = [(known, row, outcome) for known, _, row, outcome in settled if row["gap"] != 0][-TRAINING_WINDOW:]
    count = len(rows)
    if count < MIN_TRAINING_GAMES or len({outcome for _, _, outcome in rows}) < 2:
        return count, None
    features = [(_feature(row["gap"]), outcome - row["live"]) for _, row, outcome in rows]
    weight = sum(gap * residual for gap, residual in features) / (sum(gap ** 2 for gap, _ in features) + RIDGE * count)
    return count, {"games": count, "trained_through": stamp(rows[-1][0]), "source": source,
                   "weight": _bound(weight)}


def _fit_joint(settled, source):
    rows = settled[-TRAINING_WINDOW:]
    count = len(rows)
    if count < MIN_TRAINING_GAMES or len({outcome for _, _, _, outcome in rows}) < 2:
        return count, None
    regularization = RIDGE * count
    ss = mm = regularization
    sm = ys = ym = 0.
    for _, _, row, outcome in rows:
        split, move = _feature(row["gap"]), row["movement"]["value"]
        residual = outcome - row["live"]
        ss += split * split
        mm += move * move
        sm += split * move
        ys += residual * split
        ym += residual * move
    determinant = ss * mm - sm * sm
    return count, {"version": JOINT_VERSION, "games": count, "trained_through": stamp(rows[-1][0]), "source": source,
                   "split_weight": _bound((ys * mm - ym * sm) / determinant),
                   "move_weight": _bound((ym * ss - ys * sm) / determinant), "split_only_weight": _bound(ys / ss)}


def _metrics(games, joint):
    report = _summary(games)
    if joint:
        shared_split = _summary([[(row[0], row[3], row[2]) for row in group] for group in games])
        report["metrics"]["split_only"] = shared_split["metrics"]["candidate"]
    return report


def _report(groups, *, joint=False):
    methods = JOINT_METHODS if joint else METHODS
    fit = _fit_joint if joint else _fit
    by_sport = {sport: {"candidate_games": 0, "matched_games": 0, "evaluated_games": 0, "groups": []} for sport in SPORTS}
    coverage = {sport: defaultdict(set) for sport in SPORTS}
    for (sport, family, revision, source), candidates in sorted(groups.items()):
        valid = {game: value for game, value in candidates.items() if value is not None}
        settled = sorted((known, game, row, outcome) for game, (row, label) in valid.items()
                         if label is not None for known, outcome in (label,))
        count, fitted = fit(settled, source)
        scores = {game: [tuple(_losses(row[method], outcome) for method in methods)]
                  for _, game, row, outcome in settled if row.get("fit") is not None}
        gaps = [scores[game] for _, game, row, _ in settled if game in scores
                and abs(row["live"] - row["polymarket"]) + 1e-12 >= MIN_GAP_PP / 100]
        gate = list(scores.values())[:MIN_TEST_GAMES]
        passed = len(gate) >= MIN_TEST_GAMES and _passes_replay(gate)
        if passed and joint:
            passed = _passes_replay([[(row[3], row[1], row[2]) for row in group] for group in gate])
        status = ("collecting" if fitted is None else "testing" if len(gate) < MIN_TEST_GAMES
                  else "eligible_for_review" if passed else "insufficient_evidence")
        for field, keys in (("candidate_games", valid), ("matched_games", (game for _, game, _, _ in settled)),
                            ("evaluated_games", scores)):
            coverage[sport][field].update(keys)
        by_sport[sport]["groups"].append({"category": "game_lines", "family": family, "revision": revision,
                                         "source": source, "candidate_games": len(valid), "matched_games": len(settled),
                                         "training_games": count, "latest_fit": fitted, "gate_games": len(gate),
                                         "status": status, "prospective": {**_metrics(scores.values(), joint),
                                             "large_gaps": {"min_gap_pp": MIN_GAP_PP, **_metrics(gaps, joint)}}})
    for sport, counts in coverage.items():
        by_sport[sport].update({field: len(values) for field, values in counts.items()})
    return {"version": JOINT_VERSION if joint else VERSION,
            "minimum_training_games": MIN_TRAINING_GAMES, "minimum_test_games": MIN_TEST_GAMES,
            "adjustment_cap_pp": round(100 * MAX_ADJUSTMENT), "sports": by_sport}


def split_learning(entries, *, observed=None):
    """Score signed split and split-and-move forecasts against the same frozen outcomes."""
    groups = defaultdict(dict)
    latest = _time(observed)
    for frozen, grades, final in entries:
        for key, game, row, known in _frozen_entries(frozen, grades, final, latest):
            value = row, known
            if groups[key].setdefault(game, value) != value:
                groups[key][game] = None
    joined = defaultdict(dict)
    for cohort, games in groups.items():
        for game, value in games.items():
            if value is None:
                continue
            row, known = value
            if joint := row.get("joint"):
                joined[cohort][game] = {**joint, "gap": row["gap"]}, known
    return {**_report(groups), "split_and_move": _report(joined, joint=True)}
