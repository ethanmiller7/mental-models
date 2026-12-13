from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pipeline.common import instant, json_bytes
from pipeline.ledger.journal import Journal
from pipeline.ledger.propline_evidence import FIELD, SOURCE, with_private_splits
from pipeline.ledger.propline_vault import PropLineVault
from pipeline.ledger.split_learning import split_learning
from pipeline.publish import _game
from pipeline.sources.sportsbook_splits import normalize_feed
from pipeline.stages import Pipeline, SPLIT_CAPTURE


class PropLinePublicationTests(unittest.TestCase):
    def test_single_book_test_and_public_insight_share_no_raw_values(self):
        captured = instant("2026-12-13T18:40:00Z")
        game = {"id": "123", "sport": "NFL", "start": "2026-12-13T19:00:00Z", "status": "upcoming",
                "home": {"id": "3", "name": "Home"}, "away": {"id": "4", "name": "Away"},
                "projection": {"home": 20, "away": 17}, "captured_at": "2026-12-13T18:40:00Z",
                "markets": [{"id": "spread-1", "slug": "spread-1", "line": -2.5, "family": "spread",
                             "category": "game_lines", "main": True, "includes_overtime": True,
                             "model_version": "tests-v1", "quoted_at": "2026-12-13T18:39:00Z",
                             "quote": {"status": "two_sided"},
                             "sides": [{"key": "home", "model": .53, "face": .51, "long": False},
                                       {"key": "away", "model": .47, "face": .49, "long": True}]}]}
        feed = normalize_feed({"source": SOURCE, "version": 1, "fixtures": [{
            "game_id": "123", "sport": "NFL", "start": game["start"], "home_id": "3", "away_id": "4",
            "markets": [{"family": "spread", "line": -2.5, "kind": "book", "provider": "DraftKings",
                         "provider_id": "draftkings", "scope": "full_game", "includes_overtime": True,
                         "settlement": "binary", "as_of": "2026-12-13T18:38:00Z",
                         "sides": [{"key": "home", "tickets": .41723, "handle": .68723},
                                   {"key": "away", "tickets": .58277, "handle": .31277}]}]}]})
        with TemporaryDirectory() as temporary:
            state = Path(temporary)
            journal = Journal(state)
            pipeline = Pipeline(state)
            pipeline.propline = object()
            pipeline.propline_vault = PropLineVault("test-key-for-a-private-splits-snapshot")
            after_cutoff = {**game}
            pipeline._capture_split_candidate(after_cutoff, game, feed, instant("2026-12-13T18:45:01Z"), captured, {})
            self.assertNotIn(FIELD, after_cutoff)
            clock = instant("2026-12-13T18:40:04Z")
            pipeline._capture_split_candidate(game, game, feed, clock, captured, {})
            self.assertEqual(game[SPLIT_CAPTURE], "candidate")
            self.assertEqual(set(game[FIELD]), {"version", "data"})
            self.assertNotIn("betting_splits", game)
            self.assertNotIn("split_candidate", game)
            journal.save_candidate(game, game, captured, ready_at=clock)
            pipeline._mark_boundaries(game, instant("2026-12-13T18:45:00Z"))
            frozen = journal.at("frozen", game)
            self.assertEqual(frozen["status"], "FROZEN")
            self.assertEqual(game[SPLIT_CAPTURE], "frozen")
            self.assertNotIn(b"0.41723", json_bytes(frozen))
            restored = with_private_splits([(frozen, {}, None)], pipeline.propline_vault)
            result = split_learning(restored)["sports"]["NFL"]
            self.assertEqual(result["candidate_games"], 1)
            self.assertEqual(result["evaluated_games"], 0)
            self.assertEqual(split_learning([(frozen, {}, None)])["sports"]["NFL"]["candidate_games"], 0)

            pub, _ = _game(game, frozen, pipeline.propline_vault)
            insight = pub["propline_split_insight"]["markets"]
            self.assertEqual(insight, [{"family": "spread", "market_id": "spread-1", "match": "exact", "side": "home",
                                        "as_of": "2026-12-13T18:38:00Z"}])
            for private in (b"propline_private", b"split_candidate", b"0.41723", b"0.68723"):
                self.assertNotIn(private, json_bytes(pub))

    def test_active_runs_only_poll_sports_with_an_approaching_freeze(self):
        with TemporaryDirectory() as temporary:
            pipeline = Pipeline(Path(temporary))
            pipeline.propline = object()
            clock = instant("2026-12-13T18:20:00Z")
            near = {"sport": "NBA", "id": "11", "start": "2026-12-13T18:45:00Z"}
            same_sport = {"sport": "NBA", "id": "12", "start": "2026-12-13T19:00:00Z"}
            far = {"sport": "CBB", "id": "99", "start": "2026-12-13T19:00:00Z"}
            entries = {game["id"]: (game, True) for game in (near, same_sport, far)}
            self.assertEqual(pipeline._split_games(entries, clock, True, None), (near, same_sport))
            self.assertEqual(pipeline._split_games(entries, clock, False, None), (near, same_sport, far))
            self.assertEqual(pipeline._split_games(entries, clock, True, {"11": near["start"]}), ())
