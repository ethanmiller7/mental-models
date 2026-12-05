from datetime import datetime, timedelta, timezone
import unittest

from pipeline.common import stamp
from pipeline.models.rotation_preview import forecast_rotation_preview


class RotationPreviewTests(unittest.TestCase):
    tip = datetime(2026, 12, 6, 1, tzinfo=timezone.utc)
    captured = tip - timedelta(minutes=38)

    def fixtures(self):
        game = {"sport": "NBA", "id": "preview", "start": stamp(self.tip), "away": {"id": "a"}, "home": {"id": "h"}}
        minutes = (35, 34, 32, 30, 29, 24, 20, 18, 16)
        positions = ("PG", "G", "SF", "PF", "C", "SG", "G", "F", "C")
        roster = [{"id": str(i), "name": f"Player {i}", "team_id": "a", "position": positions[i],
                   "participated": True, "starter": i < 5, "stats": {"minutes": value, "field_goals_attempted": value / 2}}
                  for i, value in enumerate(minutes)]
        history = [{"id": str(day), "sport": "NBA", "start": stamp(self.tip - timedelta(days=day * 2)),
                    "status": "final", "players": roster} for day in range(1, 8)]
        report = {"name": "Player 0", "team_id": "a", "status": "Questionable", "play_probability": .55,
                  "source": "https://official.nba.com/report", "reported_at": stamp(self.captured - timedelta(minutes=15))}
        return game, history, report

    def test_verified_starter_scenario_conserves_minutes_and_shows_shot_projection(self):
        game, history, report = self.fixtures()
        projection = forecast_rotation_preview(game, {"injuries": [report]}, history, self.captured)
        scenario, = projection["scenarios"]
        self.assertEqual((scenario["player_id"], scenario["availability"], scenario["observed_at"]),
                         ("0", "Questionable", report["reported_at"]))
        rows = scenario["players"]
        for mode in ("plays", "sits"):
            self.assertAlmostEqual(sum(row[mode]["minutes"] for row in rows), 240)
            self.assertTrue(all(0 <= row[mode]["minutes"] <= 48 for row in rows))
        by_id = {row["player_id"]: row for row in rows}
        self.assertEqual(by_id["0"]["sits"], {"minutes": 0, "shots": 0})
        self.assertGreater(by_id["5"]["sits"]["minutes"], by_id["5"]["plays"]["minutes"])
        self.assertGreater(by_id["5"]["sits"]["shots"], by_id["5"]["plays"]["shots"])
        self.assertEqual(forecast_rotation_preview(game, {"injuries": [report]}, history, self.captured), projection)

    def test_multiple_status_reports_use_latest_and_reject_future_read(self):
        game, history, report = self.fixtures()
        seen = stamp(self.captured - timedelta(minutes=5))
        available = {**report, "status": "Available", "observed_at": seen}
        self.assertIsNone(forecast_rotation_preview(game, {"injuries": [report, available]}, history, self.captured))
        available["observed_at"] = stamp(self.captured + timedelta(minutes=5))
        self.assertIsNotNone(forecast_rotation_preview(game, {"injuries": [report, available]}, history, self.captured))
        self.assertIsNone(forecast_rotation_preview(game, {"injuries": [available]}, history, self.captured))
        stale = {**report, "reported_at": stamp(self.captured - timedelta(days=2)), "observed_at": seen}
        self.assertIsNone(forecast_rotation_preview(game, {"injuries": [stale]}, history, self.captured))

    def test_sparse_rotations_wrong_sport_and_other_team_do_not_get_projection(self):
        game, history, report = self.fixtures()
        sparse = [{**record, "players": record["players"][:6]} for record in history]
        self.assertIsNone(forecast_rotation_preview(game, {"injuries": [report]}, sparse, self.captured))
        self.assertIsNone(forecast_rotation_preview({**game, "sport": "NFL"}, {"injuries": [report]}, history, self.captured))
        self.assertIsNone(forecast_rotation_preview(game, {"injuries": [{**report, "team_id": "h"}]}, history, self.captured))

    def test_missing_shots_are_nullable_and_other_unavailable_player_stays_out(self):
        game, history, report = self.fixtures()
        for athlete in history[0]["players"]:
            if athlete["id"] == "5":
                athlete["stats"].pop("field_goals_attempted")
        excluded = {**report, "name": "Player 8", "status": "Out", "play_probability": 0}
        projection = forecast_rotation_preview(game, {"injuries": [report, excluded]}, history, self.captured)
        scenario, = projection["scenarios"]
        rows = {row["player_id"]: row for row in scenario["players"]}
        self.assertNotIn("8", rows)
        self.assertIsNone(rows["5"]["plays"]["shots"])
        self.assertIsNone(rows["5"]["sits"]["shots"])


if __name__ == "__main__":
    unittest.main()
