"""Match a licensed, normalized sportsbook splits feed to exact game contracts."""

from collections import defaultdict
from datetime import datetime, timedelta
import json
from math import isclose, isfinite
import re
from statistics import mean
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from pipeline.common import SPORTS, UTC, SourceError


VERSION = 1
FRESHNESS = timedelta(minutes=15)
FAMILIES = {"moneyline": ("away", "home"), "spread": ("away", "home"), "total": ("over", "under")}
PERCENTAGES = ("tickets", "handle")
MAX_BYTES = 8_000_000
MAX_FIXTURES = 5_000
MAX_ROWS = 250
ID = re.compile(r"[0-9A-Za-z_-]{1,100}")


def _time(value):
    try:
        result = value if isinstance(value, datetime) else datetime.fromisoformat(value.replace("Z", "+00:00"))
        return result.astimezone(UTC) if result.tzinfo is not None else None
    except (AttributeError, OverflowError, TypeError, ValueError):
        return None


def _iso(value):
    return value.isoformat().replace("+00:00", "Z")


def _number(value, lo, hi):
    return type(value) in (int, float) and lo <= value <= hi and isfinite(value)


def _id(value):
    return str(value) if type(value) in (str, int) and ID.fullmatch(str(value)) else None


def _label(value):
    return value.strip() if isinstance(value, str) and 0 < len(value.strip()) <= 100 and value.strip().isprintable() else None


def _line(family, value):
    if family == "moneyline":
        return value is None
    return _number(value, 0 if family == "total" else -1_000, 1_000)


def _row(row, *, preserve_reported=False):
    if not isinstance(row, dict):
        return None
    family, kind, line = row.get("family"), row.get("kind"), row.get("line")
    provider, at = _label(row.get("provider")), _time(row.get("as_of"))
    provider_id = row.get("provider_id")
    provider_id = _id(provider_id) if provider_id is not None else re.sub(r"[^a-z0-9]+", "", (provider or "").casefold())
    scope, overtime, settlement = row.get("scope"), row.get("includes_overtime"), row.get("settlement")
    if (not isinstance(family, str) or family not in FAMILIES or kind not in ("book", "aggregate")
            or not _line(family, line) or not provider or not provider_id or at is None or scope != "full_game"
            or type(overtime) is not bool or settlement not in ("binary", "push", "unknown")):
        return None
    sides = row.get("sides")
    if not isinstance(sides, list) or len(sides) != 2 or not all(isinstance(side, dict) for side in sides):
        return None
    keys = FAMILIES[family]
    if (not all(any(side.get("key") == key for side in sides) for key in keys)
            or not all(_number(side.get(metric), 0, 1) for metric in PERCENTAGES for side in sides)
            or not all(isclose(sum(side[metric] for side in sides), 1, abs_tol=.01001) for metric in PERCENTAGES)):
        return None
    ordered = sorted(sides, key=lambda side: keys.index(side["key"]))
    # Accept at most a point of published rounding, then keep a coherent
    # binary pair without overstating the source's precision.
    pair = {metric: [side[metric] / sum(item[metric] for item in ordered) for side in ordered] for metric in PERCENTAGES}
    count = row.get("count")
    return {"family": family, "line": line, "kind": kind, "provider": provider, "provider_id": provider_id.casefold(),
            "as_of": _iso(at), "scope": scope, "includes_overtime": overtime, "settlement": settlement,
            "sides": [{"key": key, **{metric: pair[metric][index] for metric in PERCENTAGES}}
                      for index, key in enumerate(keys)],
            **({"reported_sides": [{field: side[field] for field in ("key", *PERCENTAGES)} for side in ordered]}
               if preserve_reported else {}),
            **({"count": count} if kind == "aggregate" and type(count) is int and 1 <= count <= 10_000 else {})}


def normalize_feed(payload, *, preserve_reported=False):
    """Validate an authorized feed envelope and index its unique ESPN fixtures."""
    if (not isinstance(payload, dict) or type(payload.get("version")) is not int or payload["version"] != VERSION
            or not (source := _label(payload.get("source"))) or not isinstance(payload.get("fixtures"), list)
            or len(payload["fixtures"]) > MAX_FIXTURES):
        raise SourceError("Sportsbook splits feed returned an invalid envelope")
    fixtures, duplicate = {}, set()
    for row in payload["fixtures"]:
        if not isinstance(row, dict) or row.get("sport") not in SPORTS:
            continue
        sport = row["sport"]
        game_id, away_id, home_id = (_id(row.get(key)) for key in ("game_id", "away_id", "home_id"))
        start = _time(row.get("start"))
        markets = row.get("markets")
        if (not all((game_id, away_id, home_id, start)) or away_id == home_id
                or not isinstance(markets, list) or len(markets) > MAX_ROWS):
            continue
        address = f"{sport}:{game_id}"
        if address in fixtures:
            duplicate.add(address)
            continue
        fixtures[address] = {"sport": sport, "game_id": game_id, "away_id": away_id, "home_id": home_id,
                             "start": _iso(start), "markets": [entry for market in markets
                                 if (entry := _row(market, preserve_reported=preserve_reported)) is not None]}
    return {"version": VERSION, "source": source,
            "fixtures": {address: row for address, row in fixtures.items() if address not in duplicate}}


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class SportsbookSplits:
    """Read one authorized HTTPS board. Inject an opener in tests."""

    def __init__(self, client, url, token=None):
        self._client = client if client is not None else build_opener(_NoRedirect())
        self._url = url
        self._token = token

    def fetch(self):
        try:
            endpoint = urlsplit(self._url)
            if (endpoint.scheme != "https" or not endpoint.hostname or endpoint.username is not None
                    or endpoint.password is not None or endpoint.fragment):
                raise ValueError
            request = Request(self._url, headers={"Accept": "application/json", "User-Agent": "MentalModels/1.0"})
            if self._token:
                if not isinstance(self._token, str) or not re.fullmatch(r"[!-~]{1,8192}", self._token):
                    raise ValueError
                request.add_unredirected_header("Authorization", f"Bearer {self._token}")
            with self._client.open(request, timeout=8) as response:
                payload = response.read(MAX_BYTES + 1)
            if len(payload) > MAX_BYTES:
                raise SourceError("Sportsbook splits response exceeded its size limit")
            return normalize_feed(json.loads(payload))
        except HTTPError as error:
            raise SourceError(f"Sportsbook splits feed returned HTTP {error.code}") from None
        except (OSError, URLError, UnicodeError, TypeError, ValueError, RecursionError):
            raise SourceError("Sportsbook splits feed could not be read") from None


def _is_binary_line(market, line):
    if (market.get("includes_overtime") is not True or market.get("regulation_only") or market.get("protected")
            or market.get("split_on_tie") or market.get("exact_rule") == "fair_market"):
        return False
    # On whole-number handicaps/totals, a book can push while an exchange
    # resolves to one side or a fractional payout. Keep these display-only.
    return line is None or abs(line) % 1 == .5


def match_split_markets(board, exact_markets):
    """Rebind display rows to the specific pregame or frozen exchange lines shown."""
    mains = defaultdict(list)
    for market in exact_markets or ():
        family = market.get("family")
        if (market.get("category") == "game_lines" and market.get("main") is True and family in FAMILIES
                and _id(market.get("id"))):
            mains[family].append(market)
    rows = []
    for row in board.get("markets", ()):
        candidates = mains[row["family"]]
        match, market_id = "no_match", None
        if len(candidates) == 1:
            market = candidates[0]
            line = market.get("line")
            if not _line(row["family"], line) or line != row["line"]:
                match = "different_line"
            else:
                sides = market.get("sides") or ()
                keys = FAMILIES[row["family"]]
                binary = (len(sides) == 2 and all(any(side.get("key") == key for side in sides) for key in keys)
                          and _is_binary_line(market, line))
                if row["includes_overtime"] and row["settlement"] == "binary" and binary:
                    match, market_id = "exact", str(market["id"])
                else:
                    match = "different_terms"
        rows.append({**row, "match": match, "comparable": match == "exact", "matched_market_id": market_id})
    return {**board, "markets": rows}


def _latest(rows):
    by_provider = defaultdict(list)
    for row in rows:
        by_provider[row["kind"], row["provider_id"]].append(row)
    for rows in by_provider.values():
        latest_at = max(_time(row["as_of"]) for row in rows)
        latest = [row for row in rows if _time(row["as_of"]) == latest_at]
        if all(row == latest[0] for row in latest):
            yield latest[0]


def _aggregated_rows(group):
    deduped = list(_latest(group))
    aggregates = [row for row in deduped if row["kind"] == "aggregate" and row.get("count") != 1]
    books = sorted((row for row in deduped if row["kind"] == "book"), key=lambda row: row["provider_id"])
    if aggregates:
        chosen = max(aggregates, key=lambda row: (_time(row["as_of"]), row["provider_id"]))
        return [{**chosen, "consensus": True}, *books]
    if len(books) < 2:
        return deduped
    average = {**books[0], "kind": "aggregate", "provider": "Sportsbook average", "provider_id": "sportsbook_average",
               "count": len(books), "consensus": True, "as_of": _iso(min(_time(row["as_of"]) for row in books)),
               "sides": [{"key": key, **{metric: mean(row["sides"][index][metric] for row in books) for metric in PERCENTAGES}}
                         for index, key in enumerate(FAMILIES[books[0]["family"]])]}
    return [average, *books]


def betting_splits(game, feed, observed, as_of=None):
    """Match fresh, already-known bookmaker observations to an exact ESPN fixture."""
    received, capture = _time(observed), _time(as_of) if as_of is not None else _time(observed)
    start = _time(game.get("start"))
    if received is None or capture is None or start is None or received > capture or not feed:
        return {"status": "unavailable", "markets": []}
    if isinstance(feed.get("fixtures"), list):
        feed = normalize_feed(feed)
    source = feed.get("source")
    board = {"status": "no_match", "source": source, "observed_at": _iso(received), "as_of": None, "markets": []}
    row = (feed.get("fixtures") or {}).get(f'{game.get("sport")}:{game.get("id")}')
    if (not row or _time(row["start"]) != start
            or any(row[f"{side}_id"] != _id((game.get(side) or {}).get("id")) for side in ("away", "home"))):
        return board
    first = min(start, _time(game.get("actual_start")) or start)
    groups = defaultdict(list)
    for market in row["markets"]:
        updated = _time(market["as_of"])
        if updated is None or updated >= first or updated > received or not timedelta() <= capture - updated <= FRESHNESS:
            continue
        key = tuple(market[field] for field in ("family", "line", "includes_overtime", "settlement"))
        groups[key].append(market)
    markets = [market for key, group in sorted(groups.items()) for market in _aggregated_rows(group)]
    if not markets:
        return {**board, "status": "stale" if row["markets"] else "missing"}
    latest = max(_time(market["as_of"]) for market in markets)
    return match_split_markets({**board, "status": "verified", "as_of": _iso(latest), "markets": markets}, game.get("markets"))
