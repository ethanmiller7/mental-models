from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from pipeline.common import read_json, stamp, write_json
from pipeline.ledger.journal import FREEZE_LEAD, game_key
from pipeline.models.nfl_starter_shadow import VERSION
from pipeline.models.prop_shadow import VERSION as PROP_VERSION
from pipeline.publish import publish
from pipeline.stages import Pipeline


class NFLStarterIntegrationTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state = Path(directory.name) / "state"
        self.site = Path(directory.name) / "site"
        self.start = datetime(2026, 12, 6, 21, 5, tzinfo=timezone.utc)
        self.cutoff = self.start - FREEZE_LEAD
        self.current = self.cutoff - timedelta(minutes=15)
        self.sports = Mock()
        self.pipeline = Pipeline(self.state, sports=self.sports, markets=object(), clock=lambda: self.current)
        self.journal = self.pipeline.journal
        self.game = {"id": "event", "sport": "NFL", "status": "upcoming", "start": stamp(self.start),
                     "away": {"id": "21", "name": "Philadelphia Eagles"},
                     "home": {"id": "22", "name": "Arizona Cardinals"}}
        self.market = {"id": "attempts", "family": "pass_attempts", "category": "player_props",
                       "label": "28+ Pass Attempts", "player_name": "Example Starter", "line": 28,
                       "sides": [{"key": "yes", "model": .40, "face": .52, "edge": -.12},
                                 {"key": "no", "model": .60, "face": .48, "edge": .12}]}

    def capture(self, *, before_freeze=True):
        key = game_key(self.game)
        self.pipeline._capture_nfl_starter_evidence(
            {key: (self.game, before_freeze)}, {key: ([self.market], self.current, {}, self.current)},
        )

    def test_starter_source_is_separate_and_late_evidence_cannot_overwrite_cache(self):
        report = {"name": "Example Starter", "team_id": "22", "game_id": "event",
                  "scheduled_start": self.game["start"], "source": "https://www.azcardinals.com/news/week-13",
                  "published_at": stamp(self.current - timedelta(hours=2)),
                  "observed_at": stamp(self.current)}
        self.sports.confirmed_nfl_starters.return_value = [report]
        live = {**self.game, "projection": {"home_win": .50}, "markets": [self.market]}
        self.journal.save_candidate(self.game, live, self.current)
        candidate_path = self.journal.working("candidates", self.game)
        live_before = candidate_path.read_bytes()

        self.capture()

        self.sports.confirmed_nfl_starters.assert_called_once_with(self.game, self.cutoff)
        evidence_path = self.journal.working("nfl_starter_evidence", self.game)
        saved_before = evidence_path.read_bytes()
        self.assertEqual(self.pipeline._nfl_starter_evidence(self.game), [report])
        rescheduled = {**self.game, "start": stamp(self.start + timedelta(minutes=15))}
        self.assertEqual(self.pipeline._nfl_starter_evidence(rescheduled), [])
        self.assertEqual(candidate_path.read_bytes(), live_before)

        def slow_report(_game, _cutoff):
            self.current = self.cutoff + timedelta(seconds=1)
            return [{**report, "name": "Late Replacement", "observed_at": stamp(self.current)}]

        self.current = self.cutoff - timedelta(minutes=4)
        self.sports.confirmed_nfl_starters.side_effect = slow_report
        self.capture()
        self.capture()

        self.assertEqual(self.sports.confirmed_nfl_starters.call_count, 2)
        self.assertEqual(evidence_path.read_bytes(), saved_before)
        self.assertEqual(candidate_path.read_bytes(), live_before)

    def test_publish_grades_starter_trial_against_exact_archived_contract_only(self):
        as_of = stamp(self.current)
        paired = {"side": "yes", "family": "pass_attempts", "quoted_at": as_of,
                  "live": .40, "polymarket": .52, "calibrated_midpoint": .52}
        legacy = {"version": PROP_VERSION, "captured_at": as_of,
                  "markets": {"attempts": {**paired, "challenger": .46}}}
        starter = {"version": VERSION, "captured_at": as_of,
                   "markets": {"attempts": {**paired, "challenger": .62},
                               "mismatch": {**paired, "live": .39, "challenger": .62}}}
        live = {**self.game, "projection": {"home_win": .50},
                "markets": [self.market, {**self.market, "id": "mismatch"}],
                "prop_shadow": legacy, "nfl_starter_shadow": starter}
        self.journal.save_candidate(self.game, live, self.current)
        self.journal.freeze(self.game, self.cutoff)
        frozen_path = self.journal.path("frozen", self.game)
        frozen_before = frozen_path.read_bytes()
        for market_id in ("attempts", "mismatch"):
            self.journal.record_market_grade(self.game, {"market_id": market_id, "source": "polymarket_us",
                "recorded_at": stamp(self.start + timedelta(hours=4)),
                "sides": {"yes": {"grade": "WIN", "payout": 1.0}, "no": {"grade": "LOSS", "payout": 0.0}}})
        write_json(self.state / "working" / "slate.json", {"games": [{**live, "status": "final"}]})

        publish(self.state, self.site)

        scorecards = {card["version"]: card for card in read_json(self.site / "data" / "results.json")["prop_shadow"]}
        self.assertEqual(set(scorecards), {PROP_VERSION, VERSION})
        trial = scorecards[VERSION]
        self.assertEqual((trial["sport"], trial["family"], trial["games"], trial["settled_markets"]),
                         ("NFL", "pass_attempts", 1, 1))
        self.assertAlmostEqual(trial["versus"]["live"]["brier_improvement"], (.4 - 1) ** 2 - (.62 - 1) ** 2)
        self.assertAlmostEqual(trial["versus"]["polymarket"]["brier_improvement"], (.52 - 1) ** 2 - (.62 - 1) ** 2)
        published, = read_json(self.site / "data" / "slate.json")["games"]
        self.assertEqual(published["markets"][0]["sides"][0]["model"], .40)
        self.assertNotIn("nfl_starter_shadow", published)
        self.assertEqual(frozen_path.read_bytes(), frozen_before)


if __name__ == "__main__":
    unittest.main()
