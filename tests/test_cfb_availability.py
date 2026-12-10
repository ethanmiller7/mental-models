from copy import deepcopy
from datetime import timedelta
import unittest
from unittest.mock import Mock, patch

from pipeline.common import SourceError, instant
from pipeline.sources.availability import _entry
from pipeline.sources.cfb_availability import CFP_REPORTS, CFP_WIDGET_REPORTS, cfp_availability, parse_cfp_availability


class CfpAvailabilityTests(unittest.TestCase):
    kickoff = "2025-12-20T17:00:00Z"
    cutoff = instant("2025-12-20T16:00:00Z")

    def setUp(self):
        self.game = {
            "id": "401779841", "sport": "CFB", "season_type": 3, "start": self.kickoff,
            "away": {"id": "2390", "name": "Miami Hurricanes", "location": "Miami", "abbr": "MIA"},
            "home": {"id": "245", "name": "Texas A&M Aggies", "location": "Texas A&M", "abbr": "TA&M"},
        }
        # The fixture and kickoff are real. This payload models the public
        # widget's schema and exercise times for a reproducible parser test.
        self.report = {
            "ReportType": "Gameday Report", "publishDate": "2025-12-20", "postedTime": "09:30",
            "footer": {"date": "2025-12-20", "time": "11:00"},
            "games": [
                {"teamName": "#7 Texas A&M", "rows": [{"name": "#8 Sample Back", "status": "Available"}]},
                {"teamName": "#10 Miami (FL)", "rows": [{"name": "LB #9 Sample Linebacker", "status": "Out"}]},
            ],
        }

    def parse(self, reports, *, game=None, cutoff=None):
        return parse_cfp_availability(reports, game or self.game, cutoff or self.cutoff, entry_factory=_entry)

    def test_newest_report_matches_ranked_teams_and_central_clocks(self):
        old = deepcopy(self.report)
        old.update(ReportType="Initial Report", publishDate="2025-12-17", postedTime="19:10")
        old["games"][0]["rows"][0]["status"] = "Questionable"
        rows, coverage = self.parse({"first": old, "game_day": self.report})
        self.assertEqual(coverage["state"], "official")
        self.assertEqual(coverage["reported_at"], "2025-12-20T15:30:00Z")
        self.assertEqual(coverage["covered_team_ids"], ["2390", "245"])
        names = {row["name"]: row for row in rows}
        self.assertEqual(names["Sample Linebacker"]["play_probability"], 0)
        self.assertEqual(names["Sample Back"]["status"], "Available")
        self.assertEqual(names["Sample Back"]["source"], CFP_REPORTS)

    def test_pending_future_stale_and_wrong_opponent_are_excluded(self):
        pending = {**self.report, "ReportType": "Report Pending"}
        dated_future = {**self.report, "postedTime": "10:30"}
        stale = {**self.report, "publishDate": "2025-12-14"}
        later_kickoff = {**self.report, "footer": {"date": "2025-12-20", "time": "11:45"}}
        wrong = deepcopy(self.report)
        wrong["games"][1].update(teamName="Miami (OH)", teamDisplayName="Miami")
        self.assertIsNone(self.parse(dict(pending=pending, newer=dated_future, stale=stale,
                                         later=later_kickoff, wrong=wrong)))
        self.assertIsNone(self.parse({"posted": self.report}, cutoff=instant(self.kickoff)))

    def test_conflicting_same_timestamp_reports_are_not_chosen_arbitrarily(self):
        conflict = deepcopy(self.report)
        conflict["games"][0]["rows"][0]["status"] = "Out"
        self.assertIsNone(self.parse({"one": self.report, "two": conflict}))

    def test_conflicted_player_left_unresolved_with_partial_report(self):
        report = deepcopy(self.report)
        roster = report["games"][0]["rows"]
        roster.extend([{"name": "#8 Sample Back", "status": "Out"},
                       {"name": "#8 Sample Back", "status": "Available"}])
        rows, coverage = self.parse({"posted": report})
        self.assertEqual([row["name"] for row in rows], ["Sample Linebacker"])
        self.assertEqual(coverage["state"], "partial")
        self.assertEqual(coverage["unparsed_rows"], 2)

    def test_regular_season_skips_widget_and_supported_request_records_observation(self):
        client = Mock()
        client.get_json.return_value = {"posted": self.report}
        game = {**self.game, "season_type": 2}
        self.assertIsNone(cfp_availability(client, game, self.cutoff, entry_factory=_entry))
        self.assertIsNone(cfp_availability(client, self.game, self.cutoff - timedelta(days=5), entry_factory=_entry))
        client.get_json.assert_not_called()
        with patch("pipeline.sources.cfb_availability.now", return_value=self.cutoff):
            rows, coverage = cfp_availability(client, self.game, self.cutoff, entry_factory=_entry)
            self.assertEqual(coverage["observed_at"], "2025-12-20T16:00:00Z")
            self.assertEqual(rows[0]["observed_at"], "2025-12-20T16:00:00Z")
        client.get_json.assert_called_once_with(CFP_WIDGET_REPORTS, timeout=7, retry=False)

    def test_source_unavailable_yields_to_other_sources(self):
        client = Mock()
        client.get_json.side_effect = SourceError("Public report unavailable")
        self.assertIsNone(cfp_availability(client, self.game, self.cutoff, entry_factory=_entry))
