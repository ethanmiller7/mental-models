import unittest

from pipeline.common import SPORTS
from pipeline.ledger.rebuild_inputs import rebuild_input_report


AS_OF = "2026-12-11T19:00:00Z"


def game(game_id, start, *, sport="NBA", status="upcoming", **fields):
    return {"sport": sport, "id": game_id, "start": start, "status": status, **fields}


def freeze(game_id, start, status, *, sport="NBA"):
    return {"sport": sport, "game_id": game_id, "scheduled_start": start, "status": status}


class RebuildInputCoverageTests(unittest.TestCase):
    def test_due_denominator_counts_misses_outside_the_results_cohort(self):
        frozen = freeze("first", "2026-12-11T14:00:00Z", "FROZEN")
        missed = freeze("second", "2026-12-11T19:10:00Z", "MISSED")
        archive_only = freeze("old", "2026-12-05T22:00:00Z", "MISSED", sport="CBB")
        old_window = freeze("too-old", "2026-12-05T04:00:00Z", "MISSED", sport="CBB")
        slate = [game("third", "2026-12-11T17:00:00Z", status="final"),
                 game("fourth", "2026-12-11T20:00:00Z"),
                 game("canceled", "2026-12-11T14:00:00Z", status="canceled")]
        report = rebuild_input_report(slate, [frozen, frozen, missed, archive_only, old_window],
                                      generated_at=AS_OF)
        self.assertEqual(set(report["sports"]), set(SPORTS))
        self.assertEqual(report["freeze_window"], {"from": "2026-12-05", "through": "2026-12-11",
                                                  "cutoff_elapsed": 4, "frozen": 1, "missed": 2,
                                                  "unrecorded": 1, "rescheduled": 0})
        self.assertEqual(report["sports"]["NBA"]["freeze"], {"cutoff_elapsed": 3, "frozen": 1, "missed": 1,
                                                              "unrecorded": 1, "rescheduled": 0})
        self.assertEqual(report["sports"]["NBA"]["upcoming_games"], 1)

    def test_rescheduled_games_do_not_inherit_an_old_capture(self):
        slate = [game("moved", "2026-12-11T18:30:00-06:00"),
                 game("same", "2026-12-11T12:00:00-06:00", status="live")]
        frozen = [freeze("moved", "2026-12-11T18:00:00Z", "MISSED"),
                  freeze("same", "2026-12-11T18:00:00Z", "FROZEN")]
        result = rebuild_input_report(slate, frozen, generated_at=AS_OF)["sports"]["NBA"]
        self.assertEqual(result["freeze"], {"cutoff_elapsed": 1, "frozen": 1, "missed": 0,
                                            "unrecorded": 0, "rescheduled": 1})

    def test_upcoming_evidence_keeps_unknown_and_stale_contracts_separate(self):
        capture = "2026-12-11T18:58:00Z"
        report = {"captured_at": capture, "checks": {"availability": {"status": "partial"}, "quotes": {
            "status": "partial", "markets": {"spread": {"status": "verified"}, "total": {"status": "stale"}}}}}
        market = {"id": "1", "category": "player_props", "family": "threes",
                  "quote": {"status": "two_sided"}, "prop_status": "ensemble", "quoted_at": "2026-12-11T18:58:00.44Z",
                  "sides": [{"key": "yes", "face": 0.54, "model": 0.61}, {"key": "no", "face": 0.46, "model": 0.39}]}
        stale = {**market, "id": "2", "quoted_at": "2026-12-11T18:47:59Z"}
        no_forecast = {**market, "id": "3", "prop_status": "history_unavailable"}
        slate = [game("first", "2026-12-11T21:00:00Z", pregame_inputs=report,
                      markets=[market, market, stale, no_forecast]),
                 game("second", "2026-12-11T22:00:00Z", markets=[market],
                      pregame_inputs={**report, "captured_at": "2026-12-11T19:03:00Z"})]
        output = rebuild_input_report(slate, [], generated_at=AS_OF, checked_at="2026-12-11T18:45:00Z")
        nba = output["sports"]["NBA"]
        self.assertEqual(nba["checks"]["availability"], {"partial": 1, "unobserved": 1})
        self.assertEqual(nba["game_lines"]["spread"], {"verified": 1, "unobserved": 1})
        self.assertEqual(nba["game_lines"]["total"], {"stale": 1, "unobserved": 1})
        self.assertEqual(nba["latest_input_at"], capture)
        self.assertEqual(nba["props"]["threes"], {"games": 2, "offered": 4, "forecast_available": 2, "priced": 2})
        self.assertEqual(output["freshness"]["broad_age_minutes"], 15)

    def test_no_publication_clock_leaves_the_freeze_window_unavailable(self):
        output = rebuild_input_report([], [])
        self.assertIsNone(output["freeze_window"])
        self.assertIsNone(output["freshness"]["broad_age_minutes"])
