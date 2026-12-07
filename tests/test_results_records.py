from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pipeline.common import SPORTS, read_json, stamp, write_json
from pipeline.ledger.journal import Journal
from pipeline.ledger.metrics import qualified_play_side
from pipeline.ledger.observations import book_observation, news_observation
from pipeline.ledger.paper import qualify_after_cost
from pipeline.ledger.prop_calibration import PROP_VERSIONS
from pipeline.publish import publish
from results_fixtures import official_game


class ResultsRecordTests(unittest.TestCase):
    start = datetime(2026, 12, 5, 1, tzinfo=timezone.utc)
    prop = {"id": "points", "label": "20+ Points", "category": "player_props", "family": "points",
            "sides": [{"key": "yes", "model": .60, "face": .52, "edge": .08, "tier": "MENTAL PLAY"},
                      {"key": "no", "model": .40, "face": .48, "edge": -.08, "tier": "PASS"}]}
    moneyline = {"id": "winner", "label": "Winner", "category": "game_lines", "family": "moneyline",
                 "sides": [{"key": "home", "model": .47, "face": .42, "edge": .05, "tier": "UNDERDOG VALUE"},
                           {"key": "away", "model": .53, "face": .58, "edge": -.05, "tier": "CAUTION"}]}

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state = Path(directory.name) / "state"
        self.site = Path(directory.name) / "site"
        self.journal = Journal(self.state)

    def freeze_game(self, id_, home_win, actual, *, markets=(), verified=True, sport="NBA", official=True):
        game = {"id": id_, "sport": sport, "status": "upcoming", "start": stamp(self.start),
                "away": {"id": "away", "name": "Away"}, "home": {"id": "home", "name": "Home"},
                "projection": {"home_win": home_win, "away_win": 1 - home_win}, "markets": list(markets)}
        if official:
            game = official_game(game)
        self.journal.save_candidate(game, game, self.start - timedelta(minutes=18))
        self.journal.freeze(game, self.start)
        self.journal.record("grades", game, {"verified_final": verified, "actual": actual})
        return game

    def test_counted_plays_and_model_winners_publish_separately_from_market_sides(self):
        pending_prop = {**self.prop, "id": "pending"}
        game = self.freeze_game("priced", .60, {"home": 105, "away": 101},
                                markets=(self.prop, pending_prop, self.moneyline))
        self.journal.record_market_grade(game, {"market_id": "points", "sides": {
            "yes": {"grade": "LOSS"}, "no": {"grade": "WIN"}
        }})
        self.journal.record_market_grade(game, {"market_id": "pending", "sides": {"no": {"grade": "WIN"}}})
        self.journal.record_market_grade(game, {"market_id": "winner", "source": "verified_final_score", "sides": {
            "home": {"grade": "WIN"}, "away": {"grade": "LOSS"}
        }})
        self.freeze_game("unpriced", .42, {"home": 99, "away": 98})
        self.freeze_game("coinflip", .50, {"home": 101, "away": 99})
        self.freeze_game("tie", .60, {"home": 99, "away": 99})
        self.freeze_game("unverified", .63, {"home": 100, "away": 90}, verified=False)

        publish(self.state, self.site)

        index = read_json(self.site / "data/results.json")
        self.assertEqual(index["winner_records"]["NBA"], {"wins": 1, "losses": 1, "pushes": 1})
        disagreements = index["disagreements"]["NBA"]["moneyline"]
        self.assertEqual((disagreements["games"], disagreements["model_wins"], disagreements["polymarket_wins"]),
                         (1, 1, 0))
        comparison, = disagreements["sample"]
        self.assertEqual((comparison["market_id"], comparison["model"]["side"], comparison["polymarket"]["side"]),
                         ("winner", "home", "away"))
        play, = index["summary"]
        self.assertEqual((play["category"], play["tier"], play["wins"], play["losses"], play["win_pct"]),
                         ("player_props", "MENTAL PLAY", 0, 1, 0))
        archive = read_json(self.site / index["archives"]["NBA"][0]["path"])
        priced_rows = next(entry["rows"] for entry in archive["games"] if entry["id"] == "priced")
        self.assertEqual([(row.get("record_kind"), row["grade"]) for row in priced_rows],
                         [("play", "LOSS"), (None, "WIN"), ("play", "PENDING"), (None, "WIN"),
                          ("winner", "WIN"), (None, "LOSS")])

    def test_matchup_detail_publishes_frozen_visuals_and_verified_final_separately(self):
        score_map = {"step": 4, "cells": [[0, 1_000_000]]}
        history = [{"start": stamp(self.start - timedelta(days=2)), "value": 25, "status": "played", "hit": True}]
        game = {"id": "detail", "sport": "NBA", "status": "upcoming", "start": stamp(self.start),
                "away": {"id": "away", "name": "Away"}, "home": {"id": "home", "name": "Home"},
                "projection": {"home_win": .60, "away_win": .40},
                "visuals": {"score_map": score_map,
                            "margin": [{"value": -5, "probability": .25}, {"value": 1, "probability": .75}]},
                "markets": [{**self.prop, "prop_projection": {"expected": 21.5, "history": history}}, self.moneyline]}
        self.journal.save_quote(game, game["markets"], self.start - timedelta(minutes=20))
        self.journal.save_candidate(game, official_game(game), self.start - timedelta(minutes=20))
        self.journal.freeze(game, self.start - timedelta(minutes=15))
        self.journal.save_quote(game, game["markets"], self.start - timedelta(minutes=5))
        actual = {"home": 111, "away": 108}
        self.journal.record("grades", game, {"verified_final": True, "actual": actual})
        frozen_file = self.journal.path("frozen", game)
        frozen_bytes = frozen_file.read_bytes()
        write_json(self.state / "working" / "slate.json", {"games": [{**game, "status": "final", "visuals": {}}]})

        publish(self.state, self.site)

        published, = read_json(self.site / "data/slate.json")["games"]
        descriptor = published["details"]
        self.assertTrue(descriptor["visuals"])
        self.assertNotIn("score_map", published["visuals"])
        self.assertNotIn("prop_projection", published["markets"][0])
        bundle = read_json(self.site / descriptor["path"])
        self.assertEqual(bundle["version"], descriptor["version"])
        self.assertEqual(bundle["score_map"], score_map)
        self.assertEqual(bundle["props"]["points"]["history"], history)
        self.assertEqual(bundle["final_score"], actual)
        self.assertEqual(bundle["postgame_rarity"], {"margin": {"points": 3, "probability": .25}})
        index = read_json(self.site / "data/results.json")
        archived, = read_json(self.site / index["archives"]["NBA"][0]["path"])["games"]
        self.assertEqual(archived["postgame_rarity"], bundle["postgame_rarity"])
        self.assertEqual(bundle["movement"]["polymarket"][-1][0], stamp(self.start - timedelta(minutes=5)))
        self.assertEqual(frozen_file.read_bytes(), frozen_bytes)

    def test_pregame_view_holds_legacy_props_without_rewriting_frozen_records(self):
        game = self.freeze_game("active", .60, {"home": 105, "away": 101}, markets=(self.prop, self.moneyline),
                                official=False)
        frozen_file = self.journal.path("frozen", game)
        before = frozen_file.read_bytes()
        write_json(self.state / "working" / "slate.json", {"games": [game]})

        publish(self.state, self.site)

        live, = read_json(self.site / "data/slate.json")["games"]
        prop, line = live["markets"]
        self.assertEqual(prop["prop_status"], "calibration_pending")
        self.assertEqual([side["face"] for side in prop["sides"]], [.52, .48])
        self.assertTrue(all("edge" not in side and "model" not in side for side in prop["sides"]))
        self.assertEqual(line["sides"], self.moneyline["sides"])
        index = read_json(self.site / "data/results.json")
        self.assertEqual(index["archives"]["NBA"], [])
        self.assertEqual(self.journal.at("frozen", game)["game"]["markets"][0]["sides"][0]["edge"], .08)
        self.assertEqual(frozen_file.read_bytes(), before)

    def test_slate_shows_records_for_an_already_frozen_upcoming_game(self):
        game = self.freeze_game("ranked", .60, {"home": 105, "away": 101}, sport="CBB")
        path = self.journal.path("frozen", game)
        before = path.read_bytes()
        game["home"].update(record="7-2", rank=23)
        game["away"].update(id="different", record="2-7")
        write_json(self.state / "working" / "slate.json", {"games": [game]})

        publish(self.state, self.site)

        matchup, = read_json(self.site / "data" / "slate.json")["games"]
        self.assertEqual((matchup["home"]["record"], matchup["home"]["rank"]), ("7-2", 23))
        self.assertNotIn("record", matchup["away"])
        index = read_json(self.site / "data" / "results.json")
        archive = read_json(self.site / index["archives"]["CBB"][0]["path"])
        self.assertNotIn("record", archive["games"][0]["home"])
        self.assertEqual(path.read_bytes(), before)

    def test_college_team_display_refreshes_until_tip_without_rewriting_frozen_receipt(self):
        game = {"id": "poll-update", "sport": "WCBB", "status": "upcoming", "start": stamp(self.start),
                "away": {"id": "away", "name": "Away", "record": "9-0", "rank": 20},
                "home": {"id": "home", "name": "Home"},
                "projection": {"home_win": .60}, "markets": [self.moneyline]}
        self.journal.save_candidate(game, game, self.start - timedelta(minutes=18))
        self.journal.freeze(game, self.start)
        path = self.journal.path("frozen", game)
        before = path.read_bytes()
        game["away"].update(record="9-1", rank=None)
        game["home"].update(record="7-2", rank=25)
        write_json(self.state / "working" / "slate.json", {"games": [game]})

        publish(self.state, self.site)

        upcoming, = read_json(self.site / "data/slate.json")["games"]
        self.assertEqual(upcoming["away"]["record"], "9-1")
        self.assertNotIn("rank", upcoming["away"])
        self.assertEqual(upcoming["home"]["rank"], 25)
        self.assertEqual(upcoming["markets"][0]["sides"], self.moneyline["sides"])

        game["status"] = "final"
        game["away"], game["home"] = game["home"], game["away"]
        write_json(self.state / "working" / "slate.json", {"games": [game]})
        publish(self.state, self.site)

        final, = read_json(self.site / "data/slate.json")["games"]
        self.assertEqual((final["away"]["record"], final["away"]["rank"]), ("9-0", 20))
        self.assertEqual((final["home"]["record"], final["home"]["rank"]), ("7-2", 25))
        self.assertEqual(path.read_bytes(), before)

    def test_research_estimates_publish_by_side_and_version_without_live_badges(self):
        def market(id_, status, version, estimates):
            return {**self.prop, "id": id_, "prop_status": status, "sides": [
                {**side, "forecasts": {"prop_version": version, "prop_estimate": probability}}
                for side, probability in zip(self.prop["sides"], estimates, strict=True)
            ]}

        current = PROP_VERSIONS["NBA"]
        game = self.freeze_game("research", .60, {"home": 105, "away": 101}, markets=(
            market("pending", "calibration_pending", current, (.37, .63)),
            market("quote", "quote_unavailable", current, (0, 1)),
            market("tail", "large_edge_unverified", current, (.82, .18)),
            market("stale", "calibration_pending", PROP_VERSIONS["NFL"], (.35, .65)),
            market("invalid", "calibration_pending", current, (1.01, True)),
            market("calibrated", "calibrated", current, (.70, .30)),
            market("legacy", None, current, (.37, .63)),
        ), official=False)
        frozen_path = self.journal.path("frozen", game)
        before = frozen_path.read_bytes()
        write_json(self.state / "working" / "slate.json", {"games": [game]})

        publish(self.state, self.site)

        live, = read_json(self.site / "data/slate.json")["games"]
        sides = {entry["id"]: entry["sides"] for entry in live["markets"]}
        for id_, pair in {"pending": [.37, .63], "quote": [0, 1], "tail": [.82, .18]}.items():
            self.assertEqual([side["research_probability"] for side in sides[id_]], pair)
            self.assertEqual([side["face"] for side in sides[id_]], [.52, .48])
            self.assertTrue(all(not {"model", "edge", "tier", "execution"} & side.keys() for side in sides[id_]))
        for id_ in ("stale", "invalid", "legacy", "calibrated"):
            self.assertTrue(all("research_probability" not in side for side in sides[id_]))
        self.assertEqual(sides["calibrated"][0]["model"], .60)
        index = read_json(self.site / "data/results.json")
        self.assertEqual(index["archives"]["NBA"], [])
        self.assertEqual(frozen_path.read_bytes(), before)

    def test_before_the_news_publishes_real_comparisons_on_college_game_lines(self):
        game = {"id": "news", "sport": "CBB", "status": "upcoming", "start": stamp(self.start),
                "away": {"id": "away", "name": "Away"}, "home": {"id": "home", "name": "Home"}, "markets": []}
        reported_at = self.start - timedelta(minutes=45)
        cutoff = self.start - timedelta(minutes=15)
        report = {"name": "Starter", "team_id": "home", "status": "Out", "reported_at": stamp(reported_at),
                  "source": "https://www.secsports.com/mbbreports"}
        for offset, model, price, injuries in ((-10, .65, .62, []), (5, .56, .53, [report])):
            quote_at = reported_at + timedelta(minutes=offset)
            inputs_at = quote_at + timedelta(seconds=10)
            ready_at = inputs_at + timedelta(seconds=5)
            market = {**self.moneyline, "slug": "main-winner", "quoted_at": stamp(quote_at),
                      "quote": {"status": "two_sided", "bid": price - .01, "ask": price + .01},
                      "sides": [{**self.moneyline["sides"][0], "long": True},
                                {**self.moneyline["sides"][1], "long": False}]}
            game.update(markets=[market], projection={"home_win": model, "away_win": 1 - model})
            observation = news_observation(game, [market], quote_at, {"injuries": injuries}, inputs_at,
                                           (inputs_at, ready_at, game), cutoff=cutoff)
            self.journal.record_observation(game, observation)
        self.journal.save_candidate(game, game, inputs_at)
        self.journal.freeze(game, cutoff)
        write_json(self.state / "working" / "slate.json", {"games": [game]})

        publish(self.state, self.site)

        published, = read_json(self.site / "data/slate.json")["games"]
        self.assertTrue(published["details"]["news"])
        bundle = read_json(self.site / published["details"]["path"])
        event, = bundle["news_movement"]["events"]
        self.assertEqual((event["player"], event["team"], event["reported_at"], event["forecast_locked"]),
                         ("Starter", "Home", stamp(reported_at), False))
        for provider, expected in (("model", (.65, .56)), ("polymarket", (.62, .53))):
            self.assertEqual(tuple(event[provider][when]["probability"] for when in ("before", "after")), expected)

    def test_results_track_a_single_frozen_side_per_main_game_line(self):
        spread = {"id": "spread", "label": "Spread", "family": "spread", "category": "game_lines", "sides": [
            {"key": "home", "model": .51}, {"key": "away", "model": .49},
        ]}
        total = {"id": "total", "label": "Total", "family": "total", "category": "game_lines", "sides": [
            {"key": "over", "model": .46}, {"key": "under", "model": .54},
        ]}
        alternate = {**spread, "id": "alternate", "main": False}
        game = self.freeze_game("lines", .60, {"home": 105, "away": 102},
                                markets=(self.moneyline, spread, total, alternate))
        self.journal.record_market_grade(game, {"market_id": "winner", "sides": {
            "home": {"grade": "WIN"}, "away": {"grade": "LOSS"},
        }})
        self.journal.record_market_grade(game, {"market_id": "spread", "sides": {
            "home": {"grade": "PUSH"}, "away": {"grade": "PUSH"},
        }})
        self.journal.record_market_grade(game, {"market_id": "total", "sides": {
            "over": {"grade": "WIN"}, "under": {"grade": "LOSS"},
        }})
        self.freeze_game("pending-line", .45, {"home": 98, "away": 102}, markets=(total,))

        publish(self.state, self.site)

        index = read_json(self.site / "data/results.json")
        nba = index["game_line_tracks"]["NBA"]
        self.assertEqual(nba["moneyline"]["wins"], 1)
        self.assertEqual(nba["spread"]["pushes"], 1)
        self.assertEqual(nba["spread"]["games"], 1)
        self.assertEqual((nba["total"]["losses"], nba["total"]["pending"], nba["total"]["settled"]), (1, 1, 1))
        self.assertEqual(index["game_line_tracks"]["NFL"]["moneyline"]["games"], 0)
        self.assertEqual(index["summary"], [])
        archive = read_json(self.site / index["archives"]["NBA"][0]["path"])
        tracked = [row for game in archive["games"] if game["id"] == "lines" for row in game["rows"] if row.get("line_track")]
        self.assertEqual([(row["family"], row["grade"]) for row in tracked],
                         [("moneyline", "WIN"), ("spread", "PUSH"), ("total", "LOSS")])

    def test_skip_outcomes_preserve_forecast_grades_across_sports(self):
        spread = {"id": "spread", "label": "Spread", "family": "spread", "category": "game_lines", "sides": [
            {"key": "home", "model": .55, "tier": "PASS"}, {"key": "away", "model": .45, "tier": "PASS"},
        ]}
        total = {"id": "total", "label": "Total", "family": "total", "category": "game_lines", "sides": [
            {"key": "over", "model": .52, "tier": "CAUTION"}, {"key": "under", "model": .48, "tier": "PASS"},
        ]}
        prop = {**self.prop, "sides": [{**self.prop["sides"][0], "tier": "CAUTION"}, self.prop["sides"][1]]}
        exact_half = {**prop, "id": "even", "sides": [{**side, "model": .50, "tier": "PASS"} for side in prop["sides"]]}
        alternate = {**prop, "id": "alternate", "main": False}
        unsettled_props = {grade: {**prop, "id": grade.lower()} for grade in ("PUSH", "VOID", "SPLIT", "PENDING")}
        for sport in SPORTS:
            markets = (self.moneyline, spread, total)
            if sport in {"NFL", "NBA"}:
                markets += (prop, exact_half, alternate, *unsettled_props.values())
            game = self.freeze_game("skip", .47, {"home": 105, "away": 102}, markets=markets, sport=sport)
            for identifier, side, grade in (("winner", "away", "LOSS"), ("spread", "home", "WIN"),
                                            ("total", "over", "PUSH")):
                self.journal.record_market_grade(game, {"market_id": identifier, "sides": {side: {"grade": grade}}})
            if sport in {"NFL", "NBA"}:
                for identifier in ("points", "even", "alternate"):
                    self.journal.record_market_grade(game, {"market_id": identifier, "sides": {
                        "yes": {"grade": "LOSS"}, "no": {"grade": "WIN"},
                    }})
                for grade, market in unsettled_props.items():
                    if grade != "PENDING":
                        self.journal.record_market_grade(game, {"market_id": market["id"], "sides": {"yes": {"grade": grade}}})

        receipt = self.journal.path("frozen", game)
        frozen_bytes = receipt.read_bytes()
        publish(self.state, self.site)

        self.assertEqual(receipt.read_bytes(), frozen_bytes)
        index = read_json(self.site / "data/results.json")
        for sport in SPORTS:
            with self.subTest(sport=sport):
                tracks = index["game_line_tracks"][sport]
                self.assertEqual((tracks["moneyline"]["losses"], tracks["moneyline"]["good_skips"]), (1, 1))
                self.assertEqual((tracks["spread"]["wins"], tracks["spread"]["would_have_hit"]), (1, 1))
                self.assertEqual((tracks["total"]["pushes"], tracks["total"]["good_skips"],
                                  tracks["total"]["would_have_hit"]), (1, 0, 0))
                self.assertEqual(index["winner_records"][sport]["losses"], 1)
                archived, = read_json(self.site / index["archives"][sport][0]["path"])["games"]
                outcomes = [(row["market_id"], row["tier"], row["grade"], row["skip_outcome"])
                            for row in archived["rows"] if "skip_outcome" in row]
                expected = [("winner", "CAUTION", "LOSS", "good_skip"), ("spread", "PASS", "WIN", "would_have_hit")]
                if sport in {"NFL", "NBA"}:
                    expected.append(("points", "CAUTION", "LOSS", "good_skip"))
                else:
                    self.assertTrue(all(row["category"] == "game_lines" for row in archived["rows"]))
                self.assertEqual(outcomes, expected)

    def test_nba_rotation_preview_uses_the_frozen_matchup_detail(self):
        captured = self.start - timedelta(minutes=20)
        cutoff = self.start - timedelta(minutes=15)
        scenario = {"player_id": "starter", "player": "Starter", "team": "home", "availability": "Questionable",
                    "observed_at": stamp(captured), "source": "https://www.nba.com/players/injury-report",
                    "players": [{"player_id": "reserve", "name": "Reserve",
                                 "plays": {"minutes": 22, "shots": 8}, "sits": {"minutes": 29, "shots": 11}}]}
        preview = {"scenarios": [scenario]}
        game = {"id": "rotation", "sport": "NBA", "status": "upcoming", "start": stamp(self.start),
                "captured_at": stamp(captured), "away": {"id": "away", "name": "Away"},
                "home": {"id": "home", "name": "Home"}, "markets": [], "projection": {"home_win": .52},
                "rotation_preview": preview}
        self.journal.save_candidate(game, game, captured)
        self.journal.freeze(game, cutoff)
        receipt = self.journal.path("frozen", game)
        fixed_bytes = receipt.read_bytes()
        write_json(self.state / "working" / "slate.json", {"games": [
            {**game, "rotation_preview": {"scenarios": [{**scenario, "player": "Changed"}]}, "status": "final"},
            {**game, "id": "college", "sport": "CBB"},
        ]})

        publish(self.state, self.site)

        college, published = read_json(self.site / "data/slate.json")["games"]
        self.assertNotIn("details", college)
        self.assertNotIn("rotation_preview", published)
        self.assertTrue(published["details"]["rotation"])
        self.assertEqual(read_json(self.site / published["details"]["path"])["rotation_preview"], preview)
        self.assertEqual(receipt.read_bytes(), fixed_bytes)

    def test_after_cost_moneyline_includes_price_details_and_its_own_results(self):
        captured = self.start - timedelta(minutes=20)
        cutoff = self.start - timedelta(minutes=15)
        market = {**self.moneyline, "slug": "price-aware", "minimum_trade_qty": 1,
                  "quote_source": "event_best_bid_offer", "quoted_at": stamp(captured),
                  "quote": {"status": "two_sided", "bid": .48, "ask": .52}, "sides": [
                      {"key": "home", "long": True, "model": .62, "face": .50, "ask": .52},
                      {"key": "away", "long": False, "model": .38, "face": .50, "ask": .52},
                  ]}
        game = {"id": "price-aware", "sport": "NBA", "status": "upcoming", "start": stamp(self.start),
                "captured_at": stamp(captured), "away": {"id": "away"}, "home": {"id": "home"},
                "markets": [market], "projection": {"home_win": .62, "away_win": .38},
                "after_cost": qualify_after_cost([market], captured, cutoff)}
        self.journal.save_candidate(game, official_game(game), captured)
        self.journal.freeze(game, cutoff)
        before_start = self.start - timedelta(minutes=5)
        closing = book_observation(game, market, {
            "market_slug": market["slug"], "state": "MARKET_STATE_OPEN", "status": "two_sided",
            "source": "market_best_bid_offer", "quoted_at": stamp(before_start),
            "bid": .68, "ask": .70, "bid_shares": 10, "ask_shares": 15,
        }, before_start)
        self.journal.record_observation(game, closing)
        self.journal.record_market_grade(game, {"market_id": "winner", "sides": {
            "home": {"grade": "WIN", "payout": 1}, "away": {"grade": "LOSS", "payout": 0},
        }})
        write_json(self.state / "working" / "slate.json", {"games": [game]})

        publish(self.state, self.site)

        index = read_json(self.site / "data/results.json")
        cohort, = index["after_cost"]["NBA"]["groups"]
        self.assertEqual((cohort["family"], cohort["quote_only"]["cost"], cohort["quote_only"]["settled"]),
                         ("moneyline", .55, 1))
        self.assertEqual(cohort["slippage"][0]["quote_only"]["cost"], .56)
        self.assertEqual(cohort["midpoint_movement"]["mean"], .19)
        self.assertEqual(cohort["closing_bid"]["quote_only"]["mean"], .11)
        self.assertEqual(index["observations"]["NBA"]["windows"]["5"]["with_book"], 1)
        self.assertEqual(index["paper_execution"], {})
        published, = read_json(self.site / "data/slate.json")["games"]
        home, away = published["markets"][0]["sides"]
        self.assertEqual((home["execution"]["break_even"], home["execution"]["paper_selected"]), (.55, True))
        self.assertFalse(away["execution"]["paper_selected"])

    def test_public_reset_uses_versions_within_the_same_slate_and_receipt(self):
        legacy = self.freeze_game("legacy-game", .62, {"home": 90, "away": 100},
                                  markets=(self.moneyline, self.prop), official=False)
        mixed = official_game({
            **legacy, "id": "official-game", "markets": [self.moneyline, self.prop],
        })
        mixed["markets"].append({**self.prop, "id": "legacy-market"})
        self.journal.save_candidate(mixed, mixed, self.start - timedelta(minutes=18))
        self.journal.freeze(mixed, self.start)
        self.journal.record("grades", mixed, {"verified_final": True, "actual": {"home": 100, "away": 90}})
        self.journal.record_market_grade(mixed, {"market_id": "points", "sides": {
            "yes": {"grade": "WIN", "payout": 1}, "no": {"grade": "LOSS", "payout": 0},
        }})
        self.journal.record_market_grade(mixed, {"market_id": "legacy-market", "sides": {
            "yes": {"grade": "LOSS", "payout": 0}, "no": {"grade": "WIN", "payout": 1},
        }})
        legacy_receipt = self.journal.path("frozen", legacy)
        mixed_receipt = self.journal.path("frozen", mixed)
        original = [path.read_bytes() for path in (legacy_receipt, mixed_receipt)]
        previous_public_file = self.site / "data/results/nba/2026-W48.json"
        write_json(previous_public_file, {"games": [{"id": "legacy-game"}]})

        publish(self.state, self.site)

        index = read_json(self.site / "data/results.json")
        self.assertEqual(index["winner_records"]["NBA"], {"wins": 1, "losses": 0, "pushes": 0})
        records = index["prop_records"]["NBA"]["total"]
        self.assertEqual((records["wins"], records["losses"]), (1, 0))
        archive, = index["archives"]["NBA"]
        self.assertFalse(previous_public_file.exists())
        match, = read_json(self.site / archive["path"])["games"]
        self.assertEqual(match["id"], "official-game")
        self.assertEqual({row["market_id"] for row in match["rows"]}, {"points", "winner"})
        self.assertEqual([path.read_bytes() for path in (legacy_receipt, mixed_receipt)], original)

    def test_qualification_uses_highest_distinct_positive_edge_on_main_market(self):
        home = {"key": "home", "model": .60, "face": .54, "edge": .06, "tier": "STRONG PLAY"}
        away = {**home, "key": "away"}
        market = {"family": "spread", "sides": [home, away]}
        self.assertIsNone(qualified_play_side(market))
        market["sides"][1] = {**away, "face": .55, "edge": .05}
        self.assertEqual(qualified_play_side(market), "home")
        self.assertIsNone(qualified_play_side({**market, "main": False}))


if __name__ == "__main__":
    unittest.main()
