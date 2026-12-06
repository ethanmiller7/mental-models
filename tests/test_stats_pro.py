from datetime import date
from types import SimpleNamespace
import csv
import io
import unittest

from pipeline.sources.stats_pro import collect_pro_stats
from pipeline.stats import valid_stats


def _csv_rows(rows):
    output = io.StringIO()
    columns = sorted({key for row in rows for key in row})
    writer = csv.DictWriter(output, fieldnames=columns)
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue()


class ProStatsTests(unittest.TestCase):
    day = date(2026, 12, 6)

    def test_nba_regular_season_box_totals_and_current_roster(self):
        def game(id_, season_type, at):
            return {"id": id_, "season_type": season_type, "start_date": at,
                    "status_type_completed": True, "status_type_name": "STATUS_FINAL", "away_id": "1", "home_id": "2",
                    "away_score": 101, "home_score": 100}

        def player(id_, game_id, shots, made, minutes):
            return {"athlete_id": id_, "athlete_display_name": "Fixture player", "game_id": game_id, "team_id": "1",
                    "field_goals_attempted": shots, "field_goals_made": made, "points": 2 * made, "minutes": minutes,
                    "starter": True}

        first = game("first", 2, "2026-12-01T01:00:00Z")
        second = game("second", 2, "2026-12-02T01:00:00Z")
        schedule = [first, second, game("preseason", 1, "2026-09-24T00:00:00Z"), game("future", 2, "2026-12-08T00:00:00Z"),
                    {**game("cup", 2, "2026-12-05T00:00:00Z"), "type_id": 39, "away_id": "-1"}]
        players = [player("1", "first", 5, 5, 40), player("1", "second", 15, 3, 20),
                   player("1", "preseason", 99, 99, 55), player("1", "future", 99, 99, 55)]
        boxes = [{"game_id": "first", "team_id": "1", "total_rebounds": 50, "total_turnovers": 10,
                  "sc_poss": 100, "opp_sc_poss": 100}]

        def asset(_, name):
            return iter({"nba_schedule_2027.csv": schedule, "team_box_2027.csv": boxes, "player_box_2027.csv": players}[name])

        def get_json(url, params, **_):
            if url.endswith("/teams"):
                return {"sports": [{"leagues": [{"teams": [
                    {"team": {"id": "1", "displayName": "Atlanta Hawks", "abbreviation": "ATL"}},
                    {"team": {"id": "2", "displayName": "Boston Celtics", "abbreviation": "BOS"}},
                ]}]}]}
            athletes = [{"id": "1", "displayName": "Fixture player"}, {"id": "2", "displayName": "Signed today"}]
            return {"season": {"year": 2027}, "athletes": athletes if "/teams/1/" in url else []}

        data = collect_pro_stats("NBA", SimpleNamespace(client=SimpleNamespace(get_json=get_json),
                                                         history_provider=SimpleNamespace(_asset=asset)), self.day)
        self.assertTrue(valid_stats({**data, "schema": 1, "sport": "NBA", "as_of": "2026-12-06T14:00:00Z"}, "NBA"))
        self.assertEqual(data["season"], "2026–27")
        self.assertEqual(len(data["teams"]["rows"]), 2)
        player_rows = {row["id"]: row for row in data["players"]["rows"]}
        stats = player_rows["1"]["stats"]
        self.assertEqual(stats["games"], 2)
        self.assertEqual(stats["starts"], 2)
        self.assertEqual(stats["field_goal_pct"], 0.4)
        self.assertEqual(stats["points_per_game"], 8)
        self.assertEqual(player_rows["2"]["stats"], {"games": 0})
        hawks = next(row for row in data["teams"]["rows"] if row["id"] == "1")["stats"]
        self.assertEqual((hawks["wins"], hawks["points_per_game"], hawks["rebounds_per_game"]), (2, 101, 50))
        self.assertEqual(hawks["def_rating"], 100)

    def test_nfl_totals_join_game_ids_and_count_snap_only_appearances(self):
        def game(week):
            return {"season": 2026, "week": week, "status": "final", "start": "2026-12-01T01:00:00Z",
                    "away": {"id": "1", "name": "Falcons", "abbr": "ATL"},
                    "home": {"id": "2", "name": "Bills", "abbr": "BUF"}, "score": {"away": 10, "home": 10}}

        offense = {"game_id": "regular", "team": "ATL", "season_type": "REG", "passing_yards": 150,
                   "sack_yards_lost": 10, "rushing_yards": 40, "completions": 8, "attempts": 10, "fg_att": 1, "fg_made": 1}
        rows = {
            "stats_team_week_2026.csv": [offense, {**offense, "game_id": "playoffs", "season_type": "POST"}],
            "stats_player_week_2026.csv": [{**offense, "player_id": "qb", "player_display_name": "Fixture quarterback"},
                                           {**offense, "team": "BUF", "player_id": "k", "player_display_name": "Fixture kicker"}],
            "roster_2026.csv": [{"gsis_id": "reserve", "full_name": "New roster player", "team": "ATL", "season": 2026},
                                {"full_name": "New practice squad player", "team": "BUF", "season": 2026}],
        }
        snaps = [{"game_id": "regular", "team": "ATL", "pfr_player_id": "qbref", "player": "Fixture quarterback",
                  "stats": {"offensive_snaps": 40}},
                 {"game_id": "regular", "team": "BUF", "pfr_player_id": "dbref", "player": "Fixture corner",
                  "stats": {"defensive_snaps": 22}}]
        client = SimpleNamespace(get_json=lambda *_, **__: {"sports": []}, get_text=lambda url: _csv_rows(rows[url.split("/")[-1]]))
        historical = SimpleNamespace(refresh=60, _nfl_schedule=lambda: {"regular": game(12), "playoffs": game(19)},
                                     _nfl_snap_counts=lambda *_: snaps,
                                     _nfl_player_identities=lambda: {"qbref": "qb", "dbref": "db"})
        data = collect_pro_stats("NFL", SimpleNamespace(client=client, history_provider=historical), self.day)
        self.assertTrue(valid_stats({**data, "schema": 1, "sport": "NFL", "as_of": "2026-12-06T14:00:00Z"}, "NFL"))
        team = next(row for row in data["teams"]["rows"] if row["id"] == "1")["stats"]
        self.assertEqual((team["games"], team["ties"], team["win_pct"]), (1, 1, .5))
        self.assertEqual((team["net_passing_yards"], team["total_yards_per_game"]), (140, 180))
        players = {p["id"]: p["stats"] for p in data["players"]["rows"]}
        self.assertEqual(players["qb"]["games"], 1)
        self.assertEqual(players["qb"]["completion_pct"], .8)
        self.assertEqual(players["db"], {"games": 1, "defensive_snaps": 22})
        self.assertEqual(players["reserve"], {"games": 0})
        self.assertEqual(players["roster:2:new practice squad player"], {"games": 0})
        self.assertEqual(players["k"]["fg_pct"], 1)
