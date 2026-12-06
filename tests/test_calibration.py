from datetime import datetime, timedelta, timezone
import unittest

from pipeline.common import stamp
from pipeline.ledger.metrics import HOLDOUT_GAMES, TRAINING_GAMES, fit_parameters
from pipeline.ledger.prop_calibration import PROP_VERSIONS, fit_prop_calibration, price_prop, prop_parameters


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

    def test_props_withhold_model_price_until_validated(self):
        market = {"family": "touchdowns_scored", "sides": [
            {"key": "yes", "long": True, "face": .015}, {"key": "no", "face": .985},
        ]}
        forecast = {"sides": {"yes": .37, "no": .63}, "independent_sides": {"yes": .394, "no": .606}}
        values, status = price_prop(market, forecast, {}, "NFL")
        self.assertEqual(status, "calibration_pending")
        self.assertEqual(values["yes"], {"raw": .015, "recalibrated": .015, "independent": .394, "prop_estimate": .37,
                                         "prop_version": PROP_VERSIONS["NFL"]})
        self.assertEqual(values["no"]["raw"], .985)
        market["sides"][0].pop("face")
        values, status = price_prop(market, forecast, {}, "NFL")
        self.assertEqual(status, "quote_unavailable")
        self.assertNotIn("blend", values["no"])

    def test_large_edge_requires_separate_holdout_evidence(self):
        market = {"family": "rebounds", "sides": [
            {"key": "yes", "long": True, "face": .5}, {"key": "no", "face": .5},
        ]}
        forecast = {"sides": {"yes": .85, "no": .15}}
        parameters = {"rebounds": {"alpha": 0, "beta": 1}}
        values, status = price_prop(market, forecast, parameters, "NBA")
        self.assertEqual(status, "large_edge_unverified")
        self.assertTrue(all("blend" not in side for side in values.values()))

        parameters["rebounds"]["beta"] = .5
        values, status = price_prop(market, forecast, parameters, "NBA")
        self.assertEqual(status, "calibrated")
        self.assertGreater(values["yes"]["blend"], .5)
        self.assertLess(values["yes"]["blend"], .8)

        parameters["rebounds"].update(beta=1, large_edge_validated=True)
        values, status = price_prop(market, forecast, parameters, "NBA")
        self.assertEqual(status, "calibrated")
        self.assertAlmostEqual(values["yes"]["blend"], .85)
        self.assertAlmostEqual(values["no"]["blend"], .15)

    def test_prop_fit_uses_only_versioned_estimates_and_counts_matches(self):
        rows = self.rows()
        for row in rows:
            row.update(category="player_props", family="pass_attempts")
            forecasts = row["forecasts"]
            row["forecasts"] = {"raw": forecasts["raw"], "prop_estimate": forecasts["independent"],
                                "prop_version": PROP_VERSIONS["NFL"]}
        stale = {"versions": {"NFL": "earlier"}, "parameters": {"NFL": {"pass_attempts": {"alpha": 0, "beta": 1}}}}
        self.assertEqual(prop_parameters(stale, "NFL"), {})
        rows[0]["forecasts"]["prop_version"] = "earlier"
        self.assertEqual(fit_prop_calibration(rows, observed=self.observed, previous=stale)["parameters"], {})
        rows[0]["forecasts"]["prop_version"] = PROP_VERSIONS["NFL"]
        fitted = fit_prop_calibration(rows, observed=self.observed, previous=stale)
        parameters = prop_parameters(fitted, "NFL")["pass_attempts"]
        self.assertGreater(parameters["beta"], 0)
        self.assertFalse(parameters["large_edge_validated"])


if __name__ == "__main__":
    unittest.main()
