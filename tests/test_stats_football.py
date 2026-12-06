import csv
from datetime import date
import gzip
import io
from types import SimpleNamespace
import unittest

from pipeline.sources.stats_football import DATASETS, collect_football_stats


class FootballFeed:
    @staticmethod
    def csv_bytes(rows):
        stream = io.StringIO()
        writer = csv.DictWriter(stream, list(dict.fromkeys(key for row in rows for key in row)))
        writer.writeheader()
        writer.writerows(rows)
        return stream.getvalue().encode()

    def __init__(self, supplement=False):
        self.games_requested = []
        self.supplement = supplement
        self.tables = {
            "teams": [{"team_id": "1", "display_name": "Alpha", "classification": "fbs"},
                      {"team_id": "2", "display_name": "Beta", "classification": "fcs"},
                      {"team_id": "3", "display_name": "Other", "classification": "d2"}],
            "rosters": [{"team_id": "1", "athlete_id": "110", "full_name": "Player", "position_abbreviation": "QB"},
                        {"team_id": "2", "athlete_id": "220", "full_name": "Rostered"},
                        {"team_id": "3", "athlete_id": "330", "full_name": "Outside"}],
            "schedule": [
                {"game_id": "old", "game_date": "2026-11-28T17:00Z", "status": "STATUS_FINAL",
                 "home_id": "1", "away_id": "2", "home_score": 22, "away_score": 11},
                {"game_id": "short", "game_date": "2026-11-30T17:00Z", "status": "STATUS_FINAL",
                 "home_id": "1", "away_id": "2", "home_score": 11, "away_score": 14},
                {"game_id": "future", "game_date": "2026-12-10T17:00Z", "status": "STATUS_FINAL",
                 "home_id": "1", "away_id": "2", "home_score": 94, "away_score": 90},
            ],
            "team_box": [
                {"game_id": "old", "team_id": "1", "totalYards": 350, "completionAttempts": "9/11",
                 "turnovers": 1, "possessionTime": "31:30"},
                {"game_id": "old", "team_id": "2", "totalYards": 170, "thirdDownEff": "2-8", "turnovers": 2},
                {"game_id": "short", "team_id": "1", "completionAttempts": "1/9"},
            ],
            "player_box": [
                {"game_id": "old", "team_id": "1", "athlete_id": "110", "category": "passing",
                 "completions/passingAttempts": "9/11", "passingYards": 170, "interceptions": 0},
                {"game_id": "short", "team_id": "1", "athlete_id": "110", "category": "passing",
                 "completions/passingAttempts": "1/9", "passingYards": 30, "interceptions": 1},
                {"game_id": "old", "team_id": "1", "athlete_id": "110", "category": "interceptions", "interceptions": 2},
                {"game_id": "old", "team_id": "1", "athlete_id": "110", "category": "interceptions", "interceptions": 2},
                {"game_id": "old", "team_id": "1", "athlete_id": "-1", "athlete_name": "Team",
                 "category": "fumbles", "fumbles": 1},
            ],
        }

    def get_bytes(self, url):
        name = next(name for name, asset in DATASETS.items() if url.endswith(asset.format(season=2026)))
        raw = self.csv_bytes(self.tables[name])
        return gzip.compress(raw) if name == "rosters" else raw

    def get_json(self, url, params):
        final = {"type": {"name": "STATUS_FINAL"}}
        if url.endswith("/scoreboard"):
            return {"events": [{"id": "added", "status": final}] if self.supplement else []}
        self.games_requested.append(params["event"])
        return {"header": {"season": {"year": 2026}, "competitions": [{
            "id": "added", "date": "2026-12-06T01:00Z", "status": final,
            "competitors": [{"homeAway": "home", "id": "2", "score": "20"},
                            {"homeAway": "away", "id": "1", "score": "28"}]}]},
            "boxscore": {"teams": [{"team": {"id": "1"}, "statistics": [{"name": "totalYards", "displayValue": "450"}]}],
                         "players": [{"team": {"id": "1"}, "statistics": [{"name": "passing", "keys": ["passingYards"],
                                                                            "athletes": [{"athlete": {"id": "110"}, "stats": ["200"]}]}]}]}}


class FootballStatsTests(unittest.TestCase):
    def test_verified_teams_players_and_weighted_stats(self):
        data = collect_football_stats("CFB", SimpleNamespace(client=FootballFeed()), date(2026, 12, 6))
        teams = {row["id"]: row for row in data["teams"]["rows"]}
        players = {row["id"]: row for row in data["players"]["rows"]}
        self.assertEqual({k: v["group"] for k, v in teams.items()}, {"1": "FBS", "2": "FCS"})
        self.assertEqual(teams["1"]["stats"]["games"], 2)
        self.assertEqual(teams["1"]["stats"]["points_per_game"], 16.5)
        self.assertEqual(teams["1"]["stats"]["completion_pct"], 0.5)
        self.assertEqual(teams["1"]["stats"]["opp_third_down_pct"], 0.25)
        self.assertEqual(teams["1"]["stats"]["total_yards_per_game"], 350)
        self.assertEqual(teams["1"]["stats"]["possession_per_game"], 31.5)
        self.assertEqual(teams["1"]["stats"]["turnover_margin"], 1)
        self.assertEqual(players["110"]["stats"]["pass_yards"], 200)
        self.assertEqual(players["110"]["stats"]["completion_pct"], 0.5)
        self.assertEqual(players["110"]["stats"]["pass_interceptions"], 1)
        self.assertEqual(players["110"]["stats"]["def_interceptions"], 2)
        self.assertEqual(players["220"]["stats"], {})
        self.assertEqual(set(players), {"110", "220"})

    def test_new_verified_final_from_espn_merges_once(self):
        client = FootballFeed(supplement=True)
        data = collect_football_stats("CFB", SimpleNamespace(client=client), date(2026, 12, 6))
        alpha = next(row["stats"] for row in data["teams"]["rows"] if row["id"] == "1")
        player = next(row["stats"] for row in data["players"]["rows"] if row["id"] == "110")
        self.assertEqual(client.games_requested, ["added"])
        self.assertEqual(alpha["games"], 3)
        self.assertEqual(alpha["total_yards_per_game"], 400)
        self.assertEqual(player["games_recorded"], 3)
        self.assertEqual(player["pass_yards"], 400)
        self.assertIn("December 5", data["scope"])
