from datetime import date
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pipeline.sources.historical import Historical, NFL_PLAYERS, NFLVERSE


SNAPS_URL = f"{NFLVERSE}/snap_counts/snap_counts_2026.csv"
START = "2026-11-29T21:25:00Z"


class FixtureSource:
    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def get_text(self, url):
        self.calls.append(url)
        if url not in self.responses:
            raise RuntimeError("Unavailable fixture source")
        return self.responses[url]


class NFLPropParticipationTests(unittest.TestCase):
    def seed_history(self, directory, client):
        history = Historical(client, Path(directory), {"history_seasons": 1})
        history.cache_dir.mkdir()
        covered = {"id": "espn-covered", "status": "final", "start": START,
                   "home": {"id": "22"}, "away": {"id": "28"}}
        games = {"covered": covered, "uncovered": {**covered, "id": "espn-uncovered"},
                 "upcoming": {**covered, "id": "espn-future", "status": "upcoming"}}
        player = {"id": "gsis-receiver", "name": "Receiver One", "team_id": "22", "position": "WR",
                  "game_id": "espn-covered", "start": START, "participated": True,
                  "stats": {"targets": 3, "receptions": 2, "receiving_tds": 1}}
        (history.cache_dir / "nfl-games.json").write_text(json.dumps(games))
        (history.cache_dir / "NFL-2026-players.json").write_text(json.dumps([player]))
        return history, player

    def test_join_uses_verified_id_game_team_and_each_snap_unit(self):
        client = FixtureSource({
            NFL_PLAYERS: "pfr_id,gsis_id\npfr-receiver,gsis-receiver\npfr-reserve,gsis-reserve\n"
                         "pfr-other,gsis-other\npfr-ambiguous,ambiguous-one\npfr-ambiguous,ambiguous-two\n",
            SNAPS_URL: "game_id,pfr_player_id,team,player,position,offense_snaps,defense_snaps,st_snaps,offense_pct\n"
                       "covered,pfr-receiver,ARI,Alternate Spelling,WR,40,0,2,0.62\n"
                       "covered,pfr-reserve,ARI,Reserve TE,TE,0,0,13,0\n"
                       "covered,pfr-other,WAS,Only Away,TE,5,0,7,0.07\n"
                       "covered,pfr-other,DAL,Wrong Team,TE,5,0,7,0.07\n"
                       "covered,pfr-ambiguous,ARI,Ambiguous ID,TE,1,0,2,0.01\n"
                       "covered,pfr-other,ARI,No Snaps,TE,0,0,0,0\n"
                       "uncovered,pfr-reserve,ARI,No Team Box,TE,12,0,3,0.2\n"
                       "upcoming,pfr-reserve,ARI,Upcoming Game,TE,12,0,3,0.2\n",
        })
        with TemporaryDirectory() as directory:
            history, player = self.seed_history(directory, client)
            legacy = history.player_history("NFL", date(2026, 12, 6))
            self.assertEqual(legacy, [player])
            self.assertEqual(client.calls, [])

            enriched = {row["id"]: row for row in history.player_history("NFL", date(2026, 12, 6),
                                                                         with_participation=True)}
            self.assertEqual(set(enriched), {"gsis-receiver", "gsis-reserve"})
            receiver = enriched["gsis-receiver"]
            self.assertEqual(receiver["name"], "Receiver One")
            self.assertEqual(receiver["stats"], {**player["stats"], "offensive_snaps": 40,
                                                 "defensive_snaps": 0, "special_teams_snaps": 2,
                                                 "offensive_snap_share": .62})
            reserve = enriched["gsis-reserve"]
            self.assertTrue(reserve["participated"])
            self.assertEqual(reserve["stats"]["offensive_snaps"], 0)
            self.assertEqual(reserve["stats"]["offensive_snap_share"], 0)
            self.assertEqual(reserve["stats"]["special_teams_snaps"], 13)
            self.assertEqual(reserve["stats"]["targets"], 0)
            self.assertEqual(reserve["stats"]["receiving_tds"], 0)
            self.assertEqual(reserve["stats"]["longest_reception"], 0)
            self.assertNotIn("passing_epa", reserve["stats"])
            self.assertEqual(history.player_history("NFL", date(2026, 12, 6)), [player])
            self.assertEqual(history.player_history("NFL", date(2026, 11, 29), with_participation=True), [])

    def test_unavailable_feed_without_cache_preserves_observed_player_rows(self):
        with TemporaryDirectory() as directory:
            history, player = self.seed_history(directory, FixtureSource({}))
            with self.assertLogs("pipeline.sources.historical", level="WARNING"):
                self.assertEqual(history.player_history("NFL", date(2026, 12, 6), with_participation=True), [player])


if __name__ == "__main__":
    unittest.main()
