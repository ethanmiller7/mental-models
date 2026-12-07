"""Incremental public archive for presentation-only matchup nuggets."""

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import csv
from datetime import date, datetime, timedelta
import gzip
from http.client import HTTPException
import json
import logging
import os
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from pipeline.common import SPORTS, day, instant, now, stamp
from pipeline.models.settings import SPORTS as SPORT_SETTINGS
from pipeline.sources.historical import Historical

from .archive_sources import (
    Release, number, parse_game, parse_official, parse_player, parse_team, parse_venue, releases_for,
    validate_columns, value, venue_name,
)


LOG = logging.getLogger(__name__)
DEFAULT_SEASONS = 10
DEFAULT_WORKERS = 4
SIDES = ("away", "home")
VENUE_RELEASE = Release("CFB", 0, "venues", "https://api.collegefootballdata.com/venues")
SCHEMA = """
CREATE TABLE IF NOT EXISTS games (
    sport TEXT NOT NULL,
    season INTEGER NOT NULL,
    game_id TEXT NOT NULL,
    source_game_id TEXT NOT NULL,
    game_date TEXT NOT NULL,
    start TEXT NOT NULL,
    status TEXT NOT NULL,
    away_id TEXT NOT NULL,
    home_id TEXT NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (sport, season, game_id)
);
CREATE INDEX IF NOT EXISTS games_by_date ON games (sport, status, game_date);
CREATE INDEX IF NOT EXISTS games_by_id ON games (sport, game_id, status);
CREATE INDEX IF NOT EXISTS games_by_away ON games (sport, away_id, game_date);
CREATE INDEX IF NOT EXISTS games_by_home ON games (sport, home_id, game_date);
CREATE TABLE IF NOT EXISTS team_boxes (
    sport TEXT NOT NULL,
    season INTEGER NOT NULL,
    game_id TEXT NOT NULL,
    team_id TEXT NOT NULL,
    source TEXT NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (sport, season, game_id, team_id)
);
CREATE INDEX IF NOT EXISTS team_boxes_by_game ON team_boxes (sport, game_id);
CREATE TABLE IF NOT EXISTS players (
    sport TEXT NOT NULL,
    season INTEGER NOT NULL,
    game_id TEXT NOT NULL,
    team_id TEXT NOT NULL,
    player_id TEXT NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (sport, season, game_id, team_id, player_id)
);
CREATE INDEX IF NOT EXISTS players_by_game ON players (sport, game_id);
CREATE INDEX IF NOT EXISTS players_by_team ON players (sport, team_id, season);
CREATE TABLE IF NOT EXISTS game_features (
    sport TEXT NOT NULL,
    season INTEGER NOT NULL,
    game_id TEXT NOT NULL,
    dataset TEXT NOT NULL,
    source TEXT NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (sport, season, game_id, dataset)
);
CREATE INDEX IF NOT EXISTS game_features_by_game ON game_features (sport, game_id);
CREATE TABLE IF NOT EXISTS venue_geography (
    venue_id TEXT NOT NULL,
    normalized_name TEXT NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (venue_id, normalized_name)
);
CREATE TABLE IF NOT EXISTS source_status (
    sport TEXT NOT NULL,
    season INTEGER NOT NULL,
    dataset TEXT NOT NULL,
    source TEXT NOT NULL,
    status TEXT NOT NULL,
    checked_at TEXT NOT NULL,
    loaded_at TEXT,
    row_count INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    PRIMARY KEY (sport, season, dataset)
);
"""
DATA_TABLE = {"schedule": "games", "team_box": "team_boxes", "player_box": "players"}


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def download_csv(url, destination):
    request = Request(url, headers={"User-Agent": "Mental-Models-Nugget-Archive/1.0", "Accept": "*/*"})
    with urlopen(request, timeout=40) as response, destination.open("wb") as target:
        expected = response.headers.get("Content-Length")
        shutil.copyfileobj(response, target)
    if expected and destination.stat().st_size != int(expected):
        raise OSError("public release content length does not match the response")


def _rows(path):
    with path.open("rb") as stream:
        compressed = stream.read(2) == b"\x1f\x8b"
    opener = gzip.open if compressed else Path.open
    with opener(path, "rt", encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source, strict=True)
        yield reader.fieldnames, reader


def _fixture_index(db, release):
    query = """SELECT game_id, source_game_id, away_id, home_id, start, payload FROM games
               WHERE sport = ? AND season = ? AND status = 'final'"""
    return {source_id: (game_id, away, home, start, payload)
            for game_id, source_id, away, home, start, payload in db.execute(query, (release.sport, release.season))}


def _write_games(db, release, rows, observed_at):
    values = {}
    for row in rows:
        if event := parse_game(release, row, observed_at):
            values[event["id"]] = (
                release.sport, release.season, event["id"], event.get("source_id", event["id"]),
                day(event["start"]).isoformat(), event["start"], event["status"],
                event["away"]["id"], event["home"]["id"], _json(event),
            )
    db.executemany("INSERT INTO games VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", values.values())
    return len(values)


def _write_boxes(db, release, rows):
    fixtures = _fixture_index(db, release)
    prefix = release.sport, release.season
    count = 0
    batch = []
    player_box = release.dataset == "player_box"
    if player_box:
        sql = """INSERT INTO players VALUES (?, ?, ?, ?, ?, ?)
                 ON CONFLICT(sport, season, game_id, team_id, player_id) DO UPDATE SET
                 payload=json_patch(players.payload, excluded.payload)"""
    else:
        sql = "INSERT OR REPLACE INTO team_boxes VALUES (?, ?, ?, ?, ?, ?)"
    for row in rows:
        parsed = parse_player(release, row) if player_box else parse_team(release, row)
        if not parsed or parsed[0] not in fixtures:
            continue
        game_id, away, home, start, fixture = fixtures[parsed[0]]
        if player_box:
            player = parsed[1]
            if player["team_id"] not in (away, home):
                continue
            if release.sport == "NFL":
                side = "away" if player["team_id"] == away else "home"
                starter = json.loads(fixture)[side].get("qb_id")
                if starter and player.get("position") == "QB":
                    player["starter"] = player["id"] == starter
            player.update({"start": start, "game_id": game_id})
            record = (*prefix, game_id, player["team_id"], player["id"], _json(player))
        else:
            _, team_id, stats = parsed
            if team_id not in (away, home):
                continue
            record = (*prefix, game_id, team_id, release.url, _json(stats))
        batch.append(record)
        if len(batch) >= 1000:
            db.executemany(sql, batch)
            count += len(batch)
            batch.clear()
    db.executemany(sql, batch)
    count += len(batch)
    if count:
        return db.execute(f"SELECT count(*) FROM {DATA_TABLE[release.dataset]} WHERE sport=? AND season=?",
                          prefix).fetchone()[0]
    return 0


def _write_features(db, release, rows):
    fixtures = _fixture_index(db, release)
    games = defaultdict(dict)
    for row in rows:
        if release.dataset == "officials":
            parsed = parse_official(release, row)
            if parsed and parsed[0] in fixtures:
                identifier, official = parsed
                key = official.get("id") or official["name"].casefold()
                games[identifier][key] = official
            continue
        identifier = value(row, "game_id")
        if identifier not in fixtures:
            continue
        _, away, home, _, _ = fixtures[identifier]
        team = value(row, "pos_team_id" if release.dataset == "drives" else "team_id")
        if team not in (away, home):
            continue
        if release.dataset == "drives":
            stats = {key: val for key in ("drives", "plays_per_drive", "yards_per_drive", "avg_field_position")
                     if (val := number(row.get(key))) is not None}
            if "drives" in stats and 0 < stats["drives"] <= 40:
                games[identifier][team] = stats
        else:
            period, points = number(row.get("period")), number(row.get("value"))
            if type(period) is int and period > 0 and type(points) is int and points >= 0:
                previous = games[identifier].setdefault(team, {})
                previous[period] = points if period not in previous or previous[period] == points else None

    values = []
    for identifier, payload in games.items():
        game_id, away, home, _, raw = fixtures[identifier]
        if release.dataset == "officials":
            data = list(payload.values())
        elif release.dataset == "drives":
            data = payload
        else:
            scores = json.loads(raw)["score"]
            data = {}
            for side, team in (("away", away), ("home", home)):
                periods = payload.get(team, {})
                points = [periods[period] for period in sorted(periods)]
                if (len(points) >= 4 and sorted(periods) == list(range(1, len(points) + 1))
                        and None not in points and sum(points) == scores[side]):
                    data[side] = points
            if set(data) != set(SIDES) or len(data["away"]) != len(data["home"]):
                continue
        values.append((release.sport, release.season, game_id, release.dataset, release.url, _json(data)))
    db.executemany("INSERT INTO game_features VALUES (?, ?, ?, ?, ?, ?)", values)
    return len(values)


def _write_release(db, release, path, observed_at):
    table = DATA_TABLE.get(release.dataset, "game_features")
    partition = release.sport, release.season
    checked_at = observed_at.isoformat()
    with db:
        db.execute("BEGIN IMMEDIATE")
        prior = db.execute(
            "SELECT loaded_at, row_count FROM source_status WHERE sport=? AND season=? AND dataset=?",
            (*partition, release.dataset),
        ).fetchone()
        if prior and prior[0] and instant(prior[0]) >= observed_at:
            return prior[1]
        if table == "game_features":
            db.execute("DELETE FROM game_features WHERE sport=? AND season=? AND dataset=?", (*partition, release.dataset))
        else:
            db.execute(f"DELETE FROM {table} WHERE sport=? AND season=?", partition)
        for columns, rows in _rows(path):
            validate_columns(release, columns)
            if table == "games":
                count = _write_games(db, release, rows, observed_at)
            elif table == "game_features":
                count = _write_features(db, release, rows)
            else:
                count = _write_boxes(db, release, rows)
        if not count:
            raise ValueError("source contained no usable records for this source and season")
        db.execute(
            """INSERT INTO source_status VALUES (?, ?, ?, ?, 'loaded', ?, ?, ?, NULL)
               ON CONFLICT(sport, season, dataset) DO UPDATE SET
               source=excluded.source, status=excluded.status, checked_at=excluded.checked_at,
               loaded_at=excluded.loaded_at, row_count=excluded.row_count, error=NULL""",
            (*partition, release.dataset, release.url, checked_at, checked_at, count),
        )
    return count


def _record_failure(db, release, error):
    detail = str(error)[:500]
    status = "unavailable" if isinstance(error, HTTPError) and error.code in (404, 410) else "error"
    with db:
        db.execute(
            """INSERT INTO source_status VALUES (?, ?, ?, ?, ?, ?, NULL, 0, ?)
               ON CONFLICT(sport, season, dataset) DO UPDATE SET
               source=excluded.source, status=excluded.status, checked_at=excluded.checked_at, error=excluded.error""",
            (release.sport, release.season, release.dataset, release.url, status, now().isoformat(), detail),
        )
    LOG.warning("%s %s %s %s: %s", release.sport, release.season, release.dataset, status, detail)


def _pending_releases(db, as_of, seasons, force):
    previous = {(sport, year, name, source): (status, instant(checked_at))
                for sport, year, name, source, status, checked_at in
                db.execute("SELECT sport, season, dataset, source, status, checked_at FROM source_status")}
    cutoff = now()
    for sport in SPORTS:
        years = Historical._years(sport, as_of, seasons)
        for year in years:
            for release in releases_for(sport, year):
                status, checked = previous.get((sport, year, release.dataset, release.url), (None, cutoff))
                refresh_age = timedelta(hours=12) if year == years.start else timedelta(days=7)
                if not force and status == "loaded" and (year < years.start - 1 or cutoff - checked < refresh_age):
                    continue
                if not force and status == "unavailable" and cutoff - checked < timedelta(days=7):
                    continue
                yield release


def _fetch_venues(key):
    request = Request(VENUE_RELEASE.url, headers={"Authorization": f"Bearer {key}", "Accept": "application/json"})
    with urlopen(request, timeout=25) as response:
        return json.load(response)


def _refresh_venues(db, key, fetch):
    observed = now()
    with db:
        db.execute("BEGIN IMMEDIATE")
        previous = db.execute(
            "SELECT checked_at FROM source_status WHERE sport='CFB' AND season=0 AND dataset='venues'",
        ).fetchone()
        if previous and observed - instant(previous[0]) < timedelta(days=30):
            return
        db.execute(
            """INSERT INTO source_status VALUES ('CFB', 0, 'venues', ?, 'checking', ?, NULL, 0, NULL)
               ON CONFLICT (sport, season, dataset) DO UPDATE SET
               checked_at=excluded.checked_at, status=excluded.status, error=NULL""",
            (VENUE_RELEASE.url, observed.isoformat()),
        )
    try:
        rows = fetch(key)
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ValueError("venue directory did not return an array of records")
        records = {}
        for row in rows:
            if entry := parse_venue(row):
                identifier, name, geography = entry
                previous = records.setdefault((identifier, name), geography)
                if previous != geography:
                    records[(identifier, name)] = None
        values = [(identifier, name, _json(geography)) for (identifier, name), geography in records.items() if geography]
        if not values:
            raise ValueError("venue directory contained no usable geography")
    except (OSError, ValueError, RuntimeError, HTTPException) as error:
        _record_failure(db, VENUE_RELEASE, error)
        return
    with db:
        db.execute("DELETE FROM venue_geography")
        db.executemany("INSERT INTO venue_geography VALUES (?, ?, ?)", values)
        db.execute(
            """UPDATE source_status SET status='loaded', loaded_at=?, row_count=?, error=NULL
               WHERE sport='CFB' AND season=0 AND dataset='venues'""",
            (now().isoformat(), len(values)),
        )
    LOG.info("CFBD venue geography: %d exact venue records", len(values))


def refresh(output, as_of, *, seasons=DEFAULT_SEASONS, workers=DEFAULT_WORKERS, force=False, fetch=download_csv,
            venue_key=None, fetch_venues=_fetch_venues):
    """Update only requested seasons. Each failed source leaves its prior records intact."""
    if seasons < 1 or workers < 1:
        raise ValueError("seasons and workers must both be positive")
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(output, timeout=90)) as db:
        db.executescript(SCHEMA)
        pending = list(_pending_releases(db, as_of, seasons, force))
        LOG.info("Refreshing %d historical archive source-season partitions", len(pending))
        with TemporaryDirectory(prefix="mm-nugget-archive-", dir=output.parent) as temp:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                for schedules in (True, False):
                    requested = [release for release in pending if (release.dataset == "schedule") is schedules]
                    grouped = {}
                    for release in requested:
                        grouped.setdefault(release.url, []).append(release)
                    groups = list(grouped.items())
                    for offset in range(0, len(groups), workers):
                        active = groups[offset:offset + workers]
                        futures = []
                        for index, (url, releases) in enumerate(active):
                            path = Path(temp) / f"{offset + index}.csv"
                            futures.append((pool.submit(fetch, url, path), path, releases))
                        for future, path, releases in futures:
                            try:
                                future.result()
                                observed_at = now()
                            except (OSError, RuntimeError, ValueError, HTTPException) as error:
                                for release in releases:
                                    _record_failure(db, release, error)
                            else:
                                for release in releases:
                                    try:
                                        count = _write_release(db, release, path, observed_at)
                                    except (OSError, RuntimeError, ValueError, EOFError, csv.Error,
                                            sqlite3.IntegrityError) as error:
                                        _record_failure(db, release, error)
                                    else:
                                        LOG.info("%s %s %s: %d", release.sport, release.season, release.dataset, count)
                            finally:
                                path.unlink(missing_ok=True)
        if venue_key:
            _refresh_venues(db, venue_key, fetch_venues)
        return dict(db.execute("SELECT sport, count(*) FROM games WHERE status='final' GROUP BY sport"))


def _read_database(path):
    absolute = Path(path).resolve()
    return sqlite3.connect(absolute.as_uri() + "?mode=ro", uri=True, timeout=25)


def _as_of(before):
    if isinstance(before, datetime) or (isinstance(before, str) and ("T" in before or " " in before)):
        return instant(before), False
    return date.fromisoformat(before) if isinstance(before, str) else before, True


def _venue_lookup(db, before=None):
    if before is not None:
        state = db.execute(
            "SELECT loaded_at FROM source_status WHERE sport='CFB' AND season=0 AND dataset='venues'",
        ).fetchone()
        if not state or not state[0] or instant(state[0]) > before:
            return {}
    return {(identifier, name): json.loads(payload) for identifier, name, payload
            in db.execute("SELECT venue_id, normalized_name, payload FROM venue_geography")}


def _attach_geography(game, directory):
    venue = game.get("venue") or {}
    key = str(venue.get("id") or ""), venue_name(venue.get("name"))
    if geography := directory.get(key):
        game["venue"] = {**geography, **venue, "geography_source": VENUE_RELEASE.url}


def read_fixture(path, sport, game_id, before):
    """Read an upcoming fixture only from a snapshot observed before pregame capture."""
    if not path or not Path(path).is_file():
        return None
    cutoff, date_only = _as_of(before)
    if date_only:
        return None
    with closing(_read_database(path)) as db:
        query = "SELECT payload FROM games WHERE sport=? AND game_id=? AND status='upcoming'"
        for (payload,) in db.execute(query, (sport, str(game_id))):
            row = json.loads(payload)
            if instant(row["observed_at"]) <= cutoff < instant(row["start"]):
                _attach_geography(row, _venue_lookup(db, cutoff))
                return row
    return None


def _enrich(db, sport, games, include_players):
    identifiers = list(games)
    for offset in range(0, len(identifiers), 500):
        chunk = identifiers[offset:offset + 500]
        conditions = " WHERE sport=? AND game_id IN (" + ",".join("?" for _ in chunk) + ")"
        parameters = (sport, *chunk)
        for game_id, season, team_id, source, payload in db.execute(
                "SELECT game_id, season, team_id, source, payload FROM team_boxes" + conditions, parameters):
            game = games[game_id]
            if game["season"] != season:
                continue
            for side in SIDES:
                if game[side]["id"] == team_id:
                    game[side]["stats"] = json.loads(payload)
                    game.setdefault("sources", {})["team_box"] = source
        for game_id, season, dataset, source, payload in db.execute(
                "SELECT game_id, season, dataset, source, payload FROM game_features" + conditions, parameters):
            game = games[game_id]
            if game["season"] != season:
                continue
            feature = json.loads(payload)
            if dataset == "periods":
                game.update({"period_scores": feature, "regulation_periods": 4})
            elif dataset == "officials":
                game["officials"] = feature
            elif dataset == "drives":
                for side in SIDES:
                    if stats := feature.get(game[side]["id"]):
                        game[side].setdefault("stats", {}).update(stats)
            game.setdefault("sources", {})[dataset] = source
        if include_players:
            for game_id, season, payload in db.execute(
                    "SELECT game_id, season, payload FROM players" + conditions, parameters):
                player = json.loads(payload)
                game = games[game_id]
                if season == game["season"] and player["team_id"] in {game[side]["id"] for side in SIDES}:
                    game.setdefault("players", []).append(player)
                    game.setdefault("sources", {})["player_box"] = player["source"]


def read_history(path, sport, before, *, team_ids=None, include_players=True):
    """Read eligible finals before a Central date or as known by an exact UTC cutoff."""
    if not path or not Path(path).is_file():
        return []
    cutoff, date_only = _as_of(before)
    sql = """SELECT start, season, game_id, payload FROM games WHERE sport=? AND status='final' AND game_date"""
    central_date = cutoff if date_only else day(cutoff)
    query = sql + (" < ?" if date_only else " <= ?")
    parameters = [sport, central_date.isoformat()]
    if team_ids is not None:
        terms = tuple(dict.fromkeys(str(team) for team in team_ids if team))
        if not terms:
            return []
        slots = ",".join("?" for _ in terms)
        query += f" AND (away_id IN ({slots}) OR home_id IN ({slots}))"
        parameters.extend((*terms, *terms))
    games = {}
    first_order = {}
    last_order = {}
    buffer_hours = SPORT_SETTINGS[sport].final_buffer_hours
    with closing(_read_database(path)) as db:
        directory = _venue_lookup(db)
        for start, season, game_id, payload in db.execute(query, parameters):
            game = json.loads(payload)
            if not date_only:
                ready = (instant(game["final_at"]) if game.get("final_at")
                         else instant(game["start"]) + timedelta(hours=buffer_hours))
                if ready > cutoff:
                    continue
            # Keep the reader's chronological order and newest payload per ID.
            # Sort the small keys in memory without a SQLite temp sort of the JSON.
            identifier = game["id"]
            order = (start, season, game_id)
            first_order[identifier] = min(first_order.get(identifier, order), order)
            if identifier not in last_order or order > last_order[identifier]:
                games[identifier] = game
                last_order[identifier] = order
        games = {identifier: games[identifier] for identifier in sorted(games, key=first_order.__getitem__)}
        for game in games.values():
            _attach_geography(game, directory)
        _enrich(db, sport, games, include_players)
    return list(games.values())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--as-of", type=date.fromisoformat, required=True)
    parser.add_argument("--seasons", type=int, default=DEFAULT_SEASONS)
    parser.add_argument("--workers", type=int, default=DEFAULT_WORKERS)
    parser.add_argument("--force", action="store_true", help="retry every requested source and season")
    args = parser.parse_args()
    if args.seasons < 1 or not 1 <= args.workers <= 16:
        parser.error("--seasons requires a positive count and --workers requires a value from 1 to 16")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    counts = refresh(args.output, args.as_of, seasons=args.seasons, workers=args.workers, force=args.force,
                     venue_key=os.getenv("CFBD_API_KEY"))
    print(json.dumps({"final_games": {sport: counts.get(sport, 0) for sport in SPORTS}}, sort_keys=True))
    if not counts:
        parser.exit(1, "No verified final games are available in the warehouse.\n")


if __name__ == "__main__":
    main()
