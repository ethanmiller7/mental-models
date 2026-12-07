from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pipeline.common import SPORTS, read_json, stamp
from pipeline.ledger.journal import Journal
from pipeline.publish import publish
from results_fixtures import official_game


def market(id_, family, sides, *, category="game_lines", main=True):
    return {"id": id_, "label": id_, "family": family, "category": category, "main": main,
            "sides": [{"key": key, "label": key, "model": model, "edge": edge, "tier": tier,
                       "face": round(model - edge, 12)} for key, model, edge, tier in sides]}


def by_family(record):
    return {stat["family"]: stat for stat in record["stats"]}


class ResultGroupTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.state = Path(temporary.name) / "state"
        self.site = Path(temporary.name) / "site"
        self.journal = Journal(self.state)
        self.start = datetime(2026, 12, 6, 20, tzinfo=timezone.utc)

    def freeze(self, id_, markets, grades, *, sport="NBA", days_ago=0):
        start = self.start - timedelta(days=days_ago)
        game = {"id": id_, "sport": sport, "status": "upcoming", "start": stamp(start),
                "projection": {"home_win": .58, "away_win": .42}, "markets": list(markets),
                "away": {"id": "away", "name": "Away"}, "home": {"id": "home", "name": "Home"}}
        self.journal.save_candidate(game, official_game(game), start - timedelta(minutes=18))
        self.assertEqual(self.journal.freeze(game, start)["status"], "FROZEN")
        for market_id, sides in grades.items():
            self.journal.record_market_grade(game, {"market_id": market_id, "sides": {
                side: {"grade": grade} for side, grade in sides.items()
            }})

    def test_game_lines_track_main_forecasts_and_signal_records_include_either_side(self):
        money_sides = [("home", .58, -.03, "CAUTION"), ("away", .42, .03, "PASS")]
        spread_sides = [("home", .55, .10, "MENTAL PLAY"), ("away", .45, -.10, "PASS")]
        prop_sides = [("yes", .60, -.02, "CAUTION"), ("no", .40, .02, "PASS")]
        self.freeze("signed", [market("winner", "moneyline", money_sides),
                               market("alternate", "moneyline", money_sides, main=False),
                               market("spread", "spread", spread_sides),
                               market("points", "points", prop_sides, category="player_props")], {
            "winner": {"home": "LOSS", "away": "WIN"},
            "alternate": {"home": "WIN", "away": "LOSS"},
            "spread": {"home": "PUSH", "away": "PUSH"},
            "points": {"yes": "LOSS", "no": "WIN"},
        })

        publish(self.state, self.site)

        index = read_json(self.site / "data/results.json")
        self.assertEqual(set(index["line_records"]), set(SPORTS))
        nba = index["line_records"]["NBA"]
        self.assertEqual(set(by_family(nba)), {"moneyline", "spread", "total"})
        self.assertEqual(nba["by_tier"]["CAUTION"]["losses"], 1)
        self.assertEqual(nba["by_tier"]["MENTAL PLAY"]["pushes"], 1)
        self.assertEqual(nba["total"]["wins"], 0)
        self.assertEqual(nba["total"]["good_skips"], 1)
        self.assertEqual(index["prop_records"]["NBA"]["total"]["losses"], 1)
        self.assertEqual(index["prop_records"]["NBA"]["total"]["wins"], 0)
        archive, = index["archives"]["NBA"]
        for mode, family in (("lines", "moneyline"), ("props", "points")):
            with self.subTest(mode=mode):
                signals = index["result_signals"]["NBA"][mode]
                caution = signals["caution"]
                self.assertEqual(caution, signals["negative_edge_favorite"])
                self.assertEqual(by_family(caution)[family]["by_tier"]["CAUTION"]["losses"], 1)
                positive = signals["positive_edge_underdog"]
                self.assertEqual(positive["total"]["wins"], 1)
                self.assertEqual(positive["total"]["losses"], 0)
                self.assertEqual(by_family(positive)[family]["archive_paths_by_tier"]["PASS"], [archive["path"]])
        game, = read_json(self.site / archive["path"])["games"]
        self.assertEqual({row["market_id"]: row.get("main_line") for row in game["rows"]},
                         {"winner": True, "spread": True, "alternate": False, "points": None})

    def test_signal_boundaries_and_archives_across_weeks(self):
        exact_half = market("coin-flip", "total", [("over", .50, -.04, " caution "), ("under", .50, .04, "PASS")])
        zero_edge = market("zero-edge", "spread", [("home", .51, 0, "PASS"), ("away", .49, 0, "PASS")])
        self.freeze("recent", [exact_half, zero_edge], {}, sport="CBB")
        signed = market("older-total", "total", [("over", .51, -.001, "CAUTION"), ("under", .49, .001, "PASS")])
        self.freeze("older", [signed], {"older-total": {"over": "LOSS", "under": "WIN"}}, sport="CBB", days_ago=14)

        publish(self.state, self.site)

        index = read_json(self.site / "data/results.json")
        recent, older = [file["path"] for file in index["archives"]["CBB"]]
        self.assertNotIn("props", index["result_signals"]["CBB"])
        groups = index["result_signals"]["CBB"]["lines"]
        self.assertEqual(groups["caution"]["archive_paths"], [recent, older])
        self.assertEqual(groups["caution"]["total"]["pending"], 1)
        self.assertEqual(groups["negative_edge_favorite"]["archive_paths"], [older])
        self.assertEqual(groups["negative_edge_favorite"]["total"]["losses"], 1)
        underdogs = groups["positive_edge_underdog"]
        self.assertEqual(underdogs["archive_paths"], [older])
        self.assertEqual(underdogs["total"]["wins"], 1)
        self.assertEqual(underdogs["total"]["pending"], 0)
        self.assertTrue(all(not count for count in by_family(underdogs)["spread"]["total"].values()))


if __name__ == "__main__":
    unittest.main()
