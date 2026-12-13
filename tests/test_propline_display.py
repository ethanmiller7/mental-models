import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from pipeline.common import instant
from pipeline.ledger.journal import Journal
from pipeline.ledger.propline_evidence import SOURCE, save_private, split_insight
from pipeline.ledger.propline_vault import PropLineVault
from pipeline.publish.propline_display import _github_id_token, _matchup_views, display_boards
from pipeline.sources.sportsbook_splits import betting_splits, normalize_feed


class PropLineDisplay(unittest.TestCase):
    def test_publish_uses_exact_reported_values_from_private_matching_fixture(self):
        start = "2026-12-13T23:30:00Z"
        as_of = "2026-12-13T22:58:00Z"
        checked = instant("2026-12-13T23:00:00Z")
        game = {"sport": "NBA", "id": "401900001", "start": start, "status": "upcoming",
                "home": {"id": "2"}, "away": {"id": "3"}, "markets": []}
        reported = [{"key": "away", "tickets": .58, "handle": .34}, {"key": "home", "tickets": .41, "handle": .65}]
        original = {"version": 1, "source": SOURCE, "fixtures": [{
            "sport": "NBA", "game_id": game["id"], "start": start, "home_id": "2", "away_id": "3",
            "markets": [{"family": "spread", "line": -3.5, "kind": "book", "provider": "DraftKings",
                         "provider_id": "draftkings", "scope": "full_game", "includes_overtime": True,
                         "settlement": "binary", "as_of": as_of, "sides": reported}],
        }]}
        default_feed = normalize_feed(original)
        selected = default_feed["fixtures"]["NBA:401900001"]["markets"][0]
        self.assertNotIn("reported_sides", selected)
        self.assertAlmostEqual(sum(side["tickets"] for side in selected["sides"]), 1)
        feed = normalize_feed(original, preserve_reported=True)
        vault = PropLineVault("local-display-test-token")
        board = betting_splits(game, feed, checked)
        save_private(game, vault, board)
        insight = split_insight(game, None, game["markets"], vault)
        released = {key: value for key, value in game.items() if key != "propline_private"}
        released["propline_split_insight"] = insight
        with tempfile.TemporaryDirectory() as tmp:
            journal = Journal(Path(tmp))
            bundles = display_boards({"games": [game]}, {"games": [released]}, journal, vault, checked)
            early_view = _matchup_views({"games": [game]}, journal, vault, checked)
            self.assertEqual(display_boards({"games": [game]}, early_view, journal, vault, checked), bundles)
            [row] = bundles["NBA"][game["id"]]["markets"]
            self.assertEqual(row, {"family": "spread", "line": -3.5, "match": "no_match", "market_id": None,
                                   "as_of": as_of, "sides": reported})
            self.assertNotIn("reported_sides", str(released))
            for altered in ({**released, "start": "2026-12-13T23:33:00Z"},
                            {**released, "home": released["away"]},
                            {**released, "propline_split_insight": {**insight, "as_of": start}}):
                self.assertFalse(display_boards({"games": [game]}, {"games": [altered]}, journal, vault, checked))
            stale = instant("2026-12-13T23:15:00Z")
            self.assertFalse(display_boards({"games": [game]}, {"games": [released]}, journal, vault, stale))

    def test_oidc_token_request_stays_on_github_and_uses_the_worker_origin(self):
        opener = Mock()
        opener.open.return_value = io.BytesIO(b'{"value":"fixture.jwt.token"}')
        environment = {"ACTIONS_ID_TOKEN_REQUEST_URL": "https://pipelinesghubeus6.actions.githubusercontent.com/oidc?v=2",
                       "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "local-runtime-test-token"}
        origin = "https://mental-models-propline.example.workers.dev"
        with patch.dict("os.environ", environment, clear=True):
            self.assertEqual(_github_id_token(opener, origin), "fixture.jwt.token")
        request = opener.open.call_args.args[0]
        self.assertTrue(request.full_url.endswith("&audience=https%3A%2F%2Fmental-models-propline.example.workers.dev"))
        self.assertEqual(request.unredirected_hdrs["Authorization"], "Bearer local-runtime-test-token")
        opener.reset_mock()
        for address in ("https://github.com/oidc", "https://actions.githubusercontent.com.attacker.example/id",
                        "https://example.example@pipelines.actions.githubusercontent.com/oidc",
                        "https://pipelines.actions.githubusercontent.com/oidc?audience=other"):
            with patch.dict("os.environ", {**environment, "ACTIONS_ID_TOKEN_REQUEST_URL": address}, clear=True):
                self.assertIsNone(_github_id_token(opener, origin))
        opener.open.assert_not_called()
