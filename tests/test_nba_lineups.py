from copy import deepcopy
import unittest
from unittest.mock import patch

from pipeline.common import instant
from pipeline.models.rebuild_context import rebuild_context
from pipeline.sources.availability import Availability, _entry
from pipeline.sources.nba_lineups import confirmed_nba_roles


class NBALineupTests(unittest.TestCase):
    def setUp(self):
        self.start = "2026-12-13T22:00:00Z"
        self.observed = instant("2026-12-13T21:42:00Z")
        self.game = {"sport": "NBA", "id": "401910098", "start": self.start, "status": "upcoming",
                     "away": {"id": "2", "name": "Boston Celtics", "abbr": "BOS"},
                     "home": {"id": "17", "name": "Brooklyn Nets", "abbr": "BKN"}}
        self.fixture = {"gameId": "0022600300", "gameStatus": 1, "gameTimeUTC": self.start}
        self.lineup = {"gameId": self.fixture["gameId"], "gameStatus": 1}
        for team, code, identifier in (("awayTeam", "BOS", 1610612738), ("homeTeam", "BKN", 1610612751)):
            self.fixture[team] = {"teamTricode": code, "teamId": identifier}
            self.lineup[team] = {"teamAbbreviation": code, "teamId": identifier, "players": [
                {"personId": 1_600_000 + index, "teamId": identifier, "playerName": f"{code} Player {index}",
                 "lineupStatus": "Confirmed", "rosterStatus": "Active" if position else "Inactive",
                 "position": position, "timestamp": "2026-12-13T16:31:00"}
                for index, position in enumerate(("PG", "SG", "SF", "PF", "C", ""))
            ]}
        self.board = {"scoreboard": {"gameDate": "2026-12-13", "games": [self.fixture]}}

    def test_exact_same_game_official_starters_and_named_inactive(self):
        roles = confirmed_nba_roles(self.game, self.board, {"games": [self.lineup]}, self.observed)
        self.assertEqual(roles["nba_game_id"], "0022600300")
        self.assertEqual(set(roles["teams"]), {"2", "17"})
        self.assertEqual([row["role"] for row in roles["teams"]["2"]], ["starter"] * 5 + ["inactive"])
        report = rebuild_context(self.game, {"nba_roles": roles}, self.observed)
        self.assertEqual(set(report["nba_roles"]["starters"]), {"2", "17"})
        adapter = Availability(None)
        questionable = _entry("BOS Player 0", "Questionable", self.game["away"], "https://official.nba.com/",
                              "2026-12-13T20:00:00Z")
        merged = adapter._merge_nba_roles(self.game, [questionable], roles)
        self.assertEqual({row["name"]: row["status"] for row in merged},
                         {"BOS Player 0": "Active", "BOS Player 5": "Inactive", "BKN Player 5": "Inactive"})

    def test_postgame_wrong_fixture_and_ambiguous_board_fail_closed(self):
        bad_clock = {**self.game, "start": "2026-12-13T22:01:00Z"}
        bad_lineup = {**self.lineup, "gameStatus": 3}
        wrong_side = {**self.lineup, "awayTeam": self.lineup["homeTeam"]}
        for game, board, lineup in ((bad_clock, self.board, self.lineup),
                                    (self.game, self.board, bad_lineup), (self.game, self.board, wrong_side),
                                    (self.game, {"scoreboard": {"gameDate": "2026-12-13", "games": [self.fixture] * 2}}, self.lineup)):
            self.assertEqual(confirmed_nba_roles(game, board, {"games": [lineup]}, self.observed), {})
        self.assertEqual(confirmed_nba_roles(self.game, self.board, {"games": [self.lineup]}, instant(self.start)), {})

    def test_expected_or_future_players_do_not_become_confirmed_starters(self):
        wrong = deepcopy(self.lineup)
        wrong["awayTeam"]["players"][0]["lineupStatus"] = "Expected"
        wrong["homeTeam"]["players"][0]["timestamp"] = "2026-12-13T16:43:00"
        self.assertEqual(confirmed_nba_roles(self.game, self.board, {"games": [wrong]}, self.observed), {})

    def test_unavailable_lineups_preserve_official_pdf_result(self):
        adapter = Availability(None)
        existing = {"state": "official", "source": "https://official.nba.com"}
        with patch.object(adapter, "_nba", return_value=([], existing)), \
                patch("pipeline.sources.availability.now", return_value=self.observed):
            output = adapter.for_game(self.game)
        self.assertEqual(output, {"injuries": [], "injury_coverage": existing})
