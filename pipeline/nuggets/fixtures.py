"""Collect explicitly published pregame context for the broadcast scanner."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from html import unescape
import logging
from pathlib import Path
import re
from zoneinfo import ZoneInfo

from pipeline.common import Http, instant, now, read_json, stamp, write_json

LOG = logging.getLogger(__name__)
PREGAME_HORIZON = timedelta(minutes=120)
MAX_REQUESTS = 24
RECHECK_AFTER = timedelta(minutes=25)
SUMMARY = "https://site.api.espn.com/apis/site/v2/sports"
NBA_OFFICIAL = "https://official.nba.com/referee-assignments/"
EASTERN = ZoneInfo("America/New_York")
CORE = "https://sports.core.api.espn.com/v2/sports"
COLLEGE_GROUP = {"CFB": 80, "CBB": 50, "WCBB": 50}
SPORT_PATHS = {"NFL": "football/nfl", "CFB": "football/college-football", "NBA": "basketball/nba",
               "CBB": "basketball/mens-college-basketball", "WCBB": "basketball/womens-college-basketball"}


def _coach(competitor):
    assigned = competitor.get("coach") or (competitor.get("team") or {}).get("coach") or {}
    if not isinstance(assigned, dict):
        return {}
    name = assigned.get("displayName") or assigned.get("fullName")
    return {"coach": name, "coach_id": str(assigned["id"])} if name and assigned.get("id") else {}


def parse_fixture(game, payload, source, observed):
    """Reject wrong fixtures, live boxes and facts received after kickoff."""
    header = payload.get("header") or {}
    competition = next(iter(header.get("competitions") or ()), {})
    if (not competition.get("date") or str(competition.get("id")) != str(game["id"])
            or instant(competition["date"]) != instant(game["start"]) or observed >= instant(game["start"])
            or (competition.get("status") or {}).get("type", {}).get("state") != "pre"):
        return None
    competitors = {side.get("homeAway"): side for side in competition.get("competitors") or ()}
    if any(str((competitors.get(side, {}).get("team") or {}).get("id")) != str(game[side]["id"])
           for side in ("away", "home")):
        return None
    info = payload.get("gameInfo") or {}
    venue = info.get("venue") or {}
    observed_at = stamp(observed)
    verified = {"observed_at": observed_at, "source": source, "start": game["start"],
                "away": _coach(competitors["away"]), "home": _coach(competitors["home"])}
    venue_id = str(venue.get("id") or "")
    expected_venue = str((game.get("venue") or {}).get("id") or "")
    if venue_id and (not expected_venue or venue_id == expected_venue):
        address = venue.get("address") or {}
        verified["venue"] = {"id": venue_id, "name": venue.get("fullName"), "source": source,
                             **{key: address[key] for key in ("city", "state", "country", "zipCode") if address.get(key)}}
        if game["sport"] in {"NFL", "CFB"} and type(venue.get("grass")) is bool:
            verified["venue"]["surface"] = "natural grass" if venue["grass"] else "artificial turf"
    if game["sport"] in {"NBA", "NFL"}:
        officials = []
        for row in info.get("officials") or ():
            name = row.get("fullName") or row.get("displayName")
            position = (row.get("position") or {}).get("name")
            if name and position:
                officials.append({"name": name, "role": position, "source": source, "observed_at": observed_at,
                                  "game_id": str(game["id"]), "scheduled_start": game["start"]})
        if officials:
            verified["officials"] = officials
    return verified


def _words(value):
    return " ".join(unescape(re.sub(r"<[^>]*>", " ", str(value or ""))).split())


def _aliases(team):
    names = {team.get(key) for key in ("location", "short_name", "name", "abbr")}
    if str(team.get("id")) in {"12", "13"}:
        nick = "Clippers" if str(team["id"]) == "12" else "Lakers"
        names -= {"LA", "Los Angeles"}
        names.add(f"LA {nick}")
    return {_words(name).casefold() for name in names if name}


def nba_assignments(html, games, observed):
    # Keep the NBA table separate from the G League assignments on the same page.
    section = re.split(r">\s*G League Referee Assignments\s*<", html, maxsplit=1, flags=re.I)[0]
    header = re.search(r"NBA Referee Assignments\s*</h1>\s*<div[^>]*entry-meta[^>]*>([^<]+)", section, re.I)
    if not header:
        return {}
    try:
        assignment_date = datetime.strptime(header[1].strip(), "%B %d, %Y").date()
    except ValueError:
        return {}
    if assignment_date != observed.astimezone(EASTERN).date():
        return {}
    eligible = [game for game in games if game["sport"] == "NBA" and game["status"] == "upcoming"
                and observed < instant(game["start"]) and instant(game["start"]).astimezone(EASTERN).date() == assignment_date]
    output = {}
    for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", section, re.S | re.I):
        cells = [_words(cell) for cell in re.findall(r"<td\b[^>]*>(.*?)</td>", row, re.S | re.I)]
        if len(cells) < 4 or cells[0].count(" @ ") != 1:
            continue
        away, home = cells[0].casefold().split(" @ ")
        matching = [game for game in eligible if away in _aliases(game["away"]) and home in _aliases(game["home"])]
        if len(matching) != 1:
            continue
        game = matching[0]
        officials = [{"name": re.sub(r"\s*\(#\d+\)\s*$", "", cell), "role": role, "source": NBA_OFFICIAL,
                      "observed_at": stamp(observed), "game_id": str(game["id"]), "scheduled_start": game["start"]}
                     for cell, role in zip(cells[1:4], ("Crew Chief", "Referee", "Umpire"), strict=True) if cell]
        if len(officials) == 3:
            output[f"NBA:{game['id']}"] = {"start": game["start"], "observed_at": stamp(observed),
                                          "source": NBA_OFFICIAL, "officials": officials}
    return output


def _league_population(http, sport, season, observed):
    discipline, league = SPORT_PATHS[sport].split("/")
    url = f"{CORE}/{discipline}/leagues/{league}/seasons/{season}/types/2/groups/{COLLEGE_GROUP[sport]}/teams"
    data = http.get_json(url, params={"limit": 1000}, timeout=4, retry=False)
    items = data.get("items") or ()
    stem = f"/sports/{discipline}/leagues/{league}/seasons/{season}/teams/"
    identifiers = []
    for item in items:
        match = re.search(re.escape(stem) + r"(\d+)(?:\?|$)", str(item.get("$ref") or ""))
        if not match:
            return None
        identifiers.append(match[1])
    if data.get("pageCount") != 1 or data.get("count") != len(identifiers) or len(set(identifiers)) != len(identifiers):
        return None
    if len(identifiers) < 100:
        return None
    return {"sport": sport, "season": season, "team_ids": sorted(identifiers), "complete": True,
            "source": url, "observed_at": stamp(observed())}


def collect(state, *, http=None, clock=now):
    source = http if http is not None else Http()
    slate = read_json(state / "working" / "slate.json", {})
    path = state / "cache" / "nugget-fixtures.json"
    previous = read_json(path, {})
    checked = clock()
    games = sorted((game for game in slate.get("games", ()) if game.get("sport") in SPORT_PATHS
                    and game.get("status") == "upcoming"
                    and timedelta(0) < instant(game["start"]) - checked <= PREGAME_HORIZON),
                   key=lambda game: (game["start"], str(game["id"])))
    retained, pending = {}, []
    for game in games:
        key = f"{game['sport']}:{game['id']}"
        saved = previous.get(key) or {}
        if saved.get("start") == game["start"] and saved.get("observed_at"):
            if timedelta(0) <= checked - instant(saved["observed_at"]) <= RECHECK_AFTER:
                retained[key] = saved
                continue
        if len(pending) < MAX_REQUESTS:
            pending.append((key, game))

    def fetch(item):
        key, game = item
        url = f"{SUMMARY}/{SPORT_PATHS[game['sport']]}/summary"
        try:
            data = source.get_json(url, params={"event": game["id"]}, timeout=3, retry=False)
            return key, parse_fixture(game, data, f"{url}?event={game['id']}", clock())
        except (AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError) as exc:
            LOG.info("Broadcast fixture %s unavailable: %s", key, exc)
            return key, None

    if pending:
        with ThreadPoolExecutor(max_workers=8) as pool:
            retained.update((key, facts) for key, facts in pool.map(fetch, pending) if facts)
    if any(game["sport"] == "NBA" for game in games):
        try:
            assignments = nba_assignments(source.get_text(NBA_OFFICIAL, timeout=4, retry=False), games, clock())
        except (OSError, RuntimeError, ValueError) as exc:
            LOG.info("NBA pregame crew assignments unavailable: %s", exc)
        else:
            for key, assignment in assignments.items():
                retained[key] = {**retained.get(key, {}), **assignment}
    write_json(path, retained)
    populations = set()
    for game in slate.get("games", ()):
        season = game.get("season")
        if (game.get("sport") in COLLEGE_GROUP and type(season) is int and game.get("status") == "upcoming"
                and instant(game["start"]) > checked):
            populations.add((game["sport"], season))

    def fetch_population(item):
        sport, season = item
        try:
            return f"{sport}:{season}", _league_population(source, sport, season, clock)
        except (AttributeError, TypeError, OSError, RuntimeError, ValueError) as exc:
            LOG.info("Broadcast league population %s %s unavailable: %s", sport, season, exc)
            return f"{sport}:{season}", None

    if populations:
        with ThreadPoolExecutor(max_workers=3) as pool:
            teams = {key: evidence for key, evidence in pool.map(fetch_population, sorted(populations)) if evidence}
        write_json(state / "cache" / "nugget-populations.json", teams)
    return len(retained)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    args = parser.parse_args()
    print(f"Verified pregame broadcast snapshots: {collect(args.state)}")


if __name__ == "__main__":
    main()
