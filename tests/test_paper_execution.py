from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pipeline.common import instant
from pipeline.ledger.paper import (
    after_cost_details, after_cost_paper_rows, depth_targets, paper_rows, paper_summary, qualify_after_cost,
    standard_taker_fee,
)
from pipeline.stages import Pipeline


class PaperExecutionTests(unittest.TestCase):
    quoted_at = "2026-12-05T17:40:00.553Z"
    cutoff = "2026-12-05T17:45:00Z"
    start = "2026-12-05T18:00:00Z"

    def market(self, *, long=True, source="event_best_bid_offer", minimum=None, shares=None, ask=None):
        side_key = "yes" if long else "no"
        quote = {"bid": .30, "ask": .35, "midpoint": .325, "status": "two_sided"}
        if shares is not None:
            quote["ask_shares" if long else "bid_shares"] = shares
        return {"id": "prop", "slug": "player-points", "family": "points", "category": "player_props", "label": "Points",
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

    def with_after_cost(self, frozen):
        game = frozen["game"]
        return {**frozen, "game": {**game, "after_cost": qualify_after_cost(
            game["markets"], frozen["captured_at"], frozen["cutoff"]
        )}}

    def book_observation(self, quoted_at="2026-12-05T17:55:00Z", **overrides):
        quote = {"market_id": "prop", "slug": "player-points", "family": "points", "line": None,
                 "state": "MARKET_STATE_OPEN", "quote_source": "market_best_bid_offer",
                 "sides": {"long": "yes", "short": "no"}, "quoted_at": quoted_at,
                 "bid": .21, "ask": .24, "bid_shares": .3, "ask_shares": 5, "minimum_trade_qty": 1}
        return {"kind": "book", "sport": "NBA", "game_id": "one", "scheduled_start": self.start,
                "observed_at": quoted_at, "book": {"prop": {**quote, **overrides}}}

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

    def test_captures_short_size_for_the_same_candidate_and_never_rewrites_a_receipt(self):
        observed = "2026-12-05T17:40:05Z"
        response = {"source": "market_best_bid_offer", "market_slug": "player-points", "state": "MARKET_STATE_OPEN",
                    "status": "two_sided", "quoted_at": observed, "bid": .30, "ask": .36,
                    "bid_shares": 4, "ask_shares": .25}

        class Markets:
            def __init__(self):
                self.requested = []

            def fetch_bbo(self, slug, *, timeout):
                self.requested.append((slug, timeout))
                return response

        with TemporaryDirectory() as state:
            markets = Markets()
            stage = Pipeline(Path(state), sports=object(), markets=markets, clock=lambda: instant(observed))
            saved = self.frozen(self.market(long=False, minimum=1))
            game = {**saved["game"], "status": "upcoming", "start": self.start,
                    "projection": {"home_win": .53, "away_win": .47}}
            stage.journal.save_candidate(game, game, instant(saved["captured_at"]))
            stage._capture_paper_depth([game])
            stage._capture_paper_depth([game])
            self.assertEqual(markets.requested, [("player-points", 1.0)])
            frozen = stage.journal.freeze(game, instant(self.cutoff))
            row, = paper_rows(frozen, self.outcome(1, key="no"), None)
            self.assertEqual(row["size_status"], "verified")
            self.assertEqual(row["price"], Decimal("0.7"))
            self.assertEqual(frozen["game"], game)

            stage.journal.save_candidate(game, {**game, "other": "replacement"}, instant(observed))
            self.assertEqual(stage.journal.freeze(game, instant(self.cutoff)), frozen)

    def test_mismatched_candidate_or_depth_evidence_stays_quote_only(self):
        frozen = self.frozen(self.market(minimum=1))
        evidence = {"side": "yes", "long": True, "market_slug": "player-points", "ask": .35, "long_price": .35,
                    "shares": 8, "event_quoted_at": self.quoted_at, "observed_at": "2026-12-05T17:40:05Z",
                    "state": "MARKET_STATE_OPEN", "source": "market_best_bid_offer"}
        supplement = {"captured_at": frozen["captured_at"], "scheduled_start": self.start,
                      "quotes": {"prop": evidence}}
        row, = paper_rows({**frozen, "paper_depth": supplement}, self.outcome(1), None)
        self.assertEqual(row["size_status"], "verified")
        old_capture = {**supplement, "captured_at": "2026-12-05T17:39:59Z"}
        row, = paper_rows({**frozen, "paper_depth": old_capture}, self.outcome(1), None)
        self.assertEqual(row["size_status"], "quote_only")
        for change in ({"ask": .36}, {"long_price": .36}, {"event_quoted_at": frozen["captured_at"]},
                       {"market_slug": None}, {"state": None}, {"side": "no"},
                       {"observed_at": "2026-12-05T17:39:59Z"}, {"observed_at": "2026-12-05T17:41:31Z"},
                       {"observed_at": self.cutoff}):
            with self.subTest(change=change):
                invalid = {**supplement, "quotes": {"prop": {**evidence, **change}}}
                row, = paper_rows({**frozen, "paper_depth": invalid}, self.outcome(1), None)
                self.assertEqual(row["size_status"], "quote_only")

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

    def test_midpoint_edge_can_fail_after_cost_without_rewriting_legacy_record(self):
        market = self.market(ask=.52)
        market["quote"].update(bid=.48, ask=.52, midpoint=.50)
        market["sides"][0].update(model=.54, face=.50, edge=.04, tier="PLAY")
        older = self.frozen(market)
        prospective = self.with_after_cost(older)
        self.assertEqual(after_cost_paper_rows(older, self.outcome(1), None), [])
        self.assertEqual(after_cost_paper_rows(prospective, self.outcome(1), None), [])
        self.assertEqual(paper_rows(older, self.outcome(1), None), paper_rows(prospective, self.outcome(1), None))
        details = after_cost_details(market, market["sides"][0], older["captured_at"], self.cutoff)
        self.assertEqual((details["break_even"], details["net_edge"], details["status"]), (.55, -.01, "quote_only"))

    def test_tags_moneyline_and_uses_cash_settlement_for_its_frozen_paper_side(self):
        market = {**self.market(minimum=1), "category": "game_lines", "family": "moneyline"}
        market["sides"][0].update(model=.39, tier="PASS", key="home")
        market["sides"][1].update(key="away")
        older = self.frozen(market)
        self.assertEqual(paper_rows(older, self.outcome(.5, grade="SPLIT", key="home"), None), [])
        frozen = self.with_after_cost(older)
        entry = frozen["game"]["after_cost"]["entries"]["prop"]
        self.assertEqual((entry["side"], entry["break_even"], entry["net_edge"]), ("home", .38, .01))
        target, = list(depth_targets(frozen, instant("2026-12-05T17:40:05Z"), instant(self.cutoff)))
        self.assertEqual(target[1]["key"], "home")
        row, = after_cost_paper_rows(frozen, self.outcome(.5, grade="SPLIT", key="home"), None)
        self.assertEqual((row["family"], row["cost"], row["payout"]), ("moneyline", Decimal("0.38"), Decimal("0.5")))
        report = paper_summary([row], stress=True)["NBA"]["overall"]
        self.assertEqual([result["quote_only"]["cost"] for result in report["slippage"]], [.39, .40])
        self.assertEqual([result["verified"]["settled"] for result in report["slippage"]], [0, 0])

    def test_after_cost_quote_freshness_eligibility_and_frozen_metadata(self):
        market = self.market()
        side = market["sides"][0]
        frozen = self.with_after_cost(self.frozen(market))
        stale = {**market, "quoted_at": "2026-12-05T17:38:29Z"}
        for unavailable in (stale, {**market, "main": False}, {**market, "quote_source": "last_trade"}):
            self.assertIsNone(after_cost_details(unavailable, side, frozen["captured_at"], self.cutoff))
            self.assertEqual(qualify_after_cost([unavailable], frozen["captured_at"], self.cutoff)["entries"], {})
        mismatched = {**frozen, "game": {**frozen["game"], "markets": [{**market, "quoted_at": "2026-12-05T17:40:00Z"}]}}
        row, = after_cost_paper_rows(mismatched, self.outcome(1), None)
        self.assertNotIn("payout", row)
        wrong_version = {**frozen, "game": {**frozen["game"], "after_cost": {**frozen["game"]["after_cost"], "version": 2}}}
        self.assertEqual(after_cost_paper_rows(wrong_version, self.outcome(1), None), [])

    def test_after_cost_counts_settlement_only_with_sufficient_or_unknown_size(self):
        frozen = self.with_after_cost(self.frozen(self.market(minimum=1)))
        evidence = {"side": "yes", "long": True, "market_slug": "player-points", "ask": .35, "long_price": .35,
                    "shares": 8, "event_quoted_at": self.quoted_at, "observed_at": "2026-12-05T17:40:05Z",
                    "state": "MARKET_STATE_OPEN", "source": "market_best_bid_offer"}
        supplement = {"captured_at": frozen["captured_at"], "scheduled_start": self.start,
                      "quotes": {"prop": evidence}}
        verified, = after_cost_paper_rows({**frozen, "paper_depth": supplement}, self.outcome(1), None)
        self.assertEqual((verified["size_status"], verified["payout"]), ("verified", Decimal(1)))
        evidence["shares"] = .5
        insufficient, = after_cost_paper_rows({**frozen, "paper_depth": supplement}, self.outcome(1), None)
        self.assertEqual(insufficient["size_status"], "insufficient")
        self.assertNotIn("payout", insufficient)

    def test_short_mark_to_market_uses_ask_depth_and_fees_on_the_closing_bid(self):
        market = self.market(long=False, source="market_best_bid_offer", minimum=1, shares=2)
        frozen = self.with_after_cost(self.frozen(market))
        closing = {"close_boundary": self.start, "quotes": {"prop": {
            "captured_at": "2026-12-05T17:54:00Z", "sides": {"yes": .24, "no": .76}}}}
        row, = after_cost_paper_rows(frozen, self.outcome(1, key="no"), closing,
                                      book_observations=[self.book_observation()])
        self.assertEqual(row["closing_delta"], Decimal("0.04"))
        self.assertEqual(row["midpoint_movement"], Decimal("0.100"))
        self.assertEqual(row["closing_bid_delta"], Decimal("0.02"))
        result = paper_summary([row], stress=True)["NBA"]["overall"]
        self.assertEqual(result["midpoint_movement"], {"n": 1, "games": 1, "mean": .10,
                                                      "mean_seconds_before_start": 300})
        self.assertEqual(result["closing_bid"]["verified"], {"n": 1, "games": 1, "mean": .02,
                                                         "mean_seconds_before_start": 300})

    def test_closing_resale_rejects_wrong_contract_post_start_and_stale_quotes(self):
        frozen = self.with_after_cost(self.frozen(self.market(long=False, minimum=1)))
        for invalid in (self.book_observation(slug="other-prop"), self.book_observation(state="closed"),
                        self.book_observation(sides={"long": "no", "short": "yes"}),
                        self.book_observation(source_at="2026-12-05T17:52:00Z"),
                        self.book_observation(quoted_at="2026-12-05T17:58:00Z")):
            with self.subTest(invalid=invalid):
                row, = after_cost_paper_rows(frozen, {}, None, book_observations=[invalid],
                                              actual_start="2026-12-05T17:58:00Z")
                self.assertNotIn("closing_bid_delta", row)
                self.assertNotIn("midpoint_movement", row)
        early, = after_cost_paper_rows(frozen, {}, None, book_observations=[self.book_observation()])
        self.assertEqual(early["closing_bid_delta"], Decimal("0.02"))
        for ask_shares in (0, None):
            later = self.book_observation(quoted_at="2026-12-05T17:56:00Z", ask_shares=ask_shares)
            row, = after_cost_paper_rows(frozen, {}, None,
                                          book_observations=[self.book_observation(), later])
            self.assertNotIn("closing_bid_delta", row)
            self.assertEqual(row["midpoint_seconds"], 240)


if __name__ == "__main__":
    unittest.main()
