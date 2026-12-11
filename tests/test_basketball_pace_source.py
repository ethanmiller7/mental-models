from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from pipeline.sources.historical import Historical


class BasketballPaceSourceTests(unittest.TestCase):
    def test_archived_game_tempo_uses_full_game_box(self):
        schedule = [{"game_id": "100", "start_date": "2026-12-01T18:00:00Z", "away_id": "1", "home_id": "2",
                     "away_score": "71", "home_score": "76", "status_type_completed": "true",
                     "status_type_name": "STATUS_FINAL"}]
        boxes = [{"game_id": "100", "team_home_away": "away", "team_id": "1", "sc_poss": "8",
                  "field_goals_attempted": "54", "free_throws_attempted": "18", "offensive_rebounds": "9",
                  "total_turnovers": "14"},
                 {"game_id": "100", "team_home_away": "home", "team_id": "2", "sc_poss": "11",
                  "field_goals_attempted": "54"}]
        with TemporaryDirectory() as directory:
            historical = Historical(None, Path(directory), {})
            historical._asset = Mock(side_effect=[schedule, boxes])
            game, = historical._basketball_games("CBB", 2027, True)
        self.assertEqual(game["away"]["stats"]["possessions"], 66.92)
        self.assertIsNone(game["home"]["stats"]["possessions"])
