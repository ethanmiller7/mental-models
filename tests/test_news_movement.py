from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pipeline.common import stamp
from pipeline.ledger.journal import Journal
from pipeline.ledger.news_movement import news_movement
from pipeline.ledger.observations import event_observation, news_observation, observation_summary


class BeforeTheNewsTests(unittest.TestCase):
    start = datetime(2026, 12, 5, 23, tzinfo=timezone.utc)
    source = "https://official.nba.com/game-day-report.pdf"

    def setUp(self):
        self.market = {"id": "winner", "slug": "main-winner", "family": "moneyline", "category": "game_lines",
                       "sides": [{"key": "away", "long": False, "model": .35},
                                 {"key": "home", "long": True, "model": .65}]}
        self.game = {"id": "game", "sport": "NBA", "start": stamp(self.start), "status": "upcoming",
                     "away": {"id": "AW", "name": "Away Club"}, "home": {"id": "HM", "name": "Home Club"},
                     "markets": [self.market]}

    def before(self, offset):
        return self.start - timedelta(minutes=offset)

    def availability(self, posted, status="Out", source=None):
        return {"injury_coverage": {"state": "official"}, "injuries": [
            {"id": "player", "team_id": "AW", "name": "Starter Smith", "status": status,
             "source": source or self.source, "reported_at": stamp(self.before(posted))},
        ]}

    def priced(self, midpoint, market=None, source=None):
        quote = {"status": "two_sided", "bid": midpoint - .01, "ask": midpoint + .01}
        if source is not None:
            quote["source_at"] = stamp(self.before(source))
        return {**(market or self.market), "quote": quote}

    def observation(self, offset, midpoint, conditions=None, *, model=None, market=None, source=None, ready_offset=None):
        offered = self.priced(midpoint, market, source)
        quoted, conditions_at = self.before(offset), self.before(offset) + timedelta(seconds=10)
        forecast = (conditions_at, self.before(ready_offset) if ready_offset is not None else
                    conditions_at + timedelta(seconds=20),
                    {"markets": [offered], "projection": {"away_win": model, "home_win": 1 - model}}) if model is not None else None
        return news_observation(self.game, [offered], quoted, conditions, conditions_at, forecast,
                                cutoff=self.before(15))

    def test_uses_actual_publication_and_the_model_from_a_run_that_saw_the_news(self):
        before = self.observation(48, .52, self.availability(75, "Questionable"), model=.46)
        unconsumed = self.observation(39, .55, model=.42)
        after = self.observation(36, .60, self.availability(40), model=.39)
        duplicate = self.observation(30, .61, self.availability(33), model=.38)
        event, = news_movement(self.game, None, [after, duplicate, before, unconsumed])["events"]

        self.assertEqual(event["team"], "Away Club")
        self.assertEqual(event["reported_at"], stamp(self.before(40)))
        self.assertEqual(event["seen_at"], stamp(self.before(36) + timedelta(seconds=10)))
        self.assertEqual(event["model"], {"before": {"at": stamp(self.before(48) + timedelta(seconds=30)),
                                                     "probability": .46},
                                          "after": {"at": stamp(self.before(36) + timedelta(seconds=30)),
                                                    "probability": .39}})
        self.assertEqual(event["polymarket"], {"before": {"at": stamp(self.before(48)), "probability": .48},
                                               "after": {"at": stamp(self.before(39)), "probability": .45}})

    def test_does_not_use_an_unrelated_contract_or_a_prenews_price_downloaded_later(self):
        newer_contract = {**self.market, "slug": "replacement-winner", "id": "another"}
        before = self.observation(74, .52, model=.46)
        stale = self.observation(49, .58, self.availability(51), source=65)
        changed = self.observation(44, .67, self.availability(51), market=newer_contract, model=.31)
        event, = news_movement(self.game, None, [before, stale, changed])["events"]

        self.assertEqual(event["model"]["before"]["probability"], .46)
        self.assertEqual(event["polymarket"]["before"]["probability"], .48)
        self.assertIsNone(event["model"]["after"])
        self.assertIsNone(event["polymarket"]["after"])

    def test_late_website_news_retains_real_market_move_and_never_creates_after_model(self):
        locked = {"status": "FROZEN", "scheduled_start": self.game["start"],
                  "cutoff": stamp(self.before(15)), "game": self.game}
        before = self.observation(23, .51, model=.47)
        published = self.observation(11, .53, self.availability(11, "Inactive", "https://www.nfl.com/news/inactives"))
        after = self.observation(7, .55, model=.44)
        poststart = self.observation(3, .58)
        game = {**self.game, "actual_start": stamp(self.before(5))}
        self.assertNotIn("model", after)
        event, = news_movement(game, locked, [before, published, after, poststart])["events"]

        self.assertTrue(event["forecast_locked"])
        self.assertIsNone(event["reported_at"])
        self.assertEqual(event["reference_at"], stamp(self.before(11) + timedelta(seconds=10)))
        self.assertEqual(event["model"]["before"]["probability"], .47)
        self.assertIsNone(event["model"]["after"])
        self.assertEqual(event["polymarket"]["before"]["probability"], .47)
        self.assertEqual(event["polymarket"]["after"]["probability"], .45)

    def test_older_observations_can_supply_market_prices_without_inventing_model_values(self):
        before = event_observation(self.game, [self.priced(.49)], self.before(59), {}, self.before(58))
        after = event_observation(self.game, [self.priced(.56)], self.before(29), self.availability(40),
                                  self.before(28), self.before(28), self.before(27))
        event, = news_movement(self.game, None, [before, after])["events"]

        self.assertEqual(event["model"], {"before": None, "after": None})
        self.assertEqual(event["polymarket"]["before"]["probability"], .51)
        self.assertEqual(event["polymarket"]["after"]["probability"], .44)

    def test_news_observations_are_append_only_and_keep_research_windows_unchanged(self):
        row = self.observation(160, .49, self.availability(161), model=.48)
        with TemporaryDirectory() as state:
            journal = Journal(Path(state))
            archived = journal.record_observation(self.game, row)
            self.assertEqual(journal.record_observation(self.game, {**row, "markets": {}}), archived)
            observations = list(journal.scan_observations())
        self.assertEqual(observations, [archived])
        self.assertEqual(observation_summary(observations, []), {})
        self.assertEqual(archived["model"]["probabilities"]["away"], .48)


if __name__ == "__main__":
    unittest.main()
