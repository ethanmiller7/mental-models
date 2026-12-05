from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import unittest

from pipeline.common import stamp
from pipeline.models.settings import SPORTS
from pipeline.models.shadow import (MIN_GAMES, VERSION, _recent_availability, _recent_pace, forecast_shadow,
                                    shadow_scorecard)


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


if __name__ == "__main__":
    unittest.main()
