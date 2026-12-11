from copy import deepcopy
from datetime import datetime, timedelta, timezone
import unittest

from pipeline.common import instant, stamp
from pipeline.ledger.rebuild_learning import MIN_TRAINING_GAMES, rebuild_forecast, rebuild_learning


class RebuildLearningTest(unittest.TestCase):
    origin = datetime(2026, 9, 1, 0, tzinfo=timezone.utc)

    def entry(self, index, *, winner=False, market_price=.64, release=None, revision="current-v1",
              prop=False, fair=False, extra=False, protected=False):
        fixture = str(index)
        start = self.origin + timedelta(days=index)
        captured = stamp(start - timedelta(minutes=20))
        known = stamp(release or start + timedelta(hours=3))
        if prop:
            keys, category, family, source = ("yes", "no"), "player_props", "points", "verified_game_end_stats"
        else:
            keys, category, family, source = ("home", "away"), "game_lines", "moneyline", "verified_final_score"
        markets = []
        grades = {"recorded_at": known, "verified_final": True, "game_id": fixture, "sport": "NBA",
                  "actual": {"home": 16 if winner else 10, "away": 14}, "markets": {}}
        for market_id in (["over-1", "over-2"] if extra else ["one"]):
            market = {"id": market_id, "family": family, "category": category, "main": True,
                      "model_revision": revision, "quote": {"status": "two_sided"}, "quoted_at": captured,
                      "sides": [{"key": keys[0], "model": .82, "face": market_price, "long": True,
                                 "forecasts": {"independent": .72}},
                                {"key": keys[1], "model": .18, "face": None if market_price is None else 1 - market_price,
                                 "long": False, "forecasts": {"independent": .28}}]}
            if fair:
                market["no_participation_rule"] = "fair_market"
            if protected:
                market["protected"] = True
            markets.append(market)
            grades["markets"][market_id] = {"market_id": market_id, "source": source, "recorded_at": known,
                                             "sides": {key: {"grade": "WIN" if value else "LOSS", "payout": int(value)}
                                                       for key, value in zip(keys, (winner, not winner))}}
        game = {"id": fixture, "sport": "NBA", "start": stamp(start), "home": {"id": "A"}, "away": {"id": "B"},
                "markets": markets}
        frozen = {"game": game, "game_id": fixture, "sport": "NBA", "status": "FROZEN", "captured_at": captured,
                  "cutoff": stamp(start - timedelta(minutes=15)), "scheduled_start": stamp(start)}
        final = {"id": fixture, "sport": "NBA", "status": "final", "start": stamp(start), "home": game["home"], "away": game["away"],
                 "score": grades["actual"], "observed_at": known}
        return frozen, grades, final

    def group(self, entries):
        row, = rebuild_learning(entries)["sports"]["NBA"]["groups"]
        return row

    def test_fits_from_verified_games_and_tests_only_later_exact_contracts(self):
        before = [self.entry(i, winner=i % 2 == 0, market_price=None) for i in range(MIN_TRAINING_GAMES)]
        later = [self.entry(i, market_price=.8) for i in range(MIN_TRAINING_GAMES, MIN_TRAINING_GAMES + 20)]
        row = self.group(reversed(before + later))
        self.assertEqual(row["training_games"], 70)
        self.assertEqual(row["latest_fit"]["games"], 70)
        self.assertLess(row["latest_fit"]["exponent"], 1)
        self.assertEqual(row["status"], "better_in_replay")
        self.assertEqual((row["matched_games"], row["evaluated_games"], row["evaluated_contracts"]), (20, 20, 20))
        self.assertLess(row["metrics"]["candidate"]["brier"], row["metrics"]["live"]["brier"])

    def test_unavailable_results_cannot_leak_into_replay(self):
        delayed = self.origin + timedelta(days=MIN_TRAINING_GAMES + 1)
        before = [self.entry(i, winner=i % 2 == 0, release=delayed) for i in range(MIN_TRAINING_GAMES)]
        row = self.group(before + [self.entry(MIN_TRAINING_GAMES)])
        # The results are all available for a future fit. At the tested pregame
        # cutoff, however, none of those previous scores had been verified.
        self.assertEqual(row["latest_fit"]["games"], 51)
        self.assertEqual(row["evaluated_games"], 0)
        self.assertIsNone(row["metrics"]["live"]["brier"])
        as_of = rebuild_learning(before, observed=delayed - timedelta(seconds=1))
        self.assertEqual(as_of["sports"]["NBA"]["groups"], [])

    def test_independent_learner_and_exact_contract_counts_for_props(self):
        def rows(market_price):
            return [self.entry(i, winner=i % 2 == 0, prop=True, fair=True, extra=True, market_price=market_price)
                    for i in range(MIN_TRAINING_GAMES + 8)]

        first, second = self.group(rows(.55)), self.group(rows(.8))
        self.assertEqual(first["latest_fit"], second["latest_fit"])
        self.assertEqual(first["metrics"]["candidate"], second["metrics"]["candidate"])
        self.assertNotEqual(first["metrics"]["polymarket"], second["metrics"]["polymarket"])
        self.assertEqual(first["evaluated_games"], 8)
        self.assertEqual(first["evaluated_contracts"], 16)
        self.assertEqual(first["large_gaps"]["settled_games"], 8)
        self.assertEqual(second["large_gaps"]["settled_games"], 0)

    def test_revision_and_settlement_cannot_be_reused_across_cohorts(self):
        older = [self.entry(i, winner=i % 2 == 0) for i in range(MIN_TRAINING_GAMES)]
        fresh = self.entry(MIN_TRAINING_GAMES, revision="next-v2")
        wrong_team = self.entry(MIN_TRAINING_GAMES + 1, revision="next-v2")
        wrong_team[2]["home"] = {"id": "unexpected"}
        wrong_grade = self.entry(MIN_TRAINING_GAMES + 2, revision="next-v2")
        wrong_grade[1]["markets"]["one"]["sides"]["home"] = {"grade": "PUSH", "payout": .5}
        protected = self.entry(MIN_TRAINING_GAMES + 3, prop=True, protected=True)
        result = rebuild_learning(older + [fresh, wrong_team, wrong_grade, protected])["sports"]["NBA"]
        old_group, new_group = result["groups"]
        self.assertEqual(old_group["latest_fit"]["games"], 50)
        self.assertEqual(new_group["training_games"], 1)
        self.assertIsNone(new_group["latest_fit"])
        self.assertEqual(result["evaluated_games"], 0)

    def test_only_exact_prefreeze_receipts_are_graded_prospectively(self):
        historical = [self.entry(i, winner=i % 2 == 0, prop=True, fair=True, extra=True)
                      for i in range(MIN_TRAINING_GAMES)]
        learned = rebuild_learning(historical)
        next_entry = self.entry(MIN_TRAINING_GAMES, prop=True, fair=True, extra=True)
        frozen = next_entry[0]
        receipt = rebuild_forecast(frozen["game"], learned, frozen["captured_at"])
        self.assertEqual(len(receipt["markets"]), 2)
        self.assertEqual(self.group(historical + [next_entry])["prospective"]["settled_games"], 0)

        frozen["game"]["rebuild_candidate"] = receipt
        pending = rebuild_learning(historical + [(frozen, None, None)])["sports"]["NBA"]
        self.assertEqual(pending["candidate_games"], 1)
        self.assertEqual(pending["prospective_games"], 0)
        result = rebuild_learning(historical + [next_entry])["sports"]["NBA"]
        row, = result["groups"]
        self.assertEqual(result["candidate_games"], 1)
        self.assertEqual(result["prospective_games"], 1)
        self.assertEqual(row["prospective"]["settled_contracts"], 2)
        self.assertEqual(row["prospective"]["metrics"], row["metrics"])

        changed = deepcopy(next_entry)
        changed[0]["game"]["markets"][0]["line"] = 25.5
        changed[0]["game"]["rebuild_candidate"]["markets"]["over-2"]["side"] = "no"
        self.assertEqual(self.group(historical + [changed])["prospective"]["settled_games"], 0)

    def test_receipts_are_revision_bound_past_only_and_price_blind(self):
        historical = [self.entry(i, winner=i % 2 == 0, prop=True, fair=True) for i in range(MIN_TRAINING_GAMES)]
        learned = rebuild_learning(historical)
        frozen = self.entry(MIN_TRAINING_GAMES, prop=True, fair=True)[0]
        receipt = rebuild_forecast(frozen["game"], learned, frozen["captured_at"])
        repriced = deepcopy(frozen["game"])
        repriced["markets"][0]["sides"][0].update(face=.1, model=.78)
        repriced["markets"][0]["sides"][1].update(face=.9, model=.22)
        self.assertEqual(receipt, rebuild_forecast(repriced, learned, frozen["captured_at"]))
        repriced["markets"][0]["model_revision"] = "new-revision"
        self.assertIsNone(rebuild_forecast(repriced, learned, frozen["captured_at"]))

        late_capture = instant(frozen["cutoff"]) + timedelta(seconds=1)
        self.assertIsNone(rebuild_forecast(frozen["game"], learned, late_capture))
        learned["sports"]["NBA"]["groups"][0]["latest_fit"]["trained_through"] = frozen["captured_at"]
        self.assertIsNone(rebuild_forecast(frozen["game"], learned, frozen["captured_at"]))
