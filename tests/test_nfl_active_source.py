from datetime import datetime, timezone
import json
from unittest import TestCase
from unittest.mock import patch

from pipeline.common import SourceError
from pipeline.sources.nfl_starters import fetch_confirmed_actives, fetch_nfl_role_evidence


CHARGERS = "https://www.chargers.com/news/"
CHARGERS_REPORT = CHARGERS + "buccaneers-justin-herbert-inactives-week-13-2026"
PACKERS = "https://www.packers.com/news/"
PACKERS_REPORT = PACKERS + "packers-saints-inactives-dec-6-2026"
STARTER_REPORT = CHARGERS + "quarterback-report-week-13-vs-buccaneers"
LATE_REPORT = CHARGERS + "update-buccaneers-inactives-week-13-2026"
OBSERVED = datetime(2026, 12, 6, 17, 30, tzinfo=timezone.utc)
CUTOFF = datetime(2026, 12, 6, 17, 45, tzinfo=timezone.utc)
CHARGERS_GAME = {"id": "401873101", "sport": "NFL", "season_type": 2, "status": "upcoming", "week": 13,
                 "start": "2026-12-06T18:00:00Z", "home": {"id": "27"}, "away": {"id": "24"}}
PACKERS_GAME = {**CHARGERS_GAME, "id": "401873099", "home": {"id": "18"}, "away": {"id": "9"}}


def article(url, body, *, headline="Chargers-Buccaneers Week 13 inactives", description="",
            published="2026-12-06T16:32:00Z", updated="2026-12-06T16:36:00Z"):
    item = {"@type": "NewsArticle", "url": url, "headline": headline,
            "articleBody": body, "description": description, "datePublished": published, "dateModified": updated}
    return '<script type="application/ld+json">' + json.dumps(item) + '</script>'


class StubHttp:
    def __init__(self, sources):
        self.sources = sources
        self.urls = []

    def get_text(self, url, *, timeout, retry, headers):
        assert timeout > 0 and not retry and headers["Accept"].startswith("text/html")
        self.urls.append(url)
        if url not in self.sources:
            raise SourceError("No report")
        return self.sources[url]


@patch("pipeline.sources.nfl_starters.now", return_value=OBSERVED)
class ConfirmedNflActiveTests(TestCase):
    def test_explicit_chargers_active_names_with_positions_and_injury_notes(self, _):
        http = StubHttp({CHARGERS: f'<a href="{CHARGERS_REPORT}">Week 13 Buccaneers Inactives</a>',
                         CHARGERS_REPORT: article(CHARGERS_REPORT, "Justin Herbert is officially active. "
                                                   "Tre’ Harris (back) and David Njoku (shoulder) are both active. "
                                                   "Bud Dupree is inactive.")})
        rows = fetch_confirmed_actives(http, CHARGERS_GAME, CUTOFF)
        self.assertEqual({r["name"] for r in rows}, {"Justin Herbert", "Tre’ Harris", "David Njoku"})
        self.assertTrue(all(row["source"] == CHARGERS_REPORT and row["team_id"] == "24"
                            and row["game_id"] == "401873101" and row["scheduled_start"] == "2026-12-06T18:00:00Z"
                            and row["observed_at"] == OBSERVED.isoformat() for row in rows))

    def test_game_day_article_found_even_if_omitted_from_club_news_index(self, _):
        http = StubHttp({PACKERS: "<html>No direct link</html>", PACKERS_REPORT: article(
            PACKERS_REPORT, "For the Packers' Week 13 game against the Saints, today's inactive list is below.",
            headline="WRs Christian Watson, Matthew Golden both active | Packers-Saints inactive list",
            description="RB Josh Jacobs also will play, but G Kevin Zeitler will not.")})
        rows = fetch_confirmed_actives(http, PACKERS_GAME, CUTOFF)
        self.assertEqual({r["name"] for r in rows}, {"Christian Watson", "Matthew Golden", "Josh Jacobs"})
        self.assertTrue(all(r["source"] == PACKERS_REPORT and r["team_id"] == "9" for r in rows))

    def test_no_inference_from_absence_or_ambiguous_or_retroactive_wording(self, _):
        for text in ("Justin Herbert was active last week. Herbert is questionable today.",
                     "Justin Herbert and several others are active.",
                     "Justin Herbert will play if he clears protocol.", "Is Justin Herbert active?",
                     "Justin Herbert is active for the Buccaneers.", "Tom Brady is not active.",
                     "Chargers inactives: Bud Dupree and Jake Browning."):
            with self.subTest(text=text):
                http = StubHttp({CHARGERS: f'<a href="{CHARGERS_REPORT}">Week 13 Buccaneers Inactives</a>',
                                 CHARGERS_REPORT: article(CHARGERS_REPORT, text)})
                self.assertEqual(fetch_confirmed_actives(http, CHARGERS_GAME, CUTOFF), [])

    def test_rejects_wrong_matchup_earlier_days_and_post_observation_revisions(self, _):
        base = {CHARGERS: f'<a href="{CHARGERS_REPORT}">Week 13 Buccaneers Inactives</a>'}
        for changes in ({"headline": "Chargers-Raiders Week 12 inactives"},
                        {"published": "2026-12-04T21:24:00Z", "updated": "2026-12-04T21:26:32Z"},
                        {"updated": "2026-12-06T17:30:01Z"}, {"updated": "2026-12-06T16:36:00"}):
            with self.subTest(changes=changes):
                http = StubHttp({**base, CHARGERS_REPORT: article(CHARGERS_REPORT, "Justin Herbert will play.", **changes)})
                self.assertEqual(fetch_confirmed_actives(http, CHARGERS_GAME, CUTOFF), [])

    def test_later_explicit_inactive_retracts_confirmation(self, _):
        links = f'<a href="{CHARGERS_REPORT}">Original</a><a href="{LATE_REPORT}">Updated Week 13</a>'
        http = StubHttp({CHARGERS: links,
                         CHARGERS_REPORT: article(CHARGERS_REPORT, "Justin Herbert is active."),
                         LATE_REPORT: article(LATE_REPORT, "Justin Herbert has been ruled out.",
                                              published="2026-12-06T17:10:00Z", updated="2026-12-06T17:10:00Z")})
        self.assertEqual(fetch_confirmed_actives(http, CHARGERS_GAME, CUTOFF), [])

    def test_combined_role_confirmation_reads_evidence_once_per_club(self, _):
        link = f'<a href="{STARTER_REPORT}">Quarterback news</a><a href="{CHARGERS_REPORT}">Inactives</a>'
        http = StubHttp({CHARGERS: link,
                         STARTER_REPORT: article(STARTER_REPORT, "Justin Herbert will start at quarterback.",
                                                 published="2026-12-04T20:00:00Z", updated="2026-12-04T20:00:00Z"),
                         CHARGERS_REPORT: article(CHARGERS_REPORT, "Justin Herbert is active.")})
        roles = fetch_nfl_role_evidence(http, CHARGERS_GAME, CUTOFF)
        self.assertEqual([r["name"] for r in roles["starters"]], ["Justin Herbert"])
        self.assertEqual([r["name"] for r in roles["actives"]], ["Justin Herbert"])
        self.assertEqual(http.urls.count(CHARGERS), 1)
        self.assertEqual(http.urls.count(CHARGERS_REPORT), 1)
