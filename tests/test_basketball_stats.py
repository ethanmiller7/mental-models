import csv
from datetime import date
import io
from types import SimpleNamespace
import unittest

from pipeline.sources.stats_basketball import collect_basketball_stats


def csv_text(rows):
    out = io.StringIO()
    table = csv.DictWriter(out, fieldnames=sorted({key for row in rows for key in row}))
    table.writeheader()
    table.writerows(rows)
    return out.getvalue()


def game(id_, start, home_id, away_id, home, away):
    return {"game_id": id_, "start_date": start, "home_id": home_id, "away_id": away_id,
            "home_score": home, "away_score": away, "season": 2027, "season_type": 2,
            "status_type_completed": "true", "status_type_name": "STATUS_FINAL"}


def player(game_id, team, athlete, name, minutes, points, rebounds=0, assists=0, **extra):
    return {"game_id": game_id, "team_id": team, "athlete_id": athlete, "athlete_display_name": name,
            "athlete_position_abbreviation": "G", "minutes": minutes, "points": points,
            "rebounds": rebounds, "assists": assists, "blocks": 0, "steals": 0, "did_not_play": "false", **extra}


class Client:
    def __init__(self):
        self.calls = []

    def get_json(self, url, params):
        self.calls.append((url, params))
        return {"sports": [{"leagues": [{"teams": [{"team": {"id": i, "displayName": name, "abbreviation": i}}
                                                   for i, name in (("1", "North"), ("2", "South"), ("3", "East"))]}]}]}

    def get_text(self, url, **_):
        self.calls.append(url)
        if "_schedules" in url:
            rows = [game("local", "2026-12-06T02:00:00Z", "1", "2", 70, 60),
                    game("outside", "2026-12-06T22:00:00Z", "1", "9", 80, 70),
                    game("future", "2026-12-07T15:00:00Z", "1", "2", 99, 102)]
        elif "_team_boxscores" in url:
            rows = [{"game_id": "local", "team_id": 1, "sc_poss": 50, "assists": 20,
                     "field_goals_made": 24, "field_goals_attempted": 48,
                     "free_throws_attempted": 10, "offensive_rebounds": 4, "total_turnovers": 8},
                    {"game_id": "local", "team_id": 2, "sc_poss": 50, "assists": 10,
                     "field_goals_made": 20, "field_goals_attempted": 50,
                     "free_throws_attempted": 12, "offensive_rebounds": 5, "total_turnovers": 10},
                    {"game_id": "outside", "team_id": 9, "sc_poss": 65,
                     "field_goals_made": 25, "field_goals_attempted": 50}]
        elif "_player_boxscores" in url:
            played = player("local", 1, 100, "Player Alpha", 30, 20, 10, 3,
                           starter="true", field_goals_made=9, field_goals_attempted=18)
            rows = [played, played, player("outside", 1, 100, "Player Alpha", 25, 0),
                    player("local", 2, 200, "Player Beta", "", "", did_not_play="true"),
                    player("outside", 9, 400, "Outside Division", 10, 8),
                    player("future", 1, 100, "Player Alpha", 40, 70)]
        else:
            rows = [{"season": 2027, "athlete_id": player_id, "team_id": team, "display_name": name,
                     "position_abbreviation": pos}
                    for player_id, team, name, pos in ((100, 1, "Player Alpha", "G"), (200, 2, "Player Beta", "F"),
                                                       (300, 3, "Roster Only", "C"), (400, 9, "Outside Division", "G"))]
        return csv_text(rows)


class BasketballStatsTests(unittest.TestCase):
    def test_ranks_all_division_teams_and_merges_played_and_rostered_players(self):
        client = Client()
        stats = collect_basketball_stats("CBB", SimpleNamespace(client=client), date(2026, 12, 6))
        self.assertEqual(stats["season"], "2026–27")
        teams = {row["id"]: row["stats"] for row in stats["teams"]["rows"]}
        self.assertEqual(set(teams), {"1", "2", "3"})
        self.assertEqual(teams["1"]["games"], 2)
        self.assertEqual(teams["1"]["wins"], 2)
        self.assertEqual(teams["1"]["points_game"], 75)
        self.assertEqual(teams["1"]["points_allowed_game"], 65)
        self.assertEqual(teams["1"]["assists_game"], 20)
        self.assertEqual(teams["1"]["box_games"], 1)
        self.assertEqual(teams["1"]["field_goals_made_pct"], .5)
        self.assertEqual(teams["1"]["opp_field_goals_made_pct"], .45)
        self.assertEqual(teams["1"]["pace"], 56.4)
        self.assertAlmostEqual(teams["1"]["off_rating"], 124.1135, places=4)
        self.assertEqual(teams["3"]["games"], 0)
        self.assertNotIn("win_pct", teams["3"])
        players = {row["id"]: row["stats"] for row in stats["players"]["rows"]}
        self.assertEqual(set(players), {"100", "200", "300"})
        self.assertEqual(players["100"]["games"], 2)
        self.assertEqual(players["100"]["starts"], 1)
        self.assertEqual(players["100"]["points_game"], 10)
        self.assertEqual(players["100"]["points"], 20)
        self.assertEqual(players["100"]["field_goals_made_pct"], .5)
        self.assertEqual(players["100"]["double_doubles"], 1)
        self.assertEqual(players["200"]["games"], 0)
        self.assertNotIn("points_game", players["300"])
        self.assertEqual(len(client.calls), 5)

    def test_womens_source_and_year_follow_the_requested_league(self):
        client = Client()
        stats = collect_basketball_stats("WCBB", SimpleNamespace(client=client), date(2027, 1, 1))
        self.assertEqual(stats["season"], "2026–27")
        self.assertIn("womens-college-basketball", client.calls[0][0])
        self.assertIn("wbb_schedule_2027.csv", client.calls[1])


if __name__ == "__main__":
    unittest.main()
