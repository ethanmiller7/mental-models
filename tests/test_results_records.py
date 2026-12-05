from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pipeline.common import read_json, stamp, write_json
from pipeline.ledger.journal import Journal
from pipeline.ledger.metrics import qualified_play_side
from pipeline.publish import publish


class ResultsRecordTests(unittest.TestCase):
    start = datetime(2026, 12, 5, 1, tzinfo=timezone.utc)
    prop = {"id": "points", "label": "20+ Points", "category": "player_props", "family": "points",
            "sides": [{"key": "yes", "model": .60, "face": .52, "edge": .08, "tier": "MENTAL PLAY"},
                      {"key": "no", "model": .40, "face": .48, "edge": -.08, "tier": "PASS"}]}
    moneyline = {"id": "winner", "label": "Winner", "category": "game_lines", "family": "moneyline",
                 "sides": [{"key": "home", "model": .47, "face": .42, "edge": .05, "tier": "UNDERDOG VALUE"},
                           {"key": "away", "model": .53, "face": .58, "edge": -.05, "tier": "CAUTION"}]}

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state = Path(directory.name) / "state"
        self.site = Path(directory.name) / "site"
        self.journal = Journal(self.state)

    def freeze_game(self, id_, home_win, actual, *, markets=(), verified=True):
        game = {"id": id_, "sport": "NBA", "status": "upcoming", "start": stamp(self.start),
                "away": {"id": "away", "name": "Away"}, "home": {"id": "home", "name": "Home"},
                "projection": {"home_win": home_win, "away_win": 1 - home_win}, "markets": list(markets)}
        self.journal.save_candidate(game, game, self.start - timedelta(minutes=18))
        self.journal.freeze(game, self.start)
        self.journal.record("grades", game, {"verified_final": verified, "actual": actual})
        return game

    def test_counted_plays_and_model_winners_publish_separately_from_market_sides(self):
        pending_prop = {**self.prop, "id": "pending"}
        game = self.freeze_game("priced", .60, {"home": 105, "away": 101},
                                markets=(self.prop, pending_prop, self.moneyline))
        self.journal.record_market_grade(game, {"market_id": "points", "sides": {
            "yes": {"grade": "LOSS"}, "no": {"grade": "WIN"}
        }})
        self.journal.record_market_grade(game, {"market_id": "pending", "sides": {"no": {"grade": "WIN"}}})
        self.journal.record_market_grade(game, {"market_id": "winner", "sides": {
            "home": {"grade": "WIN"}, "away": {"grade": "LOSS"}
        }})
        self.freeze_game("unpriced", .42, {"home": 99, "away": 98})
        self.freeze_game("coinflip", .50, {"home": 101, "away": 99})
        self.freeze_game("tie", .60, {"home": 99, "away": 99})
        self.freeze_game("unverified", .63, {"home": 100, "away": 90}, verified=False)

        publish(self.state, self.site)

        index = read_json(self.site / "data/results.json")
        self.assertEqual(index["winner_records"]["NBA"], {"wins": 1, "losses": 1, "pushes": 1})
        play, = index["summary"]
        self.assertEqual((play["category"], play["tier"], play["wins"], play["losses"], play["win_pct"]),
                         ("player_props", "MENTAL PLAY", 0, 1, 0))
        archive = read_json(self.site / index["archives"]["NBA"][0]["path"])
        priced_rows = next(entry["rows"] for entry in archive["games"] if entry["id"] == "priced")
        self.assertEqual([(row.get("record_kind"), row["grade"]) for row in priced_rows],
                         [("play", "LOSS"), (None, "WIN"), ("play", "PENDING"), (None, "WIN"),
                          ("winner", "WIN"), (None, "LOSS")])

    def test_matchup_detail_publishes_frozen_visuals_and_verified_final_separately(self):
        score_map = {"step": 4, "cells": [[0, 1_000_000]]}
        history = [{"start": stamp(self.start - timedelta(days=2)), "value": 25, "status": "played", "hit": True}]
        game = {"id": "detail", "sport": "NBA", "status": "upcoming", "start": stamp(self.start),
                "away": {"id": "away", "name": "Away"}, "home": {"id": "home", "name": "Home"},
                "projection": {"home_win": .60, "away_win": .40}, "visuals": {"score_map": score_map},
                "markets": [{**self.prop, "prop_projection": {"expected": 21.5, "history": history}}, self.moneyline]}
        self.journal.save_quote(game, game["markets"], self.start - timedelta(minutes=20))
        self.journal.save_candidate(game, game, self.start - timedelta(minutes=20))
        self.journal.freeze(game, self.start - timedelta(minutes=15))
        self.journal.save_quote(game, game["markets"], self.start - timedelta(minutes=5))
        actual = {"home": 111, "away": 108}
        self.journal.record("grades", game, {"verified_final": True, "actual": actual})
        frozen_file = self.journal.path("frozen", game)
        frozen_bytes = frozen_file.read_bytes()
        write_json(self.state / "working" / "slate.json", {"games": [{**game, "status": "final", "visuals": {}}]})

        publish(self.state, self.site)

        published, = read_json(self.site / "data/slate.json")["games"]
        descriptor = published["details"]
        self.assertTrue(descriptor["visuals"])
        self.assertNotIn("score_map", published["visuals"])
        self.assertNotIn("prop_projection", published["markets"][0])
        bundle = read_json(self.site / descriptor["path"])
        self.assertEqual(bundle["version"], descriptor["version"])
        self.assertEqual(bundle["score_map"], score_map)
        self.assertEqual(bundle["props"]["points"]["history"], history)
        self.assertEqual(bundle["final_score"], actual)
        self.assertEqual(bundle["movement"]["polymarket"][-1][0], stamp(self.start - timedelta(minutes=5)))
        self.assertEqual(frozen_file.read_bytes(), frozen_bytes)
        assistant = read_json(self.site / "data/wayumsin/nba/detail.json")
        self.assertEqual(assistant["game"]["details"], descriptor)
        self.assertEqual(assistant["game"]["freeze"]["status"], "FROZEN")
        self.assertEqual(assistant["game"]["projection"], game["projection"])
        self.assertNotIn("visuals", assistant["game"])
        self.assertNotIn("rules", assistant["game"]["markets"][0])

    def test_qualification_uses_highest_distinct_positive_edge_on_main_market(self):
        home = {"key": "home", "model": .60, "face": .54, "edge": .06, "tier": "STRONG PLAY"}
        away = {**home, "key": "away"}
        market = {"family": "spread", "sides": [home, away]}
        self.assertIsNone(qualified_play_side(market))
        market["sides"][1] = {**away, "face": .55, "edge": .05}
        self.assertEqual(qualified_play_side(market), "home")
        self.assertIsNone(qualified_play_side({**market, "main": False}))


if __name__ == "__main__":
    unittest.main()
