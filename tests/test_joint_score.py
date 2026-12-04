from datetime import datetime, timedelta, timezone
import unittest

import numpy as np

from pipeline.models.joint_score import (
    DRAWS, InsufficientHistory, _settlement_column, forecast_game, prepare_ratings,
)


class JointScoreTests(unittest.TestCase):
    start = datetime(2026, 12, 4, 22, tzinfo=timezone.utc)

    def sample(self, sport, center):
        rng = np.random.default_rng(51)
        history = []
        for index in range(220):
            away, home = rng.choice(16, 2, replace=False)
            history.append({
                "id": str(index),
                "sport": sport,
                "status": "final",
                "start": (self.start - timedelta(days=1 + index / 8)).isoformat(),
                "home": {"id": str(home)},
                "away": {"id": str(away)},
                "score": {"home": max(0, int(rng.normal(center + 2, 10))),
                          "away": max(0, int(rng.normal(center, 10)))},
            })
        game = {
            "id": "forecast", "sport": sport, "start": self.start.isoformat(),
            "away": {"id": "4"}, "home": {"id": "2"},
        }
        markets = [
            {"id": "winner", "family": "moneyline", "tie_payout": .5 if sport == "NFL" else None,
             "sides": [{"key": "home", "face": .62, "long": True}, {"key": "away", "face": .38}]},
            {"id": "spread", "family": "spread", "line": -3.5,
             "sides": [{"key": "home", "face": .53, "long": True}, {"key": "away", "face": .47}]},
            {"id": "total", "family": "total", "line": 2 * center + .5,
             "sides": [{"key": "over", "face": .54, "long": True}, {"key": "under", "face": .46}]},
        ]
        return game, history, markets

    def test_distributions_fit_each_sport_and_share_probabilities(self):
        for sport, points in (("NFL", 24), ("NBA", 111), ("CFB", 30), ("CBB", 71), ("WCBB", 69)):
            with self.subTest(sport=sport):
                game, history, markets = self.sample(sport, points)
                result = forecast_game(game, history, markets, {}, self.start - timedelta(minutes=15))
                self.assertEqual(len(result["simulation"]["away"]), DRAWS)
                self.assertAlmostEqual(sum(result["simulation"]["weights"]), 1)
                self.assertAlmostEqual(sum(result["win"].values()), 1)
                if sport != "NFL":
                    self.assertEqual(result["win"]["tie"], 0)
                scores = result["projected"]
                self.assertAlmostEqual(scores["away"] + scores["home"], scores["total"])
                self.assertAlmostEqual(scores["home"] - scores["away"], scores["margin"])
                self.assertLessEqual(result["markets"]["spread"]["home"]["blend"],
                                     result["markets"]["winner"]["home"]["blend"])
                self.assertAlmostEqual(result["markets"]["total"]["over"]["blend"] +
                                       result["markets"]["total"]["under"]["blend"], 1)
                self.assertGreater(result["training"]["effective_draws"], DRAWS / 3)

    def test_as_of_cutoff_excludes_future_score_and_later_stat_version(self):
        game, history, markets = self.sample("NBA", 112)
        as_of = self.start - timedelta(minutes=15)
        baseline = forecast_game(game, history, markets, {}, as_of)
        history += [
            {**history[0], "id": "future-game", "start": (self.start + timedelta(minutes=1)).isoformat()},
            {**history[0], "id": "late-revised", "observed_at": self.start.isoformat()},
            {**history[0], "id": "not-a-final", "status": "upcoming"},
        ]
        result = forecast_game(game, history, markets, {}, as_of)
        self.assertEqual(baseline["simulation"], result["simulation"])
        self.assertEqual(result["training"]["games"], 220)

    def test_nfl_tie_and_inclusive_settlement(self):
        away, home = np.asarray([21, 28, 21]), np.asarray([21, 24, 26])
        payout, ties = _settlement_column({"family": "moneyline", "tie_payout": .5},
                                         {"key": "home"}, away, home, (away, home), "NFL")
        np.testing.assert_array_equal(payout, [.5, 0, 1])
        np.testing.assert_array_equal(ties, [True, False, False])
        payout, _ = _settlement_column({"family": "total", "line": 42, "exact_rule": "no"},
                                       {"key": "under"}, away, home, (away, home), "NFL")
        np.testing.assert_array_equal(payout, [1, 0, 0])

    def test_unknown_exact_payout_abstains_and_known_payout_follows_long_side(self):
        away, home = np.asarray([20, 28]), np.asarray([22, 24])
        score = away, home
        market = {"family": "total", "line": 42}
        self.assertIsNone(_settlement_column(market, {"key": "under"}, away, home, score, "NFL"))
        market["exact_payout"] = 0.25
        payout, _ = _settlement_column(market, {"key": "under", "long": True}, away, home, score, "NFL")
        np.testing.assert_array_equal(payout, [0.25, 0])

    def test_dated_college_ratings_change_only_eligible_forecasts(self):
        game, history, markets = self.sample("WCBB", 67)
        as_of = self.start - timedelta(minutes=15)
        snapshot = {"source": "date-stamped team ratings", "observed_at": self.start.isoformat(),
                    "away": {"offense": 120, "defense": 88, "tempo": 72},
                    "home": {"offense": 89, "defense": 105, "tempo": 69}}
        too_late = forecast_game(game, history, markets, {"ratings": snapshot}, as_of)
        self.assertIsNone(too_late["training"]["efficiency_rating"])
        snapshot["observed_at"] = (self.start - timedelta(hours=6)).isoformat()
        known = forecast_game(game, history, markets, {"ratings": snapshot}, as_of)
        self.assertEqual(known["training"]["efficiency_rating"]["source"], snapshot["source"])
        self.assertGreater(known["independent_projected"]["away"], too_late["independent_projected"]["away"] + 5)

    def test_batch_fit_matches_direct_fit_and_uses_later_captured_conditions(self):
        game, history, markets = self.sample("CBB", 69)
        second = {**game, "id": "other game"}
        fit_at = self.start - timedelta(minutes=45)
        report_at = self.start - timedelta(minutes=42)
        captured = self.start - timedelta(minutes=40)
        shared = prepare_ratings([game, second], history, fit_at)
        baseline = forecast_game(second, history, markets, {}, fit_at)
        reused = forecast_game(second, history, markets, {}, fit_at, ratings=shared)
        self.assertEqual(baseline, reused)
        conditions = {"ratings": {"source": "dated league ratings", "observed_at": report_at.isoformat(),
                                  "away": {"offense": 117, "defense": 90, "tempo": 70},
                                  "home": {"offense": 90, "defense": 110, "tempo": 72}}}
        later = forecast_game(second, history, markets, conditions, captured, ratings=shared)
        self.assertEqual(later["training"]["fit_as_of"], fit_at.isoformat())
        self.assertEqual(later["training"]["efficiency_rating"]["observed_at"], report_at.isoformat())

    def test_requires_observed_training(self):
        game, _history, markets = self.sample("WCBB", 69)
        with self.assertRaises(InsufficientHistory):
            forecast_game(game, [], markets, {}, self.start)


if __name__ == "__main__":
    unittest.main()
