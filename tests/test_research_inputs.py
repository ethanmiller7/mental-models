from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import unittest

import numpy as np

from pipeline.models.ratings import _BASKETBALL_SIGNALS
from pipeline.models.research_inputs import sport_inputs
from pipeline.models.settings import SPORTS


class ResearchInputsTests(unittest.TestCase):
    captured = datetime(2026, 12, 5, 20, 45, tzinfo=timezone.utc)
    means = np.array([75., 78.])

    def matchup(self):
        return {"id": "future", "start": self.captured + timedelta(minutes=25), "season": 2026,
                "away": {"id": "1"}, "home": {"id": "2"}}

    def final(self, days, visitor, host, sport, **fields):
        return {"id": f"{days}:{visitor['id']}:{host['id']}", "start": self.captured - timedelta(days=days),
                "status": "final", "sport": sport, "season": 2026, "source": "historical-box-source",
                "away": visitor, "home": host, **fields}

    def test_college_pace_uses_own_league_current_season_and_opponent(self):
        stats = {"possessions": 77}
        game = self.matchup()
        league = SimpleNamespace(width=4, specs=_BASKETBALL_SIGNALS)
        for sport in ("CBB", "WCBB"):
            ratings = SimpleNamespace(sport=sport, rules=SPORTS[sport], pace_by_team={"7": 2., "8": 2.},
                                      pace_center=68., performance=league)
            own = [self.final(day, {"id": "1", "stats": stats}, {"id": "7", "stats": stats}, sport)
                   for day in (1, 3, 5, 7)]
            opp = [self.final(day, {"id": "8", "stats": stats}, {"id": "2", "stats": stats}, sport)
                   for day in (2, 4, 6, 8)]
            history = own + opp + [{**opp[0], "id": "future-box", "observed_at": game["start"]},
                                   {**opp[0], "id": "last-season", "season": 2025},
                                   {**opp[0], "id": "wrong-sport", "sport": "NBA"}]
            # Lack of shot mix fields should leave only the pace test.
            output = sport_inputs(game, {}, history, self.captured, ratings, self.means, 70.)
            pace = output["opponent_adjusted_pace"]
            self.assertEqual(pace["evidence"]["sample_games"], {"away": 4, "home": 4})
            self.assertGreater(pace["pace"], 70.)
            self.assertLessEqual(pace["pace"], 74. if sport == "CBB" else 73.)
            self.assertNotIn("matchup_shot_mix", output)
            no_opponents = SimpleNamespace(**{**vars(ratings), "pace_by_team": {}})
            self.assertEqual(sport_inputs(game, {}, history, self.captured, no_opponents, self.means, 70.), {})

    def test_wind_only_changes_totals_for_a_verified_outdoor_forecast(self):
        game = self.matchup()
        ratings = SimpleNamespace(sport="CFB", split_by_team={"1": (210, 90), "2": (160, 140)})
        weather = {"roof": "Outdoor", "source": "weather-source", "observed_at": self.captured,
                   "forecast_at": self.captured - timedelta(hours=1), "forecast_for": game["start"] - timedelta(minutes=10),
                   "wind_mph": 24, "gust_mph": 30}
        output = sport_inputs(game, {"weather": weather}, (), self.captured, ratings, self.means, 11.)
        test = output["wind_roof_totals"]
        self.assertEqual(test["families"], {"total"})
        self.assertTrue(np.all(test["means"] < self.means))
        for patch in ({"roof": "Unknown"}, {"roof": "Closed"}, {"observed_at": game["start"]}, {"source": None}):
            self.assertNotIn("wind_roof_totals", sport_inputs(game, {"weather": {**weather, **patch}}, (),
                                                              self.captured, ratings, self.means, 11.))

    def test_shot_profile_uses_fitted_coefficients_without_changing_pace(self):
        game = {**self.matchup(), "neutral": True}
        box = {"possessions": 72, "fga": 65, "fg3a": 37, "oreb": 17, "dreb": 28, "tov": 10, "fta": 12}
        history = [self.final(day, {"id": "1", "stats": box}, {"id": "7", "stats": box}, "CBB")
                   for day in range(1, 5)]
        history += [self.final(day, {"id": "8", "stats": box}, {"id": "2", "stats": box}, "CBB")
                    for day in range(5, 9)]
        performance = SimpleNamespace(width=4, specs=_BASKETBALL_SIGNALS, context=lambda *_: [0.] * 8)
        ratings = SimpleNamespace(sport="CBB", rules=SPORTS["CBB"], context_as_of=self.captured,
                                  pace_by_team={}, pace_center=68., performance=performance,
                                  parameters=np.array([0.] * 8 + [.6, 0., 0., 0.] * 2))
        change = sport_inputs(game, {}, history, self.captured, ratings, self.means, 70.)["matchup_shot_mix"]
        self.assertTrue(change["evidence"]["neutral_site"])
        self.assertEqual(change["pace"], 70.)
        self.assertTrue(np.all(change["means"] > self.means))

    def test_nba_rotation_uses_a_teammate_who_actually_started_when_player_sat(self):
        game = self.matchup()
        primary = {"id": "guard", "team_id": "1", "position": "G", "participated": True, "starter": True,
                   "stats": {"minutes": 32, "points": 23, "assists": 6}}
        backup = {"id": "bench", "team_id": "1", "position": "G", "participated": True, "starter": True,
                  "stats": {"minutes": 32, "points": 8, "assists": 2}}
        rest = [{"id": f"team-{slot}", "team_id": "1", "position": "F", "participated": True, "starter": slot < 4,
                 "stats": {"minutes": 30, "points": 12}} for slot in range(7)]
        history = [self.final(day, {"id": "1", "players": [player, *rest]}, {"id": "7"}, "NBA")
                   for day, player in ((1, backup), (2, backup), (3, primary), (4, primary), (5, primary), (6, primary))]
        ratings = SimpleNamespace(sport="NBA", rules=SPORTS["NBA"], residuals=np.zeros((len(history), 2)),
                                  player_matches=[(g, 1., i) for i, g in enumerate(history)])
        report = {"id": "guard", "team_id": "1", "status": "Out", "source": "availability-source",
                  "reported_at": self.captured, "play_probability": 0.}
        variant = sport_inputs(game, {"injuries": [report]}, (), self.captured, ratings, self.means, 99.)["rotation_roles"]
        self.assertGreater(variant["conditions"]["injuries"][0]["offense_impact"], 0)
        self.assertEqual(variant["evidence"]["recent_rotations"], [{"side": "away", "starter_games": 4, "replacement_games": 2}])
        self.assertNotIn("rotation_roles", sport_inputs(game, {"injuries": [{**report, "status": "Questionable"}]}, (),
                                                        self.captured, ratings, self.means, 99.))

    def test_qb_requires_an_official_absence_and_reported_starter_matches(self):
        game = self.matchup()
        starter = {"id": "starter", "position": "QB", "team_id": "1", "participated": True,
                   "stats": {"pass_attempts": 25, "passing_epa": 6., "passing_yards": 215, "passing_tds": 2, "interceptions": 0}}
        backup = {"id": "backup", "position": "QB", "team_id": "1", "participated": True,
                  "stats": {"pass_attempts": 15, "passing_epa": -3., "passing_yards": 66, "passing_tds": 0, "interceptions": 2}}
        bench = {**starter, "id": "control", "team_id": "3"}
        report = {"id": "starter", "team_id": "1", "status": "Out", "source": "official-source",
                  "reported_at": self.captured - timedelta(minutes=5), "play_probability": 0.}
        unrelated = {**report, "id": "other-player"}
        for sport in ("NFL", "CFB"):
            games = [self.final(day, {"id": "1", "players": [starter, backup]}, {"id": "7"}, sport)
                     for day in (3, 9, 15, 22)]
            games += [self.final(day, {"id": "3", "players": [bench]}, {"id": "7"}, sport) for day in (4, 8, 17, 25)]
            ratings = SimpleNamespace(sport=sport, rules=SPORTS[sport], player_matches=[(record, 1., i) for i, record in enumerate(games)])
            conditions = {"injuries": [report, unrelated]}
            candidate = sport_inputs(game, conditions, (), self.captured, ratings, self.means, 11.)["qb_replacement"]
            self.assertLess(candidate["means"][0], self.means[0])
            self.assertEqual(candidate["means"][1], self.means[1])
            self.assertFalse(candidate["evidence"]["away"]["replacement_confirmed"])
            self.assertEqual(candidate["conditions"]["injuries"][0]["offense_impact"], 0.)
            self.assertEqual(candidate["conditions"]["injuries"][1], unrelated)
            confirmed = {**conditions, "starting_qbs": {"away": {"id": "backup", "source": "official-source",
                                                                "observed_at": self.captured}}}
            self.assertTrue(sport_inputs(game, confirmed, (), self.captured, ratings, self.means, 11.)[
                "qb_replacement"]["evidence"]["away"]["replacement_confirmed"])
            late = {"injuries": [{**report, "observed_at": game["start"]}]}
            self.assertNotIn("qb_replacement", sport_inputs(game, late, (), self.captured, ratings, self.means, 11.))


if __name__ == "__main__":
    unittest.main()
