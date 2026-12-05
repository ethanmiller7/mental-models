from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from pipeline.common import stamp
from pipeline.models.settings import SPORTS
from pipeline.models.shadow import (EXPERIMENT_VERSION, MIN_GAMES, VERSION, _recent_availability, _recent_pace,
                                    forecast_shadow, shadow_experiments, shadow_scorecard)


class ShadowTests(unittest.TestCase):
    start = datetime(2026, 12, 5, 22, tzinfo=timezone.utc)
    cutoff = start - timedelta(minutes=15)

    def test_recent_pace_uses_reconstructed_box_score_and_ignores_late_observation(self):
        game = {"id": "upcoming", "away": {"id": "1"}, "home": {"id": "2"}}
        history = [{"id": str(days), "status": "final", "start": stamp(self.start - timedelta(days=days)),
                    **{side: {**team, "stats": {"possessions": 16, "field_goals_attempted": 99,
                                               "offensive_rebounds": 10, "turnovers": 14, "free_throws_attempted": 23}}
                       for side, team in game.items() if side in {"away", "home"}}}
                   for days in range(1, 5)]
        result = _recent_pace(game, history, self.cutoff, SPORTS["NBA"], 100.)
        self.assertEqual(result, 104.)
        history[-1]["observed_at"] = stamp(self.start)
        self.assertEqual(_recent_pace(game, history, self.cutoff, SPORTS["NBA"], 100.), 100.)

    def test_availability_weights_only_recent_verified_roles(self):
        @dataclass
        class BoxHistory:
            player_matches: list

        game = {"away": {"id": "1"}, "home": {"id": "2"}}
        player = {"id": "15", "name": "Example Player", "team_id": "1", "participated": True}
        boxes = [{"id": str(days), "start": stamp(self.start - timedelta(days=days)),
                  "away": {"id": "1", "players": [player]}, "home": {"id": "2"}}
                 for days in (1, 2, 3, 4, 90)]
        ratings = BoxHistory([(box, .8, index) for index, box in enumerate(boxes)])
        report = {**player, "source": "Official report", "reported_at": stamp(self.cutoff)}

        short_history = _recent_availability(game, {"injuries": [report]}, self.cutoff, ratings)
        self.assertTrue(all(weight > .8 for _, weight, _ in short_history.player_matches[:4]))
        self.assertEqual(short_history.player_matches[-1][1], .8)
        self.assertEqual(ratings.player_matches[0][1], .8)
        self.assertIs(_recent_availability(game, {"injuries": [{**report, "reported_at": stamp(self.start)}]},
                                          self.cutoff, ratings), ratings)

    def test_shadow_never_computes_after_cutoff_or_before_retention_window(self):
        game = {"start": stamp(self.start)}
        for minutes in (36, 14):
            observed = self.start - timedelta(minutes=minutes)
            self.assertIsNone(forecast_shadow(game, [], {}, [], {}, observed, {}, {"markets": {}}))

    def test_forecast_records_independent_pace_availability_and_combined_inputs(self):
        game = {"id": "1", "start": stamp(self.start)}
        market = {"id": "winner", "family": "moneyline", "sides": [{"key": "home", "long": True, "face": .51}]}
        ratings = SimpleNamespace(sport="NBA", rules=SPORTS["NBA"])
        changed = SimpleNamespace(sport="NBA", rules=SPORTS["NBA"])
        live = {"markets": {"winner": {"home": {"blend": .509, "recalibrated": .512, "independent": .25}}}}

        def scores(_, __, ___, scenario, means, ____, _____):
            wins = int(means[0] > 100) + 2 * int(scenario is changed)
            away = np.full(4, 100)
            home = np.asarray([101] * wins + [99] * (4 - wins))
            return away, home, (away, home)

        with (patch("pipeline.models.shadow.matchup_means", return_value=(np.asarray([100, 100]), 100.)),
              patch("pipeline.models.shadow.apply_rating_snapshot", return_value=(np.asarray([100, 100]), 100., {})),
              patch("pipeline.models.shadow._recent_pace", return_value=104.),
              patch("pipeline.models.shadow._recent_availability", return_value=changed),
              patch("pipeline.models.shadow._simulation", side_effect=scores) as simulate):
            recorded = forecast_shadow(game, [market], {}, [], {}, self.cutoff, ratings, live)

        self.assertEqual(simulate.call_count, 3)
        self.assertEqual(recorded["version"], VERSION)
        self.assertEqual(recorded["experiment"]["captured_at"], stamp(self.cutoff))
        row = recorded["experiment"]["markets"]["winner"]
        self.assertEqual(row["baselines"], {"live": .509, "polymarket": .51, "calibrated_market": .512,
                                            "independent_base": .25})
        for key, probability in (("pace", .25), ("availability", .50), ("both", .75)):
            self.assertEqual(row["variants"][key]["independent"], probability)
            self.assertLess(abs(row["variants"][key]["market_residual"] - .51), abs(probability - .51))

    def sample(self, game_id, outcome):
        market = "winner"
        projected = {"family": "moneyline", "side": "home", "challenger": .7 if outcome else .3,
                     "live": .6 if outcome else .4, "polymarket": .5}
        captured = self.cutoff + timedelta(days=game_id)
        frozen = {"status": "FROZEN", "captured_at": stamp(captured),
                  "game": {"shadow": {"version": VERSION, "markets": {market: projected}, "pace": True}}}
        grade = {"id": f"{game_id}:{market}:home", "game_id": game_id, "market_id": market, "primary": True,
                 "sport": "NBA", "family": "moneyline", "settled_at": stamp(captured + timedelta(hours=3)),
                 "face": projected["polymarket"], "model": projected["live"],
                 "grade": "WIN" if outcome else "LOSS"}
        return frozen, [grade]

    def test_scorecard_uses_identical_sides_quotes_and_unique_settled_games(self):
        valid = [self.sample(i, i % 2 == 0) for i in range(MIN_GAMES)]
        duplicate = valid[0]
        frozen, rows = self.sample(MIN_GAMES + 1, True)
        wrong_quote = (frozen, [{**rows[0], "face": .51}])
        wrong_side = (frozen, [{**rows[0], "id": f"{MIN_GAMES + 1}:winner:away"}])
        too_early = (frozen, [{**rows[0], "settled_at": frozen["captured_at"]}])

        early, = shadow_scorecard(valid[:-1] + [duplicate, wrong_quote, wrong_side, too_early])
        self.assertEqual(early["games"], MIN_GAMES - 1)
        self.assertEqual(early["status"], "collecting")
        self.assertIsNone(early["versus"]["live"]["lower_bound"])
        qualified, = shadow_scorecard(valid)
        self.assertEqual(qualified["status"], "outperformed")
        self.assertEqual(qualified["gate_games"], MIN_GAMES)
        self.assertAlmostEqual(qualified["metrics"]["challenger"]["brier"], .09)
        self.assertGreater(qualified["versus"]["polymarket"]["lower_bound"], 0)

    def test_one_sided_outcomes_do_not_pass_gate(self):
        record, = shadow_scorecard(self.sample(i, True) for i in range(MIN_GAMES))
        self.assertEqual(record["status"], "insufficient_evidence")

    def test_experiment_counts_unquoted_games_and_scores_fractional_cash_separately(self):
        def experiment(game_id, *, triggered=True, quoted=True, grade="WIN", **row_changes):
            frozen, (row,) = self.sample(game_id, True)
            frozen.update(sport="NBA", game_id=game_id)
            frozen["game"]["shadow"]["experiment"] = {
                "version": EXPERIMENT_VERSION, "sport": "NBA", "captured_at": frozen["captured_at"],
                "triggers": {"pace": ["moneyline"]} if triggered else {},
                "markets": {"winner": {"side": "home", "family": "moneyline",
                                        "baselines": {"live": .6, "polymarket": .5, "calibrated_market": .55,
                                                      "independent_base": .4},
                                        "variants": {"pace": {"independent": .8, "market_residual": .65}} if triggered else {}}}
                if quoted else {},
            }
            return frozen, [{**row, "grade": grade, "payout": .5 if grade == "PUSH" else 1., **row_changes}]

        records = shadow_experiments([experiment(1), experiment(2, grade="PUSH"),
                                      experiment(3, triggered=False, quoted=False), experiment(4, face=.52),
                                      experiment(4, face=.52)])
        winner = next(x for x in records if x["family"] == "moneyline")
        self.assertEqual((winner["eligible_games"], winner["quoted_games"]), (4, 3))
        pace = winner["variants"]["pace"]
        self.assertEqual((pace["triggered_games"], pace["forecast_games"], pace["games"], pace["cash_games"]), (3, 3, 1, 2))
        self.assertAlmostEqual(pace["metrics"]["independent"]["brier"], .04)
        self.assertAlmostEqual(pace["metrics"]["independent"]["cash_mse"], (.04 + .09) / 2)


if __name__ == "__main__":
    unittest.main()
