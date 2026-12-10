from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from pipeline.sources.historical import Historical


def game(identifier, start="2026-12-10T02:00:00Z", **changes):
    return {
        "id": identifier, "away": {"id": "1"}, "home": {"id": "2"},
        "status": "final", "start": start, "score": {"away": 50, "home": 40},
        **changes,
    }


def basketball_box(event="past", start="2026-12-09T21:00:00-05:00"):
    return [{"game_id": event, "athlete_id": str(100 + i), "team_id": "1",
             "team_home_away": "away", "season": "2027", "game_date_time": start,
             "athlete_display_name": f"Player {i}", "starter": "TRUE",
             "minutes": "40", "points": "10"}
            for i in range(5)]


class CollegePlayerHistoryTests(unittest.TestCase):
    def test_complete_basketball_boxes_only_and_exact_past_fixture_join(self):
        with TemporaryDirectory() as directory:
            for sport in ("CBB", "WCBB"):
                with self.subTest(sport=sport):
                    provider = Historical(Mock(), Path(directory), {"history_seasons": 1})
                    provider._basketball_games = Mock(return_value=[
                        game("past"), game("incomplete"), game("wrong-clock"), game("wrong-side"),
                        game("wrong-points"), game("future", start="2026-12-10T17:00:00Z"),
                        game("upcoming", status="upcoming"), game("ambiguous"),
                        game("ambiguous", start="2026-12-10T03:00:00Z"),
                    ])
                    provider._asset = Mock(return_value=[
                        *basketball_box(), *basketball_box("incomplete")[:4],
                        *basketball_box("wrong-clock", "2026-12-09T21:15:00-05:00"),
                        *({**row, "team_home_away": "home"} for row in basketball_box("wrong-side")),
                        *({**row, "points": "9"} for row in basketball_box("wrong-points")),
                        *basketball_box("future", "2026-12-10T12:00:00-05:00"),
                        *basketball_box("upcoming"), *basketball_box("ambiguous"),
                    ])
                    rows = provider.player_history(sport, date(2026, 12, 10))
                    self.assertEqual([row["id"] for row in rows], [str(100 + i) for i in range(5)])
                    self.assertTrue(all(row["game_id"] == "past" for row in rows))
                    self.assertTrue(all(row["participation_scope"] == "complete_minutes_box"
                                        and row["starter"] is True for row in rows))
                    prior = provider.player_history(sport, date(2026, 12, 9))
                    self.assertEqual(prior, [])
                    path = "mens" if sport == "CBB" else "womens"
                    self.assertIn(f"espn_{path}_college_basketball_player_boxscores", rows[0]["source"])

    def test_cfb_merges_only_verified_positive_box_events(self):
        with TemporaryDirectory() as directory:
            provider = Historical(Mock(), Path(directory), {"history_seasons": 1})
            provider._cfb_games = Mock(return_value=[game("past"), game("upcoming", status="upcoming")])
            player = {"game_id": "past", "athlete_id": "101", "athlete_name": "Role Player",
                      "team_id": "2", "season": "2026"}
            pass_stats = {"category": "passing", "completions/passingAttempts": "7/13",
                          "passingYards": "111", "passingTouchdowns": "1", "interceptions": "0"}
            provider._asset = Mock(return_value=[
                {**player, **pass_stats},
                {**player, "category": "rushing", "rushingAttempts": "6", "rushingYards": "-4"},
                {**player, **pass_stats, "athlete_id": "209", "team_id": "3"},
                {**player, **pass_stats, "athlete_id": "210", "game_id": "upcoming"},
                {**player, "athlete_id": "211", "category": "receiving", "receptions": "0"},
                {**player, **pass_stats, "athlete_id": "-302", "athlete_name": "Team"},
                {**player, **pass_stats, "athlete_id": "212"},
                {**player, **pass_stats, "athlete_id": "212", "passingYards": "222"},
            ])
            rows = provider.player_history("CFB", date(2026, 12, 10))
            self.assertEqual([row["id"] for row in rows], ["101"])
            self.assertEqual(rows[0]["participation_scope"], "box_events")
            self.assertEqual(rows[0]["stats"]["pass_attempts"], 13)
            self.assertEqual(rows[0]["stats"]["passing_yards"], 111)
            self.assertEqual(rows[0]["stats"]["rushing_yards"], -4)
            self.assertTrue(rows[0]["participated"])


if __name__ == "__main__":
    unittest.main()
