from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pipeline.common import SPORTS, read_json, stamp, write_json
from pipeline.ledger.journal import Journal
from pipeline.publish import publish
from pipeline.sources.sports import SportsSources, _scoreboard_event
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

    def test_matchup_teams_publish_overall_records_and_college_top_25(self):
        scheduled = event("matchup", CLOCK + timedelta(hours=4))
        away, home = scheduled["competitions"][0]["competitors"]
        away.update(records=[
            {"type": "road", "summary": "1-2"},
            {"type": "total", "summary": "4-5-1"},
            {"type": "vsconf", "summary": "2-2"},
        ], curatedRank={"current": 25}, conferenceId="23")
        home.update(records=[{"type": "home", "summary": "3-2"},
                             {"name": "overall", "summary": "invalid"}], curatedRank={"current": 99})
        normalized = [_scoreboard_event(sport, scheduled) for sport in SPORTS]
        self.assertTrue(all(game["away"]["conference_id"] == "23" for game in normalized))

        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            state, site = directory / "state", directory / "site"
            write_json(state / "working" / "slate.json", {"games": normalized})

            publish(state, site)

            games = read_json(site / "data" / "slate.json")["games"]
            self.assertEqual(len(games), 5)
            for game in games:
                with self.subTest(sport=game["sport"]):
                    self.assertEqual(game["away"]["record"], "4-5-1")
                    if game["sport"] in {"CFB", "CBB", "WCBB"}:
                        self.assertEqual(game["away"]["rank"], 25)
                    else:
                        self.assertNotIn("rank", game["away"])
                    self.assertNotIn("record", game["home"])
                    self.assertNotIn("rank", game["home"])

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

    def test_backfills_older_basketball_teams_by_event_and_team_id(self):
        prior = CLOCK - timedelta(days=1)
        finished = event("archived", prior)
        competition = finished["competitions"][0]
        competition["status"] = {"type": {"state": "post", "completed": True}}
        first, second = competition["competitors"]
        first.update(homeAway="home", records=[{"type": "total", "summary": "8-2"}], curatedRank={"current": 18})
        second.update(homeAway="away", records=[{"type": "total", "summary": "4-6"}])

        class CollegeScoreboard:
            def get_json(self, url, params):
                basketball = "college-basketball/scoreboard" in url
                return {"events": [finished] if basketball and params["dates"] == prior.strftime("%Y%m%d") else []}

        with TemporaryDirectory() as temporary:
            state = Path(temporary)
            games = [{"sport": sport, "id": "archived", "status": "final", "start": stamp(prior),
                      "away": {"id": "a", "name": "Away"}, "home": {"id": "h", "name": "Home"},
                      "projection": {"home_win": .6}} for sport in ("CBB", "WCBB")]
            write_json(state / "working" / "slate.json", {"games": games})

            refreshed = self.refresh(temporary, CollegeScoreboard())

            for game in refreshed["games"]:
                self.assertEqual(game["away"], {"id": "a", "name": "Away", "record": "8-2", "rank": 18})
                self.assertEqual(game["home"], {"id": "h", "name": "Home", "record": "4-6", "rank": None})
                self.assertEqual(game["projection"], {"home_win": .6})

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
