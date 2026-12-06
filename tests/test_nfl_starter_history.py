from datetime import date
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pipeline.sources.historical import Historical


class NoNetwork:
    def get_text(self, _url):
        raise AssertionError("Existing historical caches should satisfy starter labeling")


class NFLStarterHistoryTests(unittest.TestCase):
    def test_labels_only_qbs_with_matching_finalized_schedule_and_player_records(self):
        start = "2026-12-05T18:00:00Z"

        def player(player_id, *, game="known", team="22", position="QB", kickoff=start):
            return {"id": player_id, "game_id": game, "team_id": team, "position": position, "start": kickoff}

        def fixture(game_id, status, qb_id):
            return {"id": game_id, "start": start, "status": status,
                    "home": {"id": "22", "qb_id": qb_id}, "away": {"id": "21", "qb_id": None}}

        players = [
            player("starter"), player("backup"), player("receiver", position="WR"),
            player("wrong-team", team="4"), player("old-start", kickoff="2026-12-05T17:00:00Z"),
            player("future-qb", game="upcoming"), player("unconfirmed", game="missing-starter"),
        ]
        games = {"known-row": fixture("known", "final", "starter"),
                 "future-row": fixture("upcoming", "upcoming", "future-qb"),
                 "missing-row": fixture("missing-starter", "final", "unmatched-id")}

        with TemporaryDirectory() as temporary:
            history = Historical(NoNetwork(), Path(temporary), {"history_seasons": 1})
            history.cache_dir.mkdir()
            (history.cache_dir / "nfl-games.json").write_text(json.dumps(games))
            player_cache = history.cache_dir / "NFL-2026-players.json"
            original = json.dumps(players)
            player_cache.write_text(original)

            labeled = history.player_history("NFL", date(2026, 12, 6))

            self.assertEqual({row["id"]: row["starter"] for row in labeled if "starter" in row},
                             {"starter": True, "backup": False})
            self.assertEqual(player_cache.read_text(), original)


if __name__ == "__main__":
    unittest.main()
