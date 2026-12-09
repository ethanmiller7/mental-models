from copy import deepcopy
from math import log
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pipeline.common import instant, read_json
from pipeline.ledger.journal import Journal
from pipeline.ledger.large_gaps import large_gap_entries, large_gap_scorecard
from pipeline.publish import publish
from results_fixtures import official_game


CAPTURED = "2026-12-08T22:28:07Z"
START = "2026-12-08T23:00:00Z"
SETTLED = "2026-12-09T01:30:00Z"
CUTOFF = "2026-12-08T22:45:00Z"


def snapshot(id_="1", family="moneyline", *, model=.65, polymarket=.55):
    side, other = ("over", "under") if family == "total" else ("home", "away")
    market = {"id": f"{family}-1", "family": family, "category": "game_lines", "label": family.title(),
              "main": True, "quote": {"status": "two_sided"}, "quoted_at": "2026-12-08T22:28:07.100Z",
              "sides": [{"key": side, "model": model, "face": polymarket},
                        {"key": other, "model": 1 - model, "face": 1 - polymarket}]}
    game = {"sport": "CBB", "id": id_, "start": START, "status": "upcoming",
            "home": {"id": "h", "name": "Home"}, "away": {"id": "a", "name": "Away"},
            "projection": {"home_win": .65, "away_win": .35}, "markets": [market]}
    return {"status": "FROZEN", "sport": "CBB", "game_id": id_, "captured_at": CAPTURED,
            "scheduled_start": START, "cutoff": CUTOFF, "game": official_game(game)}


def grades(family="moneyline", *, won=True):
    side, other = ("over", "under") if family == "total" else ("home", "away")
    market_id = f"{family}-1"
    return {"verified_final": True, "markets": {market_id: {
        "market_id": market_id, "source": "verified_final_score", "recorded_at": SETTLED,
        "sides": {side: {"grade": "WIN" if won else "LOSS", "payout": int(won)},
                  other: {"grade": "LOSS" if won else "WIN", "payout": int(not won)}},
    }}}


class LargeGapTests(unittest.TestCase):
    def test_paired_metrics_and_counts_on_the_same_contract(self):
        first = large_gap_entries(snapshot("first"), grades())
        second = large_gap_entries(snapshot("second", model=.38, polymarket=.50), grades(won=False))
        pending = large_gap_entries(snapshot("pending"), {})
        split = grades()
        split["markets"]["moneyline-1"]["sides"] = {side: {"grade": "PUSH", "payout": .5} for side in ("home", "away")}
        excluded = large_gap_entries(snapshot("push"), split)
        total = large_gap_entries(snapshot("first", "total"), grades("total"))
        result = large_gap_scorecard(first + second + pending + excluded + first + total)["by_sport"]
        moneyline = result["CBB"]["moneyline"]
        self.assertEqual([moneyline[name] for name in ("games", "settled", "pending", "excluded")], [4, 2, 1, 1])
        self.assertAlmostEqual(moneyline["model"]["brier"], (.35 ** 2 + .38 ** 2) / 2)
        self.assertAlmostEqual(moneyline["polymarket"]["log_loss"], -(log(.55) + log(.50)) / 2)
        self.assertEqual([row["outcome"] for row in moneyline["recent"]], [0, 1])
        self.assertEqual(result["CBB"]["total"]["settled"], 1)
        self.assertEqual(result["NBA"]["moneyline"]["model"]["brier"], None)

    def test_limits_to_valid_freezes_with_unambiguous_recent_main_quotes(self):
        below = snapshot(model=.6499)
        late = {**snapshot(), "captured_at": "2026-12-08T22:45:01Z"}
        for invalid in (below, late, {**snapshot(), "status": "MISSED"}):
            self.assertEqual(large_gap_entries(invalid, grades()), [])
        original = snapshot()
        for update in ({"main": False}, {"regulation_only": True}, {"quote": {"status": "crossed"}},
                       {"quoted_at": "2026-12-08T22:28:08Z"}, {"quoted_at": "2026-12-08T22:18:06Z"}):
            invalid = deepcopy(original)
            invalid["game"]["markets"][0].update(update)
            self.assertEqual(large_gap_entries(invalid, grades()), [])
        market = original["game"]["markets"][0]
        original["game"]["markets"].append({**market, "id": "another-main"})
        self.assertEqual(large_gap_entries(original, grades()), [])

    def test_rejects_wrong_unverified_or_malformed_settlements(self):
        frozen = snapshot()
        valid = grades()["markets"]["moneyline-1"]
        for update in ({"source": "unverified"}, {"market_id": "other"}, {"recorded_at": CAPTURED},
                       {"sides": {"home": {"grade": "WIN", "payout": 1}}}):
            entry, = large_gap_entries(frozen, {"verified_final": True,
                                                "markets": {"moneyline-1": {**valid, **update}}})
            self.assertEqual(entry["status"], "excluded")
        entry, = large_gap_entries(frozen, {"markets": {"moneyline-1": {**valid, "source": "polymarket_us"}}})
        self.assertEqual(entry["status"], "settled")

    def test_publishes_a_comparison_of_the_current_model_and_the_frozen_price(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            journal = Journal(root / "state")
            frozen = snapshot()
            game = frozen["game"]
            journal.save_candidate(game, game, instant(CAPTURED))
            journal.freeze(game, instant(CUTOFF))
            journal.record("grades", game, {"verified_final": True, "actual": {"home": 70, "away": 63}})
            journal.record_market_grade(game, grades()["markets"]["moneyline-1"])

            publish(root / "state", root / "site")

            feed = read_json(root / "site" / "data" / "results.json")["large_gaps"]
            self.assertEqual(feed["min_gap_pp"], 10)
            comparison = feed["by_sport"]["CBB"]["moneyline"]
            self.assertEqual(comparison["settled"], 1)
            self.assertEqual(comparison["recent"][0]["market_id"], "moneyline-1")
            self.assertAlmostEqual(comparison["model"]["brier"], (1 - .65) ** 2)
