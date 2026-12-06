from datetime import datetime, timezone
import json
from unittest import TestCase
from unittest.mock import patch

from pipeline.common import SourceError
from pipeline.sources.nfl_starters import fetch_confirmed_starters


INDEX = "https://www.azcardinals.com/news/"
REPORT = "https://www.azcardinals.com/news/injury-report-week-13-vs-eagles"
REVISION = "https://www.azcardinals.com/news/quarterback-update-week-13-vs-eagles"
PUBLISHED = "2026-12-04T21:24:00Z"
UPDATED = "2026-12-04T21:26:32.781Z"
OBSERVED = datetime(2026, 12, 6, 20, 34, 30, tzinfo=timezone.utc)
CUTOFF = datetime(2026, 12, 6, 20, 50, tzinfo=timezone.utc)
GAME = {"id": "401873104", "sport": "NFL", "season_type": 2, "status": "upcoming", "season": 2026,
        "week": 13, "start": "2026-12-06T21:05:00Z", "home": {"id": "22", "abbr": "ARI"},
        "away": {"id": "21", "abbr": "PHI"}}


def article(body, *, url=REPORT, headline="Injury Report: Week 13 vs Eagles", published=PUBLISHED, updated=UPDATED):
    item = {"@type": "NewsArticle", "url": url, "headline": headline, "articleBody": body,
            "datePublished": published, "dateModified": updated}
    return '<html><script type="application/ld+json">' + json.dumps(item) + "</script></html>"


class StubHttp:
    def __init__(self, body=None, *, extra=None, links=None):
        self.urls = []
        self.responses = {
            INDEX: links if links is not None else f'<a href="{REPORT}">Week 13 vs Eagles</a>',
            REPORT: body if body is not None else article("Kedon Slovis will get the start at quarterback."),
            **(extra or {}),
        }

    def get_text(self, url, *, timeout, retry, headers):
        assert headers.get("Accept", "").startswith("text/html")
        self.urls.append((url, timeout, retry))
        if url not in self.responses:
            raise SourceError("No article")
        return self.responses[url]


class ConfirmedNflStarterTests(TestCase):
    @patch("pipeline.sources.nfl_starters.now", return_value=OBSERVED)
    def test_official_cardinals_qb_article_yields_auditable_pregame_starter(self, _):
        http = StubHttp()
        self.assertEqual(fetch_confirmed_starters(http, GAME, CUTOFF), [{
            "name": "Kedon Slovis", "team_id": "22", "game_id": "401873104",
            "scheduled_start": "2026-12-06T21:05:00Z", "source": REPORT,
            "published_at": "2026-12-04T21:24:00+00:00", "updated_at": "2026-12-04T21:26:32.781000+00:00",
            "observed_at": OBSERVED.isoformat(),
        }])
        self.assertTrue(all(timeout > 0 and not retry for _, timeout, retry in http.urls))

    @patch("pipeline.sources.nfl_starters.now", return_value=OBSERVED)
    def test_drops_speculation_and_conditional_starts(self, _):
        for body in ("Kedon Slovis is expected to start at quarterback.",
                     "Kedon Slovis will start at quarterback if another quarterback is sidelined.",
                     "Kedon Slovis reportedly will start at quarterback."):
            with self.subTest(body=body):
                self.assertEqual(fetch_confirmed_starters(StubHttp(article(body)), GAME, CUTOFF), [])

    @patch("pipeline.sources.nfl_starters.now", return_value=OBSERVED)
    def test_new_report_withdraws_old_confirmation(self, _):
        newer = article("Kedon Slovis will not start at quarterback.", url=REVISION,
                        published="2026-12-06T19:10:00Z", updated="2026-12-06T19:10:30Z")
        links = f'<a href="{REPORT}">Injury report</a><a href="{REVISION}">Quarterback report</a>'
        self.assertEqual(fetch_confirmed_starters(StubHttp(extra={REVISION: newer}, links=links), GAME, CUTOFF), [])

    @patch("pipeline.sources.nfl_starters.now", return_value=OBSERVED)
    def test_wrong_week_external_document_and_uncertain_timestamps_are_ignored(self, _):
        body = "Kedon Slovis will get the start at quarterback."
        wrong = "https://www.azcardinals.com/news/quarterback-update-week-12-vs-eagles"
        external = "https://example.net/news/quarterback-update-week-13-vs-eagles"
        links = f'<a href="{wrong}">Week 12 vs Eagles</a><a href="{external}">Week 13 vs Eagles</a>'
        http = StubHttp(article(body, updated=""), links=links,
                        extra={wrong: article(body, url=wrong), external: article(body, url=external)})
        self.assertEqual(fetch_confirmed_starters(http, GAME, CUTOFF), [])
        self.assertNotIn(wrong, [url for url, _, _ in http.urls])
        self.assertNotIn(external, [url for url, _, _ in http.urls])
        for time in ("2026-12-06T20:35:00Z", "2026-12-04T21:26:32", ""):
            with self.subTest(updated=time):
                self.assertEqual(fetch_confirmed_starters(StubHttp(article(body, updated=time)), GAME, CUTOFF), [])

    @patch("pipeline.sources.nfl_starters.now", return_value=OBSERVED)
    def test_exact_matchup_report_remains_discoverable_after_leaving_index(self, _):
        evidence = fetch_confirmed_starters(StubHttp(links="<html>No matchup link</html>"), GAME, CUTOFF)
        self.assertEqual([record["source"] for record in evidence], [REPORT])

    @patch("pipeline.sources.nfl_starters.now", return_value=OBSERVED)
    def test_rejects_expired_capture_and_unknown_matchup(self, _):
        http = StubHttp()
        self.assertEqual(fetch_confirmed_starters(http, GAME, datetime(2026, 12, 6, 20, 34, tzinfo=timezone.utc)), [])
        self.assertEqual(fetch_confirmed_starters(http, {**GAME, "away": {"id": "9999"}}, CUTOFF), [])
        self.assertEqual(http.urls, [])
