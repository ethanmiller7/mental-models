from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pipeline.common import stamp
from pipeline.ledger.journal import Journal


class JournalTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.journal = Journal(Path(directory.name))
        self.start = datetime(2026, 12, 5, 1, tzinfo=timezone.utc)
        self.game = {"id": "123", "sport": "NBA", "start": stamp(self.start), "status": "upcoming"}

    def before(self, minutes):
        return self.start - timedelta(minutes=minutes)

    def test_freeze_uses_latest_eligible_forecast_and_is_immutable(self):
        self.journal.save_candidate(self.game, {"projection": {"total": 220}}, self.before(16))
        self.journal.save_candidate(self.game, {"projection": {"total": 215}}, self.before(20))
        self.journal.save_candidate(self.game, {"projection": {"total": 230}}, self.before(14))

        self.assertIsNone(self.journal.freeze(self.game, self.before(16)))
        receipt = self.journal.freeze(self.game, self.before(12))
        self.assertEqual(receipt["captured_at"], stamp(self.before(16)))
        self.assertEqual(receipt["game"]["projection"]["total"], 220)
        self.assertEqual(self.journal.freeze(self.game, self.start), receipt)

    def test_freeze_records_missed_cutoff(self):
        receipt = self.journal.freeze(self.game, self.before(12))
        self.assertEqual(receipt["status"], "MISSED")
        self.assertIsNone(receipt["captured_at"])

    def test_closing_quote_precedes_verified_early_start(self):
        for minutes, price in ((9, .56), (3, .61)):
            markets = [{"id": "winner", "sides": [{"key": "home", "face": price}]}]
            self.journal.save_quote(self.game, markets, self.before(minutes))
        verified = {**self.game, "status": "final", "actual_start": stamp(self.before(5))}

        self.journal.close(verified, self.start)
        receipt = self.journal.at("closing", self.game)
        self.assertEqual(receipt["quotes"]["winner"],
                         {"captured_at": stamp(self.before(9)), "sides": {"home": .56}})


if __name__ == "__main__":
    unittest.main()
