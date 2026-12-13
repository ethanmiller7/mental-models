"""Compact source evidence recorded alongside a pregame forecast."""

from datetime import datetime, timedelta
from urllib.parse import urlsplit

from pipeline.common import SPORTS, day, stamp
from pipeline.sources.availability import ESPN_NFL, NFL_URL, REPORT_LINK, STATUS
from pipeline.sources.cfb_availability import CFP_REPORTS
from pipeline.sources.college_availability import CONFERENCE_REPORTS
from pipeline.sources.nba_lineups import NBA_LINEUP_LINK
from pipeline.sources.nfl_starters import CLUBS
from pipeline.sources.sports import ESPN, SPORT_PATHS
from pipeline.sources.torvik import BASE as TORVIK
from pipeline.sources.weather import ROOF_STATES, _roof

from .ratings import number


SIDES = ("away", "home")
REPORT_CLOCKS = ("reported_at", "published_at", "updated_at", "observed_at")


def _time(value):
    try:
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed if parsed.utcoffset() is not None else None
    except (AttributeError, OverflowError, TypeError, ValueError):
        return None


def _text(value, limit=100):
    return value.strip() if isinstance(value, str) and len(value) <= limit else ""


def _id(value):
    return _text(str(value), 80) if type(value) in (str, int) else ""


def _public_host(source):
    try:
        url = urlsplit(_text(source, 500))
        if url.scheme == "https" and not url.username and not url.password:
            return url.hostname
    except ValueError:
        pass
    return None


def _dated_fact(row, captured, *required):
    source = row.get("source")
    if not _public_host(source):
        return None
    clocks = {key: _time(row[key]) for key in REPORT_CLOCKS if row.get(key)}
    if (not clocks or any(key not in clocks for key in required)
            or any(at is None or at > captured for at in clocks.values())
            or list(clocks.values()) != sorted(clocks.values())):
        return None
    return {"source": source, **{key: stamp(at) for key, at in clocks.items()}}, max(clocks.values())


def _numbers(row, bounds):
    values = {}
    for key, low, high in bounds:
        value = None if isinstance(row.get(key), bool) else number(row.get(key))
        if value is not None and low <= value <= high:
            values[key] = value
    return values


def _schedule(game, captured):
    source = f"{ESPN}/{SPORT_PATHS[game['sport']]}/scoreboard"
    if game.get("source") != source:
        return None
    dated = _dated_fact({"source": source, "observed_at": game.get("schedule_observed_at")}, captured, "observed_at")
    if not dated:
        return None
    evidence, _ = dated
    venue = game.get("venue") or {}
    venue_data = {key: value for key in ("name", "city", "state", "country") if (value := _text(venue.get(key)))}
    if venue_id := _id(venue.get("id")):
        venue_data["id"] = venue_id
    if venue_data.get("id") or venue_data.get("name"):
        evidence["venue"] = venue_data
    if type(game.get("neutral")) is bool:
        evidence["neutral_site"] = game["neutral"]
    return evidence


def _ratings(conditions, teams, start, captured):
    row = conditions.get("ratings") or {}
    dated = _dated_fact(row, captured, "observed_at")
    if not dated or _public_host(row["source"]) != urlsplit(TORVIK).hostname or day(dated[1]) != day(start):
        return None
    evidence = dated[0]
    bounds = (("offense", 50, 170), ("defense", 50, 170), ("tempo", 45, 100))
    for side in SIDES:
        rating = row.get(side) or {}
        if (rating.get("team_id") and _id(rating["team_id"]) != teams[side]):
            return None
        values = _numbers(rating, bounds)
        if len(values) != len(bounds):
            return None
        evidence[side] = {"team_id": teams[side], **values}
    return evidence


def _availability_source(sport, game_id, value):
    if not _public_host(value):
        return False
    if sport == "NBA":
        return REPORT_LINK.fullmatch(value) is not None or NBA_LINEUP_LINK.fullmatch(value) is not None
    if sport == "NFL":
        return value in {NFL_URL, f"{ESPN_NFL}?event={game_id}"} or value.startswith("https://www.nfl.com/news/")
    if sport == "CFB" and value == CFP_REPORTS:
        return True
    return any(feed.source == value for feed in CONFERENCE_REPORTS.get(sport, {}).values())


def _availability(conditions, sport, game_id, teams, captured):
    evidence = {}
    coverage = conditions.get("injury_coverage") or {}
    covered = {_id(team_id) for team_id in coverage.get("covered_team_ids") or ()} & teams
    dated = _dated_fact(coverage, captured) if _availability_source(sport, game_id, coverage.get("source")) else None
    if dated and covered and coverage.get("state") in {"official", "partial"} and captured - dated[1] <= timedelta(days=7):
        evidence["coverage"] = {**dated[0], "covered_team_ids": sorted(covered),
                                "state": "official" if covered == teams and coverage["state"] == "official" else "partial"}
    latest, unlinked = {}, set()
    for row in conditions.get("injuries") or ():
        team = _id(row.get("team_id"))
        state = _text(row.get("status")).lower()
        dated = _dated_fact(row, captured) if _availability_source(sport, game_id, row.get("source")) else None
        if team not in teams or state not in STATUS or not dated or captured - dated[1] > timedelta(days=7):
            continue
        player = _id(row.get("id"))
        if not player:
            if name := _text(row.get("name")).casefold():
                unlinked.add((team, name))
            continue
        cited, observed = dated
        key = team, player
        previous = latest.get(key)
        report = {"team_id": team, "player_id": player, "status": state, **cited}
        if previous is None or observed > previous[0]:
            latest[key] = observed, {state}, report
        elif observed == previous[0]:
            previous[1].add(state)
            if cited["source"] < previous[2]["source"]:
                latest[key] = observed, previous[1], report
    players = [report for _, states, report in (latest[key] for key in sorted(latest)) if len(states) == 1]
    if players:
        evidence["players"] = players[:64]
    if unlinked:
        evidence["unlinked_reports"] = len(unlinked)
    if conflicts := sum(len(states) > 1 for _, states, _ in latest.values()):
        evidence["conflicting_players"] = conflicts
    return evidence


def _football_weather(game, conditions, start, captured):
    row = conditions.get("weather") or {}
    venue = game.get("venue") or {}
    state = ROOF_STATES.get(_text(row.get("roof")).lower())
    venue_state = _roof(venue)
    if not state or (venue_state != "Unknown" and (venue_state == "Closed") != (state == "Closed")):
        return {}
    source, observed = row.get("roof_source"), row.get("observed_at")
    if not source and venue_state == state and game.get("source") == f"{ESPN}/{SPORT_PATHS[game['sport']]}/scoreboard":
        source, observed = game.get("source"), game.get("schedule_observed_at")
    roof = _dated_fact({"source": source, "observed_at": observed}, captured, "observed_at")
    evidence = {"roof": {**roof[0], "state": state.lower()}} if roof else {}
    dated = _dated_fact(row, captured, "observed_at")
    issued, target = _time(row.get("forecast_at")), _time(row.get("forecast_for"))
    if (state == "Closed" or not roof or not dated or not issued or not target
            or _public_host(row.get("source")) != "api.weather.gov"
            or issued > _time(row.get("observed_at")) or not target <= start < target + timedelta(hours=1)):
        return evidence
    fields = _numbers(row, (("wind_mph", 0, 180), ("gust_mph", 0, 200), ("temperature_f", -100, 160),
                            ("precip_probability", 0, 1)))
    if fields:
        evidence["weather"] = {**dated[0], **fields, "forecast_at": stamp(issued), "forecast_for": stamp(target)}
    return evidence


def _nfl_roles(roles, teams, game_id, start, captured):
    evidence = {}
    for label in ("starters", "actives"):
        alias = "reports" if label == "starters" else "active_reports"
        qualified = {}
        for row in roles.get(f"nfl_{label}") or roles.get(label) or roles.get(alias) or ():
            team, name = _id(row.get("team_id")), _text(row.get("name"))
            host = CLUBS.get(team, (None,))[0]
            dated = _dated_fact(row, captured, "published_at", "updated_at", "observed_at")
            if (team not in teams or not name or not dated or host != _public_host(row.get("source"))
                    or _id(row.get("game_id")) != game_id or _time(row.get("scheduled_start")) != start
                    or _time(row.get("published_at")) < start - timedelta(days=7)):
                continue
            player = _id(row.get("id"))
            report = {**dated[0], "team_id": team, "reported_name": name}
            if player:
                report["player_id"] = player
            key = team, player or name.casefold()
            if key not in qualified or report["updated_at"] > qualified[key]["updated_at"]:
                qualified[key] = report
        if qualified:
            evidence[label] = [qualified[key] for key in sorted(qualified)][:64]
    return evidence


def _nba_roles(roles, teams, game_id, start, captured):
    dated = _dated_fact(roles, captured, "observed_at") if NBA_LINEUP_LINK.fullmatch(roles.get("source") or "") else None
    if (not dated or _id(roles.get("game_id")) != game_id or _time(roles.get("scheduled_start")) != start
            or captured - dated[1] > timedelta(minutes=90)):
        return {}
    confirmed = {}
    for team, rows in (roles.get("teams") or {}).items():
        if team not in teams or not isinstance(rows, list):
            continue
        players = [row for row in rows if isinstance(row, dict) and row.get("role") == "starter"
                   and _text(row.get("name")) and _id(row.get("nba_player_id"))
                   and (reported := _time(row.get("reported_at"))) and reported <= dated[1]]
        if len(players) == len({row["nba_player_id"] for row in players}) == 5:
            confirmed[team] = [{field: row[field] for field in ("name", "nba_player_id", "reported_at")} for row in players]
    return {**dated[0], "starters": confirmed} if confirmed else {}


def rebuild_context(game, conditions, captured, nfl_roles=None):
    """Record source-stamped evidence for the exact fixture before play begins."""
    captured, start = _time(captured), _time(game.get("start"))
    actual = _time(game.get("actual_start"))
    sport, game_id = game.get("sport"), _id(game.get("id"))
    teams = {side: _id((game.get(side) or {}).get("id")) for side in SIDES}
    if (not captured or not start or (game.get("actual_start") and not actual)
            or captured >= min(start, actual or start) or sport not in SPORTS or not game_id
            or game.get("status", "upcoming") != "upcoming" or not all(teams.values())
            or teams["away"] == teams["home"]):
        return {}
    conditions = conditions or {}
    evidence = {"as_of": stamp(captured), "fixture": {"sport": sport, "game_id": game_id,
                "scheduled_start": stamp(start), "away_id": teams["away"], "home_id": teams["home"]}}
    if schedule := _schedule(game, captured):
        evidence["schedule"] = schedule
    if sport in {"CBB", "WCBB"} and (ratings := _ratings(conditions, teams, start, captured)):
        evidence["ratings"] = ratings
    if availability := _availability(conditions, sport, game_id, set(teams.values()), captured):
        evidence["availability"] = availability
    if sport in {"CFB", "NFL"}:
        evidence.update(_football_weather(game, conditions, start, captured))
    if sport == "NFL" and (roles := _nfl_roles(nfl_roles or {}, set(teams.values()), game_id, start, captured)):
        evidence["nfl_roles"] = roles
    if sport == "NBA" and (roles := _nba_roles(conditions.get("nba_roles") or {}, set(teams.values()), game_id, start, captured)):
        evidence["nba_roles"] = roles
    return evidence
