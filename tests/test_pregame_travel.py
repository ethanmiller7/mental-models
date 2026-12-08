import unittest

from pipeline.common import instant
from pipeline.models.pregame_inputs import build_pregame_inputs


class PregameTravelTests(unittest.TestCase):
    captured = instant("2026-12-08T21:00:00Z")
    schedule = "https://schedule.example"
    archive = "https://history.example"

    def game(self):
        return {"id": "next", "sport": "CBB", "start": "2026-12-08T23:00:00Z", "neutral": True,
                "away": {"id": "A"}, "home": {"id": "H"}, "source": self.schedule,
                "venue": {"id": "BOS-1", "name": "Arena", "city": "Boston", "state": "MA"}}

    def prior(self, team, city, state, *, start="2026-12-06T23:00:00Z"):
        return {"id": team, "sport": "CBB", "start": start, "status": "final", "source": self.archive,
                "away": {"id": team}, "home": {"id": "opponent"}, "score": {"away": 62, "home": 60},
                "venue": {"name": f"{city} Arena", "city": city, "state": state}}

    def travel(self, game, history):
        return build_pregame_inputs(game, history, {}, self.captured)["checks"]["travel"]

    def test_source_linked_neutral_site_locations_without_coordinates(self):
        travel = self.travel(self.game(), [self.prior("A", "New York", "NY"), self.prior("H", "Chicago", "IL")])
        self.assertEqual(travel["status"], "verified")
        self.assertEqual(travel["sources"], [self.archive, self.schedule])
        self.assertEqual(travel["venues"]["away"]["previous"]["city"], "New York")
        self.assertEqual(travel["venues"]["home"]["current"]["city"], "Boston")
        self.assertNotIn("coordinates", travel["venues"]["home"]["current"])

    def test_unlocated_latest_fixture_does_not_reuse_a_different_venue(self):
        older = self.prior("A", "New York", "NY", start="2026-12-03T23:00:00Z")
        unlocated = {**self.prior("A", "Philadelphia", "PA"), "id": "new", "venue": {}}
        travel = self.travel(self.game(), [older, unlocated, self.prior("H", "Chicago", "IL")])
        self.assertEqual(travel["status"], "partial")
        self.assertEqual(travel["teams"], ["home"])

    def test_source_observed_after_capture_does_not_verify_venue(self):
        game = {**self.game(), "schedule_observed_at": "2026-12-08T21:30:00Z"}
        travel = self.travel(game, [self.prior("A", "New York", "NY"), self.prior("H", "Chicago", "IL")])
        self.assertEqual(travel["status"], "missing")

    def test_prior_season_is_not_used_for_current_rest_or_travel(self):
        game = {**self.game(), "season": 2027}
        old_game = {**self.prior("A", "New York", "NY", start="2025-12-12T23:00:00Z"), "season": 2026}
        current_game = {**self.prior("H", "Chicago", "IL"), "season": 2027}
        checks = build_pregame_inputs(game, [old_game, current_game], {}, self.captured)["checks"]
        self.assertEqual(checks["travel"]["status"], "partial")
        self.assertEqual(checks["travel"]["teams"], ["home"])
        self.assertEqual(checks["travel"]["venues"]["home"]["previous_start"], current_game["start"])
        self.assertEqual(checks["rest"]["rest_days"], {"home": 2})
        self.assertEqual(checks["team_history"]["archived_games"], {"away": 1, "home": 1})
