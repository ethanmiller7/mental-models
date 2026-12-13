"""Evaluate a bounded sportsbook ticket/handle challenger on exact full-game lines."""

from collections import defaultdict
from datetime import timedelta
from math import isfinite

from pipeline.common import SPORTS, stamp
from pipeline.ledger.flow_learning import _baseline, _in_window, _settled
from pipeline.ledger.journal import FREEZE_LEAD, MAX_CANDIDATE_AGE
from pipeline.ledger.large_gaps import _probabilities, _time
from pipeline.ledger.propline_evidence import FIELD as PRIVATE_PROPLINE_SPLITS, SOURCE as PROPLINE_SOURCE
from pipeline.ledger.rebuild_learning import _losses, _markets, _passes_replay, _summary


VERSION = "sportsbook-splits-v1"
MIN_TRAINING_GAMES = 20
MIN_TEST_GAMES = 50
TRAINING_WINDOW = 250
MAX_ADJUSTMENT = .03
MAX_SPLIT_AGE = timedelta(minutes=15)
FULL_SCALE_GAP = .25
RIDGE = .5
METHODS = ("live", "candidate", "polymarket")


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


def _weight(fit, source, capture):
    if not isinstance(fit, dict) or fit.get("source") != source:
        return None
    known = _time(fit.get("trained_through"))
    games, weight = fit.get("games"), fit.get("weight")
    if (known is not None and known < capture and type(games) is int and MIN_TRAINING_GAMES <= games <= TRAINING_WINDOW
            and type(weight) in (int, float) and isfinite(weight) and abs(weight) <= MAX_ADJUSTMENT):
        return weight
    return None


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


def split_forecast(game, fit, captured):
    """Freeze a shadow probability based on a pre-capture split and prior results."""
    capture, start = _time(captured), _time(game.get("start"))
    sport, identifier, teams = game.get("sport"), str(game.get("id") or ""), _team_ids(game)
    if (capture is None or start is None or sport not in SPORTS or not identifier or not all(teams.values())
            or not _in_window(game, capture, start) or (snapshot := _snapshot(game, capture)) is None):
        return None
    source, observed, splits = snapshot
    groups = (fit.get("sports", {}).get(sport, {}).get("groups", ()) if fit and fit.get("version") == VERSION else ())
    fitted = {(group["family"], group["revision"]): group["latest_fit"] for group in groups
              if (group.get("latest_fit") or {}).get("source") == source}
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
        gap, baseline = _imbalance(row, sides, primary), _baseline(market, sides, primary, capture)
        if gap is None or baseline is None:
            continue
        estimate = fitted.get((family, revision))
        weight = _weight(estimate, source, capture)
        markets[market_id] = {"family": family, "revision": revision, "line": line, "slug": market["slug"],
                              "side": primary, **baseline, "gap": gap, "split_as_of": row["as_of"],
                              "fit": estimate if weight is not None else None,
                              "candidate": _adjust(baseline["live"], gap, weight or 0.)}
    if markets:
        return {"version": VERSION, "sport": sport, "game_id": identifier, "team_ids": teams,
                "scheduled_start": stamp(start), "captured_at": stamp(capture), "observation_cutoff": capture.isoformat(),
                "observed_at": observed, "source": source, "markets": markets}
    return None


def _frozen_entries(frozen, grades, final, observed):
    game = frozen.get("game") or {}
    receipt = game.get("split_candidate") or {}
    sport = game.get("sport")
    capture, start, cutoff = (_time(value) for value in (receipt.get("observation_cutoff"), frozen.get("scheduled_start"),
                                                        frozen.get("cutoff")))
    if (frozen.get("status") != "FROZEN" or receipt.get("version") != VERSION or sport not in SPORTS
            or capture is None or start is None or cutoff is None or (observed is not None and capture > observed)
            or _time(game.get("start")) != start or str(game.get("id")) != str(frozen.get("game_id"))
            or sport != frozen.get("sport") or stamp(capture) != frozen.get("captured_at")
            or not cutoff - MAX_CANDIDATE_AGE <= capture <= cutoff <= start - FREEZE_LEAD):
        return
    market_rows = receipt.get("markets") or {}
    groups = [{"family": row["family"], "revision": row["revision"], "latest_fit": row["fit"]}
              for row in market_rows.values() if row.get("fit") is not None]
    carried_fit = {"version": VERSION, "sports": {sport: {"groups": groups}}}
    if split_forecast(game, carried_fit, capture) != receipt:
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
                   "weight": max(-MAX_ADJUSTMENT, min(MAX_ADJUSTMENT, weight))}


def split_learning(entries, *, observed=None):
    """Learn one restrained signed adjustment per sport, market, model and source."""
    groups = defaultdict(dict)
    latest = _time(observed)
    for frozen, grades, final in entries:
        for key, game, row, known in _frozen_entries(frozen, grades, final, latest):
            value = row, known
            if groups[key].setdefault(game, value) != value:
                groups[key][game] = None
    by_sport = {sport: {"candidate_games": 0, "matched_games": 0, "evaluated_games": 0, "groups": []} for sport in SPORTS}
    coverage = {sport: defaultdict(set) for sport in SPORTS}
    for (sport, family, revision, source), candidates in sorted(groups.items()):
        valid = {game: value for game, value in candidates.items() if value is not None}
        settled = sorted((known, game, row, outcome) for game, (row, label) in valid.items()
                         if label is not None for known, outcome in (label,))
        count, fitted = _fit(settled, source)
        scores = {game: [tuple(_losses(row[method], outcome) for method in METHODS)]
                  for _, game, row, outcome in settled if row.get("fit") is not None}
        gate = list(scores.values())[:MIN_TEST_GAMES]
        status = ("collecting" if fitted is None else "testing" if len(gate) < MIN_TEST_GAMES
                  else "eligible_for_review" if _passes_replay(gate) else "insufficient_evidence")
        for field, keys in (("candidate_games", valid), ("matched_games", (game for _, game, _, _ in settled)),
                            ("evaluated_games", scores)):
            coverage[sport][field].update(keys)
        by_sport[sport]["groups"].append({"category": "game_lines", "family": family, "revision": revision,
                                         "source": source, "candidate_games": len(valid), "matched_games": len(settled),
                                         "training_games": count, "latest_fit": fitted, "gate_games": len(gate),
                                         "status": status, "prospective": _summary(scores.values())})
    for sport, counts in coverage.items():
        by_sport[sport].update({field: len(values) for field, values in counts.items()})
    return {"version": VERSION, "minimum_training_games": MIN_TRAINING_GAMES, "minimum_test_games": MIN_TEST_GAMES,
            "adjustment_cap_pp": round(100 * MAX_ADJUSTMENT), "sports": by_sport}
