from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from pipeline.common import instant, read_json, stamp, write_json
from pipeline.nuggets.fixtures import NBA_OFFICIAL, collect


class NuggetFixtureCollectionTests(unittest.TestCase):
    observed = instant("2026-12-07T15:00:00Z")
    nba = {"sport": "NBA", "id": "late", "start": "2026-12-08T01:00:00Z", "status": "upcoming",
           "away": {"id": "14", "name": "Miami Heat", "location": "Miami"},
           "home": {"id": "11", "name": "Indiana Pacers", "location": "Indiana"}}

    @staticmethod
    def assignments():
        return ("<h1>NBA Referee Assignments</h1><div class='entry-meta'>December 7, 2026</div>"
                "<table><tr><td>Miami @ Indiana</td><td>A. Official (#5)</td>"
                "<td>B. Official (#6)</td><td>C. Official (#9)</td></tr>"
                "<tr><td>Chicago @ Atlanta</td><td>D. Official (#7)</td>"
                "<td>E. Official (#3)</td><td>F. Official (#2)</td></tr></table>")

    def test_same_day_crews_outside_window_and_summaries_only_inside_window(self):
        near = {**self.nba, "id": "near", "start": "2026-12-07T16:00:00Z",
                "away": {"id": "4", "name": "Chicago Bulls", "location": "Chicago"},
                "home": {"id": "1", "name": "Atlanta Hawks", "location": "Atlanta"}}
        next_day = {**self.nba, "id": "next", "start": "2026-12-09T01:00:00Z"}
        already_started = {**near, "id": "started", "actual_start": "2026-12-07T14:59:00Z"}
        fixture = {"id": near["id"], "date": near["start"], "status": {"type": {"state": "pre"}},
                   "competitors": [{"homeAway": side, "team": near[side]} for side in ("away", "home")]}
        network = Mock()
        network.get_json.return_value = {"header": {"competitions": [fixture]}, "gameInfo": {"venue": {"id": "9"}}}
        network.get_text.return_value = self.assignments()
        with TemporaryDirectory() as tmp:
            state = Path(tmp)
            write_json(state / "working" / "slate.json", {"games": [self.nba, near, next_day, already_started]})
            self.assertEqual(collect(state, http=network, clock=lambda: self.observed), 2)
            cached = read_json(state / "cache" / "nugget-fixtures.json")
        network.get_json.assert_called_once()
        self.assertEqual(network.get_json.call_args.kwargs["params"], {"event": "near"})
        network.get_text.assert_called_once_with(NBA_OFFICIAL, timeout=4, retry=False)
        self.assertEqual(set(cached), {"NBA:late", "NBA:near"})
        self.assertEqual(cached["NBA:near"]["venue"]["id"], "9")
        self.assertTrue(cached["NBA:near"]["source"].endswith("?event=near"))
        self.assertEqual(cached["NBA:near"]["officials"][0]["source"], NBA_OFFICIAL)
        self.assertEqual(cached["NBA:late"]["officials"][0]["game_id"], "late")
        self.assertEqual(cached["NBA:late"]["officials"][0]["scheduled_start"], self.nba["start"])

    def test_empty_assignment_page_keeps_only_fresh_exact_fixture_evidence(self):
        network = Mock()
        incomplete = self.assignments().replace("C. Official (#9)", "(#9)")
        network.get_text.side_effect = [self.assignments(), incomplete, "", ""]
        with TemporaryDirectory() as tmp:
            state = Path(tmp)
            slate = state / "working" / "slate.json"
            cache = state / "cache" / "nugget-fixtures.json"
            write_json(slate, {"games": [self.nba]})
            collect(state, http=network, clock=lambda: self.observed)
            initial = read_json(cache)
            collect(state, http=network, clock=lambda: self.observed + timedelta(minutes=10))
            self.assertEqual(read_json(cache), initial)
            write_json(slate, {"games": [{**self.nba, "start": "2026-12-08T02:00:00Z"}]})
            collect(state, http=network, clock=lambda: self.observed + timedelta(minutes=12))
            self.assertEqual(read_json(cache), {})
            write_json(slate, {"games": [self.nba]})
            write_json(cache, initial)
            collect(state, http=network, clock=lambda: self.observed + timedelta(minutes=26))
            self.assertEqual(read_json(cache), {})

    def test_college_population_reuses_fresh_observation_and_expires_on_failure(self):
        game = {**self.nba, "sport": "CBB", "season": 2026}
        prefix = "https://sports.core.api.espn.com/v2/sports/basketball/leagues/mens-college-basketball/seasons/2026/teams/"
        network = Mock()
        network.get_json.side_effect = [{"pageCount": 1, "count": 100,
                                         "items": [{"$ref": f"{prefix}{i}"} for i in range(1, 101)]},
                                        TimeoutError("temporary failure")]
        with TemporaryDirectory() as tmp:
            state = Path(tmp)
            cache = state / "cache" / "nugget-populations.json"
            write_json(state / "working" / "slate.json", {"games": [game]})
            collect(state, http=network, clock=lambda: self.observed)
            fresh = read_json(cache)
            self.assertEqual(fresh["CBB:2026"]["observed_at"], stamp(self.observed))
            self.assertEqual(network.get_json.call_args.kwargs["timeout"], 8)
            self.assertFalse(network.get_json.call_args.kwargs["retry"])
            collect(state, http=network, clock=lambda: self.observed + timedelta(minutes=10))
            self.assertEqual(read_json(cache), fresh)
            network.get_json.assert_called_once()
            collect(state, http=network, clock=lambda: self.observed + timedelta(minutes=26))
            self.assertEqual(read_json(cache), {})
            self.assertEqual(network.get_json.call_count, 2)


if __name__ == "__main__":
    unittest.main()
