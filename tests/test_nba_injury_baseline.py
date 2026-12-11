from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import unittest

import numpy as np

from pipeline.models.joint_score import _nba_score_transfer
from pipeline.models.scenarios import historical_player_effect, sample_availability
from pipeline.models.settings import SPORTS


class NBAInjuryBaselineTest(unittest.TestCase):
    def sample(self, current, *, incomplete=False, sport="NBA"):
        now = datetime(2026, 12, 11, tzinfo=timezone.utc)
        history = []
        residuals = []
        prior = [True] * 8 + [False] * 5
        for index, present in enumerate(prior + current):
            is_current = index >= len(prior)
            recorded = now - timedelta(days=len(prior + current) - index)
            observed = {"id": str(index), "start": recorded.isoformat(),
                        "season": 2027 if is_current else 2026,
                        "home": {"id": "PHX"}, "away": {"id": "OKC"},
                        "score": {"home": 100, "away": 100}}
            lineup_ids = ["1", "2", "3", "4", "5" if present else "6"]
            observed["players"] = [{"id": player, "team_id": "OKC", "participated": True,
                                    "stats": {"points": 20, "minutes": 48}} for player in lineup_ids]
            if is_current and incomplete:
                observed["players"].pop(0)
            history.append((observed, .5 if not is_current else 1., index))
            residuals.append((6 if present else -6, -4 if present else 4))
        ratings = SimpleNamespace(player_matches=history, residuals=np.asarray(residuals),
                                  context_as_of=now, rules=SPORTS[sport], sport=sport)
        game = {"sport": sport, "season": 2027, "home": {"id": "PHX"}, "away": {"id": "OKC"}}
        return game, ratings

    def forecast(self, game, ratings, play_probability, *, source="https://official.example/availability"):
        injury = {"id": "5", "team_id": "OKC", "play_probability": play_probability, "source": source,
                  "status": "Out" if play_probability == 0 else "Available",
                  "reported_at": (ratings.context_as_of - timedelta(hours=1)).isoformat()}
        transfer = np.empty(128)
        effects, participation, _ = sample_availability(game, {"injuries": [injury]}, ratings,
                                                        np.random.default_rng(2), 128, nba_transfer=transfer)
        return effects, participation, transfer

    def test_known_absence_in_recent_rotation_is_not_charged_again(self):
        game, ratings = self.sample([True] * 4 + [False] * 8)
        previous = historical_player_effect({"id": "5"}, "okc", ratings)
        self.assertGreater(previous[1], .3)
        self.assertGreater(previous[0][0], 0)
        effects, participation, transfer = self.forecast(game, ratings, 0.)
        np.testing.assert_allclose(effects[0], previous[0] * -previous[1])
        self.assertAlmostEqual(transfer[0], (effects[0, 0] - effects[0, 1]) * .5)
        self.assertLess(transfer[0], 0.)
        np.testing.assert_array_equal(participation["5"], np.zeros(128))

    def test_new_absences_and_returning_players_still_affect_scores(self):
        game, ratings = self.sample([True] * 8)
        newly_out, _, transfer = self.forecast(game, ratings, 0.)
        self.assertLess(newly_out[0, 0], 0)
        np.testing.assert_array_equal(transfer, np.zeros(128))
        game, ratings = self.sample([True] * 4 + [False] * 8)
        now_back, participation, transfer = self.forecast(game, ratings, 1.)
        self.assertGreater(now_back[0, 0], 0)
        np.testing.assert_array_equal(participation["5"], np.ones(128))
        np.testing.assert_array_equal(transfer, np.zeros(128))

    def test_partial_boxes_do_not_establish_absences(self):
        game, ratings = self.sample([False] * 8, incomplete=True)
        impact, previous = historical_player_effect({"id": "5"}, "okc", ratings)
        corrected, _, transfer = self.forecast(game, ratings, 0.)
        np.testing.assert_allclose(corrected[0], impact * -previous)
        np.testing.assert_array_equal(transfer, np.zeros(128))

    def test_unsourced_absence_does_not_change_margin(self):
        game, ratings = self.sample([True] * 4 + [False] * 8)
        _, _, transfer = self.forecast(game, ratings, 0., source=None)
        np.testing.assert_array_equal(transfer, np.zeros(128))

    def test_non_nba_sports_keep_their_existing_reference(self):
        game, ratings = self.sample([True] * 4 + [False] * 8, sport="NFL")
        impact, previous = historical_player_effect({"id": "5"}, "okc", ratings)
        corrected, _, transfer = self.forecast(game, ratings, 0.)
        np.testing.assert_allclose(corrected[0], impact * -previous)
        np.testing.assert_array_equal(transfer, np.zeros(128))

    def test_transfer_preserves_full_game_and_regulation_totals(self):
        away, home = np.array([100, 101, 107, 111, 106]), np.array([102, 100, 106, 118, 109])
        reg_away, reg_home = np.array([100, 101, 100, 111, 103]), np.array([102, 100, 100, 118, 103])
        shifted_away, shifted_home, (shifted_reg_away, shifted_reg_home) = _nba_score_transfer(
            (away, home, (reg_away, reg_home)), np.array([-4., 1., 2., -1000., 1000.]))
        np.testing.assert_array_equal(shifted_away + shifted_home, away + home)
        np.testing.assert_array_equal(shifted_reg_away + shifted_reg_home, reg_away + reg_home)
        np.testing.assert_array_equal(shifted_reg_away == shifted_reg_home, reg_away == reg_home)
        np.testing.assert_array_equal(shifted_home[:2], [98, 101])
        self.assertTrue(np.all(shifted_away != shifted_home))
        self.assertTrue(np.all(shifted_away >= shifted_reg_away))
        self.assertTrue(np.all(shifted_home >= shifted_reg_home))
        self.assertTrue(np.all(shifted_reg_away >= 0))
        self.assertTrue(np.all(shifted_reg_home >= 0))
