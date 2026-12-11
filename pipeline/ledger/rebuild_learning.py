"""Walk-forward calibration from verified outcomes of immutable forecasts."""

from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import comb, isclose, log, log1p
from statistics import mean

from pipeline.common import SPORTS, stamp
from pipeline.ledger.independent_trials import PROP_STAT_SOURCES, _comparison_side
from pipeline.ledger.journal import FREEZE_LEAD, MAX_CANDIDATE_AGE
from pipeline.ledger.large_gaps import MIN_GAP_PP, QUOTE_MAX_AGE, _probabilities, _settlement, _time
from pipeline.ledger.market_signals import matches_verified_final
from pipeline.ledger.metrics import bounded, logistic, logit
from pipeline.models.props import _protected, _settles_fair

VERSION = "walk-forward-confidence-v1"
MIN_TRAINING_GAMES = 50
MIN_EVALUATION_GAMES = 20
TRAINING_WINDOW = 250
EXPONENTS = tuple(i / 40 for i in range(20, 61))
IDENTITY_INDEX = EXPONENTS.index(1.0)
METHODS = ("live", "candidate", "polymarket")
METRICS = ("brier", "log_loss")


@dataclass(frozen=True)
class _Contract:
    captured: datetime
    known: datetime
    outcome: int
    sports_probability: float
    live: float
    market: float | None
    prospective: float | None


def _sports_probability(market, sides, primary):
    if market.get("exact_rule") == "fair_market" or market.get("split_on_tie") or _protected(market):
        return None
    if market["category"] == "player_props" and _settles_fair(market):
        # The official cash payout can use the market price on a DNP. The
        # frozen independent prop probability is conditional on participation.
        # Binary WIN/LOSS grades exclude the separate DNP payoff.
        independent = {key: side.get("forecasts") or {} for key, side in sides.items()}
        return independent[primary]["independent"] if _probabilities(independent, "independent") else None
    return sides[primary]["model"]


def _revision(game, market, side):
    return str(market.get("model_revision") or market.get("model_version")
               or (side.get("forecasts") or {}).get("model_version") or game.get("model_version") or "")


def _markets(game):
    """Return one unambiguous main line or one exact player prop contract."""
    buckets = defaultdict(list)
    for market in game.get("markets", ()):
        primary = _comparison_side(market)
        if primary is None or not market.get("id"):
            continue
        category, family = market["category"], market["family"]
        if category == "player_props" and game["sport"] not in {"NBA", "NFL"}:
            continue
        key = category, family if category == "game_lines" else str(market["id"])
        buckets[key].append((market, primary))
    for entries in buckets.values():
        if len(entries) != 1:
            continue
        market, primary = entries[0]
        sides = {side["key"]: side for side in market["sides"]}
        if not _probabilities(sides, "model"):
            continue
        sports_probability = _sports_probability(market, sides, primary)
        revision = _revision(game, market, sides[primary])
        if sports_probability is not None and revision:
            yield market, primary, sides, sports_probability, revision


def _valid_fit(fit, capture, count_key):
    if not isinstance(fit, dict) or fit.get("exponent") not in EXPONENTS:
        return False
    through = _time(fit.get("trained_through"))
    count = fit.get(count_key)
    return (through is not None and through < capture and type(count) is int
            and MIN_TRAINING_GAMES <= count <= TRAINING_WINDOW)


def rebuild_forecast(game, learning, captured):
    """Build an exact-market pregame receipt from a completed rebuild report.

    ``learning`` is the full return value of ``rebuild_learning``. The receipt
    pins the fit and uses independent sports probabilities to score the same
    market and side as the official forecast.
    """
    capture, start = _time(captured), _time(game.get("start"))
    if (capture is None or start is None or not start - FREEZE_LEAD - MAX_CANDIDATE_AGE <= capture <= start - FREEZE_LEAD
            or not game.get("id") or game.get("sport") not in SPORTS
            or not isinstance(learning, dict) or learning.get("version") != VERSION):
        return None
    groups = ((learning.get("sports") or {}).get(game["sport"]) or {}).get("groups", ())
    fits = {(row.get("category"), row.get("family"), row.get("revision")): row.get("latest_fit") for row in groups}
    receipts = {}
    for market, primary, _, sports_probability, revision in _markets(game):
        fit = fits.get((market["category"], market["family"], revision))
        if not _valid_fit(fit, capture, "games"):
            continue
        receipts[str(market["id"])] = {
            "side": primary, "category": market["category"], "family": market["family"],
            "line": market.get("line"), "slug": market.get("slug"),
            "revision": revision, "exponent": fit["exponent"],
            "trained_through": fit["trained_through"], "training_games": fit["games"],
            "probability": logistic(fit["exponent"] * logit(sports_probability)),
        }
    if receipts:
        return {"version": VERSION, "captured_at": stamp(capture), "scheduled_start": stamp(start),
                "game_id": str(game["id"]), "sport": game["sport"], "markets": receipts}
    return None


def _prospective(frozen, capture, start):
    receipt = frozen["game"].get("rebuild_candidate") or {}
    if (not isinstance(receipt, dict) or receipt.get("version") != VERSION or _time(receipt.get("captured_at")) != capture
            or _time(receipt.get("scheduled_start")) != start or receipt.get("sport") != frozen.get("sport")
            or receipt.get("game_id") != str(frozen.get("game_id")) or not isinstance(receipt.get("markets"), dict)):
        return {}
    return receipt["markets"]


def _prospective_probability(fit, market, capture, revision, primary, sports_probability):
    if not _valid_fit(fit, capture, "training_games") or fit.get("revision") != revision or fit.get("side") != primary:
        return None
    if any(fit.get(field) != market.get(field) for field in ("category", "family", "line", "slug")):
        return None
    probability = fit.get("probability")
    expected = logistic(fit["exponent"] * logit(sports_probability))
    if type(probability) not in (int, float) or not 0 <= probability <= 1 or not isclose(probability, expected, abs_tol=1e-12):
        return None
    return probability


def _settled_contract(market, primary, sides, sports_probability, forecast, capture, start, grades, final, observed):
    stat_sources = PROP_STAT_SOURCES if market["category"] == "player_props" else ()
    decision, settled, outcome = _settlement(grades, str(market["id"]), sides.keys(), primary, start,
                                              official_stat_sources=stat_sources)
    if decision != "settled":
        return None
    known = max(_time(settled), _time(final["observed_at"]))
    if observed is not None and known > observed:
        return None
    quoted = _time(market.get("quoted_at"))
    has_quote = (quoted is not None and timedelta(0) <= capture - quoted.replace(microsecond=0) <= QUOTE_MAX_AGE
                 and (market.get("quote") or {}).get("status") == "two_sided" and _probabilities(sides, "face"))
    return _Contract(capture, known, outcome, sports_probability, sides[primary]["model"],
                     sides[primary]["face"] if has_quote else None, forecast)


def _contracts(frozen, grades, final, observed):
    game = frozen["game"]
    capture, cutoff, start = (_time(frozen.get(key)) for key in ("captured_at", "cutoff", "scheduled_start"))
    if (frozen.get("status") != "FROZEN" or capture is None or cutoff is None or start is None
            or cutoff != start - FREEZE_LEAD or not cutoff - MAX_CANDIDATE_AGE <= capture <= cutoff
            or str(game.get("id")) != str(frozen.get("game_id")) or _time(game.get("start")) != start
            or game.get("sport") != frozen.get("sport")):
        return
    prospective = _prospective(frozen, capture, start)
    verified = matches_verified_final(game, grades, final, start)
    if not prospective and not verified:
        return
    for market, primary, sides, sports_probability, revision in _markets(game):
        identifier = str(market["id"])
        forecast = _prospective_probability(prospective.get(identifier), market, capture, revision, primary, sports_probability)
        contract = (_settled_contract(market, primary, sides, sports_probability, forecast, capture, start,
                                      grades, final, observed) if verified else None)
        if contract is not None or forecast is not None:
            key = game["sport"], market["category"], market["family"], revision
            yield key, identifier, contract, forecast is not None


def _losses(probability, outcome):
    return ((probability - outcome) ** 2,
            -log(bounded(probability)) if outcome else -log1p(-bounded(probability)))


def _loss_by_exponent(contracts):
    logits = [(logit(row.sports_probability), row.outcome) for row in contracts]
    return tuple(mean(_losses(logistic(slope * value), outcome)[1] for value, outcome in logits)
                 for slope in EXPONENTS)


class _Training:
    def __init__(self):
        self.games = deque()
        self.losses = [0.] * len(EXPONENTS)
        self.positive = self.negative = 0

    def file(self, known, rows):
        losses = _loss_by_exponent(rows)
        positive = any(row.outcome for row in rows)
        negative = any(not row.outcome for row in rows)
        self.games.append((known, losses, positive, negative))
        self.positive += positive
        self.negative += negative
        for index, loss in enumerate(losses):
            self.losses[index] += loss
        if len(self.games) > TRAINING_WINDOW:
            _, dropped, positive, negative = self.games.popleft()
            self.positive -= positive
            self.negative -= negative
            for index, loss in enumerate(dropped):
                self.losses[index] -= loss

    def fit(self):
        count = len(self.games)
        if count < MIN_TRAINING_GAMES or not self.positive or not self.negative:
            return None
        # Pull small samples toward the original forecast instead of treating
        # the best apparent confidence adjustment as stable at low counts.
        index = min(range(len(EXPONENTS)), key=lambda i: (
            self.losses[i] / count + .025 * (EXPONENTS[i] - 1.) ** 2, abs(i - IDENTITY_INDEX)))
        return {"exponent": EXPONENTS[index], "trained_through": stamp(self.games[-1][0]), "games": count}


def _summary(games):
    values = {method: [] for method in METHODS}
    for group in games:
        for index, method in enumerate(METHODS):
            values[method].append(tuple(mean(loss[index][metric] for loss in group) for metric in range(len(METRICS))))
    return {
        "settled_games": len(games), "settled_contracts": sum(map(len, games)),
        "metrics": {method: {metric: round(mean(row[i] for row in series), 8) if series else None
                             for i, metric in enumerate(METRICS)} for method, series in values.items()},
    }


def _passes_replay(games):
    if len(games) < MIN_EVALUATION_GAMES:
        return False
    # Compare individual games so a large prop slate cannot drive the test.
    # Require lower errors and a one-sided paired sign test against each reference.
    for reference in (0, 2):
        for metric in range(len(METRICS)):
            paired = [mean(row[1][metric] - row[reference][metric] for row in game) for game in games]
            wins = sum(delta < -1e-12 for delta in paired)
            non_ties = sum(abs(delta) > 1e-12 for delta in paired)
            p_value = sum(comb(non_ties, n) for n in range(wins, non_ties + 1)) / (2 ** non_ties)
            if mean(paired) >= 0 or p_value >= .05:
                return False
    return True


def _replay(games):
    outcomes = sorted((max(row.known for row in rows), game, rows) for game, rows in games.items())
    captures = sorted((min(row.captured for row in rows), game, rows) for game, rows in games.items())
    training = _Training()
    evaluated, gaps = {}, {}
    cursor = 0
    for captured, game, rows in captures:
        # Use a conservative whole-game boundary for all correlated contracts.
        # The training timestamp is the last verified result within each game.
        while cursor < len(outcomes) and outcomes[cursor][0] < captured:
            known, _, known_rows = outcomes[cursor]
            training.file(known, known_rows)
            cursor += 1
        if (fitted := training.fit()) is None:
            continue
        matching, large = [], []
        for row in rows:
            if row.market is None:
                continue
            candidate = logistic(fitted["exponent"] * logit(row.sports_probability))
            losses = tuple(_losses(probability, row.outcome) for probability in (row.live, candidate, row.market))
            matching.append(losses)
            # Select this subset using the same frozen live/market disagreement
            # for all competitors, independently of the learned adjustment.
            if abs(row.live - row.market) + 1e-12 >= MIN_GAP_PP / 100:
                large.append(losses)
        if matching:
            evaluated[game] = matching
        if large:
            gaps[game] = large
    for known, _, rows in outcomes[cursor:]:
        training.file(known, rows)
    return training, evaluated, gaps


def _prospective_scores(games):
    scores, gaps = {}, {}
    for game, contracts in games.items():
        for row in contracts:
            if row.prospective is None or row.market is None:
                continue
            losses = tuple(_losses(probability, row.outcome) for probability in (row.live, row.prospective, row.market))
            scores.setdefault(game, []).append(losses)
            if abs(row.live - row.market) + 1e-12 >= MIN_GAP_PP / 100:
                gaps.setdefault(game, []).append(losses)
    return scores, gaps


def rebuild_learning(entries, *, observed=None):
    """Learn from finalized forecasts and score only exact later matches."""
    observed = _time(observed)
    frozen_games, candidate_games = defaultdict(set), defaultdict(set)
    contracts = defaultdict(dict)
    for frozen, grades, final in entries:
        sport = frozen.get("sport")
        game_id = str(frozen.get("game_id") or "")
        capture = _time(frozen.get("captured_at"))
        if (sport not in SPORTS or not game_id or frozen.get("status") != "FROZEN" or capture is None
                or (observed is not None and capture > observed)):
            continue
        frozen_games[sport].add(game_id)
        for group, identifier, contract, has_candidate in _contracts(frozen, grades or {}, final, observed):
            if has_candidate:
                candidate_games[sport].add(game_id)
            if contract is None:
                continue
            address = game_id, identifier
            previous = contracts[group].setdefault(address, contract)
            if previous != contract:
                contracts[group][address] = None

    grouped = defaultdict(list)
    matched_games, evaluated_games, prospective_games = defaultdict(set), defaultdict(set), defaultdict(set)
    for (sport, category, family, revision), entries_by_contract in sorted(contracts.items()):
        games = defaultdict(list)
        # Do not learn from either version of a contradictory game record.
        conflicts = {game_id for (game_id, _), row in entries_by_contract.items() if row is None}
        for (game_id, _), row in sorted(entries_by_contract.items()):
            if game_id not in conflicts:
                games[game_id].append(row)
        if not games:
            continue
        matched = {game_id for game_id, rows in games.items() if any(row.market is not None for row in rows)}
        matched_games[sport].update(matched)
        training, evaluated, gaps = _replay(games)
        evaluated_games[sport].update(evaluated)
        prospective, prospective_gaps = _prospective_scores(games)
        prospective_games[sport].update(prospective)
        evaluation = _summary(list(evaluated.values()))
        status = ("better_in_replay" if _passes_replay(evaluated.values())
                  else "evaluated" if len(evaluated) >= MIN_EVALUATION_GAMES else "collecting")
        grouped[sport].append({
            "category": category, "family": family, "revision": revision, "status": status,
            "matched_games": len(matched),
            "matched_contracts": sum(row.market is not None for rows in games.values() for row in rows),
            "training_games": len(training.games), "latest_fit": training.fit(),
            "evaluated_games": evaluation["settled_games"], "evaluated_contracts": evaluation["settled_contracts"],
            "metrics": evaluation["metrics"],
            "large_gaps": {"min_gap_pp": MIN_GAP_PP, **_summary(list(gaps.values()))},
            "prospective": {**_summary(list(prospective.values())),
                            "large_gaps": {"min_gap_pp": MIN_GAP_PP, **_summary(list(prospective_gaps.values()))}},
        })
    return {
        "version": VERSION, "method": "sports_only_logit_scaling",
        "minimum_training_games": MIN_TRAINING_GAMES, "minimum_evaluation_games": MIN_EVALUATION_GAMES,
        "sports": {sport: {"frozen_games": len(frozen_games[sport]), "candidate_games": len(candidate_games[sport]),
                           "matched_games": len(matched_games[sport]),
                           "evaluated_games": len(evaluated_games[sport]), "prospective_games": len(prospective_games[sport]),
                           "groups": grouped[sport]} for sport in SPORTS},
    }
