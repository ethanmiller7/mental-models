from datetime import datetime, timedelta, timezone
from unittest.mock import patch
import unittest

from pipeline.common import stamp
from pipeline.ledger.prop_calibration import PROP_VERSIONS
from pipeline.models.nba_minutes_shadow import (
    FIELD, VERSION, _matched_draw_sample, forecast_nba_minutes_shadow, nba_minutes_scorecard,
)
from pipeline.models.props import project_props


class NBAMinutesShadowTests(unittest.TestCase):
    tip = datetime(2026, 12, 6, 22, tzinfo=timezone.utc)
    captured = tip - timedelta(minutes=23)

    def fixture(self):
        game = {"id": "nba-test", "sport": "NBA", "start": stamp(self.tip),
                "away": {"id": "a"}, "home": {"id": "h"}}
        history = []
        for day in range(1, 13):
            for team in ("a", "h"):
                roster = []
                for slot in range(9):
                    minutes = (10 if day <= 5 else 36) if (team, slot) == ("a", 0) else 28
                    roster.append({"id": f"{team}{slot}", "name": f"{team} Player {slot}", "team_id": team,
                                   "position": "G", "participated": True, "starter": slot < 5,
                                   "stats": {"minutes": minutes, "points": minutes, "rebounds": 5, "assists": 4}})
                history.append({"id": f"{team}{day}", "sport": "NBA", "status": "final", "players": roster,
                                "start": stamp(self.tip - timedelta(days=day))})
        market = {"id": "points", "category": "player_props", "family": "points", "main": True,
                  "player_name": "a Player 0", "player_id": "a0", "player_team": "away", "line": 18, "operator": "ge",
                  "quoted_at": stamp(self.captured - timedelta(minutes=1)),
                  "sides": [{"key": "yes", "long": True, "face": .49}, {"key": "no", "long": False, "face": .51}]}
        draws = {"away": [110, 112] * 64, "home": [112, 115] * 64}
        return game, history, market, draws

    def test_shadow_replays_the_same_draws_and_keeps_the_saved_production_prediction(self):
        game, history, market, draws = self.fixture()
        original = project_props(game, [market], history, {}, draws, as_of=self.captured)
        production = original["points"]["sides"]["yes"]
        live = {**market, "sides": [{**market["sides"][0], "model": None, "forecasts": {
            "prop_estimate": production, "prop_version": PROP_VERSIONS["NBA"], "recalibrated": .49,
        }}]}
        out = forecast_nba_minutes_shadow(game, [market], {}, history, self.captured, draws, [live])
        prediction = out["markets"]["points"]
        self.assertEqual(out["version"], VERSION)
        self.assertEqual(out["paired_draws"], len(draws["away"]))
        self.assertEqual(prediction["paired_control"], production)
        self.assertEqual(prediction["live"], production)
        self.assertEqual(prediction["polymarket"], .49)
        self.assertEqual(prediction["minutes_games"], 5)
        self.assertLess(prediction["minutes_research"], prediction["minutes_baseline"])
        self.assertLess(prediction["challenger"], prediction["paired_control"])
        self.assertEqual(project_props(game, [market], history, {}, draws, as_of=self.captured), original)
        self.assertIsNone(forecast_nba_minutes_shadow(game, [market], {}, history, self.tip, draws, [live]))

        history[0]["observed_at"] = stamp(self.captured + timedelta(seconds=1))
        delayed = forecast_nba_minutes_shadow(game, [market], {}, history, self.captured, draws, [live])
        self.assertEqual(delayed["markets"]["points"]["minutes_games"], 5)
        injury = {"id": "a0", "name": "a Player 0", "reported_at": stamp(self.captured - timedelta(minutes=1)),
                  "status": "out", "play_probability": 0}
        out_inactive = forecast_nba_minutes_shadow(game, [market], {"injuries": [injury]}, history, self.captured,
                                                  draws, [live])
        self.assertEqual(out_inactive["markets"], {})
        live["quoted_at"] = stamp(self.captured + timedelta(seconds=1))
        future = forecast_nba_minutes_shadow(game, [market], {}, history, self.captured, draws, [live])
        self.assertEqual(future["markets"], {})

    def test_weighted_sample_preserves_context_at_each_selected_index(self):
        draws = {"away": [100, 101, 102, 103, 104], "home": [110, 111, 112, 113, 114],
                 "weights": [.05, .70, .10, .05, .10], "pace_factor": [1, 2, 3, 4, 5],
                 "overtime_periods": [0, 1, 0, 2, 0], "participation": {"a0": [0, .8, .9, 1, 0]}}
        with patch("pipeline.models.nba_minutes_shadow.SAMPLES", 4):
            sample = _matched_draw_sample(draws)
        self.assertEqual(sample["away"], [101, 101, 101, 103])
        self.assertEqual(sample["home"], [111, 111, 111, 113])
        self.assertEqual(sample["pace_factor"], [2, 2, 2, 4])
        self.assertEqual(sample["overtime_periods"], [1, 1, 1, 2])
        self.assertEqual(sample["participation"], {"a0": [.8, .8, .8, 1]})
        self.assertEqual(sample["weights"], [.25] * 4)

    def test_grade_pairs_against_saved_research_and_checks_version(self):
        game, _, market, _ = self.fixture()
        saved_version = PROP_VERSIONS["NBA"]
        game.update(markets=[market])
        game[FIELD] = {"version": VERSION, "captured_at": stamp(self.captured), "markets": {"points": {
            "family": "points", "side": "yes", "challenger": .55, "live": .50, "live_version": saved_version,
            "paired_control": .48, "calibrated_midpoint": .49, "polymarket": .49,
        }}}
        frozen = {"game": game, "status": "FROZEN", "captured_at": stamp(self.captured)}
        row = {"market_id": "points", "id": "nba-test:points:yes", "primary": True, "family": "points",
               "settled_at": stamp(self.tip + timedelta(hours=3)), "model": None, "face": .49,
               "forecasts": {"prop_version": saved_version, "prop_estimate": .50}, "grade": "WIN", "payout": 1.0}
        score = nba_minutes_scorecard([(frozen, [row])])[0]
        self.assertEqual((score["eligible_games"], score["forecast_games"], score["settled_markets"]), (1, 1, 1))
        self.assertAlmostEqual(score["versus"]["live"]["brier_improvement"], .5 ** 2 - .45 ** 2)
        self.assertAlmostEqual(score["versus"]["paired_control"]["brier_improvement"], .52 ** 2 - .45 ** 2)
        self.assertAlmostEqual(score["versus"]["polymarket"]["brier_improvement"], .51 ** 2 - .45 ** 2)
        row["forecasts"]["prop_version"] = "older"
        self.assertEqual(nba_minutes_scorecard([(frozen, [row])])[0]["settled_markets"], 0)


if __name__ == "__main__":
    unittest.main()
