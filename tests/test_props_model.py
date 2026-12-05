from datetime import datetime, timedelta, timezone
from random import Random
import unittest

from pipeline.models.props import _cap_scoring, _history, _player_model, _rotation_minutes, project_props


class PropModelTests(unittest.TestCase):
    start = datetime(2026, 12, 4, 22, tzinfo=timezone.utc)

    def test_prop_history_uses_finalizable_point_in_time_rows_only(self):
        game = {"start": self.start.isoformat()}
        player = {"name": "Example Player", "id": "1", "team_id": "x", "participated": True,
                  "stats": {"points": 30, "minutes": 35}}
        history = [
            {**player, "game_id": "accepted", "start": (self.start - timedelta(days=1)).isoformat()},
            {"id": "accepted", "start": (self.start - timedelta(days=1)).isoformat(), "players": [player]},
            {**player, "game_id": "too_recent", "start": (self.start - timedelta(hours=1)).isoformat()},
            {**player, "game_id": "unpublished", "start": (self.start - timedelta(days=2)).isoformat(),
             "observed_at": (self.start - timedelta(minutes=5)).isoformat()},
        ]
        grouped, _, _ = _history(game, history, "NBA", self.start - timedelta(minutes=15))
        self.assertEqual(len(grouped["exampleplayer"]), 1)

    def test_recent_prop_history_keeps_confirmed_zero_dnp_and_unknown_separate(self):
        game = {"sport": "NBA", "start": self.start.isoformat(),
                "home": {"id": "home"}, "away": {"id": "away"}}
        market = {"id": "example-prop", "category": "player_props", "family": "points", "operator": "ge",
                  "line": 25, "player_name": "Player Name", "player_id": "123"}
        player = {"id": "123", "name": "Player Name", "team_id": "away"}
        history = []
        for index, (participated, stats) in enumerate(((True, {"points": 25}), (False, {}), (True, {"points": 0}),
                                                       (None, {"points": 0}), (True, {}))):
            played = self.start - timedelta(days=index + 1)
            history.append({"id": str(index), "start": played.isoformat(),
                            "away": {"id": "away"}, "home": {"id": "home", "abbr": "OTH"},
                            "players": [{**player, "participated": participated, "stats": stats}]})
        history.append({**history[0], "start": (self.start - timedelta(hours=1)).isoformat(), "id": "fresh"})
        history.insert(0, {**history[0], "players": [{**player, "participated": False, "stats": {}}]})
        data = project_props(game, [market], history, {}, as_of=self.start - timedelta(minutes=15))["example-prop"]
        self.assertEqual([(row["value"], row["status"], row["hit"]) for row in data["history"]],
                         [(25, "played", True), (None, "dnp", None), (0, "played", False),
                          (None, "unavailable", None), (None, "unavailable", None)])
        self.assertEqual(data["history"][0]["opponent"], "OTH")

    def test_recent_props_count_combos_only_when_all_components_are_known(self):
        game = {"sport": "NBA", "start": self.start.isoformat()}
        market = {"id": "pra", "category": "player_props", "family": "pra", "operator": "gt",
                  "line": 30, "player_name": "Example Player"}
        history = [{"game_id": str(index), "start": (self.start - timedelta(days=index + 1)).isoformat(),
                    "name": "Example Player", "id": "1", "team_id": "a", "participated": True,
                    "stats": {"points": 20, "assists": 5, **({"rebounds": 5} if index else {})}}
                   for index in range(12)]
        rows = project_props(game, [market], history, {})["pra"]["history"]
        self.assertEqual(len(rows), 10)
        self.assertIsNone(rows[0]["value"])
        self.assertEqual((rows[1]["value"], rows[1]["hit"]), (30, False))

    def test_football_recent_history_keeps_binary_events_separate_from_passing_rank(self):
        game = {"sport": "NFL", "start": self.start.isoformat()}
        base = {"category": "player_props", "operator": "yes", "player_name": "Example Player"}
        markets = [{**base, "id": family, "family": family} for family in ("first_td", "most_passing_yards")]
        history = [{"game_id": "1", "start": (self.start - timedelta(days=3)).isoformat(),
                    "name": "Example Player", "id": "1", "stats": {"snaps": 31, "first_td": 0, "passing_yards": 235}}]
        result = project_props(game, markets, history, {})
        first = result["first_td"]["history"][0]
        passing = result["most_passing_yards"]["history"][0]
        self.assertEqual((first["value"], first["hit"]), (0, False))
        self.assertEqual((passing["value"], passing["hit"]), (235, None))

    def test_rotation_preserves_minutes_including_overtime_and_caps_each_player(self):
        minutes = {str(index): value for index, value in enumerate((48, 40, 34, 25, 15, 12, 8, 5))}
        parties = dict.fromkeys(minutes, "home")
        _rotation_minutes(minutes, parties, {"home": True, "away": False}, 53)
        self.assertAlmostEqual(sum(minutes.values()), 265)
        self.assertLessEqual(max(minutes.values()), 53)

    def test_shared_nfl_touchdowns_constrain_football_props(self):
        samples = {"a": ({"rushing_tds": 2, "receiving_tds": 0, "return_tds": 0, "other_tds": 0,
                           "passing_tds": 1}, True, False)}
        _cap_scoring(Random(1), samples, {"a": "home"}, {"home": 12}, {"home": 0}, "NFL")
        self.assertEqual(sum(samples["a"][0].values()), 0)

    def test_verified_prop_team_is_used_after_a_trade(self):
        game = {"id": "next", "start": self.start.isoformat()}
        teams = {"away": {"former team"}, "home": {"current team"}}
        player = {"id": "1", "name": "Traded Player", "team_id": "former team",
                  "stats": {"minutes": 32, "points": 24}}
        rows = [(self.start - timedelta(days=age), 1, player) for age in (1, 2)]
        for offered_team, expected in (("home", "home"), ("away", "away"), (None, "away")):
            with self.subTest(offered_team=offered_team):
                market = {"player_name": player["name"], "player_team": offered_team}
                model = _player_model(game, market, rows, teams, {}, "NBA", {})
                self.assertEqual(model["side"], expected)

    def test_available_props_return_distinct_market_weighted_and_independent_views(self):
        game = {"sport": "NBA", "id": "next", "start": self.start.isoformat(),
                "home": {"id": "h"}, "away": {"id": "a"}}
        history = [{"game_id": str(index), "start": (self.start - timedelta(days=index + 1)).isoformat(),
                    "name": "Example Player", "id": "1", "team_id": "a", "participated": True,
                    "stats": {"points": 30, "minutes": 35, "threes": 2}} for index in range(12)]
        markets = [{"id": "p", "category": "player_props", "family": "points", "operator": "ge", "line": 20,
                    "player_name": "Example Player", "sides": [{"key": "yes", "long": True, "face": .5},
                                                               {"key": "no", "long": False, "face": .5}]}]
        draws = {"away": [5] * 200 + [105] * 200, "home": [105] * 400,
                 "weights": [0] * 200 + [1 / 200] * 200}
        result = project_props(game, markets, history, {}, draws, as_of=self.start - timedelta(minutes=15))["p"]
        self.assertGreater(result["sides"]["yes"], result["independent_sides"]["yes"] + .30)
        self.assertAlmostEqual(sum(result["sides"].values()), 1)


if __name__ == "__main__":
    unittest.main()
