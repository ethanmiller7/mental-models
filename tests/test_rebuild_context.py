import unittest
from copy import deepcopy

from pipeline.models.rebuild_context import rebuild_context
from pipeline.sources.sports import SPORT_PATHS


CAPTURED = "2026-12-11T21:30:00Z"
SCHEDULED = "2026-12-11T22:00:00Z"
OBSERVED = "2026-12-11T21:20:00Z"
ESPN = "https://site.api.espn.com/apis/site/v2/sports"
INJURIES = "https://www.secsports.com/wbbreports"


def fixture(sport):
    return {"sport": sport, "id": "70", "start": SCHEDULED, "status": "upcoming",
            "schedule_observed_at": OBSERVED, "source": f"{ESPN}/{SPORT_PATHS[sport]}/scoreboard",
            "away": {"id": "1", "rest_days": 4}, "home": {"id": "2"},
            "venue": {"id": "3", "name": "Example Field", "roof": "Outdoor", "zip": "12345"}}


class RebuildContextTest(unittest.TestCase):
    def test_captures_date_ratings_and_keeps_availability_gaps_explicit(self):
        game = fixture("WCBB")
        report = {"team_id": "1", "id": "7", "status": "Out", "source": INJURIES, "reported_at": OBSERVED}
        conditions = {
            "ratings": {"source": "https://barttorvik.com/ncaaw/2027_team_results.csv", "observed_at": OBSERVED,
                        "away": {"offense": 107.3, "defense": 90, "tempo": 71, "noise": 10},
                        "home": {"offense": 102, "defense": 98, "tempo": 69}},
            "injury_coverage": {"source": INJURIES, "state": "official", "covered_team_ids": [1, "2", "999"],
                                "reported_at": OBSERVED},
            "injuries": [report, {**report, "id": "18", "reason": "narrative"},
                         {**report, "status": "Available"}, {**report, "id": "999", "team_id": "999"},
                         {**report, "id": None, "name": "Player Without Linked ID"},
                         {**report, "id": "555", "observed_at": SCHEDULED},
                         {**report, "id": "412", "source": "https://www.nfl.com/injuries/"}],
        }

        result = rebuild_context(game, conditions, CAPTURED)
        self.assertEqual(result["fixture"], {"sport": "WCBB", "game_id": "70", "scheduled_start": SCHEDULED,
                                             "away_id": "1", "home_id": "2"})
        self.assertEqual(result["schedule"]["venue"], {"id": "3", "name": "Example Field"})
        self.assertEqual(result["ratings"]["away"], {"team_id": "1", "offense": 107.3, "defense": 90, "tempo": 71})
        self.assertEqual(result["availability"]["coverage"]["covered_team_ids"], ["1", "2"])
        self.assertEqual(result["availability"]["unlinked_reports"], 1)
        self.assertEqual(result["availability"]["conflicting_players"], 1)
        self.assertEqual(result["availability"]["players"], [{"team_id": "1", "player_id": "18", "status": "out",
                                                              "source": INJURIES, "reported_at": OBSERVED}])
        conditions["ratings"]["observed_at"] = "2026-12-10T20:00:00Z"
        self.assertNotIn("ratings", rebuild_context(game, conditions, CAPTURED))

    def test_weather_and_nfl_roles_have_independent_time_and_identity_checks(self):
        game = fixture("NFL")
        weather = {"roof": "Outdoor", "source": "https://api.weather.gov/gridpoints/X/1,2/forecast/hourly",
                   "forecast_at": "2026-12-11T20:40:00Z", "forecast_for": SCHEDULED,
                   "observed_at": OBSERVED, "wind_mph": 16, "temperature_f": 31, "precip_probability": 0.2}
        starter = {"team_id": "1", "name": "Confirmed Visitor", "game_id": "70", "scheduled_start": SCHEDULED,
                   "source": "https://www.atlantafalcons.com/news/week-15-injury-report", "observed_at": OBSERVED,
                   "published_at": "2026-12-11T19:00:00Z", "updated_at": "2026-12-11T20:45:00Z"}
        roles = {"nfl_starters": [starter, {**starter, "team_id": "2", "name": "Wrong Club"}],
                 "nfl_actives": [{**starter, "scheduled_start": "2026-12-11T23:00:00Z"},
                                 {**starter, "observed_at": SCHEDULED}]}

        result = rebuild_context(game, {"weather": weather}, CAPTURED, roles)
        self.assertEqual(result["roof"]["state"], "outdoor")
        self.assertEqual(result["weather"]["wind_mph"], 16)
        self.assertEqual(result["weather"]["forecast_for"], SCHEDULED)
        self.assertEqual([item["reported_name"] for item in result["nfl_roles"]["starters"]], ["Confirmed Visitor"])
        self.assertNotIn("actives", result["nfl_roles"])

        weather["forecast_at"] = CAPTURED
        self.assertNotIn("weather", rebuild_context(game, {"weather": weather}, CAPTURED))
        data = deepcopy(game)
        data["venue"]["roof"] = "Closed"
        self.assertNotIn("roof", rebuild_context(data, {"weather": weather}, CAPTURED))
        data["actual_start"] = "2026-12-11T21:29:59Z"
        self.assertEqual(rebuild_context(data, {"weather": weather}, CAPTURED), {})
