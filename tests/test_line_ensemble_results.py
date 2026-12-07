import unittest

from pipeline.ledger.line_ensemble import VERSION, line_ensemble_scorecard


class LineEnsembleResultsTest(unittest.TestCase):
    def fixture(self, captured="2026-12-07T23:35:00Z", status="ensemble"):
        home = {"candidate": .47, "independent_base": .50, "live": .56, "polymarket": .57}
        away = {"candidate": .53, "independent_base": .50, "live": .44, "polymarket": .43}
        quoted_at = "2026-12-07T23:34:00Z"
        markets = {"winner": {"family": "moneyline", "side": "home", "quoted_at": quoted_at,
                              **home, "side_candidates": {"home": home, "away": away}}}
        receipt = {"sport": "NBA", "version": VERSION, "captured_at": captured, "status": status, "markets": markets}
        market = {"id": "winner", "family": "moneyline", "quoted_at": quoted_at,
                  "quote_source": "event_best_bid_offer", "quote": {"status": "two_sided", "bid": .55, "ask": .59},
                  "sides": [{"key": "home", "long": True, "tradable": True, "ask": .59},
                            {"key": "away", "long": False, "tradable": True, "ask": .45}]}
        frozen = {"sport": "NBA", "game_id": "7", "status": "FROZEN", "captured_at": captured,
                  "scheduled_start": "2026-12-08T00:00:00Z", "cutoff": "2026-12-07T23:45:00Z",
                  "game": {"shadow": {"ensemble": receipt}, "markets": [market]}}
        rows = []
        for side, values, outcome in (("home", home, 0), ("away", away, 1)):
            rows.append({"id": f"7:winner:{side}", "market_id": "winner", "primary": side == "home",
                         "category": "game_lines", "family": "moneyline", "face": values["polymarket"],
                         "model": values["live"], "forecasts": {"independent": values["independent_base"]},
                         "settled_at": "2026-12-08T02:30:00Z", "grade": "WIN" if outcome else "LOSS",
                         "payout": outcome, "entry_price": .45 if outcome else .59})
        return frozen, rows

    def read(self, entries):
        return next(row for row in line_ensemble_scorecard(entries)
                    if row["sport"] == "NBA" and row["family"] == "moneyline")

    def test_unique_game_and_gross_return_for_the_exact_flagged_side(self):
        example = self.fixture()
        row = self.read([example, example])
        self.assertEqual((row["games"], row["gate_games"], row["flags"]["settled_priced_games"]), (1, 1, 1))
        self.assertAlmostEqual(row["metrics"]["candidate"]["brier"], .47 ** 2)
        self.assertAlmostEqual(row["flags"]["roi"], (1 - .45) / .45)

    def test_baseline_only_and_late_quotes_do_not_count_as_ensemble_progress(self):
        baseline = self.read([self.fixture(status="baseline_only")])
        self.assertEqual((baseline["quoted_games"], baseline["forecast_games"], baseline["games"]), (1, 0, 0))
        late, rows = self.fixture()
        late["game"]["shadow"]["ensemble"]["markets"]["winner"]["quoted_at"] = "2026-12-07T23:36:00Z"
        self.assertEqual(self.read([(late, rows)])["games"], 0)

    def test_different_frozen_quote_or_expected_paid_side_is_not_a_matched_grade(self):
        frozen, rows = self.fixture()
        rows[0]["face"] = .60
        rows[1]["forecasts"]["independent"] = .48
        row = self.read([(frozen, rows)])
        self.assertEqual((row["forecast_games"], row["games"], row["flags"]["settled_priced_games"]), (1, 0, 0))

    def test_flag_without_a_verified_entry_is_scored_without_paper_returns(self):
        frozen, rows = self.fixture()
        del frozen["game"]["markets"][0]["quote"]
        row = self.read([(frozen, rows)])
        self.assertEqual(row["flags"]["settled_games"], 1)
        self.assertIsNone(row["flags"]["roi"])
