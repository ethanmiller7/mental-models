from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from pipeline.common import read_json, stamp, write_json
from pipeline.stages import Pipeline


class ForecastFreshnessTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.start = datetime(2026, 12, 5, 22, tzinfo=timezone.utc)
        self.game = {"id": "near", "sport": "CBB", "start": stamp(self.start), "status": "upcoming",
                     "away": {"id": "A", "name": "Away"}, "home": {"id": "H", "name": "Home"}}
        self.later = {**self.game, "id": "later", "start": stamp(self.start + timedelta(minutes=40))}
        self.now = self.start - timedelta(minutes=39)
        self.scheduled = []
        self.quoted = []
        self.waits = []
        self.pipeline = Pipeline(Path(temporary.name), sports=self, markets=self, clock=lambda: self.now)
        write_json(self.pipeline.slate_path, {"date": "2026-12-05", "games": [self.game, self.later]})
        write_json(self.pipeline.broad_refresh_path, {"started_at": stamp(self.now - timedelta(minutes=25))})

    def schedule(self, sport, date):
        self.scheduled.append(sport)
        return [self.game, self.later] if sport == "CBB" else []

    def history(self, sport, date):
        return []

    def conditions(self, game):
        return {}

    def fetch_events(self, sport):
        return []

    def markets_for_game(self, game, events, **options):
        self.quoted.append(game["id"])
        return []

    def wait(self, seconds):
        self.waits.append(seconds)
        self.now += timedelta(seconds=seconds)

    @staticmethod
    def forecast(game, markets, conditions, history, calibration, captured, ratings, **kwargs):
        return {**game, "captured_at": stamp(captured), "projection": {"home_win": .6, "away_win": .4},
                "markets": []}

    def save_candidate(self, game):
        self.pipeline.journal.save_candidate(game, self.forecast(game, [], {}, [], {}, self.now, None), self.now)

    def read_candidate(self, game):
        return read_json(self.pipeline.journal.working("candidates", game), {})

    def guard(self):
        with patch("pipeline.stages.prepare_ratings", return_value=object()), \
                patch("pipeline.stages._forecast_view", side_effect=self.forecast):
            self.pipeline.pregame_guard(wait=self.wait)

    def test_opens_window_with_one_focused_follow_up_after_stale_capture(self):
        self.save_candidate(self.game)
        self.guard()

        self.assertEqual(self.waits, [240])
        self.assertEqual(self.scheduled, ["CBB"])
        self.assertEqual(self.quoted, ["near"])
        self.assertEqual(self.read_candidate(self.game)["captured_at"], stamp(self.start - timedelta(minutes=35)))
        self.assertEqual(self.read_candidate(self.later), {})
        self.assertEqual(read_json(self.pipeline.broad_refresh_path)["started_at"],
                         stamp(self.start - timedelta(minutes=64)))
        self.assertEqual(self.pipeline.journal.freeze(self.game, self.start - timedelta(minutes=15))["status"], "FROZEN")

    def test_skips_healthy_forecasts_and_distant_windows(self):
        self.now = self.start - timedelta(minutes=30)
        self.save_candidate(self.game)

        self.guard()

        self.assertEqual(self.waits, [])
        self.assertEqual(self.scheduled, [])

    def test_does_not_reopen_frozen_receipts(self):
        receipt = self.pipeline.journal.freeze(self.game, self.start - timedelta(minutes=15))
        self.assertEqual(receipt["status"], "MISSED")

        self.guard()

        self.assertEqual(self.waits, [])
        self.assertEqual(self.scheduled, [])
        self.assertEqual(self.pipeline.journal.at("frozen", self.game), receipt)

    def test_does_not_save_inputs_that_arrive_after_cutoff(self):
        self.save_candidate(self.game)
        candidate = self.read_candidate(self.game)
        self.now = self.start - timedelta(minutes=17)

        def slow_conditions(game):
            self.now = self.start - timedelta(minutes=14)
            return {}

        with patch.object(self, "conditions", side_effect=slow_conditions):
            self.guard()

        self.assertEqual(self.waits, [])
        self.assertEqual(self.read_candidate(self.game), candidate)
        self.assertEqual(self.pipeline.journal.at("frozen", self.game)["status"], "MISSED")

    def test_does_not_refresh_a_moved_kickoff_from_the_old_window(self):
        self.save_candidate(self.game)
        candidate = self.read_candidate(self.game)
        self.game = {**self.game, "start": stamp(self.start + timedelta(minutes=30))}

        self.guard()

        self.assertEqual(self.scheduled, ["CBB"])
        self.assertEqual(self.quoted, [])
        self.assertEqual(self.read_candidate(self.game), candidate)

    def test_does_not_rescue_a_forecast_that_finishes_after_cutoff(self):
        self.save_candidate(self.game)
        candidate = self.read_candidate(self.game)
        self.now = self.start - timedelta(minutes=17)

        def slow_forecast(*args, **kwargs):
            self.now = self.start - timedelta(minutes=14)
            return self.forecast(*args, **kwargs)

        with patch("pipeline.stages.prepare_ratings", return_value=object()), \
                patch("pipeline.stages._forecast_view", side_effect=slow_forecast):
            self.pipeline.pregame_guard(wait=self.wait)

        self.assertEqual(self.quoted, ["near"])
        self.assertEqual(self.read_candidate(self.game), candidate)
        self.assertEqual(self.pipeline.journal.at("frozen", self.game)["status"], "MISSED")


if __name__ == "__main__":
    unittest.main()
