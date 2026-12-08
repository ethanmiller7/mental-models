from datetime import datetime, timedelta, timezone
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
import unittest

from pipeline.common import read_json, stamp
from pipeline.ledger.journal import ledger_rows
from pipeline.stages import Pipeline


class PipelineStageTest(unittest.TestCase):
    start = datetime(2026, 12, 4, 23, tzinfo=timezone.utc)

    def setUp(self):
        self.clock = self.start - timedelta(minutes=18)
        self.settled = None
        random = Random(71)
        self.training = []
        for index in range(110):
            away, home = random.sample(range(12), 2)
            self.training.append({
                "id": f"history-{index}", "sport": "NFL", "status": "final",
                "start": stamp(self.start - timedelta(days=index + 1)),
                "away": {"id": str(away), "name": f"Away {away}"},
                "home": {"id": str(home), "name": f"Home {home}"},
                "score": {"away": random.choice([14, 17, 21, 24, 28, 31]),
                          "home": random.choice([14, 17, 21, 24, 28, 31])},
            })

    def game(self):
        return {"id": "nfl-first-freeze", "sport": "NFL", "start": stamp(self.start), "status": "upcoming",
                "away": {"id": "2", "name": "Away"}, "home": {"id": "4", "name": "Home"}}

    def schedule(self, sport, date):
        return [self.game()] if sport == "NFL" else []

    def history(self, sport, date):
        return self.training if sport == "NFL" else []

    def player_history(self, sport, date):
        return []

    def conditions(self, game):
        return {}

    def details(self, game):
        return {**game, "status": "final", "verified_final": True, "score": {"away": 21, "home": 27}}

    def fetch_events(self, sport):
        return []

    def markets_for_game(self, game, events, *, retain_ids=()):
        value = .55 if self.clock < self.start - timedelta(minutes=15) else .58
        chosen_total = "total" if self.clock < self.start - timedelta(minutes=15) else "total-new"
        definitions = [("win", "moneyline", "Winner", None, "home", "away")]
        definitions.extend((key, "total", "Over/Under", line, "over", "under") for key, line in
                           (("total", 48), ("total-new", 48.5)) if key == chosen_total or key in retain_ids)
        return [
            {"id": key, "slug": key, "category": "game_lines", "family": family, "line": line, "tie_payout": .5,
             "label": label, "sides": [{"key": long, "long": True, "face": value, "ask": value + .01},
                                       {"key": short, "long": False, "face": 1 - value, "ask": 1.01 - value}]}
            for key, family, label, line, long, short in definitions
        ]

    def fetch_settlement(self, slug):
        return self.settled if slug == "total" else None

    def test_pregame_check_refreshes_whole_slate_when_broad_check_is_overdue(self):
        self.clock = first_check = self.start - timedelta(minutes=100)
        with TemporaryDirectory() as temporary:
            stage = Pipeline(Path(temporary), sports=self, markets=self, clock=lambda: self.clock)
            candidate = stage.journal.working("candidates", self.game())
            stage.refresh()
            self.assertEqual(read_json(candidate)["captured_at"], stamp(first_check))

            self.clock = first_check + timedelta(minutes=10)
            stage.refresh(active_only=True)
            self.assertEqual(read_json(candidate)["captured_at"], stamp(first_check))

            self.clock = first_check + timedelta(minutes=14)
            stage.grade()
            self.assertEqual(read_json(stage.broad_refresh_path)["started_at"], stamp(first_check))

            self.clock = first_check + timedelta(minutes=15)
            stage.refresh(active_only=True)
            self.assertEqual(read_json(candidate)["captured_at"], stamp(self.clock))
            self.assertEqual(read_json(stage.broad_refresh_path),
                             {"started_at": stamp(self.clock), "checked_at": stamp(self.clock)})
            self.assertIsNone(stage.journal.at("frozen", self.game()))

    def test_records_final_lines_and_resolves_missing_settlement_without_edits(self):
        with TemporaryDirectory() as temporary:
            stage = Pipeline(Path(temporary), sports=self, markets=self, clock=lambda: self.clock)
            game = self.game()
            stage.morning()
            self.assertIsNone(stage.journal.at("frozen", game))
            self.clock = self.start - timedelta(minutes=12)
            stage.refresh(active_only=True)
            frozen = stage.journal.at("frozen", game)
            self.assertEqual(frozen["status"], "FROZEN")
            self.assertEqual(frozen["captured_at"], stamp(self.start - timedelta(minutes=18)))
            self.assertEqual(frozen["game"]["markets"][0]["sides"][0]["face"], .55)
            record = stage.journal.path("frozen", game).read_bytes()
            self.clock = self.start + timedelta(hours=4)
            stage.grade()
            first = stage.journal.grades(game)
            self.assertEqual(first["actual"], {"away": 21, "home": 27})
            self.assertEqual(first["markets"]["win"]["sides"]["home"]["grade"], "WIN")
            self.assertNotIn("total", first["markets"])
            self.settled = .5
            self.clock += timedelta(minutes=25)
            stage.grade()
            grades = stage.journal.grades(game)
            closing = stage.journal.at("closing", game)
            rows = ledger_rows(frozen, grades, closing)
            self.assertEqual(grades["markets"]["total"]["sides"]["over"]["grade"], "PUSH")
            self.assertIn("total", closing["quotes"])
            self.assertEqual(record, stage.journal.path("frozen", game).read_bytes())
            self.assertAlmostEqual(rows[0]["clv"], .03)
            self.assertEqual(rows[0]["settled_at"], stamp(self.start + timedelta(hours=4)))
            stage.audit()


if __name__ == "__main__":
    unittest.main()
