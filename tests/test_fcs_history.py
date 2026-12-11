from copy import deepcopy
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from pipeline.sources.historical import Historical, fcs_supplement_team_ids


def event(game_id, week=2, *, status="STATUS_FINAL", start="2026-09-13T02:30Z"):
    return {"id": game_id, "season": {"year": 2026, "type": 2}, "week": {"number": week}, "competitions": [{
        "id": game_id, "date": start, "status": {"type": {"name": status, "state": "post", "completed": True}},
        "competitors": [
            {"id": "147", "homeAway": "away", "team": {"id": "147", "name": "Bobcats"}, "score": "20"},
            {"id": "2440", "homeAway": "home", "team": {"id": "2440", "name": "Wolf Pack"}, "score": "7"},
        ],
    }]}


def payload(events, week=2, year=2026):
    return {"events": events, "season": {"year": year, "type": 2}, "week": {"number": week}}


class FCSHistoryTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.client = Mock()
        self.history = Historical(self.client, Path(directory.name), {"history_seasons": 1})

    def test_distinguishes_completed_games_from_wrong_teams_scores_and_status(self):
        wrong_id = event("5")
        wrong_id["competitions"][0]["competitors"][0]["team"]["id"] = "9"
        no_score = event("6")
        del no_score["competitions"][0]["competitors"][0]["score"]
        self.client.get_json.return_value = payload([
            event("1"), event("2", status="STATUS_SCHEDULED"), event("3", week=3),
            event("4", status="STATUS_FINAL_OVERTIME"), wrong_id, no_score,
        ])
        actual = self.history._fcs_week(2026, 2, 2, 3600)
        self.assertEqual([game["id"] for game in actual], ["1", "4"])
        self.assertEqual((actual[0]["away"]["id"], actual[0]["home"]["id"], actual[0]["score"]),
                         ("147", "2440", {"away": 20, "home": 7}))
        self.assertEqual(self.client.get_json.call_args.kwargs["params"], {
            "dates": "2026", "groups": 81, "seasontype": 2, "week": 2, "limit": 250,
        })

    def test_wrong_season_uses_cached_verified_games(self):
        self.client.get_json.side_effect = [payload([event("1")]), payload([event("2")], year=2025)]
        first = self.history._fcs_week(2026, 2, 2, 0)
        second = self.history._fcs_week(2026, 2, 2, 0)
        self.assertEqual(second, first)
        self.assertEqual([game["id"] for game in second], ["1"])

    @patch("pipeline.sources.historical.FCS_SCHEDULE_WEEKS", ((2, 1), (2, 2)))
    def test_deduplicates_known_games_rejects_conflicts_and_obeys_history_cutoff(self):
        base = [
            {"id": "1", "start": "2026-09-06T00:00:00Z", "score": {"away": 42, "home": 21}},
        ]
        self.history._cfb_games = Mock(return_value=base)
        self.history.cfbd = SimpleNamespace(enrich=lambda games, year: games)
        conflict = event("3", week=1)
        conflicting_copy = deepcopy(conflict)
        conflicting_copy["week"] = {"number": 2}
        conflicting_copy["competitions"][0]["competitors"][0]["score"] = "31"
        weeks = {1: payload([event("1", week=1), conflict], 1), 2: payload([
            event("2"), conflicting_copy, event("4", start="2026-09-15T07:00Z"),
        ])}
        self.client.get_json.side_effect = lambda _, params: weeks[params["week"]]
        actual = self.history.history("CFB", date(2026, 9, 15))
        self.assertEqual([game["id"] for game in actual], ["1", "2"])
        self.assertEqual(actual[0]["score"], {"away": 42, "home": 21})
        self.assertNotIn("fcs_schedule_supplement", actual[0])
        self.assertIs(actual[1]["fcs_schedule_supplement"], True)

    def test_only_recognizes_teams_with_consistent_same_season_supplement_coverage(self):
        def match(game_id, away, home, *, extra=False, season=2026):
            return {"id": game_id, "away": {"id": away}, "home": {"id": home}, "status": "final", "season": season,
                    "fcs_schedule_supplement": extra}

        history = [match(i, "a", "b", extra=True) for i in range(1, 4)]
        history += [match(4, "a", "c"), match(5, "b", "c"), match(6, "c", "b"), match(7, "b", "c")]
        history += [match(i, "c", "d", extra=True, season=2025) for i in range(8, 11)]
        history += [match(10, "e", "d", extra=True, season=2025) for _ in range(3)]
        self.assertEqual(fcs_supplement_team_ids(history, 2026), {"a"})
        self.assertEqual(fcs_supplement_team_ids(history, 2025), {"c", "d"})
