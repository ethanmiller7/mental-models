from datetime import datetime, timedelta, timezone
from random import Random
import unittest

from pipeline.models.props import _nfl_stats, _nfl_td_conversion, _nfl_td_population, _player_model, project_props


class NflPropScoringRoleTests(unittest.TestCase):
    start = datetime(2026, 12, 6, 21, tzinfo=timezone.utc)
    game = {"id": "current", "sport": "NFL", "start": start.isoformat(),
            "home": {"id": "home"}, "away": {"id": "away"}}
    teams = {"home": {"home"}, "away": {"away"}}

    def _row(self, day, snaps, targets=0, tds=0, *, name="Tight End", team="home",
             attempts=0, position="TE", starter=None, share=None):
        at = self.start - timedelta(days=day)
        stats = {"offensive_snaps": snaps, "special_teams_snaps": 13, "pass_attempts": attempts,
                 "pass_completions": attempts // 2, "passing_tds": 0, "passing_yards": attempts * 5,
                 "targets": targets, "receptions": targets, "receiving_tds": tds, "rushing_attempts": 0,
                 "rushing_tds": 0, "return_tds": 0, "other_tds": 0}
        if share is not None:
            stats["offensive_snap_share"] = share
        return {"sport": "NFL", "game_id": str(day), "start": at.isoformat(), "name": name, "id": name,
                "team_id": team, "position": position, "starter": starter, "participated": True, "stats": stats}

    def _market(self, family, player="Tight End", **fields):
        return {"id": family, "category": "player_props", "family": family, "player_name": player,
                "operator": "ge", "line": 1,
                "sides": [{"key": "yes", "face": .015}, {"key": "no", "face": .985}], **fields}

    def _weighted_rows(self, history):
        return [(datetime.fromisoformat(row["start"]), 1, row) for row in history]

    def test_empirical_prior_excludes_player_with_two_touchdowns_on_three_catches(self):
        own = self._weighted_rows([self._row(20, 30, 2, 2), self._row(14, 16, 1)])
        peers = self._weighted_rows([self._row(day, 45, 10, int(day % 2 == 0), name="Peer")
                                    for day in range(10, 20)])
        baselines = _nfl_td_population({"tightend": own, "peer": peers})
        rate = _nfl_td_conversion(own, own[-1][2], baselines)["receiving_tds"]
        self.assertAlmostEqual(rate, (2 + 64 * .05) / (3 + 64))

    def test_special_teams_appearance_does_not_create_offensive_opportunities(self):
        rows = self._weighted_rows([self._row(day, 0) for day in (7, 14, 21, 28)]
                                   + [self._row(35, 30, 2, 2), self._row(42, 16, 1)])
        model = _player_model(self.game, self._market("touchdowns_scored"), rows, self.teams, {}, "NFL", {},
                              nfl_baselines=({}, {}))
        simulated = _nfl_stats(Random(2), rows[4][2]["stats"], model, 1, 1, 0, 1)
        self.assertEqual(simulated["receptions"], 0)
        self.assertEqual(simulated["receiving_tds"], 0)
        self.assertEqual(simulated["snaps"], 0)
        self.assertEqual(model["nfl_role"]["special_teams_snaps"]["recent"], 13)

    def test_sparse_touchdown_prop_preserves_play_evidence_at_realistic_role(self):
        history = [self._row(7, 4), self._row(14, 0), self._row(21, 3), self._row(28, 15, 1),
                   self._row(35, 14), self._row(42, 13), self._row(49, 10), self._row(56, 30, 2, 2)]
        draws = {"away": [22] * 4096, "home": [17] * 4096}
        data = project_props(self.game, [self._market("touchdowns_scored")], history, {}, draws)["touchdowns_scored"]
        self.assertEqual(data["training_games"], 8)
        self.assertEqual(data["offensive_role_games"], 4)
        self.assertAlmostEqual(data["play_probability"], 1)
        self.assertGreater(data["sides"]["yes"], 0)
        self.assertLess(data["sides"]["yes"], .10)

    def test_qb_relief_workloads_cannot_create_passing_forecast(self):
        history = [self._row(7, 12, name="Passer", position="QB", attempts=5, starter=False, share=.2),
                   self._row(14, 11, name="Passer", position="QB", attempts=3, starter=False, share=.2),
                   self._row(21, 58, name="Passer", position="QB", attempts=25, starter=True, share=.9)]
        market = self._market("pass_attempts", "Passer")
        draws = {"away": [24] * 20, "home": [24] * 20}
        data = project_props(self.game, [market], history, {}, draws)["pass_attempts"]
        self.assertEqual(data["sides"], {})
        self.assertEqual(data["reason"], "nfl_passing_role_unverified")

    def test_verified_starters_can_be_compared_in_passing_leader_market(self):
        draws = {"away": [24] * 300, "home": [24] * 300}
        market = self._market("most_passing_yards", "First QB")
        history = []
        for day in (7, 14, 21):
            history.extend([self._row(day, 58, name="First QB", position="QB", attempts=35, starter=True),
                            self._row(day, 58, name="Second QB", position="QB", attempts=30, team="away", share=.9)])
        data = project_props(self.game, [market], history, {}, draws)["most_passing_yards"]
        self.assertGreater(data["sides"]["yes"], 0)
        self.assertLess(data["sides"]["yes"], 1)


if __name__ == "__main__":
    unittest.main()
