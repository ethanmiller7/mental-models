from copy import deepcopy
import unittest

from pipeline.ledger.disagreements import disagreement_entries, disagreement_scorecard


def market(family, id_, model, face, *, main=True):
    keys = ("over", "under") if family == "total" else ("home", "away")
    labels = ("Over 210.5", "Under 210.5") if family == "total" else ("Home", "Away")
    return {"id": id_, "family": family, "label": family.title(), "main": main, "sides": [
        {"key": key, "label": label, "model": p, "face": f} for key, label, p, f in zip(keys, labels, model, face)
    ]}


def frozen(*markets, id_="1", sport="NBA"):
    return {"status": "FROZEN", "captured_at": "2026-12-05T00:42:00Z", "scheduled_start": "2026-12-05T01:00:00Z",
            "game": {"id": id_, "sport": sport, "home": {"name": "Home", "abbr": "HME"}, "away": {"name": "Away"},
                     "projection": {"home_win": .51, "away_win": .49}, "markets": list(markets)}}


def grade(sides, source="verified_final_score"):
    return {"source": source, "sides": {key: {"grade": value} for key, value in sides.items()}}


class DisagreementTests(unittest.TestCase):
    def setUp(self):
        self.winner = market("moneyline", "winner", (.45, .55), (.49, .51))

    def test_uses_frozen_matchup_chances_and_the_exact_market_for_each_result(self):
        spread = market("spread", "spread", (.52, .48), (.48, .52))
        spread["sides"][0]["line"] = -3.5
        spread["sides"][1]["line"] = 3.5
        alternate = {**spread, "id": "alternate", "main": False}
        total = market("total", "total", (.44, .56), (.55, .45))
        snapshot = frozen(self.winner, spread, alternate, total)
        original = deepcopy(snapshot)
        grades = {"verified_final": True, "actual": {"home": 106, "away": 103}, "markets": {
            "winner": grade({"home": "WIN", "away": "LOSS"}),
            "spread": grade({"home": "LOSS", "away": "WIN"}),
            "alternate": grade({"home": "WIN", "away": "LOSS"}),
            "total": grade({"over": "PUSH", "under": "PUSH"}, source="polymarket_us"),
        }}
        entries = {entry["family"]: entry for entry in disagreement_entries(snapshot, grades)}
        self.assertEqual(snapshot, original)
        self.assertEqual(entries["moneyline"]["result"], "model_wins")
        self.assertEqual(entries["moneyline"]["model"], {"side": "home", "label": "HME", "chance": .51})
        self.assertEqual(entries["moneyline"]["polymarket"], {"side": "away", "label": "Away", "chance": .51})
        self.assertEqual(entries["spread"]["market_id"], "spread")
        self.assertEqual(entries["spread"]["model"]["label"], "HME -3.5")
        self.assertEqual(entries["spread"]["result"], "polymarket_wins")
        self.assertEqual(entries["total"]["polymarket"]["label"], "Over 210.5")
        self.assertEqual(entries["total"]["result"], "pushes")

    def test_strict_opposite_favorites_with_valid_sides_and_a_frozen_unambiguous_line(self):
        for face in ((.5, .5), (.51, .49), (.51, .51), (None, .51), (False, True), (-.01, 1.01)):
            with self.subTest(face=face):
                snapshot = frozen(market("moneyline", "winner", (.45, .55), face))
                self.assertEqual(disagreement_entries(snapshot, {}), [])
        tied = frozen(self.winner)
        tied["game"]["projection"] = {"home_win": .50, "away_win": .50}
        self.assertEqual(disagreement_entries(tied, {}), [])
        self.assertEqual(disagreement_entries({**frozen(self.winner), "status": "MISSED"}, {}), [])
        self.assertEqual(disagreement_entries(frozen(self.winner, {**self.winner, "id": "second"}), {}), [])
        self.assertEqual(disagreement_entries(frozen({**self.winner, "regulation_only": True}), {}), [])
        self.assertEqual(disagreement_entries(frozen({**self.winner, "sides": self.winner["sides"][:1]}), {}), [])

    def test_keeps_pending_and_verified_tie_void_or_split_separate(self):
        snapshot = frozen(self.winner)
        for markets in ({}, {"alternate": grade({"home": "WIN", "away": "LOSS"})},
                        {"winner": grade({"home": "WIN", "away": "LOSS"}, source="unverified")},
                        {"winner": grade({"home": "WIN"})}):
            with self.subTest(markets=markets):
                entry, = disagreement_entries(snapshot, {"markets": markets})
                self.assertEqual(entry["result"], "pending")
        for result, side_grade in (("voids", "VOID"), ("splits", "SPLIT")):
            entry, = disagreement_entries(snapshot, {"markets": {
                "winner": grade({"home": side_grade, "away": side_grade}, source="polymarket_us")}})
            self.assertEqual(entry["result"], result)
        entry, = disagreement_entries(snapshot, {"verified_final": True, "actual": {"away": 17, "home": 17}})
        self.assertEqual(entry["result"], "pushes")

    def test_sport_and_family_counts_use_one_game_each_and_bound_recent_receipts(self):
        entries = []
        for id_ in range(10, 20):
            entries.extend(disagreement_entries(frozen(self.winner, id_=str(id_)), {}))
        entries.extend(disagreement_entries(frozen(self.winner, id_="19", sport="NFL"), {}))
        scorecard = disagreement_scorecard([entries[0], *entries])
        nba = scorecard["NBA"]["moneyline"]
        self.assertEqual((nba["games"], nba["pending"]), (10, 10))
        self.assertEqual(nba["model_wins"] + nba["polymarket_wins"], 0)
        self.assertEqual([game["game_id"] for game in nba["sample"]], [str(n) for n in range(19, 11, -1)])
        self.assertEqual(scorecard["NFL"]["moneyline"]["games"], 1)
