import json
from datetime import timedelta
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from pipeline.common import SourceError, instant
from pipeline.sources.weather import FALCONS_GAMEDAY, Weather


class FalconsRoofTests(TestCase):
    def setUp(self):
        cache = self.enterContext(TemporaryDirectory())
        self.client = Mock()
        self.weather = Weather(self.client, cache, {})
        self.game = {
            "sport": "NFL", "start": "2026-12-06T18:00:00Z", "source": "scoreboard",
            "home": {"abbr": "ATL", "name": "Atlanta Falcons"},
            "away": {"abbr": "DET", "name": "Detroit Lions"},
            "venue": {"name": "Mercedes-Benz Stadium", "indoor": True},
        }
        self.clock = self.enterContext(patch("pipeline.sources.weather.now"))
        self.clock.return_value = instant(self.game["start"]) - timedelta(minutes=90)

    def official_page(self, *, roof="CLOSED", **event_fields):
        event = {
            "@type": "SportsEvent", "startDate": "2026-12-06T13:00:00.000-05:00",
            "homeTeam": {"name": "Atlanta Falcons"}, "awayTeam": {"name": "Detroit Lions"},
            "location": {"name": "Mercedes-Benz Stadium"}, **event_fields,
        }
        return (
            f'<script type="application/ld+json">{json.dumps(event)}</script>'
            '<div class="events_feature_details_label">Roof Status</div>'
            f'<div class="events_feature_details_dt">{roof}</div>'
        )

    def test_verified_closed_roof_uses_stadium_source(self):
        self.client.get_text.return_value = self.official_page()
        result = self.weather.for_game(self.game)
        url = FALCONS_GAMEDAY + "detroit-lions"
        self.assertEqual(result["roof"], "Closed")
        self.assertEqual(result["source"], url)
        self.assertFalse(result["outdoor"])
        self.client.get_text.assert_called_once_with(url, timeout=5, retry=False)
        self.client.get_json.assert_not_called()

    def test_mismatched_or_unconfirmed_event_leaves_roof_unknown(self):
        pages = (
            self.official_page(startDate="2025-12-06T18:00:00Z"),
            self.official_page(awayTeam={"name": "Chicago Bears"}),
            self.official_page(location={"name": "Ford Field"}),
            self.official_page(roof="TBD"),
        )
        for page in pages:
            with self.subTest(page=page):
                self.client.get_text.return_value = page
                self.assertEqual(self.weather.for_game(self.game)["roof"], "Unknown")
        self.client.get_text.side_effect = SourceError("source unavailable")
        self.assertEqual(self.weather.for_game(self.game)["roof"], "Unknown")

    def test_lookup_does_not_run_for_other_venues_or_before_pregame(self):
        self.clock.return_value -= timedelta(hours=4)
        self.assertEqual(self.weather.for_game(self.game)["roof"], "Unknown")
        self.clock.return_value += timedelta(hours=4)
        game = {**self.game, "venue": {"name": "Caesars Superdome", "indoor": True}}
        self.assertEqual(self.weather.for_game(game)["roof"], "Closed")
        self.client.get_text.assert_not_called()
