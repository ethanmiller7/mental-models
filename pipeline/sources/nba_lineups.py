"""Confirmed pregame player roles from the NBA's public lineup and schedule files."""

from datetime import datetime, timedelta
import re
from zoneinfo import ZoneInfo

from pipeline.common import stamp


EASTERN = ZoneInfo("America/New_York")
NBA_SCOREBOARD = "https://cdn.nba.com/static/json/liveData/scoreboard/todaysScoreboard_00.json"
NBA_LINEUPS = "https://stats.nba.com/js/data/leaders/00_daily_lineups_{date}.json"
NBA_LINEUP_LINK = re.compile(r"https://stats\.nba\.com/js/data/leaders/00_daily_lineups_\d{8}\.json")
ALIASES = {"WSH": "WAS", "UTAH": "UTA", "NO": "NOP", "SA": "SAS", "NY": "NYK",
           "GS": "GSW", "BRK": "BKN", "PHO": "PHX"}
SIDES = ("away", "home")
STARTER_POSITIONS = {"PG", "SG", "SF", "PF", "C", "G", "F"}


def _clock(value, zone=None):
    try:
        at = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return at if at.tzinfo is not None else at.replace(tzinfo=zone) if zone is not None else None


def _rows(value, key):
    rows = value.get(key) if isinstance(value, dict) else None
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _code(value):
    code = str(value or "").upper()
    return ALIASES.get(code, code)


def _players(team, official_id, observed):
    rows, seen = [], set()
    for row in _rows(team, "players"):
        if row.get("lineupStatus") != "Confirmed" or row.get("rosterStatus") not in {"Active", "Inactive"}:
            continue
        # NBA's date-specific lineup file supplies local Eastern timestamps; a
        # later source clock is ineligible even if the lineup is visible early.
        updated = _clock(row.get("timestamp"), EASTERN)
        name, identifier = row.get("playerName"), str(row.get("personId", ""))
        if (not updated or not timedelta() <= observed - updated <= timedelta(minutes=90)
                or str(row.get("teamId")) != official_id or not re.fullmatch(r"[0-9]{1,12}", identifier)
                or not isinstance(name, str) or not name.strip()):
            continue
        if identifier in seen:
            return []
        seen.add(identifier)
        position = row.get("position") or ""
        active = row["rosterStatus"] == "Active"
        role = "starter" if active and position in STARTER_POSITIONS else "active" if active else "inactive"
        rows.append({"name": name, "nba_player_id": identifier, "role": role, "reported_at": stamp(updated)})
    return rows if sum(row["role"] == "starter" for row in rows) == 5 else []


def confirmed_nba_roles(game, scoreboard, payload, observed):
    start = _clock(game.get("start"))
    if not start or not timedelta(0) < start - observed <= timedelta(minutes=90):
        return {}
    date = start.astimezone(EASTERN).date()
    board = scoreboard.get("scoreboard") if isinstance(scoreboard, dict) else None
    if not isinstance(board, dict) or board.get("gameDate") != date.isoformat():
        return {}
    codes = tuple(_code(game[side].get("abbr")) for side in SIDES)
    if not all(codes) or codes[0] == codes[1]:
        return {}
    matches = [row for row in _rows(board, "games") if row.get("gameStatus") == 1
               and _clock(row.get("gameTimeUTC")) == start
               and tuple(_code((row.get(f"{side}Team") or {}).get("teamTricode")) for side in SIDES) == codes]
    if len(matches) != 1:
        return {}
    fixture, = matches
    candidates = [row for row in _rows(payload, "games")
                  if row.get("gameStatus") == 1 and row.get("gameId") == fixture.get("gameId")]
    if len(candidates) != 1 or not re.fullmatch(r"[0-9]{10}", str(fixture.get("gameId"))):
        return {}
    lineup, = candidates
    teams = {}
    for side, code in zip(SIDES, codes, strict=True):
        official_id = str(fixture[f"{side}Team"].get("teamId"))
        team = lineup.get(f"{side}Team") or {}
        if (str(team.get("teamId")) != official_id or _code(team.get("teamAbbreviation")) != code
                or not re.fullmatch(r"[0-9]{10}", official_id)):
            return {}
        if players := _players(team, official_id, observed):
            teams[str(game[side]["id"])] = players
    if not teams:
        return {}
    return {"teams": teams, "source": NBA_LINEUPS.format(date=date.strftime("%Y%m%d")), "observed_at": stamp(observed),
            "game_id": str(game["id"]), "scheduled_start": stamp(start), "nba_game_id": fixture["gameId"]}
