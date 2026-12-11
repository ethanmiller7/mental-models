from datetime import datetime, timedelta, timezone
import unittest

import numpy as np

from pipeline.models.official_nba_outcomes import MAX_SCENARIOS, _minutes, forecast_nba_outcomes


class OfficialNBAOutcomesTests(unittest.TestCase):
    def setUp(self):
        self.start = datetime(2026, 12, 12, tzinfo=timezone.utc)
        self.captured = self.start - timedelta(minutes=15)
        self.game = {"id": "today", "sport": "NBA", "start": self.start.isoformat(),
                     "away": {"id": "visitor"}, "home": {"id": "host"}}
        self.markets = [{"id": family, "family": family, "category": "player_props", "operator": "ge", "line": 5,
                         "player_id": "21", "player_name": "Example Player", "player_team": "home",
                         "sides": [{"key": "yes", "face": .15}, {"key": "no", "face": .85}]}
                        for family in ("points", "assists", "rebounds", "steals", "blocks", "threes", "pra",
                                       "double_double", "triple_double")]
        self.history = []
        for i in range(8):
            self.history.append({
                "id": f"previous-{i}", "sport": "NBA", "status": "final",
                "start": (self.start - timedelta(days=i + 1)).isoformat(),
                "home": {"id": "host", "stats": {"field_goals_attempted": 90, "field_goals_made": 41,
                                                 "turnovers": 13}},
                "away": {"id": "visitor", "stats": {"field_goals_attempted": 86, "field_goals_made": 42,
                                                    "turnovers": 18}},
                "score": {"home": 110, "away": 114},
                "players": [{"name": "Example Player", "id": "21", "team_id": "host", "participated": True,
                             "stats": {"minutes": 29 + i % 4, "rebounds": 8 + i, "assists": 5 + i, "steals": 1,
                                       "blocks": i % 3, "points": 24, "threes": 2, "threes_attempted": 5,
                                       "field_goals_attempted": 15, "field_goals_made": 10,
                                       "free_throws_attempted": 3, "free_throws_made": 2}}],
            })

    def forecast(self, *, markets=None, history=None, conditions=None, draws=None):
        return forecast_nba_outcomes(self.game, self.markets if markets is None else markets,
                                     self.history if history is None else history, conditions or {}, self.captured, draws)

    def test_composite_props_use_the_same_statistical_outcomes(self):
        output = self.forecast()
        self.assertEqual(set(output), {market["id"] for market in self.markets})
        values = {family: forecast["distribution"][0] for family, forecast in output.items()}
        np.testing.assert_array_equal(values["pra"], values["points"] + values["rebounds"] + values["assists"])
        double_digits = sum((values[key] >= 10).astype(int)
                            for key in ("points", "rebounds", "assists", "blocks", "steals"))
        np.testing.assert_array_equal(values["double_double"], double_digits >= 2)
        np.testing.assert_array_equal(values["triple_double"], double_digits >= 3)
        self.assertTrue(np.all(values["points"] >= 3 * values["threes"]))
        self.assertAlmostEqual(float(output["pra"]["distribution"][1].sum()), 1.)
        self.assertEqual(len(output["pra"]["distribution"][0]), MAX_SCENARIOS)
        self.assertEqual(set(output["pra"]["distribution"][2]), {None})

    def test_market_faces_and_most_recent_unavailable_player_record_have_no_effect(self):
        expected = self.forecast()
        repriced = [{**market, "sides": [{"key": "yes", "face": .99}, {"key": "no", "face": .01}]}
                    for market in reversed(self.markets)]
        observed_late = {**self.history[0], "id": "unavailable", "observed_at": self.start.isoformat()}
        game_not_verified = {**self.history[0], "id": "unverified", "verified_final": False}
        late_injury = {"id": "21", "team_id": "host", "play_probability": 0,
                       "reported_at": self.captured.isoformat(), "observed_at": self.start.isoformat()}
        actual = self.forecast(markets=repriced, history=[observed_late, game_not_verified, *self.history],
                               conditions={"injuries": [late_injury]})
        self.assertEqual(set(expected), set(actual))
        for family in expected:
            np.testing.assert_array_equal(expected[family]["distribution"][0], actual[family]["distribution"][0])

    def test_current_participation_is_shared_and_zero_is_never_confused_with_missing(self):
        draws = {"away": [110, 107, 118, 123], "home": [106, 112, 112, 121],
                 "participation": {"21": [0., 0., 1., 1.]}, "weights": [1, 1, 1, 1]}
        output = self.forecast(draws=draws)
        self.assertEqual(output["points"]["play_probability"], .5)
        self.assertEqual(len(output["blocks"]["distribution"][0]), 2)
        for row in self.history:
            row["players"][0]["stats"]["blocks"] = 0
            row["players"][0]["stats"].pop("steals")
        output = self.forecast(draws=draws)
        np.testing.assert_array_equal(output["blocks"]["distribution"][0], [0, 0])
        self.assertNotIn("steals", output)
        self.assertNotIn("double_double", output)
        self.assertIn("pra", output)
        draws["participation"]["21"] = [0., 0., 0., 0.]
        self.assertEqual(self.forecast(draws=draws), {})

    def test_small_sample_leaves_existing_forecast_available_to_callers(self):
        self.assertEqual(self.forecast(history=self.history[:3]), {})

    def test_projected_blowout_moves_rotation_only_with_prior_margin_evidence(self):
        rows = [(self.start - timedelta(days=i + 1), 1., {}, {}, 34. if i < 12 else 18.) for i in range(16)]
        historical_margins = np.array([*range(1, 13), 28, 29, 30, 31])
        projected_margins = np.array([8, 32])
        minutes = _minutes(rows, "home", {}, np.ones(2), np.full(2, 48.), np.array([.2, .2]),
                           historical_margins, projected_margins)
        np.testing.assert_array_equal(minutes, [34., 18.])
        insufficient = _minutes(rows[:14], "home", {}, np.ones(2), np.full(2, 48.), np.array([.2, .2]),
                                historical_margins[:14], projected_margins)
        np.testing.assert_array_equal(insufficient, [34., 34.])
