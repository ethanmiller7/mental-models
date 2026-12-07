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
            or instant(competition["date"]) != instant(game["start"]) or not _upcoming(game, observed)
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


def _upcoming(game, observed):
    if game.get("status") != "upcoming":
        return False
    start = instant(game["start"])
    return observed < min(start, instant(game["actual_start"]) if game.get("actual_start") else start)


def _nba_today(game, observed):
    return (game.get("sport") == "NBA" and _upcoming(game, observed)
            and instant(game["start"]).astimezone(EASTERN).date() == observed.astimezone(EASTERN).date())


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
    eligible = [game for game in games if _nba_today(game, observed)]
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
        names = [re.sub(r"\s*\(#\d+\)\s*$", "", cell) for cell in cells[1:4]]
        if not all(names) or len({name.casefold() for name in names}) != 3:
            continue
        officials = [{"name": name, "role": role, "source": NBA_OFFICIAL,
                      "observed_at": stamp(observed), "game_id": str(game["id"]), "scheduled_start": game["start"]}
                     for name, role in zip(names, ("Crew Chief", "Referee", "Umpire"), strict=True)]
        output[f"NBA:{game['id']}"] = {"start": game["start"], "observed_at": stamp(observed),
                                      "source": NBA_OFFICIAL, "officials": officials}
    return output


def _league_population(http, sport, season, observed):
    discipline, league = SPORT_PATHS[sport].split("/")
    url = f"{CORE}/{discipline}/leagues/{league}/seasons/{season}/types/2/groups/{COLLEGE_GROUP[sport]}/teams"
    data = http.get_json(url, params={"limit": 1000}, timeout=8, retry=False)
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


def _fresh(observed, checked):
    try:
        return bool(observed and timedelta(0) <= checked - instant(observed) <= RECHECK_AFTER)
    except (TypeError, ValueError, OverflowError):
        return False


def _cached_nba_crew(saved, game, checked):
    if saved.get("start") != game["start"]:
        return None
    officials = saved.get("officials") or ()
    if len(officials) != 3:
        return None
    observed = officials[0].get("observed_at")
    if not _fresh(observed, checked) or not _nba_today(game, instant(observed)):
        return None
    if (not all(row.get("source") == NBA_OFFICIAL and row.get("observed_at") == observed
                and row.get("scheduled_start") == game["start"] and row.get("game_id") == str(game["id"])
                and row.get("name") for row in officials)
            or {row.get("role") for row in officials} != {"Crew Chief", "Referee", "Umpire"}):
        return None
    return {"start": game["start"], "observed_at": observed, "source": NBA_OFFICIAL, "officials": officials}


def collect(state, *, http=None, clock=now):
    source = http if http is not None else Http()
    slate = read_json(state / "working" / "slate.json", {})
    path = state / "cache" / "nugget-fixtures.json"
    previous = read_json(path, {})
    checked = clock()
    upcoming = sorted((game for game in slate.get("games", ()) if game.get("sport") in SPORT_PATHS
                       and _upcoming(game, checked)), key=lambda game: (game["start"], str(game["id"])))
    games = [game for game in upcoming if instant(game["start"]) - checked <= PREGAME_HORIZON]
    nba_games = [game for game in upcoming if _nba_today(game, checked)]
    retained, pending = {}, []
    for game in games:
        key = f"{game['sport']}:{game['id']}"
        saved = previous.get(key) or {}
        if (saved.get("source") != NBA_OFFICIAL and saved.get("start") == game["start"]
                and _fresh(saved.get("observed_at"), checked)):
            retained[key] = {**saved}
            if any(row.get("source") == NBA_OFFICIAL for row in saved.get("officials") or ()):
                retained[key].pop("officials")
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
    if nba_games:
        crews = {}
        for game in nba_games:
            key = f"NBA:{game['id']}"
            if saved := _cached_nba_crew(previous.get(key) or {}, game, checked):
                crews[key] = saved
        try:
            crews.update(nba_assignments(source.get_text(NBA_OFFICIAL, timeout=4, retry=False), nba_games, clock()))
        except (OSError, RuntimeError, ValueError) as exc:
            LOG.info("NBA pregame crew assignments unavailable: %s", exc)
        for key, assignment in crews.items():
            if key in retained:
                retained[key]["officials"] = assignment["officials"]
            else:
                retained[key] = assignment
    write_json(path, retained)
    populations = set()
    for game in upcoming:
        season = game.get("season")
        if game["sport"] in COLLEGE_GROUP and type(season) is int:
            populations.add((game["sport"], season))

    def fetch_population(item):
        sport, season = item
        try:
            return f"{sport}:{season}", _league_population(source, sport, season, clock)
        except (AttributeError, TypeError, OSError, RuntimeError, ValueError) as exc:
            LOG.info("Broadcast league population %s %s unavailable: %s", sport, season, exc)
            return f"{sport}:{season}", None

    if populations:
        population_path = state / "cache" / "nugget-populations.json"
        prior = read_json(population_path, {})
        teams, missing = {}, []
        for sport, season in sorted(populations):
            key = f"{sport}:{season}"
            saved = prior.get(key) or {}
            if (saved.get("sport") == sport and saved.get("season") == season and saved.get("complete") is True
                    and saved.get("team_ids") and saved.get("source") and _fresh(saved.get("observed_at"), checked)):
                teams[key] = saved
            else:
                missing.append((sport, season))
        with ThreadPoolExecutor(max_workers=3) as pool:
            teams.update((key, evidence) for key, evidence in pool.map(fetch_population, missing) if evidence)
        write_json(population_path, teams)
    return len(retained)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    args = parser.parse_args()
    print(f"Verified pregame broadcast snapshots: {collect(args.state)}")


if __name__ == "__main__":
    main()
