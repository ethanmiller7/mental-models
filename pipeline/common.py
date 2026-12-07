"""Shared time, JSON storage, and read-only HTTP utilities."""

import hashlib
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

SPORTS = ("NFL", "NBA", "CFB", "CBB", "WCBB")
COLLEGE_BASKETBALL = {"CBB", "WCBB"}
MATCHUP_TEAM_FIELDS = ("record", "rank")
CT = ZoneInfo("America/Chicago")
UTC = timezone.utc


def stamp(value):
    return value.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def instant(value):
    if isinstance(value, datetime):
        return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)
    return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(UTC)


def now():
    return datetime.now(UTC)


def day(value):
    return instant(value).astimezone(CT).date()


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True,
                       separators=(",", ":"), allow_nan=False) + "\n").encode()


def digest(value):
    return hashlib.sha256(json_bytes(value)).hexdigest()


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def write_json(path, value):
    path = Path(path)
    payload = json_bytes(value)
    if path.is_file() and path.read_bytes() == payload:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_suffix(path.suffix + ".pending")
    pending.write_bytes(payload)
    os.replace(pending, path)
    return True


class SourceError(RuntimeError):
    """A source could not provide a usable response."""


class Http:
    """Bounded, read-only HTTP with no credentials except explicit source headers."""

    def get_bytes(self, url, params=None, *, headers=None, timeout=12, retry=True):
        if urlsplit(url).scheme != "https":
            raise SourceError("Only HTTPS sources are accepted")
        if params:
            url += ("&" if "?" in url else "?") + urlencode(params, doseq=True)
        request = Request(url, headers={
            "User-Agent": "MentalModels/1.0 (public sports statistics and forecast verification)",
            "Accept": "application/json, text/plain, application/pdf, */*",
            **(headers or {}),
        })
        for attempt in range(2 if retry else 1):
            try:
                with urlopen(request, timeout=timeout) as response:
                    payload = response.read(128_000_001)
                if len(payload) > 128_000_000:
                    raise SourceError(f"{urlsplit(url).hostname}: response exceeded size limit")
                return payload
            except HTTPError as exc:
                if not retry or exc.code not in {408, 429, 500, 502, 503, 504} or attempt == 1:
                    raise SourceError(f"{urlsplit(url).hostname}: HTTP {exc.code}") from exc
                time.sleep(1.0)
            except (TimeoutError, URLError) as exc:
                if not retry or attempt == 1:
                    raise SourceError(f"{urlsplit(url).hostname}: {type(exc).__name__}") from exc
        raise SourceError("Request failed")

    def get_text(self, url, params=None, **options):
        return self.get_bytes(url, params, **options).decode("utf-8")

    def get_json(self, url, params=None, **options):
        try:
            return json.loads(self.get_bytes(url, params, **options))
        except (UnicodeError, ValueError) as exc:
            raise SourceError(f"{urlsplit(url).hostname}: invalid JSON") from exc
