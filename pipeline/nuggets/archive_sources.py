"""Normalize public historical releases for the standalone Nuggets warehouse."""

from ast import literal_eval
from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from re import findall
import unicodedata
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pipeline.common import instant, stamp
from pipeline.sources.historical import (
    BASKETBALL_RELEASES, NBA_PLAYER_KEYS, NFL_GAMES, NFL_PLAYER_KEYS, NFL_TEAM_IDS, NFLVERSE, SDV,
    TEAM_BASKETBALL_KEYS,
)
from pipeline.sources.sports import possession_estimate


SIDES = ("away", "home")
TEAM_BOX = {
    **{field: target for field, target in TEAM_BASKETBALL_KEYS.items() if field != "sc_poss"},
    **dict.fromkeys(("lead_changes", "largest_lead", "fouls", "fast_break_points", "points_in_paint"), None),
}
NFL_TEAM_BOX = {
    **NFL_PLAYER_KEYS,
    "sacks_suffered": "sacks_allowed",
    "passing_interceptions": "interceptions",
    "fumbles_lost_total": "fumbles_lost",
    "penalties": "penalties",
    "penalty_yards": "penalty_yards",
}
CFB_TEAM_BOX = {
    "firstDowns": "first_downs", "totalYards": "total_yards", "netPassingYards": "passing_yards",
    "rushingYards": "rushing_yards", "rushingAttempts": "rush_attempts", "turnovers": "turnovers",
    "fumblesLost": "fumbles_lost", "interceptions": "interceptions",
    "yardsPerPass": "yards_per_pass", "yardsPerRushAttempt": "yards_per_rush",
}
CFB_PLAYER_BOX = {
    "passingYards": "pass_yards", "passingTouchdowns": "pass_td",
    "rushingAttempts": "rush_attempts", "rushingYards": "rush_yards", "rushingTouchdowns": "rush_td",
    "receptions": "receptions", "receivingYards": "rec_yards", "receivingTouchdowns": "rec_td",
    "longReception": "longest_reception", "longRushing": "longest_rush",
    "totalTackles": "tackles", "sacks": "sacks", "fumblesLost": "fumbles_lost",
}


@dataclass(frozen=True)
class Release:
    sport: str
    season: int
    dataset: str
    url: str


def releases_for(sport, season):
    if sport == "NFL":
        return (
            Release(sport, season, "schedule", NFL_GAMES),
            Release(sport, season, "team_box", f"{NFLVERSE}/stats_team/stats_team_week_{season}.csv"),
            Release(sport, season, "player_box", f"{NFLVERSE}/stats_player/stats_player_week_{season}.csv"),
        )
    if sport == "CFB":
        return (
            Release(sport, season, "schedule", f"{SDV}/cfb_schedules/cfb_schedules_{season}.csv.gz"),
            Release(sport, season, "team_box", f"{SDV}/espn_cfb_team_box/team_box_{season}.csv"),
            Release(sport, season, "player_box", f"{SDV}/espn_cfb_player_box/player_box_{season}.csv"),
            Release(sport, season, "periods", f"{SDV}/espn_cfb_linescores/linescores_{season}.csv"),
            Release(sport, season, "drives", f"{SDV}/espn_cfb_adv_drives/adv_drives_{season}.csv"),
            Release(sport, season, "officials", f"{SDV}/ncaa_mfb_officials/ncaa_mfb_officials_{season}.csv.gz"),
        )
    league, stem = BASKETBALL_RELEASES[sport]
    return (
        Release(sport, season, "schedule", f"{SDV}/espn_{league}_schedules/{stem}_schedule_{season}.csv"),
        Release(sport, season, "team_box", f"{SDV}/espn_{league}_team_boxscores/team_box_{season}.csv"),
        Release(sport, season, "player_box", f"{SDV}/espn_{league}_player_boxscores/player_box_{season}.csv"),
        Release(sport, season, "officials", f"{SDV}/espn_{league}_officials/officials_{season}.csv"),
    )


def value(row, key):
    raw = row.get(key)
    if raw is None:
        return None
    normalized = str(raw).strip()
    return normalized if normalized and normalized.casefold() not in {"none", "nan", "na", "null"} else None


def number(raw):
    try:
        parsed = float(raw)
    except (ValueError, TypeError):
        return None
    if not isfinite(parsed):
        return None
    return int(parsed) if parsed.is_integer() else parsed


def boolean(raw):
    value = str(raw).strip().casefold()
    if value in {"true", "1"}:
        return True
    if value in {"false", "0"}:
        return False
    return None


def known(fields):
    return {key: val for key, val in fields.items() if val is not None}


def stats_fields(row, mapping):
    return known({dest or src: number(row.get(src)) for src, dest in mapping.items()})


def validate_columns(release, columns):
    columns = set(columns or ())
    if release.sport == "NFL":
        if release.dataset == "schedule":
            expected = {"game_id", "espn", "season", "gameday", "gametime", "away_team", "home_team",
                        "away_score", "home_score"}
        else:
            expected = {"game_id", "team", "season"}
            if release.dataset == "player_box":
                expected.add("player_id")
    elif release.dataset == "officials":
        expected = {"espn_game_id", "official"} if release.sport == "CFB" else {"game_id", "official_full_name"}
    elif release.dataset == "periods":
        expected = {"game_id", "team_id", "period", "value"}
    elif release.dataset == "drives":
        expected = {"game_id", "pos_team_id", "drives"}
    elif release.dataset == "schedule" and release.sport == "CFB":
        expected = {"game_id", "home_id", "away_id", "home_points", "away_points", "completed", "start_date"}
    elif release.dataset == "schedule":
        expected = {"game_id", "home_id", "away_id", "home_score", "away_score",
                    "status_type_name", "status_type_completed"}
        if not columns.intersection({"start_date", "date", "game_date_time"}):
            raise ValueError("missing schedule timestamp column")
    else:
        expected = {"game_id", "team_id"}
        expected.add("athlete_id" if release.dataset == "player_box" else
                     "home_away" if release.sport == "CFB" else "team_home_away")
    if missing := expected - columns:
        raise ValueError("missing source columns: " + ", ".join(sorted(missing)))


def _periods(raw, score):
    periods = {}
    try:
        for token in findall(r"\{[^{}]*\}", raw or ""):
            item = literal_eval(token)
            period = number(item.get("period"))
            points = number(item.get("value", item.get("displayValue")))
            if type(period) is not int or type(points) is not int or points < 0 or period in periods:
                return None
            periods[period] = points
    except (ValueError, SyntaxError, TypeError, AttributeError):
        return None
    ordered = sorted(periods)
    if ordered and ordered == list(range(1, len(periods) + 1)) and sum(periods.values()) == score:
        return [periods[period] for period in ordered]
    return None


def _basketball_game(release, row):
    if boolean(row.get("status_type_completed")) is not True or row.get("status_type_name") not in {
        "STATUS_FINAL", "STATUS_FINAL_OVERTIME",
    }:
        return None
    start = value(row, "start_date") or value(row, "game_date_time") or value(row, "date")
    if not start:
        return None
    event = _fixture(release, row, start, row.get("game_id") or row.get("id"))
    if not event:
        return None
    for side in SIDES:
        event[side].update(known({
            "name": value(row, f"{side}_display_name"),
            "abbr": value(row, f"{side}_abbreviation"),
            "conference_id": value(row, f"{side}_conference_id"),
            "rank": number(row.get(f"{side}_current_rank")),
        }))
    event["venue"] = known({
        "id": value(row, "venue_id"), "name": value(row, "venue_full_name"),
        "city": value(row, "venue_address_city"), "state": value(row, "venue_address_state"),
        "indoor": boolean(row.get("venue_indoor")),
    })
    periods = {side: _periods(row.get(f"{side}_linescores"), event["score"][side]) for side in SIDES}
    regulation = number(row.get("format_regulation_periods"))
    if type(regulation) is int and regulation > 0 and all(periods.values()) and (
            len(periods["home"]) == len(periods["away"]) and len(periods["home"]) >= regulation):
        event["period_scores"] = periods
        event["regulation_periods"] = regulation
    if headline := value(row, "notes_headline"):
        event["schedule_note"] = headline
    return event


def _fixture(release, row, start, event_id):
    schedule = known({
        "neutral": boolean(row.get("neutral_site")), "conference_game": boolean(row.get("conference_competition")),
        "season_type": number(row.get("season_type")), "week": number(row.get("week")),
        "attendance": number(row.get("attendance")),
    })
    scores = {side: number(row.get(f"{side}_score")) for side in SIDES}
    teams = {side: value(row, f"{side}_id") for side in SIDES}
    source_season = number(row.get("season"))
    if (not event_id or not all(teams.values()) or teams["away"] == teams["home"]
            or (source_season is not None and source_season != release.season)
            or any(score is None or score < 0 for score in scores.values())):
        return None
    try:
        timestamp = stamp(instant(start))
    except (ValueError, TypeError, OverflowError):
        return None
    return {"id": str(event_id), "sport": release.sport, "season": release.season, "status": "final",
            "source": release.url, "start": timestamp, "score": scores,
            **{side: {"id": teams[side], "score": scores[side]} for side in SIDES}, **schedule}


def _cfb_game(release, row):
    if boolean(row.get("completed")) is not True or boolean(row.get("start_time_tbd")) is True:
        return None
    source_row = {**row, "home_score": row.get("home_points"), "away_score": row.get("away_points"),
                  "season_type": row.get("season_type_id")}
    event = _fixture(release, source_row, row.get("start_date"), row.get("game_id"))
    if not event:
        return None
    for side in SIDES:
        event[side].update(known({
            "name": value(row, f"{side}_team"), "abbr": value(row, f"{side}_abbreviation"),
            "classification": value(row, f"{side}_division"), "conference": value(row, f"{side}_conference"),
            "rank": number(row.get(f"{side}_rank")),
        }))
    event["venue"] = known({"id": value(row, "venue_id"), "name": value(row, "venue")})
    event.update(known({"bowl": value(row, "playoff_bowl_name"), "playoff_round": value(row, "playoff_round_name"),
                        "schedule_note": value(row, "notes"), "season_type": value(row, "season_type"),
                        "playoff": boolean(row.get("playoff_competition"))}))
    return event


def _nfl_game(release, row, observed_at):
    if number(row.get("season")) != release.season:
        return None
    event_id, source_id = value(row, "espn"), value(row, "game_id")
    abbrs = {side: value(row, f"{side}_team") for side in SIDES}
    teams = {side: NFL_TEAM_IDS.get(abbrs[side]) for side in SIDES}
    if not event_id or not source_id or not all(teams.values()) or teams["away"] == teams["home"]:
        return None
    try:
        start = datetime.fromisoformat(row["gameday"] + "T" + row["gametime"]).replace(tzinfo=ZoneInfo("America/New_York"))
    except (KeyError, ValueError, TypeError):
        return None
    scores = {side: number(row.get(f"{side}_score")) for side in SIDES}
    final = all(score is not None and score >= 0 for score in scores.values())
    if not final and (start <= observed_at or any(score is not None for score in scores.values())):
        return None
    venue = known({
        "id": value(row, "stadium_id"), "name": value(row, "stadium"),
        "roof": value(row, "roof"), "surface": value(row, "surface"),
    })
    event = {
        "id": event_id, "source_id": source_id, "sport": release.sport, "season": release.season,
        "start": stamp(start), "status": "final" if final else "upcoming",
        "source": release.url, "venue": venue,
        **known({"week": number(row.get("week")), "game_type": value(row, "game_type"),
                 "neutral": value(row, "location") == "Neutral" if value(row, "location") else None,
                 "division_game": boolean(row.get("div_game")), "referee": value(row, "referee")}),
    }
    for side in SIDES:
        team = {"id": teams[side], "name": abbrs[side], "abbr": abbrs[side], **known({
            "coach": value(row, f"{side}_coach"), "rest_days": number(row.get(f"{side}_rest")),
        })}
        if final:
            team.update(known({"score": scores[side], "qb_id": value(row, f"{side}_qb_id"),
                               "qb_name": value(row, f"{side}_qb_name")}))
        event[side] = team
    if not final:
        return {**event, "observed_at": observed_at.isoformat()}
    event["score"] = scores
    if (overtime := boolean(row.get("overtime"))) is not None:
        event["overtime"] = overtime
    weather = known({"roof": venue.get("roof"), "temperature_f": number(row.get("temp")),
                     "wind_mph": number(row.get("wind"))})
    if weather:
        event["conditions"] = {"weather": {**weather, "source": release.url, "kind": "historical_observation"}}
    closing = stats_fields(row, {
        "total_line": "total", "home_moneyline": None, "away_moneyline": None,
        "home_spread_odds": None, "away_spread_odds": None, "under_odds": None, "over_odds": None,
    })
    if (margin_line := number(row.get("spread_line"))) is not None:
        closing["home_spread"] = -margin_line
    if closing:
        event["closing"] = {**closing, "source": release.url}
    return event


def parse_game(release, row, observed_at):
    if release.sport == "NFL":
        return _nfl_game(release, row, observed_at)
    if release.sport == "CFB":
        return _cfb_game(release, row)
    return _basketball_game(release, row)


def parse_team(release, row):
    if release.sport == "NFL":
        team = NFL_TEAM_IDS.get(value(row, "team"))
        stats = stats_fields(row, NFL_TEAM_BOX)
        explosive = [number(row.get(field)) for field in ("passing_20", "rushing_20")]
        if all(count is not None and count >= 0 for count in explosive):
            stats["explosive_plays_20"] = sum(explosive)
    elif release.sport == "CFB":
        team = value(row, "team_id")
        stats = stats_fields(row, CFB_TEAM_BOX)
        stats.update(_paired_stat(row, "completionAttempts", "completions", "pass_attempts"))
        stats.update(_paired_stat(row, "totalPenaltiesYards", "penalties", "penalty_yards"))
    else:
        team = value(row, "team_id")
        stats = stats_fields(row, TEAM_BOX)
        # `sc_poss` in the source is not a full-game possession count.
        fields = ("field_goals_attempted", "offensive_rebounds", "turnovers", "free_throws_attempted")
        if all(key in stats and stats[key] >= 0 for key in fields):
            possessions = possession_estimate(stats)
            if 38 <= possessions <= 140:
                stats["possessions"] = possessions
    identifier = value(row, "game_id")
    return (identifier, team, stats) if identifier and team and stats else None


def _paired_stat(row, field, left, right):
    raw = value(row, field)
    if not raw:
        return {}
    separator = "/" if "/" in raw else "-"
    values = [number(item) for item in raw.split(separator)]
    return dict(zip((left, right), values, strict=True)) if len(values) == 2 and None not in values else {}


def parse_player(release, row):
    identifier = value(row, "game_id")
    if release.sport == "NFL":
        player = value(row, "player_id")
        team = NFL_TEAM_IDS.get(value(row, "team"))
        stats = stats_fields(row, NFL_PLAYER_KEYS)
        fields = {"name": value(row, "player_display_name") or value(row, "player_name"),
                  "position": value(row, "position"), "participated": True}
    elif release.sport == "CFB":
        player = value(row, "athlete_id")
        team = value(row, "team_id")
        stats = stats_fields(row, CFB_PLAYER_BOX)
        if value(row, "category") == "passing":
            stats.update(_paired_stat(row, "completions/passingAttempts", "completions", "pass_attempts"))
            if (interceptions := number(row.get("interceptions"))) is not None:
                stats["interceptions"] = interceptions
        fields = {"name": value(row, "athlete_name"), "participated": True if stats else None}
    else:
        player = value(row, "athlete_id")
        team = value(row, "team_id")
        stats = stats_fields(row, NBA_PLAYER_KEYS)
        no_play = boolean(row.get("did_not_play"))
        participated = False if no_play is True else True if (stats.get("minutes") or 0) > 0 else None
        fields = {"name": value(row, "athlete_display_name"),
                  "position": value(row, "athlete_position_abbreviation"),
                  "participated": participated, "starter": boolean(row.get("starter"))}
    if not identifier or not player or not team:
        return None
    return identifier, {"id": player, "team_id": team, "stats": stats, "source": release.url, **known(fields)}


def parse_official(release, row):
    if release.sport == "CFB":
        game_id = value(row, "espn_game_id")
        name = value(row, "official")
    else:
        game_id = value(row, "game_id")
        name = value(row, "official_full_name") or value(row, "official_display_name")
    if not name or not game_id:
        return None
    official = known({
        "name": name, "id": value(row, "official_id"),
        "position": value(row, "official_position") or value(row, "position_display_name") or value(row, "role"),
        "source": release.url,
    })
    return game_id, official


def venue_name(raw):
    text = unicodedata.normalize("NFKD", str(raw or "")).encode("ascii", "ignore").decode().casefold()
    return " ".join(findall(r"[a-z0-9]+", text))


def parse_venue(row):
    identifier, name = value(row, "id"), venue_name(row.get("name"))
    if not identifier or not name:
        return None
    latitude, longitude = number(row.get("latitude")), number(row.get("longitude"))
    geography = {}
    if latitude is not None and longitude is not None and -90 <= latitude <= 90 and -180 <= longitude <= 180:
        geography.update(latitude=latitude, longitude=longitude)
    if timezone := value(row, "timezone"):
        try:
            ZoneInfo(timezone)
        except (ZoneInfoNotFoundError, ValueError):
            pass
        else:
            geography["timezone"] = timezone
    if row.get("grass") is True:
        geography["surface"] = "natural grass"
    return (identifier, name, geography) if geography else None
