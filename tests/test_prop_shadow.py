from collections import Counter
from datetime import datetime, timedelta, timezone
from random import Random
import unittest

from pipeline.common import stamp
from pipeline.models.prop_shadow import VERSION, _allocate, _nfl_budgets, _nfl_sample, forecast_prop_shadow, prop_shadow_scorecard


class PropShadowTests(unittest.TestCase):
    tip = datetime(2026, 12, 5, 22, tzinfo=timezone.utc)
    captured = tip - timedelta(minutes=25)

    def nba_fixture(self):
        game = {"id": "test", "sport": "NBA", "start": stamp(self.tip), "away": {"id": "a"}, "home": {"id": "h"}}
        roster = [{"id": str(i), "team_id": "a", "name": f"Rotation {i}", "participated": True,
                   "starter": i < 5, "position": "G", "stats": {"minutes": 35 if i < 5 else 18,
                   "points": 22, "rebounds": 5, "assists": 6}} for i in range(9)]
        history = [{"id": str(day), "sport": "NBA", "start": stamp(self.tip - timedelta(days=day)),
                    "status": "final", "players": roster} for day in range(1, 10)]
        prop = {"id": "p", "category": "player_props", "player_id": "1", "player_name": "Rotation 1",
                "player_team": "away", "family": "pra", "line": 26, "operator": "ge",
                "quoted_at": stamp(self.captured - timedelta(minutes=1)),
                "sides": [{"key": "yes", "long": True, "face": .41}]}
        live = [{**prop, "sides": [{**prop["sides"][0], "model": .67, "forecasts": {"recalibrated": .43}}]}]
        draws = {"away": [108, 114], "home": [112, 116], "weights": [.6, .4]}
        return game, roster, history, prop, live, draws

    def test_nba_requires_point_in_time_rotation_and_preserves_exact_market(self):
        game, roster, history, prop, live, draws = self.nba_fixture()
        lineup = {"team_id": "a", "confirmed": True, "starters": roster[:5], "source": "verified-lineup",
                  "published_at": stamp(self.captured - timedelta(minutes=4)),
                  "observed_at": stamp(self.captured + timedelta(minutes=1))}
        output = forecast_prop_shadow(game, [prop], {"lineups": [lineup]}, history, self.captured, draws, live)
        row = output["markets"]["p"]
        self.assertEqual(row["role"], "starter")
        self.assertIsNone(row["lineup_confirmed_at"])
        self.assertEqual(row["live"], .67)
        self.assertEqual(row["polymarket"], .41)
        self.assertEqual(row["calibrated_midpoint"], .43)
        self.assertLessEqual(abs(row["challenger"] - .41), abs(row["unshrunk"] - .41))
        lineup["observed_at"] = stamp(self.captured - timedelta(minutes=1))
        observed = forecast_prop_shadow(game, [prop], {"lineups": [lineup]}, history, self.captured, draws, live)
        self.assertEqual(observed["markets"]["p"]["lineup_confirmed_at"], lineup["observed_at"])
        self.assertEqual(observed, forecast_prop_shadow(game, [prop], {"lineups": [lineup]}, history,
                                                        self.captured, draws, live))
        self.assertIsNone(forecast_prop_shadow(game, [prop], {}, history, self.tip, draws, live))
        incomplete = [{**record, "players": roster[:3]} for record in history]
        self.assertEqual(forecast_prop_shadow(game, [prop], {}, incomplete, self.captured, draws, live)["markets"], {})

    def test_future_out_report_cannot_change_current_rotation(self):
        game, _, history, prop, live, draws = self.nba_fixture()
        report = {"name": prop["player_name"], "id": prop["player_id"], "team_id": "a", "play_probability": 0,
                  "status": "Out", "source": "verified-report", "reported_at": stamp(self.captured + timedelta(minutes=1))}
        available = forecast_prop_shadow(game, [prop], {"injuries": [report]}, history, self.captured, draws, live)
        self.assertIn("p", available["markets"])
        report["reported_at"] = stamp(self.captured - timedelta(minutes=1))
        unavailable = forecast_prop_shadow(game, [prop], {"injuries": [report]}, history, self.captured, draws, live)
        self.assertEqual(unavailable["markets"], {})
        self.assertEqual(unavailable["availability"], [report["reported_at"]])

    def test_nfl_opportunity_totals_and_pass_catch_counts_are_conserved(self):
        allocation, unknown = _allocate(Random(1), 35, {"a": 15, "b": 10}, 40)
        self.assertEqual(sum(allocation.values()) + unknown, 35)
        self.assertGreater(unknown, 0)
        stats = {"pass_completions": 20, "receiving_yards": 65, "receptions": 5, "targets": 7}
        models = {name: {"means": stats, "rng": Random(i), "play": 1, "limited": 0} for i, name in enumerate(("qb", "wr", "rb"))}
        historical_usage = {"qb": (36, 0, 4), "wr": (0, 24, 0), "rb": (0, 6, 21)}
        for seed in range(10):
            simulation = _nfl_sample(Random(seed), models, historical_usage, dict.fromkeys(models, "home"), 1,
                                     {"home": 24, "away": 24}, {"home": [(36, 30, 25)]})
            totals = Counter()
            for box, _, _ in simulation.values():
                self.assertLessEqual(box["receptions"], box["targets"])
                self.assertLessEqual(box["pass_completions"], box["pass_attempts"])
                totals.update(box)
            self.assertEqual(totals["pass_completions"], totals["receptions"])
            self.assertLessEqual(totals["targets"], totals["pass_attempts"])
            self.assertLessEqual(totals["pass_attempts"] + totals["rushing_attempts"], 95)

    def test_nfl_team_budget_requires_verified_pass_run_and_target_history(self):
        game = {"away": {"id": "away"}, "home": {"id": "home"}}
        roster = [{"id": str(i), "team_id": "home", "participated": True,
                   "stats": {"targets": 5}} for i in range(6)]
        samples = [{"id": str(day), "sport": "NFL", "status": "final", "start": stamp(self.tip - timedelta(days=day)),
                    "away": {"id": "other"}, "home": {"id": "home", "stats": {"pass_attempts": 35, "rushing_attempts": 24}},
                    "players": roster} for day in range(1, 5)]
        self.assertEqual(_nfl_budgets(game, samples, self.captured), {"home": [(35, 30, 24)] * 4})
        samples[0]["observed_at"] = stamp(self.tip)
        self.assertEqual(_nfl_budgets(game, samples, self.captured), {})

    def test_scorecard_weights_one_game_and_checks_settlement_payout(self):
        game, _, _, prop, _, _ = self.nba_fixture()
        prediction = {"family": "pra", "side": "yes", "challenger": .55, "live": .60,
                      "calibrated_midpoint": .49, "polymarket": .50}
        bets = {"p": prediction, "other": {**prediction, "challenger": .58}}
        game["markets"] = [prop, {**prop, "id": "other"}]
        game["prop_shadow"] = {"version": VERSION, "captured_at": stamp(self.captured), "markets": bets}
        receipt = {"game": game, "status": "FROZEN", "captured_at": stamp(self.captured)}
        row = {"market_id": "p", "id": "test:p:yes", "primary": True, "settled_at": stamp(self.tip + timedelta(hours=2)),
               "model": .60, "face": .50, "family": "pra", "payout": 1.0, "grade": "WIN"}
        other = {**row, "id": "test:other:yes", "market_id": "other", "payout": .5, "grade": "SPLIT"}
        score = prop_shadow_scorecard([(receipt, [row, other])])[0]
        self.assertEqual(score["games"], 1)
        self.assertEqual(score["settled_markets"], 2)
        self.assertEqual(score["versus"]["polymarket"]["games"], 1)
        self.assertAlmostEqual(score["versus"]["polymarket"]["brier_improvement"], .5 ** 2 - .45 ** 2)
        self.assertAlmostEqual(score["versus"]["polymarket"]["cash_payout_mse_improvement"], (.5 ** 2 - .45 ** 2 - .08 ** 2) / 2)


if __name__ == "__main__":
    unittest.main()
