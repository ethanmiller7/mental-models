from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pipeline.common import read_json, stamp
from pipeline.ledger.journal import Journal
from pipeline.sources.sports import SportsSources
from pipeline.stages import Pipeline


CLOCK = datetime(2026, 12, 5, 18, tzinfo=timezone.utc)
DATE = '20261205'
NEXT_DATE = '20261206'


def event(game_id, start):
    return {
        'id': game_id,
        'competitions': [{
            'startDate': stamp(start),
            'competitors': [
                {'homeAway': 'away', 'team': {'id': 'a', 'name': 'Away'}},
                {'homeAway': 'home', 'team': {'id': 'h', 'name': 'Home'}},
            ],
        }],
    }


class Scoreboards:
    def __init__(self):
        self.primary = event('principal', CLOCK + timedelta(hours=6))
        self.secondary = event('secondary', CLOCK + timedelta(hours=7))
        self.late = event('late', CLOCK + timedelta(hours=11, minutes=30))
        self.missing = None
        self.remove = None

    def get_json(self, url, params):
        if not url.endswith('/college-football/scoreboard'):
            return {'events': []}
        key = params.get('dates'), params.get('groups')
        if key == self.missing:
            raise RuntimeError('temporary scoreboard outage')
        game = {(DATE, 80): self.primary, (DATE, 81): self.secondary,
                (NEXT_DATE, 80): self.late}.get(key)
        return {'events': [game] if game and game['id'] != self.remove else []}


class PartialScoreboardTests(unittest.TestCase):
    def refresh(self, temporary, source, when=CLOCK):
        root = Path(temporary)
        stage = Pipeline(root, sports=SportsSources(source, root / 'cache', {}), clock=lambda: when)
        stage.refresh(forecast_upcoming=False)
        return read_json(stage.slate_path)

    def test_secondary_feed_failure_does_not_delete_published_fixture(self):
        source = Scoreboards()
        with TemporaryDirectory() as temporary:
            initial = self.refresh(temporary, source)
            self.assertEqual({game['id'] for game in initial['games']}, {'principal', 'secondary', 'late'})
            source.missing = (DATE, 81)
            source.primary['competitions'][0]['startDate'] = stamp(CLOCK + timedelta(hours=5))
            after = self.refresh(temporary, source)
            self.assertEqual({game['id'] for game in after['games']}, {'principal', 'secondary', 'late'})
            refreshed = next(game for game in after['games'] if game['id'] == 'principal')
            self.assertEqual(refreshed['start'], stamp(CLOCK + timedelta(hours=5)))
            source.missing = None
            source.remove = 'secondary'
            complete = self.refresh(temporary, source)
            self.assertEqual({game['id'] for game in complete['games']}, {'principal', 'late'})

    def test_next_eastern_date_failure_keeps_central_late_fixture(self):
        source = Scoreboards()
        with TemporaryDirectory() as temporary:
            self.refresh(temporary, source)
            source.missing = (NEXT_DATE, 80)
            after = self.refresh(temporary, source)
            self.assertEqual({game['id'] for game in after['games']}, {'principal', 'secondary', 'late'})

    def test_omitted_fixture_waits_for_reconfirmed_start_before_freezing(self):
        source = Scoreboards()
        start = CLOCK + timedelta(hours=7)
        new_start = start + timedelta(hours=1)
        with TemporaryDirectory() as temporary:
            journal = Journal(Path(temporary))
            initial = self.refresh(temporary, source)
            game = next(game for game in initial['games'] if game['id'] == 'secondary')
            journal.save_candidate(game, {**game, 'projection': {'home': 92}, 'markets': []},
                                   start - timedelta(minutes=20))

            source.missing = (DATE, 81)
            partial = self.refresh(temporary, source, start - timedelta(minutes=10))
            self.assertIn('secondary', {game['id'] for game in partial['games']})
            self.assertIsNone(journal.at('frozen', game))

            source.missing = None
            source.secondary['competitions'][0]['startDate'] = stamp(new_start)
            recovered = self.refresh(temporary, source, start - timedelta(minutes=5))
            game = next(game for game in recovered['games'] if game['id'] == 'secondary')
            self.assertEqual(game['start'], stamp(new_start))
            journal.save_candidate(game, {**game, 'projection': {'home': 98}, 'markets': []},
                                   new_start - timedelta(minutes=20))
            self.refresh(temporary, source, new_start - timedelta(minutes=10))
            frozen = journal.at('frozen', game)
            self.assertEqual(frozen['status'], 'FROZEN')
            self.assertEqual(frozen['scheduled_start'], stamp(new_start))
            self.assertEqual(frozen['game']['projection'], {'home': 98})


if __name__ == '__main__':
    unittest.main()
