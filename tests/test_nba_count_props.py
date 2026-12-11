from copy import deepcopy
from datetime import datetime, timedelta, timezone
import unittest

from pipeline.models.nba_count_props import REVISION
from pipeline.models.official_props import VERSION, blend_official_props
from pipeline.models.props import project_props


class NBACountPropTests(unittest.TestCase):
    def setUp(self):
        scheduled = datetime(2026, 12, 12, 1, tzinfo=timezone.utc)
        self.captured = scheduled - timedelta(minutes=20)
        self.game = {"id": "fixture", "sport": "NBA", "start": scheduled.isoformat(),
                     "away": {"id": "away"}, "home": {"id": "home"}}
        self.history = []
        for index in range(20):
            self.history.append({
                "id": f"prior-{index}", "sport": "NBA", "status": "final",
                "start": (scheduled - timedelta(days=index + 1)).isoformat(),
                "away": {"id": "away", "stats": {"field_goals_attempted": 90 + index % 4, "field_goals_made": 43,
                                                  "threes_attempted": 37 + index % 3}},
                "home": {"id": "home", "stats": {"field_goals_attempted": 85 + index % 6, "field_goals_made": 39,
                                                  "threes_attempted": 39 + index % 5}},
                "score": {"home": 111, "away": 103},
                "players": [{"id": "9", "name": "Example Player", "team_id": "home", "participated": True,
                             "stats": {"minutes": 25 + (index % 5), "rebounds": 5 + (index % 6),
                                       "threes": index % 4, "assists": index % 5}}],
            })
        self.draws = {"away": [104, 107, 108, 110], "home": [110, 112, 105, 115]}

    def market(self, family, line, *, face=.20, fair=False, protected=False):
        return {"id": family, "family": family, "category": "player_props", "line": line, "operator": "ge",
                "player_id": "9", "player_name": "Example Player", "player_team": "home",
                "no_participation_rule": "fair_market" if fair else None, "protected": protected,
                "sides": [{"key": "yes", "face": face, "long": True},
                          {"key": "no", "face": 1 - face, "long": False}]}

    def forecast(self, markets, history=None, draws=None):
        history = self.history if history is None else history
        draws = self.draws if draws is None else draws
        projected = project_props(self.game, markets, history, {}, draws, as_of=self.captured)
        return blend_official_props(self.game, markets, history, projected, self.captured)

    def test_official_path_changes_only_supported_markets_with_complementary_sides(self):
        markets = [self.market("rebounds", 8), self.market("threes", 2), self.market("assists", 3)]
        fewer_inputs = deepcopy(self.history)
        for game in fewer_inputs:
            game["home"].pop("stats")
            game["away"].pop("stats")
        baseline, fresh = self.forecast(markets, fewer_inputs), self.forecast(markets)
        self.assertEqual(fresh["assists"], baseline["assists"])
        for family in ("rebounds", "threes"):
            result = fresh[family]
            self.assertEqual(result["official_version"], VERSION)
            self.assertEqual(result["official_revision"], REVISION)
            self.assertNotIn("official_revision", baseline[family])
            self.assertNotEqual(result["official_sides"], baseline[family]["official_sides"])
            self.assertEqual(result["official_members"]["team_opportunities"], .5)
            self.assertAlmostEqual(sum(result["official_members"].values()), 1.)
            self.assertAlmostEqual(sum(result["official_sides"].values()), 1.)

    def test_short_history_and_protected_rules_keep_original_official_model(self):
        market = self.market("rebounds", 8)
        self.assertNotIn("official_revision", self.forecast([market], self.history[:13])["rebounds"])
        self.assertNotIn("official_revision", self.forecast([{**market, "protected": True}])["rebounds"])
        self.assertNotIn("official_revision", self.forecast([{**market, "regulation_only": True}])["rebounds"])

    def test_market_prices_only_enter_explicit_fair_payout_on_a_dnp_draw(self):
        a, b = self.market("threes", 2, face=.20), self.market("threes", 2, face=.80)
        first, second = self.forecast([a])["threes"], self.forecast([b])["threes"]
        self.assertEqual(first["official_sides"], second["official_sides"])
        dnp = {**self.draws, "participation": {"9": [0., 1., 0., 1.]}}
        payouts = [self.forecast([{**market, "no_participation_rule": "fair_market"}], draws=dnp)["threes"]
                   for market in (a, b)]
        self.assertTrue(all(row["official_revision"] == REVISION for row in payouts))
        self.assertAlmostEqual(payouts[1]["official_sides"]["yes"] - payouts[0]["official_sides"]["yes"], .30)
