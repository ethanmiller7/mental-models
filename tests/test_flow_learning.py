from copy import deepcopy
from datetime import UTC, datetime, timedelta
import unittest

from pipeline.common import stamp
from pipeline.ledger.flow_learning import VERSION, MIN_TRAINING_GAMES, MIN_TEST_GAMES, archived_flow_entry, flow_forecast, flow_learning


class FlowLearningTest(unittest.TestCase):
    origin = datetime(2026, 11, 1, 18, tzinfo=UTC)

    def entry(self, game_number, *, fit=None, prop=False, two_markets=False, revision="official-v1", delay=0):
        identifier = str(game_number)
        start = self.origin + timedelta(days=game_number)
        captured = start - timedelta(minutes=20)
        final_at = start + timedelta(hours=3, days=delay)
        primary, opposite = ("yes", "no") if prop else ("home", "away")
        category, family = ("player_props", "points") if prop else ("game_lines", "moneyline")
        win = game_number % 2 == 0
        game = {"id": identifier, "start": stamp(start), "sport": "NBA", "home": {"id": "home-team"},
                "away": {"id": "away-team"}, "markets": []}
        score = {"away": 99 if win else 100, "home": 100 if win else 99}
        final = {**game, "status": "final", "score": score, "observed_at": stamp(final_at)}
        grades = {"sport": "NBA", "game_id": identifier, "actual": score, "verified_final": True, "markets": {}}
        previous = captured - timedelta(minutes=10)
        old_quotes, new_quotes = {}, {}
        for contract in ("main", "other") if two_markets else ("main",):
            market = {"id": contract, "slug": f"slug-{contract}", "category": category, "family": family, "main": True,
                      "model_revision": revision, "line": 22 if prop else None, "quoted_at": stamp(captured),
                      "quote": {"status": "two_sided"},
                      "sides": [{"key": primary, "long": False, "model": .52, "face": .50},
                                {"key": opposite, "long": True, "model": .48, "face": .50}]}
            game["markets"].append(market)
            fields = {"market_id": contract, "slug": market["slug"], "family": family, "line": market["line"],
                      "sides": {"long": opposite, "short": primary}, "state": "MARKET_STATE_OPEN"}
            old_bid = .58 if win else .38
            old_quotes[contract] = {**fields, "bid": old_bid, "ask": old_bid + .04, "quoted_at": stamp(previous),
                                    "quote_source": "event_best_bid_offer"}
            new_quotes[contract] = {**fields, "bid": .48, "ask": .52, "quoted_at": stamp(captured),
                                    "quote_source": "event_best_bid_offer"}
            grades["markets"][contract] = {"market_id": contract, "recorded_at": stamp(final_at),
                                           "source": "verified_game_end_stats" if prop else "verified_final_score",
                                           "sides": {primary: {"grade": "WIN" if win else "LOSS", "payout": int(win)},
                                                     opposite: {"grade": "LOSS" if win else "WIN", "payout": int(not win)}}}
        common = {"version": 1, "kind": "event", "game_id": identifier, "sport": "NBA", "scheduled_start": stamp(start)}
        quotes = [{**common, "observed_at": stamp(previous), "markets": old_quotes},
                  {**common, "observed_at": stamp(captured), "markets": new_quotes}]
        game["flow_candidate"] = flow_forecast(game, quotes, fit, captured)
        frozen = {"game_id": identifier, "sport": "NBA", "scheduled_start": stamp(start), "captured_at": stamp(captured),
                  "cutoff": stamp(start - timedelta(minutes=15)), "status": "FROZEN", "game": game}
        return (frozen, grades, final), quotes, captured

    def group(self, records):
        return flow_learning(records)["sports"]["NBA"]["groups"][0]

    def test_untrained_candidates_train_on_verified_outcomes_and_cap_adjustments(self):
        training = [self.entry(index)[0] for index in range(MIN_TRAINING_GAMES)]
        report = flow_learning(training)
        group = report["sports"]["NBA"]["groups"][0]
        self.assertEqual(group["training_games"], MIN_TRAINING_GAMES)
        self.assertGreater(group["latest_fit"]["weights"]["move"], 0)
        self.assertEqual(group["prospective"]["settled_games"], 0)
        self.assertEqual(training[0][0]["game"]["flow_candidate"]["markets"]["main"]["candidate"], .52)
        prospective = [self.entry(index, fit=report)[0]
                       for index in range(MIN_TRAINING_GAMES, MIN_TRAINING_GAMES + MIN_TEST_GAMES)]
        candidate = prospective[0][0]["game"]["flow_candidate"]["markets"]["main"]
        self.assertAlmostEqual(candidate["candidate"] - candidate["live"], .03)
        retrained = self.group(training + prospective)
        self.assertEqual(retrained["gate_games"], MIN_TEST_GAMES)
        self.assertEqual(retrained["prospective"]["settled_games"], MIN_TEST_GAMES)
        self.assertEqual(retrained["status"], "eligible_for_review")
        self.assertLess(retrained["prospective"]["metrics"]["candidate"]["brier"],
                        retrained["prospective"]["metrics"]["live"]["brier"])
        self.assertLess(retrained["prospective"]["metrics"]["candidate"]["log_loss"],
                        retrained["prospective"]["metrics"]["polymarket"]["log_loss"])

    def test_same_contract_same_fixture_evidence_must_exist_before_capture(self):
        (frozen, _, _), quotes, captured = self.entry(0)
        game = frozen["game"]
        prior, now = quotes
        late = {**now, "observed_at": (captured + timedelta(seconds=1)).isoformat()}
        wrong_fixture = {**now, "scheduled_start": stamp(captured + timedelta(minutes=25))}
        wrong_market = deepcopy(now)
        wrong_market["markets"]["main"]["slug"] = "new-contract"
        for observations in ([prior, late], [prior, wrong_fixture], [prior, wrong_market]):
            self.assertIsNone(flow_forecast(game, observations, {}, captured))
        untrained = flow_forecast(game, quotes, {}, captured)
        self.assertEqual(untrained["markets"]["main"]["signals"]["move"]["value"], 1.)
        exact_book = {**now, "kind": "book", "book": {
            "main": {**now["markets"]["main"], "bid_shares": 20, "ask_shares": 80,
                     "quote_source": "market_best_bid_offer"}}}
        sizes_only = flow_forecast(game, [exact_book], {}, captured)
        self.assertEqual(sizes_only["markets"]["main"]["signals"]["size"]["value"], .6)
        self.assertNotIn("move", sizes_only["markets"]["main"]["signals"])

    def test_counts_unique_games_and_requires_verified_grade_outcome(self):
        records = [self.entry(index, prop=True, two_markets=True)[0] for index in range(MIN_TRAINING_GAMES)]
        self.assertEqual(self.group(records + [records[0]])["training_games"], MIN_TRAINING_GAMES)
        self.assertEqual(self.group(records + [records[0]])["candidate_games"], MIN_TRAINING_GAMES)
        bad_game = deepcopy(records[0])
        bad_game[2]["away"] = {"id": "different-team"}
        report = self.group([bad_game] + records[1:])
        self.assertEqual(report["matched_games"], MIN_TRAINING_GAMES - 1)
        self.assertIsNone(report["latest_fit"])
        (frozen, grades, final), _, _ = self.entry(1)
        grades["actual"] = final["score"] = {"away": 10, "home": 120}
        self.assertEqual(self.group([(frozen, grades, final)])["matched_games"], 0)

    def test_refuses_future_fits_changed_model_revision_and_incomplete_outcomes(self):
        training = [self.entry(index, delay=30)[0] for index in range(MIN_TRAINING_GAMES)]
        fit = flow_learning(training)
        (frozen, grades, final), _, captured = self.entry(MIN_TRAINING_GAMES, fit=fit)
        self.assertIsNone(frozen["game"]["flow_candidate"]["markets"]["main"]["fit"])
        current = flow_learning(training, observed=captured)["sports"]["NBA"]
        self.assertEqual(current["matched_games"], 0)
        newest = self.entry(MIN_TRAINING_GAMES + 31, fit=fit, revision="official-v2")[0]
        self.assertIsNone(newest[0]["game"]["flow_candidate"]["markets"]["main"]["fit"])
        for key, value in (("quote", {"status": "one_sided"}), ("slug", "changed"), ("model_revision", "next"), ("line", 2.5)):
            altered = deepcopy(frozen)
            altered["game"]["markets"][0][key] = value
            replay = flow_learning([(altered, grades, final)])["sports"]["NBA"]
            self.assertEqual(replay["candidate_games"], 0)

    def test_archived_matches_seed_training_without_counting_as_live_receipts(self):
        archived = []
        for index in range(MIN_TRAINING_GAMES):
            (frozen, grades, final), quotes, _ = self.entry(index)
            self.assertIsNone(archived_flow_entry(frozen, grades, final, quotes))
            frozen["game"].pop("flow_candidate")
            archived.append(archived_flow_entry(frozen, grades, final, quotes))
            self.assertNotIn("flow_candidate", frozen["game"])
            frozen["game"]["flow_receipt_version"] = VERSION
            self.assertIsNone(archived_flow_entry(frozen, grades, final, quotes))
        seeded = flow_learning([], training_entries=archived)
        s = seeded["sports"]["NBA"]
        group, = s["groups"]
        self.assertEqual(s["candidate_games"], 0)
        self.assertEqual(s["matched_games"], 0)
        self.assertEqual(group["gate_games"], 0)
        self.assertEqual(group["archive_training_games"], MIN_TRAINING_GAMES)
        self.assertIsNotNone(group["latest_fit"])
        prospective = self.entry(MIN_TRAINING_GAMES, fit=seeded)[0]
        shared = flow_learning([archived[0], prospective], training_entries=[*archived, prospective])["sports"]["NBA"]
        shared_group, = shared["groups"]
        self.assertEqual(shared["evaluated_games"], 1)
        self.assertEqual(shared_group["archive_training_games"], MIN_TRAINING_GAMES - 1)
        self.assertEqual(shared_group["training_games"], MIN_TRAINING_GAMES + 1)
        self.assertEqual(flow_learning([], training_entries=[prospective])["sports"]["NBA"]["groups"], [])


if __name__ == "__main__":
    unittest.main()
