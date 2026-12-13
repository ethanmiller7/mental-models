from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import unittest
from unittest.mock import Mock, patch

from pipeline.common import SourceError, instant
from pipeline.sources.availability import Availability, _entry
from pipeline.sources.college_availability import CONFERENCE_REPORTS, match_conference_report
from pipeline.sources.sports import _team_side


class CollegeAvailabilityTests(unittest.TestCase):
    def setUp(self):
        self.game = {
            "sport": "WCBB", "start": "2026-12-11T00:00:00Z",
            "away": {"id": "2086", "name": "Butler Bulldogs", "location": "Butler", "conference_id": "4"},
            "home": {"id": "305", "name": "DePaul Blue Demons", "location": "DePaul", "conference_id": "4"},
        }
        self.cutoff = instant("2026-12-10T23:45:00Z")
        self.feed = CONFERENCE_REPORTS["WCBB"]["4"]
        self.report = {
            "ReportType": "Gameday Report", "publishDate": "2026-12-10", "postedTime": "16:00",
            "footer": {"date": "2026-12-10", "time": "19:00"},
            "games": [
                {"teamName": "Butler", "rows": [{"name": "#23 Example Player", "status": "Out"},
                                                 {"name": "#19 Named Teammate", "status": "Available"}]},
                {"teamName": "DePaul", "rows": []},
            ],
        }

    def test_public_big_east_report_preserves_named_statuses(self):
        adapter = Availability(None)
        with patch("pipeline.sources.availability.load_conference_report", return_value={"match": self.report}) as load:
            rows, coverage = adapter._college(self.game, self.cutoff)
        load.assert_called_once_with(self.feed)
        self.assertEqual([(row["name"], row["status"], row["team_id"]) for row in rows],
                         [("Example Player", "Out", "2086"), ("Named Teammate", "Available", "2086")])
        self.assertEqual(coverage["state"], "official")
        self.assertEqual(coverage["reported_at"], "2026-12-10T21:00:00Z")
        self.assertEqual(coverage["covered_team_ids"], ["2086", "305"])

    def test_two_explicit_empty_team_reports_are_verified(self):
        adapter = Availability(None)
        for team in self.report["games"]:
            team["rows"] = []
        with patch("pipeline.sources.availability.load_conference_report", return_value={"match": self.report}):
            rows, coverage = adapter._college(self.game, self.cutoff)
        self.assertEqual(rows, [])
        self.assertEqual(coverage["state"], "official")
        self.assertEqual(coverage["covered_team_ids"], ["2086", "305"])

    def test_pending_expected_timestamp_and_different_kickoff_do_not_verify(self):
        distinct_kickoff = {**self.report, "footer": {"date": "2026-12-10", "time": "19:15"}}
        for report in (
            {**self.report, "ReportType": "Report Pending"},
            distinct_kickoff,
            {**self.report, "postedTime": "18:46"},
            {**self.report, "games": [*self.report["games"][:1], {"teamName": "Other School", "rows": []}]},
        ):
            with self.subTest(report=report):
                self.assertIsNone(match_conference_report({"match": report}, self.game, self.cutoff, self.feed.timezone))

    def test_unknown_status_or_conflicting_named_status_does_not_verify_full_coverage(self):
        adapter = Availability(None)
        self.report["games"][0]["rows"].extend([
            {"name": "#23 Example Player", "status": "Available"},
            {"name": "#9 Other Teammate", "status": "Unrecognized"},
        ])
        with patch("pipeline.sources.availability.load_conference_report", return_value={"match": self.report}):
            rows, coverage = adapter._college(self.game, self.cutoff)
        self.assertEqual([row["name"] for row in rows], ["Named Teammate"])
        self.assertEqual(coverage["state"], "partial")
        self.assertEqual(coverage["covered_team_ids"], ["305"])

    def test_conflicting_reports_at_same_timestamp_are_dropped(self):
        second = deepcopy(self.report)
        second["games"][0]["rows"][0]["status"] = "Available"
        self.assertIsNone(match_conference_report({"one": self.report, "two": second}, self.game, self.cutoff, "ET"))

    def test_conference_feed_cache_uses_one_fetch_then_refreshes_and_distinguishes_outage(self):
        adapter = Availability(None)
        with patch("pipeline.sources.availability.monotonic", return_value=10.0) as clock, \
                patch("pipeline.sources.availability.load_conference_report",
                      side_effect=[{}, SourceError("network temporarily unavailable")]) as load:
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(lambda _: adapter._college(self.game, self.cutoff), range(6)))
            self.assertEqual(load.call_count, 1)
            self.assertEqual({coverage["state"] for _, coverage in results}, {"pending"})
            clock.return_value = 101.0
            self.assertEqual(adapter._college(self.game, self.cutoff)[1]["state"], "unavailable")
            self.assertEqual(adapter._college(self.game, self.cutoff)[1]["state"], "unavailable")
            self.assertEqual(load.call_count, 2)

    def test_nested_scoreboard_conference_ids_use_correct_feeds(self):
        raw = {"conferenceId": "23", "team": {"id": "305", "displayName": "DePaul Blue Demons", "conferenceId": "4"}}
        self.assertEqual(_team_side(raw, "upcoming", college=True)["conference_id"], "4")
        for sport in ("CBB", "WCBB"):
            self.assertEqual(CONFERENCE_REPORTS[sport]["3"].conference, "A10")
            self.assertEqual(CONFERENCE_REPORTS[sport]["4"].conference, "BE")
            self.assertEqual(CONFERENCE_REPORTS[sport]["8"].conference, "B12")
            self.assertEqual(CONFERENCE_REPORTS[sport]["2"].conference, "ACC")
            self.assertEqual(CONFERENCE_REPORTS[sport]["23"].conference, "SEC")
            self.assertEqual(CONFERENCE_REPORTS[sport]["18"].conference, "MVC")

    def test_half_game_absence_preserves_availability_and_limits_participation(self):
        row = _entry("Example Player", "Out - (1st Half)", self.game["home"], self.feed.source,
                     "2026-12-10T22:00:00Z", college=True)
        self.assertEqual(row["play_probability"], 1.0)
        self.assertEqual(row["participation_fraction"], 0.5)

    def test_exact_official_report_joins_unique_same_season_roster_names(self):
        game = {**self.game, "season": 2027}
        client = Mock()
        client.get_json.return_value = {"team": {"id": "2086"}, "season": {"year": 2027}, "athletes": [
            {"id": "100", "displayName": "Example Player"},
            {"id": "101", "displayName": "Named Teammate"}, {"id": "102", "fullName": "Named Teammate"},
        ]}
        adapter = Availability(client)
        with patch("pipeline.sources.availability.load_conference_report", return_value={"match": self.report}), \
                patch("pipeline.sources.availability.now", return_value=self.cutoff):
            result = adapter.for_game(game)
            adapter.for_game(game)
        self.assertEqual({row["name"]: row["id"] for row in result["injuries"]},
                         {"Example Player": "100", "Named Teammate": None})
        client.get_json.assert_called_once_with(
            "https://site.api.espn.com/apis/site/v2/sports/basketball/womens-college-basketball/teams/2086/roster",
            {"season": 2027}, timeout=4, retry=False)

    def test_wrong_season_team_or_shape_does_not_attach_roster_id(self):
        game = {**self.game, "season": 2027}
        for team, season in (({"id": "305"}, {"year": 2027}), ({"id": "2086"}, {"year": 2026}), ("2086", {})):
            client = Mock()
            client.get_json.return_value = {"team": team, "season": season,
                                            "athletes": [{"id": "100", "displayName": "Example Player"}]}
            with patch("pipeline.sources.availability.load_conference_report", return_value={"match": self.report}), \
                    patch("pipeline.sources.availability.now", return_value=self.cutoff):
                result = Availability(client).for_game(game)
            self.assertTrue(all(row["id"] is None for row in result["injuries"]))
