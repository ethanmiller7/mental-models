from datetime import date
from tempfile import TemporaryDirectory
import unittest

from pipeline.sources.sports import SPORT_PATHS, SportsSources


TODAY = date(2026, 12, 7)


def item(team_id, rank):
    return {"team": {"id": str(team_id)}, "current": rank}


def ap_poll(*, season=2027, published="2026-12-07T21:00Z"):
    return {"type": "ap", "season": {"year": season}, "lastUpdated": published,
            "ranks": [item(i, min(i, 25)) for i in range(1, 27)]}


def event(game_id, *, state="pre", season=2027):
    return {
        "id": game_id, "date": "2026-12-08T01:00Z", "season": {"year": season, "type": 2},
        "competitions": [{
            "status": {"type": {"state": state, "completed": state == "post"}},
            "competitors": [
                {"homeAway": "home", "team": {"id": "26", "displayName": "Ranked"},
                 "curatedRank": {"current": 13}, "records": [{"type": "total", "summary": "9-0"}]},
                {"homeAway": "away", "team": {"id": "30", "displayName": "Unranked"},
                 "curatedRank": {"current": 16}, "records": [{"type": "total", "summary": "8-1"}]},
            ],
        }],
    }


class Source:
    def __init__(self, games, response):
        self.games = games
        self.response = response
        self.requests = []

    def get_json(self, url, params=None, **options):
        if url.endswith("/scoreboard"):
            return {"events": self.games if params["dates"] == "20261208" else []}
        self.requests.append(url)
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


class BasketballMatchupPollTests(unittest.TestCase):
    def test_upcoming_uses_ap_rank_by_team_id_and_leaves_completed_games_alone(self):
        coaches = {**ap_poll(), "type": "usa", "ranks": [item(i + 25, i) for i in range(1, 26)]}
        for sport in ("CBB", "WCBB"):
            with self.subTest(sport=sport), TemporaryDirectory() as root:
                source = Source([event("upcoming"), event("final", state="post")],
                                {"rankings": [coaches, ap_poll()]})
                games = {game["id"]: game for game in SportsSources(source, root, {}).schedule(sport, TODAY)}
                game, final = games["upcoming"], games["final"]
                self.assertEqual(game["home"]["rank"], 25)
                self.assertIsNone(game["away"]["rank"])
                self.assertEqual(game["home"]["record"], "9-0")
                self.assertEqual(final["home"]["rank"], 13)
                self.assertEqual(final["away"]["rank"], 16)
                self.assertEqual(len(source.requests), 1)
                self.assertTrue(source.requests[0].endswith(f"/{SPORT_PATHS[sport]}/rankings"))

    def test_missing_unavailable_incomplete_and_inapplicable_poll_keep_game_metadata(self):
        original = ap_poll()
        cases = {
            "no AP poll": {"rankings": [{**original, "type": "usa"}]},
            "unavailable": RuntimeError("unavailable"),
            "truncated": {"rankings": [{**original, "ranks": original["ranks"][:22]}]},
            "duplicate team": {"rankings": [{**original, "ranks": original["ranks"] + [item(24, 25)]}]},
            "rank gap": {"rankings": [{**original, "ranks": [item(1, 2), *original["ranks"][1:]]}]},
            "prior season": {"rankings": [ap_poll(season=2026)]},
            "released after tipoff": {"rankings": [ap_poll(published="2026-12-08T02:00Z")]},
        }
        for label, response in cases.items():
            with self.subTest(label=label), TemporaryDirectory() as root:
                source = Source([event("upcoming")], response)
                schedule = SportsSources(source, root, {}).schedule("CBB", TODAY)
                self.assertTrue(schedule.complete)
                self.assertEqual(schedule[0]["home"]["rank"], 13)
                self.assertEqual(schedule[0]["away"]["rank"], 16)

    def test_no_poll_request_for_completed_or_pro_games(self):
        for sport, state in (("CBB", "post"), ("WCBB", "post"), ("NBA", "pre")):
            with self.subTest(sport=sport), TemporaryDirectory() as root:
                source = Source([event("game", state=state)], {"rankings": [ap_poll()]})
                self.assertEqual(len(SportsSources(source, root, {}).schedule(sport, TODAY)), 1)
                self.assertEqual(source.requests, [])
