import unittest
from datetime import datetime, timedelta, timezone

from pipeline.common import stamp
from pipeline.ledger.prop_calibration import price_prop
from pipeline.models.prop_ensemble import SETTLEMENT_BASIS, forecast_prop_ensemble, prop_ensemble_scorecard
from pipeline.models.props import project_props


class PropEnsembleTests(unittest.TestCase):
    start = datetime(2026, 12, 5, 22, tzinfo=timezone.utc)
    captured = start - timedelta(minutes=25)

    def setUp(self):
        self.game = {"id": "game", "sport": "NBA", "start": stamp(self.start),
                     "away": {"id": "a"}, "home": {"id": "h"}}
        players = [{"id": str(i), "team_id": "a", "name": f"Player {i}", "participated": True,
                    "starter": i < 5, "position": "G", "stats": {"minutes": 35 if i < 5 else 18,
                    "points": 22, "rebounds": 5, "assists": 6}} for i in range(9)]
        self.history = [{"id": str(day), "sport": "NBA", "start": stamp(self.start - timedelta(days=day)),
                         "status": "final", "players": players} for day in range(1, 10)]
        self.draws = {"away": [86, 135, 92, 144], "home": [102, 140, 110, 148],
                      "pace_factor": [.8, 1.2, .85, 1.25], "weights": [.80, .08, .08, .04]}
        self.coverage = {"injury_coverage": {"state": "official", "source": "verified-availability"}}

    def market(self, face, *, identifier="p", line=32):
        return {"id": identifier, "category": "player_props", "player_id": "1", "player_name": "Player 1",
                "player_team": "away", "family": "pra", "line": line, "operator": "ge",
                "rules": "Player must participate or settle to the last fair market price.",
                "no_participation_rule": "fair_market", "quoted_at": stamp(self.captured - timedelta(seconds=20)),
                "quote_source": "event_best_bid_offer",
                "quote": {"status": "two_sided", "bid": face - .01, "ask": face + .01},
                "sides": [{"id": identifier + "yes", "key": "yes", "long": True, "face": face,
                           "ask": face + .01, "tradable": True},
                          {"id": identifier + "no", "key": "no", "long": False, "face": 1 - face,
                           "ask": 1 - (face - .01), "tradable": True}]}

    def run_trial(self, markets, conditions, draws=None, live=False):
        draws = draws or self.draws
        base = project_props(self.game, markets, self.history, conditions, draws, as_of=self.captured)
        shown = []
        for market in markets:
            projection = base[market["id"]]
            probabilities, _ = price_prop(market, projection, {}, self.game["sport"])
            sides = [{**side, "forecasts": probabilities[side["key"]], "model": side["face"] if live else None}
                     for side in market["sides"]]
            shown.append({**market, "sides": sides, "prop_projection": projection})
        return forecast_prop_ensemble(self.game, markets, conditions, self.history, self.captured, draws, shown), shown

    def test_members_are_quote_blind_and_skip_the_nonaligned_live_payout(self):
        conditions = {**self.coverage, "injuries": [{"id": "1", "team_id": "a", "name": "Player 1",
                      "play_probability": .7, "status": "Questionable", "source": "verified-availability",
                      "observed_at": stamp(self.captured - timedelta(minutes=2))}]}
        a, shown_a = self.run_trial([self.market(.42)], conditions)
        b, shown_b = self.run_trial([self.market(.62)], conditions,
                                    {**self.draws, "weights": [.04, .08, .08, .80]}, live=True)
        first, second = a["markets"]["p"], b["markets"]["p"]
        self.assertEqual(a["settlement_basis"], SETTLEMENT_BASIS)
        self.assertEqual(first["challenger"], second["challenger"])
        self.assertEqual(first["independent"], second["independent"])
        self.assertEqual(first["opportunity"], second["opportunity"])
        self.assertNotEqual(shown_a[0]["sides"][0]["forecasts"]["prop_estimate"],
                            shown_b[0]["sides"][0]["forecasts"]["prop_estimate"])
        self.assertIsNone(first["live"])
        self.assertEqual(second["live"], .62)
        self.assertIsNone(second["live_comparable"])
        self.assertIsNone(second["paper_selection"])

    def test_gross_returns_use_exact_short_side_ask_and_unique_games(self):
        markets = [self.market(.51, line=100), self.market(.51, identifier="next", line=99)]
        trial, shown = self.run_trial(markets, self.coverage)
        self.assertEqual(trial["markets"]["p"]["paper_selection"]["side"], "no")
        self.assertEqual(trial["markets"]["p"]["paper_selection"]["entry_price"], .50)
        receipt = {"status": "FROZEN", "captured_at": stamp(self.captured),
                   "game": {**self.game, "markets": shown, "prop_ensemble": trial}}
        rows = []
        for market in shown:
            for side in market["sides"]:
                short = side["key"] == "no"
                rows.append({"id": f"game:{market['id']}:{side['key']}", "market_id": market["id"],
                             "face": side["face"], "entry_price": side["ask"], "model": side["model"],
                             "primary": not short, "family": "pra", "grade": "WIN" if short else "LOSS",
                             "payout": int(short), "settled_at": stamp(self.start + timedelta(hours=2))})
        [summary] = prop_ensemble_scorecard([(receipt, rows)])
        self.assertEqual(summary["games"], 1)
        self.assertEqual(summary["settled_markets"], 2)
        self.assertEqual(summary["versus"]["live"]["games"], 0)
        self.assertEqual(summary["gross_paper"], {"min_gap": .05, "games": 1, "decisive_contracts": 2,
                                                  "stake": 1.0, "payout": 2, "roi": 1.0})
        rows[1]["entry_price"] = .49
        rows[3].update(grade="VOID", payout=.50)
        [ungraded_picks] = prop_ensemble_scorecard([(receipt, rows)])
        self.assertEqual(ungraded_picks["gross_paper"]["decisive_contracts"], 0)

    def test_paper_requires_availability_and_compatible_exact_terms(self):
        market = self.market(.51, line=100)
        report, shown = self.run_trial([market], {})
        self.assertIn("p", report["markets"])
        self.assertIsNone(report["markets"]["p"]["paper_selection"])
        shown[0]["line"] -= 1
        mismatched = forecast_prop_ensemble(self.game, [market], self.coverage, self.history,
                                            self.captured, self.draws, shown)
        self.assertEqual(mismatched["markets"], {})
        report, _ = self.run_trial([{**market, "protected": True}], self.coverage)
        self.assertEqual(report["markets"], {})
        late = forecast_prop_ensemble(self.game, [market], self.coverage, self.history,
                                      self.start, self.draws, shown)
        self.assertIsNone(late)

    def test_nfl_member_requires_matched_team_volume_history(self):
        self.game["sport"] = "NFL"
        players = [{"id": str(i), "team_id": "a", "name": f"Player {i}", "participated": True,
                    "position": "WR", "stats": {"targets": 6, "receptions": 4, "receiving_yards": 43}}
                   for i in range(5)]
        self.history = [{**game, "sport": "NFL", "players": players,
                         "away": {"id": "a", "stats": {"pass_attempts": 35, "rushing_attempts": 24}},
                         "home": {"id": "other"}}
                        for game in self.history]
        market = {**self.market(.44, line=4), "family": "receptions", "no_participation_rule": None,
                  "rules": "Settle to Yes for 4 or more receptions. All other results settle to No."}
        draws = {"away": [17, 31], "home": [17, 20], "weights": [.50, .50]}
        trial, _ = self.run_trial([market], self.coverage, draws, live=True)
        row = trial["markets"]["p"]
        self.assertEqual(row["family"], "receptions")
        self.assertEqual(row["live_comparable"], .44)
        self.assertGreater(row["played_draws"], 0)
        for historic in self.history:
            historic["away"]["stats"] = {}
        unavailable, _ = self.run_trial([market], self.coverage, draws)
        self.assertEqual(unavailable["markets"], {})
