"""Sports statistics from ESPN, SportsDataverse, nflverse, and league reports."""
from __future__ import annotations

import concurrent.futures
from datetime import date, datetime, timedelta, timezone
import json
import logging
import math
from pathlib import Path
import re
from urllib.error import URLError
from zoneinfo import ZoneInfo

from .availability import Availability
from .gamebooks import Gamebooks
from .historical import Historical
from .torvik import Torvik
from .weather import Weather

LOG = logging.getLogger(__name__)
CENTRAL = ZoneInfo("America/Chicago")
ESPN = "https://site.api.espn.com/apis/site/v2/sports"
SPORT_PATHS = {
    "NFL": "football/nfl",
    "NBA": "basketball/nba",
    "CFB": "football/college-football",
    "CBB": "basketball/mens-college-basketball",
    "WCBB": "basketball/womens-college-basketball",
}
BASKETBALL = {"NBA", "CBB", "WCBB"}
TEAM_STATS = {
    "totalRebounds": "rebounds", "offensiveRebounds": "offensive_rebounds",
    "defensiveRebounds": "defensive_rebounds", "totalTurnovers": "turnovers",
    "totalOffensivePlays": "plays", "totalDrives": "drives", "totalYards": "yards",
    "netPassingYards": "passing_yards", "rushingYards": "rushing_yards",
    "rushingAttempts": "rushing_attempts", "firstDowns": "first_downs",
    "yardsPerPlay": "yards_per_play", "yardsPerPass": "yards_per_pass",
    "yardsPerRushAttempt": "yards_per_rush", "defensiveTouchdowns": "defensive_tds",
    "pointsInPaint": "points_in_paint", "fastBreakPoints": "fast_break_points",
    "interceptions": "interceptions", "fumblesLost": "fumbles_lost",
    "assists": "assists", "steals": "steals", "blocks": "blocks",
}
BASKETBALL_PAIR_STATS = {
    "fieldGoalsMade-fieldGoalsAttempted": ("field_goals_made", "field_goals_attempted"),
    "threePointFieldGoalsMade-threePointFieldGoalsAttempted": ("threes", "threes_attempted"),
    "freeThrowsMade-freeThrowsAttempted": ("free_throws_made", "free_throws_attempted"),
}
FOOTBALL_PLAYER_STATS = {
    "passingYards": "passing_yards", "passingTouchdowns": "passing_tds",
    "interceptions": "interceptions", "rushingAttempts": "rushing_attempts",
    "rushingYards": "rushing_yards", "rushingTouchdowns": "rushing_tds",
    "receivingYards": "receiving_yards", "receivingTouchdowns": "receiving_tds",
    "receivingTargets": "targets", "longReception": "longest_reception",
    "receptions": "receptions", "defensiveTouchdowns": "defensive_tds",
    "kickReturnTouchdowns": "kick_return_tds", "puntReturnTouchdowns": "punt_return_tds",
    "fumblesLost": "fumbles_lost", "fumblesRecoveredTouchdowns": "fumble_recovery_tds",
    "interceptionTouchdowns": "interception_return_tds",
    "twoPointConversions": "two_point_conversions", "snaps": "snaps",
}


def number(raw):
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = float(str(raw).replace(",", ""))
    except ValueError:
        return None
    if not math.isfinite(value):
        return None
    return int(value) if value.is_integer() else value


def utc(raw):
    stamp = datetime.fromisoformat(raw)
    if stamp.tzinfo is None:
        raise ValueError(f"Timestamp has no timezone: {raw}")
    return stamp.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def truth(value):
    return str(value).lower() in {"true", "1", "yes", "t"}


def possession_estimate(stats):
    inputs = [stats.get(field) for field in (
        "field_goals_attempted", "free_throws_attempted", "offensive_rebounds", "turnovers"
    )]
    if all(value is not None for value in inputs):
        fga, fta, offensive_rebounds, turnovers = inputs
        return round(fga + .44 * fta - offensive_rebounds + turnovers, 2)
    return None


def _number_pair(raw):
    match = re.fullmatch(r"(\d+)\s*[-/]\s*(\d+)", str(raw))
    return tuple(map(int, match.groups())) if match else (None, None)


def _status(status_type):
    name = str(status_type.get("name", "")).upper()
    if "CANCEL" in name:
        return "canceled"
    if any(term in name for term in ("POSTPON", "SUSPEND", "DELAY")):
        return "postponed"
    if status_type.get("state") == "post" and status_type.get("completed") is True:
        return "final"
    if status_type.get("state") == "in":
        return "live"
    return "upcoming"


def _overall_record(competitor):
    records = competitor.get("records")
    if not isinstance(records, list):
        return None
    for record in records:
        if not isinstance(record, dict):
            continue
        if record.get("type") != "total" and str(record.get("name")).lower() != "overall":
            continue
        summary = record.get("summary")
        if isinstance(summary, str) and re.fullmatch(r"[0-9]+-[0-9]+(?:-[0-9]+)?", summary.strip()):
            return summary.strip()
    return None


def _team_side(competitor, status, *, college):
    team = competitor.get("team") or {}
    logos = team.get("logos") or []
    rank_data = competitor.get("curatedRank")
    rank = number(rank_data.get("current")) if college and isinstance(rank_data, dict) else None
    conference = team.get("conferenceId") if college else None
    return {
        "id": str(team.get("id") or competitor.get("id") or ""),
        "name": team.get("displayName") or team.get("name") or "",
        "short_name": team.get("shortDisplayName"),
        "location": team.get("location"),
        "abbr": team.get("abbreviation"),
        "logo": team.get("logo") or (logos[0].get("href") if logos else None),
        "conference_id": str(conference or competitor.get("conferenceId") or "") or None,
        "record": _overall_record(competitor),
        "rank": rank if type(rank) is int and 1 <= rank <= 25 else None,
        "score": number(competitor.get("score")) if status in {"live", "final"} else None,
    }


def _scoreboard_event(sport, event):
    competitions = event.get("competitions") or []
    if not competitions:
        return None
    competition = competitions[0]
    start = competition.get("startDate") or competition.get("date") or event.get("date")
    if not start or not event.get("id") or competition.get("timeValid") is False:
        return None
    status = _status((competition.get("status") or event.get("status") or {}).get("type") or {})
    sides = {
        row["homeAway"]: _team_side(row, status, college=sport in {"CFB", "CBB", "WCBB"})
        for row in competition.get("competitors", []) if row.get("homeAway") in {"home", "away"}
    }
    if set(sides) != {"home", "away"} or not all(team["id"] and team["name"] for team in sides.values()):
        return None
    venue = competition.get("venue") or {}
    address = venue.get("address") or {}
    week = event.get("week")
    season = event.get("season")
    return {
        "id": str(event["id"]), "sport": sport, "start": utc(start), "status": status,
        **sides, "score": {side: team["score"] for side, team in sides.items()},
        "neutral": competition.get("neutralSite") is True,
        "conference_game": competition.get("conferenceCompetition") is True,
        "venue": {
            "id": str(venue.get("id") or ""), "name": venue.get("fullName"),
            "city": address.get("city"), "state": address.get("state"),
            "country": address.get("country"), "indoor": venue.get("indoor"),
            "zip": address.get("zipCode"),
        },
        "season": number(season.get("year") if isinstance(season, dict) else season),
        "week": number(week.get("number") if isinstance(week, dict) else week),
        "season_type": season.get("type") if isinstance(season, dict) else None,
        "source": f"{ESPN}/{SPORT_PATHS[sport]}/scoreboard",
    }


def _normalize_team_stats(sport, section):
    stats = {}
    for item in section.get("statistics", []):
        name, raw = item.get("name"), item.get("displayValue")
        if name in TEAM_STATS and (value := number(raw)) is not None:
            stats[TEAM_STATS[name]] = value
        if name in BASKETBALL_PAIR_STATS:
            stats.update(zip(BASKETBALL_PAIR_STATS[name], _number_pair(raw), strict=True))
        if name == "completionAttempts":
            stats["pass_completions"], stats["pass_attempts"] = _number_pair(raw)
    if sport in BASKETBALL:
        stats["possessions"] = possession_estimate(stats)
    return stats


def _minutes(raw):
    match = re.fullmatch(r"(\d+):(\d+)", str(raw))
    if match:
        mins, secs = map(int, match.groups())
        return round(mins + secs / 60, 3)
    return number(raw)


def _players(sport, sections):
    output = {}
    basketball = sport in BASKETBALL
    for team_block in sections:
        team_id = str((team_block.get("team") or {}).get("id") or "")
        for stat_block in team_block.get("statistics", []):
            for row in stat_block.get("athletes", []):
                athlete = row.get("athlete") or {}
                player_id = str(athlete.get("id") or "")
                if not player_id:
                    continue
                player = output.setdefault((team_id, player_id), {
                    "id": player_id, "team_id": team_id,
                    "name": athlete.get("displayName") or athlete.get("shortName"),
                    "position": (athlete.get("position") or {}).get("abbreviation"),
                    "starter": row.get("starter"), "participated": None, "stats": {},
                })
                stats = player["stats"]
                for name, raw in zip(stat_block.get("keys") or (), row.get("stats") or ()):
                    if basketball:
                        if name == "minutes":
                            stats["minutes"] = _minutes(raw)
                        elif name in BASKETBALL_PAIR_STATS:
                            stats.update(zip(BASKETBALL_PAIR_STATS[name], _number_pair(raw), strict=True))
                        elif (value := number(raw)) is not None:
                            key = {
                                "offensiveRebounds": "offensive_rebounds", "defensiveRebounds": "defensive_rebounds",
                                "plusMinus": "plus_minus",
                            }.get(name, name)
                            stats[key] = value
                    elif name == "completions/passingAttempts":
                        stats["pass_completions"], stats["pass_attempts"] = _number_pair(raw)
                    elif stat_block.get("name") == "passing" or name != "interceptions":
                        if name in FOOTBALL_PLAYER_STATS and (value := number(raw)) is not None:
                            stats[FOOTBALL_PLAYER_STATS[name]] = value
                if row.get("didNotPlay") is True:
                    player["participated"] = False
                elif basketball and (stats.get("minutes") or 0) > 0:
                    player["participated"] = True
                elif not basketball and any(
                    value != 0 and value is not None
                    for name, raw in zip(stat_block.get("keys") or (), row.get("stats") or ())
                    for value in (number(raw),) if name not in {"FG", "XP"}
                ):
                    player["participated"] = True
                if row.get("ejected") is True:
                    player["ejected"] = True
    for player in output.values():
        if not basketball:
            stats = player["stats"]
            stats["return_tds"] = sum(stats.get(key, 0) for key in (
                "kick_return_tds", "punt_return_tds", "interception_return_tds"
            ))
    return list(output.values())


def _football_plays(payload):
    drive_data = payload.get("drives") or {}
    drives = list(drive_data.get("previous") or [])
    current = drive_data.get("current")
    if current and all(prior.get("id") != current.get("id") for prior in drives):
        drives.append(current)
    return [play for drive in drives for play in drive.get("plays", [])]


def _patch_football_scoring(game, scoring_plays):
    if not scoring_plays:
        return
    by_id = {game[side]["id"]: game[side].setdefault("stats", {}) for side in ("home", "away")}
    for stats in by_id.values():
        stats.update(touchdowns=0, field_goals=0, safeties=0)
    keys = {"touchdown": "touchdowns", "field-goal": "field_goals", "safety": "safeties"}
    for play in scoring_plays:
        key = keys.get((play.get("scoringType") or {}).get("name"))
        stats = by_id.get(str((play.get("team") or {}).get("id")))
        if key and stats is not None:
            stats[key] += 1


class Schedule(list):
    def __init__(self, games, *, complete):
        super().__init__(games)
        self.complete = complete


def _ap_top_25(payload):
    polls = payload.get("rankings") if isinstance(payload, dict) else None
    if not isinstance(polls, list):
        return None
    poll = next((row for row in polls if isinstance(row, dict) and row.get("type") == "ap"), None)
    if poll is None:
        return None
    season = poll.get("season")
    season = number(season.get("year")) if isinstance(season, dict) else None
    published = poll.get("lastUpdated") or poll.get("date")
    if type(season) is not int or not isinstance(published, str):
        return None
    published_at = datetime.fromisoformat(published)
    entries = poll.get("ranks")
    if published_at.tzinfo is None or not isinstance(entries, list) or len(entries) < 25:
        return None

    ranks = {}
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("team"), dict):
            return None
        team_id = str(entry["team"].get("id") or "")
        rank = number(entry.get("current"))
        if not team_id.isascii() or not team_id.isdigit() or team_id in ranks or type(rank) is not int or not 1 <= rank <= 25:
            return None
        ranks[team_id] = rank

    # AP ties share a place and the next rank skips over the extra teams.
    previous = 0
    for position, rank in enumerate(sorted(ranks.values()), start=1):
        if rank != previous and rank != position:
            return None
        previous = rank
    return season, published_at, ranks


class SportsSources:
    def __init__(self, client, cache_dir, config):
        self.client = client
        self.cache_dir = Path(cache_dir)
        self.config = config
        self.history_provider = Historical(client, self.cache_dir, config)
        self.availability_provider = Availability(client)
        working_dir = Path(config.get("working_dir", self.cache_dir))
        self.gamebooks = Gamebooks(client, working_dir)
        self.torvik = Torvik(client, working_dir)
        self.weather_provider = Weather(client, self.cache_dir, config)
        self._scoreboards = {}
        self._details = {}

    def _scoreboard(self, sport, date_eastern, group):
        key = sport, date_eastern, group
        if key in self._scoreboards:
            return self._scoreboards[key]
        params = {"dates": date_eastern.strftime("%Y%m%d"), "limit": 1000}
        if group is not None:
            params["groups"] = group
        payload = self.client.get_json(f"{ESPN}/{SPORT_PATHS[sport]}/scoreboard", params=params)
        if not isinstance(payload, dict) or not isinstance(payload.get("events"), list):
            raise ValueError(f"{sport} schedule response contained no event list")
        snapshot = payload, datetime.now(timezone.utc).isoformat()
        self._scoreboards[key] = snapshot
        return snapshot

    def schedule(self, sport, date: date):
        """Return Central calendar day games using the provider's Eastern day boundaries."""
        sport = sport.upper()
        groups = {"CFB": (80, 81), "CBB": (50,), "WCBB": (50,)}.get(sport, (None,))
        keys = [(sport, day, group) for day in (date, date + timedelta(days=1)) for group in groups]
        dates = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            requests = {pool.submit(self._scoreboard, *key): key for key in keys}
            for request in concurrent.futures.as_completed(requests):
                key = requests[request]
                try:
                    dates[key] = request.result()
                except (RuntimeError, OSError, URLError, ValueError) as exc:
                    LOG.warning("Schedule request %s failed: %s", key, exc)
        if (sport, date, groups[0]) not in dates:
            # A failed principal scoreboard must never look like an empty slate.
            raise RuntimeError(f"{sport} schedule unavailable for {date}")
        games = {}
        for key in keys:
            payload, observed_at = dates.get(key, ({}, None))
            for event in payload.get("events", []):
                try:
                    game = _scoreboard_event(sport, event)
                except (ValueError, TypeError) as exc:
                    LOG.warning("%s game skipped: %s", sport, exc)
                    continue
                if game and datetime.fromisoformat(game["start"]).astimezone(CENTRAL).date() == date:
                    games.setdefault(game["id"], {**game, "schedule_observed_at": observed_at})
        if sport in {"CBB", "WCBB"}:
            upcoming = [game for game in games.values() if game["status"] == "upcoming" and game["season"] is not None]
            if upcoming:
                self._apply_basketball_ranks(sport, upcoming)
        ordered_games = sorted(games.values(), key=lambda game: (game["start"], game["id"]))
        return Schedule(ordered_games, complete=len(dates) == len(keys))

    def _apply_basketball_ranks(self, sport, upcoming):
        try:
            payload = self.client.get_json(f"{ESPN}/{SPORT_PATHS[sport]}/rankings", timeout=5, retry=False)
            poll = _ap_top_25(payload)
        except (RuntimeError, OSError, ValueError) as exc:
            LOG.warning("%s AP rankings unavailable: %s", sport, exc)
            return
        if poll is None:
            return
        season, published_at, ranks = poll
        for game in upcoming:
            if game["season"] == season and published_at <= datetime.fromisoformat(game["start"]):
                for side in ("away", "home"):
                    team = game[side]
                    team["rank"] = ranks.get(team["id"])

    def history(self, sport, before: date):
        return self.history_provider.history(sport.upper(), before)

    def player_history(self, sport, before: date):
        return self.history_provider.player_history(sport.upper(), before)

    def prop_player_history(self, sport, before: date):
        return self.history_provider.player_history(sport.upper(), before, with_participation=True)

    def confirmed_nfl_starters(self, game, cutoff):
        from .nfl_starters import fetch_confirmed_starters

        return fetch_confirmed_starters(self.client, game, cutoff)

    def nfl_role_evidence(self, game, cutoff):
        from .nfl_starters import fetch_nfl_role_evidence

        return fetch_nfl_role_evidence(self.client, game, cutoff)

    def details(self, game):
        sport, event_id = game["sport"], game["id"]
        key = sport, event_id
        if key in self._details:
            return self._details[key]
        url = f"{ESPN}/{SPORT_PATHS[sport]}/summary"
        try:
            payload = self.client.get_json(url, params={"event": event_id})
            header = payload.get("header") or {}
            if str(header.get("id")) != str(event_id):
                raise ValueError("Summary event ID mismatch")
            updated = _scoreboard_event(sport, header)
        except (RuntimeError, OSError, ValueError, AttributeError) as exc:
            LOG.warning("%s summary %s unavailable: %s", sport, event_id, exc)
            return {**game, "verified_final": False, "players": [], "plays": [],
                    "scoring_plays": [], "details_source": url}
        raw_box = payload.get("boxscore") or {}
        team_stats = {
            str((section.get("team") or {}).get("id")): _normalize_team_stats(sport, section)
            for section in raw_box.get("teams", [])
        }
        result = {**game, **(updated or {}), "details_source": f"{url}?event={event_id}"}
        # The summary header lacks venue and can omit facts present on the scoreboard.
        extended_venue = (payload.get("gameInfo") or {}).get("venue") or {}
        address = extended_venue.get("address") or {}
        venue = {**(game.get("venue") or {})}
        for field, value in {
            "id": extended_venue.get("id"), "name": extended_venue.get("fullName"),
            "city": address.get("city"), "state": address.get("state"), "zip": address.get("zipCode"),
            "country": address.get("country"), "indoor": extended_venue.get("indoor"),
        }.items():
            if value is not None:
                venue[field] = value
        result["venue"] = venue
        for field in ("neutral", "conference_game", "week", "season", "season_type"):
            if game.get(field) is not None:
                result[field] = game[field]
        for side in ("away", "home"):
            result[side] = {**game[side], **{k: v for k, v in result[side].items() if v is not None}}
            if result["status"] == "final" and result[side]["id"] in team_stats:
                result[side]["stats"] = team_stats[result[side]["id"]]
        result["verified_final"] = result["status"] == "final" and all(
            isinstance(result["score"].get(side), (int, float)) for side in ("away", "home")
        ) and bool(updated and updated["status"] == "final") and all(
            updated[side]["id"] == game[side]["id"] for side in ("away", "home")
        )
        result["players"] = _players(sport, raw_box.get("players", []))
        result["plays"] = list(payload.get("plays") or ()) if sport in BASKETBALL else _football_plays(payload)
        result["scoring_plays"] = list(payload.get("scoringPlays") or ())
        if result["verified_final"]:
            wallclocks = [
                play["wallclock"] for play in result["plays"]
                if play.get("wallclock") and "end" in str((play.get("type") or {}).get("text", "")).lower()
            ]
            if wallclocks:
                try:
                    result["final_at"] = max(map(utc, wallclocks))
                except ValueError:
                    pass
            if sport not in BASKETBALL:
                _patch_football_scoring(result, result["scoring_plays"])
            self.gamebooks.enrich(result)
        result["coverage"] = {
            "player_box": bool(result["players"]), "play_by_play": bool(result["plays"]),
            "official_gamebook": bool(result.get("gamebook")),
        }
        self._details[key] = result
        return result

    def conditions(self, game):
        result = self.availability_provider.for_game(game)
        result["weather"] = self.weather_provider.for_game(game)
        ratings = self.torvik.for_game(game)
        if ratings:
            result["ratings"] = ratings
        return result
