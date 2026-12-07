from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from pipeline.common import stamp
from pipeline.models.joint_score import _build_joint_market_tilt
from pipeline.models.settings import SPORTS
from pipeline.models.shadow import ENSEMBLE_VERSION, forecast_shadow


class LineEnsembleTests(unittest.TestCase):
    start = datetime(2026, 12, 8, 20, tzinfo=timezone.utc)
    cutoff = start - timedelta(minutes=15)

    @staticmethod
    def draws(home):
        away, home = np.full(4, 100), np.asarray(home)
        return away, home, (away, home)

    def markets(self, chance):
        cases = (("moneyline", "home", "away", {}),
                 ("spread", "home", "away", {"line": -1, "exact_payout": .5}),
                 ("total", "over", "under", {"line": 203, "exact_payout": .5}))
        return [{"id": family, "family": family, "quoted_at": stamp(self.cutoff), **contract,
                 "sides": [{"key": short, "face": 1 - chance, "long": False},
                           {"key": long, "face": chance, "long": True}]}
                for family, long, short, contract in cases]

    def forecast(self, sport, markets, *, adjusted_pace=100., verified_roles=False, total_only=False):
        game = {"id": "1", "start": stamp(self.start)}
        ratings = SimpleNamespace(sport=sport, rules=SPORTS[sport])
        changed = SimpleNamespace(sport=sport, rules=SPORTS[sport]) if verified_roles else ratings
        _, live = _build_joint_market_tilt(markets, *self.draws([97, 99, 101, 103]), sport, {})
        wind = {"wind_roof_totals": {"means": np.asarray([50, 50]), "families": {"total"}}} if total_only else {}

        def scores(_, __, ___, scenario, means, ____, _____):
            if means[0] == 50:
                return self.draws([50, 50, 50, 50])
            if scenario is changed and verified_roles:
                return self.draws([101, 102, 103, 107])
            return self.draws([98, 101, 103, 105])

        with (patch("pipeline.models.shadow.matchup_means", return_value=(np.asarray([100, 100]), 100.)),
              patch("pipeline.models.shadow.apply_rating_snapshot", return_value=(np.asarray([100, 100]), 100., {})),
              patch("pipeline.models.shadow._recent_pace", return_value=adjusted_pace),
              patch("pipeline.models.shadow._recent_availability", return_value=changed),
              patch("pipeline.models.shadow.sport_inputs", return_value=wind),
              patch("pipeline.models.shadow._simulation", side_effect=scores)):
            return forecast_shadow(game, markets, {}, [], {}, self.cutoff, ratings, {"markets": live})

    def test_same_joint_weights_and_probabilities_at_different_prices(self):
        first = self.forecast("NFL", self.markets(.51), adjusted_pace=104., verified_roles=True, total_only=True)
        second = self.forecast("NFL", self.markets(.67), adjusted_pace=104., verified_roles=True, total_only=True)
        earlier = first["ensemble"]
        later = second["ensemble"]
        self.assertEqual(earlier["version"], ENSEMBLE_VERSION)
        self.assertEqual(earlier["status"], "ensemble")
        self.assertEqual(earlier["weights"], {"independent_base": .70, "pace": .15, "availability": .15})
        self.assertEqual(later["weights"], earlier["weights"])
        self.assertIn("wind_roof_totals", first["experiment"]["markets"]["total"]["variants"])
        for family, probability in (("moneyline", .6125), ("spread", .4875), ("total", .20)):
            with self.subTest(family=family):
                old, new = earlier["markets"][family], later["markets"][family]
                self.assertEqual(old["quoted_at"], stamp(self.cutoff))
                self.assertEqual(old["candidate"], new["candidate"])
                self.assertAlmostEqual(old["candidate"], probability)
                self.assertEqual(old["polymarket"], .51)
                self.assertEqual(new["polymarket"], .67)
                self.assertNotEqual(old["live"], new["live"])
                self.assertAlmostEqual(sum(row["candidate"] for row in old["side_candidates"].values()), 1.)
                self.assertEqual(old["candidate"], old["side_candidates"][old["side"]]["candidate"])

    def test_baseline_only_keeps_evidence_without_candidate(self):
        for sport in SPORTS:
            with self.subTest(sport=sport):
                receipt = self.forecast(sport, self.markets(.51), total_only=True)["ensemble"]
                self.assertEqual(receipt["status"], "baseline_only")
                self.assertEqual(receipt["weights"], {"independent_base": 1.})
                market = receipt["markets"]["moneyline"]
                self.assertEqual(market["independent_base"], .5)
                self.assertIsNone(market["candidate"])
                self.assertIsNone(receipt["markets"]["total"]["candidate"])

    def test_unquoted_game_and_missing_opposite_price_remain_explicit(self):
        unquoted = self.forecast("CFB", [], adjusted_pace=104.)["ensemble"]
        self.assertEqual(unquoted["status"], "ensemble")
        self.assertEqual(unquoted["markets"], {})

        markets = self.markets(.51)
        markets[0]["sides"][0]["face"] = None
        receipt = self.forecast("CFB", markets, adjusted_pace=104.)["ensemble"]
        self.assertEqual(set(receipt["markets"]["moneyline"]["side_candidates"]), {"home"})


if __name__ == "__main__":
    unittest.main()
