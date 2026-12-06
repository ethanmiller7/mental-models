from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from pipeline.common import digest, read_json, stamp
from pipeline.ledger.journal import Journal, validated_pregame_backup
from pipeline.pregame_backup import _export_candidates, _restore_candidates


class PregameBackupTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.start = datetime(2026, 12, 6, 20, 30, tzinfo=timezone.utc)
        self.game = {"sport": "NBA", "id": "missed-window", "start": stamp(self.start), "status": "upcoming"}
        self.cutoff = self.start - timedelta(minutes=15)
        self.displayed = {**self.game, "projection": {"home_win": .62}, "markets": []}

    def before(self, minutes):
        return self.start - timedelta(minutes=minutes)

    def envelope(self, game=None, captured=None, ready=None):
        game = game or self.game
        candidate = {"scheduled_start": game["start"], "captured_at": stamp(captured or self.before(25)),
                     "ready_at": stamp(ready or self.before(24)),
                     "game": {**game, "projection": {"home_win": .62}, "markets": []}}
        return {"schema": 1, "candidate": candidate,
                "paper_depth": {"candidate_sha256": digest(candidate), "quotes": {"example": {"size": 10}}}}

    def test_backup_rescues_stale_forecast_at_original_cutoff_and_seals_it(self):
        envelope = self.envelope()
        fetch = Mock(return_value=envelope)
        journal = Journal(self.root, pregame_backup=fetch)
        journal.save_candidate(self.game, {**self.displayed, "projection": {"home_win": .41}}, self.before(50))
        self.assertIsNone(journal.freeze(self.game, self.before(16)))
        fetch.assert_not_called()

        receipt = journal.freeze(self.game, self.cutoff)
        fetch.assert_called_once_with("nba/missed-window", self.cutoff)
        self.assertEqual(receipt["status"], "FROZEN")
        self.assertEqual(receipt["cutoff"], stamp(self.cutoff))
        self.assertEqual(receipt["captured_at"], stamp(self.before(25)))
        self.assertEqual(receipt["capture_source"], "pregame_backup")
        self.assertEqual(receipt["game"]["projection"]["home_win"], .62)
        self.assertEqual(receipt["paper_depth"], envelope["paper_depth"])
        fetch.return_value = self.envelope(captured=self.before(20), ready=self.before(19))
        self.assertEqual(journal.freeze(self.game, self.start), receipt)
        self.assertEqual(fetch.call_count, 1)

    def test_backup_cannot_replace_a_timely_primary_candidate(self):
        fetch = Mock(return_value=self.envelope())
        journal = Journal(self.root, pregame_backup=fetch)
        journal.save_candidate(self.game, self.displayed, self.before(20))
        receipt = journal.freeze(self.game, self.cutoff)
        self.assertEqual(receipt["captured_at"], stamp(self.before(20)))
        self.assertNotIn("capture_source", receipt)
        fetch.assert_not_called()

    def test_late_stale_or_mismatched_backups_are_ineligible(self):
        bad_cases = [
            self.envelope(ready=self.before(14)),
            self.envelope(captured=self.before(36)),
            self.envelope(captured=self.before(22), ready=self.before(23)),
            self.envelope(game={**self.game, "start": stamp(self.start + timedelta(minutes=15))}),
            self.envelope(game={**self.game, "id": "another"}),
            {"schema": 1, "candidate": {"scheduled_start": self.game["start"], "game": self.displayed}},
        ]
        for index, envelope in enumerate(bad_cases):
            with self.subTest(envelope=envelope):
                journal = Journal(self.root / str(index), pregame_backup=Mock(return_value=envelope))
                self.assertIsNone(validated_pregame_backup(self.game, envelope))
                self.assertEqual(journal.freeze(self.game, self.start)["status"], "MISSED")

    def test_handoff_exports_only_ready_forecasts_and_restores_for_scratch_capture(self):
        capture = Journal(self.root / "capture")
        output = self.root / "handoff"
        capture.save_candidate(self.game, self.displayed, self.before(25))
        self.assertEqual(_export_candidates([self.game], capture, output, self.before(34)), 0)
        capture.save_candidate(self.game, self.displayed, self.before(25), ready_at=self.before(24))
        candidate = read_json(capture.working("candidates", self.game))
        capture.save_paper_depth(self.game, candidate, {"example": {"size": 10}})
        self.assertEqual(_export_candidates([self.game], capture, output, self.before(34)), 1)

        scratch = Journal(self.root / "scratch")
        _restore_candidates([self.game], scratch, output)
        self.assertEqual(read_json(scratch.working("candidates", self.game)), candidate)
        self.assertEqual(scratch.candidate_paper_depth(self.game, candidate)["quotes"], {"example": {"size": 10}})
        self.assertIsNone(scratch.at("frozen", self.game))


if __name__ == "__main__":
    unittest.main()
