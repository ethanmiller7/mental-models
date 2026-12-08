from datetime import timedelta
import unittest

from pipeline.common import instant, stamp
from pipeline.models.pregame_inputs import build_pregame_inputs


class PregameInputsTests(unittest.TestCase):
    captured = instant("2026-12-06T18:25:00Z")
    start = "2026-12-06T19:00:00Z"

    def game(self, sport):
        return {
            "id": "current", "sport": sport, "start": self.start, "status": "upcoming",
            "away": {"id": "A"}, "home": {"id": "H"}, "venue": {"id": "venue", "lat": 40, "lon": -80},
            "source": "https://schedule.example", "schedule_observed_at": stamp(self.captured),
        }

    def history(self, sport, identifier, *, start=None, **fields):
        return {**self.game(sport), "id": identifier, "status": "final",
                "start": start or stamp(self.captured - timedelta(days=7)),
                "score": {"away": 100, "home": 99}, **fields}

    def market(self, identifier, family, *, category="game_lines", **fields):
        keys = {"moneyline": ("home", "away"), "spread": ("home", "away"), "total": ("over", "under")}
        first, second = keys.get(family, ("yes", "no"))
        return {
            "id": identifier, "family": family, "category": category,
            "quoted_at": stamp(self.captured), "quote": {"status": "two_sided"},
            "sides": [{"key": first, "face": .52}, {"key": second, "face": .48}], **fields,
        }

    def checklist(self, game, history=(), conditions=None, **kwargs):
        return build_pregame_inputs(game, history, conditions, self.captured, **kwargs)["checks"]

    def test_missing_archive_does_not_imply_player_or_feed_status(self):
        result = build_pregame_inputs(self.game("CBB"), None, None, self.captured)
        self.assertEqual(result["captured_at"], stamp(self.captured))
        checks = result["checks"]
        self.assertEqual(checks["schedule"]["status"], "verified")
        self.assertEqual(checks["venue"]["status"], "verified")
        self.assertEqual(checks["schedule"]["sources"], ["https://schedule.example"])
        self.assertEqual(checks["team_history"]["archived_games"], {"away": 0, "home": 0})
        self.assertEqual(checks["pace"]["status"], "missing")
        self.assertEqual(checks["availability"]["status"], "missing")
        self.assertIn("unknown", checks["availability"]["detail"])
        for category in ("roof", "weather", "player_roles"):
            self.assertEqual(checks[category]["status"], "not_applicable")
        self.assertNotEqual(checks["quotes"]["detail"], self.checklist(self.game("CBB"), markets=[])["quotes"]["detail"])

    def test_uses_unique_prior_same_sport_finals_and_actual_fit_counts(self):
        prior = self.history("NBA", "good", away={"id": "A", "stats": {"possessions": 102}},
                             home={"id": "H", "stats": {"possessions": 103}},
                             observed_at=stamp(self.captured - timedelta(days=6)))
        rows = [
            prior, prior, self.history("NFL", "same-id-wrong-league"),
            self.history("NBA", "current"),
            self.history("NBA", "game-too-recent", start=stamp(self.captured - timedelta(minutes=45))),
            self.history("NBA", "game-observed-late", observed_at=self.start),
            self.history("NBA", "no-final-score", score={"away": 10, "home": None}),
        ]
        checks = self.checklist(self.game("NBA"), rows,
                                training={"teams": {"away": 6, "home": 5}, "games": 350, "pace_games": 280})
        self.assertEqual(checks["team_history"]["archived_games"], {"away": 1, "home": 1})
        self.assertEqual(checks["team_history"]["fit_team_games"], {"away": 6, "home": 5})
        self.assertEqual(checks["team_history"]["fit_league_games"], 350)
        self.assertEqual(checks["team_history"]["observed_at"], prior["observed_at"])
        self.assertEqual(checks["pace"]["archived_games"], {"away": 1, "home": 1})
        self.assertEqual(checks["pace"]["fit_league_games"], 280)
        self.assertEqual(checks["efficiency"]["status"], "verified")
        self.assertEqual(checks["rest"]["status"], "verified")
        self.assertEqual(checks["travel"]["teams"], ["away", "home"])

    def test_cfb_scores_do_not_stand_in_for_drive_or_efficiency_evidence(self):
        prior = self.history("CFB", "prior",
                             away={"id": "A", "stats": {"drives": 11, "passing_ppa": .3},
                                   "advanced_stats_source": "https://stats.example"},
                             home={"id": "H", "stats": {"total_yards": 290}})
        checks = self.checklist(self.game("CFB"), [prior], training={"pace_games": 0})
        self.assertEqual(checks["team_history"]["status"], "verified")
        self.assertEqual(checks["pace"]["status"], "partial")
        self.assertEqual(checks["pace"]["archived_games"], {"away": 1, "home": 0})
        self.assertEqual(checks["pace"]["fit_league_games"], 0)
        self.assertEqual(checks["efficiency"]["status"], "partial")
        self.assertEqual(checks["efficiency"]["sources"], ["https://stats.example"])

    def test_basketball_reconstructs_pace_when_the_provider_count_is_partial(self):
        stats = {"possessions": 12, "field_goals_attempted": 80, "offensive_rebounds": 10,
                 "turnovers": 15, "free_throws_attempted": 20}
        prior = self.history("NBA", "box", away={"id": "A", "stats": stats}, home={"id": "H", "stats": stats})
        self.assertEqual(self.checklist(self.game("NBA"), [prior])["pace"]["archived_games"], {"away": 1, "home": 1})

    def test_stale_efficiency_and_late_reports_are_not_verified(self):
        ratings = {"source": "https://ratings.example", "observed_at": "2026-10-15T12:00:00Z",
                   **{side: {"offense": 102, "defense": 97, "tempo": 70} for side in ("away", "home")}}
        official = {"state": "official", "source": "https://availability.example"}
        report = {"name": "Player One", "team_id": "A", "source": official["source"], "status": "Out",
                  "reported_at": self.start}
        result = self.checklist(self.game("WCBB"), conditions={"ratings": ratings, "injuries": [report],
                                                              "injury_coverage": official})
        self.assertEqual(result["efficiency"]["status"], "stale")
        self.assertEqual(result["availability"]["status"], "conflicting")
        self.assertEqual(result["availability"]["dated_reports"], 0)
        self.assertEqual(result["availability"]["post_capture_reports"], 1)

    def test_equally_timed_conflicting_availability_reports_remain_conflicting(self):
        report = {"name": "Player One", "team_id": "A", "source": "https://availability.example",
                  "reported_at": stamp(self.captured - timedelta(minutes=1))}
        checks = self.checklist(self.game("NBA"), conditions={"injuries": [
            {**report, "status": "Active"}, {**report, "status": "Out", "source": "https://team.example"},
        ]})
        self.assertEqual(checks["availability"]["status"], "conflicting")

    def test_football_roof_and_kickoff_weather_remain_separate(self):
        game = self.game("NFL")
        outdoor = {"roof": "Outdoor", "source": "https://forecast.example", "observed_at": stamp(self.captured),
                   "forecast_at": stamp(self.captured - timedelta(hours=2)), "forecast_for": self.start,
                   "wind_mph": 0, "precip_probability": 0}
        complete = self.checklist(game, conditions={"weather": outdoor})
        self.assertEqual(complete["roof"]["status"], "verified")
        self.assertEqual(complete["weather"]["status"], "verified")
        self.assertEqual(complete["weather"]["forecast_for"], self.start)
        missed = self.checklist(game, conditions={"weather": {**outdoor, "forecast_for": "2026-12-06T17:00:00Z"}})
        self.assertEqual(missed["weather"]["status"], "stale")
        indoor = self.checklist(game, conditions={"weather": {"roof": "Closed", "roof_source": "https://team.example",
                                                                    "observed_at": stamp(self.captured)}})
        self.assertEqual(indoor["weather"]["status"], "not_applicable")

    def test_schedule_checks_require_a_source_observed_before_capture(self):
        game = self.game("CBB")
        for observation, expected in ((None, "partial"), (self.start, "conflicting")):
            checks = self.checklist({**game, "schedule_observed_at": observation})
            self.assertEqual(checks["schedule"]["status"], expected)
            self.assertEqual(checks["venue"]["status"], expected)

    def test_an_official_report_can_cover_a_game_without_player_exceptions(self):
        official = {"state": "official", "source": "https://availability.example",
                    "reported_at": stamp(self.captured), "covered_team_ids": ["A", "H"]}
        checks = self.checklist(self.game("NBA"), conditions={"injury_coverage": official})
        self.assertEqual(checks["availability"]["status"], "verified")
        self.assertEqual(checks["availability"]["dated_reports"], 0)
        for partial in ({**official, "covered_team_ids": ["H"]}, {**official, "reported_at": None}):
            checks = self.checklist(self.game("NBA"), conditions={"injury_coverage": partial})
            self.assertEqual(checks["availability"]["status"], "partial")

    def test_ambiguous_main_lines_are_conflicting_regardless_of_order(self):
        offers = [self.market("original", "spread", line=-3), self.market("alternate", "spread", line=-3.5)]
        for markets in (offers, offers[::-1]):
            quotes = self.checklist(self.game("NFL"), markets=markets)["quotes"]
            self.assertEqual(quotes["status"], "conflicting")
            self.assertEqual(quotes["markets"]["spread"]["market_ids"], ["alternate", "original"])

    def test_exact_main_quotes_and_nfl_role_counts(self):
        game = self.game("NFL")
        lines = [self.market("main-one", "moneyline"), self.market("main-spread", "spread", line=-2.5),
                 self.market("main-total", "total", line=46, quoted_at=self.start),
                 self.market("alt-spread", "spread", line=-3.5, main=False)]
        props = [self.market("pass", "passing_yards", category="player_props"),
                 self.market("rush", "rushing_yards", category="player_props")]
        history = {"pass": {"reason": "nfl_passing_role_unverified"}, "rush": {"training_games": 8, "sides": {"yes": {}}}}
        role = {"game_id": "current", "scheduled_start": self.start, "team_id": "H",
                "name": "Starter", "source": "https://team.example", "observed_at": stamp(self.captured)}
        roles = {"nfl_starters": [role, role], "nfl_actives": [{**role, "scheduled_start": "2026-12-07T19:00:00Z"}]}
        checks = self.checklist(game, markets=lines + props, props=history, nfl_roles=roles)
        self.assertEqual(checks["quotes"]["status"], "conflicting")
        self.assertEqual(checks["quotes"]["markets"]["spread"]["market_id"], "main-spread")
        self.assertEqual(checks["quotes"]["markets"]["spread"]["line"], -2.5)
        self.assertEqual(checks["quotes"]["markets"]["total"]["status"], "conflicting")
        self.assertEqual(checks["player_roles"]["status"], "partial")
        self.assertEqual(checks["player_roles"]["markets_with_projection_history"], 1)
        self.assertEqual(checks["player_roles"]["projection_reasons"], {"nfl_passing_role_unverified": 1})
        self.assertEqual(checks["player_roles"]["official_reports"], {"starters": 1, "actives": 0})
