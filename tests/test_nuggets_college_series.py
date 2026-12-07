from datetime import timedelta
import unittest

from pipeline.common import instant, stamp
from pipeline.nuggets.history_detectors import detect
from pipeline.nuggets.miner import select_cards


class CollegeSeriesTests(unittest.TestCase):
    capture = instant("2026-12-07T17:00:00Z")

    def fixture(self, sport="CBB"):
        return {"sport": sport, "id": "today", "status": "upcoming", "season": 2027,
                "start": stamp(self.capture + timedelta(hours=5)),
                "away": {"id": "a", "name": "Away Team"}, "home": {"id": "h", "name": "Home Team"}}

    def final(self, identifier, days, margin, *, sport="CBB", away="a", home="h", **fields):
        return {"id": identifier, "sport": sport, "start": stamp(self.capture - timedelta(days=days)),
                "status": "final", "source": "Archived schedule", "season": 2027,
                "away": {"id": away}, "home": {"id": home},
                "score": {"away": 65, "home": 65 + margin}, **fields}

    def series(self, margins, sport="CBB"):
        return [self.final(f"meeting-{i}", 10 + 20*i, margin, conference_game=True, sport=sport)
                for i, margin in enumerate(margins)]

    def candidates(self, game, history, conditions=None):
        notes = detect(game, history, conditions or {}, self.capture)
        return [row for row in notes if row["key"].startswith(("series-recent", "series-close"))]

    def test_six_of_seven_uses_exact_recent_series_and_passes_ranker(self):
        game = self.fixture()
        rows = self.series([17, 25, -6, 22, 2, 3, 9, -12, -18, -20])
        foreign = self.final("distractor", 2, 20, away="alias", home="h", conference_game=True)
        notes = self.candidates(game, [*rows, foreign])
        recent, = [note for note in notes if note["key"] == "series-recent:h"]
        self.assertIn("won 6 of the last 7", recent["text"])
        self.assertEqual({row["id"] for row in recent["rows"]}, {row["id"] for row in rows[:7]})
        self.assertEqual(select_cards(notes, game, rows)[0]["n"], 7)

    def test_eight_of_ten_preferred_and_pure_active_run_not_repeated(self):
        game = self.fixture()
        recent, = self.candidates(game, self.series([8, 3, 9, -8, 3, 22, 16, 12, 5, -13]))
        self.assertIn("won 8 of the last 10", recent["text"])
        self.assertEqual(self.candidates(game, self.series([8, 3, 9, 8, 3, 22, -16, 12, 5, -13])), [])

    def test_no_winner_card_for_weak_unscoped_or_explicit_outside_population(self):
        game = self.fixture()
        weak = self.series([8, -3, 9, -8, 3, 22, 16, -12, -5, -13])
        self.assertEqual(self.candidates(game, weak), [])
        strong = self.series([8, 3, 9, -8, 3, 22, 16])
        unspecified = [{**row, "conference_game": False} for row in strong]
        self.assertEqual(self.candidates(game, unspecified), [])
        membership = {"sport": "CBB", "season": 2027, "source": "Verified season directory",
                      "observed_at": stamp(self.capture), "complete": True, "team_ids": ["h", "other"]}
        self.assertEqual(self.candidates(game, strong, {"league_population": membership}), [])

    def test_three_two_point_finals_disclose_four_games_and_independent_baseline(self):
        game = self.fixture()
        head_to_head = self.series([2, -2, 2, -6])
        other_finals = [self.final(f"other-{i}", 8, 2 if i < 10 else 12, away="x", home="y") for i in range(200)]
        history = [*head_to_head, *other_finals, *other_finals]
        note, = self.candidates(game, history)
        self.assertEqual(len(note["rows"]), 4)
        self.assertIn("finished exactly two points apart", note["text"])
        self.assertIn("three most recent", note["text"])
        self.assertEqual(note["baseline"], .05)
        self.assertIn("5.0% of 200", note["detail"])
        self.assertEqual(select_cards([note], game, history)[0]["n"], 4)

    def test_four_game_cluster_suppressed_if_baseline_is_common_or_unavailable(self):
        game = self.fixture("WCBB")
        rows = self.series([2, -2, 2, -6], "WCBB")
        wrong_season = [self.final(f"other-{i}", 8, 12, sport="WCBB", away="x", home="y", season=2026)
                        for i in range(100)]
        common = [self.final(f"other-{i}", 8, 2 if i < 50 else 12, sport="WCBB", away="x", home="y")
                  for i in range(100)]
        self.assertEqual(self.candidates(game, [*rows, *wrong_season]), [])
        self.assertEqual(self.candidates(game, [*rows, *common]), [])

    def test_series_discards_exhibition_or_late_final_evidence(self):
        game = self.fixture()
        rows = self.series([17, 25, -6, 22, 2, 3, 9])
        self.assertEqual(self.candidates(game, [{**rows[0], "season_type": "exhibition"}, *rows[1:]]), [])
        self.assertEqual(self.candidates(game, [{**rows[0], "observed_at": game["start"]}, *rows[1:]]), [])
