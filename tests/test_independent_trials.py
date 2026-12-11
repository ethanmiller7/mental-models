from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from pipeline.common import instant, read_json
from pipeline.ledger.independent_trials import independent_trial_scorecard, trial_receipt
from pipeline.stages import Pipeline


class IndependentTrialTest(unittest.TestCase):
    capture = "2026-12-11T22:30:00Z"
    start = "2026-12-11T23:00:00Z"
    cutoff = "2026-12-11T22:45:00Z"
    ready = "2026-12-11T22:33:00Z"

    def game(self, *, two_props=False):
        markets = [{"id": "line", "family": "moneyline", "category": "game_lines", "main": True,
                    "quoted_at": self.capture, "quote": {"status": "two_sided"},
                    "sides": [{"key": "away", "model": .32, "face": .40},
                              {"key": "home", "model": .68, "face": .60}]}]
        estimates = {"line": {"home": .75, "away": .25}}
        if two_props:
            for key in ("prop1", "prop2"):
                markets.append({**markets[0], "id": key, "category": "player_props", "family": "points",
                                "sides": [{"key": "yes", "model": .55, "face": .50, "long": True},
                                          {"key": "no", "model": .45, "face": .50, "long": False}]})
                estimates[key] = {"yes": .70, "no": .30}
        game = {"id": "1", "sport": "NBA", "start": self.start, "markets": markets,
                "status": "upcoming", "away": {"id": "A"}, "home": {"id": "H"},
                "projection": {"away_win": .32, "home_win": .68},
                "independent_trial": trial_receipt(markets, estimates, instant(self.capture), instant(self.ready))}
        return {"game": game, "game_id": "1", "sport": "NBA", "scheduled_start": self.start,
                "captured_at": self.capture, "cutoff": self.cutoff, "status": "FROZEN"}

    def grades(self, *, props=False):
        at = "2026-12-12T01:47:00Z"
        win, loss = {"grade": "WIN", "payout": 1}, {"grade": "LOSS", "payout": 0}
        line = {"market_id": "line", "source": "verified_final_score", "sides": {"home": win, "away": loss}}
        grades = {"verified_final": True, "recorded_at": at, "actual": {"away": 100, "home": 111},
                  "markets": {"line": line}}
        if props:
            for key in ("prop1", "prop2"):
                grades["markets"][key] = {"market_id": key, "source": "verified_game_end_stats", "recorded_at": at,
                                           "sides": {"yes": win, "no": loss}}
        return grades

    def final(self):
        return {"id": "1", "sport": "NBA", "start": self.start, "away": {"id": "A"}, "home": {"id": "H"},
                "score": {"away": 100, "home": 111}}

    def test_one_game_can_have_multiple_props_but_contributes_one_to_its_gate(self):
        rows = independent_trial_scorecard([(self.game(two_props=True), self.grades(props=True), self.final())])
        line, props = rows
        self.assertEqual((line["family"], line["settled_games"]), ("moneyline", 1))
        self.assertEqual((props["family"], props["gate_games"], props["settled_contracts"]), ("points", 1, 2))
        self.assertAlmostEqual(props["metrics"]["candidate"]["brier"], .09)
        self.assertEqual(props["large_gaps"]["settled_games"], 1)

    def test_late_wrong_fixture_or_stale_quotes_are_excluded(self):
        for field, value in (("ready_at", "2026-12-11T22:46:00Z"), ("captured_at", "2026-12-11T22:31:00Z")):
            frozen = self.game()
            frozen["game"]["independent_trial"][field] = value
            self.assertEqual(independent_trial_scorecard([(frozen, self.grades(), self.final())]), [])
        frozen = self.game()
        frozen["game"]["markets"][0]["quoted_at"] = "2026-12-11T22:00:00Z"
        self.assertEqual(independent_trial_scorecard([(frozen, self.grades(), self.final())]), [])
        frozen = self.game()
        frozen["game"]["start"] = "2026-12-11T23:05:00Z"
        self.assertEqual(independent_trial_scorecard([(frozen, self.grades(), self.final())]), [])

    def test_only_confirmed_binary_outcomes_are_counted(self):
        frozen = self.game(two_props=True)
        grades = self.grades(props=True)
        grades["verified_final"] = False
        grades["markets"].pop("prop1")
        grades["markets"]["prop2"]["sides"] = {"yes": {"grade": "SPLIT", "payout": .5},
                                                  "no": {"grade": "SPLIT", "payout": .5}}
        line, props = independent_trial_scorecard([(frozen, grades, self.final())])
        self.assertEqual((line["settled_games"], line["excluded_contracts"]), (0, 1))
        self.assertEqual((props["settled_games"], props["pending_contracts"], props["excluded_contracts"]), (0, 1, 1))

    def test_requires_matching_ordered_team_ids_and_final_score(self):
        frozen, grades = self.game(), self.grades()
        row, = independent_trial_scorecard([(frozen, grades, None)])
        self.assertEqual(row["pending_contracts"], 1)
        final = {**self.final(), "home": {"id": "B"}}
        row, = independent_trial_scorecard([(frozen, grades, final)])
        self.assertEqual(row["excluded_contracts"], 1)

    def test_pregame_capture_uses_nba_boxes_and_keeps_live_probabilities(self):
        game = self.game(two_props=True)["game"]
        del game["independent_trial"]
        captured, cutoff, ready = map(instant, (self.capture, self.cutoff, self.ready))
        markets = game["markets"]
        with TemporaryDirectory() as scratch, patch("pipeline.stages.prepare_official_score_blend"), patch(
            "pipeline.stages.candidate_score_probabilities", return_value={"line": {"home": .71}}
        ), patch("pipeline.stages.candidate_prop_probabilities", return_value={"prop1": {"yes": .58}}) as prop:
            pipeline = Pipeline(Path(scratch), sports=object(), markets=object(), clock=lambda: ready)
            inputs = {"simulation": {"weights": [1]}}
            history = [{"players": ["verified NBA box"]}]
            pipeline._capture_independent_trials([(game, game, markets, {}, captured, cutoff, game, inputs, "NBA")],
                                                 {"NBA": (history, captured, None)}, {"NBA": [(game, captured)]},
                                                 {"NBA": history})
            prop.assert_called_once_with(game, markets, history, {}, captured, inputs["simulation"])
            saved = read_json(pipeline.journal.working("candidates", game))
            self.assertEqual(saved["game"]["projection"]["home_win"], .68)
            self.assertEqual(saved["game"]["independent_trial"]["markets"]["prop1"]["probability"], .58)
