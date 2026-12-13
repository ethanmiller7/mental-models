"""PropLine's authenticated, single-book DraftKings splits and event crosswalk."""

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import json
import logging
from math import isclose
from pathlib import Path
import re
import unicodedata
from urllib.error import HTTPError
from urllib.request import Request, build_opener

from pipeline.common import SPORTS, SourceError, now, read_json, write_json
from pipeline.sources.sportsbook_splits import (
    FAMILIES, FRESHNESS, MAX_BYTES, MAX_FIXTURES, _NoRedirect, _iso, _number, _time, normalize_feed,
)


API_URL = "https://api.prop-line.com/v1/sports"
SOURCE = "PropLine · DraftKings"
LOG = logging.getLogger(__name__)
SPORT_KEYS = {
    "NFL": "football_nfl", "NBA": "basketball_nba", "CFB": "football_ncaaf",
    "CBB": "basketball_ncaab", "WCBB": "basketball_ncaaw",
}
TEAM_NAMESPACES = {
    "NFL": "espn.nfl", "CFB": "espn.ncaaf", "CBB": "espn.ncaab", "WCBB": "espn.ncaaw",
}
ID_CACHE_AGE = timedelta(hours=1)
SPLITS_POLL_GAP = timedelta(minutes=12)
NBA_BOARD_TIP_OFFSET = timedelta(minutes=10)


class StaleBoard(SourceError):
    """The provider returned a board without a current, verified timestamp."""

# NBA Stats ID suffixes mapped to the ESPN team directory for the 30 active teams.
# PropLine's NBA crosswalk uses NBA Stats team IDs and leaves ESPN event IDs empty.
NBA_TO_ESPN = {
    1610612737: 1, 1610612738: 2, 1610612739: 5, 1610612740: 3, 1610612741: 4,  # ATL–CHI
    1610612742: 6, 1610612743: 7, 1610612744: 9, 1610612745: 10, 1610612746: 12,  # DAL–LAC
    1610612747: 13, 1610612748: 14, 1610612749: 15, 1610612750: 16, 1610612751: 17,  # LAL–BKN
    1610612752: 18, 1610612753: 19, 1610612754: 11, 1610612755: 20, 1610612756: 21,  # NYK–PHX
    1610612757: 22, 1610612758: 23, 1610612759: 24, 1610612760: 25, 1610612761: 28,  # POR–TOR
    1610612762: 26, 1610612763: 29, 1610612764: 27, 1610612765: 8, 1610612766: 30,  # UTA–CHA
}


def _digits(value):
    if type(value) in (str, int) and re.fullmatch(r"[0-9]{1,30}", str(value)):
        return str(value)
    return None


def _name(value):
    if not isinstance(value, str):
        return ""
    text = unicodedata.normalize("NFKD", value).casefold()
    return "".join(char for char in text if char.isalnum())


def _team(sport, value):
    if not isinstance(value, str):
        return None
    namespace, _, identifier = value.partition(":")
    if not (digits := _digits(identifier)):
        return None
    if sport == "NBA" and namespace == "nba":
        matched = NBA_TO_ESPN.get(int(digits))
        return str(matched) if matched is not None else None
    return digits if namespace == TEAM_NAMESPACES.get(sport) else None


def _identities(payload):
    """Return only the narrow identity crosswalk needed by later captures."""
    if not isinstance(payload, list) or len(payload) > MAX_FIXTURES:
        raise SourceError("PropLine returned an invalid event crosswalk")
    values, book_events = defaultdict(list), defaultdict(set)
    for row in payload:
        if not isinstance(row, dict) or not (identifier := _digits(row.get("id"))):
            continue
        books = row.get("books")
        book = books.get("draftkings") if isinstance(books, dict) else None
        if not isinstance(book, dict) or not (book_event := _digits(book.get("event_id"))):
            continue
        start = _time(row.get("commence_time"))
        names = [row.get(f"{side}_team") for side in ("home", "away")]
        teams = [row.get(f"{side}_team_id") for side in ("home", "away")]
        espn = row.get("espn_event_id")
        if (start is None or not all(isinstance(name, str) and 0 < len(name) <= 120 for name in names)
                or not all(team is None or isinstance(team, str) and re.fullmatch(r"[a-z0-9.]+:[0-9]{1,30}", team)
                           for team in teams)
                or espn is not None and not _digits(espn)):
            continue
        book_events[book_event].add(identifier)
        values[identifier].append({
            "espn_event_id": _digits(espn), "commence_time": _iso(start), "dk_event_id": book_event,
            "home_team": names[0], "away_team": names[1], "home_team_id": teams[0], "away_team_id": teams[1],
        })
    return {identifier: rows[0] for identifier, rows in values.items()
            if len(rows) == 1 and len(book_events[rows[0]["dk_event_id"]]) == 1}


def _game_lookup(sport, games):
    indexed, by_teams = defaultdict(list), defaultdict(list)
    for game in games:
        if game.get("sport") != sport or game.get("status") != "upcoming":
            continue
        identifier, start = _digits(game.get("id")), _time(game.get("start"))
        teams = tuple(_digits((game.get(side) or {}).get("id")) for side in ("home", "away"))
        if identifier and start and all(teams) and teams[0] != teams[1]:
            indexed[identifier].append(game)
            by_teams[start, *teams].append(game)
    return indexed, by_teams


def _resolve_fixture(sport, row, identity, leagues):
    start = _time(identity.get("commence_time"))
    board_start = _time(row.get("commence_time"))
    if start is None or board_start is None or _digits(row.get("dk_event_id")) != identity["dk_event_id"]:
        return None
    # DraftKings' NBA splits clock can be 10 minutes after the official
    # schedule. Only permit that observed offset against an exact ESPN fixture.
    if board_start != start and (sport != "NBA" or leagues is None or board_start - start != NBA_BOARD_TIP_OFFSET):
        return None
    names = tuple(_name(row.get(f"{side}_team")) for side in ("home", "away"))
    if not all(names) or names != tuple(_name(identity.get(f"{side}_team")) for side in ("home", "away")):
        return None
    source_teams = tuple(identity.get(f"{side}_team_id") for side in ("home", "away"))
    teams = tuple(_team(sport, team) for team in source_teams)
    if any(raw is not None and team is None for raw, team in zip(source_teams, teams, strict=True)):
        return None
    espn_id = _digits(identity.get("espn_event_id"))
    if leagues is None:
        return (espn_id, start, *teams) if espn_id and all(teams) and teams[0] != teams[1] else None
    by_espn_id, by_teams = leagues
    if espn_id:
        candidates = by_espn_id.get(espn_id, ())
    elif all(teams):
        candidates = by_teams.get((start, *teams), ())
    else:
        return None
    if len(candidates) != 1:
        return None
    game, = candidates
    if _time(game["start"]) != start:
        return None
    for index, side in enumerate(("home", "away")):
        team = game[side]
        if teams[index]:
            if teams[index] != _digits(team["id"]):
                return None
        elif not espn_id or names[index] != _name(team.get("name")):
            # A direct event ID with matching time and oriented full names
            # can bridge absent college team IDs. It cannot override an ID.
            return None
    return str(game["id"]), start, str(game["home"]["id"]), str(game["away"]["id"])


def _market(sport, family, rows, updated, fetched, start):
    if (not isinstance(rows, list) or len(rows) != 2
            or not all(isinstance(row, dict) and isinstance(row.get("side"), str) for row in rows)):
        return None
    actual = {row["side"]: row for row in rows}
    expected = FAMILIES[family]
    if actual.keys() != set(expected):
        return None
    points = [actual[key].get("point") for key in expected]
    if family == "moneyline":
        if any(point is not None for point in points):
            return None
        line = None
    elif not all(_number(point, -1_000, 1_000) for point in points):
        return None
    elif family == "spread" and points[0] == -points[1]:
        line = points[1]  # Proven away/home orientation, so retain the signed home line.
    elif family == "total" and points[0] == points[1] and points[0] > 0:
        line = points[0]
    else:
        return None
    changes = [_time(row.get("last_change_at")) for row in rows]
    if any(at is None or at > fetched or at >= start for at in changes):
        return None
    # An unchanged number can still be confirmed by a fresh source pull.
    # Some contract change times are newer than the board's source clock.
    as_of = max(updated, *changes)
    for field in ("bets_pct", "handle_pct"):
        if (not all(_number(row.get(field), 0, 100) for row in rows)
                or not isclose(sum(row[field] for row in rows), 100, abs_tol=1.001)):
            return None
    pushable = (sport == "NFL" and family == "moneyline") or (line is not None and abs(line) % 1 != .5)
    return {
        "family": family, "line": line, "kind": "book", "provider": "DraftKings",
        "provider_id": "draftkings", "as_of": _iso(as_of), "scope": "full_game",
        "includes_overtime": True, "settlement": "push" if pushable else "binary",
        "sides": [{"key": key, "tickets": actual[key]["bets_pct"] / 100, "handle": actual[key]["handle_pct"] / 100}
                  for key in expected],
    }


def _fixtures(sport, payload, identities, games, observed):
    if (not isinstance(payload, dict) or payload.get("sport") != SPORT_KEYS[sport]
            or payload.get("source") != "draftkings" or not isinstance(payload.get("games"), list)
            or len(payload["games"]) > MAX_FIXTURES):
        raise SourceError("PropLine returned an invalid DraftKings board")
    updated = _time(payload.get("source_updated_at"))
    fetched = _time(payload.get("fetched_at", observed))
    if (updated is None or fetched is None or not updated <= fetched <= observed
            or observed - updated > FRESHNESS):
        raise StaleBoard("PropLine DraftKings board is stale or lacks a valid source clock")
    leagues = _game_lookup(sport, games) if games is not None else None
    for row in payload["games"]:
        if not isinstance(row, dict) or not isinstance(row.get("markets"), dict):
            continue
        identity = identities.get(_digits(row.get("event_id")))
        fixture = _resolve_fixture(sport, row, identity, leagues) if identity is not None else None
        if not fixture or fixture[1] <= observed:
            continue
        identifier, start, home, away = fixture
        markets = [market for family in FAMILIES
                   if (market := _market(sport, family, row["markets"].get(family), updated, fetched, start)) is not None]
        if markets:
            yield {"sport": sport, "game_id": identifier, "start": _iso(start),
                   "home_id": home, "away_id": away, "markets": markets}


def _read_cache(path):
    try:
        data = read_json(path, {})
    except (OSError, UnicodeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


class PropLineSplits:
    """Acquire exact pregame readings without persisting ticket or money shares."""

    def __init__(self, api_key, cache_dir, *, vault=None, clock=now, opener=None):
        if not isinstance(api_key, str) or not re.fullmatch(r"[!-~]{1,4096}", api_key):
            raise SourceError("PropLine API key is invalid")
        self._api_key = api_key
        self._cache = Path(cache_dir)
        self._vault = vault
        self._clock = clock
        self._opener = opener if opener is not None else build_opener(_NoRedirect())

    def _read(self, sport, endpoint):
        address = f"{API_URL}/{SPORT_KEYS[sport]}/{endpoint}"
        request = Request(address, headers={"Accept": "application/json", "User-Agent": "MentalModels/1.0"})
        request.add_unredirected_header("X-API-Key", self._api_key)
        try:
            with self._opener.open(request, timeout=8) as response:
                data = response.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise SourceError("PropLine response exceeded its size limit")
            return json.loads(data)
        except HTTPError as error:
            raise SourceError(f"PropLine returned HTTP {error.code}") from None
        except (OSError, UnicodeError, ValueError, RecursionError):
            raise SourceError("PropLine response could not be read") from None

    def _read_identity_index(self, sport, checked):
        path = self._cache / f"{sport.lower()}-ids.json"
        cached = _read_cache(path)
        if self._vault is not None:
            cached = self._vault.open_crosswalk(sport, cached) or {}
        saved = _time(cached.get("checked_at"))
        if (saved is not None and timedelta(0) <= checked - saved < ID_CACHE_AGE
                and isinstance(cached.get("events"), dict)):
            return cached["events"]
        index = _identities(self._read(sport, "ids"))
        record = {"checked_at": _iso(checked), "events": index}
        write_json(path, self._vault.seal_crosswalk(sport, record) if self._vault is not None else record)
        return index

    def _sport_fixtures(self, sport, games):
        checked = self._clock()
        poll_path = self._cache / f"{sport.lower()}-poll.json"
        previous = _time(_read_cache(poll_path).get("attempted_at"))
        if previous is not None and timedelta(0) <= checked - previous < SPLITS_POLL_GAP:
            return None
        write_json(poll_path, {"attempted_at": _iso(checked)})
        board = self._read(sport, "splits")
        identities = self._read_identity_index(sport, checked)
        observed = self._clock()
        return list(_fixtures(sport, board, identities, games, observed)), observed

    def fetch(self, sports=SPORTS, *, games=None, report_failures=False):
        requested = set(sports)
        selected = [sport for sport in SPORTS if sport in requested]
        games = tuple(games) if games is not None else None
        fixtures, errors, checks = [], [], {}
        if selected:
            with ThreadPoolExecutor(max_workers=3) as pool:
                tasks = [pool.submit(self._sport_fixtures, sport, games) for sport in selected]
                for sport, task in zip(selected, tasks, strict=True):
                    try:
                        result = task.result()
                        if result is None:
                            checks[sport] = {"status": "throttled"}
                        else:
                            rows, observed = result
                            fixtures.extend(rows)
                            checks[sport] = {"status": "polled", "observed_at": _iso(observed)}
                    except SourceError as error:
                        LOG.warning("PropLine %s unavailable. %s", sport, error)
                        checks[sport] = {"status": "stale" if isinstance(error, StaleBoard) else "unavailable"}
                        errors.append(error)
        if not report_failures and errors and len(errors) == len(selected):
            raise errors[0]
        feed = normalize_feed({"version": 1, "source": SOURCE, "fixtures": fixtures}, preserve_reported=True)
        for sport, check in checks.items():
            if check["status"] != "polled":
                continue
            count = sum(fixture["sport"] == sport and bool(fixture["markets"]) for fixture in feed["fixtures"].values())
            LOG.info("PropLine %s matched %d pregame fixtures", sport, count)
        feed["checks"] = checks
        return feed
