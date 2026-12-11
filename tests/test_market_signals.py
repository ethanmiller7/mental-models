import unittest

from pipeline.ledger.market_signals import market_signal_entries, market_signal_summary


class MarketSignalsTest(unittest.TestCase):
    start = "2026-12-11T18:00:00Z"
    cutoff = "2026-12-11T17:45:00Z"

    def market(self, key="win", *, prop=False):
        family = "threes" if prop else "moneyline"
        long, short = ("yes", "no") if prop else ("home", "away")
        return {"id": key, "slug": f"slug-{key}", "family": family,
                "category": "player_props" if prop else "game_lines", "main": True,
                "line": 2 if prop else None, "sides": [{"long": True, "key": long}, {"long": False, "key": short}]}

    def frozen(self, *markets):
        return {"game_id": "42", "sport": "NBA", "scheduled_start": self.start, "status": "FROZEN",
                "captured_at": "2026-12-11T17:44:00Z", "cutoff": self.cutoff,
                "game": {"id": "42", "sport": "NBA", "start": self.start,
                         "home": {"id": "1"}, "away": {"id": "2"},
                         "markets": list(markets or [self.market()])}}

    def quote(self, minute, bid, ask, *, key="win", book=False, **changed):
        when = f"2026-12-11T17:{minute}:00Z"
        market = self.market(key, prop=key.startswith("prop"))
        prices = {"market_id": key, "slug": market["slug"], "line": market["line"],
                  "family": market["family"], "sides": {"long" if side["long"] else "short": side["key"] for side in market["sides"]},
                  "bid": bid, "ask": ask, "quoted_at": when, "state": "MARKET_STATE_OPEN",
                  "quote_source": "market_best_bid_offer" if book else "event_best_bid_offer", **changed}
        return {"version": 1, "kind": "book" if book else "event", "observed_at": when,
                "game_id": "42", "sport": "NBA", "scheduled_start": self.start,
                "book" if book else "markets": {key: prices}}

    def grades(self, key="win", *, winner="home", loser="away", **changed):
        grade = {"market_id": key, "source": "verified_final_score", "recorded_at": "2026-12-11T21:00:00Z",
                 "sides": {winner: {"grade": "WIN", "payout": 1}, loser: {"grade": "LOSS", "payout": 0}}}
        return {"sport": "NBA", "game_id": "42", "verified_final": True, "actual": {"home": 120, "away": 100},
                "markets": {key: grade}, **changed}

    def final(self, **changed):
        return {"sport": "NBA", "id": "42", "start": self.start, "status": "final",
                "home": {"id": "1"}, "away": {"id": "2"}, "score": {"home": 120, "away": 100},
                "observed_at": "2026-12-11T21:00:00Z", **changed}

    def test_reports_separate_move_and_displayed_size_with_matched_close(self):
        first = self.quote(30, .44, .46)
        second = self.quote(44, .49, .51, book=True, bid_shares=80, ask_shares=20)
        late = self.quote(56, .52, .54)
        ending = {"game_id": "42", "sport": "NBA", "quotes": {"win": {
            "captured_at": late["observed_at"], "sides": {"home": .53, "away": .47}}}}
        row, = market_signal_entries(self.frozen(), self.grades(), [first, second, late], ending,
                                     verified_final=self.final())
        self.assertTrue(all(row[field] for field in ("price_history", "displayed_size", "late_quote", "archived_close", "settled")))
        for signal in row["signals"].values():
            self.assertEqual(signal["side"], "long")
            self.assertEqual(signal["midpoint"], .50)
            self.assertEqual(signal["late_move_pp"], 3.0)
            self.assertEqual(signal["outcome_minus_midpoint_pp"], 50.)

    def test_requires_exact_match_and_pre_cutoff_receipt(self):
        observations = [self.quote(30, .44, .46), self.quote(44, .49, .51, slug="unmatched"),
                        self.quote(47, .49, .51, book=True, bid_shares=80, ask_shares=20)]
        self.assertEqual(market_signal_entries(self.frozen(), self.grades(), observations), [])
        stale_start = {**observations[1], "scheduled_start": "2026-12-11T19:00:00Z"}
        stale_start["markets"]["win"]["slug"] = "slug-win"
        self.assertEqual(market_signal_entries(self.frozen(), self.grades(), [stale_start]), [])

    def test_conflicts_missing_side_sizes_and_unverified_outcomes(self):
        first = self.quote(30, .44, .46)
        next_quote = self.quote(44, .49, .51, book=True, bid_shares=10)
        conflict = self.quote(44, .59, .61)
        self.assertEqual(market_signal_entries(self.frozen(), self.grades(), [first, next_quote, conflict]), [])
        no_final, = market_signal_entries(self.frozen(), self.grades(verified_final=False), [first, next_quote],
                                          verified_final=self.final())
        self.assertTrue(no_final["price_history"])
        self.assertFalse(no_final["settled"])
        self.assertFalse(no_final["displayed_size"])
        self.assertIsNone(no_final["signals"]["midpoint_move"]["outcome_minus_midpoint_pp"])

    def test_outcomes_require_verified_final_on_same_fixture(self):
        pricing = [self.quote(30, .44, .46), self.quote(44, .49, .51), self.quote(56, .52, .54)]
        for change in ({"sport": "NFL"}, {"id": "43"}, {"start": "2026-12-11T18:05:00Z"},
                       {"home": {"id": "2"}, "away": {"id": "1"}}, {"score": {"home": 120, "away": 101}},
                       {"observed_at": "2026-12-11T17:59:00Z"}, {"status": "canceled"}):
            with self.subTest(change=change):
                row, = market_signal_entries(self.frozen(), self.grades(), pricing, verified_final=self.final(**change))
                self.assertTrue(row["late_quote"])
                self.assertFalse(row["settled"])
        missing_final, = market_signal_entries(self.frozen(), self.grades(), pricing)
        self.assertFalse(missing_final["settled"])
        contradictory_grade, = market_signal_entries(self.frozen(), self.grades(winner="away", loser="home"),
                                                     pricing, verified_final=self.final())
        self.assertFalse(contradictory_grade["settled"])

    def test_stale_or_non_polymarket_quotes_do_not_count(self):
        for fields in ({"quoted_at": "2026-12-11T17:40:00Z"}, {"source_at": "2026-12-11T17:40:00Z"},
                       {"quote_source": "archived_sportsbook_odds"}, {"state": "MARKET_STATE_CLOSED"}):
            with self.subTest(fields=fields):
                rows = market_signal_entries(self.frozen(), self.grades(), [self.quote(44, .49, .51, **fields)])
                self.assertEqual(rows, [])
        self.assertEqual(market_signal_summary([])["ticket_handle_splits"]["status"], "unavailable")

    def test_late_quote_needs_exact_identity_and_actual_start_boundary(self):
        pricing = [self.quote(30, .44, .46), self.quote(44, .49, .51)]
        changed_contract = self.quote(56, .52, .54, line=3)
        close = {"sport": "NBA", "game_id": "42", "quotes": {"win": {
            "captured_at": changed_contract["observed_at"], "sides": {"home": .53, "away": .47}}}}
        row, = market_signal_entries(self.frozen(), self.grades(), [*pricing, changed_contract], close)
        self.assertFalse(row["archived_close"])
        self.assertFalse(row["late_quote"])
        self.assertEqual(market_signal_entries(self.frozen(), self.grades(), pricing,
                                               actual_start="2026-12-11T17:58:00Z"), [])
        announced_close = {**close, "close_boundary": "2026-12-11T17:58:00Z"}
        self.assertEqual(market_signal_entries(self.frozen(), self.grades(), pricing, announced_close), [])

    def test_props_do_not_count_as_additional_games_and_impact_is_game_weighted(self):
        all_markets = [self.market(key, prop=True) for key in ("prop1", "prop2")]
        prices = [self.quote(minute, bid, ask, key=key) for key in ("prop1", "prop2")
                  for minute, bid, ask in ((30, .44, .46), (44, .49, .51), (56, .52, .54))]
        first = market_signal_entries(self.frozen(*all_markets), self.grades("prop1", winner="yes", loser="no"), prices)
        extra = {**first[0], "game_id": "second", "signals": {"midpoint_move": {
            **first[0]["signals"]["midpoint_move"], "late_move_pp": 9.}}}
        score = market_signal_summary([*first, first[0], extra])["by_sport"]["NBA"]["threes"]
        self.assertEqual(score["games"], 2)
        self.assertEqual(score["contracts"], 3)
        self.assertEqual(score["signals"]["midpoint_move"]["mean_late_move_pp"], 6.)


if __name__ == "__main__":
    unittest.main()
