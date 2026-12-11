import unittest

from pipeline.ledger.journal import ledger_rows
from pipeline.stages import _market_view, _rating_cohort, _rating_histories


class OfficialRevisionTests(unittest.TestCase):
    def test_fcs_schedule_is_only_used_for_confirmed_fcs_pair(self):
        def game(away, home, *, augmented=False, season=2026):
            return {"id": f"{season}-{away}-{home}", "away": {"id": away}, "home": {"id": home},
                    "status": "final", "sport": "CFB",
                    "season": season, "fcs_schedule_supplement": augmented}

        fbs = game("fbs", "visitor")
        supplement = [game("mercer", opponent, augmented=True) for opponent in ("id1", "id2", "id3")]
        supplement += [game("montana-st", opponent, augmented=True) for opponent in ("id4", "id5", "id6")]
        matching = game("mercer", "montana-st")
        mixed = game("mercer", "fbs")
        old = game("mercer", "montana-st", season=2025)
        histories, teams = _rating_histories({"CFB": ([fbs, *supplement], None, None)}, [matching, mixed, old])
        self.assertEqual(_rating_cohort(matching, teams), "FCS")
        self.assertEqual(_rating_cohort(mixed, teams), "CFB")
        self.assertEqual(_rating_cohort(old, teams), "CFB")
        self.assertEqual(histories["CFB"], [fbs])
        self.assertEqual(len(histories["FCS"]), 7)

    def test_prop_revision_reaches_frozen_result_without_changing_model_version(self):
        prop = {"id": "m", "label": "Player 2+ threes", "family": "threes", "category": "player_props",
                "sides": [{"key": "yes", "face": .6}, {"key": "no", "face": .4}]}
        values = {"m": {"official_sides": {"yes": .61, "no": .39}, "official_version": "official-player-ensemble-v1",
                         "official_members": {}, "official_revision": "nba-team-opportunities-v1"}}
        market = _market_view(prop, {}, values, {}, "NBA", official=True)
        start = "2026-12-11T23:00:00Z"
        game = {"id": "nba-1", "sport": "NBA", "start": start, "status": "upcoming", "away": {}, "home": {},
                "markets": [market]}
        frozen = {"game": game, "status": "FROZEN", "scheduled_start": start, "date": "2026-12-11",
                  "cutoff": "2026-12-11T22:45:00Z", "captured_at": "2026-12-11T22:33:00Z"}
        rows = ledger_rows(frozen, {}, None)
        self.assertEqual({row["model_version"] for row in rows}, {"official-player-ensemble-v1"})
        self.assertEqual({row["model_revision"] for row in rows}, {"nba-team-opportunities-v1"})
