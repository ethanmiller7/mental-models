import unittest

from pipeline.models.postgame_rarity import postgame_rarity


class PostgameRarityTests(unittest.TestCase):
    def setUp(self):
        self.visuals = {
            "margin": [{"value": value, "probability": mass}
                       for value, mass in [(-13, .1), (-10, .2), (0, .1), (5, .4), (14, .2)]],
            "total": [{"value": value, "probability": mass}
                      for value, mass in [(100, .15), (108, .25), (120, .5), (130, .1)]],
        }
        self.frozen = {"status": "FROZEN", "game": {"visuals": self.visuals}}
        self.final = {"verified_final": True, "actual": {"away": 59, "home": 49}}

    def test_margin_includes_either_team_and_exact_threshold(self):
        result = postgame_rarity(self.frozen, self.final)
        self.assertEqual(result["margin"]["points"], 10)
        self.assertAlmostEqual(result["margin"]["probability"], .5)
        self.assertEqual(result["total"]["points"], 108)
        self.assertEqual(result["total"]["direction"], "at_or_below")
        self.assertAlmostEqual(result["total"]["probability"], .4)

    def test_a_tie_uses_tie_probability_and_high_total_uses_upper_tail(self):
        result = postgame_rarity(self.frozen, {**self.final, "actual": {"away": 60, "home": 60}})
        self.assertEqual(result["margin"], {"points": 0, "probability": .1})
        self.assertEqual(result["total"], {"points": 120, "direction": "at_or_above", "probability": .6})

    def test_outside_the_simulated_range_returns_zero(self):
        result = postgame_rarity(self.frozen, {**self.final, "actual": {"away": 131, "home": 0}})
        self.assertEqual(result["margin"]["probability"], 0)
        self.assertEqual(result["total"]["probability"], 0)

    def test_requires_frozen_forecast_and_verified_whole_number_scores(self):
        self.assertIsNone(postgame_rarity({**self.frozen, "status": "MISSED"}, self.final))
        self.assertIsNone(postgame_rarity(self.frozen, {**self.final, "verified_final": False}))
        for score in [None, True, 45.1, -1, float("nan")]:
            with self.subTest(score=score):
                final = {**self.final, "actual": {"away": 59, "home": score}}
                self.assertIsNone(postgame_rarity(self.frozen, final))

    def test_only_uses_complete_exact_histograms(self):
        self.visuals["margin"] = self.visuals["margin"][:1]
        self.assertEqual(set(postgame_rarity(self.frozen, self.final)), {"total"})
        self.visuals.clear()
        self.visuals["score_map"] = {"step": 2, "cells": [[0, 1_000_000]]}
        self.assertIsNone(postgame_rarity(self.frozen, self.final))
