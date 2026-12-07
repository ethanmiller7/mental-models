import unittest

from pipeline.nuggets.history import build_nuggets
from pipeline.publish import _game


class BroadcastNuggetTests(unittest.TestCase):
    def setUp(self):
        self.capture = "2026-12-07T18:00:00Z"
        self.home = {"id": "1", "name": "Home Team"}
        self.away = {"id": "2", "name": "Away Team"}
        self.other = {"id": "3", "name": "Previous Opponent"}
        self.game = {"id": "99", "sport": "NFL", "start": "2026-12-08T01:00:00Z",
                     "status": "upcoming", "home": self.home, "away": self.away}

    def final(self, identifier, date, points, allowed, **fields):
        return {"id": identifier, "sport": self.game["sport"], "start": f"{date}T18:00:00Z",
                "status": "final", "home": self.home, "away": self.other,
                "score": {"home": points, "away": allowed}, **fields}

    def test_recent_form_is_published_using_latest_five_finals_with_ties(self):
        history = [self.final(str(i), date, points, allowed)
                   for i, (date, points, allowed) in enumerate([
                       ("2026-11-01", 0, 40), ("2026-11-08", 20, 10), ("2026-11-15", 17, 17),
                       ("2026-11-22", 14, 21), ("2026-11-29", 24, 17), ("2026-12-06", 27, 20),
                   ])]
        notes = build_nuggets(self.game, history, {}, self.capture)
        published, _ = _game({**self.game, "nuggets": notes}, None)
        self.assertEqual(published["nuggets"], [{
            "text": "Home Team went 3–1–1 over the last 5 recorded games, with an average scoring margin of +3.4 points.",
            "n": 5, "from": "2026-11-08", "to": "2026-12-06", "rank": 30, "source": "Historical final scores",
        }])

    def test_nba_recent_form_uses_verified_finals_from_either_venue(self):
        self.game["sport"] = "NBA"
        history = [self.final("1", "2026-12-01", 90, 99), self.final("2", "2026-12-03", 99, 110),
                   self.final("3", "2026-12-05", 101, 91, home=self.other, away=self.home)]
        [note] = build_nuggets(self.game, history, {}, self.capture)
        self.assertEqual(note["text"],
                         "Home Team went 0–3 over the last 3 recorded games, with an average scoring margin of -10.0 points.")

    def test_specialized_note_takes_priority(self):
        history = [self.final(str(i), f"2026-11-{day:02d}", 28, 10, away=self.away)
                   for i, day in enumerate((1, 8, 15, 22))]
        [note] = build_nuggets(self.game, history, {}, self.capture)
        self.assertEqual(note["text"], "Away Team lost 4 straight meetings.")

    def test_cfb_falls_back_to_sourced_pregame_records(self):
        source = "https://site.api.espn.com/apis/site/v2/sports/football/college-football/scoreboard"
        game = {**self.game, "sport": "CFB", "home": {**self.home, "record": "12-1"},
                "away": {**self.away, "record": "11-2"}, "source": source}
        [note] = build_nuggets(game, [], {}, self.capture)
        self.assertEqual(note["text"], "Away Team and Home Team enter with records of 11–2 and 12–1.")
        self.assertEqual(note["source"], source)
        self.assertEqual(build_nuggets({**game, "status": "final"}, [], {}, self.capture), [])
        self.assertEqual(build_nuggets(game, [], {}, game["start"]), [])
        self.assertEqual(build_nuggets({**game, "source": None}, [], {}, self.capture), [])

    def test_ignores_duplicate_stale_incomplete_and_post_cutoff_results(self):
        first = self.final("1", "2026-12-01", 20, 17)
        history = [first, dict(first), self.final("2", "2026-12-02", 10, 14),
                   self.final("3", "2026-06-01", 21, 17), self.final("4", "2026-12-06", 20, None),
                   self.final("5", "2026-12-06", 30, 27, observed_at="2026-12-07T18:01:00Z"),
                   self.final("6", "2026-12-06", 24, 17, final_at="2026-12-07T18:01:00Z"),
                   {**self.final("7", "2026-12-07", 27, 17), "start": "2026-12-07T17:00:00Z"},
                   self.final(99, "2026-12-04", 21, 17)]
        self.assertEqual(build_nuggets(self.game, history, {}, self.capture), [])
