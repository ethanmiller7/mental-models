"""Archive the first observed daily Bart Torvik ratings for each college slate."""

import csv
from functools import lru_cache
import io
import math
from pathlib import Path
import re
from statistics import median
import unicodedata

from pipeline.common import CT, SourceError, day, instant, now, read_json, stamp, write_json

BASE = "https://barttorvik.com"
ALIASES = {
    "uconn": "connecticut", "olemiss": "mississippi", "pennsylvania": "penn",
    "california": "california", "lsu": "louisianastate", "byu": "brighamyoung",
    "smu": "southernmethodist", "tcu": "texaschristian", "usc": "southerncalifornia",
    "ucf": "centralflorida", "unlv": "nevadalasvegas", "umass": "massachusetts",
    "appstate": "appalachianstate", "pitt": "pittsburgh",
    "miamiuniversity": "miamioh", "miamiflorida": "miamifl", "miamiohio": "miamioh",
    "sammhouston": "samhoustonstate", "samhouston": "samhoustonstate",
    "utrgv": "utriograndevalley", "fgcu": "floridagulfcoast", "fiu": "floridainternational",
}


# Some ESPN team names omit a campus or state name used by Torvik.
ESPN_TEAM_KEYS = {
    "82": "illinoischicago",
    "399": "albany",
    "2239": "calstfullerton",
    "2377": "mcneesestate",
    "2433": "louisianamonroe",
    "2437": "nebraskaomaha",
    "2443": "neworleans",
    "2447": "nichollsstate",
    "2463": "calstnorthridge",
    "2545": "southeasternlouisiana",
    "2630": "tennesseemartin",
    "2755": "gramblingstate",
    "2934": "calstbakersfield",
}


def _team_key(value):
    plain = unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode().casefold()
    plain = re.sub(r"\bst\.?\s*$", "state", plain)
    plain = re.sub(r"^st\.?\s+", "saint ", plain)
    plain = plain.replace("&", "and")
    joined = "".join(re.findall(r"[a-z0-9]+", plain))
    return ALIASES.get(joined, joined)


def _values(row):
    try:
        fields = {name: float(row[column]) for name, column in
                  (("offense", "adjoe"), ("defense", "adjde"), ("tempo", "adjt"))}
    except (TypeError, ValueError, KeyError):
        return None
    if not all(math.isfinite(value) for value in fields.values()):
        return None
    if not 55 <= fields["offense"] <= 150 or not 55 <= fields["defense"] <= 150 or not 48 <= fields["tempo"] <= 100:
        return None
    return fields


def _match(team, table):
    direct = {_team_key(team.get(field)) for field in ("name", "short_name", "location", "abbr")}
    full = _team_key(team.get("name"))
    # Team abbreviations can be shared across state/campus distinctions,
    # so a verified full name or provider location must back an abbreviation.
    prefixes = [key for key in table if len(key) >= 5 and full.startswith(key)
                and len(full) > len(key)]
    if prefixes:
        direct.add(max(prefixes, key=len))
    candidates = direct & table.keys()
    if "miami" in direct:
        name = str(team.get("name") or "").lower()
        if "hurricanes" in name:
            candidates.add("miamifl")
        elif "redhawks" in name:
            candidates.add("miamioh")
    if not candidates:
        return table.get(ESPN_TEAM_KEYS.get(str(team.get("id"))))
    return table[next(iter(candidates))] if len(candidates) == 1 else None


class Torvik:
    def __init__(self, client, working_dir):
        self.client = client
        self.path = Path(working_dir) / "torvik"

    @lru_cache(maxsize=12)
    def _daily(self, sport, season, date):
        file = self.path / f"{sport}-{date.isoformat()}.json"
        existing = read_json(file)
        if isinstance(existing, dict) and isinstance(existing.get("teams"), dict):
            return existing
        finished = now()
        if date != day(finished) or finished.astimezone(CT).hour < 6:
            return None
        root = "/ncaaw" if sport == "WCBB" else ""
        source = f"{BASE}{root}/{season}_team_results.csv"
        try:
            rows = csv.DictReader(io.StringIO(self.client.get_text(source)))
            teams = {}
            conflicts = set()
            for row in rows:
                key = _team_key(row.get("team"))
                values = _values(row)
                if key and values:
                    if key in teams:
                        conflicts.add(key)
                    teams[key] = values
            for key in conflicts:
                teams.pop(key, None)
            if len(teams) < 200:
                return None
            result = {
                "source": source, "observed_at": stamp(now()), "teams": teams,
                "pace_center": median(team["tempo"] for team in teams.values()),
                "efficiency_center": median((team["offense"] + team["defense"]) / 2 for team in teams.values()),
            }
            write_json(file, result)
            return result
        except (SourceError, OSError, ValueError, csv.Error):
            return None

    def for_game(self, game):
        sport = game.get("sport")
        if sport not in {"CBB", "WCBB"}:
            return None
        kickoff = instant(game["start"])
        local = kickoff.astimezone(CT)
        season = int(game.get("season") or (local.year + (local.month >= 8)))
        snapshot = self._daily(sport, season, local.date())
        if not snapshot or instant(snapshot["observed_at"]) >= kickoff:
            return None
        teams = {side: _match(game[side], snapshot["teams"]) for side in ("away", "home")}
        if not all(teams.values()) or teams["away"] is teams["home"]:
            return None
        return {**{key: val for key, val in snapshot.items() if key != "teams"}, **teams}
