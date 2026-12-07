from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from pipeline.common import instant
from pipeline.nuggets.archive_sources import parse_game, releases_for
from pipeline.nuggets.warehouse import _read_database, read_fixture, read_history, refresh


class NuggetWarehouseTests(unittest.TestCase):
    as_of = date(2026, 12, 7)
    observed = instant("2026-12-07T14:00:00.350000Z")
    nfl_csv = (
        "game_id,espn,season,gameday,gametime,away_team,home_team,away_score,home_score,location,"
        "game_type,away_coach,home_coach,home_qb_id,home_qb_name,referee,roof,surface,wind,temp,"
        "spread_line,total_line,stadium_id\n"
        "2026_13_DAL_SEA,1001,2026,2026-12-06,13:00,DAL,SEA,17,24,Home,REG,Dallas Coach,Seattle Coach,"
        "00-1,Seattle QB,Test Ref,outdoors,grass,16,43,3.5,42.5,SEA00\n"
        "2026_14_SEA_DAL,1002,2026,2026-12-07,20:00,SEA,DAL,,,Home,REG,Seattle Coach,Dallas Coach,"
        "00-2,Dallas QB,Future Ref,dome,turf,,,9.5,52.5,DAL00\n"
        "2025_13_DAL_SEA,1003,2025,2025-12-06,13:00,DAL,SEA,13,20,Home,REG,Dallas Coach,Seattle Coach,"
        ",,Test Ref,outdoors,grass,,,2.5,43.5,SEA00\n"
    )

    def setUp(self):
        self.output = Path(self.enterContext(tempfile.TemporaryDirectory())) / "nuggets.sqlite"

    def _refresh(self, sport, assets, *, seasons=1, force=False, clock=None, **kwargs):
        def fetch(url, destination):
            content = assets.get(Path(url).name)
            if not content:
                raise OSError("test source unavailable")
            destination.write_text(content, encoding="utf-8")
        with patch("pipeline.nuggets.warehouse.SPORTS", (sport,)), patch(
                "pipeline.nuggets.warehouse.now", return_value=clock or self.observed):
            return refresh(self.output, self.as_of, seasons=seasons, force=force, fetch=fetch, **kwargs)

    def test_nfl_has_verified_historical_fields_and_observed_upcoming_separate(self):
        assets = {"games.csv": self.nfl_csv,
                  "stats_team_week_2026.csv": "game_id,season,team,attempts,passing_20,rushing_20\n"
                                              "2026_13_DAL_SEA,2026,SEA,31,2,1\n",
                  "stats_player_week_2026.csv": "game_id,season,team,player_id,player_display_name,position,attempts\n"
                                                "2026_13_DAL_SEA,2026,SEA,00-1,Seattle QB,QB,31\n"}
        self.assertEqual(self._refresh("NFL", assets), {"NFL": 1})
        game, = read_history(self.output, "NFL", self.as_of, team_ids=["26"])
        self.assertEqual(game["referee"], "Test Ref")
        self.assertEqual(game["venue"], {"id": "SEA00", "roof": "outdoors", "surface": "grass"})
        self.assertEqual(game["conditions"]["weather"]["wind_mph"], 16)
        self.assertEqual(game["closing"]["home_spread"], -3.5)
        self.assertEqual(game["closing"]["total"], 42.5)
        self.assertEqual(game["home"]["stats"]["explosive_plays_20"], 3)
        self.assertTrue(game["players"][0]["starter"])
        self.assertEqual(game["players"][0]["game_id"], game["id"])
        self.assertEqual(read_history(self.output, "NFL", instant("2026-12-06T22:40:00Z")), [])
        self.assertEqual(read_history(self.output, "NFL", self.as_of, team_ids=["unknown"]), [])
        self.assertNotIn("players", read_history(self.output, "NFL", self.as_of, include_players=False)[0])

        fixture = read_fixture(self.output, "NFL", "1002", instant("2026-12-07T14:30:00Z"))
        self.assertEqual(fixture["home"]["coach"], "Dallas Coach")
        self.assertNotIn("qb_name", fixture["home"])
        self.assertNotIn("score", fixture)
        self.assertNotIn("closing", fixture)
        self.assertIsNone(read_fixture(self.output, "NFL", "1001", instant("2026-12-06T14:30:00Z")))
        self.assertIsNone(read_fixture(self.output, "NFL", "1002", instant("2026-12-07T14:00:00.1Z")))

    def test_failed_refresh_preserves_prior_partition_and_older_seasons(self):
        assets = {"games.csv": self.nfl_csv}
        self._refresh("NFL", assets, seasons=2)
        failure = {**assets, "games.csv": self.nfl_csv + '"unfinished quote\n'}
        self._refresh("NFL", failure, force=True, clock=self.observed + timedelta(hours=2))
        self.assertEqual([row["id"] for row in read_history(self.output, "NFL", self.as_of)], ["1003", "1001"])
        with closing(sqlite3.connect(self.output)) as db:
            state = db.execute("SELECT status, row_count, loaded_at FROM source_status "
                               "WHERE sport='NFL' AND season=2026 AND dataset='schedule'").fetchone()
        self.assertEqual(state, ("error", 2, self.observed.isoformat()))

    def test_ordered_history_preserves_reused_ids_without_a_sqlite_temp_sort(self):
        second_old_game = self.nfl_csv.splitlines()[-1].replace(
            "2025_13_DAL_SEA,1003", "2025_13_SEA_DAL,1004",
        ).replace(",13:00,", ",16:00,")
        archive = self.nfl_csv.replace("2025_13_DAL_SEA,1003", "2025_13_DAL_SEA,1001")
        self._refresh("NFL", {"games.csv": archive + second_old_game + "\n"}, seasons=2)
        queries = []

        def traced(path):
            db = _read_database(path)
            db.set_trace_callback(queries.append)
            return db

        with patch("pipeline.nuggets.warehouse._read_database", side_effect=traced):
            history = read_history(self.output, "NFL", self.as_of, include_players=False)
        self.assertEqual([(game["id"], game["season"]) for game in history], [("1001", 2026), ("1004", 2025)])
        with closing(_read_database(self.output)) as db:
            query = next(query for query in queries if "FROM games WHERE" in query)
            details = [row[3] for row in db.execute("EXPLAIN QUERY PLAN " + query)]
        self.assertFalse(any("TEMP B-TREE" in detail for detail in details), details)

    def test_basketball_periods_are_point_totals_at_exact_match(self):
        schedule, *_ = releases_for("CBB", 2027)
        game = {"game_id": "game", "home_id": "home", "away_id": "away", "home_score": "55", "away_score": "54",
                "start_date": "2026-11-02T18:00:00Z", "status_type_completed": "true", "status_type_name": "STATUS_FINAL",
                "format_regulation_periods": "2",
                "home_linescores": "[{'period': 1.0, 'value': 20.0}\n {'period': 2.0, 'value': 35.0}]",
                "away_linescores": "[{'period': 1, 'value': 20} {'period': 2, 'value': 34}]"}
        self.assertEqual(parse_game(schedule, game, self.observed)["period_scores"], {"away": [20, 34], "home": [20, 35]})
        self.assertNotIn("period_scores", parse_game(schedule, {**game, "away_score": "60"}, self.observed))

    def test_cfb_supplements_join_game_and_team_and_merge_player_categories(self):
        assets = {
            "cfb_schedules_2026.csv.gz": "game_id,season,completed,start_date,home_id,away_id,home_points,away_points,venue_id,venue\n"
                                        "401234,2026,true,2026-12-05T18:00:00Z,200,100,14,7,50,Stadium\n",
            "team_box_2026.csv": "game_id,home_away,team_id,rushingYards\n401234,home,200,110\n",
            "player_box_2026.csv": "game_id,athlete_id,athlete_name,team_id,category,passingYards,rushingYards\n"
                                   "401234,p1,Example One,200,passing,230,\n"
                                   "401234,p1,Example One,200,rushing,,11\n"
                                   "401234,p2,Wrong Team,999,rushing,,11\n",
            "adv_drives_2026.csv": "game_id,pos_team_id,drives\n401234,200,12\n",
            "linescores_2026.csv": "game_id,team_id,period,value\n"
                                   + "".join(f"401234,{team},{quarter},{7 if quarter <= scores else 0}\n"
                                             for team, scores in [(200, 2), (100, 1)] for quarter in range(1, 5)),
            "ncaa_mfb_officials_2026.csv.gz": "espn_game_id,official,role\n401234,A Referee,Referee\n",
        }
        self.assertEqual(self._refresh("CFB", assets), {"CFB": 1})
        game, = read_history(self.output, "CFB", self.as_of)
        self.assertEqual(game["venue"], {"id": "50", "name": "Stadium"})
        self.assertEqual(game["home"]["stats"], {"rushing_yards": 110, "drives": 12})
        self.assertEqual(game["period_scores"], {"home": [7, 7, 0, 0], "away": [7, 0, 0, 0]})
        self.assertEqual(game["officials"][0]["name"], "A Referee")
        player, = game["players"]
        self.assertEqual(player["stats"], {"pass_yards": 230, "rush_yards": 11})

    def test_optional_venue_geography_matches_both_id_and_name_and_limits_requests(self):
        assets = {"cfb_schedules_2026.csv.gz":
                  "game_id,season,completed,start_date,home_id,away_id,home_points,away_points,venue_id,venue\n"
                  "right,2026,true,2026-12-05T18:00:00Z,2,1,14,7,50,Test Stadium\n"
                  "wrong_name,2026,true,2026-12-05T18:00:00Z,3,4,7,14,50,Another Stadium\n"
                  "wrong_id,2026,true,2026-12-05T18:00:00Z,3,4,7,14,500,Test Stadium\n"}
        fetch = Mock(return_value=[{"id": 50, "name": "Test Stadium.", "timezone": "America/Chicago",
                                    "latitude": 41.2, "longitude": -91.5, "grass": False, "elevation": "400"}])
        self._refresh("CFB", assets, venue_key="test-token", fetch_venues=fetch)
        self._refresh("CFB", assets, venue_key="test-token", fetch_venues=fetch,
                      clock=self.observed + timedelta(days=29))
        fetch.assert_called_once_with("test-token")
        games = {game["id"]: game for game in read_history(self.output, "CFB", self.as_of)}
        self.assertEqual(games["right"]["venue"]["latitude"], 41.2)
        self.assertEqual(games["right"]["venue"]["timezone"], "America/Chicago")
        self.assertNotIn("elevation_ft", games["right"]["venue"])
        self.assertNotIn("surface", games["right"]["venue"])
        self.assertNotIn("latitude", games["wrong_name"]["venue"])
        self.assertNotIn("latitude", games["wrong_id"]["venue"])
