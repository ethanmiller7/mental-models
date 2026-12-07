from datetime import timedelta
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from pipeline.common import SPORTS, instant, stamp, write_json
from pipeline.nuggets.fixtures import nba_assignments, parse_fixture
from pipeline.nuggets.miner import SlateMiner, _eligible_archive, select_cards
from pipeline.nuggets.presentation import remember_nuggets
from pipeline.publish import _feed_files


class BroadcastAnomalyMinerTests(unittest.TestCase):
    capture = instant("2026-12-07T23:00:00Z")
    start = "2026-12-08T01:00:00Z"
    game = {"sport": "NBA", "id": "match", "start": start, "status": "upcoming",
            "away": {"id": "14", "name": "Miami Heat", "location": "Miami"},
            "home": {"id": "11", "name": "Indiana Pacers", "location": "Indiana"}}

    def history(self):
        return [{"id": str(i), "sport": "NBA", "start": stamp(self.capture - timedelta(days=i + 1)),
                 "status": "final", "season": 2026 if i < 15 else 2025, "source": "hoopR",
                 "home": {"id": "11"}, "away": {"id": "14"}, "score": {"home": 88, "away": 110}}
                for i in range(30)]

    def candidate(self, name, category, rows, **fields):
        return {"category": category, "text": name, "key": name, "rows": rows,
                "successes": len(rows), "baseline": .5, **fields}

    def test_extremity_and_diversity_and_no_padding(self):
        history = self.history()
        rows = [self.candidate("Ten straight in this building.", "venue", history[:10]),
                self.candidate("Seven straight at this court.", "venue", history[10:17]),
                self.candidate("Five straight in this series.", "venue", history[17:22]),
                self.candidate("Different venue headline with duplicate games.", "venue", history[:10]),
                self.candidate("Ten in the same coaching spot.", "coach", history[:10]),
                self.candidate("Four road wins with two conditions.", "compound", history[:4]),
                self.candidate("Won its last five games.", "schedule", history[:5]),
                self.candidate("Four of six in this spot.", "script", history[:6], successes=4),
                self.candidate("Fake proof.", "player", [*history[:4], {**history[4], "id": "unknown"}])]
        cards = select_cards(rows, self.game, history)
        self.assertEqual(len(cards), 3)
        self.assertEqual(cards[0]["n"], 10)
        self.assertEqual([row["category"] for row in cards].count("venue"), 2)
        self.assertEqual(cards[0]["source"], "hoopR")

    def test_archive_requires_finals_known_before_capture(self):
        prior = self.history()[0]
        rows = [prior, prior, {**prior, "id": "late", "observed_at": self.start},
                {**prior, "id": "not-final", "status": "live"},
                {**prior, "id": "wrong-sport", "sport": "CBB"}, {**prior, "id": "short-score", "score": {"home": 1}}]
        self.assertEqual(_eligible_archive(rows, "NBA", self.capture), [prior])

    def test_preseason_lookalike_or_post_tip_summary_is_rejected(self):
        fixture = {"id": "match", "date": self.start, "status": {"type": {"state": "pre"}},
                   "competitors": [{"homeAway": side, "team": self.game[side]} for side in ("home", "away")]}
        summary = {"header": {"competitions": [fixture]}, "gameInfo": {"venue": {"id": "2183"}}}
        verified = parse_fixture(self.game, summary, "https://example.test", self.capture)
        self.assertEqual(verified["venue"]["id"], "2183")
        self.assertIsNone(parse_fixture(self.game, summary, "https://example.test", instant(self.start)))
        fixture["status"]["type"]["state"] = "post"
        self.assertIsNone(parse_fixture(self.game, summary, "https://example.test", self.capture))

    def test_official_nba_assignments_require_unique_team_pair_and_date(self):
        fixture = ("<h1>NBA Referee Assignments</h1><div class='entry-meta'>December 7, 2026</div>"
                   "<table><tr><td>Miami @ Indiana</td><td><a>A. Official (#5)</a></td>"
                   "<td>B. Official (#6)</td><td>C. Official (#9)</td></tr></table>")
        results = nba_assignments(fixture, [self.game], self.capture)
        self.assertEqual(results["NBA:match"]["officials"][0]["name"], "A. Official")
        self.assertFalse(nba_assignments(fixture, [self.game], self.capture + timedelta(days=1)))
        self.assertFalse(nba_assignments(fixture, [self.game, {**self.game, "id": "duplicated"}], self.capture))

    def test_publication_replaces_old_nuggets_without_changing_the_receipt(self):
        game = {**self.game, "markets": [], "projection": {"away_win": .65},
                "nuggets": [{"text": "Won its last 5 recorded games."}]}
        with TemporaryDirectory() as tmp:
            state = Path(tmp)
            path = state / "working" / "slate.json"
            write_json(path, {"games": [game], "generated_at": stamp(self.capture)})
            original = path.read_bytes()
            public = dict(_feed_files(state))["data/slate.json"]["games"][0]
            self.assertEqual(public["projection"], game["projection"])
            self.assertEqual(public["nuggets"], [])
            self.assertEqual(public["nugget_status"], "unavailable")
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(SlateMiner(state, self.start, self.history()).scan(game), ([], "not_scanned", None))

    def test_completed_scans_for_every_sport_do_not_require_a_card(self):
        with TemporaryDirectory() as tmp:
            state = Path(tmp)
            path = state / "cache" / "nuggets.sqlite"
            path.parent.mkdir()
            path.touch()
            for sport in SPORTS:
                with self.subTest(sport=sport):
                    scores = ({"home": 98, "away": 78}, {"home": 78, "away": 98})
                    rows = [{**row, "sport": sport, "score": scores[i % 2]}
                            for i, row in enumerate(self.history()[:6])]
                    with patch("pipeline.nuggets.miner.read_history", return_value=rows), \
                         patch("pipeline.nuggets.miner.read_fixture", return_value=None):
                        game = {**self.game, "sport": sport}
                        miner = SlateMiner(state, self.capture)
                        self.assertEqual(miner.scan(game), ([], "none", stamp(self.capture)))
                        no_history = {**game, "away": {"id": "unseen", "name": "Unseen Team"}}
                        self.assertEqual(miner.scan(no_history), ([], "insufficient_history", stamp(self.capture)))

    def test_optional_read_failure_preserves_supported_cards_and_reports_partial(self):
        def history(path, sport, captured, *, include_players=True, team_ids=None):
            if include_players:
                raise sqlite3.OperationalError("temporary player archive failure")
            return self.history()

        with TemporaryDirectory() as tmp:
            state = Path(tmp)
            path = state / "cache" / "nuggets.sqlite"
            path.parent.mkdir()
            path.touch()
            with patch("pipeline.nuggets.miner.read_history", side_effect=history), \
                 patch("pipeline.nuggets.miner.read_fixture", return_value=None), self.assertLogs(level="WARNING"):
                cards, status, captured = SlateMiner(state, self.capture).scan(self.game)
            self.assertTrue(cards)
            self.assertEqual(status, "partial")
            self.assertEqual(captured, stamp(self.capture))

    def test_slate_publishes_counts_for_all_five_sports(self):
        with TemporaryDirectory() as tmp:
            state = Path(tmp)
            write_json(state / "working" / "slate.json", {"games": [self.game], "generated_at": stamp(self.capture)})
            coverage = dict(_feed_files(state))["data/slate.json"]["nugget_coverage"]
        self.assertEqual(set(coverage), set(SPORTS))
        self.assertEqual(coverage["NBA"], {"unavailable": 1})
        self.assertEqual(coverage["CFB"], {})

    def test_published_pregame_cards_survive_kickoff_but_not_a_changed_start(self):
        with TemporaryDirectory() as tmp:
            state = Path(tmp)
            path = state / "working" / "slate.json"
            cards = [{"category": "venue", "text": "Seven straight meetings won at this venue.",
                      "n": 7, "source": "hoopR", "seasons": "2024–2026"}]
            pregame = {**self.game, "nuggets": cards, "nugget_status": "ready", "nugget_as_of": stamp(self.capture)}
            remember_nuggets(state, {"schema": 1, "games": [pregame]})
            for status, start, expected in (("upcoming", self.start, []), ("live", self.start, cards),
                                            ("final", self.start, cards), ("live", "2026-12-08T01:30:00Z", [])):
                with self.subTest(status=status, start=start):
                    game = {**self.game, "status": status, "start": start}
                    write_json(path, {"games": [game], "generated_at": stamp(self.capture)})
                    public = dict(_feed_files(state))["data/slate.json"]["games"][0]
                    self.assertEqual(public["nuggets"], expected)
