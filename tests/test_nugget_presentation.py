from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pipeline.nuggets.presentation import load_nuggets, remember_nuggets, saved_nuggets


class NuggetPresentationTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.state = Path(temporary.name)
        self.card = {"category": "schedule", "text": "Dallas won six straight Monday road games.",
                     "n": 6, "seasons": "2017–2026", "source": "nflverse"}
        self.game = {"sport": "NFL", "id": "123", "away": {"id": "6"}, "home": {"id": "26"},
                     "status": "upcoming", "start": "2026-12-08T01:15:00Z",
                     "nugget_status": "ready", "nugget_as_of": "2026-12-07T23:30:00Z", "nuggets": [self.card]}

    def remember(self, *games):
        remember_nuggets(self.state, {"schema": 1, "games": list(games)})

    def saved(self, game=None):
        return saved_nuggets(self.game if game is None else game, load_nuggets(self.state))

    def test_carries_cards_after_kickoff_without_touching_frozen_record(self):
        freeze = self.state / "ledger" / "frozen" / "nfl_123.json"
        freeze.parent.mkdir(parents=True)
        freeze.write_text("original fixture", encoding="utf-8")
        self.remember(self.game)
        expected = self.saved()
        for status in ("live", "final"):
            game = {**self.game, "status": status, "nugget_status": "not_scanned", "nuggets": [], "nugget_as_of": None}
            self.assertEqual(self.saved(game), expected)
            self.remember(game)
            self.assertEqual(self.saved(game), expected)
        self.assertEqual(freeze.read_text(encoding="utf-8"), "original fixture")

    def test_degraded_scan_keeps_cards_and_new_none_clears_them(self):
        self.remember(self.game)
        expected = self.saved()
        for status in ("unavailable", "partial", "insufficient_history"):
            self.remember({**self.game, "nugget_status": status, "nuggets": [], "nugget_as_of": "2026-12-08T00:15:00Z"})
            self.assertEqual(self.saved(), expected)
        self.remember({**self.game, "nugget_status": "none", "nuggets": [], "nugget_as_of": "2026-12-07T23:15:00Z"})
        self.assertEqual(self.saved(), expected)
        self.remember({**self.game, "nugget_status": "none", "nuggets": [], "nugget_as_of": "2026-12-08T00:15:00Z"})
        self.assertIsNone(self.saved())

    def test_replacement_teams_new_start_and_earlier_actual_tip_invalidate_cards(self):
        self.remember(self.game)
        for replacement in ({"away": self.game["home"], "home": self.game["away"]},
                            {"start": "2026-12-08T02:00:00Z"},
                            {"actual_start": "2026-12-07T23:20:00Z"}):
            with self.subTest(replacement=replacement):
                self.assertIsNone(self.saved({**self.game, **replacement}))
        self.remember()
        self.assertEqual(load_nuggets(self.state), {})

    def test_requires_verified_capture_time_and_cards(self):
        for replacement in ({"status": "live"}, {"nugget_as_of": self.game["start"]},
                            {"nugget_as_of": "2026-12-07T23:30:00"},
                            {"nuggets": [{"text": "Legacy generic note"}]}):
            with self.subTest(replacement=replacement):
                self.remember({**self.game, **replacement})
                self.assertIsNone(self.saved())


if __name__ == "__main__":
    unittest.main()
