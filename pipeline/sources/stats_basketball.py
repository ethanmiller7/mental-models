"""Season team and player rankings from ESPN Division I basketball data."""

import csv
import io
from collections import defaultdict
from functools import partial

from pipeline.common import SourceError, day

from .historical import BASKETBALL_RELEASES, SDV
from .sports import ESPN, SPORT_PATHS, number, possession_estimate, truth


SHOOTING = (
    ("field_goals_made", "field_goals_attempted", "Field goals"),
    ("three_point_field_goals_made", "three_point_field_goals_attempted", "Three-pointers"),
    ("free_throws_made", "free_throws_attempted", "Free throws"),
)
BOX_FIELDS = {
    "offensive_rebounds": "Offensive rebounds",
    "defensive_rebounds": "Defensive rebounds",
    "assists": "Assists",
    "steals": "Steals",
    "blocks": "Blocks",
}
TEAM_FIELDS = {
    "total_rebounds": "Rebounds",
    **BOX_FIELDS,
    "total_turnovers": "Turnovers",
    "fouls": "Fouls",
    "fast_break_points": "Fast-break points",
    "points_in_paint": "Points in the paint",
    "turnover_points": "Points off turnovers",
}
PLAYER_FIELDS = {"rebounds": "Rebounds", **BOX_FIELDS, "turnovers": "Turnovers", "fouls": "Fouls"}


def _metric(key, label, *, percent=False, lower=False):
    return {"key": key, "label": label, **({"format": "percent"} if percent else {}),
            **({"direction": "asc"} if lower else {})}


def _box_metrics(fields):
    metrics = []
    for key, label in fields.items():
        lower = key in {"turnovers", "total_turnovers", "fouls"}
        metrics.extend((_metric(f"{key}_game", f"{label} per game", lower=lower),
                        _metric(key, f"Total {label.lower()}", lower=lower)))
    for made, attempted, label in SHOOTING:
        metrics.extend((_metric(f"{made}_pct", f"{label} %", percent=True),
                        _metric(f"{made}_game", f"{label} made per game"),
                        _metric(made, f"{label} made"), _metric(attempted, f"{label} attempted")))
    return metrics


TEAM_METRICS = [
    _metric("win_pct", "Win %", percent=True), _metric("games", "Games played"), _metric("wins", "Wins"),
    _metric("losses", "Losses", lower=True), _metric("points_game", "Points per game"),
    _metric("points_allowed_game", "Points allowed per game", lower=True), _metric("margin", "Scoring margin"),
    _metric("points", "Total points"), _metric("points_allowed", "Total points allowed", lower=True),
    _metric("off_rating", "Points per 100 estimated possessions"),
    _metric("def_rating", "Points allowed per 100 estimated possessions", lower=True),
    _metric("pace", "Estimated possessions per game"),
    _metric("opp_field_goals_made_pct", "Opponent field goals %", percent=True, lower=True),
    _metric("opp_three_point_field_goals_made_pct", "Opponent three-pointers %", percent=True, lower=True),
    _metric("box_games", "Games with a box score"), *_box_metrics(TEAM_FIELDS),
]
PLAYER_METRICS = [
    _metric("points_game", "Points per game"), _metric("points", "Total points"),
    _metric("games", "Games played"), _metric("starts", "Games started"),
    _metric("minutes_game", "Minutes per game"), _metric("minutes", "Total minutes"),
    _metric("pra_game", "Points + rebounds + assists per game"),
    _metric("double_doubles", "Double-doubles"), _metric("triple_doubles", "Triple-doubles"),
    *_box_metrics(PLAYER_FIELDS),
]


def _source_rows(client, url, fields):
    raw = io.StringIO(client.get_text(url, timeout=35).lstrip("\ufeff"))
    rows = csv.DictReader(raw)
    if not set(fields).issubset(rows.fieldnames or ()):
        raise SourceError(f"Required season statistics columns are missing from {url}")
    yield from rows


def _teams(client, directory):
    data = client.get_json(directory, {"groups": 50, "limit": 1000})
    try:
        entries = data["sports"][0]["leagues"][0]["teams"]
    except (KeyError, IndexError, TypeError) as error:
        raise SourceError("ESPN did not return a Division I team directory") from error
    teams = {}
    for entry in entries:
        team = entry.get("team") or {}
        identifier = str(team.get("id") or "")
        name = team.get("displayName") or team.get("name")
        if identifier and name:
            teams[identifier] = {"id": identifier, "name": name, "abbr": team.get("abbreviation") or ""}
    if not teams:
        raise SourceError("ESPN Division I team directory is empty")
    return teams


def _completed_games(rows, season, date):
    games = {}
    for row in rows:
        if row.get("season") != str(season) or row.get("season_type") not in {"2", "3"}:
            continue
        start = row.get("start_date") or row.get("date")
        if not start or not truth(row.get("status_type_completed")) or row.get("status_type_name") != "STATUS_FINAL":
            continue
        if day(start) > date:
            continue
        game_id = row.get("game_id") or row.get("id")
        scores = {row.get(f"{side}_id"): number(row.get(f"{side}_score")) for side in ("home", "away")}
        if game_id and len(scores) == 2 and all(team and score is not None for team, score in scores.items()):
            games[game_id] = (start, scores)
    return games


def _box_totals(entries, fields):
    stats = {}
    for key in fields:
        values = [value for entry in entries if (value := number(entry.get(key))) is not None]
        if values:
            stats[key] = sum(values)
            stats[f"{key}_game"] = round(stats[key] / len(values), 4)
    for made, attempted, _ in SHOOTING:
        pairs = []
        for entry in entries:
            m, a = number(entry.get(made)), number(entry.get(attempted))
            if m is not None and a is not None and 0 <= m <= a:
                pairs.append((m, a))
        if pairs:
            m = sum(pair[0] for pair in pairs)
            a = sum(pair[1] for pair in pairs)
            stats.update({made: m, attempted: a, f"{made}_game": round(m / len(pairs), 4)})
            if a:
                stats[f"{made}_pct"] = round(m / a, 5)
    return stats


def _estimated_possessions(row):
    return possession_estimate({
        "field_goals_attempted": number(row.get("field_goals_attempted")),
        "free_throws_attempted": number(row.get("free_throws_attempted")),
        "offensive_rebounds": number(row.get("offensive_rebounds")),
        "turnovers": number(row.get("total_turnovers")),
    })


def _efficiency(team_games, own, opponents):
    stats = {}
    for name, rows, side in (("off_rating", own, 0), ("def_rating", opponents, 1)):
        sample = [(scores[side], possessions) for game_id, scores in team_games.items()
                  if (possessions := _estimated_possessions(rows.get(game_id, {}))) and possessions > 0]
        if sample:
            total_poss = sum(possessions for _, possessions in sample)
            stats[name] = round(100 * sum(points for points, _ in sample) / total_poss, 4)
            if name == "off_rating":
                stats["pace"] = round(total_poss / len(sample), 4)
    return stats


def _team_stats(teams, games, rows):
    scores = defaultdict(dict)
    opponent = defaultdict(dict)
    for game_id, (_, game) in games.items():
        (home, a), (away, b) = game.items()
        scores[home][game_id], scores[away][game_id] = (a, b), (b, a)
        opponent[home][game_id], opponent[away][game_id] = away, home
    boxes = defaultdict(dict)
    for row in rows:
        game_id, team = row.get("game_id"), row.get("team_id")
        if game_id in scores[team]:
            boxes[team].setdefault(game_id, row)

    result = []
    for identifier, team in teams.items():
        team_games = scores[identifier]
        count = len(team_games)
        own_boxes = boxes[identifier]
        opp_boxes = {game_id: row for game_id, other in opponent[identifier].items()
                     if (row := boxes[other].get(game_id)) is not None}
        stats = {"games": count, "wins": sum(a > b for a, b in team_games.values()),
                 "losses": sum(a < b for a, b in team_games.values()), "box_games": len(own_boxes)}
        if count:
            a = sum(score for score, _ in team_games.values())
            b = sum(opp for _, opp in team_games.values())
            stats.update(points=a, points_allowed=b, points_game=round(a / count, 4),
                         points_allowed_game=round(b / count, 4), margin=round((a - b) / count, 4),
                         win_pct=round(stats["wins"] / count, 5))
        stats.update(_box_totals(own_boxes.values(), TEAM_FIELDS))
        opp_stats = _box_totals(opp_boxes.values(), ())
        for key in ("field_goals_made_pct", "three_point_field_goals_made_pct"):
            if key in opp_stats:
                stats[f"opp_{key}"] = opp_stats[key]
        stats.update(_efficiency(team_games, own_boxes, opp_boxes))
        result.append({**team, "stats": stats})
    return result


def _player_stats(teams, games, season, player_rows, roster_rows):
    roster = defaultdict(dict)
    for row in roster_rows:
        identifier, team = row.get("athlete_id"), row.get("team_id")
        if identifier and team in teams and row.get("season") == str(season):
            name = row.get("display_name") or row.get("full_name")
            if name:
                roster[identifier][team] = (name, row.get("position_abbreviation") or "")

    appearances = defaultdict(dict)
    latest = {}
    for row in player_rows:
        identifier, team, game_id = row.get("athlete_id"), row.get("team_id"), row.get("game_id")
        if not identifier or team not in teams or game_id not in games or team not in games[game_id][1]:
            continue
        name = row.get("athlete_display_name")
        if name and (identifier not in latest or games[game_id][0] > latest[identifier][0]):
            latest[identifier] = (games[game_id][0], team, name, row.get("athlete_position_abbreviation") or "")
        # A zero-minute line can be a real short appearance. ESPN's explicit
        # DNP flag and the presence of a minutes value distinguish roster lines.
        if not truth(row.get("did_not_play")) and number(row.get("minutes")) is not None:
            appearances[identifier].setdefault(game_id, row)

    result = []
    for identifier in sorted(roster.keys() | latest.keys()):
        old = latest.get(identifier)
        memberships = roster.get(identifier, {})
        if len(memberships) == 1:
            team, (name, pos) = next(iter(memberships.items()))
        elif old:
            _, team, name, pos = old
        else:
            team = sorted(memberships)[0]
            name, pos = memberships[team]
        entries = appearances[identifier].values()
        stats = {"games": len(entries), "starts": sum(truth(row.get("starter")) for row in entries),
                 **_box_totals(entries, {"points": "Points", "minutes": "Minutes", **PLAYER_FIELDS})}
        pra, double, triple = [], [], []
        for row in entries:
            values = [number(row.get(key)) for key in ("points", "rebounds", "assists", "blocks", "steals")]
            if all(value is not None for value in values[:3]):
                pra.append(sum(values[:3]))
            if all(value is not None for value in values):
                categories = sum(value >= 10 for value in values)
                double.append(categories >= 2)
                triple.append(categories >= 3)
        if pra:
            stats["pra_game"] = round(sum(pra) / len(pra), 4)
        if double:
            stats.update(double_doubles=sum(double), triple_doubles=sum(triple))
        result.append({"id": identifier, "name": name, "team": teams[team]["name"], "team_id": team,
                       "position": pos, "stats": stats})
    return result


def collect_basketball_stats(sport, sources, date):
    """Load four current-season CSVs and the ESPN Division I team directory."""
    if sport not in {"CBB", "WCBB"}:
        raise ValueError(f"Unsupported Division I basketball league: {sport}")
    season = date.year + (date.month >= 8)
    league, stem = BASKETBALL_RELEASES[sport]
    directory = f"{ESPN}/{SPORT_PATHS[sport]}/teams"
    url = partial(_asset_url, league=league, season=season)
    schedule = url("schedules", f"{stem}_schedule")
    team_box = url("team_boxscores", "team_box")
    player_box = url("player_boxscores", "player_box")
    rosters = url("rosters", "rosters")
    rows = partial(_source_rows, sources.client)
    teams = _teams(sources.client, directory)
    games = _completed_games(rows(schedule, ("season", "season_type", "home_id", "away_id", "status_type_completed")),
                             season, date)
    team_rows = _team_stats(teams, games, rows(team_box, ("game_id", "team_id", "field_goals_made")))
    player_rows = _player_stats(teams, games, season,
                                rows(player_box, ("game_id", "team_id", "athlete_id", "minutes", "did_not_play")),
                                rows(rosters, ("season", "team_id", "athlete_id", "display_name")))
    return {"season": f"{season - 1}–{season % 100:02d}",
            "scope": "NCAA Division I teams, season rosters, and players with published box scores. "
                     "Per-game stats use the box scores available for each stat.",
            "teams": {"metrics": TEAM_METRICS, "rows": team_rows},
            "players": {"metrics": PLAYER_METRICS, "rows": player_rows},
            "sources": [{"label": "ESPN Division I teams", "url": directory},
                        {"label": "ESPN season schedule (SportsDataverse)", "url": schedule},
                        {"label": "ESPN team box scores (SportsDataverse)", "url": team_box},
                        {"label": "ESPN player box scores (SportsDataverse)", "url": player_box},
                        {"label": "ESPN rosters (SportsDataverse)", "url": rosters}]}


def _asset_url(tag, file, *, league, season):
    return f"{SDV}/espn_{league}_{tag}/{file}_{season}.csv"
