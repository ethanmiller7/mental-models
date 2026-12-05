from decimal import Decimal
import unittest

from pipeline.ledger.paper import paper_rows, paper_summary, standard_taker_fee


class PaperExecutionTests(unittest.TestCase):
    quoted_at = "2026-12-05T17:40:00.553Z"
    cutoff = "2026-12-05T17:45:00Z"
    start = "2026-12-05T18:00:00Z"

    def market(self, *, long=True, source="event_best_bid_offer", minimum=None, shares=None, ask=None):
        side_key = "yes" if long else "no"
        quote = {"bid": .30, "ask": .35, "midpoint": .325, "status": "two_sided"}
        if shares is not None:
            quote["ask_shares" if long else "bid_shares"] = shares
        return {"id": "prop", "family": "points", "category": "player_props", "label": "Points",
                "quoted_at": self.quoted_at, "quote_source": source, "quote": quote, "minimum_trade_qty": minimum,
                "sides": [{"key": side_key, "model": .82 if long else .78, "tier": "MENTAL PLAY",
                           "ask": ask if ask is not None else (.35 if long else .7),
                           "face": .325 if long else .675, "edge": .12, "long": long},
                          {"key": "no" if long else "yes", "edge": -.12, "long": not long}]}

    def frozen(self, market, game_id="one"):
        return {"game_id": game_id, "sport": "NBA", "status": "FROZEN", "scheduled_start": self.start,
                "cutoff": self.cutoff, "captured_at": "2026-12-05T17:40:00Z",
                "game": {"id": game_id, "sport": "NBA", "markets": [market]}}

    def outcome(self, payout=None, *, grade="WIN", key="yes"):
        data = {"grade": grade}
        if payout is not None:
            data["payout"] = payout
        return {"markets": {"prop": {"sides": {key: data}}}}

    def test_rounds_current_fee_on_one_contract_and_rejects_old_policy(self):
        self.assertIsNone(standard_taker_fee(.50, "2026-11-26T02:44:59Z"))
        self.assertIsNone(standard_taker_fee(.50, "2026-11-26T02:45:00"))
        self.assertEqual(standard_taker_fee(.50, "2026-11-26T02:45:00Z"), Decimal("0.03"))
        self.assertEqual(standard_taker_fee(.01, self.quoted_at), Decimal("0.00"))
        self.assertEqual(standard_taker_fee(.70, self.quoted_at), Decimal("0.02"))

    def test_short_price_uses_complementary_bid_and_closing_midpoint(self):
        closing = {"close_boundary": self.start, "quotes": {"prop": {
            "captured_at": "2026-12-05T17:55:00Z", "sides": {"yes": .22, "no": .78}}}}
        row, = paper_rows(self.frozen(self.market(long=False)), self.outcome(1, key="no"), closing)
        self.assertEqual(row["price"], Decimal("0.70"))
        self.assertEqual(row["cost"], Decimal("0.72"))
        self.assertEqual(row["closing_delta"], Decimal("0.06"))
        self.assertEqual(row["size_status"], "quote_only")

    def test_size_is_verified_only_with_explicit_top_book_and_minimum(self):
        for source, minimum, shares, expected in (
            ("event_best_bid_offer", 1, 8, "quote_only"),
            ("market_best_bid_offer", None, 8, "quote_only"),
            ("market_best_bid_offer", 1, 8, "verified"),
            ("market_best_bid_offer", 1, .8, "insufficient"),
            ("market_best_bid_offer", 2, 8, "insufficient"),
        ):
            with self.subTest(source=source, minimum=minimum, shares=shares):
                row, = paper_rows(self.frozen(self.market(source=source, minimum=minimum, shares=shares)),
                                  self.outcome(1), None)
                self.assertEqual(row["size_status"], expected)
                self.assertEqual("payout" in row, expected != "insufficient")

    def test_push_and_void_need_a_recorded_cash_payout(self):
        frozen = self.frozen(self.market())
        push, = paper_rows(frozen, self.outcome(.5, grade="PUSH"), None)
        settled_void, = paper_rows(frozen, self.outcome(.42, grade="VOID"), None)
        missing_void, = paper_rows(frozen, self.outcome(grade="VOID"), None)
        pending, = paper_rows(frozen, {}, None)
        self.assertEqual(push["payout"], Decimal("0.50"))
        self.assertEqual(settled_void["payout"], Decimal("0.42"))
        self.assertNotIn("payout", missing_void)
        self.assertTrue(pending["pending"])

    def test_rejects_late_or_mismatched_ask_and_non_pregame_receipt(self):
        late_market = {**self.market(), "quoted_at": "2026-12-05T17:45:00.1Z"}
        for market in (late_market, self.market(ask=.36), {**self.market(), "quote_source": "last_trade"}):
            row, = paper_rows(self.frozen(market), self.outcome(1), None)
            self.assertNotIn("cost", row)
        self.assertEqual(paper_rows({**self.frozen(self.market()), "status": "MISSED"}, self.outcome(1), None), [])

    def test_report_totals_profit_over_cost_and_counts_distinct_games(self):
        first, = paper_rows(self.frozen(self.market()), self.outcome(1), None)
        second, = paper_rows(self.frozen(self.market(long=False)), self.outcome(0, grade="LOSS", key="no"), None)
        report = paper_summary([first, second])["NBA"]
        quote_only = report["overall"]["quote_only"]
        self.assertEqual(quote_only["settled"], 2)
        self.assertEqual(quote_only["games"], 1)
        self.assertAlmostEqual(quote_only["cost"], 1.10)
        self.assertAlmostEqual(quote_only["roi"], -.10 / 1.10)
        self.assertIsNone(report["overall"]["verified"]["roi"])
        self.assertEqual(report["groups"][0]["family"], "points")


if __name__ == "__main__":
    unittest.main()
