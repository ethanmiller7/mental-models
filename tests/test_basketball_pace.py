import unittest

from pipeline.models.ratings import _BASKETBALL_SIGNALS, _game_pace, _performance_signals, _team_pace, team_stats
from pipeline.models.settings import SPORTS


class BasketballPaceTest(unittest.TestCase):
    def test_partial_possessions_fall_back_to_complete_box_score(self):
        home = {"possessions": 12, "field_goals_attempted": 61, "offensive_rebounds": 10,
                "turnovers": 12, "free_throws_attempted": 20}
        away = {"possessions": 7, "field_goals_attempted": 62, "offensive_rebounds": 9,
                "turnovers": 10, "free_throws_attempted": 18}
        game = {"home": {"stats": home}, "away": {"stats": away}}
        for sport in ("CBB", "WCBB"):
            with self.subTest(sport=sport):
                self.assertAlmostEqual(_game_pace(game, SPORTS[sport]), 71.36)
                signals = _performance_signals(team_stats(game, "home"), team_stats(game, "away"),
                                               sport, _BASKETBALL_SIGNALS)
                self.assertAlmostEqual(signals[2], (12 / 71.8 - .17) / .07)
        self.assertIsNone(_game_pace(game, SPORTS["NBA"]))

    def test_supplied_full_pace_remains_preferred_and_needs_plausible_range(self):
        rules = SPORTS["CBB"]
        self.assertEqual(_team_pace({"possessions": 60, "pace": 74}, rules), 60)
        self.assertEqual(_team_pace({"possessions": 9, "pace": 74}, rules), 74)
        self.assertIsNone(_team_pace({"possessions": 9, "turnovers": 12}, rules))
        self.assertIsNone(_team_pace({"fga": 64, "oreb": -1, "tov": 9, "fta": 16}, rules))
