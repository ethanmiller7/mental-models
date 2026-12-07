from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pipeline.common import read_json, stamp, write_json
from pipeline.ledger.journal import Journal
from pipeline.publish import publish
from pipeline.publish.prop_records import prop_records
from pipeline.sources.polymarket import PROP_TYPES
from results_fixtures import official_game


def counts(**values):
    return {"wins": 0, "losses": 0, "pushes": 0, "voids": 0, "splits": 0,
            "pending": 0, "good_skips": 0, "would_have_hit": 0, **values}


def market(identifier, family, tier, model=.60, opposite=.40):
    return {"id": identifier, "category": "player_props", "family": family, "label": family,
            "sides": [{"key": "yes", "label": "Over", "model": model, "tier": tier},
                      {"key": "no", "label": "Under", "model": opposite, "tier": "PASS"}]}


class PropRecordsBreakdownTests(unittest.TestCase):
    start = datetime(2026, 12, 5, 1, tzinfo=timezone.utc)

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state = Path(directory.name) / "state"
        self.site = Path(directory.name) / "site"
        self.journal = Journal(self.state)

    def game(self, identifier, sport, start, markets):
        return {"id": identifier, "sport": sport, "status": "upcoming", "start": stamp(start),
                "projection": {"home_win": .60, "away_win": .40}, "markets": markets,
                "away": {"id": "away", "name": "Away"}, "home": {"id": "home", "name": "Home"}}

    def freeze(self, identifier, sport, start, markets, grades):
        game = self.game(identifier, sport, start, markets)
        self.journal.save_candidate(game, official_game(game), start - timedelta(minutes=18))
        self.journal.freeze(game, start)
        for market_id, (favorite, opposite) in grades.items():
            self.journal.record_market_grade(game, {"market_id": market_id, "sides": {
                "yes": {"grade": favorite}, "no": {"grade": opposite},
            }})
        return game

    def test_publish_counts_all_weeks_and_all_stat_tiers_with_official_grades(self):
        recent = self.freeze("recent", "NBA", self.start, [
            market("points", "points", "CAUTION"), market("tie", "assists", "PASS", .50, .50),
            market("void", "assists", "UNDERDOG VALUE", .45, .41), market("split", "rebounds", "STRONG PLAY"),
            market("legacy", "legacy_stat", "OLD TIER"), market("pending", "points", "MENTAL_PLAY"),
        ], {"points": ("LOSS", "WIN"), "tie": ("WIN", "LOSS"), "void": ("VOID", "VOID"),
            "split": ("SPLIT", "SPLIT"), "legacy": ("PUSH", "PUSH")})
        self.freeze("older", "NBA", self.start - timedelta(days=14), [market("points", "points", "PASS")],
                    {"points": ("WIN", "LOSS")})
        self.freeze("nfl", "NFL", self.start, [market("points", "passing_yards", "PLAY")],
                    {"points": ("LOSS", "WIN")})
        missed = self.game("missed", "NBA", self.start - timedelta(days=21),
                           [market("points", "points", "MENTAL PLAY")])
        self.assertEqual(self.journal.freeze(missed, self.start)["status"], "MISSED")
        self.freeze("college", "CBB", self.start, [market("points", "points", "PLAY")],
                    {"points": ("WIN", "LOSS")})
        active = self.game("active", "NBA", self.start + timedelta(days=1),
                           [market("active", "points", "MENTAL PLAY")])
        write_json(self.state / "working" / "slate.json", {"games": [active]})
        receipt = self.journal.path("frozen", recent)
        frozen_bytes = receipt.read_bytes()

        publish(self.state, self.site)

        self.assertEqual(receipt.read_bytes(), frozen_bytes)
        index = read_json(self.site / "data/results.json")
        records = index["prop_records"]
        self.assertEqual(set(records), {"NBA", "NFL"})
        for sport, record in records.items():
            with self.subTest(sport=sport):
                self.assertEqual(record["tiers"], ["MENTAL PLAY", "STRONG PLAY", "PLAY", "UNDERDOG VALUE",
                                                  "CAUTION", "PASS", "UNRATED"])
                by_family = {stat["family"]: stat for stat in record["stats"]}
                extra_families = {"legacy_stat"} if sport == "NBA" else set()
                self.assertEqual(set(by_family), set(PROP_TYPES[sport].values()) | extra_families)
                self.assertEqual(set(record["by_tier"]), set(record["tiers"]))
                for stat in by_family.values():
                    self.assertEqual(set(stat["by_tier"]), set(record["tiers"]))
                    self.assertEqual(stat["total"], {key: sum(tier[key] for tier in stat["by_tier"].values())
                                                     for key in counts()})
        nba = records["NBA"]
        self.assertEqual(nba["total"], counts(wins=1, losses=1, pushes=1, voids=1, splits=1, pending=1,
                                              good_skips=1, would_have_hit=1))
        self.assertEqual(nba["by_tier"]["CAUTION"], counts(losses=1, good_skips=1))
        self.assertEqual(nba["by_tier"]["PASS"], counts(wins=1, would_have_hit=1))
        self.assertEqual(nba["by_tier"]["UNRATED"], counts(pushes=1))
        self.assertEqual(nba["by_tier"]["UNDERDOG VALUE"], counts(voids=1))
        self.assertEqual(nba["by_tier"]["STRONG PLAY"], counts(splits=1))
        self.assertEqual(nba["by_tier"]["MENTAL PLAY"], counts(pending=1))
        self.assertEqual(nba["by_tier"]["PLAY"], counts())
        self.assertEqual(records["NFL"]["by_tier"]["PLAY"], counts(losses=1))
        paths = [archive["path"] for archive in index["archives"]["NBA"]]
        self.assertEqual(len(paths), 2)
        self.assertEqual(nba["archive_paths"], paths)
        by_family = {stat["family"]: stat for stat in nba["stats"]}
        self.assertEqual(by_family["points"]["archive_paths"], paths)
        self.assertEqual(by_family["points"]["archive_paths_by_tier"]["PASS"], [paths[1]])
        self.assertEqual(by_family["points"]["archive_paths_by_tier"]["CAUTION"], [paths[0]])
        self.assertEqual(by_family["assists"]["total"], counts(voids=1))
        self.assertEqual(by_family["blocks"]["total"], counts())
        self.assertEqual(by_family["blocks"]["archive_paths"], [])

    def test_preferred_contract_handles_duplicate_labels_ties_and_unusable_probabilities(self):
        row = {"sport": "NBA", "game_id": "game", "category": "Player Props", "family": "points",
               "player": {"name": "A Player"}, "market": "Points", "contract": "Yes", "model": .60,
               "tier": "CAUTION", "grade": "WIN"}
        rows = [row, {**row, "player": "A Player", "grade": "LOSS"},
                {**row, "market_id": "tie"}, {**row, "market_id": "tie", "contract": "No"},
                {**row, "market_id": "resolved"}, {**row, "market_id": "resolved", "contract": "No"},
                {**row, "market_id": "resolved", "contract": "No", "model": .70, "grade": "VOID"},
                {**row, "market_id": "ungraded", "tier": None, "grade": "UNKNOWN"},
                {**row, "market_id": "no-forecast", "grade": "NO FORECAST"}]
        rows += [{**row, "market_id": f"bad-{index}", "model": model}
                 for index, model in enumerate((None, "0.9", float("nan"), float("inf"), True, -.1, 1.1))]

        nba = prop_records([("archived", rows)])["NBA"]

        self.assertEqual(nba["total"], counts(wins=1, voids=1, pending=1))
        self.assertEqual(nba["by_tier"]["UNRATED"], counts(pending=1))

    def test_main_prop_record_filters_frozen_prices_and_scorer_markets_without_regrading(self):
        def priced(identifier, family, price, model=.70, tier="CAUTION"):
            prop = market(identifier, family, tier, model, 1 - model)
            for side, face in zip(prop["sides"], (price, None if price is None else 1 - price)):
                side["face"] = face
                if face is not None:
                    side["edge"] = side["model"] - face
            return prop

        self.freeze("nfl", "NFL", self.start, [
            priced("near", "passing_yards", .899),
            priced("exact", "receiving_yards", .90),
            priced("short", "receptions", .97),
            priced("anytime", "touchdowns_scored", .60),
            priced("team-first", "team_first_td", .65),
            priced("pass-td", "passing_tds", .62, tier="PLAY"),
            priced("missing", "rushing_yards", None),
            priced("zero", "fantasy_ppr", 0),
        ], {"near": ("LOSS", "WIN"), "exact": ("WIN", "LOSS"), "short": ("LOSS", "WIN"),
            "anytime": ("WIN", "LOSS"), "team-first": ("LOSS", "WIN"), "pass-td": ("WIN", "LOSS"),
            "missing": ("WIN", "LOSS"), "zero": ("WIN", "LOSS")})
        self.freeze("older", "NFL", self.start - timedelta(days=14),
                    [priced("first", "first_td", .70)], {"first": ("WIN", "LOSS")})

        publish(self.state, self.site)

        index = read_json(self.site / "data/results.json")
        nfl = index["prop_records"]["NFL"]
        main = nfl["main"]
        self.assertEqual((nfl["total"]["wins"], nfl["total"]["losses"]), (6, 3))
        self.assertEqual((main["total"]["wins"], main["total"]["losses"]), (1, 1))
        self.assertEqual(main["by_tier"]["CAUTION"], counts(losses=1, good_skips=1))
        self.assertEqual(main["by_tier"]["PLAY"], counts(wins=1))
        self.assertEqual(len(nfl["archive_paths"]), 2)
        self.assertEqual(main["archive_paths"], nfl["archive_paths"][:1])
        families = {stat["family"]: stat for stat in main["stats"]}
        self.assertTrue({"first_td", "team_first_td", "touchdowns_scored"}.isdisjoint(families))
        self.assertEqual(families["passing_tds"]["total"], counts(wins=1))
        self.assertEqual(families["receiving_yards"]["total"], counts())
        signals = index["result_signals"]["NFL"]["props"]
        self.assertEqual(signals["negative_edge_favorite"]["main"]["total"], counts(losses=1, good_skips=1))
        self.assertEqual(signals["positive_edge_underdog"]["main"]["total"], counts(wins=2, losses=1))
        recent, older = [read_json(self.site / path)["games"][0]["rows"] for path in nfl["archive_paths"]]
        self.assertEqual(len(recent), 16)
        self.assertEqual([row["grade"] for row in older], ["WIN", "LOSS"])


if __name__ == "__main__":
    unittest.main()
