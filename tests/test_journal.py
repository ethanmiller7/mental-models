from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pipeline.common import stamp
from pipeline.ledger.journal import MAX_MOVEMENT_POINTS, Journal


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

    def winner_market(self, home, away):
        return {"id": "winner", "family": "moneyline", "sides": [
            {"key": "home", "face": home}, {"key": "away", "face": away},
        ]}

    def test_movement_keeps_observed_candidates_and_quotes_on_separate_clocks(self):
        projection = {"projection": {"home_win": .59, "away_win": .40}}
        self.journal.save_candidate(self.game, projection, self.before(19))
        self.journal.save_quote(self.game, [self.winner_market(.55, .45)], self.before(18))
        self.journal.freeze(self.game, self.before(15))
        digest_before = self.journal.path("frozen", self.game).read_bytes()
        self.journal.save_candidate(self.game, projection, self.before(13))
        self.journal.save_quote(self.game, [self.winner_market(.58, .42)], self.before(12))
        self.journal.save_quote(self.game, [self.winner_market(None, None)], self.before(7))
        self.journal.save_quote(self.game, [self.winner_market(.61, .39)], self.before(2))
        self.journal.save_quote(self.game, [self.winner_market(.99, .01)], self.start)

        result = self.journal.movement({**self.game, "actual_start": stamp(self.before(5))})
        self.assertEqual(result, {"model": [[stamp(self.before(19)), .59, .40]], "polymarket": [
            [stamp(self.before(18)), .55, .45], [stamp(self.before(12)), .58, .42], [stamp(self.before(7)), None, None],
        ]})
        self.assertEqual(self.journal.path("frozen", self.game).read_bytes(), digest_before)

    def test_movement_excludes_regulation_only_winner_quotes(self):
        regulation = {**self.winner_market(.55, .45), "regulation_only": True}
        self.journal.save_quote(self.game, [regulation], self.before(20))
        self.assertEqual(self.journal.movement(self.game), {})

    def test_movement_bounds_observations_and_resets_for_new_start(self):
        market = self.winner_market(0, 1)
        for observation in range(MAX_MOVEMENT_POINTS + 4, 0, -1):
            self.journal.save_quote(self.game, [market], self.before(observation * 5))
        self.journal.save_quote(self.game, [self.winner_market(.2, .8)], self.before(4))
        series = self.journal.movement(self.game)["polymarket"]
        self.assertEqual(len(series), MAX_MOVEMENT_POINTS)
        self.assertEqual(series[-1], [stamp(self.before(4)), .2, .8])
        self.assertEqual(series[-2][1:], [0, 1])

        rescheduled = {**self.game, "start": stamp(self.start + timedelta(hours=2))}
        self.assertEqual(self.journal.movement(rescheduled), {})
        self.journal.save_quote(rescheduled, [market], self.start)
        self.assertEqual(self.journal.movement(rescheduled), {"polymarket": [[stamp(self.start), 0, 1]]})


if __name__ == "__main__":
    unittest.main()
