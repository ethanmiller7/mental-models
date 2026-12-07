import unittest
from datetime import datetime, timedelta, timezone

from pipeline.nuggets.people_style import detect


class PeopleStyleTests(unittest.TestCase):
    kickoff = datetime(2026, 12, 7, 23, tzinfo=timezone.utc)
    captured = kickoff - timedelta(hours=1)

    @staticmethod
    def team(team_id, **attributes):
        return {"id": str(team_id), "name": f"Team {team_id}", **attributes}

    def game(self, sport="NBA"):
        return {"id": "now", "sport": sport, "season": 2026, "start": self.kickoff.isoformat(),
                "away": self.team(1), "home": self.team(2), "neutral": False}

    def final(self, identifier, age, away, home, *, sport="NBA", scores=(108, 100), season=2026, **fields):
        return {"id": str(identifier), "sport": sport, "season": season,
                "start": (self.kickoff - timedelta(days=age)).isoformat(), "status": "final",
                "away": away, "home": home, "score": {"away": scores[0], "home": scores[1]}, **fields}

    def report(self, **values):
        return {"source": "https://league.example/game-report", "game_id": "now",
                "observed_at": (self.captured - timedelta(minutes=10)).isoformat(), **values}

    @staticmethod
    def player(identifier, team, **fields):
        return {"id": identifier, "team_id": str(team), "name": f"Player {identifier}", **fields}

    def test_only_a_current_confirmed_starter_has_a_verified_former_team_split(self):
        today = self.game()
        starter = self.player("a", 1)
        roster = [starter, *(self.player(str(index), 1) for index in range(4))]
        conditions = {"lineups": [self.report(team_id="1", starters=roster, confirmed=True)]}
        history = [self.final("former", 220, self.team(2), self.team(7), season=2025,
                              players=[self.player("a", 2, participated=True)])]
        history.extend(self.final(f"meeting{i}", 12 + i * 3, self.team(1), self.team(2),
                                  players=[{**starter, "participated": True, "stats": {"points": 34 + i}}])
                       for i in range(4))
        history.append(self.final("left-too-early", 280, self.team(1), self.team(2), season=2025,
                                  players=[{**starter, "participated": True, "stats": {"points": 1}}]))
        history.extend(self.final(f"other{i}", 22 + i * 3, self.team(1), self.team(3 + i),
                                  players=[{**starter, "participated": True, "stats": {"points": 21 + i % 3}}])
                       for i in range(8))
        [note] = list(detect(today, history, conditions, self.captured))
        self.assertIn("against former team Team 2 over 4 games", note["text"])
        self.assertEqual({row["id"] for row in note["rows"]}, {f"meeting{i}" for i in range(4)})
        conditions["lineups"][0]["confirmed"] = False
        self.assertEqual(list(detect(today, history, conditions, self.captured)), [])

    def test_qb_context_tracks_proven_historical_starts_and_latest_fixture_report(self):
        today = self.game("NFL")
        conditions = {"nfl_starters": [self.report(team_id="1", name="Verified Starter")]}
        history = []
        for i in range(12):
            historical = self.team(1, qb_id="00-123", qb_name="Verified Starter")
            opponent = self.team(2 if i < 4 else 6)
            history.append(self.final(f"played{i}", 7 + 7 * i, historical, opponent, sport="NFL",
                                      scores=(32, 7) if i < 4 else (7, 21)))
        merely_appeared = self.final("backup", 2, self.team(1), self.team(2), sport="NFL", scores=(7, 20),
                                     players=[{"team_id": "1", "name": "Verified Starter", "participated": True}])
        [note] = list(detect(today, [*history, merely_appeared], conditions, self.captured))
        self.assertIn("won 4 of 4 games against Team 2", note["text"])
        self.assertNotIn("backup", [row["id"] for row in note["rows"]])
        conditions["nfl_starters"][0]["game_id"] = "old"
        self.assertEqual(list(detect(today, history, conditions, self.captured)), [])

    def test_injury_ripple_requires_explicit_absence_and_a_current_designation(self):
        today = self.game()
        person = self.player("star", 1)
        teammate = self.player("mate", 1, participated=True)
        conditions = {"injuries": [self.report(**person, status="Out")]}
        history = [self.final(f"g{i}", i + 3, self.team(1), self.team(4), scores=(84, 112) if i < 5 else (115, 90),
                              players=[{**person, "participated": i >= 5, "starter": i >= 5,
                                        "stats": {"minutes": 29, "field_goals_attempted": 12}},
                                       {**teammate, "stats": {"points": 33 if i < 5 else 17}}]) for i in range(16)]
        history.append(self.final("unknown", 1, self.team(1), self.team(4), scores=(70, 100), players=[teammate]))
        notes = list(detect(today, history, conditions, self.captured))
        win = next(note for note in notes if note["key"].endswith(":wins"))
        ripple = next(note for note in notes if note["key"].endswith(":mate:points"))
        self.assertEqual(win["successes"], 5)
        self.assertIn("won 0 of 5 games", win["text"])
        self.assertEqual(len(win["rows"]), 5)
        self.assertIn("averaged 33.0 points per game in 5 games", ripple["text"])
        for game in history[:16]:
            game["players"][0]["starter"] = False
        self.assertEqual(list(detect(today, history, conditions, self.captured)), [])
        for game in history[:16]:
            game["players"][0]["starter"] = game["players"][0]["participated"]
        conditions["injuries"].append(self.report(**person, status="Available", observed_at=self.captured.isoformat()))
        self.assertEqual(list(detect(today, history, conditions, self.captured)), [])

    def test_confirmed_ref_and_archived_totals_need_three_matched_seasons(self):
        game = self.game("NFL")
        report = self.report(name="Example Referee", role="Referee")
        report["source"] = "https://site.api.espn.com/apis/site/v2/sports/football/nfl/summary?event=now"
        conditions = {"officials": [report]}
        history = []
        for season in range(2024, 2027):
            for i in range(28):
                assigned = i < 8
                history.append(self.final(f"{season}{i}", (2026 - season) * 365 + i + 5, self.team(1), self.team(2),
                                          sport="NFL", season=season, scores=(35, 28) if assigned else (20, 15),
                                          referee="Example Referee" if assigned else "Other Referee",
                                          closing={"total": 46.5, "source": "Verified archived closing total"}))
        notes = list(detect(game, history, conditions, self.captured))
        totals = next(note for note in notes if note["key"].endswith(":archived_overs"))
        self.assertEqual(totals["successes"], 24)
        self.assertAlmostEqual(totals["baseline"], .5 / 61)
        self.assertIn("archived closing total", totals["text"])
        self.assertEqual(list(detect(game, [row for row in history if row["season"] != 2024], conditions, self.captured)), [])
        report["observed_at"] = (self.captured + timedelta(minutes=1)).isoformat()
        self.assertEqual(list(detect(game, history, conditions, self.captured)), [])

    def test_style_only_ranks_metrics_with_complete_measured_league_population(self):
        game = self.game()
        def by_team(identifier):
            return self.team(identifier, stats={"possessions": 118 if identifier == 1 else 53 if identifier == 2 else 78 + identifier / 2})

        history = [self.final(f"round-{i}-{away}", 1 + i, by_team(away), by_team(away + 1))
                   for i in range(5) for away in range(1, 31, 2)]
        [note] = list(detect(game, history, {}, self.captured))
        self.assertIn("No. 1 of 30 in estimated possessions", note["text"])
        self.assertIn("No. 30 of 30 in estimated possessions", note["text"])
        partial = [row for row in history if row["home"]["id"] != "30"]
        self.assertEqual(list(detect(game, partial, {}, self.captured)), [])
        for row in history:
            if row["home"]["id"] == "30":
                row["home"]["stats"] = {}
        self.assertEqual(list(detect(game, history, {}, self.captured)), [])
