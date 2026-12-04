from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from pipeline.sources.cfbd import CollegeFootballData


class CollegeFootballDataTests(unittest.TestCase):
    def test_enriches_only_verified_team_matches_and_reuses_daily_cache(self):
        clock = datetime(2026, 12, 4, 22, tzinfo=timezone.utc)
        game = {"id": "4011", "status": "final", "home": {"name": "Iowa Hawkeyes"},
                "away": {"name": "Iowa State Cyclones"}}
        http = Mock()
        http.get_json.return_value = [
            {"season": 2026, "gameId": 4011, "team": "Iowa", "opponent": "Iowa State",
             "offense": {"drives": 11, "passingPlays": {"ppa": .22}}},
            {"season": 2026, "gameId": 4011, "team": "Iowa State", "opponent": "Kansas",
             "offense": {"drives": 12}},
        ]
        with TemporaryDirectory() as directory, patch("pipeline.sources.cfbd.now", return_value=clock):
            cache = Path(directory) / "cache"
            working = Path(directory) / "working"
            first = CollegeFootballData(http, cache, working, "test-key").enrich([game], 2026)
            again = CollegeFootballData(http, cache, working, "test-key").enrich([game], 2026)
            self.assertEqual(first, again)
            self.assertEqual(first[0]["home"]["stats"], {"drives": 11, "passing_ppa": .22})
            self.assertNotIn("stats", first[0]["away"])
            self.assertEqual(http.get_json.call_count, 1)
            self.assertNotIn("test-key", next(working.iterdir()).read_text())


if __name__ == "__main__":
    unittest.main()
