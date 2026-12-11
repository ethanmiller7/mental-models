from datetime import datetime, timedelta, timezone
import unittest

import numpy as np

from pipeline.models.joint_score import forecast_game
from pipeline.models.official_scores import (
    _Game, _TeamHistory, _build_rows, _final_rows, _football_margin_mass, fit_score_specialists,
)


class OfficialScoreAdjustmentTests(unittest.TestCase):
    origin = datetime(2026, 9, 1, tzinfo=timezone.utc)

    def make_game(self, identifier, day, clubs, points, *, sport="CBB", pace=68, report_delay=3):
        start = self.origin + timedelta(days=day)
        final = start + timedelta(hours=report_delay)
        side_pace = "drives" if sport in {"CFB", "NFL"} else "possessions"
        return {
            "id": str(identifier), "sport": sport, "status": "final", "neutral": True,
            "start": start.isoformat(), "final_at": final.isoformat(),
            "away": {"id": clubs[0], "stats": {side_pace: pace}},
            "home": {"id": clubs[1], "stats": {side_pace: pace}},
            "score": dict(zip(("away", "home"), points, strict=True)),
        }

    def test_equal_scoring_against_strong_defense_is_more_informative(self):
        history = [self.make_game(f"early-{day}-{opponent}", day, (f"visitor-{day}", opponent), points)
                   for day in range(24) for opponent, points in (("sturdy", (55, 73)), ("leaky", (86, 73)))]
        history += [self.make_game("hard", 26, ("hard-schedule", "sturdy"), (71, 70)),
                    self.make_game("easy", 26, ("easy-schedule", "leaky"), (71, 70))]
        limit = self.origin + timedelta(days=30)
        game = self.make_game("today", 30, ("hard-schedule", "easy-schedule"), (0, 0))
        rows = _final_rows(history, "CBB", limit, set())
        baseline, _ = _build_rows(rows, "CBB", limit)
        adjusted, _ = _build_rows(rows, "CBB", limit, adjusted=True)
        direct, efficiency = baseline.features(game, limit)
        self.assertAlmostEqual(direct[2], direct[4])
        self.assertAlmostEqual(efficiency[4], efficiency[6])
        direct, efficiency = adjusted.features(game, limit)
        self.assertGreater(direct[2], direct[4])
        self.assertGreater(efficiency[4], efficiency[6])

    def test_delayed_final_keeps_its_original_opponent_snapshot(self):
        recorded = self.make_game("visit", 0, ("us", "them"), (60, 80), report_delay=100)
        start = self.origin
        old_result = _Game(recorded, start, start + timedelta(hours=100), (60, 80), 68.)
        other = self.make_game("other", 1, ("somebody", "them"), (60, 100))
        start = self.origin + timedelta(days=1)
        new_result = _Game(other, start, start + timedelta(hours=3), (60, 100), 68.)
        early = _TeamHistory("CBB", adjusted=True)
        late = _TeamHistory("CBB", adjusted=True)
        early.add(old_result)
        early.add(new_result)
        late.add(new_result)
        same_day = self.origin + timedelta(days=2)
        early.advance(same_day)
        late.advance(same_day)
        game = self.make_game("next", 2, ("us", "them"), (0, 0))
        self.assertEqual(early.features(game, same_day), late.features(game, same_day))
        after_report = self.origin + timedelta(hours=101)
        early.advance(after_report)
        # The delayed result saw an untouched opponent rating at the cutoff.
        self.assertAlmostEqual(early.teams["us"][1][1], 60.)
        self.assertAlmostEqual(early.teams["us"][1][2], 80.)

    def test_adjusted_distribution_uses_a_chronological_error_sample(self):
        history = [self.make_game(index, index, (f"{index % 5}", f"{(index + 1) % 5}"),
                                  (60 + index % 9, 65 + index % 11)) for index in range(160)]
        start = self.origin + timedelta(days=161)
        game = self.make_game("forecast", 161, ("1", "2"), (0, 0))
        adjusted = fit_score_specialists([game], history, start - timedelta(minutes=20), adjusted=True)
        self.assertEqual(adjusted.history_games, 160)
        self.assertEqual(len(adjusted.direct.residuals), 40)
        changed_late = {**history[-1], "id": "unconfirmed", "final_at": start.isoformat(),
                        "score": {"away": 22, "home": 250}}
        same = fit_score_specialists([game], [*history, changed_late], start - timedelta(minutes=20), adjusted=True)
        np.testing.assert_array_equal(adjusted.direct.residuals, same.direct.residuals)

    def test_football_margin_weights_follow_observed_exact_scores(self):
        scores = np.array([(17, 20)] * 55 + [(14, 21)] * 40 + [(20, 24)] * 14 + [(27, 19)] * 8)
        weights = _football_margin_mass(scores, np.ones(len(scores)))
        self.assertGreater(weights[3], weights[4])
        self.assertGreater(weights[7], weights[8])
        self.assertEqual(weights[0], 1)

    def test_adjusted_official_score_is_independent_of_market_price(self):
        history = [self.make_game(index, index, (f"{index % 5}", f"{(index + 1) % 5}"),
                                  (60 + index % 9, 65 + index % 11)) for index in range(160)]
        captured = self.origin + timedelta(days=161, minutes=-25)
        game = self.make_game("forecast", 161, ("1", "2"), (0, 0))
        specialists = fit_score_specialists([game], history, captured, adjusted=True)
        market = {"id": "winner", "family": "moneyline", "sides": [
            {"key": "home", "long": True, "face": .12}, {"key": "away", "long": False, "face": .88},
        ]}
        before = forecast_game(game, history, [market], {}, captured, official=True, specialists=specialists)
        market["sides"][0]["face"], market["sides"][1]["face"] = .88, .12
        after = forecast_game(game, history, [market], {}, captured, official=True, specialists=specialists)
        self.assertEqual(before["win"], after["win"])
        self.assertEqual(before["projected"], after["projected"])
        self.assertEqual(before["markets"]["winner"]["home"]["blend"], after["markets"]["winner"]["home"]["blend"])


if __name__ == "__main__":
    unittest.main()
