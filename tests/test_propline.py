from copy import deepcopy
from datetime import timedelta
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from urllib.error import HTTPError
from urllib.parse import urlsplit

from pipeline.common import SourceError, instant
from pipeline.ledger.propline_vault import PropLineVault
from pipeline.sources.propline import API_URL, PropLineSplits, SPORT_KEYS, TEAM_NAMESPACES
from pipeline.sources.sportsbook_splits import betting_splits


OBSERVED = instant("2026-12-13T22:00:00Z")
START = "2026-12-13T22:45:00Z"
UPDATED = "2026-12-13T21:55:00Z"
CHANGED = "2026-12-13T21:58:00Z"
KEY = "opaque-api-key-for-test"


def sample(sport="WCBB"):
    def market(*selections):
        return [
            {"side": side, "point": point, "bets_pct": tickets, "handle_pct": handle, "last_change_at": CHANGED}
            for side, point, tickets, handle in selections
        ]

    team_ids = (("nba:1610612765", "nba:1610612754") if sport == "NBA"
                else (f"{TEAM_NAMESPACES[sport]}:101", f"{TEAM_NAMESPACES[sport]}:102"))
    home, away = ((8, 11) if sport == "NBA" else (101, 102))
    row = {
        "event_id": 930, "dk_event_id": "570", "commence_time": START,
        "home_team": "Sample Home", "away_team": "Sample Away",
        "markets": {
            "spread": market(("home", -3.5, 41, 65), ("away", 3.5, 59, 35)),
            "moneyline": market(("home", None, 60, 75), ("away", None, 40, 25)),
            "total": market(("under", 135.5, 23, 22), ("over", 135.5, 77, 78)),
        },
    }
    board = {
        "sport": SPORT_KEYS[sport], "source": "draftkings", "source_updated_at": UPDATED,
        "fetched_at": "2026-12-13T21:59:00Z", "games": [row],
    }
    identity = {
        "id": "930", "espn_event_id": "3001" if sport != "NBA" else None,
        "commence_time": START, "home_team": row["home_team"], "away_team": row["away_team"],
        "home_team_id": team_ids[0], "away_team_id": team_ids[1],
        "books": {"draftkings": {"event_id": "570", "link": "https://example.test/private"}},
        "irrelevant": "ignored provider field",
    }
    game = {
        "id": 3001, "sport": sport, "status": "upcoming", "start": "2026-12-13T16:45:00-06:00",
        "home": {"id": home, "name": row["home_team"]}, "away": {"id": away, "name": row["away_team"]},
        "markets": [{"id": 701, "category": "game_lines", "family": "spread", "main": True, "line": -3.5,
                     "includes_overtime": True, "sides": [{"key": "home"}, {"key": "away"}]}],
    }
    return board, identity, game


class Opener:
    def __init__(self, board, identities):
        self.responses = {"ids": identities, "splits": board}
        self.requests = []

    def open(self, request, timeout):
        self.requests.append((request, timeout))
        return io.BytesIO(json.dumps(self.responses[request.full_url.rsplit("/", 1)[1]]).encode())


class TestPropLine(unittest.TestCase):
    def fetch(self, board, identities, games, sport="WCBB"):
        with TemporaryDirectory() as directory:
            source = PropLineSplits(KEY, directory, opener=Opener(board, identities), clock=lambda: OBSERVED)
            return source.fetch((sport,), games=games)

    def test_board_maps_ordered_sides_and_exact_lines_into_generic_matcher(self):
        for sport in SPORT_KEYS:
            with self.subTest(sport=sport):
                board, identity, game = sample(sport)
                feed = self.fetch(board, [identity], [game], sport)
                fixture, = feed["fixtures"].values()
                self.assertEqual(fixture["game_id"], "3001")
                records = {row["family"]: row for row in fixture["markets"]}
                self.assertEqual(records["total"]["line"], 135.5)
                self.assertEqual(records["total"]["sides"][0], {"key": "over", "tickets": .77, "handle": .78})
                self.assertEqual(records["moneyline"]["settlement"], "push" if sport == "NFL" else "binary")
                spread = next(row for row in betting_splits(game, feed, OBSERVED)["markets"] if row["family"] == "spread")
                self.assertEqual((spread["match"], spread["matched_market_id"], spread["as_of"]), ("exact", "701", CHANGED))
                self.assertEqual(spread["sides"][1], {"key": "home", "tickets": .41, "handle": .65})

    def test_missing_team_id_requires_direct_event_ordered_names_and_exact_time(self):
        board, identity, game = sample()
        identity["home_team_id"] = None
        self.assertTrue(self.fetch(board, [identity], [game])["fixtures"])
        wrong_names = {**game, "home": {"id": 101, "name": "Not the same program"}}
        wrong_time = {**game, "start": "2026-12-13T22:45:01Z"}
        wrong_order = {**game, "home": game["away"], "away": game["home"]}
        wrong_ids = {**identity, "home_team_id": "espn.ncaab:101"}
        no_event_id_or_team = {**identity, "espn_event_id": None}
        wrong_book = {**identity, "books": {"draftkings": {"event_id": "777"}}}
        for identities, games in (([identity], [wrong_names]), ([identity], [wrong_time]),
                                   ([identity], [wrong_order]), ([identity], [game, game]),
                                   ([identity, identity], [game]), ([wrong_ids], [game]),
                                   ([no_event_id_or_team], [game]), ([wrong_book], [game])):
            self.assertFalse(self.fetch(board, identities, games)["fixtures"])

    def test_native_team_ids_bridge_absent_event_id_without_guessing_names_or_conflicts(self):
        for sport in ("NFL", "CFB", "CBB", "WCBB"):
            with self.subTest(sport=sport):
                board, identity, game = sample(sport)
                identity["espn_event_id"] = None
                game["home"]["name"] = "Abbreviated alias differs but both IDs and official kickoff agree"
                self.assertTrue(self.fetch(board, [identity], [game], sport)["fixtures"])
                for wrong in ({**identity, "espn_event_id": "999"}, {**identity, "home_team_id": None},
                              {**identity, "away_team_id": "espn.alien:102"}):
                    self.assertFalse(self.fetch(board, [wrong], [game], sport)["fixtures"])

    def test_nba_uses_exact_team_id_pair_and_requires_one_scheduled_match(self):
        board, identity, game = sample("NBA")
        for games in ([{**game, "id": 2099}, game], [{**game, "start": "2026-12-13T22:45:01Z"}],
                      [{**game, "home": game["away"], "away": game["home"]}], None):
            self.assertFalse(self.fetch(board, [identity], games, "NBA")["fixtures"])

    def test_nba_retail_offset_keeps_exact_official_clock_and_other_sports_reject_it(self):
        board, identity, game = sample("NBA")
        row = board["games"][0]
        row["commence_time"] = "2026-12-13T22:55:00Z"
        fixture, = self.fetch(board, [identity], [game], "NBA")["fixtures"].values()
        self.assertEqual(fixture["start"], START)
        self.assertFalse(self.fetch(board, [identity], [{**game, "start": row["commence_time"]}], "NBA")["fixtures"])
        self.assertFalse(self.fetch(board, [{**identity, "espn_event_id": "3002"}], [game], "NBA")["fixtures"])
        row["commence_time"] = "2026-12-13T22:54:59Z"
        self.assertFalse(self.fetch(board, [identity], [game], "NBA")["fixtures"])
        board, identity, game = sample("CBB")
        board["games"][0]["commence_time"] = "2026-12-13T22:55:00Z"
        self.assertFalse(self.fetch(board, [identity], [game], "CBB")["fixtures"])

    def test_reject_bad_clocks_game_start_and_unsupported_sides(self):
        board, identity, game = sample()
        for stamp in ("2026-12-13T21:44:59Z", "2026-12-13T22:00:01Z", "2026-12-13T21:55:00"):
            with self.assertRaises(SourceError):
                self.fetch({**board, "source_updated_at": stamp}, [identity], [game])
        with self.assertRaises(SourceError):
            self.fetch({**board, "fetched_at": "2026-12-13T22:00:01Z"}, [identity], [game])
        futures = deepcopy(board)
        markets = futures["games"][0]["markets"]
        markets["spread"][0]["last_change_at"] = "2026-12-13T22:00:01Z"
        markets["moneyline"].append({**markets["moneyline"][0], "side": "draw"})
        markets["total"][0]["point"] = 131.5
        self.assertFalse(self.fetch(futures, [identity], [game])["fixtures"])
        unbalanced = deepcopy(board)
        markets = unbalanced["games"][0]["markets"]
        markets["spread"][0]["handle_pct"] = 10
        del markets["moneyline"], markets["total"]
        self.assertFalse(self.fetch(unbalanced, [identity], [game])["fixtures"])
        self.assertFalse(self.fetch(board, [identity], [{**game, "status": "in_progress"}])["fixtures"])

    def test_bounded_endpoint_calls_persist_only_ids_and_clock(self):
        board, identity, game = sample()
        opener, current = Opener(board, [identity]), OBSERVED
        with TemporaryDirectory() as directory:
            vault = PropLineVault(KEY)
            source = PropLineSplits(KEY, directory, vault=vault, opener=opener, clock=lambda: current)
            self.assertTrue(source.fetch(("WCBB",), games=[game])["fixtures"])
            restored = PropLineSplits(KEY, directory, vault=vault, opener=opener, clock=lambda: current)
            self.assertEqual(restored.fetch(("WCBB",), games=[game])["checks"], {"WCBB": {"status": "throttled"}})
            self.assertEqual(len(opener.requests), 2)
            current += timedelta(minutes=12)
            board["source_updated_at"] = "2026-12-13T22:07:00Z"
            board["fetched_at"] = "2026-12-13T22:11:00Z"
            self.assertTrue(restored.fetch(("WCBB",), games=[game])["fixtures"])
            self.assertEqual(len(opener.requests), 3)
            cached = " ".join(path.read_text() for path in Path(directory).glob("*.json"))
            for forbidden in ("bets_pct", "handle_pct", "Sample Home", "dk_event_id", "irrelevant", "https://", KEY):
                self.assertNotIn(forbidden, cached)
        for request, timeout in opener.requests:
            self.assertEqual((urlsplit(request.full_url).path.split("/")[-2], timeout), (SPORT_KEYS["WCBB"], 8))
            self.assertEqual(urlsplit(request.full_url).hostname, urlsplit(API_URL).hostname)
            self.assertEqual(request.unredirected_hdrs.get("X-api-key"), KEY)
            self.assertFalse(urlsplit(request.full_url).query)
            self.assertNotIn("X-api-key", request.headers)

    def test_redacts_http_errors_and_invalid_key(self):
        class Failure:
            def open(self, request, timeout):
                raise HTTPError(f"https://example.test/{KEY}", 302, KEY, {}, None)

        with TemporaryDirectory() as directory:
            with self.assertRaisesRegex(SourceError, "^PropLine returned HTTP 302$"):
                PropLineSplits(KEY, directory, opener=Failure()).fetch(("NBA",))
            with self.assertRaisesRegex(SourceError, "^PropLine API key is invalid$"):
                PropLineSplits(KEY + "\n", directory)


if __name__ == "__main__":
    unittest.main()
