from copy import deepcopy
from datetime import UTC, datetime, timedelta
import unittest

from pipeline.common import stamp
from pipeline.ledger.split_learning import (MIN_TEST_GAMES, MIN_TRAINING_GAMES, split_forecast, split_learning)


class SplitLearningTest(unittest.TestCase):
    origin = datetime(2026, 11, 1, 18, tzinfo=UTC)

    def entry(self, number, *, fit=None, source="book-pool", family="moneyline", delayed=0, revision="official-v1"):
        identifier = str(number)
        start = self.origin + timedelta(days=number)
        capture = start - timedelta(minutes=20)
        observed = capture - timedelta(minutes=2)
        snapshot = observed - timedelta(seconds=20)
        final_at = start + timedelta(hours=3, days=delayed)
        winner = number % 2 == 0
        line = -4.5 if family == "spread" else 200.5 if family == "total" else None
        side, other = ("over", "under") if family == "total" else ("home", "away")
        market = {"id": "main", "slug": "main-slug", "category": "game_lines", "family": family, "main": True,
                  "model_revision": revision, "line": line, "quoted_at": stamp(capture), "quote": {"status": "two_sided"},
                  "sides": [{"key": side, "long": False, "model": .52, "face": .50},
                            {"key": other, "long": True, "model": .48, "face": .50}]}
        handle = .70 if winner else .10
        split_market = {"family": family, "line": line, "consensus": True, "comparable": True, "matched_market_id": "main",
                        "as_of": stamp(snapshot),
                        "sides": [{"key": other, "tickets": .60, "handle": 1 - handle},
                                  {"key": side, "tickets": .40, "handle": handle}]}
        split = {"status": "verified", "source": source, "as_of": stamp(snapshot), "observed_at": stamp(observed),
                 "markets": [split_market]}
        game = {"id": identifier, "start": stamp(start), "sport": "NBA", "home": {"id": "home-team"},
                "away": {"id": "away-team"}, "markets": [market], "betting_splits": split}
        score = {"home": 110 if winner else 90, "away": 100}
        final = {**game, "status": "final", "score": score, "observed_at": stamp(final_at)}
        grades = {"sport": "NBA", "game_id": identifier, "actual": score, "verified_final": True,
                  "markets": {"main": {"market_id": "main", "recorded_at": stamp(final_at), "source": "verified_final_score",
                                       "sides": {side: {"grade": "WIN" if winner else "LOSS", "payout": int(winner)},
                                                 other: {"grade": "LOSS" if winner else "WIN", "payout": int(not winner)}}}}}
        game["split_candidate"] = split_forecast(game, fit, capture)
        frozen = {"game_id": identifier, "sport": "NBA", "scheduled_start": stamp(start), "captured_at": stamp(capture),
                  "cutoff": stamp(start - timedelta(minutes=15)), "status": "FROZEN", "game": game}
        return (frozen, grades, final), capture

    def test_signed_split_runs_as_shadow_until_verified_training_and_prospective_scores(self):
        training = [self.entry(index)[0] for index in range(MIN_TRAINING_GAMES)]
        first = training[0][0]["game"]["split_candidate"]["markets"]["main"]
        self.assertGreater(first["gap"], 0)
        self.assertEqual(first["candidate"], first["live"])
        report = split_learning(training)
        group, = report["sports"]["NBA"]["groups"]
        self.assertEqual(group["training_games"], MIN_TRAINING_GAMES)
        self.assertGreater(group["latest_fit"]["weight"], 0)
        self.assertEqual(group["prospective"]["settled_games"], 0)
        tests = [self.entry(index, fit=report)[0]
                 for index in range(MIN_TRAINING_GAMES, MIN_TRAINING_GAMES + MIN_TEST_GAMES)]
        candidate = tests[0][0]["game"]["split_candidate"]["markets"]["main"]
        self.assertAlmostEqual(candidate["candidate"] - candidate["live"], .03)
        evaluated, = split_learning(training + tests)["sports"]["NBA"]["groups"]
        metrics = evaluated["prospective"]["metrics"]
        self.assertEqual(evaluated["gate_games"], MIN_TEST_GAMES)
        self.assertEqual(evaluated["status"], "eligible_for_review")
        self.assertLess(metrics["candidate"]["brier"], metrics["live"]["brier"])
        self.assertLess(metrics["candidate"]["log_loss"], metrics["polymarket"]["log_loss"])

    def test_rejects_mismatched_lines_unknown_sides_and_future_or_stale_readings(self):
        (frozen, _, _), capture = self.entry(0, family="spread")
        game = frozen["game"]
        self.assertIsNotNone(split_forecast(game, None, capture))
        for patch in ({"line": -5.5}, {"comparable": False}, {"matched_market_id": "different"},
                      {"sides": [{"key": "away", "tickets": .5, "handle": .5}, {"key": "home", "tickets": .8, "handle": .5}]}):
            modified = deepcopy(game)
            modified["betting_splits"]["markets"][0].update(patch)
            self.assertIsNone(split_forecast(modified, None, capture), patch)
        for clock, value in (("observed_at", stamp(capture + timedelta(seconds=1))),
                             ("as_of", stamp(capture - timedelta(hours=1))), ("observed_at", None)):
            modified = deepcopy(game)
            modified["betting_splits"][clock] = value
            self.assertIsNone(split_forecast(modified, None, capture), clock)

    def test_training_is_unique_by_game_and_never_crosses_source_revision_or_clock(self):
        training = [self.entry(index, delayed=30)[0] for index in range(MIN_TRAINING_GAMES)]
        fit = split_learning(training + [training[0]])
        group, = fit["sports"]["NBA"]["groups"]
        self.assertEqual(group["candidate_games"], MIN_TRAINING_GAMES)
        self.assertEqual(group["training_games"], MIN_TRAINING_GAMES)
        for number, options in ((20, {}), (60, {"source": "different"}), (60, {"revision": "official-v2"})):
            (frozen, _, _), capture = self.entry(number, fit=fit, **options)
            self.assertIsNone(frozen["game"]["split_candidate"]["markets"]["main"]["fit"])
        self.assertEqual(split_learning(training, observed=self.origin)["sports"]["NBA"]["matched_games"], 0)

    def test_only_the_consensus_is_used_when_book_rows_share_its_exact_contract(self):
        (frozen, _, _), capture = self.entry(0)
        game = frozen["game"]
        rows = game["betting_splits"]["markets"]
        row = rows[0]
        original = split_forecast(game, None, capture)
        rows.insert(0, {**row, "consensus": False, "provider": "sportsbook"})
        self.assertEqual(split_forecast(game, None, capture), original)
        rows.append({**row, "provider": "another-consensus"})
        self.assertIsNone(split_forecast(game, None, capture))

    def test_grading_revalidates_frozen_contract_and_authoritative_result(self):
        (frozen, grades, final), _ = self.entry(0, family="total")
        self.assertEqual(split_learning([(frozen, grades, final)])["sports"]["NBA"]["matched_games"], 1)
        tampered = deepcopy(frozen)
        tampered["game"]["markets"][0]["line"] = 211.5
        self.assertEqual(split_learning([(tampered, grades, final)])["sports"]["NBA"]["candidate_games"], 0)
        wrong_final = {**final, "home": {"id": "different"}}
        self.assertEqual(split_learning([(frozen, grades, wrong_final)])["sports"]["NBA"]["matched_games"], 0)
        push = {**final, "score": {"home": 100, "away": 100}}
        self.assertEqual(split_learning([(frozen, {**grades, "actual": push["score"]}, push)])["sports"]["NBA"]["matched_games"], 0)


if __name__ == "__main__":
    unittest.main()
