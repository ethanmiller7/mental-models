"""Season statistics for the NBA and NFL stats pages."""

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from csv import DictReader
from datetime import datetime
from io import StringIO
import logging
from zoneinfo import ZoneInfo

from .historical import NFL_GAMES, NFL_TEAM_IDS, NFLVERSE, SDV
from .sports import number, truth


LOG = logging.getLogger(__name__)
CENTRAL = ZoneInfo("America/Chicago")
ESPN = "https://site.api.espn.com/apis/site/v2/sports"
SOURCE_ERRORS = (RuntimeError, OSError, ValueError)

# Keys match the season box-score archives. Rates below use the season totals
# rather than the average of individual games' percentages.
NBA_SHOTS = {
    "field_goals_made": "Field goals made", "field_goals_attempted": "Field goal attempts",
    "three_point_field_goals_made": "Threes made", "three_point_field_goals_attempted": "Three-point attempts",
    "free_throws_made": "Free throws made", "free_throws_attempted": "Free throw attempts",
}
NBA_BOX = {
    "assists": "Assists", "steals": "Steals", "blocks": "Blocks", "turnovers": "Turnovers",
    "offensive_rebounds": "Offensive rebounds", "defensive_rebounds": "Defensive rebounds",
    "fouls": "Fouls", **NBA_SHOTS,
}
NBA_RATES = {
    "field_goal_pct": ("field_goals_made", "field_goals_attempted", "FG %"),
    "three_point_pct": ("three_point_field_goals_made", "three_point_field_goals_attempted", "3PT %"),
    "free_throw_pct": ("free_throws_made", "free_throws_attempted", "FT %"),
}
NBA_HEADLINES = {
    "points": "Points", "rebounds": "Rebounds", "assists": "Assists", "steals": "Steals", "blocks": "Blocks",
}
NFL_BOX = {
    "attempts": "Pass attempts", "completions": "Completions", "passing_yards": "Passing yards",
    "passing_tds": "Passing TDs", "passing_interceptions": "Interceptions thrown",
    "sacks_suffered": "Sacks taken", "passing_first_downs": "Passing first downs",
    "passing_air_yards": "Passing air yards", "passing_epa": "Passing EPA",
    "carries": "Rushing attempts", "rushing_yards": "Rushing yards", "rushing_tds": "Rushing TDs",
    "rushing_first_downs": "Rushing first downs", "rushing_epa": "Rushing EPA",
    "targets": "Targets", "receptions": "Receptions", "receiving_yards": "Receiving yards",
    "receiving_tds": "Receiving TDs", "receiving_air_yards": "Receiving air yards",
    "receiving_yards_after_catch": "Yards after catch", "receiving_first_downs": "Receiving first downs",
    "receiving_epa": "Receiving EPA", "fumbles_lost_total": "Fumbles lost",
    "def_tackles_solo": "Solo tackles", "def_tackle_assists": "Tackle assists",
    "def_tackles_for_loss": "Tackles for loss", "def_sacks": "Defensive sacks",
    "def_qb_hits": "QB hits", "def_interceptions": "Defensive interceptions",
    "def_pass_defended": "Passes defended", "def_fumbles_forced": "Forced fumbles",
    "fumble_recovery_opp": "Opponent fumbles recovered", "def_tds": "Defensive TDs",
    "def_safeties": "Safeties", "fg_made": "Field goals made", "fg_att": "Field goal attempts",
    "pat_made": "Extra points made", "pat_att": "Extra point attempts",
    "pt_att": "Punts", "pt_yards": "Punt yards", "pt_net_yards": "Net punt yards",
    "pt_inside_20": "Punts inside the 20", "punt_returns": "Punt returns",
    "punt_return_yards": "Punt return yards", "kickoff_returns": "Kickoff returns",
    "kickoff_return_yards": "Kickoff return yards", "special_teams_tds": "Special teams TDs",
    "penalties": "Penalties", "penalty_yards": "Penalty yards",
}
NFL_RATES = {
    "completion_pct": ("completions", "attempts", "Completion %"),
    "catch_pct": ("receptions", "targets", "Catch %"),
    "fg_pct": ("fg_made", "fg_att", "FG %"),
    "pat_pct": ("pat_made", "pat_att", "Extra point %"),
}
NFL_AVERAGES = {
    "yards_per_attempt": ("passing_yards", "attempts", "Passing yards per attempt"),
    "yards_per_carry": ("rushing_yards", "carries", "Rushing yards per carry"),
    "yards_per_catch": ("receiving_yards", "receptions", "Receiving yards per catch"),
    "yards_per_punt": ("pt_yards", "pt_att", "Yards per punt"),
    "net_yards_per_punt": ("pt_net_yards", "pt_att", "Net yards per punt"),
    "yards_per_punt_return": ("punt_return_yards", "punt_returns", "Yards per punt return"),
    "yards_per_kickoff_return": ("kickoff_return_yards", "kickoff_returns", "Yards per kickoff return"),
}
NFL_HEADLINES = {
    "passing_yards": "Passing yards", "rushing_yards": "Rushing yards", "receiving_yards": "Receiving yards",
    "receptions": "Receptions", "targets": "Targets", "def_sacks": "Sacks",
}
NFL_SNAPS = {"offensive_snaps": "Offensive snaps", "defensive_snaps": "Defensive snaps", "special_teams_snaps": "Special teams snaps"}
STANDINGS = {
    "games": "Games", "wins": "Wins", "losses": "Losses", "ties": "Ties", "win_pct": "Win %",
    "points_per_game": "Points per game", "points_allowed_per_game": "Points allowed per game",
    "point_diff_per_game": "Point differential per game", "points": "Points", "points_allowed": "Points allowed",
}
LOWER_IS_BETTER = {
    "losses", "points_allowed", "points_allowed_per_game", "def_rating", "turnovers", "turnovers_per_game",
    "fumbles_lost_total", "passing_interceptions", "sacks_suffered", "penalties", "penalty_yards",
    "yards_allowed", "yards_allowed_per_game", "pass_yards_allowed", "rush_yards_allowed",
}


def _table(entities, labels, *, percent=(), default_metric=None):
    rows = sorted(entities.values(), key=lambda row: (row["name"].casefold(), row["id"]))
    present = {key for row in rows for key in row["stats"]}
    metrics = []
    for key, label in labels.items():
        if key not in present:
            continue
        metric = {"key": key, "label": label}
        if key in percent:
            metric["format"] = "percent"
        if key in LOWER_IS_BETTER:
            metric["direction"] = "asc"
        metrics.append(metric)
    return {"metrics": metrics, "rows": rows, **({"default_metric": default_metric} if default_metric in present else {})}


def _identity(row, name, *, position=None, team=None):
    entry = {"id": row, "name": name, "stats": {"games": 0}}
    if position:
        entry["position"] = position
    if team:
        entry.update(team=team["name"], team_id=team["id"])
    return entry


def _team(teams, team_id, name, abbr):
    if team_id not in teams:
        teams[team_id] = {**_identity(team_id, name or abbr or team_id), "abbr": abbr or ""}
    return teams[team_id]


def _league_teams(client, sport):
    segment = {"NBA": "basketball/nba", "NFL": "football/nfl"}[sport]
    data = client.get_json(f"{ESPN}/{segment}/teams", {"limit": 100}, timeout=8)
    return {str(team["id"]): {**_identity(str(team["id"]), team["displayName"]), "abbr": team.get("abbreviation", "")}
            for item in data["sports"] for league in item["leagues"] for row in league["teams"]
            if (team := row.get("team", {})).get("id") and team.get("displayName")}


def _sum_fields(stats, row, fields):
    for key in fields:
        if (value := number(row.get(key))) is not None:
            stats[key] = stats.get(key, 0) + value


def _means(stats, fields, count):
    if count:
        for key in fields:
            if key in stats:
                stats[f"{key}_per_game"] = round(stats[key] / count, 3)


def _ratios(stats, fields):
    for key, (numerator, denominator, _) in fields.items():
        bottom = stats.get(denominator, 0)
        if bottom > 0 and numerator in stats:
            stats[key] = round(stats[numerator] / bottom, 5)


def _average_labels(fields):
    return {f"{key}_per_game": f"{label} per game" for key, label in fields.items()}


def _standings(stats, points, allowed):
    stats["games"] += 1
    result = "wins" if points > allowed else "losses" if points < allowed else "ties"
    for key in ("wins", "losses", "ties"):
        stats[key] = stats.get(key, 0) + int(key == result)
    stats["points"] = stats.get("points", 0) + points
    stats["points_allowed"] = stats.get("points_allowed", 0) + allowed


def _finish_team(stats):
    games = stats["games"]
    if games:
        _means(stats, ("points", "points_allowed"), games)
        stats["win_pct"] = round((stats["wins"] + .5 * stats["ties"]) / games, 5)
        stats["point_diff_per_game"] = round((stats["points"] - stats["points_allowed"]) / games, 3)


def _as_of(value, today):
    if not value:
        return None
    try:
        at = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return at if at.tzinfo and at.astimezone(CENTRAL).date() <= today else None


def _nba_games(historical, season, today, teams):
    games = {}
    for row in historical._asset("espn_nba_schedules", f"nba_schedule_{season}.csv"):
        # ESPN gives the NBA Cup championship a regular season_type, while
        # the league excludes it from the regular-season records.
        if str(row.get("season_type")) != "2" or str(row.get("type_id")) == "39":
            continue
        ids = tuple(str(row.get(f"{side}_id") or "") for side in ("away", "home"))
        if ids[0] == ids[1] or not all(team_id.isdecimal() and int(team_id) > 0 for team_id in ids):
            continue
        for side, team_id in zip(("away", "home"), ids):
            _team(teams, team_id, row.get(f"{side}_display_name"), row.get(f"{side}_abbreviation"))
        at = _as_of(row.get("start_date") or row.get("date"), today)
        scores = tuple(number(row.get(f"{side}_score")) for side in ("away", "home"))
        game_id = str(row.get("game_id") or row.get("id") or "")
        if (game_id and at and truth(row.get("status_type_completed")) and row.get("status_type_name") == "STATUS_FINAL"
                and all(score is not None and score >= 0 for score in scores)):
            games[game_id] = (at, ids, scores)
    return games


def _nba_team_boxes(historical, season, games, teams):
    counts = defaultdict(int)
    score_pairs = defaultdict(lambda: [0, 0, 0, 0])
    seen = set()
    fields = {key: key for key in NBA_BOX if key != "turnovers"}
    fields.update(total_turnovers="turnovers", total_rebounds="rebounds", points_in_paint="points_in_paint",
                  fast_break_points="fast_break_points", turnover_points="turnover_points")
    for row in historical._asset("espn_nba_team_boxscores", f"team_box_{season}.csv"):
        game_id, team_id = str(row.get("game_id") or ""), str(row.get("team_id") or "")
        if game_id not in games or team_id not in games[game_id][1] or (game_id, team_id) in seen:
            continue
        seen.add((game_id, team_id))
        stats = teams[team_id]["stats"]
        for source, key in fields.items():
            if (value := number(row.get(source))) is not None:
                stats[key] = stats.get(key, 0) + value
                counts[team_id, key] += 1
        own, other = number(row.get("sc_poss")), number(row.get("opp_sc_poss"))
        _, ids, scores = games[game_id]
        side = ids.index(team_id)
        if own and other and own > 0 and other > 0:
            values = score_pairs[team_id]
            values[0] += scores[side]
            values[1] += own
            values[2] += scores[1 - side]
            values[3] += other
    for team_id, team in teams.items():
        stats = team["stats"]
        _ratios(stats, NBA_RATES)
        for key in NBA_HEADLINES.keys() - {"points"} | {"turnovers"}:
            _means(stats, (key,), counts.get((team_id, key), 0))
        if team_id in score_pairs:
            pf, poss, pa, opp = score_pairs[team_id]
            stats.update(off_rating=round(100 * pf / poss, 3), def_rating=round(100 * pa / opp, 3))
            stats["net_rating"] = round(stats["off_rating"] - stats["def_rating"], 3)


def _nba_player_boxes(historical, season, games, teams):
    players, recent, seen = {}, {}, set()
    for row in historical._asset("espn_nba_player_boxscores", f"player_box_{season}.csv"):
        id_, name = str(row.get("athlete_id") or ""), row.get("athlete_display_name")
        game_id, team_id = str(row.get("game_id") or ""), str(row.get("team_id") or "")
        if not id_ or not name or game_id not in games or team_id not in games[game_id][1] or (game_id, id_) in seen:
            continue
        seen.add((game_id, id_))
        position = row.get("athlete_position_abbreviation")
        player = players.setdefault(id_, _identity(id_, name, position=position, team=teams[team_id]))
        at = games[game_id][0]
        if id_ not in recent or at > recent[id_]:
            player.update(name=name, team=teams[team_id]["name"], team_id=team_id)
            if position:
                player["position"] = position
            recent[id_] = at
        if truth(row.get("did_not_play")) or not any(number(row.get(key)) is not None for key in NBA_HEADLINES):
            continue
        stats = player["stats"]
        stats["games"] += 1
        stats["starts"] = stats.get("starts", 0) + int(truth(row.get("starter")))
        _sum_fields(stats, row, (*NBA_BOX, "points", "rebounds", "minutes", "plus_minus"))
    for row in players.values():
        stats = row["stats"]
        _means(stats, (*NBA_HEADLINES, "minutes", "turnovers", "plus_minus"), stats["games"])
        _ratios(stats, NBA_RATES)
    return players


def _nba_rosters(client, season, teams, players):
    def roster(team_id):
        try:
            data = client.get_json(f"{ESPN}/basketball/nba/teams/{team_id}/roster", {"season": season}, timeout=6)
        except SOURCE_ERRORS as exc:
            LOG.warning("NBA roster %s unavailable: %s", team_id, exc)
            return team_id, []
        if number((data.get("season") or {}).get("year")) != season:
            return team_id, []
        return team_id, data.get("athletes") or []

    roster_teams = 0
    with ThreadPoolExecutor(max_workers=6) as pool:
        for team_id, roster_rows in pool.map(roster, sorted(teams)):
            if roster_rows:
                roster_teams += 1
            for row in roster_rows:
                id_ = str(row.get("id") or "")
                name = row.get("displayName") or row.get("fullName")
                if not id_ or not name:
                    continue
                position = (row.get("position") or {}).get("abbreviation")
                player = players.setdefault(id_, _identity(id_, name))
                player.update(name=name, team=teams[team_id]["name"], team_id=team_id)
                if position:
                    player["position"] = position
    return roster_teams


def _nba(sources, today):
    season = today.year + (today.month >= 10)
    historical = sources.history_provider
    teams = _directory(sources.client, "NBA")
    games = _nba_games(historical, season, today, teams)
    for _, ids, scores in games.values():
        for i, team_id in enumerate(ids):
            _standings(teams[team_id]["stats"], scores[i], scores[1 - i])
    _nba_team_boxes(historical, season, games, teams)
    for team in teams.values():
        _finish_team(team["stats"])
    players = _nba_player_boxes(historical, season, games, teams)
    covered = _nba_rosters(sources.client, season, teams, players)
    team_extras = {"rebounds": "Rebounds", "rebounds_per_game": "Rebounds per game",
                   "off_rating": "Points scored per 100 possessions", "def_rating": "Points allowed per 100 possessions",
                   "net_rating": "Net points per 100 possessions", "points_in_paint": "Points in the paint",
                   "fast_break_points": "Fast break points", "turnover_points": "Points off turnovers"}
    ratios = {key: label for key, (_, _, label) in NBA_RATES.items()}
    return {
        "season": f"{season - 1}–{season % 100:02d}",
        "scope": f"NBA regular season · published box scores and {covered} of {len(teams)} team rosters",
        "teams": _table(teams, {**STANDINGS, **team_extras, **_average_labels({**NBA_HEADLINES, "turnovers": "Turnovers"}),
                                **NBA_BOX, **ratios},
                        percent={"win_pct", *ratios}, default_metric="win_pct"),
        "players": _table(players, {**_average_labels(NBA_HEADLINES), "games": "Games", "starts": "Starts",
                                     **NBA_HEADLINES, **NBA_BOX, **ratios, "minutes": "Minutes",
                                     "minutes_per_game": "Minutes per game", "plus_minus": "Plus/minus",
                                     "plus_minus_per_game": "Plus/minus per game", "turnovers_per_game": "Turnovers per game"},
                          percent=ratios),
        "sources": [{"label": "ESPN team rosters", "url": "https://www.espn.com/nba/teams"},
                    {"label": "NBA box scores", "url": f"{SDV}/espn_nba_player_boxscores/player_box_{season}.csv"}],
    }


def _directory(client, sport):
    try:
        return _league_teams(client, sport)
    except (*SOURCE_ERRORS, KeyError, IndexError, TypeError) as exc:
        LOG.warning("%s team directory unavailable: %s", sport, exc)
        return {}


def _csv(client, url):
    return DictReader(StringIO(client.get_text(url)))


def _nfl_game_boxes(rows, games):
    for row in rows:
        game = games.get(row.get("game_id"))
        team_id = NFL_TEAM_IDS.get(row.get("team"))
        if row.get("season_type") == "REG" and game and team_id in (game["away"]["id"], game["home"]["id"]):
            yield row, game, team_id


def _nfl_team_boxes(rows, games, teams):
    seen, totals, defensive = set(), defaultdict(int), defaultdict(int)
    for row, game, team_id in _nfl_game_boxes(rows, games):
        key = (row["game_id"], team_id)
        if key in seen:
            continue
        seen.add(key)
        stats = teams[team_id]["stats"]
        _sum_fields(stats, row, NFL_BOX)
        pass_yards, lost, rushing = (number(row.get(k)) for k in ("passing_yards", "sack_yards_lost", "rushing_yards"))
        if any(n is None for n in (pass_yards, lost, rushing)):
            continue
        # Team net passing subtracts sacks. Individual passing yards stay gross.
        net = pass_yards - abs(lost)
        own = {"net_passing_yards": net, "total_yards": net + rushing}
        _sum_fields(stats, own, own)
        totals[team_id] += 1
        opponent = game["away"]["id"] if game["home"]["id"] == team_id else game["home"]["id"]
        allowed = {"pass_yards_allowed": net, "rush_yards_allowed": rushing, "yards_allowed": net + rushing}
        _sum_fields(teams[opponent]["stats"], allowed, allowed)
        defensive[opponent] += 1
    for team_id, team in teams.items():
        stats = team["stats"]
        _means(stats, ("net_passing_yards", "total_yards"), totals[team_id])
        _means(stats, ("yards_allowed",), defensive[team_id])
        _ratios(stats, {**NFL_RATES, **NFL_AVERAGES})


def _nfl_players(rows, games, teams):
    players, played, recent, seen = {}, defaultdict(set), {}, set()
    for row, game, team_id in _nfl_game_boxes(rows, games):
        id_, name = row.get("player_id"), row.get("player_display_name") or row.get("player_name")
        key = (row["game_id"], id_)
        if not id_ or not name or key in seen:
            continue
        seen.add(key)
        player = players.setdefault(id_, _identity(id_, name, position=row.get("position"), team=teams[team_id]))
        played[id_].add(row["game_id"])
        if game["start"] > recent.get(id_, ""):
            player.update(team=teams[team_id]["name"], team_id=team_id)
            recent[id_] = game["start"]
        _sum_fields(player["stats"], row, (*NFL_BOX, "fantasy_points_ppr"))
    return players, played, recent


def _nfl_snaps(historical, season, games, teams, players, played, recent):
    snaps = historical._nfl_snap_counts(season, historical.refresh)
    if not snaps:
        return
    identities = historical._nfl_player_identities()
    seen = set()
    for row in snaps:
        id_, game = identities.get(row["pfr_player_id"]), games.get(row["game_id"])
        team_id = NFL_TEAM_IDS.get(row.get("team"))
        if not id_ or not game or team_id not in (game["away"]["id"], game["home"]["id"]):
            continue
        key = (row["game_id"], id_)
        if key in seen or not row.get("player"):
            continue
        seen.add(key)
        player = players.setdefault(id_, _identity(id_, row["player"], position=row.get("position"), team=teams[team_id]))
        played[id_].add(row["game_id"])
        if game["start"] > recent.get(id_, ""):
            player.update(team=teams[team_id]["name"], team_id=team_id)
            recent[id_] = game["start"]
        _sum_fields(player["stats"], row["stats"], NFL_SNAPS)


def _nfl_rosters(client, season, teams, players):
    roster_teams = set()
    url = f"{NFLVERSE}/rosters/roster_{season}.csv"
    try:
        rows = _csv(client, url)
    except SOURCE_ERRORS as error:
        LOG.warning("NFL rosters unavailable: %s", error)
        return 0
    for row in rows:
        id_, name = row.get("gsis_id"), row.get("full_name")
        team_id = NFL_TEAM_IDS.get(row.get("team"))
        if not name or team_id not in teams or number(row.get("season")) != season:
            continue
        if not id_:
            identity = row.get("espn_id") or row.get("smart_id") or f"{team_id}:{name.casefold()}"
            id_ = f"roster:{identity}"
        roster_teams.add(team_id)
        position = row.get("position")
        player = players.setdefault(id_, _identity(id_, name))
        player.update(name=name, team=teams[team_id]["name"], team_id=team_id)
        if position:
            player["position"] = position
    return len(roster_teams)


def _nfl(sources, today):
    season = today.year - (today.month < 9)
    historical = sources.history_provider
    teams = _directory(sources.client, "NFL")
    games = {}
    for id_, game in historical._nfl_schedule().items():
        if game["season"] != season or not 1 <= (game.get("week") or 0) <= 18:
            continue
        for side in ("away", "home"):
            team = game[side]
            _team(teams, team["id"], team["name"], team["abbr"])
        if game["status"] == "final" and _as_of(game["start"], today):
            games[id_] = game
            for side, opponent in (("away", "home"), ("home", "away")):
                _standings(teams[game[side]["id"]]["stats"], game["score"][side], game["score"][opponent])

    team_url = f"{NFLVERSE}/stats_team/stats_team_week_{season}.csv"
    player_url = f"{NFLVERSE}/stats_player/stats_player_week_{season}.csv"
    _nfl_team_boxes(_csv(sources.client, team_url), games, teams)
    players, played, recent = _nfl_players(_csv(sources.client, player_url), games, teams)
    _nfl_snaps(historical, season, games, teams, players, played, recent)
    covered = _nfl_rosters(sources.client, season, teams, players)
    for team in teams.values():
        _finish_team(team["stats"])
    for id_, player in players.items():
        stats = player["stats"]
        stats["games"] = len(played[id_])
        _ratios(stats, {**NFL_RATES, **NFL_AVERAGES})
        _means(stats, NFL_HEADLINES, stats["games"])

    rates = {key: label for key, (_, _, label) in NFL_RATES.items()}
    averages = {key: label for key, (_, _, label) in NFL_AVERAGES.items()}
    extras = {"net_passing_yards_per_game": "Net passing yards per game", "total_yards_per_game": "Total yards per game",
              "yards_allowed_per_game": "Yards allowed per game", "total_yards": "Total yards",
              "net_passing_yards": "Net passing yards", "yards_allowed": "Yards allowed",
              "pass_yards_allowed": "Passing yards allowed", "rush_yards_allowed": "Rushing yards allowed"}
    return {
        "season": str(season), "scope": f"NFL regular season · published game stats and {covered} of {len(teams)} team rosters",
        "teams": _table(teams, {**STANDINGS, **extras, **NFL_BOX, **rates, **averages},
                        percent={"win_pct", *rates}, default_metric="win_pct"),
        "players": _table(players, {**NFL_HEADLINES, **_average_labels(NFL_HEADLINES), "games": "Games", **NFL_BOX,
                                     **rates, **averages, **NFL_SNAPS, "fantasy_points_ppr": "Fantasy points (PPR)"},
                          percent=rates),
        "sources": [{"label": "NFLverse team stats", "url": team_url}, {"label": "NFLverse player stats", "url": player_url},
                    {"label": "NFLverse schedules and scores", "url": NFL_GAMES},
                    {"label": "NFLverse rosters", "url": f"{NFLVERSE}/rosters/roster_{season}.csv"},
                    {"label": "NFLverse snap counts", "url": f"{NFLVERSE}/snap_counts/snap_counts_{season}.csv"}],
    }


def collect_pro_stats(sport, sources, date):
    """Collect verified season statistics for one professional league."""
    return {"NBA": _nba, "NFL": _nfl}[sport](sources, date)
