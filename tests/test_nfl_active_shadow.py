from copy import deepcopy
from datetime import datetime, timedelta, timezone
import unittest

from pipeline.common import stamp
from pipeline.models.nfl_active_shadow import VERSION, forecast_nfl_active_shadow


class NFLActiveShadowTests(unittest.TestCase):
    kickoff = datetime(2026, 12, 6, 18, 0, tzinfo=timezone.utc)
    captured = kickoff - timedelta(minutes=27, seconds=28)

    def setUp(self):
        self.game = {"id": "401873101", "sport": "NFL", "start": stamp(self.kickoff), "status": "upcoming",
                     "home": {"id": "27"}, "away": {"id": "24"}}
        self.active = {"game_id": self.game["id"], "scheduled_start": self.game["start"], "team_id": "24",
                       "name": "Justin Herbert", "source": "https://www.chargers.com/news/buccaneers-justin-herbert-inactives-week-13-2026",
                       "published_at": "2026-12-06T16:32:00Z", "updated_at": "2026-12-06T16:36:13Z",
                       "observed_at": "2026-12-06T17:15:00Z"}
        self.injury = {"team_id": "24", "name": "Justin Herbert", "status": "Questionable",
                       "source": "https://www.nfl.com/injuries/", "reported_at": "2026-12-06T17:32:31Z",
                       "play_probability": .55, "limited_probability": .17}
        self.market = {"id": "3195841", "category": "player_props", "family": "passing_yards",
                       "main": True, "player_name": "Justin Herbert", "player_team": "away",
                       "operator": "ge", "line": 200, "no_participation_rule": "fair_market",
                       "quote": {"status": "two_sided", "midpoint": .425},
                       "quote_source": "event_best_bid_offer", "quoted_at": "2026-12-06T17:32:31.527706+00:00",
                       "sides": [{"key": "yes", "long": True, "model": .38068143111640035, "face": .425},
                                 {"key": "no", "long": False, "model": .6193185688835996, "face": .575}]}
        self.original = {self.market["id"]: {"sides": {"yes": .38068143111640035, "no": .6193185688835996},
                                             "play_probability": .54593, "yes_probability_given_play": .343820}}

    def predict(self, *, actives=None, injuries=None, markets=None, original=None, game=None, captured=None):
        conditions = {"nfl_actives": [self.active] if actives is None else actives,
                      "injuries": [self.injury] if injuries is None else injuries}
        return forecast_nfl_active_shadow(self.game if game is None else game, conditions,
                                         self.captured if captured is None else captured,
                                         [self.market] if markets is None else markets,
                                         self.original if original is None else original)

    def test_replay_herbert_removes_only_fair_dnp_mixture(self):
        before = deepcopy((self.market, self.original, self.injury, self.active))
        result = self.predict()
        self.assertEqual(result["version"], VERSION)
        self.assertEqual(result["captured_at"], stamp(self.captured))
        forecast = result["markets"]["3195841"]
        self.assertEqual((forecast["challenger"], forecast["live"], forecast["polymarket"]),
                         (.343820, .38068143111640035, .425))
        self.assertEqual(forecast["modeled_play_probability"], .54593)
        self.assertTrue(forecast["conditional_on_playing"])
        self.assertEqual(forecast["active_evidence"], self.active)
        self.assertEqual((self.market, self.original, self.injury, self.active), before)

    def test_requires_official_active_evidence_for_exact_fixture_and_team(self):
        for updated in ({"observed_at": stamp(self.captured + timedelta(seconds=1))},
                        {"updated_at": stamp(self.captured + timedelta(seconds=1))},
                        {"published_at": stamp(self.captured - timedelta(days=3))},
                        {"scheduled_start": stamp(self.kickoff + timedelta(minutes=1))},
                        {"game_id": "another"}, {"team_id": "27"}, {"name": "Other Player"},
                        {"status": "inactive"}, {"source": "https://www.chargers.com.example/news/report"}):
            with self.subTest(updated=updated):
                self.assertFalse(self.predict(actives=[{**self.active, **updated}])["markets"])

    def test_inactive_conflicts_and_newer_injury_reports_block_shadow(self):
        for status in ("Inactive", "Out", "Suspended", "Injured Reserve"):
            with self.subTest(status=status):
                veto = {"team_id": "24", "name": "Justin Herbert", "status": status}
                self.assertFalse(self.predict(injuries=[self.injury, veto])["markets"])
        newer = {**self.injury, "source": "https://www.espn.com/injury", "published_at": "2026-12-06T17:20:00Z"}
        self.assertFalse(self.predict(injuries=[self.injury, newer])["markets"])
        resolved = {**self.injury, "status": "Active"}
        self.assertFalse(self.predict(injuries=[resolved])["markets"])
        older = {**newer, "published_at": "2026-12-05T23:00:00Z"}
        self.assertTrue(self.predict(injuries=[older])["markets"])

    def test_unsupported_and_ambiguous_contracts_are_skipped(self):
        for updated in ({"line": 200.5}, {"operator": "gt"}, {"main": False}, {"protected": True},
                        {"regulation_only": True}, {"family": "most_passing_yards"}, {"family": "first_td"},
                        {"no_participation_rule": None}, {"split_on_tie": True}):
            with self.subTest(updated=updated):
                self.assertIsNone(self.predict(markets=[{**self.market, **updated}]))
        for updated in ({"quote": {"status": "one_sided", "midpoint": .425}},
                        {"quoted_at": stamp(self.captured - timedelta(minutes=11))}):
            with self.subTest(updated=updated):
                self.assertFalse(self.predict(markets=[{**self.market, **updated}])["markets"])

    def test_calibration_override_or_different_payout_is_not_attributed_to_eligibility(self):
        override = deepcopy(self.market)
        override["sides"][0]["model"] = .5
        self.assertFalse(self.predict(markets=[override])["markets"])
        for updated in ({"play_probability": 1}, {"play_probability": 0}, {"play_probability": .35},
                        {"yes_probability_given_play": None}):
            with self.subTest(updated=updated):
                original = {"3195841": {**self.original["3195841"], **updated}}
                self.assertFalse(self.predict(original=original)["markets"])

    def test_active_trial_checks_the_existing_freeze_window_and_early_kickoff(self):
        self.assertIsNone(self.predict(game={**self.game, "sport": "NBA"}))
        self.assertIsNone(self.predict(game={**self.game, "status": "in_progress"}))
        self.assertIsNone(self.predict(captured=self.kickoff - timedelta(minutes=36)))
        self.assertIsNone(self.predict(captured=self.kickoff - timedelta(minutes=14)))
        self.assertIsNone(self.predict(game={**self.game, "actual_start": "2026-12-06T17:40:00Z"}))


if __name__ == "__main__":
    unittest.main()
