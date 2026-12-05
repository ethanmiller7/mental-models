from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pipeline.common import stamp
from pipeline.ledger.journal import Journal
from pipeline.ledger.observations import book_observation, event_observation, observation_summary, observation_window
from pipeline.stages import Pipeline


class PregameObservationTests(unittest.TestCase):
    start = datetime(2026, 12, 5, 23, tzinfo=timezone.utc)

    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.journal = Journal(Path(self.temporary.name))
        self.game = {"id": "123", "sport": "NBA", "start": stamp(self.start), "status": "upcoming"}
        self.market = {"id": "official-market", "slug": "exact-main-line", "family": "spread",
                       "minimum_trade_qty": 1, "line": -3.5, "category": "game_lines",
                       "sides": [{"key": "away", "long": True}, {"key": "home", "long": False}],
                       "quote": {"status": "two_sided", "bid": .45, "ask": .49, "midpoint": .47},
                       "quote_source": "event_best_bid_offer"}

    def before(self, minutes):
        return self.start - timedelta(minutes=minutes)

    def test_windows_use_observed_time_and_the_known_actual_start(self):
        for offset, horizon in [(65, 60), (59, 60), (52, None), (29, 30), (18, 15), (11, 15), (9, 5), (1, 5), (0, None)]:
            with self.subTest(offset=offset):
                self.assertEqual(observation_window(self.game, self.before(offset)), horizon)
        early = {**self.game, "actual_start": stamp(self.before(7))}
        self.assertIsNone(observation_window(early, self.before(5)))
        self.assertIsNone(observation_window({**self.game, "status": "live"}, self.before(5)))

    def test_archive_first_seen_and_repeated_write_are_immutable(self):
        conditions = {"injury_coverage": {"state": "official", "source": "official-league"},
                      "injuries": [{"id": "player", "team_id": "A", "name": "Individual", "status": "out",
                                    "source": "official-league", "reported_at": stamp(self.before(70))},
                                   {"id": "future", "name": "Future", "status": "out", "source": "official-league",
                                    "reported_at": stamp(self.before(1))}]}
        first = event_observation(self.game, [self.market], self.before(59), conditions, self.before(58),
                                  self.before(58), self.before(57))
        second = event_observation(self.game, [self.market], self.before(28), conditions, self.before(27))
        archived = self.journal.record_observation(self.game, first)
        revised = self.journal.record_observation(self.game, {**first, "offered_count": 999})
        self.assertEqual(archived, revised)
        later = self.journal.record_observation(self.game, second)
        report, = later["availability"]["reports"]
        self.assertEqual(report["first_seen_at"], stamp(self.before(58)))
        self.assertEqual(report["seen_at"], stamp(self.before(27)))
        self.assertEqual(report["published_at"], stamp(self.before(70)))
        self.assertEqual(archived["forecast_ready_at"], stamp(self.before(57)))

    def test_book_evidence_joins_exact_market_and_coverage_keeps_missing_window(self):
        observed = self.before(4)
        book = {"state": "MARKET_STATE_OPEN", "market_slug": self.market["slug"], "status": "two_sided",
                "bid": .46, "ask": .52, "bid_shares": 2, "ask_shares": 5, "quoted_at": observed.isoformat()}
        self.assertIsNone(book_observation(self.game, self.market, {**book, "market_slug": "other"}, observed))
        raw = book_observation(self.game, self.market, book, observed)
        self.journal.record_observation(self.game, raw)
        saved, = list(self.journal.scan_observations())
        self.assertEqual(saved["book"]["official-market"]["bid"], .46)
        self.assertEqual(saved["book"]["official-market"]["sides"]["short"], "home")
        missed = self.journal.freeze(self.game, self.start)
        report = observation_summary(self.journal.scan_observations(), [missed])["NBA"]
        self.assertEqual(report["games"], 1)
        self.assertEqual(report["freeze_missed"], 1)
        self.assertEqual(report["windows"]["60"]["games"], 0)
        self.assertEqual(report["windows"]["5"]["with_book"], 1)

    def test_late_book_budget_includes_exact_frozen_props_and_line_controls(self):
        at = self.before(4)
        prop = {**self.market, "id": "frozen-prop", "slug": "frozen-prop", "family": "points",
                "category": "player_props", "line": 20}
        other = {**prop, "id": "changed", "slug": "changed", "line": 25}
        props = [{**prop, "id": f"prop-{index}", "slug": f"prop-{index}"} for index in range(3)]
        frozen_before = [*props, prop, self.market]
        policy = {market["id"]: {"net_edge": .6 - index / 10}
                  for index, market in enumerate([prop, *props])}
        live = {**self.game, "projection": {"home_win": .57}, "markets": frozen_before,
                "after_cost": {"entries": policy}}

        class Markets:
            def __init__(self):
                self.called = []

            def fetch_bbo(self, slug, *, timeout):
                self.called.append(slug)
                return {"state": "MARKET_STATE_OPEN", "market_slug": slug, "status": "two_sided",
                        "bid": .46, "ask": .52, "bid_shares": 2, "ask_shares": 5, "quoted_at": at.isoformat()}

        source = Markets()
        pipeline = Pipeline(Path(self.temporary.name), sports=object(), markets=source, clock=lambda: at)
        pipeline.journal.save_candidate(self.game, live, self.before(20))
        pipeline.journal.freeze(self.game, self.before(15))
        frozen_layout = pipeline.journal.path("frozen", self.game).read_bytes()
        pipeline._capture_paper_depth([], research=[(self.game, [*frozen_before, other])])
        self.assertCountEqual(source.called, [prop["slug"], props[0]["slug"], props[1]["slug"], self.market["slug"]])
        self.assertEqual(pipeline.journal.path("frozen", self.game).read_bytes(), frozen_layout)
        self.assertEqual(len(list(pipeline.journal.scan_observations())), 4)


if __name__ == "__main__":
    unittest.main()
