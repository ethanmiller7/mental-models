import io
import json
import unittest
from urllib.error import HTTPError

from pipeline.common import SourceError
from pipeline.sources.sportsbook_splits import SportsbookSplits, betting_splits, match_split_markets, normalize_feed


OBSERVED = "2026-12-13T22:00:00Z"


def split(provider, *, line=-3.5, handle=.65, kind="book", as_of="2026-12-13T21:56:00Z", **fields):
    return {"family": "spread", "line": line, "kind": kind, "provider": provider, "as_of": as_of,
            "scope": "full_game", "includes_overtime": True, "settlement": "binary", "sides": [
                {"key": "home", "tickets": .41, "handle": handle, "raw_tickets": 120},
                {"key": "away", "tickets": .59, "handle": 1 - handle},
            ], **fields}


def fixture(*markets, **fields):
    return {"sport": "WCBB", "game_id": "789", "home_id": "101", "away_id": "102",
            "start": "2026-12-13T22:45:00Z", "markets": list(markets), **fields}


def payload(*games):
    return {"version": 1, "source": "Licensed splits board", "fixtures": list(games)}


def market(line=-3.5, **fields):
    return {"id": "123", "category": "game_lines", "family": "spread", "main": True, "line": line,
            "sides": [{"key": "home"}, {"key": "away"}], "includes_overtime": True, **fields}


def game(*markets, **fields):
    return {"id": 789, "sport": "WCBB", "start": "2026-12-13T16:45:00-06:00",
            "home": {"id": 101}, "away": {"id": 102}, "markets": list(markets), **fields}


class TestSplits(unittest.TestCase):
    def test_equal_book_average_on_one_exact_line_and_sanitized_source_rows(self):
        feed = normalize_feed(payload(fixture(split("Circa", handle=.65), split("DraftKings", handle=.55),
                                             split("circa", as_of="2026-12-13T21:55:00Z", handle=.99),
                                             split("Different line", line=-4.5, handle=.90))))
        result = betting_splits(game(market()), feed, OBSERVED)
        self.assertEqual(result["status"], "verified")
        exact = [row for row in result["markets"] if row["comparable"]]
        avg = next(row for row in exact if row.get("consensus"))
        self.assertEqual((avg["count"], avg["kind"], avg["matched_market_id"]), (2, "aggregate", "123"))
        self.assertAlmostEqual(avg["sides"][1]["handle"], .60)
        self.assertNotIn("raw_tickets", json.dumps(result))
        self.assertEqual([row["match"] for row in result["markets"] if row["line"] == -4.5], ["different_line"])

    def test_licensed_aggregate_is_used_without_adding_constituent_books(self):
        feed = payload(fixture(split("A Book", handle=.90), split("Licensed aggregate", handle=.62, kind="aggregate", count=8),
                               split("Older aggregate", kind="aggregate", as_of="2026-12-13T21:55:00Z")))
        result = betting_splits(game(market()), feed, OBSERVED)
        self.assertEqual([row["provider"] for row in result["markets"]], ["Licensed aggregate", "A Book"])
        consensus = [row for row in result["markets"] if row.get("consensus")]
        self.assertEqual(len(consensus), 1)
        self.assertEqual(consensus[0]["count"], 8)
        self.assertAlmostEqual(consensus[0]["sides"][1]["handle"], .62)

    def test_rebind_exact_matching_and_grade_semantics(self):
        board = betting_splits(game(market()), payload(fixture(split("A Book"))), OBSERVED)
        rebound = match_split_markets(board, [market(-4.5)])
        self.assertEqual(rebound["markets"][0]["match"], "different_line")
        self.assertEqual(rebound["markets"][0]["as_of"], board["markets"][0]["as_of"])
        self.assertEqual(match_split_markets(board, [market(regulation_only=True)])["markets"][0]["match"], "different_terms")
        self.assertEqual(match_split_markets(board, [market(), market(id="alt")])["markets"][0]["match"], "no_match")
        integer = betting_splits(game(market(-4)), payload(fixture(split("A Book", line=-4))), OBSERVED)
        self.assertEqual(integer["markets"][0]["match"], "different_terms")
        self.assertIsNone(integer["markets"][0]["matched_market_id"])

    def test_exact_fixture_time_and_teams_with_duplicate_rejection(self):
        g = game(market())
        for board in (payload(fixture(split("A Book"), home_id="102", away_id="101")),
                      payload(fixture(split("A Book"), start="2026-12-13T22:44:59Z")),
                      payload(fixture(split("A Book")), fixture(split("A Book")))):
            self.assertEqual(betting_splits(g, board, OBSERVED)["status"], "no_match")

    def test_outdated_future_and_post_start_observations_do_not_train(self):
        g = game(market())
        for at in ("2026-12-13T21:44:59Z", "2026-12-13T22:00:01Z", "2026-12-13T21:52:00"):
            self.assertFalse(betting_splits(g, payload(fixture(split("A Book", as_of=at))), OBSERVED)["markets"])
        after_start = betting_splits(g, payload(fixture(split("A Book", as_of="2026-12-13T22:46:00Z"))),
                                     "2026-12-13T22:47:00Z")
        self.assertFalse(after_start["markets"])
        future_capture = betting_splits(g, payload(fixture(split("A Book"))), OBSERVED, as_of="2026-12-13T21:59:59Z")
        self.assertFalse(future_capture["markets"])

    def test_invalid_percentages_and_conflicting_same_time_records_are_omitted(self):
        invalid = split("Invalid")
        invalid["sides"][0]["tickets"] = .1
        board = payload(fixture(invalid, split("Conflict", handle=.61), split("Conflict", handle=.62), split("Usable")))
        result = betting_splits(game(market()), board, OBSERVED)
        self.assertEqual([row["provider"] for row in result["markets"]], ["Usable"])
        self.assertFalse(result["markets"][0].get("consensus"))

    def test_capture_after_receipt_retains_source_clock_and_normalizes_rounded_shares(self):
        rounded = split("A Book")
        rounded["sides"][0]["tickets"] = .42
        board = betting_splits(game(market()), payload(fixture(rounded)), OBSERVED, as_of="2026-12-13T22:05:00Z")
        self.assertEqual(board["observed_at"], OBSERVED)
        self.assertEqual(board["as_of"], rounded["as_of"])
        for metric in ("tickets", "handle"):
            self.assertAlmostEqual(sum(side[metric] for side in board["markets"][0]["sides"]), 1)

    def test_https_client_redacts_errors_and_uses_nonredirectable_authentication(self):
        class Opener:
            def open(self, request, timeout):
                self.request = request
                return io.BytesIO(json.dumps(payload(fixture(split("A Book")))).encode())

        opener = Opener()
        url = "https://feed.example.test/board?signature=hidden"
        reader = SportsbookSplits(opener, url, "secret-token")
        self.assertTrue(reader.fetch()["fixtures"])
        self.assertEqual(opener.request.unredirected_hdrs["Authorization"], "Bearer secret-token")
        self.assertNotIn("Authorization", opener.request.headers)

        class Failure:
            def open(self, request, timeout):
                raise HTTPError(url, 403, "Request to hidden endpoint", {}, None)

        for connection, address, token in ((Failure(), url, "secret-token"), (opener, "http://feed.example.test", None),
                                           (opener, url, "forged\nheader")):
            with self.assertRaises(SourceError) as error:
                SportsbookSplits(connection, address, token).fetch()
            self.assertNotIn("hidden", str(error.exception))
            self.assertNotIn("secret-token", str(error.exception))


if __name__ == "__main__":
    unittest.main()
