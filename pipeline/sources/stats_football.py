"""Division I football season tables from ESPN schedules, rosters, and box scores."""

from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import datetime, timedelta
import gzip
import io
from itertools import chain
import logging
from math import isfinite
from zoneinfo import ZoneInfo

from .historical import SDV

LOG = logging.getLogger(__name__)
CENTRAL = ZoneInfo("America/Chicago")
ESPN = "https://site.api.espn.com/apis/site/v2/sports/football/college-football"
DIVISIONS = {"fbs", "fcs"}
DATASETS = {
    "teams": "espn_cfb_teams/cfb_teams_{season}.csv",
    "rosters": "espn_cfb_rosters/cfb_rosters_{season}.csv.gz",
    "schedule": "espn_cfb_schedules/cfb_schedule_{season}.csv",
    "team_box": "espn_cfb_team_box/team_box_{season}.csv",
    "player_box": "espn_cfb_player_box/player_box_{season}.csv",
}

TEAM_FIELDS = {
    "firstDowns": ("first_downs", "First downs"),
    "totalYards": ("total_yards", "Total yards"),
    "netPassingYards": ("pass_yards", "Net passing yards"),
    "rushingYards": ("rush_yards", "Rushing yards"),
    "rushingAttempts": ("rush_attempts", "Rush attempts"),
    "turnovers": ("turnovers", "Turnovers committed"),
    "fumblesLost": ("fumbles_lost", "Fumbles lost"),
    "interceptions": ("pass_interceptions", "Interceptions thrown"),
}
TEAM_SPLITS = {
    "thirdDownEff": ("third_downs_made", "third_downs_attempted", "-"),
    "fourthDownEff": ("fourth_downs_made", "fourth_downs_attempted", "-"),
    "completionAttempts": ("completions", "pass_attempts", "/"),
    "totalPenaltiesYards": ("penalties", "penalty_yards", "-"),
    "possessionTime": ("possession_minutes", "possession_seconds", ":"),
}
TEAM_ALLOWED = {
    "total_yards": ("yards_allowed", "Total yards allowed"),
    "pass_yards": ("pass_yards_allowed", "Passing yards allowed"),
    "rush_yards": ("rush_yards_allowed", "Rushing yards allowed"),
    "first_downs": ("first_downs_allowed", "First downs allowed"),
    "turnovers": ("takeaways", "Takeaways"),
    "third_downs_made": ("third_downs_allowed", "Opponent third downs converted"),
    "third_downs_attempted": ("opp_third_down_attempts", "Opponent third-down attempts"),
}
PLAYER_FIELDS = {
    "passing": {"passingYards": ("pass_yards", "Passing yards"),
                "passingTouchdowns": ("pass_td", "Passing TDs"),
                "interceptions": ("pass_interceptions", "Interceptions thrown")},
    "rushing": {"rushingAttempts": ("rush_attempts", "Rush attempts"),
                "rushingYards": ("rush_yards", "Rushing yards"),
                "rushingTouchdowns": ("rush_td", "Rushing TDs"),
                "longRushing": ("long_rush", "Longest rush")},
    "receiving": {"receptions": ("receptions", "Receptions"),
                  "receivingYards": ("receiving_yards", "Receiving yards"),
                  "receivingTouchdowns": ("receiving_td", "Receiving TDs"),
                  "longReception": ("long_reception", "Longest reception")},
    "fumbles": {"fumbles": ("fumbles", "Fumbles"), "fumblesLost": ("fumbles_lost", "Fumbles lost"),
                "fumblesRecovered": ("fumbles_recovered", "Fumbles recovered")},
    "defensive": {"totalTackles": ("tackles", "Tackles"), "soloTackles": ("solo_tackles", "Solo tackles"),
                  "sacks": ("sacks", "Sacks"), "tacklesForLoss": ("tackles_for_loss", "Tackles for loss"),
                  "passesDefended": ("passes_defended", "Passes defended"), "hurries": ("hurries", "QB hurries"),
                  "defensiveTouchdowns": ("defensive_td", "Defensive TDs")},
    "interceptions": {"interceptions": ("def_interceptions", "Defensive interceptions"),
                      "interceptionYards": ("interception_yards", "Interception return yards"),
                      "interceptionTouchdowns": ("interception_td", "Interception return TDs")},
    "kickReturns": {"kickReturns": ("kick_returns", "Kick returns"),
                    "kickReturnYards": ("kick_return_yards", "Kick return yards"),
                    "kickReturnTouchdowns": ("kick_return_td", "Kick return TDs"),
                    "longKickReturn": ("long_kick_return", "Longest kick return")},
    "puntReturns": {"puntReturns": ("punt_returns", "Punt returns"),
                    "puntReturnYards": ("punt_return_yards", "Punt return yards"),
                    "puntReturnTouchdowns": ("punt_return_td", "Punt return TDs"),
                    "longPuntReturn": ("long_punt_return", "Longest punt return")},
    "kicking": {"longFieldGoalMade": ("long_field_goal", "Longest field goal"),
                "totalKickingPoints": ("kicking_points", "Kicking points")},
    "punting": {"punts": ("punts", "Punts"), "puntYards": ("punt_yards", "Punt yards"),
                "touchbacks": ("punt_touchbacks", "Punt touchbacks"),
                "puntsInside20": ("punts_inside_20", "Punts inside the 20"),
                "longPunt": ("long_punt", "Longest punt")},
}
PLAYER_SPLITS = {
    "passing": {"completions/passingAttempts": ("completions", "pass_attempts", "/")},
    "kicking": {"fieldGoalsMade/fieldGoalAttempts": ("field_goals_made", "field_goal_attempts", "/"),
                "extraPointsMade/extraPointAttempts": ("extra_points_made", "extra_point_attempts", "/")},
}
PLAYER_RATIOS = {
    "completion_pct": ("completions", "pass_attempts", "Completion %", "percent"),
    "yards_per_pass": ("pass_yards", "pass_attempts", "Yards per pass attempt", None),
    "yards_per_rush": ("rush_yards", "rush_attempts", "Yards per rush", None),
    "yards_per_reception": ("receiving_yards", "receptions", "Yards per catch", None),
    "yards_per_kick_return": ("kick_return_yards", "kick_returns", "Yards per kick return", None),
    "yards_per_punt_return": ("punt_return_yards", "punt_returns", "Yards per punt return", None),
    "field_goal_pct": ("field_goals_made", "field_goal_attempts", "Field goal %", "percent"),
    "extra_point_pct": ("extra_points_made", "extra_point_attempts", "Extra point %", "percent"),
    "yards_per_punt": ("punt_yards", "punts", "Yards per punt", None),
}
TEAM_RATIOS = {key: PLAYER_RATIOS[key] for key in ("completion_pct", "yards_per_pass", "yards_per_rush")}
TEAM_RATIOS.update({
    "third_down_pct": ("third_downs_made", "third_downs_attempted", "Third-down conversion %", "percent"),
    "fourth_down_pct": ("fourth_downs_made", "fourth_downs_attempted", "Fourth-down conversion %", "percent"),
    "opp_third_down_pct": ("third_downs_allowed", "opp_third_down_attempts", "Opponent third-down %", "percent"),
})


def _numeric(value):
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return (int(parsed) if parsed.is_integer() else parsed) if isfinite(parsed) else None


def _metric(key, label, fmt=None, lower=False):
    return {"key": key, "label": label, **({"format": fmt} if fmt else {}), **({"direction": "asc"} if lower else {})}


def _box_stats(row, fields, splits):
    stats = {key: value for src, (key, _) in fields.items() if (value := _numeric(row.get(src))) is not None}
    for src, (first, second, separator) in splits.items():
        pair = str(row.get(src) or "").split(separator)
        if len(pair) != 2:
            continue
        left, right = map(_numeric, pair)
        if left is not None and right is not None and left >= 0 and right >= 0:
            stats.update({first: left, second: right})
    return stats


def _ratios(stats, definitions):
    for key, (top, bottom, _, _) in definitions.items():
        if top in stats and stats.get(bottom, 0) > 0:
            stats[key] = round(stats[top] / stats[bottom], 5)


def _local_date(value):
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, TypeError, AttributeError):
        return None
    return stamp.astimezone(CENTRAL).date() if stamp.tzinfo else stamp.date()


def _csv(raw, name):
    if name == "rosters":
        raw = gzip.decompress(raw)
    yield from csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))


def _final_game(row, date):
    played = _local_date(row.get("game_date"))
    away, home = _numeric(row.get("away_score")), _numeric(row.get("home_score"))
    if (row.get("status") == "STATUS_FINAL" and played and played <= date and row.get("game_id")
            and row.get("home_id") and row.get("away_id") and away is not None and home is not None):
        return {**row, "date": played, "away_score": away, "home_score": home}
    return None


def _recent_scoreboard(client, date, group):
    payload = client.get_json(f"{ESPN}/scoreboard", params={"dates": date.strftime("%Y%m%d"), "groups": group, "limit": 1000})
    return [event["id"] for event in payload.get("events", ())
            if event.get("id") and event.get("status", {}).get("type", {}).get("name") == "STATUS_FINAL"]


def _summary_rows(client, id_, season, date):
    data = client.get_json(f"{ESPN}/summary", params={"event": id_})
    header = data.get("header", {})
    if str(header.get("season", {}).get("year")) != str(season):
        return None
    competition = next((item for item in header.get("competitions", ()) if str(item.get("id")) == str(id_)), {})
    sides = {c.get("homeAway"): c for c in competition.get("competitors", ())}
    if not {"home", "away"} <= sides.keys():
        return None
    game = _final_game({"game_id": str(id_), "game_date": competition.get("date"),
                        "status": competition.get("status", {}).get("type", {}).get("name"),
                        **{f"{side}_{key}": sides[side].get(source) for side in ("away", "home")
                           for key, source in (("id", "id"), ("score", "score"))}}, date)
    if not game:
        return None
    box = data.get("boxscore", {})
    teams = [{"game_id": str(id_), "team_id": str(t["team"]["id"]),
              **{item["name"]: item.get("displayValue") for item in t["statistics"] if item.get("name")}}
             for t in box.get("teams", ()) if t.get("team", {}).get("id") and t.get("statistics")]
    players = [{"game_id": str(id_), "team_id": str(t["team"]["id"]), "category": group.get("name"),
                "athlete_id": str(row["athlete"]["id"]), "athlete_name": row["athlete"].get("displayName"),
                **dict(zip(group.get("keys") or (), row.get("stats") or ()))}
               for t in box.get("players", ()) if t.get("team", {}).get("id")
               for group in t.get("statistics", ()) for row in group.get("athletes", ()) if row.get("athlete", {}).get("id")]
    return game, teams, players


def _parallel_recent(fn, values):
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = [(value, pool.submit(fn, value)) for value in values]
        for value, future in results:
            try:
                if (result := future.result()) is not None:
                    yield result
            except (OSError, RuntimeError, ValueError, TypeError, KeyError) as exc:
                LOG.warning("CFB stats supplement %s unavailable: %s", value, exc)


def _supplement(client, season, date, games):
    if not games:
        return [], []
    latest = max(game["date"] for game in games.values())
    # The daily feed normally covers most of the season. Resume near its latest
    # final and limit the live catch-up to two weeks of scoreboards per run.
    start = max(latest, date - timedelta(days=14))
    days = [(start + timedelta(days=i), group) for i in range((date - start).days + 2) for group in (80, 81)]
    ids = sorted({id_ for results in _parallel_recent(lambda pair: _recent_scoreboard(client, *pair), days)
                  for id_ in results if id_ not in games})
    teams, players = [], []
    for game, team_box, player_box in _parallel_recent(lambda id_: _summary_rows(client, id_, season, date), ids):
        games[game["game_id"]] = game
        teams.extend(team_box)
        players.extend(player_box)
    return teams, players


def _teams(catalog, games, box_rows, selected):
    boxes = {(str(row.get("game_id")), str(row.get("team_id"))): _box_stats(row, TEAM_FIELDS, TEAM_SPLITS)
             for row in box_rows if str(row.get("game_id")) in games}
    totals = defaultdict(Counter)
    coverage = defaultdict(Counter)
    for id_, game in games.items():
        for side, other in (("home", "away"), ("away", "home")):
            team, opponent = str(game[f"{side}_id"]), str(game[f"{other}_id"])
            if team not in selected:
                continue
            points, allowed = game[f"{side}_score"], game[f"{other}_score"]
            stats = {"games": 1, "wins": int(points > allowed), "losses": int(points < allowed),
                     "ties": int(points == allowed), "points": points, "points_allowed": allowed}
            own, opposing = boxes.get((id_, team), {}), boxes.get((id_, opponent), {})
            stats.update(own)
            if "possession_minutes" in own and "possession_seconds" in own:
                stats["possession"] = own["possession_minutes"] + own["possession_seconds"] / 60
            stats.update({key: opposing[src] for src, (key, _) in TEAM_ALLOWED.items() if src in opposing})
            if own:
                stats["games_with_box_stats"] = 1
            if "turnovers" in own and "turnovers" in opposing:
                stats["turnover_margin"] = opposing["turnovers"] - own["turnovers"]
            totals[team].update(stats)
            coverage[team].update(stats.keys())

    per_game = {"points": "Points per game", "points_allowed": "Points allowed per game",
                "total_yards": "Yards per game", "pass_yards": "Passing yards per game", "rush_yards": "Rushing yards per game",
                "yards_allowed": "Yards allowed per game", "pass_yards_allowed": "Passing yards allowed per game",
                "rush_yards_allowed": "Rushing yards allowed per game", "turnover_margin": "Turnover margin per game",
                "possession": "Possession minutes per game"}
    out = []
    for id_ in sorted(selected):
        stats = {key: value for key, value in totals[id_].items() if key not in {"possession_minutes", "possession_seconds", "possession"}}
        if stats.get("games"):
            stats["win_pct"] = round((stats["wins"] + .5 * stats["ties"]) / stats["games"], 5)
            stats["scoring_margin"] = round((stats["points"] - stats["points_allowed"]) / stats["games"], 3)
            for key in per_game:
                if coverage[id_][key]:
                    stats[f"{key}_per_game"] = round(totals[id_][key] / coverage[id_][key], 3)
            _ratios(stats, TEAM_RATIOS)
        team = catalog[id_]
        out.append({"id": id_, "name": team.get("display_name") or team.get("name") or id_,
                    "abbr": team.get("abbreviation") or "", "group": selected[id_].upper(),
                    "conference": team.get("conference_name") or "", "stats": stats})
    high = [("games", "Games"), ("games_with_box_stats", "Games with box stats"), ("wins", "Wins"), ("ties", "Ties"), ("points", "Points"),
            ("scoring_margin", "Scoring margin per game"), ("turnover_margin", "Turnover margin"),
            ("completions", "Completions"), ("pass_attempts", "Pass attempts"),
            ("third_downs_made", "Third downs converted"), ("third_downs_attempted", "Third-down attempts"),
            ("fourth_downs_made", "Fourth downs converted"), ("fourth_downs_attempted", "Fourth-down attempts")]
    low = [("losses", "Losses"), ("points_allowed", "Points allowed"), ("penalties", "Penalties"),
           ("penalty_yards", "Penalty yards"), *[value for key, value in TEAM_ALLOWED.items() if key != "turnovers"]]
    metrics = [_metric("win_pct", "Win %", "percent"), *[_metric(key, label, lower="allowed" in key) for key, label in high],
               *[_metric(key, label, lower=True) for key, label in low],
               *[_metric(key, label, lower=key in {"turnovers", "fumbles_lost", "pass_interceptions"}) for key, label in TEAM_FIELDS.values()],
               _metric("takeaways", "Takeaways"),
               *[_metric(f"{key}_per_game", label, lower="allowed" in key) for key, label in per_game.items()],
               *[_metric(key, label, fmt, lower=key == "opp_third_down_pct") for key, (_, _, label, fmt) in TEAM_RATIOS.items()]]
    return {"metrics": metrics, "rows": out}


def _players(catalog, roster_rows, games, box_rows, selected):
    identities = defaultdict(dict)
    for row in roster_rows:
        id_, team = str(row.get("athlete_id") or ""), str(row.get("team_id") or "")
        if id_.isdigit() and int(id_) > 0 and team in selected and (name := row.get("full_name") or row.get("athlete_display_name")):
            identities[id_][team] = {"name": name, "position": row.get("position_abbreviation") or "",
                                    "games_rostered": _numeric(row.get("games_rostered"))}

    totals = defaultdict(Counter)
    played = defaultdict(set)
    latest = {}
    used = set()
    for row in box_rows:
        id_, team, game, category = str(row.get("athlete_id") or ""), str(row.get("team_id") or ""), str(row.get("game_id") or ""), row.get("category")
        key = (game, team, id_, category)
        # ESPN assigns negative synthetic athlete IDs to rows such as Team fumbles.
        if not id_.isdigit() or int(id_) == 0 or team not in selected or game not in games or key in used:
            continue
        if team not in (str(games[game]["home_id"]), str(games[game]["away_id"])):
            continue
        stat = _box_stats(row, PLAYER_FIELDS.get(category, {}), PLAYER_SPLITS.get(category, {}))
        if not stat:
            continue
        used.add(key)
        if team not in identities[id_] and row.get("athlete_name"):
            identities[id_][team] = {"name": row["athlete_name"], "position": "", "games_rostered": None}
        played[id_].add(game)
        when = games[game]["game_date"]
        if id_ not in latest or when > latest[id_][0]:
            latest[id_] = (when, team)
        for name, value in stat.items():
            if name.startswith("long_"):
                totals[id_][name] = max(totals[id_][name], value)
            else:
                totals[id_][name] += value

    out = []
    for id_, teams in sorted(identities.items()):
        if not teams:
            continue
        team = latest[id_][1] if id_ in latest and latest[id_][1] in teams else max(
            teams, key=lambda t: (teams[t]["games_rostered"] or 0, t)
        )
        stats = dict(totals[id_])
        if played[id_]:
            stats["games_recorded"] = len(played[id_])
        metadata = teams[team]
        if metadata["games_rostered"] is not None:
            stats["games_rostered"] = metadata["games_rostered"]
        _ratios(stats, PLAYER_RATIOS)
        out.append({"id": id_, "name": metadata["name"], "team_id": team, "position": metadata["position"],
                    "group": selected[team].upper(), "team": catalog[team].get("display_name") or catalog[team].get("name") or team,
                    "stats": stats})
    metrics = [_metric("games_recorded", "Games with box stats"), _metric("games_rostered", "Games rostered"),
               _metric("completions", "Completions"), _metric("pass_attempts", "Pass attempts"),
               *[_metric(key, label, lower=key in {"pass_interceptions", "fumbles_lost"})
                 for fields in PLAYER_FIELDS.values() for key, label in fields.values()],
               _metric("field_goals_made", "Field goals made"), _metric("field_goal_attempts", "Field goal attempts"),
               _metric("extra_points_made", "Extra points made"), _metric("extra_point_attempts", "Extra point attempts"),
               *[_metric(key, label, fmt) for key, (_, _, label, fmt) in PLAYER_RATIOS.items()]]
    return {"metrics": metrics, "rows": out, "default_metric": "pass_yards"}


def collect_football_stats(sport, sources, date):
    if sport != "CFB":
        raise ValueError(f"Unsupported football stats sport: {sport}")
    season = date.year - (date.month < 8)
    urls = {name: f"{SDV}/{path.format(season=season)}" for name, path in DATASETS.items()}
    client = sources.client
    with ThreadPoolExecutor(max_workers=5) as pool:
        content = dict(zip(urls, pool.map(client.get_bytes, urls.values()), strict=True))

    catalog = {str(row["team_id"]): row for row in _csv(content["teams"], "teams") if row.get("team_id")}
    roster = list(_csv(content["rosters"], "rosters"))
    roster_division = {str(row.get("team_id")): row["division"] for row in roster if row.get("division") in DIVISIONS}
    selected = {team: division for team, row in catalog.items()
                if (division := row.get("classification") or roster_division.get(team)) in DIVISIONS}
    games = {game["game_id"]: game for row in _csv(content["schedule"], "schedule")
             if (game := _final_game(row, date))}
    if not selected or not roster or not games:
        raise ValueError("Division I football stats source has no verified teams, roster, or completed games")
    teams, players = _supplement(client, season, date, games)
    through = max(game["date"] for game in games.values())
    return {"season": str(season), "scope": (f"FBS and FCS season rosters. Latest verified game {through.strftime('%B')} {through.day}. "
                                           "FCS box scores cover part of the season."),
            "teams": _teams(catalog, games, chain(_csv(content["team_box"], "team_box"), teams), selected),
            "players": _players(catalog, roster, games, chain(_csv(content["player_box"], "player_box"), players), selected),
            "sources": [{"label": "ESPN college football data via SportsDataverse", "url": "https://cfbfastr.sportsdataverse.org/"},
                        {"label": "ESPN completed game box scores", "url": "https://www.espn.com/college-football/scoreboard"}]}
