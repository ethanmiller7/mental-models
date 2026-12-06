from copy import deepcopy
from datetime import date, datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pipeline.common import read_json
from pipeline.publish import publish, validate
from pipeline.stats import refresh_stats, stats_path, valid_stats


DATA = {
    "season": "2026–27", "scope": "Season rosters and finalized games",
    "sources": [{"label": "Score provider", "url": "https://example.com/stats"}],
    "teams": {"metrics": [{"key": "points", "label": "Points"}],
              "rows": [{"id": "team", "name": "Home", "stats": {"points": 105}}]},
    "players": {"metrics": [{"key": "points", "label": "Points"}],
                "rows": [{"id": "one", "name": "Player One", "team": "Home", "stats": {"points": 20}},
                         {"id": "two", "name": "Player Two", "team": "Home", "stats": {}}]},
}


class SeasonStatsTests(unittest.TestCase):
    observed = datetime(2026, 12, 6, 14, tzinfo=timezone.utc)

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.state = Path(temporary.name) / "state"
        self.site = Path(temporary.name) / "site"

    def test_refresh_and_publish_make_partial_roster_rows_available(self):
        result = refresh_stats(self.state, None, date(2026, 12, 6), ("NBA",),
                               load=lambda *_: DATA, clock=lambda: self.observed)
        self.assertEqual(result, {"NBA": True})
        publish(self.state, self.site)
        validate(self.state, self.site)
        self.assertEqual(read_json(self.site / "data/stats/nba.json"), read_json(stats_path(self.state, "NBA")))
        self.assertEqual(read_json(self.site / "data/results.json")["summary"], [])

    def test_valid_snapshot_survives_partial_source_failure(self):
        refresh_stats(self.state, None, date(2026, 12, 6), ("NBA",), load=lambda *_: DATA)
        path = stats_path(self.state, "NBA")
        before = path.read_bytes()

        def load(sp, *_):
            if sp == "NBA":
                raise RuntimeError("source timed out")
            return DATA

        result = refresh_stats(self.state, None, date(2026, 12, 7), ("NBA", "NFL"), load=load)
        self.assertEqual(result, {"NBA": True, "NFL": True})
        self.assertEqual(path.read_bytes(), before)
        self.assertTrue(stats_path(self.state, "NFL").is_file())

    def test_duplicate_players_or_unrecognized_stats_are_invalid(self):
        snapshot = {**deepcopy(DATA), "schema": 1, "sport": "NBA", "as_of": "2026-12-06T14:00:00Z"}
        self.assertTrue(valid_stats(snapshot, "NBA"))
        self.assertFalse(valid_stats(snapshot, "NFL"))
        snapshot["players"]["rows"][1]["id"] = "one"
        self.assertFalse(valid_stats(snapshot, "NBA"))
        snapshot["players"]["rows"][1] = {"id": "two", "name": "Player Two", "stats": {"assists": 3}}
        self.assertFalse(valid_stats(snapshot, "NBA"))
