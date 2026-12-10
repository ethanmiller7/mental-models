from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import unittest

import numpy as np

from pipeline.models.scenarios import sample_availability
from pipeline.publish import _college_availability_updates
from pipeline.stages import _injuries


class CollegeInjuryImpactTests(unittest.TestCase):
    cutoff = datetime(2026, 12, 10, 20, tzinfo=timezone.utc)

    def simulate(self, sport, reports, matches, residuals):
        game = {"sport": sport, "season": 2026, "home": {"id": "home"}, "away": {"id": "away"}}
        ratings = SimpleNamespace(rules=SimpleNamespace(football=sport == "CFB"), context_as_of=self.cutoff,
                                  player_matches=matches, residuals=np.asarray(residuals))
        return sample_availability(game, {"injuries": reports}, ratings, np.random.default_rng(1), 256)

    def game_box(self, index, players, *, season=2026):
        return ({"season": season, "start": (self.cutoff - timedelta(days=20 - index)).isoformat(),
                 "home": {"id": "home", "players": players}, "away": {"id": "away"}}, 1., index)

    def report(self, **fields):
        return {"id": "77", "name": "Lead Player", "team_id": "home", "status": "Out", "play_probability": 0.,
                "source": "https://conference.example/report", "reported_at": (self.cutoff - timedelta(hours=2)).isoformat(),
                **fields}

    def test_basketball_full_minute_boxes_and_timestamp_drive_the_scoring_effect(self):
        starter = {"id": "77", "name": "Lead Player", "participated": True, "stats": {"minutes": 34},
                   "participation_scope": "complete_minutes_box"}
        teammate = {"id": "99", "participated": True, "stats": {"minutes": 24},
                    "participation_scope": "complete_minutes_box"}
        games = [self.game_box(i, [starter, teammate] if i < 5 else [teammate]) for i in range(8)]
        residuals = [[-2, 8] if i < 5 else [2, -4] for i in range(8)]
        for sport in ("CBB", "WCBB"):
            with self.subTest(sport=sport):
                out = self.report()
                effects, _, tags = self.simulate(sport, [out], games, residuals)
                published, = _injuries({"injuries": [out]}, tags)
                self.assertTrue(published["factored"])
                self.assertEqual(published["score_impact"]["games_missed"], 3)
                self.assertLess(effects[0, 1], 0)
                self.assertGreater(effects[0, 0], 0)
                for unverified in (self.report(reported_at=None), self.report(reported_at=self.cutoff + timedelta(seconds=1))):
                    effects, _, tags = self.simulate(sport, [unverified], games, residuals)
                    self.assertFalse(tags)
                    self.assertFalse(np.any(effects))

    def test_football_box_omissions_do_not_create_absences(self):
        player = {"id": "77", "participated": True, "stats": {"snaps": 60}, "participation_scope": "box_events"}
        games = [self.game_box(i, [player] if i < 5 else [{"id": "2", "participation_scope": "box_events"}])
                 for i in range(8)]
        effects, _, tags = self.simulate("CFB", [self.report()], games, [[0, 10]] * 8)
        self.assertFalse(tags["home", "77"]["has_estimated_score_impact"])
        self.assertFalse(np.any(effects))

    def test_confirmed_first_half_absence_reduces_eligible_qb_impact_by_half(self):
        starter = {"id": "77", "participated": True,
                   "stats": {"pass_attempts": 30, "passing_yards": 290, "passing_tds": 3, "interceptions": 0}}
        backup = {"id": "99", "participated": True,
                  "stats": {"pass_attempts": 8, "passing_yards": 60, "passing_tds": 0, "interceptions": 1}}
        games = [self.game_box(i, [starter, backup]) for i in range(5)]
        out, _, _ = self.simulate("CFB", [self.report()], games, [[0, 0]] * 5)
        half = self.report(status="Out (1st Half)", play_probability=1., participation_fraction=.5)
        effects, participation, tags = self.simulate("CFB", [half], games, [[0, 0]] * 5)
        self.assertLess(out[0, 1], 0)
        self.assertEqual(tags["home", "77"]["score_impact"]["method"], "quarterback_replacement")
        np.testing.assert_array_equal(effects, out * .5)
        np.testing.assert_array_equal(participation["77"], .5)

    def test_late_college_availability_is_separate_from_frozen_impact(self):
        game = {"sport": "CBB", "start": "2026-12-10T21:00:00Z",
                "home": {"id": "home", "name": "Host"}, "away": {"id": "away", "name": "Visitor"}}
        standard = self.report(status="Questionable")
        frozen = {"status": "FROZEN", "captured_at": "2026-12-10T20:43:00Z", "game": {"injuries": [standard]}}
        row = {"team_id": "home", "player": "Lead Player", "status": "Out", "source": standard["source"],
               "seen_at": "2026-12-10T20:51:00Z", "published_at": "2026-12-10T20:50:00Z"}
        postgame = {**row, "status": "Available", "seen_at": "2026-12-10T21:30:00Z", "published_at": "2026-12-10T21:20:00Z"}
        updated, = _college_availability_updates(game, frozen, [{"availability": {"status": "official",
                                                                                "reports": [row, postgame]}}])
        self.assertEqual(updated["status"], "Out")
        self.assertEqual(standard["status"], "Questionable")
