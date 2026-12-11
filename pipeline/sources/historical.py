"""Point-in-time historical game and player observations from published releases."""
from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import date, datetime, timedelta
from functools import lru_cache
import gzip
import io
import json
import logging
from pathlib import Path
from zoneinfo import ZoneInfo

from .cfbd import CollegeFootballData

LOG = logging.getLogger(__name__)
SDV = "https://github.com/sportsdataverse/sportsdataverse-data/releases/download"
NFLVERSE = "https://github.com/nflverse/nflverse-data/releases/download"
NFL_GAMES = "https://raw.githubusercontent.com/nflverse/nfldata/master/data/games.csv"
NFL_PLAYERS = f"{NFLVERSE}/players/players.csv"
FCS_SCHEDULE_GROUP = 81
FCS_SCHEDULE_WEEKS = tuple((kind, week) for kind, count in ((2, 16), (3, 4)) for week in range(1, count + 1))
BASKETBALL_RELEASES = {
    "NBA": ("nba", "nba"),
    "CBB": ("mens_college_basketball", "mbb"),
    "WCBB": ("womens_college_basketball", "wbb"),
}
COLLEGE_PLAYER_SPORTS = {"CFB", "CBB", "WCBB"}
# Franchise ID remains stable across present-day naming differences and relocations.
NFL_TEAM_IDS = {
    "ARI": "22", "ATL": "1", "BAL": "33", "BUF": "2", "CAR": "29", "CHI": "3", "CIN": "4",
    "CLE": "5", "DAL": "6", "DEN": "7", "DET": "8", "GB": "9", "HOU": "34", "IND": "11",
    "JAC": "30", "JAX": "30", "KC": "12", "LA": "14", "LAR": "14", "LAC": "24", "LV": "13",
    "MIA": "15", "MIN": "16", "NE": "17", "NO": "18", "NYG": "19", "NYJ": "20", "OAK": "13",
    "PHI": "21", "PIT": "23", "SD": "24", "SEA": "26", "SF": "25", "STL": "14",
    "TB": "27", "TEN": "10", "WAS": "28", "WSH": "28",
}
NBA_PLAYER_KEYS = {
    "minutes": "minutes", "points": "points", "rebounds": "rebounds", "assists": "assists",
    "steals": "steals", "blocks": "blocks", "turnovers": "turnovers",
    "three_point_field_goals_made": "threes", "three_point_field_goals_attempted": "threes_attempted",
    "field_goals_made": "field_goals_made", "field_goals_attempted": "field_goals_attempted",
    "free_throws_made": "free_throws_made", "free_throws_attempted": "free_throws_attempted",
    "offensive_rebounds": "offensive_rebounds", "defensive_rebounds": "defensive_rebounds",
    "plus_minus": "plus_minus",
}
COLLEGE_BASKETBALL_PLAYER_KEYS = {
    key: NBA_PLAYER_KEYS[key] for key in (
        "minutes", "points", "assists", "turnovers", "rebounds", "steals", "blocks",
        "field_goals_attempted", "three_point_field_goals_attempted", "free_throws_attempted",
    )
}
CFB_PLAYER_KEYS = {
    "completions": "pass_completions", "pass_attempts": "pass_attempts",
    "pass_yards": "passing_yards", "pass_td": "passing_tds", "interceptions": "interceptions",
    "rush_attempts": "rushing_attempts", "rush_yards": "rushing_yards", "rush_td": "rushing_tds",
    "receptions": "receptions", "rec_yards": "receiving_yards", "rec_td": "receiving_tds",
    "tackles": "tackles", "sacks": "sacks", "fumbles_lost": "fumbles_lost",
}
NFL_PLAYER_KEYS = {
    "attempts": "pass_attempts", "completions": "pass_completions",
    "passing_yards": "passing_yards", "passing_tds": "passing_tds",
    "passing_interceptions": "interceptions", "passing_epa": "passing_epa",
    "carries": "rushing_attempts", "rushing_yards": "rushing_yards",
    "rushing_tds": "rushing_tds", "receiving_yards": "receiving_yards",
    "receptions": "receptions", "targets": "targets", "receiving_tds": "receiving_tds",
    "special_teams_tds": "return_tds", "def_tds": "defensive_tds",
    "fumbles_lost_total": "fumbles_lost", "fantasy_points_ppr": "fantasy_points_ppr",
}
NFL_SNAP_KEYS = {
    "offense_snaps": "offensive_snaps",
    "defense_snaps": "defensive_snaps",
    "st_snaps": "special_teams_snaps",
}
NFL_ZERO_EVENT_STATS = {
    **dict.fromkeys((field for field in NFL_PLAYER_KEYS.values() if field != "passing_epa"), 0),
    "longest_reception": 0, "other_tds": 0, "first_td": 0, "team_first_td": 0,
}
TEAM_BASKETBALL_KEYS = {
    "field_goals_made": "field_goals_made", "field_goals_attempted": "field_goals_attempted",
    "free_throws_made": "free_throws_made", "free_throws_attempted": "free_throws_attempted",
    "three_point_field_goals_made": "threes", "three_point_field_goals_attempted": "threes_attempted",
    "offensive_rebounds": "offensive_rebounds", "defensive_rebounds": "defensive_rebounds",
    "total_rebounds": "rebounds", "total_turnovers": "turnovers", "assists": "assists",
    "blocks": "blocks", "steals": "steals", "sc_poss": "sc_poss",
}


def _numbers(row, fields):
    from .sports import number

    return {dest: value for src, dest in fields.items() if (value := number(row.get(src))) is not None}


def _college_fixture_index(games):
    """Keep only unambiguous final fixtures with ordered ESPN team IDs."""
    verified, ambiguous = {}, set()
    for game in games:
        key = str(game.get("id") or "")
        away, home = (str((game.get(side) or {}).get("id") or "") for side in ("away", "home"))
        if (not key or not away or not home or away == home or not game.get("start")
                or game.get("status") != "final" or game.get("verified_final") is False):
            continue
        scores = game.get("score") or {}
        away_points, home_points = scores.get("away"), scores.get("home")
        if away_points is None or home_points is None:
            continue
        fixture = {"start": game["start"], "teams": {away: ("away", away_points), home: ("home", home_points)}}
        if verified.setdefault(key, fixture) != fixture:
            ambiguous.add(key)
    return {key: value for key, value in verified.items() if key not in ambiguous}


def _espn_athlete_id(value):
    # ESPN also includes synthetic "Team" rows for team-only box events.
    return value.isascii() and value.isdigit() and int(value) > 0


def _complete_college_box(players, total_points):
    if len(players) < 5 or any(player["stats"].get("points") is None for player in players):
        return False
    # Allow whole-minute rounding and overtime while detecting partial boxes.
    minutes = sum(player["stats"]["minutes"] for player in players)
    overtime = min(4, max(0, round((minutes - 200) / 25)))
    if abs(minutes - (200 + 25 * overtime)) > 7:
        return False
    return (all(player["stats"]["minutes"] <= 40 + 5 * overtime + 1 for player in players)
            and sum(player["stats"]["points"] for player in players) == total_points)


def _json_cache(path, refresh, loader):
    try:
        age = datetime.now().timestamp() - path.stat().st_mtime
        if age < refresh:
            return json.loads(path.read_text())
    except (OSError, ValueError):
        pass
    try:
        result = loader()
    except (RuntimeError, OSError, ValueError) as exc:
        LOG.warning("Historical refresh %s failed: %s", path.stem, exc)
        try:
            return json.loads(path.read_text())
        except (OSError, ValueError):
            return None
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(result, separators=(",", ":"), allow_nan=False))
    temporary.replace(path)
    return result


def fcs_supplement_team_ids(history, season):
    """Recognize teams that depend on the FCS schedule to cover their season."""
    if season is None:
        return set()
    totals, supplied = defaultdict(set), defaultdict(set)
    for game in history:
        identifier = str(game.get("id") or "")
        if (not identifier or game.get("season") != season or game.get("status") != "final"
                or game.get("verified_final") is False):
            continue
        for side in ("away", "home"):
            team = str((game.get(side) or {}).get("id") or "")
            if team:
                totals[team].add(identifier)
                if game.get("fcs_schedule_supplement") is True:
                    supplied[team].add(identifier)
    return {team for team, games in supplied.items() if len(games) >= 3 and 2 * len(games) > len(totals[team])}


class Historical:
    def __init__(self, client, cache_dir: Path, config):
        self.client = client
        self.cache_dir = cache_dir / "history"
        self.seasons = max(1, min(8, int(config.get("history_seasons", 2))))
        self.refresh = max(3600, int(config.get("history_refresh_seconds", 12 * 3600)))
        self.nfl_pbp = config.get("nflverse_pbp", True)
        working = Path(config.get("working_dir", cache_dir))
        self.cfbd = CollegeFootballData(client, cache_dir / "cfbd", working / "cfbd", config.get("cfbd_api_key"))

    def _asset(self, release, filename):
        url = f"{SDV}/{release}/{filename}"
        try:
            import pyarrow.parquet as parquet
        except ImportError:
            parquet = None
        if parquet is not None:
            try:
                raw = self.client.get_bytes(url.removesuffix(".csv") + ".parquet")
                data = parquet.read_table(io.BytesIO(raw))
                yield from data.to_pylist()
                return
            except (RuntimeError, OSError, ValueError) as exc:
                LOG.warning("Parquet asset %s unavailable, using CSV: %s", filename, exc)
        raw = self.client.get_bytes(url)
        yield from csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))

    @staticmethod
    def _years(sport, before, count):
        current = before.year
        if sport in BASKETBALL_RELEASES and before.month >= 8:
            current += 1
        if sport == "NFL" and before.month <= 2 or sport == "CFB" and before.month == 1:
            current -= 1
        return range(current, current - count, -1)

    @lru_cache(maxsize=24)
    def _basketball_games(self, sport, year, refresh):
        from .sports import number, possession_estimate, truth, utc

        key, stem = BASKETBALL_RELEASES[sport]

        def refreshed():
            schedule_release = f"espn_{key}_schedules"
            schedules = self._asset(schedule_release, f"{stem}_schedule_{year}.csv")
            games = {}
            for row in schedules:
                if not truth(row.get("status_type_completed")) or row.get("status_type_name") != "STATUS_FINAL":
                    continue
                score = {side: number(row.get(f"{side}_score")) for side in ("away", "home")}
                start = row.get("start_date") or row.get("date")
                if not start or any(value is None for value in score.values()):
                    continue
                try:
                    timestamp = utc(str(start))
                except ValueError:
                    continue
                event_id = str(row.get("game_id") or row.get("id") or "")
                if not event_id or not row.get("home_id") or not row.get("away_id"):
                    continue
                games[event_id] = {
                    "id": event_id, "sport": sport, "start": timestamp, "status": "final",
                    "score": score, "season": year, "neutral": truth(row.get("neutral_site")),
                    "conference_game": truth(row.get("conference_competition")),
                    "venue": {
                        "id": str(row.get("venue_id") or ""),
                        "name": row.get("venue_full_name"), "city": row.get("venue_address_city"),
                        "state": row.get("venue_address_state"), "indoor": truth(row.get("venue_indoor")),
                    },
                    "source": f"{SDV}/{schedule_release}/{stem}_schedule_{year}.csv",
                }
                for side in ("away", "home"):
                    games[event_id][side] = {
                        "id": str(row[f"{side}_id"]), "name": row.get(f"{side}_display_name"),
                        "abbr": row.get(f"{side}_abbreviation"), "logo": row.get(f"{side}_logo"),
                        "score": score[side],
                        "conference_id": str(row.get(f"{side}_conference_id") or "") or None,
                    }
            try:
                for row in self._asset(f"espn_{key}_team_boxscores", f"team_box_{year}.csv"):
                    game = games.get(str(row.get("game_id")))
                    side = row.get("team_home_away")
                    if game and side in {"away", "home"} and game[side]["id"] == str(row.get("team_id")):
                        stats = _numbers(row, TEAM_BASKETBALL_KEYS)
                        reported = stats.pop("sc_poss", None)
                        # College feeds populate sc_poss with second-chance possessions.
                        stats["possessions"] = (reported if sport == "NBA" else None) or possession_estimate(stats)
                        game[side]["stats"] = stats
            except (RuntimeError, OSError, ValueError) as exc:
                LOG.warning("Basketball archived box scores %s %s unavailable: %s", sport, year, exc)
            return list(games.values())

        return _json_cache(self.cache_dir / f"{sport}-{year}-games.json", refresh, refreshed) or []

    @lru_cache(maxsize=1)
    def _nfl_schedule(self):
        from .sports import number, utc

        def refreshed():
            payload = self.client.get_text(NFL_GAMES)
            games = {}
            for row in csv.DictReader(io.StringIO(payload)):
                if not row.get("espn") or not row.get("gametime") or not row.get("gameday"):
                    continue
                if row["away_team"] not in NFL_TEAM_IDS or row["home_team"] not in NFL_TEAM_IDS:
                    continue
                start = datetime.fromisoformat(row["gameday"] + "T" + row["gametime"])
                start = start.replace(tzinfo=ZoneInfo("America/New_York"))
                score = {side: number(row[f"{side}_score"]) for side in ("away", "home")}
                is_final = all(value is not None for value in score.values())
                game = {
                    "id": row["espn"], "source_id": row["game_id"], "sport": "NFL",
                    "score": score, "status": "final" if is_final else "upcoming", "start": utc(start.isoformat()),
                    "neutral": row.get("location") == "Neutral", "week": number(row.get("week")),
                    "season": number(row.get("season")), "source": NFL_GAMES, "venue": {
                        "id": row.get("stadium_id"), "name": row.get("stadium"),
                        "roof": row.get("roof") or None,
                    },
                    "conditions": {"weather": {
                        "wind_mph": number(row.get("wind")), "temperature_f": number(row.get("temp")),
                        "roof": row.get("roof") or None, "source": NFL_GAMES, "kind": "historical_observation",
                    }} if is_final else {},
                }
                for side in ("away", "home"):
                    abbr = row[f"{side}_team"]
                    game[side] = {
                        "id": NFL_TEAM_IDS[abbr], "name": abbr, "abbr": abbr, "score": score[side],
                        "qb_id": row.get(f"{side}_qb_id") or None if is_final else None,
                        "qb_name": row.get(f"{side}_qb_name") or None if is_final else None,
                        "rest_days": number(row.get(f"{side}_rest")), "coach": row.get(f"{side}_coach") or None,
                    }
                games[row["game_id"]] = game
            return games

        return _json_cache(self.cache_dir / "nfl-games.json", self.refresh, refreshed) or {}

    @lru_cache(maxsize=12)
    def _nfl_play_stats(self, year, refresh):
        from .sports import number

        def refreshed():
            url = f"{NFLVERSE}/pbp/play_by_play_{year}.csv.gz"
            zipped = self.client.get_bytes(url)
            teams, drives, longest, first_td = {}, defaultdict(dict), defaultdict(dict), defaultdict(dict)
            receiving_plays = defaultdict(lambda: defaultdict(list))
            with io.TextIOWrapper(gzip.GzipFile(fileobj=io.BytesIO(zipped))) as file:
                for row in csv.DictReader(file):
                    game_id, team = row.get("game_id"), row.get("posteam")
                    if not game_id or not team:
                        continue
                    key = game_id, team
                    stats = teams.setdefault(key, defaultdict(float))
                    if row.get("touchdown") == "1" and row.get("td_team"):
                        scoring_key = game_id, row["td_team"]
                        teams.setdefault(scoring_key, defaultdict(float))["touchdowns"] += 1
                        if row.get("td_player_id"):
                            first_td[game_id].setdefault("any", row["td_player_id"])
                            first_td[game_id].setdefault(row["td_team"], row["td_player_id"])
                    if row.get("field_goal_result") == "made":
                        stats["field_goals"] += 1
                        drive = drives[key].get(row.get("fixed_drive"))
                        if drive is not None:
                            drive["points"] = 3
                    if row.get("safety") == "1" and row.get("defteam"):
                        scoring_key = game_id, row["defteam"]
                        teams.setdefault(scoring_key, defaultdict(float))["safeties"] += 1
                    play_type = row.get("play_type")
                    if play_type not in {"pass", "run"}:
                        continue
                    stats["plays"] += 1
                    if row.get("fixed_drive"):
                        drive = drives[key].setdefault(row["fixed_drive"], {"start": None, "reached_40": False, "points": 0})
                        yardline = number(row.get("yardline_100"))
                        if drive["start"] is None and yardline is not None:
                            drive["start"] = 100 - yardline
                        drive["reached_40"] |= yardline is not None and yardline <= 40
                        if row.get("touchdown") == "1" and row.get("td_team") == team:
                            drive["points"] = 7
                    if row.get("complete_pass") == "1" and (receiver := row.get("receiver_player_id")):
                        rec_yards = number(row.get("receiving_yards"))
                        if rec_yards is not None:
                            longest[game_id][receiver] = max(longest[game_id].get(receiver, 0), rec_yards)
                            if float(rec_yards).is_integer() and -99 <= rec_yards <= 99:
                                receiving_plays[game_id][receiver].append(int(rec_yards))
                    if row.get("qb_kneel") == "1" or row.get("qb_spike") == "1":
                        continue
                    epa, wp, yards = number(row.get("epa")), number(row.get("wp")), number(row.get("yards_gained"))
                    if epa is None or wp is None or not .05 <= wp <= .95:
                        continue
                    family = "passing" if play_type == "pass" else "rushing"
                    stats[f"{family}_epa_sum"] += epa
                    stats[f"{family}_plays"] += 1
                    stats[f"{family}_successes"] += float(epa > 0)
                    stats[f"{family}_yards"] += yards or 0
                    stats[f"{family}_explosives"] += float((yards or 0) >= (20 if play_type == "pass" else 12))
            games = defaultdict(dict)
            for (game_id, team), stats in teams.items():
                game_drives = list(drives[game_id, team].values())
                stats["drives"] = len(game_drives)
                start_points = [drive["start"] for drive in game_drives if drive["start"] is not None]
                chances = [drive for drive in game_drives if drive["reached_40"] or drive["points"]]
                if start_points:
                    stats["average_start_yardline"] = round(sum(start_points) / len(start_points), 3)
                if chances:
                    stats["finishing_drive_points"] = round(sum(drive["points"] for drive in chances) / len(chances), 3)
                for family in ("passing", "rushing"):
                    plays = stats.get(f"{family}_plays", 0)
                    if plays:
                        stats[f"{family}_epa"] = round(stats[f"{family}_epa_sum"] / plays, 4)
                        stats[f"{family}_success_rate"] = round(stats[f"{family}_successes"] / plays, 4)
                        stats[f"{family}_explosive_rate"] = round(stats[f"{family}_explosives"] / plays, 4)
                games[game_id][team] = dict(stats)
            return {"teams": dict(games), "longest": dict(longest), "first_td": dict(first_td),
                    "receiving_plays": dict(receiving_plays)}

        return _json_cache(self.cache_dir / f"NFL-{year}-pbp-summary-v2.json", refresh, refreshed) or {}

    @lru_cache(maxsize=12)
    def _cfb_games(self, year, refresh):
        from .sports import number, truth, utc

        def refreshed():
            release = "espn_cfb_schedules"
            games = []
            for row in self._asset(release, f"cfb_schedule_{year}.csv"):
                if str(row.get("status")) not in {"STATUS_FINAL", "Final", "final"}:
                    continue
                score = {side: number(row.get(f"{side}_score")) for side in ("away", "home")}
                if any(value is None for value in score.values()) or not row.get("game_date"):
                    continue
                if not row.get("home_id") or not row.get("away_id"):
                    continue
                game = {
                    "id": str(row["game_id"]), "sport": "CFB", "start": utc(str(row["game_date"])), "status": "final",
                    "score": score, "season": year, "week": number(row.get("week")),
                    "neutral": truth(row.get("neutral_site")), "venue": {"name": row.get("venue")},
                    "conference_game": truth(row.get("conference_competition")),
                    "source": f"{SDV}/{release}/cfb_schedule_{year}.csv",
                }
                for side in ("away", "home"):
                    game[side] = {
                        "id": str(row[f"{side}_id"]), "name": row.get(f"{side}_team"),
                        "abbr": row.get(f"{side}_abbreviation"), "score": score[side],
                    }
                games.append(game)
            return games

        return _json_cache(self.cache_dir / f"CFB-{year}-games.json", refresh, refreshed) or []

    def _fcs_week(self, year, kind, week, refresh):
        from .sports import ESPN, SPORT_PATHS, _scoreboard_event

        def refreshed():
            url = f"{ESPN}/{SPORT_PATHS['CFB']}/scoreboard"
            payload = self.client.get_json(url, params={"dates": str(year), "groups": FCS_SCHEDULE_GROUP,
                                                        "seasontype": kind, "week": week, "limit": 250})
            events = payload.get("events") if isinstance(payload, dict) else None
            if not isinstance(events, list) or len(events) >= 250:
                raise ValueError("missing or incomplete ESPN FCS scoreboard")
            season = payload.get("season") or {}
            week_meta = payload.get("week") or {}
            if events and (not isinstance(season, dict) or not isinstance(week_meta, dict)
                           or season.get("year") != year or season.get("type") != kind or week_meta.get("number") != week):
                raise ValueError("ESPN returned a different season or week")
            verified = []
            for event in events:
                competitions = event.get("competitions") if isinstance(event, dict) else None
                if not isinstance(competitions, list) or len(competitions) != 1:
                    continue
                competition = competitions[0]
                if not isinstance(competition, dict) or str(competition.get("id")) != str(event.get("id")):
                    continue
                competitors = competition.get("competitors")
                if not isinstance(competitors, list) or len(competitors) != 2:
                    continue
                try:
                    if any(str(row["team"]["id"]) != str(row["id"]) for row in competitors):
                        continue
                    status = (competition.get("status") or event.get("status") or {}).get("type") or {}
                    if status.get("name") not in {"STATUS_FINAL", "STATUS_FINAL_OVERTIME"}:
                        continue
                    game = _scoreboard_event("CFB", event)
                except (AttributeError, KeyError, TypeError, ValueError):
                    continue
                if (game and game["status"] == "final" and game["season"] == year and game["week"] == week
                        and game["season_type"] == kind and game["away"]["id"] != game["home"]["id"]
                        and all(type(points) is int and points >= 0 for points in game["score"].values())):
                    verified.append(game)
            return verified

        return _json_cache(self.cache_dir / f"CFB-{year}-fcs-{kind}-{week}-v1.json", refresh, refreshed) or []

    @lru_cache(maxsize=8)
    def _fcs_games(self, year, refresh):
        with ThreadPoolExecutor(max_workers=6) as pool:
            batches = pool.map(lambda pair: self._fcs_week(year, *pair, refresh), FCS_SCHEDULE_WEEKS)
            games, conflicts = {}, set()
            for batch in batches:
                for game in batch:
                    key = game["id"]
                    prior = games.setdefault(key, game)
                    if (prior["start"] != game["start"] or prior["score"] != game["score"]
                            or any(prior[side]["id"] != game[side]["id"] for side in ("away", "home"))):
                        conflicts.add(key)
        return [game for key, game in games.items() if key not in conflicts]

    def history(self, sport: str, before: date):
        from .sports import CENTRAL

        games = []
        for index, year in enumerate(self._years(sport, before, self.seasons)):
            max_age = self.refresh if index == 0 else 45 * 86400
            if sport in BASKETBALL_RELEASES:
                games.extend(self._basketball_games(sport, year, max_age))
            elif sport == "CFB":
                base = self._cfb_games(year, max_age)
                existing = {game["id"] for game in base}
                supplement = [{**game, "fcs_schedule_supplement": True}
                              for game in self._fcs_games(year, max_age) if game["id"] not in existing]
                games.extend(self.cfbd.enrich([*base, *supplement], year))
            elif sport == "NFL":
                play_stats = self._nfl_play_stats(year, max_age).get("teams", {}) if self.nfl_pbp else {}
                for source_id, game in self._nfl_schedule().items():
                    if game["status"] != "final" or game["season"] != year:
                        continue
                    view = dict(game)
                    per_team = play_stats.get(source_id, {})
                    for side in ("away", "home"):
                        team = dict(game[side])
                        if team["abbr"] in per_team:
                            team["stats"] = per_team[team["abbr"]]
                        view[side] = team
                    games.append(view)
        return sorted(
            [game for game in games if datetime.fromisoformat(game["start"]).astimezone(CENTRAL).date() < before],
            key=lambda game: (game["start"], game["id"]),
        )

    @lru_cache(maxsize=8)
    def _player_stats(self, sport, year, refresh):
        from .sports import number, truth, utc

        def refreshed():
            results = []
            if sport == "NBA":
                rows = self._asset("espn_nba_player_boxscores", f"player_box_{year}.csv")
                for row in rows:
                    if not row.get("athlete_id") or not row.get("game_date_time"):
                        continue
                    stats = _numbers(row, NBA_PLAYER_KEYS)
                    results.append({
                        "id": str(row["athlete_id"]), "team_id": str(row.get("team_id") or ""),
                        "name": row.get("athlete_display_name"), "position": row.get("athlete_position_abbreviation"),
                        "stats": stats, "participated": False if truth(row.get("did_not_play"))
                        else True if (stats.get("minutes") or 0) > 0 else None,
                        "game_id": str(row.get("game_id")), "start": utc(str(row["game_date_time"])),
                        "starter": truth(row.get("starter")),
                    })
            if sport == "NFL":
                url = f"{NFLVERSE}/stats_player/stats_player_week_{year}.csv"
                games = self._nfl_schedule()
                pbp = self._nfl_play_stats(year, refresh) if self.nfl_pbp else {}
                raw = self.client.get_text(url)
                for row in csv.DictReader(io.StringIO(raw)):
                    source_id = row.get("game_id")
                    game = games.get(source_id)
                    if not row.get("player_id") or not game or game["status"] != "final":
                        continue
                    stats = _numbers(row, NFL_PLAYER_KEYS)
                    longest = (pbp.get("longest", {}).get(source_id, {}) or {}).get(row["player_id"])
                    if longest is not None:
                        stats["longest_reception"] = longest
                    first = pbp.get("first_td", {}).get(source_id, {})
                    if first:
                        stats["first_td"] = int(first.get("any") == row["player_id"])
                        stats["team_first_td"] = int(first.get(row.get("team")) == row["player_id"])
                    results.append({
                        "id": row["player_id"], "team_id": NFL_TEAM_IDS.get(row.get("team")),
                        "name": row.get("player_display_name"), "position": row.get("position"),
                        "stats": stats, "game_id": game["id"], "start": game["start"], "participated": True,
                    })
            return results

        return _json_cache(self.cache_dir / f"{sport}-{year}-players.json", refresh, refreshed) or []

    @lru_cache(maxsize=8)
    def _college_player_stats(self, sport, year, refresh):
        if sport == "CFB":
            release = "espn_cfb_player_box"
            games = self._cfb_games(year, refresh)
            read_boxes = self._cfb_event_boxes
        else:
            league, _ = BASKETBALL_RELEASES[sport]
            release = f"espn_{league}_player_boxscores"
            games = self._basketball_games(sport, year, refresh)
            read_boxes = self._college_minute_boxes
        filename = f"player_box_{year}.csv"
        source = f"{SDV}/{release}/{filename}"

        def refreshed():
            fixtures = _college_fixture_index(games)
            if not fixtures:
                raise ValueError(f"{sport} {year} has no verified fixture joins")
            rows = read_boxes(self._asset(release, filename), fixtures, source, year)
            if not rows:
                raise ValueError(f"{sport} {year} has no eligible player boxes")
            return rows

        return _json_cache(self.cache_dir / f"{sport}-{year}-player-boxes-v1.json", refresh, refreshed) or []

    @staticmethod
    def _college_minute_boxes(rows, fixtures, source, year):
        from .sports import truth, utc

        teams = defaultdict(dict)
        ambiguous = set()
        for raw in rows:
            game_id, team, player = (str(raw.get(key) or "") for key in ("game_id", "team_id", "athlete_id"))
            fixture = fixtures.get(game_id)
            if (not fixture or not _espn_athlete_id(player) or team not in fixture["teams"]
                    or (raw.get("season") and str(raw["season"]) != str(year))):
                continue
            expected_side, _ = fixture["teams"][team]
            if raw.get("team_home_away") and raw["team_home_away"] != expected_side:
                continue
            try:
                if utc(str(raw.get("game_date_time") or "")) != fixture["start"]:
                    continue
            except (TypeError, ValueError, OverflowError):
                continue
            stats = _numbers(raw, COLLEGE_BASKETBALL_PLAYER_KEYS)
            if truth(raw.get("did_not_play")) or not (stats.get("minutes") or 0) > 0:
                continue
            if any(value < 0 for value in stats.values()):
                ambiguous.add((game_id, team))
                continue
            player_row = {
                "id": player, "team_id": team, "game_id": game_id, "start": fixture["start"],
                "name": raw.get("athlete_display_name"), "position": raw.get("athlete_position_abbreviation"),
                "stats": stats, "participated": True, "starter": truth(raw.get("starter")),
                "source": source, "participation_scope": "complete_minutes_box",
            }
            seen = teams[game_id, team].setdefault(player, player_row)
            if seen != player_row:
                ambiguous.add((game_id, team))

        output = []
        for (game_id, team), players in teams.items():
            _, points = fixtures[game_id]["teams"][team]
            team_box = list(players.values())
            if (game_id, team) not in ambiguous and _complete_college_box(team_box, points):
                output.extend(team_box)
        return output

    @staticmethod
    def _cfb_event_boxes(rows, fixtures, source, year):
        # The public CFB release has one row per recorded box-score category.
        # Missing categories and athletes say nothing about participation.
        from pipeline.nuggets.archive_sources import Release, parse_player

        release = Release("CFB", year, "player_box", source)
        records, ambiguous = {}, set()
        for raw in rows:
            if raw.get("season") and str(raw["season"]) != str(year):
                continue
            parsed = parse_player(release, raw)
            if not parsed:
                continue
            game_id, athlete = parsed
            fixture = fixtures.get(game_id)
            team = athlete["team_id"]
            if (not fixture or team not in fixture["teams"] or not _espn_athlete_id(athlete["id"])
                    or str(athlete.get("name") or "").strip().casefold() == "team"):
                continue
            stats = {CFB_PLAYER_KEYS[key]: value for key, value in athlete["stats"].items()
                     if key in CFB_PLAYER_KEYS}
            if not stats:
                continue
            key = game_id, team, athlete["id"]
            row = records.setdefault(key, {
                "id": athlete["id"], "team_id": team, "game_id": game_id, "start": fixture["start"],
                "name": athlete.get("name"), "stats": {}, "source": source,
                "participation_scope": "box_events",
            })
            if any(field in row["stats"] and row["stats"][field] != value for field, value in stats.items()):
                ambiguous.add(key)
                continue
            row["stats"].update(stats)

        volume = ("pass_attempts", "rushing_attempts", "receptions", "tackles", "sacks", "fumbles_lost")
        return [{**row, "participated": True} for key, row in records.items() if key not in ambiguous
                and any(row["stats"].get(field, 0) > 0 for field in volume)]

    def _label_nfl_qb_starts(self, rows):
        participants = defaultdict(set)
        for row in rows:
            if row.get("position") == "QB" and row.get("team_id"):
                participants[row["game_id"], row["start"], row["team_id"]].add(row["id"])
        if not participants:
            return rows

        starters = defaultdict(set)
        for game in self._nfl_schedule().values():
            if game["status"] != "final":
                continue
            for side in ("away", "home"):
                team = game[side]
                key = game["id"], game["start"], team["id"]
                if key in participants and team.get("qb_id"):
                    starters[key].add(team["qb_id"])

        verified = {key: next(iter(ids)) for key, ids in starters.items()
                    if len(ids) == 1 and ids.issubset(participants[key])}
        # Join on read so an existing player-stat cache also receives verified labels.
        return [
            {**row, "starter": row["id"] == starter}
            if row.get("position") == "QB"
            and (starter := verified.get((row["game_id"], row["start"], row.get("team_id")))) else row
            for row in rows
        ]

    @lru_cache(maxsize=4)
    def _nfl_player_identities(self):
        def refreshed():
            rows = csv.DictReader(io.StringIO(self.client.get_text(NFL_PLAYERS)))
            if not {"pfr_id", "gsis_id"}.issubset(rows.fieldnames or ()):
                raise ValueError("NFL player crosswalk has no PFR and GSIS identifiers")
            identifiers = defaultdict(set)
            for row in rows:
                if row.get("pfr_id") and row.get("gsis_id"):
                    identifiers[row["pfr_id"]].add(row["gsis_id"])
            if not identifiers:
                raise ValueError("NFL player crosswalk is empty")
            return {pfr_id: next(iter(ids)) for pfr_id, ids in identifiers.items() if len(ids) == 1}

        return _json_cache(self.cache_dir / "nfl-player-ids.json", self.refresh, refreshed) or {}

    @lru_cache(maxsize=8)
    def _nfl_snap_counts(self, year, refresh):
        from .sports import number

        def refreshed():
            url = f"{NFLVERSE}/snap_counts/snap_counts_{year}.csv"
            rows = csv.DictReader(io.StringIO(self.client.get_text(url)))
            fields = ("game_id", "pfr_player_id", "team", "player", "position")
            if not {*fields, *NFL_SNAP_KEYS}.issubset(rows.fieldnames or ()):
                raise ValueError("NFL snap counts have missing columns")
            observations = []
            for row in rows:
                stats = _numbers(row, NFL_SNAP_KEYS)
                if (len(stats) != len(NFL_SNAP_KEYS) or not all(isinstance(value, int) and value >= 0
                                                               for value in stats.values())
                        or not sum(stats.values())):
                    continue
                share = number(row.get("offense_pct"))
                if share is not None and 0 <= share <= 1:
                    stats["offensive_snap_share"] = float(share)
                observations.append({**{field: row[field] for field in fields}, "stats": stats})
            if not observations:
                raise ValueError("NFL snap counts have no verified appearances")
            return observations

        return _json_cache(self.cache_dir / f"NFL-{year}-snap-counts.json", refresh, refreshed) or []

    def _with_nfl_participation(self, rows, year, refresh):
        if not rows:
            return rows
        snaps = self._nfl_snap_counts(year, refresh)
        if not snaps:
            return rows
        identities = self._nfl_player_identities()
        if not identities:
            return rows
        games = self._nfl_schedule()
        covered_teams = {(row["game_id"], row.get("team_id")) for row in rows}
        by_player_game = {(row["game_id"], row.get("team_id"), row["id"]): row for row in rows}
        enriched = {}
        inferred = {}
        for snap in snaps:
            player_id = identities.get(snap["pfr_player_id"])
            game = games.get(snap["game_id"])
            team_id = NFL_TEAM_IDS.get(snap["team"])
            if not player_id or not team_id or not game or game["status"] != "final":
                continue
            game_id = game["id"]
            if ((game_id, team_id) not in covered_teams
                    or team_id not in (game.get("home", {}).get("id"), game.get("away", {}).get("id"))):
                continue
            key = (game_id, team_id, player_id)
            prior = by_player_game.get(key)
            if prior is not None:
                stats = dict(prior.get("stats", {}))
                if stats.get("receptions") == 0:
                    stats.setdefault("longest_reception", 0)
                enriched[key] = {**prior, "stats": {**stats, **snap["stats"]}}
            elif snap["player"]:
                # Count verified appearances with no event in a covered team box.
                inferred[key] = {
                    "id": player_id, "team_id": team_id, "name": snap["player"], "position": snap["position"],
                    "stats": {**NFL_ZERO_EVENT_STATS, **snap["stats"]},
                    "game_id": game_id, "start": game["start"], "participated": True,
                }
        return [enriched.get((row["game_id"], row.get("team_id"), row["id"]), row) for row in rows] + list(inferred.values())

    def _with_nfl_receiving_plays(self, rows, year, refresh):
        # A recent PBP refresh can supplement a season's older player-box
        # cache. Keep the existing cache files and avoid an extra PBP download
        # if team history has never loaded that season.
        if not rows or not self.nfl_pbp or not (self.cache_dir / f"NFL-{year}-pbp-summary-v2.json").is_file():
            return rows
        plays = self._nfl_play_stats(year, refresh).get("receiving_plays", {})
        if not plays:
            return rows
        sources = {(game["id"], game["start"], game[side]["id"]): source for source, game in self._nfl_schedule().items()
                   if source in plays and game["status"] == "final" for side in ("home", "away")}
        enriched = []
        for row in rows:
            source = sources.get((row["game_id"], row["start"], row.get("team_id")))
            yards = plays.get(source, {}).get(row["id"], ())
            stats = row.get("stats", {})
            if yards and len(yards) == stats.get("receptions") and sum(yards) == stats.get("receiving_yards"):
                row = {**row, "receiving_play_yards": yards}
            enriched.append(row)
        return enriched

    def player_history(self, sport: str, before: date, *, with_participation=False):
        from .sports import CENTRAL

        if sport not in {"NBA", "NFL", *COLLEGE_PLAYER_SPORTS}:
            return []
        rows = []
        provider = self._college_player_stats if sport in COLLEGE_PLAYER_SPORTS else self._player_stats
        for index, year in enumerate(self._years(sport, before, min(self.seasons, 2))):
            max_age = self.refresh if index == 0 else 45 * 86400
            season_rows = provider(sport, year, max_age)
            if sport == "NFL" and with_participation:
                season_rows = self._with_nfl_participation(season_rows, year, max_age)
                season_rows = self._with_nfl_receiving_plays(season_rows, year, max_age)
            rows.extend(season_rows)
        filtered = [row for row in rows if datetime.fromisoformat(row["start"]).astimezone(CENTRAL).date() < before]
        if sport == "NFL":
            filtered = self._label_nfl_qb_starts(filtered)
        return sorted(filtered, key=lambda row: (row["start"], row["id"]))
