from datetime import datetime, timedelta, timezone
from statistics import fmean
import unittest

from pipeline.common import stamp
from pipeline.models.nfl_starter_shadow import VERSION, forecast_nfl_starter_shadow


class NFLStarterShadowTests(unittest.TestCase):
    kickoff = datetime(2026, 12, 6, 21, 5, tzinfo=timezone.utc)
    captured = kickoff - timedelta(minutes=25)

    def setUp(self):
        self.game = {"id": "target", "sport": "NFL", "start": stamp(self.kickoff), "status": "upcoming",
                     "season_type": 2, "home": {"id": "ari"}, "away": {"id": "phi"}}
        self.evidence = {"game_id": "target", "scheduled_start": stamp(self.kickoff), "team_id": "ari",
                         "name": "Confirmed Starter", "source": "https://www.azcardinals.com/news/injury-report",
                         "published_at": stamp(self.captured - timedelta(days=2)),
                         "observed_at": stamp(self.captured - timedelta(minutes=3))}
        self.market = {"id": "attempts", "category": "player_props", "family": "pass_attempts",
                       "main": True, "player_name": "Confirmed Starter", "player_team": "home",
                       "operator": "ge", "line": 28, "no_participation_rule": "fair_market",
                       "quote": {"status": "two_sided", "midpoint": .525},
                       "quote_source": "event_best_bid_offer", "quoted_at": stamp(self.captured - timedelta(minutes=1)),
                       "sides": [{"key": "yes", "long": True, "model": .02, "face": .525},
                                 {"key": "no", "long": False, "model": .98, "face": .475}]}

    def history(self):
        return [self.prior(str(index), self.kickoff - timedelta(days=7 * (index + 1)), passes,
                           (11, 1, 1)[index] if index < 3 else None)
                for index, passes in enumerate((16, 31, 30, 23, 48, 35, 47, 35))]

    @staticmethod
    def prior(key, start, starter_attempts, backup_attempts=None):
        players = [{"id": "incumbent-qb", "name": "Earlier Starter", "team_id": "ari", "position": "QB",
                    "participated": True, "starter": True, "stats": {"pass_attempts": starter_attempts}}]
        if backup_attempts is not None:
            players.append({"id": "test-qb", "name": "Confirmed Starter", "team_id": "ari", "position": "QB",
                            "participated": True, "starter": False, "stats": {"pass_attempts": backup_attempts}})
        return {"id": key, "sport": "NFL", "status": "final", "season_type": 2, "start": stamp(start),
                "home": {"id": "ari"}, "away": {"id": "another"}, "players": players}

    def predict(self, history=None, markets=None, conditions=None, game=None, captured=None):
        return forecast_nfl_starter_shadow(game if game is not None else self.game,
                                          conditions if conditions is not None else {"nfl_starters": [self.evidence]},
                                          history if history is not None else self.history(),
                                          captured if captured is not None else self.captured,
                                          markets if markets is not None else [self.market])

    def test_verified_starter_matches_weighted_team_workload(self):
        result = self.predict()
        self.assertEqual(result["version"], VERSION)
        self.assertEqual(result["captured_at"], stamp(self.captured))
        forecast = result["markets"]["attempts"]
        self.assertAlmostEqual(forecast["expected_attempts"], 30.271076250762164)
        self.assertAlmostEqual(forecast["challenger"], .661723810336472)
        self.assertEqual((forecast["live"], forecast["polymarket"], forecast["side"]), (.02, .525, "yes"))
        self.assertEqual((forecast["prior_starts"], forecast["sample_games"], forecast["team_volume_games"]), (0, 3, 8))
        self.assertEqual(forecast["starter_evidence"], self.evidence)

    def test_existing_starts_contribute_instead_of_backup_attempts(self):
        history = self.history()
        history[0]["players"] = [{**history[0]["players"][1], "starter": True}]
        forecast = self.predict(history=history)["markets"]["attempts"]
        prior = fmean([11, 31, 30, 23, 48, 35, 47, 35], weights=[.5 ** (index / 4) for index in range(8)])
        self.assertAlmostEqual(forecast["expected_attempts"], .8 * prior + .2 * 11)
        self.assertEqual(forecast["prior_starts"], 1)

    def test_future_or_incomplete_history_does_not_change_comparison(self):
        history = self.history()
        expected = self.predict(history=history)
        stale = self.prior("recent-but-unavailable", self.captured - timedelta(hours=4), 90, 90)
        observed_later = self.prior("observed-too-late", self.captured - timedelta(days=1), 90, 90)
        observed_later["observed_at"] = stamp(self.captured + timedelta(seconds=1))
        current = self.prior(self.game["id"], self.captured - timedelta(days=2), 90, 90)
        player_observed_later = self.prior("stat-observed-too-late", self.captured - timedelta(days=3), 90, 90)
        for row in player_observed_later["players"]:
            row["observed_at"] = stamp(self.captured + timedelta(seconds=1))
        postseason = self.prior("postseason", self.captured - timedelta(days=7), 90, 90)
        postseason.update(week=19, season_type=None)
        self.assertEqual(self.predict(history=[stale, observed_later, current, player_observed_later, postseason,
                                               *history]), expected)
        history[0]["players"][1].pop("starter")
        self.assertEqual(self.predict(history=history)["markets"], {})

    def test_missing_late_conflicting_or_unrelated_evidence_leaves_trial_empty(self):
        for updated in ({"observed_at": stamp(self.captured + timedelta(seconds=1))},
                        {"updated_at": stamp(self.captured + timedelta(seconds=1))},
                        {"scheduled_start": stamp(self.kickoff - timedelta(minutes=10))},
                        {"game_id": "another"}, {"team_id": "wrong"}, {"source": "http://example.com"}):
            with self.subTest(updated=updated):
                self.assertEqual(self.predict(conditions={"nfl_starters": [{**self.evidence, **updated}]})["markets"], {})
        contrary = {**self.evidence, "name": "Different Starter"}
        self.assertEqual(self.predict(conditions={"nfl_starters": [self.evidence, contrary]})["markets"], {})
        inactive = {"team_id": "ari", "name": "Confirmed Starter", "status": "Inactive",
                    "source": "https://www.nfl.com/news/inactives", "reported_at": stamp(self.captured)}
        self.assertEqual(self.predict(conditions={"nfl_starters": [self.evidence], "injuries": [inactive]})["markets"], {})

    def test_requires_exact_whole_number_unprotected_and_fresh_market(self):
        for updated in ({"line": 27.5}, {"operator": "gt"}, {"protected": True}, {"regulation_only": True},
                        {"main": False}, {"family": "passing_yards"}):
            with self.subTest(updated=updated):
                self.assertIsNone(self.predict(markets=[{**self.market, **updated}]))
        for updated in ({"player_team": "away"}, {"player_name": "Different Starter"},
                        {"quote": {"status": "one_sided", "midpoint": .525}},
                        {"quoted_at": stamp(self.captured - timedelta(minutes=11))}):
            with self.subTest(updated=updated):
                self.assertEqual(self.predict(markets=[{**self.market, **updated}])["markets"], {})

    def test_trial_stays_inside_nfl_pregame_freeze(self):
        self.assertIsNone(self.predict(game={**self.game, "sport": "NBA"}))
        self.assertIsNone(self.predict(game={**self.game, "status": "in_progress"}))
        self.assertIsNone(self.predict(captured=self.kickoff - timedelta(minutes=36)))
        self.assertIsNone(self.predict(captured=self.kickoff - timedelta(minutes=14)))


if __name__ == "__main__":
    unittest.main()
