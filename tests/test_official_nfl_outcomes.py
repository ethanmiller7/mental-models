from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
import unittest

from pipeline.models.official_nfl_outcomes import (
    TeamWorkload, build_nfl_outcome_models, sample_nfl_outcomes, sample_nfl_team_workload,
)
from pipeline.models.props import _data_candidates, _history, _team_fields, project_props
from pipeline.sources.historical import Historical


class OfficialNflOutcomeTests(unittest.TestCase):
    start = datetime(2026, 12, 6, 21, tzinfo=timezone.utc)
    at = start - timedelta(minutes=18)
    game = {"id": "future", "sport": "NFL", "start": start.isoformat(),
            "home": {"id": "H"}, "away": {"id": "A"}}

    def result(self, back, *, future_box=False):
        at = self.start - timedelta(days=back)
        key = f"game-{back}"
        teams = []
        for side in ("H", "A"):
            def player(name, position, **fields):
                return {"game_id": key, "start": at.isoformat(), "id": side + name,
                        "team_id": side, "name": side + " " + name, "position": position,
                        "participated": True, "starter": position == "QB", **fields}

            qb = player("Quarterback", "QB", stats={"offensive_snaps": 58, "offensive_snap_share": .97,
                        "pass_attempts": 32, "pass_completions": 18, "passing_yards": 246, "passing_tds": 2,
                        "interceptions_thrown": 1, "rushing_attempts": 3, "rushing_yards": 12, "rushing_tds": 0,
                        "targets": 0, "receptions": 0, "receiving_tds": 0})
            sizes = [2, 5, 7, 25, 31] if back % 2 else [0, 3, 13, 23, 27]
            wr = player("Receiver", "WR", receiving_play_yards=sizes, stats={"offensive_snaps": 49,
                        "pass_attempts": 0, "rushing_attempts": 0, "rushing_yards": 0, "rushing_tds": 0,
                        "targets": 9, "receptions": 5, "receiving_yards": sum(sizes), "longest_reception": max(sizes),
                        "receiving_tds": 1, "return_tds": 0, "other_tds": 0, "fumbles_lost": 0,
                        "two_point_conversions": 0})
            rb = player("Runner", "RB", stats={"offensive_snaps": 39, "pass_attempts": 0,
                        "rushing_attempts": 22, "rushing_yards": 100, "targets": 19, "receptions": 13,
                        "receiving_yards": 175, "rushing_tds": 1, "receiving_tds": 1})
            teams.extend((qb, wr, rb))
        return {"sport": "NFL", "status": "final", "id": key, "start": at.isoformat(),
                "final_at": (at + timedelta(hours=4)).isoformat(),
                "observed_at": (self.start if future_box else at + timedelta(hours=5)).isoformat(),
                "home": {"id": "H"}, "away": {"id": "A"}, "score": {"home": 23, "away": 17}, "players": teams}

    @staticmethod
    def market(family, face=.2, **rules):
        player = "Quarterback" if family.startswith("pass") or family == "most_passing_yards" else "Receiver"
        return {"id": family, "category": "player_props", "family": family, "player_name": f"H {player}",
                "player_id": f"H{player}", "operator": "ge", "line": 5,
                "sides": [{"key": "yes", "face": face}, {"key": "no", "face": 1 - face}], **rules}

    def fitted(self, history, markets):
        teams = _team_fields(self.game)
        grouped, _, _ = _history(self.game, history, "NFL", self.at, chart_markets=markets)
        models, players = _data_candidates(self.game, markets, grouped, teams, {}, "NFL", nfl_simulator=True)
        workloads = build_nfl_outcome_models(self.game, models, history, self.at)
        return models, players, workloads

    def test_point_in_time_roles_reject_conflicting_and_future_player_boxes(self):
        history = [self.result(back) for back in (7, 14, 21, 28, 35)]
        _, _, past = self.fitted(history, [self.market("receptions")])
        _, _, future = self.fitted(history + [self.result(4, future_box=True)], [self.market("receptions")])
        self.assertEqual(past, future)
        broken = self.result(14)
        broken["players"][0]["stats"]["pass_completions"] += 1
        _, _, thin = self.fitted([history[0], broken, *history[2:4]], [self.market("receptions")])
        self.assertNotIn("home", thin[0])
        self.assertEqual(thin[1], {})

    def test_shared_play_budget_reacts_to_score_margin(self):
        role = TeamWorkload(-.007, ((64, .57),), (1.0,))
        trailing = sample_nfl_team_workload(Random(11), role, 1, -20)
        leading = sample_nfl_team_workload(Random(11), role, 1, 20)
        self.assertEqual(sum(trailing), sum(leading))
        self.assertGreater(trailing[0], leading[0])
        self.assertLess(trailing[1], leading[1])

    def test_opportunities_and_catches_share_the_same_simulated_player_box(self):
        history = [self.result(back) for back in (7, 14, 21, 28, 35)]
        receiver_market = self.market("longest_reception")
        qb_market = self.market("pass_attempts")
        models, by_market, (_, workloads) = self.fitted(history, [receiver_market, qb_market])
        receiver, qb = (by_market[market["id"]] for market in [receiver_market, qb_market])
        self.assertIn("longest_reception", workloads[receiver].supports)
        rng = Random(86)
        for _ in range(100):
            for key in (receiver, qb):
                original = {"rushing_tds": 0, "receiving_yards": 0, "longest_reception": 0}
                result = sample_nfl_outcomes(rng, models[key]["means"], models[key], workloads[key],
                                             (38, 21), 1, 1, original)
                if key == receiver:
                    self.assertLessEqual(result["receptions"], result["targets"])
                    self.assertLessEqual(result["targets"], 38)
                    self.assertLessEqual(result["longest_reception"], result["receiving_yards"])
                    self.assertIn(result["longest_reception"], {0, *workloads[key].catch_profiles})
                else:
                    self.assertLessEqual(result["pass_completions"] + result["interceptions_thrown"], result["pass_attempts"])
                    self.assertLessEqual(result["passing_tds"], result["pass_completions"])
                    self.assertLessEqual(result["pass_attempts"], 38)

    def test_real_projection_ignores_quotes_except_contract_payout(self):
        history = [self.result(back) for back in (7, 14, 21, 28, 35)]
        draws = {"away": [20] * 384, "home": [27] * 384, "participation": {"HReceiver": [0, 1] * 192}}

        def forecast(face, fair=False, upgrade=True):
            market = self.market("receptions", face, no_participation_rule="fair_market" if fair else None)
            return project_props(self.game, [market], history, {}, draws, as_of=self.at,
                                 use_nfl_outcomes=upgrade)[market["id"]]

        first = forecast(.1)
        self.assertTrue(first["nfl_outcomes_applied"])
        self.assertNotIn("nfl_outcomes_applied", forecast(.1, upgrade=False))
        self.assertEqual(first, forecast(.9))
        self.assertAlmostEqual(forecast(.9, fair=True)["sides"]["yes"] - forecast(.1, fair=True)["sides"]["yes"], .4)

    def test_unreconciled_catch_yards_cannot_support_longest(self):
        history = [self.result(back) for back in (7, 14, 21, 28, 35)]
        for row in history:
            row["players"][1]["receiving_play_yards"][0] = 99
        _, _, (_, workloads) = self.fitted(history, [self.market("longest_reception")])
        self.assertNotIn("longest_reception", workloads["hreceiver"].supports)
        self.assertIn("receiving_yards", workloads["hreceiver"].supports)

    def test_passing_leader_needs_both_supported_roles_and_explicit_tie_rule(self):
        history = [self.result(back) for back in (7, 14, 21, 28, 35)]
        draws = {"away": [24] * 64, "home": [24] * 64}

        def run(split):
            market = self.market("most_passing_yards", split_on_tie=split)
            return project_props(self.game, [market], history, {}, draws, as_of=self.at,
                                 use_nfl_outcomes=True)[market["id"]]

        self.assertTrue(run(True)["nfl_outcomes_applied"])
        self.assertNotIn("nfl_outcomes_applied", run(False))

    def test_new_pbp_cache_enriches_older_player_boxes_after_verified_join(self):
        box = self.result(7)
        receiver = box["players"][1].copy()
        expected = receiver.pop("receiving_play_yards")
        wrong = {**receiver, "team_id": "other"}
        totals_conflict = {**receiver, "stats": {**receiver["stats"], "receiving_yards": sum(expected) + 1}}
        with TemporaryDirectory() as directory:
            history = Historical(None, Path(directory), {})
            history.cache_dir.mkdir()
            path = history.cache_dir / "NFL-2026-pbp-summary-v2.json"
            path.write_text(json.dumps({"receiving_plays": {"source-game-7": {receiver["id"]: expected}}}))
            schedule = {"source-game-7": {field: box[field] for field in ("id", "start", "status", "away", "home")}}
            (history.cache_dir / "nfl-games.json").write_text(json.dumps(schedule))
            actual = history._with_nfl_receiving_plays([receiver, wrong, totals_conflict], 2026, 3600)
        self.assertEqual(actual, [{**receiver, "receiving_play_yards": expected}, wrong, totals_conflict])


if __name__ == "__main__":
    unittest.main()
