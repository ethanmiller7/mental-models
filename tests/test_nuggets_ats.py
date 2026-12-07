from datetime import datetime, timedelta, timezone
import unittest

from pipeline.common import stamp
from pipeline.nuggets.history_detectors import detect
from pipeline.sources.historical import NFL_GAMES


class HeadToHeadSpreadNuggetTests(unittest.TestCase):
    start = datetime(2026, 12, 8, 1, 15, tzinfo=timezone.utc)
    dallas = {"id": "6", "name": "Dallas Cowboys"}
    seattle = {"id": "26", "name": "Seattle Seahawks"}

    def setUp(self):
        self.game = {"id": "today", "sport": "NFL", "status": "upcoming", "start": stamp(self.start),
                     "away": self.dallas, "home": self.seattle}

    def result(self, offset, *, seattle_home=False, home_score=41, away_score=35, home_spread=-9.5):
        home, away = (self.seattle, self.dallas) if seattle_home else (self.dallas, self.seattle)
        return {"id": str(offset), "sport": "NFL", "start": stamp(self.start - timedelta(days=offset)),
                "home": home, "away": away, "score": {"home": home_score, "away": away_score},
                "closing": {"home_spread": home_spread, "source": NFL_GAMES}}

    def ats_notes(self, history):
        return [note for note in detect(self.game, history, {}, self.start - timedelta(hours=1))
                if note["key"].startswith("series-ats:")]

    def test_covers_use_exact_opponents_and_signed_home_or_away_handicap(self):
        games = [self.result(1), self.result(2, seattle_home=True, home_score=38, away_score=31, home_spread=-5.5),
                 self.result(3, home_score=24, away_score=22, home_spread=-2.5),
                 self.result(4, seattle_home=True, home_score=24, away_score=13, home_spread=-1.),
                 self.result(5, home_score=12, away_score=21, home_spread=-4.5)]
        unrelated = {**self.result(6), "home": {"id": "44", "name": "Other Team"}}
        self.assertEqual(self.ats_notes(games[:4] + [unrelated]), [])
        note, = self.ats_notes(games[::-1] + [unrelated])
        self.assertEqual(note["key"], "series-ats:26")
        self.assertEqual(note["rows"], games)
        self.assertEqual(note["successes"], 5)
        self.assertEqual(note["detail"], "3–2 straight up in those meetings")
        self.assertIn("archived closing spread", note["text"])

    def test_push_or_missing_or_unverified_spread_breaks_active_streak(self):
        winning_older_games = [self.result(i) for i in range(2, 7)]
        recent = self.result(1, home_spread=-6)
        for latest in (recent, {**recent, "closing": {}},
                       {**recent, "closing": {"home_spread": -9.5, "source": "unverified"}},
                       {**recent, "closing": {"home_spread": True, "source": NFL_GAMES}}):
            with self.subTest(latest=latest):
                self.assertEqual(self.ats_notes(winning_older_games + [latest]), [])


if __name__ == "__main__":
    unittest.main()
