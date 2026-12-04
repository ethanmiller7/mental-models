"""Budgeted College Football Data enrichment for verified historical games."""

import logging
import math
import re
import unicodedata
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

from pipeline.common import day, now, read_json, write_json

LOG = logging.getLogger(__name__)
ADVANCED_GAMES = "https://api.collegefootballdata.com/stats/game/advanced"


def _name(value):
    plain = unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode()
    return " ".join(re.findall(r"[a-z0-9]+", plain.lower()))


def _team_matches(provider, team):
    name = _name(provider)
    return bool(name and any(
        label == name or label.startswith(name + " ")
        for field in ("name", "location", "short_name")
        if (label := _name(team.get(field)))
    ))


def _numbers(fields):
    return {key: value for key, value in fields.items()
            if type(value) in (int, float) and math.isfinite(value)}


def _team_stats(row):
    offense = row.get("offense") or {}
    output = _numbers({
        "drives": offense.get("drives"),
        "plays": offense.get("plays"),
        "ppa": offense.get("ppa"),
        "success_rate": offense.get("successRate"),
        "explosiveness": offense.get("explosiveness"),
    })
    for name, key in (("passing", "passingPlays"), ("rushing", "rushingPlays")):
        values = offense.get(key) or {}
        output.update(_numbers({
            f"{name}_ppa": values.get("ppa"),
            f"{name}_success_rate": values.get("successRate"),
            f"{name}_explosiveness": values.get("explosiveness"),
        }))
    return output


class CollegeFootballData:
    def __init__(self, http, cache, working, key):
        self.http = http
        self.cache = Path(cache)
        self.working = Path(working)
        self.key = key

    def _rows(self, season):
        if not self.key:
            return []
        today = day(now())
        cache_file = self.cache / f"advanced-game-{season}.json"
        attempt_file = self.working / f"advanced-game-{season}.json"
        cached = read_json(cache_file, {})
        attempt = read_json(attempt_file, {})
        previous = max(cached.get("date", ""), attempt.get("date", ""))
        current_season = today.year - int(today.month <= 2)
        age = timedelta(days=1 if season == current_season else 28)
        if previous and today - date.fromisoformat(previous) < age:
            return cached.get("rows", [])
        write_json(attempt_file, {"date": today.isoformat()})
        try:
            rows = self.http.get_json(ADVANCED_GAMES, {
                "year": season, "excludeGarbageTime": "true", "seasonType": "both",
            }, headers={"Authorization": f"Bearer {self.key}"}, timeout=25)
            if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
                raise ValueError("Advanced-game response did not contain a list of rows")
        except (RuntimeError, OSError, ValueError) as error:
            LOG.warning("College Football Data advanced games %s unavailable: %s", season, error)
            return cached.get("rows", [])
        write_json(cache_file, {"date": today.isoformat(), "rows": rows})
        return rows

    def enrich(self, games, season):
        if not games:
            return games
        rows = defaultdict(list)
        for record in self._rows(season):
            if record.get("season") == season and record.get("gameId"):
                rows[str(record["gameId"])].append(record)
        output = []
        for game in games:
            view = dict(game)
            choices = rows.get(str(game["id"]), [])
            if game.get("status") == "final":
                for side, other in (("away", "home"), ("home", "away")):
                    matched = [row for row in choices if _team_matches(row.get("team"), game[side])
                               and _team_matches(row.get("opponent"), game[other])]
                    if len(matched) == 1 and (stats := _team_stats(matched[0])):
                        view[side] = {**game[side], "stats": {**(game[side].get("stats") or {}), **stats},
                                      "advanced_stats_source": ADVANCED_GAMES}
            output.append(view)
        return output
