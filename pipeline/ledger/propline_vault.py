"""Encrypt licensed PropLine snapshots before writing public ledger state."""

import base64
from datetime import datetime
import json
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from pipeline.common import SPORTS, UTC, json_bytes


VERSION = 1
NONCE_BYTES = 12
DOMAIN = b"Mental Models PropLine archive v1"


def _time(value):
    original = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    if original.utcoffset() is None:
        raise ValueError("Unqualified fixture timestamp")
    return original.astimezone(UTC).isoformat()


def _fixture_context(game):
    sport, game_id = game["sport"], game["id"]
    teams = [str(game[side]["id"] or "") for side in ("home", "away")]
    if (sport not in SPORTS or type(game_id) not in (str, int) or not str(game_id).strip()
            or not all(teams) or teams[0] == teams[1]):
        raise ValueError("Invalid fixture identity")
    capture = game.get("captured_at")
    return DOMAIN + json_bytes([sport, str(game_id), *teams, _time(game["start"]),
                                None if capture is None else _time(capture)])


class PropLineVault:
    def __init__(self, secret):
        if not isinstance(secret, str) or not secret.strip():
            raise ValueError("PropLine archive key is missing")
        key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=DOMAIN).derive(secret.encode("utf-8"))
        self._cipher = AESGCM(key)

    @classmethod
    def from_env(cls):
        secret = os.getenv("MM_PROPLINE_ARCHIVE_KEY", "").strip() or os.getenv("MM_PROPLINE_API_KEY", "").strip()
        return cls(secret) if secret else None

    def seal(self, game, payload, *, previous=None):
        """Seal JSON for this fixture and capture, retaining an unchanged envelope."""
        return self._seal(lambda: _fixture_context(game), payload, previous)

    def open(self, game, envelope):
        """Return a verified snapshot, or no data when verification fails."""
        return self._open(lambda: _fixture_context(game), envelope)

    def seal_crosswalk(self, sport, payload):
        return self._seal(lambda: self._crosswalk_context(sport), payload, None)

    def open_crosswalk(self, sport, envelope):
        return self._open(lambda: self._crosswalk_context(sport), envelope)

    @staticmethod
    def _crosswalk_context(sport):
        if sport not in SPORTS:
            raise ValueError("Invalid crosswalk sport")
        return DOMAIN + b" crosswalk " + sport.encode("ascii")

    def _seal(self, context, payload, previous):
        if not isinstance(payload, dict):
            raise ValueError("Invalid PropLine archive payload")
        try:
            plaintext = json_bytes(payload)
            associated_data = context()
        except (KeyError, OverflowError, TypeError, ValueError):
            raise ValueError("Invalid PropLine archive context or payload") from None
        if previous is not None and self._open(context, previous) == payload:
            return previous
        nonce = os.urandom(NONCE_BYTES)
        ciphertext = self._cipher.encrypt(nonce, plaintext, associated_data)
        return {"version": VERSION, "data": base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii")}

    def _open(self, context, envelope):
        if (not isinstance(envelope, dict) or envelope.keys() != {"version", "data"}
                or type(envelope["version"]) is not int or envelope["version"] != VERSION):
            return None
        try:
            raw = base64.b64decode(envelope["data"], altchars=b"-_", validate=True)
            plain = self._cipher.decrypt(raw[:NONCE_BYTES], raw[NONCE_BYTES:], context())
            payload = json.loads(plain)
        except (KeyError, TypeError, ValueError, OverflowError, InvalidTag):
            return None
        return payload if isinstance(payload, dict) else None
