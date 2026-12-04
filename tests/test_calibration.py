from datetime import datetime, timedelta, timezone
import unittest

from pipeline.common import stamp
from pipeline.ledger.metrics import HOLDOUT_GAMES, TRAINING_GAMES, fit_parameters
from pipeline.stages import _prop_forecasts


class CalibrationTest(unittest.TestCase):
    first = datetime(2026, 9, 1, tzinfo=timezone.utc)
    observed = datetime(2026, 12, 4, tzinfo=timezone.utc)

    def rows(self, *, reverse_holdout=False):
        records = []
        for index in range(TRAINING_GAMES + HOLDOUT_GAMES):
            captured = self.first + timedelta(days=index)
            won = index % 2 == 0
            predicted_win = not won if reverse_holdout and index >= TRAINING_GAMES else won
            records.append({"sport": "NFL", "family": "total", "game_id": str(index), "market_id": str(index),
                            "primary": True, "grade": "WIN" if won else "LOSS",
                            "freeze": {"status": "FROZEN", "captured_at": stamp(captured)},
                            "settled_at": stamp(captured + timedelta(hours=4)),
                            "forecasts": {"raw": .5, "recalibrated": .5, "blend": .5,
                                          "independent": .85 if predicted_win else .15}})
        return records

    def test_validated_challenger_promotes_once(self):
        rows = self.rows()
        fitted, audits = fit_parameters(rows, observed=self.observed)
        parameters = fitted["NFL"]["total"]
        self.assertGreater(parameters["beta"], 0)
        self.assertNotIn("market_slope", parameters)
        self.assertEqual(audits["NFL"]["total"]["blend"], "promoted")
        self.assertEqual(audits["NFL"]["total"]["training_games"], TRAINING_GAMES)
        self.assertEqual(audits["NFL"]["total"]["holdout_games"], HOLDOUT_GAMES)
        repeated = fit_parameters(rows, observed=self.observed + timedelta(days=7), previous=fitted,
                                  previous_audits=audits)
        self.assertEqual(repeated, (fitted, audits))

    def test_failed_holdout_retains_active_parameters(self):
        previous = {"NFL": {"total": {"alpha": .1, "beta": .2, "n": 70}}}
        rows = self.rows(reverse_holdout=True)
        fitted, audits = fit_parameters(rows, observed=self.observed, previous=previous)
        self.assertEqual(fitted, previous)
        self.assertEqual(audits["NFL"]["total"]["blend"], "retained")
        repeated = fit_parameters(self.rows(), observed=self.observed + timedelta(days=7), previous=fitted,
                                  previous_audits=audits)
        self.assertEqual(repeated, (fitted, audits))

    def test_training_counts_games_and_excludes_ungraded_late_results(self):
        rows = self.rows()
        rows[0]["settled_at"] = rows[TRAINING_GAMES]["settled_at"]
        rows[1]["grade"] = "PENDING"
        rows.extend({**rows[2], "market_id": f"extra-{index}"} for index in range(100))
        self.assertEqual(fit_parameters(rows, observed=self.observed), ({}, {}))

    def test_market_only_recalibration_preserves_prop_model_and_handles_missing_price(self):
        yes = {"key": "yes", "long": True, "face": 0.0}
        no = {"key": "no", "face": 1.0}
        market = {"family": "points", "sides": [yes, no]}
        forecast = {"sides": {"no": .7}, "independent_sides": {"no": .6}}
        parameters = {"points": {"market_intercept": 0, "market_slope": 1, "n": TRAINING_GAMES}}

        priced = _prop_forecasts(market, no, forecast, parameters)
        self.assertAlmostEqual(priced["recalibrated"], .999)
        self.assertEqual(priced["blend"], .7)
        yes.pop("face")
        unpriced = _prop_forecasts(market, no, forecast, parameters)
        self.assertEqual(unpriced, {"raw": 1.0, "independent": .6, "blend": .7})


if __name__ == "__main__":
    unittest.main()
