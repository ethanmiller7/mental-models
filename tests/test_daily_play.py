from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pipeline.common import instant, stamp
from pipeline.ledger import daily_play
from pipeline.ledger.journal import Journal
from pipeline.ledger.official_cohort import RESULT_MODEL_VERSIONS


LOCK = instant("2026-12-13T15:04:00Z")


def market(identifier, *, family="spread", prop=False, player="Player One", price=.5, model=.74, line=3.5):
    category = "player_props" if prop else "game_lines"
    a, b = ("yes", "no") if prop else {"moneyline": ("home", "away"), "spread": ("home", "away"),
                                       "total": ("over", "under")}[family]
    sides = [
        {"key": key, "long": long, "label": key.title(), "face": face, "model": prob, "line": None,
         "forecasts": {"model_version": RESULT_MODEL_VERSIONS[category]}}
        for key, long, face, prob in ((a, True, price, model), (b, False, 1 - price, 1 - model))
    ]
    if family == "spread":
        sides[0]["line"], sides[1]["line"] = line, -line
    data = {
        "id": identifier, "slug": identifier, "category": category, "family": family, "line": line, "label": family,
        "main": True, "rules": "Settles on the final score.", "fair_market_settlement": True,
        "selection": "player_rung_closest_to_even" if prop else "polymarket_main_line",
        "quote": {"status": "two_sided", "bid": price - .01, "ask": price + .01},
        "quote_source": "event_best_bid_offer", "quoted_at": stamp(LOCK - timedelta(minutes=2)),
        "sides": sides,
    }
    if prop:
        data.update(player_name=player, player_team="home", player_id="201", operator="ge",
                    no_participation_rule="fair_market", prop_status="ensemble")
    return data


def game(identifier, markets, *, sport="NBA"):
    return {
        "id": identifier, "sport": sport, "status": "upcoming", "start": stamp(LOCK + timedelta(hours=2)),
        "captured_at": stamp(LOCK - timedelta(minutes=1)), "away": {"id": "1", "name": "Away"},
        "home": {"id": "2", "name": "Home"}, "model_version": RESULT_MODEL_VERSIONS["game_lines"],
        "markets": markets,
    }


class DailyPlayTest(unittest.TestCase):
    def test_highest_edge_across_sports_uses_the_prop_rung_closest_to_even_first(self):
        farther = market("higher-edge", prop=True, family="points", line=12, price=.48, model=.88)
        closer = market("main-rung", prop=True, family="points", line=15, price=.51, model=.82)
        nba = game("nba", [farther, closer])
        nfl = game("nfl", [market("nfl-spread", model=.79)], sport="NFL")
        pick = daily_play.choose_daily_play([nfl, nba], LOCK)
        self.assertEqual((pick["sport"], pick["market_id"], pick["side"], pick["line"]),
                         ("NBA", "main-rung", "yes", 15))
        self.assertAlmostEqual(pick["edge"], .31)
        self.assertEqual((pick["date"], pick["player"]), ("2026-12-13", "Player One"))
        higher = game("higher", [market("wcbb-spread", model=.91)], sport="WCBB")
        self.assertEqual(daily_play.choose_daily_play([higher, nba, nfl], LOCK)["sport"], "WCBB")
        alternate = market("retained", model=.97)
        alternate["selection"] = "frozen_exact_contract"
        higher["markets"].append(alternate)
        self.assertEqual(daily_play.choose_daily_play([higher], LOCK)["market_id"], "wcbb-spread")

    def test_market_requires_fresh_signed_tight_book_before_cutoff(self):
        fresh = market("fresh", price=.55)
        self.assertTrue(daily_play.choose_daily_play([game("game", [fresh])], LOCK))
        replacements = (
            {"quoted_at": stamp(LOCK - timedelta(minutes=30))},
            {"quoted_at": stamp(LOCK + timedelta(seconds=5))},
            {"quote": {"status": "two_sided", "bid": .25, "ask": .85}},
            {"quote": {"status": "two_sided", "bid": .43, "ask": .45}},
            {"main": False}, {"protected": True}, {"regulation_only": True}, {"suspended": True},
            {"exact_rule": "fair_market"}, {"split_on_tie": True},
        )
        for change in replacements:
            with self.subTest(change=change):
                self.assertIsNone(daily_play.choose_daily_play([game("game", [{**fresh, **change}])], LOCK))
        for fixture in [
            {**game("early", [fresh]), "start": stamp(LOCK + timedelta(minutes=14))},
            {**game("started", [fresh]), "actual_start": stamp(LOCK)},
            {**game("tomorrow", [fresh]), "start": stamp(LOCK + timedelta(days=1))},
        ]:
            self.assertIsNone(daily_play.choose_daily_play([fixture], LOCK))
        self.assertIsNone(daily_play.choose_daily_play([game("pre", [fresh])], LOCK - timedelta(minutes=5)))
        self.assertIsNone(daily_play.choose_daily_play(
            [game("same-family", [fresh, market("duplicate")])], LOCK
        ))
        self.assertIsNone(daily_play.choose_daily_play(
            [game("wide", [market("far", price=.56, model=.95)])], LOCK
        ))

    def test_uses_selected_side_of_spread_and_deterministic_tie_break(self):
        first = game("1", [market("away", model=.24, line=8.5)])
        second = game("2", [market("home", model=.76, line=8.5)])
        for games in ([first, second], [second, first]):
            pick = daily_play.choose_daily_play(games, LOCK)
            self.assertEqual((pick["game_id"], pick["side"], pick["line"]), ("1", "away", -8.5))

    def test_lock_cannot_be_replaced_and_grades_the_original_line(self):
        original = game("nba", [market("exact", line=-4.5)])
        with TemporaryDirectory() as directory:
            journal = Journal(Path(directory))
            first = daily_play.lock_daily_play(journal, [original], LOCK)
            later = game("nba", [market("new-line", model=.91, line=-2.5)])
            self.assertEqual(daily_play.lock_daily_play(journal, [later], LOCK + timedelta(minutes=2)), first)
            report = daily_play.daily_play_results(journal)
            self.assertEqual(report["counts"]["pending"], 1)
            self.assertNotIn("contract", report["plays"][0])
            final = {**later, "status": "final", "verified_final": True, "score": {"home": 103, "away": 100}}
            graded = daily_play.grade_daily_play(journal, first, lambda _: final, lambda _: None,
                                               LOCK + timedelta(hours=4))
            self.assertEqual((graded["grade"], graded["market_id"]), ("LOSS", "exact"))
            saved = daily_play.daily_play_results(journal)
            self.assertEqual(saved["counts"]["losses"], 1)
            self.assertEqual(saved["plays"][0]["line"], -4.5)
            self.assertEqual(saved["plays"][0]["actual"], {"home": 103, "away": 100})

    def test_dnp_prop_uses_exact_exchange_void(self):
        prop = market("points-contract", prop=True, family="points", line=18)
        fixture = game("nba", [prop])
        final = {
            **fixture, "status": "final", "verified_final": True, "score": {"away": 100, "home": 99},
            "players": [{"id": "201", "team_id": "2", "name": "Player One", "participated": False}],
        }
        with TemporaryDirectory() as directory:
            journal = Journal(Path(directory))
            pick = daily_play.lock_daily_play(journal, [fixture], LOCK)
            tried = []

            def exchange(slug):
                tried.append(slug)
                return {"settlement": ".56", "reason": "non_participation"}

            grade = daily_play.grade_daily_play(journal, pick, lambda _: final, exchange, LOCK + timedelta(hours=4))
            self.assertEqual(tried, ["points-contract"])
            self.assertEqual((grade["grade"], grade["source"]), ("VOID", "polymarket_us"))
            self.assertEqual(daily_play.daily_play_results(journal)["counts"]["voids"], 1)

    def test_changed_fixture_never_uses_unrelated_final(self):
        fixture = game("nba", [market("spread")])
        with TemporaryDirectory() as directory:
            journal = Journal(Path(directory))
            pick = daily_play.lock_daily_play(journal, [fixture], LOCK)
            wrong = {**fixture, "status": "final", "verified_final": True, "score": {"away": 80, "home": 90}}
            outcomes = [
                {**wrong, "id": "other"}, {**wrong, "home": {"id": "other"}},
                {**wrong, "start": stamp(LOCK + timedelta(days=1))},
            ]
            for bad in outcomes:
                self.assertIsNone(daily_play.grade_daily_play(journal, pick, lambda _: bad, lambda _: None,
                                                             LOCK + timedelta(days=2)))
            self.assertEqual(daily_play.daily_play_results(journal)["counts"]["pending"], 1)

    def test_pipeline_grades_independent_of_normal_freeze(self):
        from pipeline.stages import Pipeline

        fixture = game("nba", [market("total", family="total", line=199.5)])
        observed = LOCK + timedelta(hours=5)

        class Sports:
            def details(self, _):
                return {**fixture, "status": "final", "verified_final": True, "score": {"away": 112, "home": 109}}

        with TemporaryDirectory() as directory:
            state = Path(directory)
            pipeline = Pipeline(state, sports=Sports(), markets=object(), clock=lambda: observed)
            pick = daily_play.lock_daily_play(pipeline.journal, [fixture], LOCK)
            self.assertIsNone(pipeline.journal.at("frozen", fixture))
            pipeline._grade_daily_plays({}, observed)
            self.assertEqual(daily_play.daily_grade(pipeline.journal, pick)["grade"], "WIN")
