from datetime import datetime, timedelta, timezone
import unittest

from pipeline.common import stamp
from pipeline.nuggets.history_detectors import detect


class HistoricalAnomalyTests(unittest.TestCase):
    start = datetime(2026, 12, 7, 17, tzinfo=timezone.utc)
    captured = start - timedelta(hours=2)
    home = {"id": "home", "name": "Home Bears"}
    away = {"id": "away", "name": "Road Birds"}
    other = {"id": "other", "name": "Previous Club"}
    venue = {"id": "1", "name": "Eastern Arena", "latitude": 40.75, "longitude": -73.99,
             "timezone": "America/New_York"}
    western = {"id": "2", "name": "Western Arena", "latitude": 34.04, "longitude": -118.27,
               "timezone": "America/Los_Angeles"}

    def game(self, sport="NBA", **details):
        return {"id": "today", "sport": sport, "start": stamp(self.start), "status": "upcoming", "season": 2026,
                "home": self.home, "away": self.away, "venue": self.venue, "neutral": False, **details}

    def final(self, offset, *, sport="NBA", home_points=104, away_points=97, **details):
        return {"id": f"prior-{offset}", "sport": sport, "start": stamp(self.start - timedelta(days=offset)),
                "status": "final", "season": 2026, "home": self.home, "away": self.away,
                "venue": self.venue, "neutral": False, "score": {"home": home_points, "away": away_points},
                "source": "Archived league schedule", **details}

    def notes(self, game, rows):
        return {note["key"]: note for note in detect(game, rows, {}, self.captured)}

    def test_same_venue_fortress_drought_and_sourced_closing_totals(self):
        rows = [self.final(i, sport="NFL", home_points=28, away_points=10, conference_game=True,
                           closing={"total": 34, "source": "Archived closing lines"}) for i in (1, 7, 14, 21, 28)]
        rows.append(self.final(35, sport="NFL", home_points=10, away_points=7,
                               closing={"total": 50}, venue=self.western))
        rows.append(self.final(42, sport="NFL", home_points=10, away_points=17))
        today = self.game("NFL", conference_game=True)
        notes = self.notes(today, list(reversed(rows)))
        self.assertEqual(notes["fortress:home:conference-home"]["successes"], 5)
        self.assertEqual(notes["series-venue:away"]["detail"], "Last recorded win here on 2026-10-26")
        self.assertIn("5 of 5", notes["series-totals"]["text"])
        self.assertNotIn("fortress:home:conference-home", self.notes({**today, "neutral": True}, rows))
        moved = self.notes({**today, "venue": {"id": "3", "name": "New Venue"}}, rows)
        self.assertNotIn("fortress:home:conference-home", moved)
        self.assertNotIn("series-venue:away", moved)

    def test_verified_coach_matches_across_clubs_and_requires_pregame_line(self):
        coach = {"id": "23", "name": "Test Coach"}
        today = self.game("NFL", home={**self.home, "coach": coach}, markets=[{
            "family": "spread", "line": 4, "quote_source": "event_best_bid_offer", "quoted_at": stamp(self.captured),
            "sides": [{"key": "home", "face": .5}, {"key": "away", "face": .5}],
        }])
        rows = [self.final(i, sport="NFL", home={**self.other, "coach": coach},
                           closing={"home_spread": 4, "source": "Archived closing lines"}) for i in range(1, 6)]
        rows.append(self.final(6, sport="NFL", home={**self.home, "coach": {**coach, "id": "different"}},
                               home_points=7, away_points=28, closing={"home_spread": 4, "source": "Closing lines"}))
        notes = self.notes(today, rows)
        self.assertEqual(len(notes["coach:23:opponent"]["rows"]), 5)
        self.assertEqual(notes["coach:23:as a home underdog"]["successes"], 5)
        late = [{**today["markets"][0], "quoted_at": stamp(self.start)}]
        self.assertNotIn("coach:23:as a home underdog", self.notes({**today, "markets": late}, rows))
        self.assertNotIn("coach:23:opponent", self.notes(self.game("NFL"), rows))

    def test_verified_distance_clock_and_condensed_schedule(self):
        rows = [self.final(1, venue=self.western), self.final(3)]
        for weeks in range(1, 6):
            offset = 14 * weeks
            rows.extend((self.final(offset), self.final(offset + 1, venue=self.western), self.final(offset + 3)))
        notes = self.notes(self.game(), rows)
        self.assertIn("before noon", notes["schedule:home:eastward-clock"]["text"])
        self.assertIn("1,500 miles", notes["schedule:home:long-travel"]["text"])
        self.assertEqual(notes["schedule:home:3-in-4"]["successes"], 5)
        no_coordinates = self.notes(self.game(venue={"id": self.venue["id"]}), rows)
        self.assertNotIn("schedule:home:long-travel", no_coordinates)
        self.assertNotIn("schedule:home:eastward-clock", no_coordinates)

    def test_nfl_monday_night_uses_eastern_kickoff_and_matching_home_road_role(self):
        kickoff = "2026-12-08T01:15:00Z"  # Monday evening in the United States.
        today = {**self.game("NFL", season_type=2), "start": kickoff}
        rows = [{**self.final(7 * i, sport="NFL", home_points=17, away_points=24, game_type="REG"),
                 "start": stamp(datetime.fromisoformat(kickoff) - timedelta(weeks=i))}
                for i in range(1, 7)]
        monday = "schedule:away:monday-night:away"
        self.assertEqual(self.notes(today, rows)[monday]["successes"], 6)
        self.assertNotIn(monday, self.notes(today, [{**rows[0], "score": {"home": 24, "away": 24}}, *rows[1:]]))
        for ineligible in ({"neutral": True}, {"season_type": 3}, {"season_type": None},
                           {"start": "2026-12-07T22:00:00Z"}):
            with self.subTest(ineligible=ineligible):
                self.assertNotIn(monday, self.notes({**today, **ineligible}, rows))
        mixed = [{**rows[0], "game_type": "WC"}, {**rows[1], "away": self.other, "home": self.away}, *rows[2:]]
        self.assertNotIn(monday, self.notes(today, mixed))

    def test_period_scores_must_match_finals_before_game_script_counts(self):
        points = {"home": [20, 20, 30, 38], "away": [30, 25, 18, 25]}
        rows = [self.final(i, home_points=108, away_points=98, period_scores=points) for i in range(1, 7)]
        rows.append(self.final(7, home_points=109, away_points=98, period_scores=points))
        notes = self.notes(self.game(), rows)
        self.assertIn("trailed after the first quarter", notes["script:home:start"]["text"])
        self.assertEqual(notes["script:home:comeback:2"]["successes"], 6)
        self.assertEqual(len(notes["script:home:comeback:3"]["rows"]), 6)
        men = [self.final(i, sport="CBB", home_points=108, away_points=98,
                          period_scores={"home": [40, 68], "away": [55, 43]}) for i in range(1, 7)]
        men_notes = self.notes(self.game("CBB"), men)
        self.assertIn("first half", men_notes["script:home:start"]["text"])
        self.assertNotIn("script:home:comeback:3", men_notes)

    def test_overtime_flag_is_verified_and_distinct_from_close_games(self):
        rows = [self.final(i, sport="NFL", home_points=24, away_points=21, overtime=True) for i in range(1, 6)]
        rows.append(self.final(6, sport="NFL", home_points=27, away_points=24, overtime=True, source=None))
        notes = self.notes(self.game("NFL"), rows)
        self.assertEqual(notes["script:home:overtime"]["successes"], 5)
        self.assertEqual(notes["script:home:close"]["successes"], 6)


if __name__ == "__main__":
    unittest.main()
