import base64
import json
import unittest
from unittest.mock import patch

from pipeline.ledger.propline_vault import PropLineVault


class PropLineVaultTest(unittest.TestCase):
    def setUp(self):
        self.vault = PropLineVault("test-archive-key")
        self.game = {"sport": "NFL", "id": 401778815, "start": "2026-12-13T18:00:00Z",
                     "home": {"id": "3"}, "away": {"id": "4"}}
        self.payload = {"board": {"provider": "Test-book-source-label", "tickets": .41, "handle": .65},
                        "candidate": {"gap": .24}}

    def test_authenticated_roundtrip_and_no_plaintext(self):
        envelope = self.vault.seal(self.game, self.payload)
        encoded = json.dumps(envelope)
        self.assertEqual(self.vault.open(self.game, json.loads(encoded)), self.payload)
        for text in ("Test-book-source-label", "tickets", "handle", "candidate", "test-archive-key"):
            self.assertNotIn(text, encoded)
        self.assertNotEqual(self.vault.seal(self.game, self.payload), envelope)
        self.assertEqual(self.vault.seal(self.game, self.payload, previous=envelope), envelope)

    def test_fixture_identity_and_capture_are_authenticated(self):
        captured = {**self.game, "captured_at": "2026-12-13T17:42:40.001Z"}
        envelope = self.vault.seal(captured, self.payload)
        equivalent = {**captured, "id": str(self.game["id"]), "start": "2026-12-13T12:00:00-06:00"}
        self.assertEqual(self.vault.open(equivalent, envelope), self.payload)
        for identity in ({"id": 5}, {"sport": "NBA"}, {"start": "2026-12-13T18:00:01Z"},
                         {"home": captured["away"], "away": captured["home"]},
                         {"captured_at": "2026-12-13T17:42:40.002Z"}, {"captured_at": None}):
            self.assertIsNone(self.vault.open({**captured, **identity}, envelope))

    def test_wrong_key_corruption_and_bad_envelopes_fail_closed(self):
        envelope = self.vault.seal(self.game, self.payload)
        self.assertIsNone(PropLineVault("wrong-key").open(self.game, envelope))
        raw = bytearray(base64.urlsafe_b64decode(envelope["data"]))
        raw[-1] ^= 1
        damaged = {**envelope, "data": base64.urlsafe_b64encode(raw).decode("ascii")}
        for bad in (damaged, {}, {**envelope, "board": self.payload}, {**envelope, "version": 2}, {**envelope, "version": True},
                    {**envelope, "data": "%%%"}, {**envelope, "data": "YWJj"}):
            self.assertIsNone(self.vault.open(self.game, bad))

    def test_archive_key_survives_api_key_rotation(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertIsNone(PropLineVault.from_env())
        with patch.dict("os.environ", {"MM_PROPLINE_API_KEY": "api-key"}, clear=True):
            self.assertEqual(PropLineVault.from_env().open(self.game, PropLineVault("api-key").seal(self.game, self.payload)),
                             self.payload)
        archive = self.vault.seal(self.game, self.payload)
        with patch.dict("os.environ", {"MM_PROPLINE_API_KEY": "changed-api-key", "MM_PROPLINE_ARCHIVE_KEY": "test-archive-key"},
                        clear=True):
            self.assertEqual(PropLineVault.from_env().open(self.game, archive), self.payload)
