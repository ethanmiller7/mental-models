import unittest

from pipeline.ledger.settlement import grade_market
from pipeline.sources.polymarket import Polymarket, _exact_terms


HOME = {"id": "101", "name": "Tennessee Titans", "abbreviation": "TEN"}
AWAY = {"id": "102", "name": "Washington Commanders", "abbreviation": "WAS"}
START = "2026-12-06T18:00:00Z"
GAME = {"sport": "NFL", "start": START, "home": HOME, "away": AWAY}
YES_NO = [{"key": "yes", "long": True}, {"key": "no", "long": False}]


class MarketResponses:
    def __init__(self, event):
        self.event = event
        self.calls = []

    def get_json(self, url, params=None):
        self.calls.append((url, params))
        if "/v2/leagues/" in url:
            listing = {key: value for key, value in self.event.items() if key not in ("marketGroups", "markets")}
            return {"league": {"slug": "nfl"}, "events": [listing]}
        return {"event": self.event}


def sample_market(identifier, kind, sides, *, line=None, bid="0.48", ask="0.52", description=None):
    return {
        "id": str(identifier),
        "slug": f"fixture-{identifier}",
        "sportsMarketType": kind,
        "line": line,
        "description": description or "Overtime is included if played.",
        "bestBidQuote": {"value": bid, "currency": "USD"},
        "bestAskQuote": {"value": ask, "currency": "USD"},
        "marketSides": [
            {"id": f"{identifier}-{index}", "long": index == 0, "description": label, "team": team}
            for index, (label, team) in enumerate(sides)
        ],
    }


class MarketSelectionTests(unittest.TestCase):
    def test_grouped_event_selects_exact_listed_full_game_lines(self):
        spread = "football_team_full_game_spread"
        event = {
            "id": "299418", "startTime": START, "teams": [AWAY, HOME],
            "marketGroups": [{"id": "game-lines/spread/full-game", "line": -3.5, "marketIds": ["1", "2"]}],
            "markets": [
                sample_market(1, spread, [("-2.50", AWAY), ("+2.50", HOME)], line=-2.5),
                {**sample_market(2, spread, [("-3.50", AWAY), ("+3.50", HOME)], line=-3.5, bid="0.41", ask="0.47"),
                 "minimumTradeQty": 1},
            ],
        }
        responses = MarketResponses(event)
        poly = Polymarket(responses)
        market, = poly.markets_for_game(GAME, poly.fetch_events("NFL"))
        self.assertEqual(responses.calls[-1][1], {"groups": "true"})
        self.assertEqual(market["id"], "2")
        self.assertEqual(market["line"], 3.5)
        self.assertEqual(market["minimum_trade_qty"], 1)
        first, second = market["sides"]
        self.assertEqual((first["key"], second["key"]), ("away", "home"))
        self.assertAlmostEqual(first["face"], .44)
        self.assertAlmostEqual(second["face"], .56)
        self.assertAlmostEqual(second["bid"], .53)
        self.assertAlmostEqual(second["ask"], .59)
        event["marketGroups"][0]["line"] = -4.5
        self.assertEqual(poly.markets_for_game(GAME, [event]), [])
        retained, = poly.markets_for_game(GAME, [event], retain_ids=["2"])
        self.assertEqual((retained["id"], retained["selection"]), ("2", "frozen_exact_contract"))

    def test_props_require_a_two_sided_price_to_compare_multiple_rungs(self):
        event = {"id": "299418", "startTime": START, "teams": [AWAY, HOME], "markets": []}
        for identifier, line, bid, ask in ((1, 200, ".54", ".60"), (2, 225, ".48", ".50"), (3, 250, "0", ".50")):
            market = sample_market(identifier, "football_player_passing_yards", [("Yes", AWAY), ("No", AWAY)],
                                   line=line, bid=bid, ask=ask, description=f"Player records {line} or more passing yards.")
            market["question"] = f"Will Adam Sample record {line}+ passing yards?"
            event["markets"].append(market)
        poly = Polymarket(MarketResponses(event))
        market, = poly.markets_for_game(GAME, [event])
        self.assertEqual((market["id"], market["operator"], market["line"]), ("2", "ge", 225))
        event["markets"][1]["status"] = "MARKET_STATUS_RESOLVED"
        market, = poly.markets_for_game(GAME, [event])
        self.assertEqual(market["id"], "1")


class SettlementTests(unittest.TestCase):
    def test_tie_and_equal_total_follow_different_written_payouts(self):
        final = {**GAME, "verified_final": True, "score": {"home": 21, "away": 21}}
        winner_terms = "If the game ends in a tie, the market will settle to $0.50."
        winner = {"id": "game-winner", "family": "moneyline", **_exact_terms(winner_terms, "moneyline"),
                  "sides": [{"key": "home", "long": True}, {"key": "away", "long": False}]}
        total_terms = "This market will settle to Yes if the teams combine for over 42 points."
        total = {"id": "game-total", "family": "total", "line": 42, **_exact_terms(total_terms, "total"),
                 "sides": [{"key": "over", "long": True}, {"key": "under", "long": False}]}
        grades = grade_market(final, winner, allow_verified_box=True)["sides"]
        self.assertEqual(grades["home"], {"grade": "PUSH", "payout": .5})
        grades = grade_market(final, total, allow_verified_box=True)["sides"]
        self.assertEqual((grades["over"]["grade"], grades["under"]["grade"]), ("LOSS", "WIN"))

    def test_protected_first_half_shortfall_uses_exchange_payout(self):
        player = {"id": "123", "name": "Adam Sample", "team_id": AWAY["id"],
                  "participated": True, "first_half_only": True, "stats": {"passing_yards": 125}}
        game = {**GAME, "verified_final": True, "players": [player]}
        market = {"id": "prop", "family": "passing_yards", "player_team": "away", "protected": True,
                  "player_name": "Adam Sample", "operator": "ge", "line": 200, "sides": YES_NO}
        self.assertIsNone(grade_market(game, market, allow_verified_box=True))
        official = grade_market(game, market, .31)
        self.assertEqual(official["reason"], "protected_first_half")
        self.assertEqual(official["sides"]["no"], {"grade": "VOID", "payout": .69})

    def test_nba_first_game_book_is_required_for_local_grading(self):
        player = {"id": "123", "name": "Adam Sample", "team_id": AWAY["id"],
                  "participated": True, "stats": {"points": 20}}
        game = {**GAME, "sport": "NBA", "verified_final": True, "players": [player]}
        market = {"id": "prop", "family": "points", "player_team": "away",
                  "player_name": "Adam Sample", "operator": "ge", "line": 20, "sides": YES_NO}
        self.assertIsNone(grade_market(game, market, allow_verified_box=True))
        game.update(nba_first_gamebook_verified=True, players_from_first_gamebook=True)
        self.assertEqual(grade_market(game, market, allow_verified_box=True)["sides"]["yes"]["grade"], "WIN")

    def test_first_touchdown_uses_credited_scorer_and_chronology(self):
        away = {"id": "123", "name": "Adam Example", "team_id": AWAY["id"], "participated": True}
        home = {"id": "456", "name": "Bob Example", "team_id": HOME["id"], "participated": True}
        first = {"period": {"number": 1}, "clock": {"value": 60}, "awayScore": 7, "homeScore": 0,
                 "type": {"text": "Passing Touchdown"}, "team": {"id": AWAY["id"]},
                 "text": "Adam Example 6 Yd pass from Joe Quarterback (Kick)"}
        second = {"period": {"number": 2}, "clock": {"value": 600}, "awayScore": 7, "homeScore": 7,
                  "type": {"text": "Rushing Touchdown"}, "team": {"id": HOME["id"]},
                  "text": "Bob Example 8 Yd Rush (Kick)"}
        game = {**GAME, "verified_final": True, "score": {"home": 7, "away": 7},
                "players": [away, home], "scoring_plays": [second, first]}
        market = {"id": "prop", "family": "first_td", "player_team": "away",
                  "player_name": "Adam Example", "operator": "yes", "sides": YES_NO}
        grade = grade_market(game, market, allow_verified_box=True)
        self.assertEqual((grade["actual"], grade["sides"]["yes"]["grade"]), ("Adam Example", "WIN"))
        game["scoring_plays"] = [second]
        self.assertIsNone(grade_market(game, market, allow_verified_box=True))
