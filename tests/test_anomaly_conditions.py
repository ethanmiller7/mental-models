from datetime import timedelta
import unittest

from pipeline.common import instant, stamp
from pipeline.nuggets.conditions_detectors import detect


KICKOFF = instant("2026-12-08T01:00:00Z")
CAPTURED = KICKOFF - timedelta(minutes=25)
WEST = {"id": "west", "latitude": 34.04, "longitude": -118.27, "timezone": "America/Los_Angeles",
        "elevation_ft": 285}
EAST = {"id": "east", "latitude": 40.75, "longitude": -73.99, "timezone": "America/New_York",
        "elevation_ft": 35}


def matchup(*, sport="NFL", venue=EAST):
    return {"id": "today", "sport": sport, "start": stamp(KICKOFF), "status": "upcoming",
            "away": {"id": "A", "name": "Away Club"}, "home": {"id": "B", "name": "Home Club"},
            "venue": {**venue, "roof": "outdoors"}, "neutral": False}


def played(number, *, sport="NFL", start=None, away=True, venue=EAST, win=False, temperature=None,
           wind=None, precip_type=None):
    start = start or KICKOFF - timedelta(days=7 * number)
    teams = [{"id": "A", "name": "Away Club"}, {"id": "other", "name": "Archive Rival"}]
    if not away:
        teams.reverse()
    points = (10, 28) if win != away else (28, 10)
    row = {"id": str(number), "sport": sport, "status": "final", "start": stamp(start), "season": start.year,
           "away": teams[0], "home": teams[1], "score": dict(zip(("away", "home"), points)),
           "venue": {**venue, "roof": "outdoors"}, "neutral": False, "source": "nflverse"}
    if temperature is not None or wind is not None or precip_type is not None:
        row["conditions"] = {"weather": {"source": "nflverse", "kind": "historical_observation", "roof": "outdoors",
                                         "temperature_f": temperature, "wind_mph": wind, "precip_type": precip_type}}
    return row


def weather(**patch):
    return {"source": "https://api.weather.gov/gridpoints/OKX/33,37/forecast/hourly",
            "forecast_at": stamp(CAPTURED - timedelta(hours=1)), "observed_at": stamp(CAPTURED - timedelta(minutes=3)),
            "forecast_for": stamp(KICKOFF), "roof": "Outdoor", "temperature_f": 32, "wind_mph": 15,
            **patch}


def official_player(name, *, team="A", start=KICKOFF, observed_at=None, **patch):
    return {"name": name, "team_id": team, "source": "official club availability",
            "observed_at": stamp(observed_at or start - timedelta(hours=1)), **patch}


def quote(**patch):
    return {"id": "winner", "family": "moneyline", "quote_source": "event_best_bid_offer",
            "quote": {"status": "two_sided"}, "quoted_at": stamp(CAPTURED - timedelta(minutes=1)),
            "sides": [{"key": "away", "face": .7}, {"key": "home", "face": .3}], **patch}


class AnomalyConditionsTests(unittest.TestCase):
    def test_exact_nws_hour_roof_and_forecast_freshness_gate_weather_splits(self):
        rows = [played(i, temperature=31, wind=17) for i in range(1, 7)]
        game = matchup()
        notes = list(detect(game, rows, {"weather": weather()}, CAPTURED))
        self.assertEqual({note["key"] for note in notes}, {"A:cold:record", "A:wind:record"})
        self.assertTrue(all(note["successes"] == 6 and len(note["rows"]) == 6 for note in notes))
        for bad in (weather(roof="Closed"), weather(roof="Open"), weather(source="https://example.com"),
                    weather(forecast_for=stamp(KICKOFF - timedelta(hours=1))),
                    weather(observed_at=stamp(CAPTURED + timedelta(minutes=1))),
                    weather(temperature_f=33, wind_mph=14.9)):
            self.assertFalse(list(detect(game, rows, {"weather": bad}, CAPTURED)))
        self.assertFalse(list(detect({**game, "status": "live"}, rows, {"weather": weather()}, CAPTURED)))

    def test_old_weather_forecasts_are_not_historical_observations(self):
        rows = [played(i, temperature=25, wind=18) for i in range(1, 10)]
        for row in rows:
            row["conditions"]["weather"]["forecast_for"] = row["start"]
        self.assertFalse(list(detect(matchup(), rows, {"weather": weather()}, CAPTURED)))

    def test_precipitation_requires_active_forecast_and_observed_type(self):
        rows = [played(i, precip_type="snow" if i < 7 else "rain", win=i >= 7) for i in range(1, 13)]
        forecast = weather(temperature_f=40, wind_mph=1, summary="Snow Showers", precip_probability=.9)
        notes = list(detect(matchup(), rows, {"weather": forecast}, CAPTURED))
        self.assertEqual([note["key"] for note in notes], ["A:snow:record"])
        forecast["precip_probability"] = .1
        self.assertFalse(list(detect(matchup(), rows, {"weather": forecast}, CAPTURED)))

    def test_qb_career_weather_rate_needs_the_exact_verified_current_starter(self):
        rows = []
        for i in range(1, 16):
            cold = i <= 6
            row = played(i, temperature=32 if cold else 60, wind=1, win=not cold)
            row["away"].update(qb_id="a-qb", qb_name="Test Quarterback")
            row["players"] = [{"id": "a-qb", "team_id": "A", "name": "Test Quarterback", "participated": True,
                               "stats": {"passing_yards": 100 if cold else 260, "pass_attempts": 30}}]
            rows.append(row)
        today = matchup()
        starter = official_player("Test Quarterback", id="a-qb", game_id="today", scheduled_start=today["start"])
        conditions = {"weather": weather(wind_mph=2), "starting_qbs": {"away": starter}}
        rates = [note for note in detect(today, rows, conditions, CAPTURED) if "passing yards per attempt" in note["text"]]
        self.assertEqual(len(rates), 1)
        self.assertIn("Test Quarterback averaged 3.3", rates[0]["text"])
        starter["game_id"] = "other-matchup"
        self.assertFalse(any(note["key"].startswith("qb:") for note in detect(today, rows, conditions, CAPTURED)))

    def test_weather_and_offensive_line_intersection_needs_both_verified_starters(self):
        rows = [played(i, temperature=20) for i in range(1, 8)]
        for row in rows:
            row["conditions"]["injuries"] = [
                official_player("First Blocker", start=instant(row["start"]), position="LT", starter=True, status="Out"),
                official_player("Second Blocker", start=instant(row["start"]), position="C", starter=True, status="Out"),
            ]
        conditions = {"weather": weather(), "injuries": [
            official_player("First Blocker", position="LT", starter=True, status="Out"),
            official_player("Second Blocker", position="C", starter=True, status="Doubtful"),
        ]}
        keys = {note["key"] for note in detect(matchup(), rows, conditions, CAPTURED)}
        self.assertIn("A:ol:cold", keys)
        conditions["injuries"][1]["starter"] = False
        self.assertFalse(any(note["category"] == "compound" for note in detect(matchup(), rows, conditions, CAPTURED)))

    def test_live_favorite_is_solely_the_fresh_exact_moneyline(self):
        rows = [played(i, wind=17) for i in range(1, 7)]
        for row in rows:
            row["closing"] = {"source": "nflverse", "home_spread": 3.5}
        conditions = {"weather": weather(), "markets": [quote()]}
        keys = {note["key"] for note in detect(matchup(), rows, conditions, CAPTURED)}
        self.assertIn("A:road-favorite:wind", keys)
        self.assertIn("A:road-favorite:night", keys)
        conditions["markets"] = [quote(quoted_at=stamp(CAPTURED - timedelta(minutes=40)))]
        self.assertFalse(any("road-favorite" in note["key"] for note in detect(matchup(), rows, conditions, CAPTURED)))

    def test_two_time_zone_split_requires_true_road_back_to_back(self):
        rows = []
        for second in range(1, 8):
            travel_game = KICKOFF - timedelta(days=7 * second)
            rows.extend([played(2 * second + 1, sport="NBA", start=travel_game - timedelta(hours=22), venue=WEST,
                                away=False, win=True),
                         played(2 * second, sport="NBA", start=travel_game, venue=EAST)])
        rows.append(played(20, sport="NBA", start=KICKOFF - timedelta(hours=22), venue=WEST, away=False, win=True))
        game = matchup(sport="NBA")
        notes = list(detect(game, rows, {}, CAPTURED))
        split = next(note for note in notes if note["key"] == "A:travel:b2b:zones")
        self.assertEqual(len(split["rows"]), 7)
        self.assertEqual(split["successes"], 7)
        game["venue"].pop("timezone")
        self.assertFalse(any("travel" in note["key"] for note in detect(game, rows, {}, CAPTURED)))

    def test_altitude_requires_recorded_current_and_home_venue_elevations(self):
        mountain = {**WEST, "id": "mountain", "elevation_ft": 5100}
        rows = [played(i + 1, sport="CBB", venue=mountain if i < 7 else EAST, win=i >= 7) for i in range(15)]
        rows.extend(played(i, sport="CBB", venue=WEST, away=False, win=True) for i in range(30, 38))
        game = matchup(sport="CBB", venue=mountain)
        keys = {note["key"] for note in detect(game, rows, {}, CAPTURED)}
        self.assertIn("A:altitude", keys)
        game["venue"].pop("elevation_ft")
        self.assertFalse(list(detect(game, rows, {}, CAPTURED)))

    def test_star_out_split_never_treats_an_omitted_player_as_absent(self):
        rows = [played(i, sport="WCBB") for i in range(1, 8)]
        conditions = {"injuries": [official_player("Verified Starter", id="30", status="Doubtful", starter=True)]}
        game = matchup(sport="WCBB")
        self.assertFalse(list(detect(game, rows, conditions, CAPTURED)))
        for row in rows:
            row["players"] = [{"id": "30", "name": "Verified Starter", "team_id": "A", "participated": False}]
        [note] = detect(game, rows, conditions, CAPTURED)
        self.assertEqual(note["key"], "A:without:verifiedstarter:away")
        conditions["injuries"][0]["status"] = "Questionable"
        self.assertFalse(list(detect(game, rows, conditions, CAPTURED)))
