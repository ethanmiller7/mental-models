from copy import deepcopy
from datetime import UTC, datetime, timedelta
import unittest

from pipeline.common import stamp
from pipeline.ledger.flow_learning import flow_forecast
from pipeline.ledger.split_learning import (JOINT_VERSION, MIN_TEST_GAMES, MIN_TRAINING_GAMES, split_forecast, split_learning)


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

    def joint_entry(self, number, *, fit=None, market_probability=.51, **options):
        entry, capture = self.entry(number, **options)
        game = entry[0]["game"]
        market = game["markets"][0]
        market["sides"][0]["face"], market["sides"][1]["face"] = market_probability, 1 - market_probability
        for side in game["betting_splits"]["markets"][0]["sides"]:
            side["handle"] = side["tickets"]
        common = {"version": 1, "kind": "event", "game_id": game["id"], "sport": game["sport"],
                  "scheduled_start": game["start"]}
        contract = {"market_id": "main", "slug": market["slug"], "family": market["family"], "line": market["line"],
                    "sides": {"long": market["sides"][1]["key"], "short": market["sides"][0]["key"]},
                    "state": "MARKET_STATE_OPEN", "quote_source": "event_best_bid_offer"}
        long_midpoint = 1. - market_probability
        opening_midpoint = long_midpoint + (.15 if number % 2 == 0 else -.15)
        observations = [{**common, "observed_at": stamp(at), "markets": {"main": {
            **contract, "bid": midpoint - .02, "ask": midpoint + .02, "quoted_at": stamp(at)}}}
            for at, midpoint in ((capture - timedelta(minutes=9), opening_midpoint), (capture, long_midpoint))]
        game["flow_candidate"] = flow_forecast(game, observations, {}, capture)
        game["split_candidate"] = split_forecast(game, fit, capture)
        return entry, capture

    def test_joint_fit_compares_the_split_only_model_on_identical_future_games(self):
        training = [self.joint_entry(number)[0] for number in range(MIN_TRAINING_GAMES)]
        report = split_learning(training + [self.entry(68)[0], training[0]])
        split, = report["sports"]["NBA"]["groups"]
        joint, = report["split_and_move"]["sports"]["NBA"]["groups"]
        self.assertEqual(report["split_and_move"]["version"], JOINT_VERSION)
        self.assertEqual(split["candidate_games"], MIN_TRAINING_GAMES + 1)
        self.assertIsNone(split["latest_fit"])
        self.assertEqual(joint["training_games"], MIN_TRAINING_GAMES)
        self.assertEqual(joint["candidate_games"], MIN_TRAINING_GAMES)
        self.assertGreater(joint["latest_fit"]["move_weight"], 0.)
        self.assertEqual(joint["latest_fit"]["split_only_weight"], 0.)
        self.assertEqual(joint["gate_games"], 0)
        future = [self.joint_entry(number, fit=report, market_probability=.40 if number == 20 else .51)[0]
                  for number in range(MIN_TRAINING_GAMES, MIN_TRAINING_GAMES + MIN_TEST_GAMES)]
        result, = split_learning(training + future)["split_and_move"]["sports"]["NBA"]["groups"]
        self.assertEqual(result["gate_games"], MIN_TEST_GAMES)
        self.assertEqual(result["status"], "eligible_for_review")
        self.assertEqual(result["prospective"]["settled_contracts"], MIN_TEST_GAMES)
        scored = result["prospective"]["metrics"]
        self.assertEqual(scored.keys(), {"live", "candidate", "polymarket", "split_only"})
        self.assertEqual(scored["split_only"], scored["live"])
        self.assertLess(scored["candidate"]["brier"], scored["split_only"]["brier"])
        self.assertLess(scored["candidate"]["log_loss"], scored["polymarket"]["log_loss"])
        self.assertEqual(result["prospective"]["large_gaps"]["settled_games"], 1)

    def test_joint_receipts_reject_mismatched_movement_and_remain_prospective(self):
        (frozen, grades, final), capture = self.joint_entry(0)
        game = frozen["game"]
        self.assertIn("joint", game["split_candidate"]["markets"]["main"])
        for key, value in (("slug", "different-contract"), ("line", 2.5), ("revision", "different-version")):
            wrong = deepcopy(game)
            wrong["flow_candidate"]["markets"]["main"][key] = value
            self.assertNotIn("joint", split_forecast(wrong, None, capture)["markets"]["main"])
        wrong = deepcopy(game)
        wrong["flow_candidate"]["markets"]["main"]["signals"]["move"]["observed_at"] = stamp(capture + timedelta(seconds=1))
        self.assertNotIn("joint", split_forecast(wrong, None, capture)["markets"]["main"])
        altered = split_learning([({**frozen, "game": wrong}, grades, final)])
        self.assertEqual(altered["split_and_move"]["sports"]["NBA"]["candidate_games"], 0)
        old = deepcopy(frozen)
        del old["game"]["split_candidate"]["joint_version"], old["game"]["split_candidate"]["markets"]["main"]["joint"]
        legacy = split_learning([(old, grades, final)])
        self.assertEqual(legacy["sports"]["NBA"]["matched_games"], 1)
        self.assertEqual(legacy["split_and_move"]["sports"]["NBA"]["matched_games"], 0)

    def test_later_splits_preserve_the_official_freeze_clock_and_cutoff(self):
        (frozen, grades, final), capture = self.joint_entry(0)
        game = frozen["game"]
        available_at = capture + timedelta(minutes=1)
        game["betting_splits"]["observed_at"] = stamp(available_at)
        self.assertIsNone(split_forecast(game, None, capture))
        trial = split_forecast(game, None, capture, available_at=available_at)
        self.assertEqual(trial["captured_at"], frozen["captured_at"])
        self.assertEqual(trial["available_at"], available_at.isoformat())
        self.assertIn("joint", trial["markets"]["main"])
        self.assertIsNone(split_forecast(game, None, capture, available_at=capture + timedelta(minutes=6)))
        game["split_candidate"] = trial
        self.assertEqual(split_learning([(frozen, grades, final)])["split_and_move"]["sports"]["NBA"]["matched_games"], 1)
        early = split_learning([(frozen, grades, final)], observed=capture)
        self.assertEqual(early["split_and_move"]["sports"]["NBA"]["candidate_games"], 0)

    def test_joint_fit_rejects_future_results_other_sources_and_other_revisions(self):
        training = [self.joint_entry(number, delayed=30)[0] for number in range(MIN_TRAINING_GAMES)]
        fit = split_learning(training)
        for number, options in ((20, {}), (60, {"source": "other-draftkings-pool"}), (60, {"revision": "next"})):
            (frozen, _, _), _ = self.joint_entry(number, fit=fit, **options)
            self.assertIsNone(frozen["game"]["split_candidate"]["markets"]["main"]["joint"]["fit"])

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
